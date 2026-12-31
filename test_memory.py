import os
import tempfile
import unittest
import time
import json
import io
from pathlib import Path
from memory import Memory, import_history, msg_link, format_result
from bot import Bot, request
from unittest.mock import patch

A=-1001234567890
B=-1001234567891
DATE=int(time.time())
class FakeTelegram:
    def __init__(self):
        self.sent=[];self.protected=False
    def call(self,method,**kwargs):
        assert method=="getChat"
        return {"id":kwargs["chat_id"],"type":"supergroup","has_visible_history":True,"has_protected_content":self.protected}
    def reply(self,chat,mid,text,thread=None):self.sent.append((chat,mid,text,thread))

def update(chat,user,mid,text,**extra):
    return {"message":{"chat":{"id":chat,"type":"supergroup"},"from":{"id":user},"date":DATE,"message_id":mid,"text":text,**extra}}

class Tests(unittest.TestCase):
    def setUp(self):
        env=patch.dict(os.environ,CHATMEMORY_ORIGIN_1234567890="1451606400",CHATMEMORY_VOICE_CHAT="")
        env.start()
        self.addCleanup(env.stop)
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"test.sqlite"
        self.key=os.urandom(32)
        self.db=Memory(self.path,self.key)
        self.tg=FakeTelegram()
        self.bot=Bot(self.tg,self.db,{A,B},"MemoryBot")
    def tearDown(self):
        self.bot.close();self.db.close();self.tmp.cleanup()
    def test_opt_in_and_query(self):
        self.bot.handle(update(A,1,1,"уникальный текст"))
        self.assertEqual(self.db.search(A,1,"уникальный"),[])
        self.bot.handle(update(A,1,2,"/memory_on"))
        self.assertFalse(self.db.consented(A,1))
        self.bot.handle(update(A,1,20,"/memory_on"))
        self.bot.handle(update(A,1,3,"После праздников выключаем сервер в Стокгольме"))
        self.bot.handle(update(A,1,4,"@MemoryBot какой сервак остановить на праздники"))
        self.assertIn(msg_link(A,3),self.tg.sent[-1][2])
        self.assertNotIn("Стокгольме",self.tg.sent[-1][2])
    def test_partition(self):
        for c in (A,B):self.db.consent(c,1)
        self.db.put(A,1,5,DATE,"суперсекретная фраза")
        self.assertEqual(self.db.search(B,1,"суперсекретная"),[])
        self.bot.handle(update(A-9,1,3,"/memory_on"))
        self.assertFalse(self.db.consented(A-9,1))
    def test_no_consent_no_keyword_data(self):
        self.db.consent(A,1)
        self.assertFalse(self.db.put(A,2,6,DATE,"тайна"))
        self.assertEqual(self.db.search(A,1,"тайна"),[])
    def test_forget(self):
        for u in (1,2):self.db.consent(A,u)
        self.db.put(A,1,5,DATE,"цветы")
        self.db.put(A,2,6,DATE,"цветы")
        self.bot.handle(update(A,1,7,"/memory_off"))
        self.assertEqual([x["id"] for x in self.db.search(A,2,"цветы")],[6])
        self.assertEqual(self.db.search(A,1,"цветы"),[])
    def test_import_only_consented_history(self):
        self.db.consent(A,1,history=True);self.db.consent(A,2)
        p=Path(self.tmp.name)/"export.json"
        data={"id":1234567890,"type":"private_supergroup","messages":[
            {"type":"message","from_id":"user1","id":9,"date_unixtime":str(DATE),"text":["План ",{"type":"bold","text":"проекта"}]},
            {"type":"message","from_id":"user2","id":10,"date_unixtime":str(DATE),"text":"План"},
            {"type":"message","from_id":"user1","id":11,"date_unixtime":str(DATE),"text":"План","forwarded_from":"someone"}]}
        p.write_text(json.dumps(data))
        self.assertEqual(import_history(self.db,A,p,origin=1451606400),(1,2))
        self.assertEqual(import_history(self.db,A,p,origin=1451606400),(0,3))
        self.assertEqual([x["id"] for x in self.db.search(A,1,"план")],[9])
        with self.assertRaises(ValueError):import_history(self.db,B,p)
    def test_stream_import(self):
        self.db.consent(A,1,history=True)
        data={"id":1234567890,"type":"private_supergroup","messages":[{"type":"message","from_id":"user1","id":43,"date_unixtime":str(DATE),"text":"streamed archive"}]}
        self.assertEqual(import_history(self.db,A,io.BytesIO(json.dumps(data).encode()),origin=1451606400),(1,0))
        self.assertEqual(self.db.search(A,1,"streamed")[0]["id"],43)
        self.assertFalse(any(p.suffix==".json" for p in Path(self.tmp.name).iterdir()))
    def test_no_plaintext_persistence(self):
        self.db.consent(A,1)
        self.db.put(A,1,1234567,DATE,"superuniqueplaintextcanary")
        raw=self.path.read_bytes()
        self.assertNotIn(b"superuniqueplaintextcanary",raw)
        self.assertNotIn(b"1234567",raw)
        self.assertEqual(self.path.stat().st_mode & 0o777,0o600)
        with self.assertRaises(ValueError):Memory(self.path,os.urandom(32))
    def test_edit_unknown_old_message(self):
        self.db.consent(A,1)
        u=update(A,1,9,"sensitiveoldmsg")
        self.bot.handle({"edited_message":u["message"]})
        self.assertEqual(self.db.search(A,1,"sensitiveoldmsg"),[])
    def test_edit_replaces(self):
        self.db.consent(A,1)
        self.bot.handle(update(A,1,9,"яблоко"))
        u=update(A,1,9,"апельсин")
        self.bot.handle({"edited_message":u["message"]})
        self.assertEqual(self.db.search(A,1,"яблоко"),[])
        self.assertEqual(self.db.search(A,1,"апельсин")[0]["id"],9)
    def test_protected(self):
        self.tg.protected=True;self.db.consent(A,1)
        self.bot.handle(update(A,1,1,"пароль"))
        self.assertEqual(self.db.search(A,1,"пароль"),[])
    def test_forwarded_skipped(self):
        self.db.consent(A,1)
        self.bot.handle(update(A,1,1,"скрытый",forward_origin={"type":"user"}))
        self.assertEqual(self.db.search(A,1,"скрытый"),[])
    def test_typo(self):
        self.db.consent(A,1);self.db.put(A,1,14,DATE,"документация для установки")
        self.assertEqual(self.db.search(A,1,"докумнтация")[0]["id"],14)
    def test_request(self):
        self.assertEqual(request("/memory_find@OtherBot hi","MemoryBot"),("ignore",""))
        self.assertEqual(request("@MemoryBot foo","MemoryBot"),("memory_find","foo"))
        self.assertEqual(request("foo @MemoryBot","MemoryBot"),(None,""))
    def test_purge(self):
        self.db.consent(A,1);self.db.put(A,1,1,DATE,"expiry")
        self.db.db.execute("UPDATE messages SET expires=0");self.db.db.commit()
        self.assertEqual(self.db.search(A,1,"expiry"),[])
    def test_group_removal(self):
        self.db.consent(A,1);self.db.put(A,1,1,DATE,"secret")
        self.bot.handle({"my_chat_member":{"chat":{"id":A},"new_chat_member":{"status":"kicked"}}})
        self.assertFalse(self.db.consented(A,1))
    def test_tamper_fails_closed(self):
        self.db.consent(A,1);self.db.put(A,1,1,DATE,"tamper")
        self.db.db.execute("UPDATE messages SET payload=zeroblob(length(payload))");self.db.db.commit()
        with self.assertRaises(ValueError):self.db.search(A,1,"tamper")
    def test_delete_own_only(self):
        self.db.consent(A,1);self.db.consent(A,2);self.db.put(A,2,1,DATE,"findme")
        self.bot.handle(update(A,1,5,"/memory_delete",reply_to_message={"from":{"id":2},"message_id":1}))
        self.assertTrue(self.db.search(A,1,"findme"))
        self.bot.handle(update(A,2,6,"/memory_delete",reply_to_message={"from":{"id":2},"message_id":1}))
        self.assertFalse(self.db.search(A,1,"findme"))

    def test_history_dates_and_exclusion(self):
        self.db.consent(A,1,True)
        item=dict(type="message",from_id="user1",id=74,date_unixtime="1451606400",text="ракета полет")
        def load(stats=None):
            data=dict(id=1234567890,type="private_supergroup",messages=[item,item])
            return import_history(self.db,A,io.BytesIO(json.dumps(data).encode()),stats,origin=1451606400)
        stats={}
        self.assertEqual(load(stats),(1,1))
        self.assertEqual(stats,dict(total=2,eligible=2,loaded=1,skipped=1,duplicates=1,excluded=0,first="2016-01-01",last="2016-01-01"))
        self.db.put(A,1,75,1451692800,"ракета полет")
        self.bot.handle(update(A,1,76,"@MemoryBot ракета с:2016-01-01 по:2016-01-01"))
        self.assertIn(msg_link(A,74),self.tg.sent[-1][2])
        self.assertNotIn(msg_link(A,75),self.tg.sent[-1][2])
        self.assertEqual(len(self.db.search(A,1,"ракета")),2)
        self.assertIn("2016-01-01 — 2016-01-02",self.db.coverage(A))
        self.assertFalse(self.db.search(A,1,"ракета по:2016-02-31"))
        self.assertFalse(self.db.search(A,1,"ракета вулкан"))
        self.db.remove(A,1,74)
        self.assertEqual(load(),(0,2))
        self.db.forget(A,1)
        self.assertEqual(load(),(0,2))
        self.assertNotIn("2016",self.db.coverage(A))

    def test_bad_history(self):
        self.db.consent(A,1,True)
        for raw in [b"{",b"[]",b'{"id":1234567890,"type":"public_supergroup","messages":[]}']:
            with self.assertRaises(ValueError):import_history(self.db,A,io.BytesIO(raw))
        items=[dict(id=13,from_id="user1",text="canary",type="message",date_unixtime=d)
               for d in (True,0,1.1,None,"bad",DATE+86400)]
        raw=json.dumps(dict(id=1234567890,type="private_supergroup",messages=items)).encode()
        self.assertEqual(import_history(self.db,A,io.BytesIO(raw),origin=1451606400),(0,6))

    def test_replay_and_visibility(self):
        first=update(A,1,11,"/memory_on")
        self.bot.handle(first)
        self.bot.handle(first)
        self.assertFalse(self.db.consented(A,1))
        self.bot.handle(update(A,1,12,"/memory_on"))
        self.bot.handle(update(A,1,13,"<script>alert(123)</script>"))
        self.bot.handle(update(A,1,14,"/memory_find <script>"))
        self.assertNotIn("<script>",self.tg.sent[-1][2])
        self.tg.protected=True
        self.bot.handle(update(A,1,15,"не индексировать"))
        self.assertFalse(self.db.contains(A,1,15))

    def test_voice_scope(self):
        from unittest.mock import patch
        self.db.consent(A,1)
        self.db.consent(A,2)
        original=update(A,1,8,None,voice={"duration":1,"file_unique_id":"test"})["message"]
        def ask(mid,uid=1):
            self.bot.handle(update(A,uid,mid,"/memory_voice",reply_to_message=original))
        with patch("voice.transcribe",return_value="транскрипция") as worker, patch.dict(os.environ,CHATMEMORY_VOICE_CHAT=""):
            ask(9)
            os.environ["CHATMEMORY_VOICE_CHAT"]=str(A)
            ask(10,2);ask(11,2);ask(12);ask(12)
            worker.assert_not_called()
            ask(13)
            self.bot.job[-1].result(timeout=2)
            self.bot.finish_voice()
            worker.assert_called_once()
            self.assertTrue(self.db.search(A,2,"транскрипция"))
            self.assertNotIn("транскрипция",str(self.tg.sent))
            self.bot.handle(update(A,1,14,"/memory_off"))
            self.assertFalse(self.db.search(A,2,"транскрипция"))

    def test_voice_bounds(self):
        import voice
        from unittest.mock import Mock,patch
        api=Mock()
        note=dict(duration=1,file_size=64,mime_type="audio/ogg",file_id="abc",file_unique_id="test")
        with voice.SLOT:
            self.assertEqual(voice.transcribe(api,note),"")
        with patch.object(voice,"ROOT",Path(self.tmp.name)):
            self.assertFalse(voice.transcribe(api,note))
        with patch("voice.command",return_value=["worker"]):
            for bad in [dict(duration=11),dict(file_size=voice.CAP+1),dict(file_id=";exit")]:
                self.assertFalse(voice.transcribe(api,{**note,**bad}))
            api.call.assert_not_called()
            api.call.return_value=dict(file_unique_id="test",file_path="voice/../../bad.oga",file_size=64)
            self.assertFalse(voice.transcribe(api,note))
            api.opener.open.assert_not_called()

    def test_generated_ogg(self):
        import subprocess,shutil,voice
        from unittest.mock import Mock,patch
        if not shutil.which("ffmpeg"):self.skipTest("optional local encoder")
        data=subprocess.check_output(["ffmpeg","-loglevel","error","-f","lavfi","-i",
            "sine=frequency=440:duration=0.1","-c:a","libopus","-f","ogg","-"])
        api=Mock(base="https://api.telegram.org/botfixture/")
        api.call.return_value=dict(file_unique_id="test",file_path="voice/file_42.oga",file_size=len(data))
        api.opener.open.return_value=io.BytesIO(data)
        note=dict(duration=1,file_size=len(data),mime_type="audio/ogg",file_id="abc",file_unique_id="test")
        def run(argv,raw,output,stop):
            self.assertEqual(raw,data)
            output.write(b'[{"text":"fixture"}]')
            return True
        with patch("voice.command",return_value=["worker"]), patch("voice.run_worker",side_effect=run), \
                patch("voice.os.memfd_create",create=True,side_effect=lambda name:os.open(self.path.parent/"fake",os.O_CREAT|os.O_RDWR,0o600)):
            self.assertEqual(voice.transcribe(api,note),"fixture")

    def test_import_entry(self):
        import bot
        from unittest.mock import patch,Mock
        api=Mock()
        api.call.side_effect=[{"username":"MemoryBot"},{"id":A,"type":"supergroup","has_visible_history":True}]
        self.db.consent(A,1,True)
        src=Path(self.tmp.name)/"fixture.json"
        src.write_text(json.dumps(dict(id=1234567890,type="private_supergroup",messages=[
            dict(id=19,type="message",date_unixtime="1451606400",text="privatecanary",from_id="user1")])))
        with patch("bot.setup",return_value=({A},None,self.db)), patch("bot.Telegram",return_value=api), \
                patch("bot.getpass.getpass",return_value="fixture"), patch("sys.stdout",new_callable=io.StringIO) as log, \
                patch("sys.argv",["bot.py","import","--chat",str(A),"--file",str(src)]):
            bot.main()
            self.assertIn("2016-01-01",log.getvalue())
            self.assertNotIn("privatecanary",log.getvalue())
        self.db=Memory(self.path,self.key)
        self.assertTrue(self.db.search(A,1,"privatecanary"))

    def test_beyond_five_thousand(self):
        # Put the oldest entry last in blind-tag sort order.
        db=Memory(":memory:",self.key)
        try:
            db.consent(A,1)
            ids=sorted(range(1,5002),key=lambda mid:db.tag("id",f"{A}:{mid}"))
            for mid in ids:
                db.put(A,1,mid,1451606400 if mid==ids[-1] else DATE,"ab")
            self.assertEqual(db.search(A,1,"ab по:2016-01-01")[0]["id"],ids[-1])
        finally:db.close()

    def test_sandbox_args(self):
        import voice,stat
        with patch("voice.sys.platform","linux"),patch("voice.os.access",return_value=True), \
                patch.dict(os.environ,CHATMEMORY_WORKER_SHA256="0"*64), \
                patch.object(Path,"lstat") as info, patch("voice.verify") as verify:
            info.return_value.st_uid=0
            info.return_value.st_mode=stat.S_IFDIR|0o755
            argv=voice.command()
            self.assertEqual(verify.call_count,3)
            for arg in ("--unshare-all","--disable-userns","--cpu=5:5","--as=209715200:209715200","--fsize=16384:16384","--remount-ro"):
                self.assertIn(arg,argv)
            info.return_value.st_mode=stat.S_IFDIR|0o777
            with self.assertRaises(ValueError):voice.command()

    def test_run_entry(self):
        import bot
        from unittest.mock import patch,Mock
        api=Mock()
        api.call.side_effect=[{"username":"MemoryBot","can_read_all_group_messages":True},
            [update(A,1,7,"/memory_find ракета")|{"update_id":8}],
            {"type":"supergroup","id":A,"has_visible_history":True},KeyboardInterrupt]
        self.db.consent(A,1)
        self.db.put(A,1,6,DATE,"ракета")
        with patch("bot.setup",return_value=({A},None,self.db)), patch("bot.Telegram",return_value=api), \
                patch("bot.getpass.getpass",return_value="fixture"), patch("sys.stdout",new_callable=io.StringIO), \
                patch("sys.argv",["bot.py","run"]), self.assertRaises(KeyboardInterrupt):
            bot.main()
        self.db=Memory(self.path,self.key)
        self.assertIn(msg_link(A,6),api.reply.call_args.args[2])

    def test_hidden_and_unknown_visibility(self):
        self.db.consent(A,1)
        self.db.put(A,1,1,DATE,"fixture")
        for flags in ({},{"has_visible_history":False},
                      {"has_visible_history":True,"linked_chat_id":B},
                      {"has_visible_history":True,"username":"publicfixture"}):
            self.bot.safe_groups.clear()
            with patch.object(self.tg,"call",return_value=dict(id=A,type="supergroup",**flags)):
                self.bot.handle(update(A,1,3,"/memory_find fixture"))
                self.assertNotIn("t.me",self.tg.sent[-1][2])
                self.bot.handle(update(A,1,4,"новое"))
                self.assertFalse(self.db.contains(A,1,4))
        self.bot.handle(update(A,1,5,"/memory_off"))
        self.assertFalse(self.db.consented(A,1))

    def test_migration_and_preview(self):
        self.db.consent(A,1,True)
        msg=dict(id=7,date_unixtime="1451606401",from_id="user1",type="message",text="ракета")
        marker=dict(id=3,date_unixtime="1451606400",type="service",action="migrate_from_group")
        def export(items):
            return io.BytesIO(json.dumps(dict(id=1234567890,type="private_supergroup",messages=items)).encode())
        with self.assertRaises(ValueError):import_history(self.db,A,export([msg]))
        with self.assertRaises(ValueError):
            import_history(self.db,A,export([dict(marker,action="migrate_to_supergroup"),msg]))
        items=[dict(msg,text="старое"),marker,dict(msg,id=2),dict(msg,id=8,date_unixtime="1451606399"),
               dict(msg,id=9,date_unixtime=str(DATE+3600)),msg,msg]
        stats={}
        self.assertEqual(import_history(self.db,A,export(items),stats,dry_run=True),(0,6))
        self.assertEqual((stats["would_load"],stats["duplicates"],stats["first"]),(1,1,"2016-01-01"))
        self.assertFalse(self.db.contains(A,1,7))
        self.assertEqual(import_history(self.db,A,export(items)),(1,6))
        self.assertFalse(self.db.search(A,1,"старое"))
        self.assertEqual(self.db.search(A,1,"ракета")[0]["id"],7)
        self.assertEqual(import_history(self.db,A,export(items)),(0,7))

    def test_binary_and_model_tamper(self):
        import voice,hashlib,stat
        from types import SimpleNamespace
        for name in ("worker","asr","vad"):
            path=Path(self.tmp.name)/name
            path.write_bytes(b"synthetic")
            pin=hashlib.sha256(path.read_bytes()).hexdigest()
            info=SimpleNamespace(st_mode=stat.S_IFREG|0o644,st_uid=0,st_size=9)
            with patch.object(Path,"lstat",return_value=info):
                voice.verify(path,pin)
                path.write_bytes(b"corrupted")
                with self.assertRaises(ValueError):voice.verify(path,pin)
                info.st_mode=stat.S_IFLNK|0o777
                with self.assertRaises(ValueError):voice.verify(path,pin)

    def test_cancel_during_voice_and_keep_searching(self):
        import threading
        self.db.consent(A,1)
        self.db.consent(B,1)
        self.db.put(A,1,1,DATE,"ракета")
        original=update(A,1,8,None,voice={"file_unique_id":"test"})["message"]
        started=threading.Event()
        def worker(api,note,stop):
            started.set()
            stop.wait(3)
            return "утечка"
        def ask(mid,chat=A):
            self.bot.handle(update(chat,1,mid,"/memory_voice",reply_to_message=original))
        with patch.dict(os.environ,CHATMEMORY_VOICE_CHAT=str(A)),patch("voice.transcribe",side_effect=worker):
            ask(10,B);ask(11,B)
            self.assertIsNone(self.bot.job)
            ask(12)
            original["voice"]["file_unique_id"]="replaced"
            ask(13)
            self.assertIsNone(self.bot.job)
            ask(14)
            self.assertTrue(started.wait(1))
            self.bot.handle(update(A,1,15,"/memory_find ракета"))
            self.assertIn(msg_link(A,1),self.tg.sent[-1][2])
            self.bot.handle(update(B,1,16,"/memory_off"))
            self.assertFalse(self.bot.job[-2].is_set())
            self.bot.handle(update(A,1,17,"/memory_off"))
            self.assertTrue(self.bot.job[-2].is_set())
            self.db.consent(A,1)
            self.bot.job[-1].result(timeout=1)
            self.bot.finish_voice()
            self.assertFalse(self.db.contains(A,1,8))

    def test_finished_voice_revalidation(self):
        self.db.consent(A,1)
        original=update(A,1,8,None,voice={"file_unique_id":"test"})["message"]
        with patch.dict(os.environ,CHATMEMORY_VOICE_CHAT=str(A)),patch("voice.transcribe",return_value="fixture"):
            for mid in (9,10):
                self.bot.handle(update(A,1,mid,"/memory_voice",reply_to_message=original))
            self.bot.job[-1].result(timeout=1)
            self.tg.protected=True
            self.bot.finish_voice()
            self.assertFalse(self.db.contains(A,1,8))

    def test_worker_failure_and_cancel(self):
        import voice,threading,sys,subprocess
        stop=threading.Event()
        with tempfile.TemporaryFile() as output:
            self.assertFalse(voice.run_worker([sys.executable,"-I","-S","-c","raise SystemExit(4)"],b"",output,stop))
            timer=threading.Timer(0.1,stop.set)
            timer.start()
            try:
                start=time.monotonic()
                self.assertFalse(voice.run_worker([sys.executable,"-I","-S","-c","import time;time.sleep(5)"],b"",output,stop))
                self.assertLess(time.monotonic()-start,2)
            finally:timer.join()

    def test_preview_cli_no_write(self):
        import bot
        from unittest.mock import Mock
        api=Mock()
        api.call.side_effect=[{"username":"MemoryBot"},{"id":A,"type":"supergroup","has_visible_history":True}]
        self.db.consent(A,1,True)
        raw=json.dumps(dict(id=1234567890,type="private_supergroup",messages=[
            dict(id=19,type="message",date_unixtime="1451606400",text="privatecanary",from_id="user1")])).encode()
        with patch("bot.setup",return_value=({A},None,self.db)), patch("bot.Telegram",return_value=api), \
                patch("bot.getpass.getpass",return_value="fixture"), patch("sys.stdout",new_callable=io.StringIO) as log, \
                patch("sys.stdin",Mock(buffer=io.BytesIO(raw))), \
                patch("sys.argv",["bot.py","import","--chat",str(A),"--stdin","--dry-run"]):
            bot.main()
            self.assertIn("'would_load': 1",log.getvalue())
            self.assertNotIn("privatecanary",log.getvalue())
        self.db=Memory(self.path,self.key)
        self.assertFalse(self.db.contains(A,1,19))

    def test_audio_truncation_overflow_and_output(self):
        import voice
        from unittest.mock import Mock
        raw=b"OggS"+bytes(24)+b"OpusHead"+bytes(10)
        api=Mock(base="https://api.telegram.org/botfixture/")
        api.call.return_value=dict(file_unique_id="other",file_path="voice/file_9.oga",file_size=len(raw))
        note=dict(duration=1,file_size=len(raw),mime_type="audio/ogg",file_id="abc",file_unique_id="test")
        with patch("voice.command",return_value=["worker"]),patch("voice.run_worker") as worker:
            self.assertFalse(voice.transcribe(api,note))
            api.opener.open.assert_not_called()
            api.call.return_value["file_unique_id"]="test"
            for bad in (raw[:-1],raw+b"x",b"x"*len(raw)):
                stream=io.BytesIO(bad)
                api.opener.open.return_value=stream
                self.assertFalse(voice.transcribe(api,note))
                self.assertTrue(stream.closed)
            worker.assert_not_called()
            for payload in (b"not-json",b"x"*16385,b'[{"text":"bad\\nline"}]'):
                def emit(argv,data,output,stop):
                    output.write(payload)
                    return True
                worker.side_effect=emit
                api.opener.open.return_value=io.BytesIO(raw)
                with patch("voice.os.memfd_create",create=True,side_effect=lambda name:os.open(self.path.parent/"synthetic",os.O_CREAT|os.O_TRUNC|os.O_RDWR,0o600)):
                    self.assertFalse(voice.transcribe(api,note))
            self.assertEqual(worker.call_count,3)

if __name__=="__main__":unittest.main()
