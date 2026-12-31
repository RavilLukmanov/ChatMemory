"""Private, opt-in Telegram memory. No plaintext message contents persisted."""
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import itertools
from pathlib import Path

from crypto import AESGCM
WORDS = re.compile(r"[а-яёa-z0-9]+", re.I)
STOP = set("а и в во на не я мы ты вы он она они что как где когда какой какие это тот то по за из у с со к для о об ли бы уже еще там тут был была было были про мне надо нужно скажи вспомни найди обсуждали".split())
ALIASES = [
    "сервер сервак vps vds хостинг инстанс ec2",
    "выключить отключить остановить выключение остановка стоп",
    "включить запустить запуск старт",
    "стоимость цена тариф оплата платеж расход бюджет",
    "ошибка сбой баг поломка проблема авария",
    "праздник каникулы выходной",
    "обновить обновление апдейт актуализировать",
    "документация инструкция руководство мануал гайд",
    "переписка чат сообщение разговор обсуждение",
    "бэкап резерв копия backup",
    "мак mac macbook макбук ноутбук",
    "скидка промокод купон",
]
def norm(w):
    w = w.lower().replace("ё", "е")
    if not re.fullmatch("[а-я]+",w):return w
    # Lightweight, conservative Russian suffix normalizer (not a semantic model).
    for tail in ("иями","ями","ами","ого","ему","ому","ыми","ими","ение","ания","ений","овать","ывать","ивать","иться","аться","ешь","ете","ите","ать","ять","ить","уть","лась","лись","лось","али","или","ели","ала","ила","ела","ов","ев","ам","ям","ах","ях","ом","ем","ий","ый","ой","ая","яя","ое","ее","ые","ие","ую","юю","ы","и","а","я","у","ю","е","о","ь"):
        if w.endswith(tail) and len(w)-len(tail)>=3:
            return w[:-len(tail)]
    return w

ALIAS = {norm(w): f"alias{i}" for i, words in enumerate(ALIASES) for w in words.split()}

def lex(text):
    return [norm(w) for w in WORDS.findall(text.lower().replace("ё","е")) if w not in STOP and 2 <= len(w) <= 64]

def grams(word):
    if len(word) < 4:
        return set()
    padded = "^" + word + "$"
    return {padded[i:i+3] for i in range(len(padded)-2)}

def tokens(text):
    result = set()
    text = re.sub(r"https?://\S+|[A-Za-z0-9_-]{32,}|\b[A-Z0-9_]*(?:TOKEN|PASSWORD|SECRET|API_KEY)[A-Z0-9_]*\s*[:=]\s*\S+", " ", text, flags=re.I)
    for word in lex(text):
        result.add("w:" + word)
        if word in ALIAS: result.add("a:" + ALIAS[word])
        result.update("g:" + g for g in grams(word))
    return result

def valid_group(group):
    return isinstance(group, int) and not isinstance(group, bool) and -10**15 < group < -1000000000000

def msg_link(group, mid):
    if not valid_group(group) or not isinstance(mid, int) or not 0 < mid < 2**31:
        raise ValueError("Invalid group or message ID")
    return f"https://t.me/c/{-group-10**12}/{mid}"

def format_result(rows, group):
    if not rows:
        return "Недостаточно совпадений. Проверь слова и даты или /memory_coverage."
    return "Возможные совпадения по словам, проверь источники в Telegram:\n" + "\n".join(
        f"{i}. {dt.datetime.fromtimestamp(row['date'], dt.timezone.utc).strftime('%d.%m.%Y %H:%M')} UTC — {msg_link(group, row['id'])}"
        for i,row in enumerate(rows,1)
    )

