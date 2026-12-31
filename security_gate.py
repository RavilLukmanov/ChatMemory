"""Local/CI gate. Only report counts, never matching lines or blob contents."""
from pathlib import Path
import re
import subprocess
import sys
import unittest


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def scan():
    patterns = [
        rb"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----",
        rb"(?<![0-9])[0-9]{6,12}:[A-Za-z0-9_-]{30,}",
        rb"(?:gh[pousr]_|github_pat_|sk-proj-)[a-zA-Z0-9_-]{24,}",
        rb"AKIA[A-Z0-9]{16}",
        rb"(?i)(?:token|password|api_key|secret)\s*[:=]\s*['\"][^'\"\n ]{16,}['\"]",
    ]
    def check(data):
        return any(re.search(p,data) for p in patterns)
    objects = {row.split()[0] for row in git("rev-list","--objects","--all").splitlines()}
    paths = []
    for row in git("ls-files","--stage","-z").split(b"\0"):
        if not row:continue
        info,name=row.split(b"\t",1)
        objects.add(info.split()[1])
        paths.append(Path(name.decode()))
    for folder in ("dist","build"):
        if Path(folder).exists():
            paths.extend(p for p in Path(folder).rglob("*") if p.is_file())
    if Path("chatmemory-crypto").exists():paths.append(Path("chatmemory-crypto"))
    hits=0
    for p in paths:
        if p.is_symlink() or p.suffix in {".env",".key",".pem",".sqlite",".json"}:
            raise ValueError
        hits+=check(p.read_bytes())
    for oid in objects:
        kind=git("cat-file","-t",oid).strip()
        if kind in (b"blob",b"commit",b"tag"):
            hits+=check(git("cat-file",kind,oid))
    print("Files",len(paths),"Git objects",len(objects),"flags",hits,flush=True)
    return hits


if __name__=="__main__":
    try:
        if scan():sys.exit(1)
    except Exception:
        sys.exit("Incomplete scan")
    unittest.main(module="test_memory")
