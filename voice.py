"""Opt-in Linux worker. No URL, Telegram credentials or environment in worker."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import stat
import sys
import threading
import time

ROOT = Path("/opt/chatmemory/asr")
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


def transcribe(api, note, stop=None):
    if stop is None:
        stop = threading.Event()
    if not SLOT.acquire(False):
        return ""
    try:
        if not isinstance(note, dict) or note.get("mime_type") != "audio/ogg":
            return ""
        size = note.get("file_size")
        if type(size) != int or not 0 < size <= CAP or type(note.get("duration")) != int or not 1 <= note["duration"] <= 10:
            return ""
        fid = note.get("file_id")
        if not isinstance(fid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,512}", fid):
            return ""
        unique = note.get("file_unique_id")
        if not isinstance(unique,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,256}",unique):
            return ""
        argv = command()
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
        with os.fdopen(os.memfd_create("result"),"w+b") as output:
            if stop.is_set() or command()!=argv or stop.is_set() or not run_worker(argv,data,output,stop):
                return ""
            output.seek(0)
            out = output.read(16385)
        if len(out) > 16384:
            return ""
        words = []
        for line in out.splitlines():
            segment = json.loads(line)
            if not isinstance(segment,list):return ""
            for word in segment:
                text = word["text"]
                if not isinstance(text,str) or not text.isprintable():return ""
                words.append(text)
        result = " ".join(words)
        return result if len(result)<=2048 and not stop.is_set() else ""
    except Exception:
        return ""
    finally:
        SLOT.release()