class Memory:
    def __init__(self, path, key, retention=365):
        if len(key)!=32 or not 1<=retention<=3650: raise ValueError("Invalid storage settings")
        self.mac=hmac.digest(key,b"chatmemory index v1","sha256")
        self.aead=AESGCM(hmac.digest(key,b"chatmemory payload v1","sha256"))
        self.retention=retention
        p=Path(path)
        if str(path)!=":memory:":
            p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            if p.is_symlink(): raise ValueError("Database cannot be a symlink")
            fd=os.open(p,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
            os.fchmod(fd,0o600);os.close(fd)
        self.db=sqlite3.connect(path)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v BLOB NOT NULL);
          CREATE TABLE IF NOT EXISTS consent(chat BLOB, author BLOB, history INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat,author));
          CREATE TABLE IF NOT EXISTS excluded(chat BLOB, author BLOB, msg BLOB, PRIMARY KEY(chat,author,msg),
            FOREIGN KEY(chat,author) REFERENCES consent(chat,author) ON DELETE CASCADE);
          CREATE TABLE IF NOT EXISTS messages(chat BLOB, msg BLOB, author BLOB, payload BLOB NOT NULL, expires INTEGER NOT NULL,
            PRIMARY KEY(chat,msg), FOREIGN KEY(chat,author) REFERENCES consent(chat,author) ON DELETE CASCADE);
          CREATE TABLE IF NOT EXISTS terms(chat BLOB, token BLOB, msg BLOB, PRIMARY KEY(chat,token,msg),
            FOREIGN KEY(chat,msg) REFERENCES messages(chat,msg) ON DELETE CASCADE);
          CREATE INDEX IF NOT EXISTS terms_msg ON terms(chat,msg);
          CREATE INDEX IF NOT EXISTS messages_author ON messages(chat,author);
          CREATE INDEX IF NOT EXISTS messages_expiry ON messages(expires);
        """)
        check=hmac.digest(self.mac,b"database-key-check","sha256")
        old=self.db.execute("SELECT v FROM meta WHERE k='keycheck'").fetchone()
        if old is not None and not hmac.compare_digest(old[0],check):
            self.db.close();self.aead.close();raise ValueError("Wrong storage key")
        self.db.execute("INSERT OR IGNORE INTO meta VALUES('keycheck',?)",(check,));self.db.commit()

    def tag(self,kind,value):
        return hmac.digest(self.mac,(kind+":"+str(value)).encode(),"sha256")
    def scope(self,chat,user):
        if not valid_group(chat) or not isinstance(user,int) or user<=0:
            raise ValueError("Invalid Telegram IDs")
        return self.tag("chat",chat), self.tag("author",f"{chat}:{user}")
    def consent(self,chat,user,history=False):
        c,a=self.scope(chat,user)
        with self.db:
            self.db.execute("INSERT INTO consent VALUES(?,?,?) ON CONFLICT(chat,author) DO UPDATE SET history=MAX(history,excluded.history)",(c,a,int(history)))
    def consented(self,chat,user,history=False):
        c,a=self.scope(chat,user)
        row=self.db.execute("SELECT history FROM consent WHERE chat=? AND author=?",(c,a)).fetchone()
        return row is not None and (not history or bool(row[0]))
    def forget(self,chat,user):
        c,a=self.scope(chat,user)
        with self.db:
            self.db.execute("DELETE FROM consent WHERE chat=? AND author=?",(c,a))
    def forget_group(self,chat):
        if not valid_group(chat):raise ValueError("Bad chat")
        with self.db:self.db.execute("DELETE FROM consent WHERE chat=?",(self.tag("chat",chat),))
    def purge(self):
        with self.db:self.db.execute("DELETE FROM messages WHERE expires<=?",(int(time.time()),))
    def contains(self,chat,user,mid):
        c,a=self.scope(chat,user)
        m=self.tag("id",f"{chat}:{mid}")
        return self.db.execute("SELECT 1 FROM messages WHERE chat=? AND msg=? AND author=?",(c,m,a)).fetchone() is not None
    def excluded(self,chat,user,mid):
        c,a=self.scope(chat,user)
        m=self.tag("id",f"{chat}:{mid}")
        return self.db.execute("SELECT 1 FROM excluded WHERE chat=? AND author=? AND msg=?",(c,a,m)).fetchone() is not None
    def remove(self,chat,user,mid):
        c,a=self.scope(chat,user); m=self.tag("id",f"{chat}:{mid}")
        with self.db:
            if self.consented(chat,user):
                self.db.execute("INSERT OR IGNORE INTO excluded VALUES(?,?,?)",(c,a,m))
            self.db.execute("DELETE FROM messages WHERE chat=? AND msg=? AND author=?",(c,m,a))
    def put(self,chat,user,mid,date,text,history=False):
        if not self.consented(chat,user,history):return False
        if type(mid)!=int or not 0<mid<2**31 or type(date)!=int or not 1375315200<=date<=int(time.time())+60:
            return False
        c,a=self.scope(chat,user); m=self.tag("id",f"{chat}:{mid}")
        if not isinstance(text,str) or len(text)>16384:return False
        if self.excluded(chat,user,mid):
            return False
        ts=tokens(text)
        nonce=secrets.token_bytes(12)
        # Raw content is not retained. Only protected term tags and encrypted link metadata.
        payload=nonce+self.aead.encrypt(nonce,json.dumps({"id":mid,"date":date}).encode(),c+m+a)
        with self.db:
            prior=self.db.execute("SELECT author FROM messages WHERE chat=? AND msg=?",(c,m)).fetchone()
            if prior is not None and (prior[0]!=a or history):return False
            self.db.execute("DELETE FROM messages WHERE chat=? AND msg=?",(c,m))
            if not ts:return False
            self.db.execute("INSERT INTO messages VALUES(?,?,?,?,?)",(c,m,a,payload,int(time.time())+self.retention*86400))
            self.db.executemany("INSERT INTO terms VALUES(?,?,?)",[(c,self.tag("term",c.hex()+":"+t),m) for t in ts])
        return True
    def search(self,chat,user,query,limit=5):
        if not self.consented(chat,user):return []
        if not isinstance(query,str) or len(query)>500:return []
        start,end = 0,2**40
        terms = []
        try:
            for part in query.split():
                if part.startswith(("с:", "по:")):
                    day = dt.date.fromisoformat(part.split(":",1)[1])
                    stamp = (day-dt.date(1970,1,1)).days*86400
                    if part.startswith("с:"):start=stamp
                    else:end=stamp+86400
                else:terms.append(part)
        except ValueError:
            return []
        words=list(dict.fromkeys(lex(" ".join(terms))))
        if not words or len(words)>12 or start>=end:return []
        c,_=self.scope(chat,user)
        self.purge()
        def tag(t):return self.tag("term",c.hex()+":"+t)
        patterns=[]
        wanted=set()
        for w in words:
            exact=tag("w:"+w)
            alias=tag("a:"+ALIAS[w]) if w in ALIAS else None
            g={tag("g:"+x) for x in grams(w)}
            patterns.append((exact,alias,g))
            wanted.update(g|{exact})
            if alias:wanted.add(alias)
        # Stream sorted blind tags, keeping only one message and top K in Python.
        marks=",".join("?" for _ in wanted)
        rows=self.db.execute(f"SELECT msg,token FROM terms WHERE chat=? AND token IN ({marks}) ORDER BY msg",
                             (c,*wanted))
        ranked=[]
        for m,group in itertools.groupby(rows,lambda r:r[0]):
            hits={r[1] for r in group}
            score=matched=0
            for exact,alias,g in patterns:
                n=len(g & hits)
                if exact in hits:score+=5
                elif alias in hits:score+=3
                elif n>=3 and n>=0.65*len(g):score+=1
                else:continue
                matched+=1
            if matched*2<=len(words):continue
            a,blob=self.db.execute("SELECT author,payload FROM messages WHERE chat=? AND msg=?",(c,m)).fetchone()
            value=json.loads(self.aead.decrypt(blob[:12],blob[12:],c+m+a))
            if start<=value["date"]<end:
                ranked.append((score,value["date"],value))
                ranked.sort(key=lambda t:(t[0],t[1]),reverse=True)
                del ranked[max(1,min(10,limit)):]
        return [r[2] for r in ranked]

    def coverage(self,chat):
        self.purge()
        c=self.tag("chat",chat)
        count=0
        first,last=2**40,0
        for m,a,blob in self.db.execute("SELECT msg,author,payload FROM messages WHERE chat=?",(c,)):
            stamp=json.loads(self.aead.decrypt(blob[:12],blob[12:],c+m+a))["date"]
            first,last=min(first,stamp),max(last,stamp)
            count+=1
        def day(t):return dt.datetime.fromtimestamp(t,dt.timezone.utc).date()
        span=f", {day(first)} — {day(last)} UTC" if count else ""
        return f"В индексе {count}{span}. Возможны пропуски из-за экспорта, согласий, удаления и срока хранения."

    def close(self):
        self.db.close()
        self.aead.close()

def import_history(memory,chat,path,stats=None,*,dry_run=False,origin=None):
    """Single Telegram Desktop supergroup JSON, only individually opted-in historical authors."""
    cap=64*1024*1024
    if hasattr(path,"read"):
        raw=path.read(cap+1)
    else:
        p=Path(path)
        if p.stat().st_size>cap:raise ValueError("Export exceeds 64 MiB")
        with p.open("rb") as stream:raw=stream.read(cap+1)
    if len(raw)>cap:raise ValueError("Export exceeds 64 MiB")
    obj=json.loads(raw.decode("utf-8"))
    # Telegram stores supergroup ID without Bot API -100 prefix.
    bare=str(-chat-10**12)
    if not isinstance(obj,dict) or obj.get("type") !="private_supergroup" or str(obj.get("id"))!=bare or not valid_group(chat):
        raise ValueError("Export does not match configured supergroup")
    messages=obj.get("messages")
    if not isinstance(messages,list):raise ValueError("Invalid Telegram export")
    # A Telegram Desktop export may mix old basic-group IDs with channel IDs.
    # Require a per-peer confirmed first safe timestamp, or an in-file transition.
    markers=[(i,m) for i,m in enumerate(messages) if isinstance(m,dict)
             and m.get("action") in ("migrate_from_group","migrate_to_supergroup",
                                     "migrate_from_chat","migrate_to_channel","create_channel")]
    boundary=-1
    minimum=0
    if markers:
        boundary,marker=markers[-1]
        if (marker.get("type")!="service" or marker.get("action") not in ("migrate_from_group","create_channel")
            or type(marker.get("id"))!=int or not 0<marker["id"]<2**31
            or not re.fullmatch("[0-9]{10}",str(marker.get("date_unixtime","")))):
            raise ValueError("Unverified migration")
        minimum=marker["id"]
        stamp=int(marker["date_unixtime"])
        if not 1375315200<=stamp<=time.time():raise ValueError("Invalid origin")
        origin=max(origin or 0,stamp)
    if type(origin)!=int or not 1375315200<=origin<=time.time():
        raise ValueError("Confirmed supergroup origin required")
    inserted=skipped=eligible=duplicates=excluded=0
    seen=set()
    earliest=latest=None
    for pos,m in enumerate(messages):
        if pos<=boundary:
            skipped+=1;continue
        if not isinstance(m,dict) or m.get("type")!="message" or any(k in m for k in ("forwarded_from","saved_from","via_bot","ttl_seconds","has_protected_content","forwarded_from_id")):
            skipped+=1;continue
        match=re.fullmatch(r"user([0-9]+)",str(m.get("from_id","")))
        if not match:skipped+=1;continue
        text=m.get("text")
        if isinstance(text,list):
            text="".join(x if isinstance(x,str) else x.get("text","") if isinstance(x,dict) and isinstance(x.get("text"),str) else "" for x in text)
        try:
            uid=int(match.group(1))
            if not memory.consented(chat,uid,True):
                skipped+=1;continue
            stamp=str(m.get("date_unixtime",""))
            if (not re.fullmatch("[0-9]{10}",stamp) or not origin<=int(stamp)<=time.time()
                or type(m.get("id"))!=int or not minimum<m["id"]<2**31 or not isinstance(text,str)
                or len(text)>16384 or text.lstrip().startswith(("/","@")) or not tokens(text)):
                skipped+=1;continue
            eligible+=1
            mid=m["id"]
            if memory.excluded(chat,uid,mid):
                skipped+=1;excluded+=1;continue
            if mid in seen or memory.db.execute("SELECT 1 FROM messages WHERE chat=? AND msg=?",
                    (memory.tag("chat",chat),memory.tag("id",f"{chat}:{mid}"))).fetchone():
                skipped+=1;duplicates+=1;continue
            seen.add(mid)
            d=int(stamp)
            earliest=min(earliest or d,d)
            latest=max(latest or d,d)
            ok=dry_run or memory.put(chat,uid,mid,d,text,history=True)
        except (ValueError,TypeError):
            ok=False
        if ok:inserted+=1
        else:skipped+=1
    if stats is not None:
        def day(t):
            return dt.datetime.fromtimestamp(t,dt.timezone.utc).date().isoformat() if t else None
        stats.update(total=len(messages),eligible=eligible,loaded=0 if dry_run else inserted,
                     skipped=skipped,duplicates=duplicates,excluded=excluded,
                     first=day(earliest),last=day(latest))
        if dry_run:stats["would_load"]=inserted
    return (0 if dry_run else inserted),skipped
