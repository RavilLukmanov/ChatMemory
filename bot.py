"""Small outbound-only bot. No web server, no user-session automation."""
import argparse
import voice
import threading
from concurrent.futures import ThreadPoolExecutor
import getpass
import json
import os
import re
import sys
import sqlite3
import time
import urllib.request
from pathlib import Path
from memory import Memory, valid_group, import_history, format_result

NOTICE = ("ChatMemory сохраняет только защищённый поисковый индекс твоих новых сообщений "
          "и данные для ссылок в этом чате на 365 дней (срок может быть настроен). "
          "Не хранит оригинальный текст или медиа, не передаёт их стороннему ИИ. "
          "Для добровольного участия /memory_on; для импорта твоих старых сообщений отдельно "
          "/memory_history_on; отозвать согласие и очистить индекс /memory_off. "
          "Ссылки не обходят доступ Telegram. Удаление отдельных сообщений Telegram "
          "может не отразиться в индексе автоматически: ответь на своё сообщение командой /memory_delete. /memory_help")
NOTICE += (" Индекс на сервере владельца доступен через поиск участникам этого чата. "
           "История включает все доступные даты только твоих текстов. /memory_coverage — охват. "
           "/memory_voice — ответом на своё новое голосовое до 10 секунд.")
COMMANDS = {"memory_voice","memory_coverage","memory_help","memory_on","memory_history_on","memory_off","memory_find","memory_delete"}

def setup():
    os.umask(0o077)
    groups={int(x) for x in os.environ.get("CHATMEMORY_GROUPS","").split(",") if x.strip()}
    if not groups or not all(valid_group(x) for x in groups):
        raise ValueError("Configure explicit supergroup IDs in CHATMEMORY_GROUPS")
    credential_dir=Path(os.environ["CREDENTIALS_DIRECTORY"]) if "CREDENTIALS_DIRECTORY" in os.environ else None
    if credential_dir:
        key=(credential_dir/"storage").read_bytes()
    else:
        key=bytes.fromhex(getpass.getpass("Storage key (64 hex characters): "))
    db=Memory(os.environ.get("CHATMEMORY_DATABASE",str(Path.home()/"Library/Application Support/ChatMemory/memory.sqlite") if sys.platform=="darwin" else "data/memory.sqlite"),key,int(os.environ.get("CHATMEMORY_RETENTION","365")))
    return groups,credential_dir,db

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise RuntimeError("Unexpected Telegram redirect")

class Telegram:
    def __init__(self, token):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}",token):
            raise ValueError("Invalid bot token")
        self.base="https://api.telegram.org/bot"+token+"/"
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def call(self, method, **params):
        with self.opener.open(urllib.request.Request(
          self.base+method,data=json.dumps(params).encode(),headers={"Content-Type":"application/json"}),
          timeout=5 if method=="getFile" else 50) as response:
            result=json.load(response)
        if not result.get("ok"):raise RuntimeError("Telegram API rejected request")
        return result["result"]
    def reply(self,chat,message_id,text,thread=None):
        data={"chat_id":chat,"text":text,"link_preview_options":{"is_disabled":True},
              "reply_parameters":{"message_id":message_id,"allow_sending_without_reply":False}}
        if thread:data["message_thread_id"]=thread
        return self.call("sendMessage",**data)

def request(text, username):
    match=re.fullmatch(r"/([a-z_]+)(?:@([A-Za-z0-9_]+))?(?:\s+(.*))?",text.strip(),re.S)
    if match:
        cmd,target,query=match.groups()
        if target and target.lower()!=username.lower():return "ignore",""
        if cmd in COMMANDS:return cmd,query or ""
        return "ignore",""
    mention=re.match(r"^@"+re.escape(username)+r"(?:\s+|$)(.*)$",text.strip(),re.S|re.I)
    if mention:return "memory_find",mention.group(1).strip()
    return None,""

