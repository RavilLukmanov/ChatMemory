"""Opt-in Linux worker. No URL, Telegram credentials or environment in worker."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import stat
import socket
import struct
import select
import grp
import sys
import threading
import time

ROOT = Path("/opt/chatmemory/asr")
ENDPOINT = Path("/run/chatmemory-asr.sock")
SUCCESS = b"CM-ASR-OK"
CAP = 524288
SLOT = threading.Lock()
MODELS = {
    "asr": "78ab8bfdf294829dcc804ec9403283bb9ce4e69483ea59812c49ea5934b7ee69",
    "vad": "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31",
}


def verify(path, expected):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or not 0 < info.st_size <= 96*1024*1024):
        raise ValueError
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError


def command():
    pin = os.environ.get("CHATMEMORY_WORKER_SHA256", "")
    if not re.fullmatch("[0-9a-f]{64}",pin):
        raise ValueError
    for parent in (ROOT, *ROOT.parents):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError
    backend=os.environ.get("CHATMEMORY_ASR_BACKEND","bwrap")
    if backend=="systemd":
        if sys.platform!="linux" or not os.access(ROOT/"worker",os.X_OK):raise ValueError
        info=ENDPOINT.lstat()
        try:group=grp.getgrnam("chatmemory").gr_gid
        except KeyError:raise ValueError from None
        if (not stat.S_ISSOCK(info.st_mode) or info.st_uid!=0 or stat.S_IMODE(info.st_mode)!=0o660
                or info.st_gid!=group):raise ValueError
        for name,expected in {"worker":pin, **MODELS}.items():
            verify(ROOT/name,expected)
        return ("systemd",pin)
    if backend!="bwrap":raise ValueError
    if sys.platform != "linux" or not all(os.access(p, os.X_OK) for p in
            ("/usr/bin/prlimit", "/usr/bin/bwrap", ROOT/"worker")):
        raise ValueError
    args = ["/usr/bin/prlimit", "--cpu=5:5", "--as=209715200:209715200",
            "--core=0:0", "--fsize=16384:16384", "--", "/usr/bin/bwrap",
            "--unshare-all", "--disable-userns", "--new-session", "--die-with-parent", "--cap-drop", "ALL",
            "--clearenv", "--ro-bind", "/usr/lib", "/usr/lib",
            "--symlink", "usr/lib", "/lib"]
    if Path("/usr/lib64").exists():
        args.extend(["--ro-bind", "/usr/lib64", "/usr/lib64", "--symlink", "usr/lib64", "/lib64"])
    for name,expected in {"worker":pin, **MODELS}.items():
        path = ROOT/name
        verify(path,expected)
        args.extend(["--ro-bind", str(path), "/"+name])
    return args + ["--remount-ro", "/", "--", "/worker"]


def run_worker(argv, data, output, stop):
    deadline = time.monotonic()+16
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=output,
                          stderr=subprocess.DEVNULL, env={}) as proc:
        try:
            while not stop.is_set() and time.monotonic()<deadline:
                try:
                    proc.communicate(input=data,timeout=0.25)
                    return proc.returncode == 0 and not stop.is_set()
                except subprocess.TimeoutExpired:
                    data = None
            return False
        finally:
            if proc.poll() is None:
                proc.kill()


def valid_note(note):
    if not isinstance(note,dict) or note.get("mime_type")!="audio/ogg":return False
    return (type(note.get("duration"))==int and 1<=note["duration"]<=10
            and type(note.get("file_size"))==int and 0<note["file_size"]<=CAP
            and all(isinstance(note.get(k),str) and re.fullmatch(r"[a-zA-Z0-9_-]+",note[k])
                    and len(note[k])<=limit for k,limit in (("file_id",512),("file_unique_id",256))))


def transcribe(api, note, stop=None):
    if stop is None:
        stop = threading.Event()
    if not SLOT.acquire(False):
        return ""
    try:
        if not valid_note(note):return ""
        size,fid,unique=note["file_size"],note["file_id"],note["file_unique_id"]
        try:argv = command()
        except (ValueError,OSError):return None
        if stop.is_set():return ""
        meta = api.call("getFile", file_id=fid)
        path = meta.get("file_path", "")
        if meta.get("file_unique_id") != unique or meta.get("file_size") != size or not re.fullmatch(r"voice/file_[0-9]+\.(?:oga|ogg)", path):
            return ""
        if stop.is_set():return ""
        url = api.base.replace("/bot", "/file/bot", 1) + path
        deadline = time.monotonic() + 6
        data = bytearray()
        with api.opener.open(url, timeout=3) as stream:
            while len(data) <= size and not stop.is_set():
                part = stream.read1(min(65536, size+1-len(data)))
                if time.monotonic() > deadline:
                    return ""
                if not part:
                    break
                data.extend(part)
        if len(data) != size or not data.startswith(b"OggS") or b"OpusHead" not in data[:64]:
            return ""
        try:return recognize(argv,data,stop)
        except Exception:return None
    except Exception:
        return ""
    finally:
        SLOT.release()


def exchange(stream,data,stop,deadline):
    """One bounded, half-closed Unix stream. Only a successful unit appends SUCCESS."""
    if not 0<len(data)<=CAP or stop.is_set():return None
    stream.setblocking(False)
    pending=memoryview(data)
    result=bytearray()
    limit=16384+len(SUCCESS)
    while not stop.is_set() and time.monotonic()<deadline:
        reading,writing,_=select.select([stream],[stream] if pending else [],[],0.1)
        if reading:
            if pending:return None
            part=stream.recv(limit+1-len(result))
            if not part:
                if not result.endswith(SUCCESS):return None
                return bytes(result[:-len(SUCCESS)])
            result.extend(part)
            if len(result)>limit:return None
        if writing and not stop.is_set():
            n=stream.send(pending)
            if not n:return None
            pending=pending[n:]
            if not pending:stream.shutdown(socket.SHUT_WR)
    return None


def recognize(argv,data,stop):
    """Same bounded decoder and ASR for the synthetic probe and real notes."""
    if stop.is_set() or command()!=argv or stop.is_set():return None
    if isinstance(argv,tuple) and argv[0]=="systemd":
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as stream:
            stream.settimeout(0.5)
            stream.connect(str(ENDPOINT))
            peer=stream.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12)
            if struct.unpack("3i",peer)[:2]!=(1,0):return None
            out=exchange(stream,data,stop,time.monotonic()+17)
            if out is None:return None
    else:
        with os.fdopen(os.memfd_create("result"),"w+b") as output:
            if not run_worker(argv,data,output,stop):return None
            output.seek(0)
            out=output.read(16385)
    if len(out) > 16384:
        return None
    words = []
    for line in out.splitlines():
        segment = json.loads(line)
        if not isinstance(segment,list):return None
        for word in segment:
            text = word["text"]
            if not isinstance(text,str) or not text.isprintable():return None
            words.append(text)
    result = " ".join(words)
    return result if len(result)<=2048 and not stop.is_set() else None


def configuration(groups):
    """Bind the successful test to one allowed chat and both expected hashes."""
    if os.environ.get("CHATMEMORY_VOICE_MODE","auto")!="auto":return None
    target=os.environ.get("CHATMEMORY_VOICE_CHAT")
    if target is None and len(groups)==1:target=str(next(iter(groups)))
    chat=next((cid for cid in groups if str(cid)==target),None)
    pins=tuple(os.environ.get(name,"") for name in
               ("CHATMEMORY_WORKER_SHA256","CHATMEMORY_PROBE_SHA256"))
    if chat is None or not all(re.fullmatch("[0-9a-f]{64}",p) for p in pins):return None
    return (chat,*pins,os.environ.get("CHATMEMORY_ASR_BACKEND","bwrap"))


def probe(stop):
    """No Telegram client. Never trust a marker file or a prior process's result."""
    if stop.is_set() or not SLOT.acquire(False):return False
    try:
        argv=command()
        path=ROOT/"probe.ogg"
        pin=os.environ.get("CHATMEMORY_PROBE_SHA256","")
        if not re.fullmatch("[0-9a-f]{64}",pin) or path.lstat().st_size>CAP:return False
        verify(path,pin)
        with path.open("rb") as stream:
            data=stream.read(CAP+1)
        if (len(data)>CAP or hashlib.sha256(data).hexdigest()!=pin or
            not data.startswith(b"OggS") or b"OpusHead" not in data[:64]):return False
        text=recognize(argv,data,stop)
        return not stop.is_set() and re.findall(r"\w+",text.casefold())==["сегодня","хорошая","погода"]
    except Exception:
        return False
    finally:
        SLOT.release()
