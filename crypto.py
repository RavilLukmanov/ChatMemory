"""Use Apple's CryptoKit on macOS, standard cryptography library on Linux."""
import base64
import json
import subprocess
import sys
from pathlib import Path

class AESGCM:
    def __init__(self,key):
        self.key=key
        self.proc=None
        if sys.platform=="darwin":
            helper=Path(__file__).resolve().with_name("chatmemory-crypto")
            if not helper.is_file():raise RuntimeError("Compile local CryptoKit helper first")
            self.proc=subprocess.Popen([str(helper)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL,text=True,bufsize=1)
        else:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM as LibraryAES
            self.native=LibraryAES(key)
    def call(self,op,nonce,data,aad):
        if not self.proc:
            from cryptography.exceptions import InvalidTag
            try:return getattr(self.native,op)(nonce,data,aad)
            except InvalidTag as exc:raise ValueError("Authenticated encryption failed") from exc
        b64=lambda b:base64.b64encode(b).decode("ascii")
        req=dict(op=op,key=b64(self.key),nonce=b64(nonce),data=b64(data),aad=b64(aad))
        self.proc.stdin.write(json.dumps(req)+"\n")
        self.proc.stdin.flush()
        out=self.proc.stdout.readline().strip()
        if not out or out=="ERROR":raise ValueError("Authenticated encryption failed")
        return base64.b64decode(out,validate=True)
    def encrypt(self,nonce,data,aad):return self.call("encrypt",nonce,data,aad)
    def decrypt(self,nonce,data,aad):return self.call("decrypt",nonce,data,aad)
    def close(self):
        if self.proc:
            self.proc.stdin.close()
            try:self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:self.proc.kill();self.proc.wait()
            self.proc.stdout.close()
            self.proc=None