class Bot:
    def __init__(self,telegram,db,groups,username):
        self.tg,self.db,self.groups,self.username=telegram,db,groups,username
        self.safe_groups={}
        self.notices={}
        self.last_query={}
        self.pool=ThreadPoolExecutor(max_workers=1)
        self.job=None

    def cancel(self,chat,user=None,mid=None):
        if self.job:
            cid,uid,oid,_,_,stop,_=self.job
            if cid==chat and user in (None,uid) and mid in (None,oid):
                stop.set()

    def finish_voice(self):
        # Only the polling thread touches SQLite. Drain incoming revocations first.
        if not self.job or not self.job[-1].done():return
        cid,uid,oid,date,reply,stop,future=self.job
        self.job=None
        if (stop.is_set() or cid not in self.groups or not self.db.consented(cid,uid)
            or os.environ.get("CHATMEMORY_VOICE_CHAT")!=str(cid)
            or self.db.excluded(cid,uid,oid) or self.db.contains(cid,uid,oid)
            or not self.safe_group(cid)):return
        try:result=future.result()
        except Exception:result=""
        ok=result and self.db.put(cid,uid,oid,date,result)
        reply("Запись добавлена в поиск." if ok else "Не удалось добавить запись.")

    def close(self):
        if self.job:self.job[-2].set()
        self.pool.shutdown(wait=True,cancel_futures=True)
        self.job=None

    def safe_group(self,chat):
        now=time.monotonic()
        old=self.safe_groups.get(chat)
        if old is not None and not old[1] and now-old[0]<30:return False
        info=self.tg.call("getChat",chat_id=chat)
        safe=(info.get("type")=="supergroup" and info.get("id")==chat and
              info.get("has_visible_history") is True and not info.get("linked_chat_id") and
              not info.get("username") and not info.get("active_usernames") and not info.get("is_forum") and
              not info.get("has_protected_content") and not info.get("message_auto_delete_time"))
        self.safe_groups[chat]=(now,safe)
        return safe
    def handle(self,update):
        membership=update.get("my_chat_member")
        if isinstance(membership,dict):
            cid=membership.get("chat",{}).get("id")
            if cid in self.groups and membership.get("new_chat_member",{}).get("status") in {"left","kicked"}:
                self.cancel(cid)
                self.db.forget_group(cid)
                self.notices.clear()
            return
        edited="edited_message" in update
        msg=update.get("edited_message") if edited else update.get("message")
        if not isinstance(msg,dict):return
        chat=msg.get("chat",{});cid=chat.get("id");sender=msg.get("from",{});uid=sender.get("id")
        if cid not in self.groups or chat.get("type")!="supergroup":return
        if msg.get("message_auto_delete_timer_changed") or msg.get("chat_shared"):
            self.safe_groups.pop(cid,None)
        if not isinstance(uid,int) or uid<=0 or sender.get("is_bot") or msg.get("sender_chat"):return
        text=msg.get("text") or msg.get("caption")
        if not isinstance(text,str):return
        mid=msg.get("message_id")
        if not isinstance(mid,int) or mid<=0:return
        cmd,query=request(text,self.username)
        thread=msg.get("message_thread_id")
        def reply(s):return self.tg.reply(cid,mid,s,thread)
        if cmd=="memory_off" and not edited:
            self.cancel(cid,uid)
            self.db.forget(cid,uid);self.notices={k:t for k,t in self.notices.items() if k[:2]!=(cid,uid)};reply("Согласие отозвано. Твой поисковый индекс в этом чате удалён.");return
        if cmd=="memory_help" and not edited:reply(NOTICE.replace("365 дней",f"{self.db.retention} дней"));return
        if cmd=="memory_delete" and not edited:
            original=msg.get("reply_to_message") or {}
            if original.get("from",{}).get("id")==uid and isinstance(original.get("message_id"),int):
                self.cancel(cid,uid,original["message_id"])
                self.notices.pop((cid,uid,"memory_voice",original["message_id"]),None)
                self.db.remove(cid,uid,original["message_id"])
                reply("Индекс этого сообщения удалён.")
            else:reply("Ответь командой на своё исходное сообщение.")
            return
        if not self.safe_group(cid):
            self.cancel(cid)
            if cmd and cmd!="ignore" and not edited:reply("Память недоступна. Проверьте тип чата, защиту и видимость истории. /memory_off доступна.")
            self.notices={k:t for k,t in self.notices.items() if k[0]!=cid}
            return
        if msg.get("has_protected_content") or msg.get("forward_origin") or msg.get("is_automatic_forward") or msg.get("via_bot"):
            return
        if cmd and edited:return
        if cmd in {"memory_voice","memory_on","memory_history_on"}:
            now=time.monotonic()
            self.notices={k:v for k,v in self.notices.items() if now-v[0]<600}
            if len(self.notices)>=1024:return
        if cmd == "memory_voice":
            original = msg.get("reply_to_message") or {}
            oid = original.get("message_id")
            if os.environ.get("CHATMEMORY_VOICE_CHAT") != str(cid):
                reply("Распознавание отключено.");return
            if (not self.db.consented(cid,uid) or original.get("from",{}).get("id") != uid
                or original.get("chat",{}).get("id") != cid or not original.get("voice")
                or type(oid) != int or not 0 < oid < mid or type(original.get("date")) != int
                or not 0 <= time.time()-original["date"] <= 600
                or any(k in original for k in ("forward_origin","forward_date","via_bot","sender_chat",
                                                "has_protected_content","is_automatic_forward"))
                or self.db.contains(cid,uid,oid) or self.db.excluded(cid,uid,oid)):
                reply("Нужно /memory_on и своё новое голосовое без пересылки.");return
            now = time.monotonic()
            fid=original["voice"].get("file_unique_id") if isinstance(original["voice"],dict) else None
            if not isinstance(fid,str) or not re.fullmatch("[a-zA-Z0-9_-]{1,256}",fid):return
            key = (cid,uid,cmd,oid)
            if key not in self.notices or now-self.notices[key][0]>300 or self.notices[key][2]!=fid:
                reply(f"Только твой голос и твои данные? Разрешаешь скачать именно эту запись и распознать локальным ИИ TinyASR на сервере владельца для поиска в этом чате? Без обучения, сохранения аудио и текста. Защищённый индекс на {self.db.retention} дней, даты и ссылки видны группе. Для удаления /memory_delete ответом на запись или /memory_off. Если согласен, повтори /memory_voice ответом на ту же запись за 5 минут.")
                self.notices[key] = (now,mid,fid)
                return
            if mid <= self.notices[key][1]:return
            if self.job:
                reply("Распознавание занято. Повтори подтверждение позже.");return
            self.notices.pop(key)
            stop=threading.Event()
            future=self.pool.submit(voice.transcribe,self.tg,dict(original["voice"]),stop)
            self.job=(cid,uid,oid,original["date"],reply,stop,future)
            return
        if cmd in {"memory_on","memory_history_on"}:
            now=time.monotonic()
            key=(cid,uid,cmd)
            if cmd=="memory_history_on" and not self.db.consented(cid,uid):
                reply("Сначала отдельно подтверди /memory_on.");return
            if self.db.consented(cid,uid,history=cmd=="memory_history_on"):
                reply("Согласие уже сохранено. /memory_off — отозвать.");return
            if now-self.notices.get(key,(-100000,0))[0]>600:
                reply(NOTICE.replace("365 дней",f"{self.db.retention} дней")+" Если согласен, повтори /"+cmd+" в течение 10 минут.")
                self.notices[key]=(now,mid);return
            if mid <= self.notices[key][1]:return
            self.notices.pop(key,None)
            self.db.consent(cid,uid,history=cmd=="memory_history_on")
            reply("Согласие сохранено. "+("Разрешён импорт твоих старых сообщений." if cmd=="memory_history_on" else "Индексируются новые сообщения.")+" /memory_off — отозвать.")
        elif cmd in {"memory_find","memory_coverage"}:
            if not self.db.consented(cid,uid):reply("Для доступа к памяти этого чата сначала /memory_help и /memory_on.");return
            now=time.monotonic()
            key=(cid,uid)
            if now-self.last_query.get(key,-10000)<1:return
            self.last_query={k:t for k,t in self.last_query.items() if now-t<60}
            self.last_query[key]=now
            if cmd=="memory_coverage":reply(self.db.coverage(cid));return
            reply(format_result(self.db.search(cid,uid,query),cid))
        elif cmd is None and (not edited or self.db.contains(cid,uid,mid)):
            self.db.put(cid,uid,mid,msg.get("date"),text)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=["run","import","discover"])
    parser.add_argument("--chat",type=int)
    parser.add_argument("--file",type=Path)
    parser.add_argument("--stdin",action="store_true")
    parser.add_argument("--dry-run",action="store_true")
    args=parser.parse_args()
    if args.dry_run and args.mode!="import":parser.error("--dry-run requires import")
    if args.mode=="discover":
        api=Telegram(getpass.getpass("BotFather token: "))
        username=api.call("getMe")["username"]
        print("Send /memory_id@"+username+" in your test supergroup. Waiting (Ctrl+C to cancel).")
        offset=None
        while True:
            params={"timeout":30,"allowed_updates":["message"]}
            if offset is not None:params["offset"]=offset
            for u in api.call("getUpdates",**params):
                m=u.get("message",{});c=m.get("chat",{})
                if (c.get("type")=="supergroup" and valid_group(c.get("id")) and
                    m.get("text","").strip().lower()==("/memory_id@"+username).lower()):
                    print("Supergroup ID:",c["id"]);return
                offset=u["update_id"]+1
    groups,credentials,db=setup()
    bot=None
    try:
        token=(credentials/"telegram").read_text().strip() if credentials else getpass.getpass("BotFather token: ")
        api=Telegram(token)
        me=api.call("getMe")
        bot=Bot(api,db,groups,me["username"])
        if args.mode=="import":
            if args.chat not in groups or bool(args.file)==args.stdin:raise ValueError("Explicit allowed chat and JSON source required")
            if not bot.safe_group(args.chat):raise ValueError("Protected or auto-delete group")
            stats = {}
            origin=os.environ.get(f"CHATMEMORY_ORIGIN_{-args.chat-10**12}")
            import_history(db,args.chat,args.file if args.file else sys.stdin.buffer,stats,
                           dry_run=args.dry_run,origin=int(origin) if origin else None)
            print("Проверка" if args.dry_run else "Импорт",stats)
            if not args.dry_run:print(db.coverage(args.chat))
            return
        if not me.get("can_read_all_group_messages"):
            raise ValueError("Disable Group Privacy in BotFather and re-add bot")
        print("Telegram authenticated; polling started",flush=True)
        offset=None
        while True:
            try:
                params={"timeout":1 if bot.job else 30,"allowed_updates":["message","edited_message","my_chat_member"]}
                if offset is not None:params["offset"]=offset
                db.purge()
                ready=bot.job and bot.job[-1].done()
                updates=api.call("getUpdates",**params)
                for update in updates:
                    bot.handle(update)
                    offset=update["update_id"]+1
                if ready and len(updates)<100:bot.finish_voice()
            except (OSError,ValueError,RuntimeError,sqlite3.Error):
                # Never log exception strings containing endpoints, token, or chat messages.
                print("Temporary polling/processing failure; retrying",file=sys.stderr)
                time.sleep(5)
    finally:
        if bot:bot.close()
        db.close()


if __name__=="__main__":
    try:main()
    except Exception as exc:
        # Redact all details, especially URL from urllib exceptions.
        print("ChatMemory stopped:",type(exc).__name__,file=sys.stderr)
        sys.exit(1)
