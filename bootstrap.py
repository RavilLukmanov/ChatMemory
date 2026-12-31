"""One-time owner-driven server setup; no secrets on command line or in output."""
import getpass
import os
import re
import secrets
import sys
import time
from pathlib import Path
from bot import Telegram
from memory import valid_group

def main():
    if os.geteuid()!=0:raise ValueError("Run as administrator")
    target=Path("/etc/chatmemory")
    if target.exists():
        if target.is_dir() and all((target/x).is_file() for x in ("telegram","storage","config")):
            print("Existing credentials preserved; no registration needed.");return
        raise ValueError("Incomplete existing config; inspect without displaying keys")
    os.umask(0o077)
    expected=input("Имя собственного тестового бота (без @): ").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}",expected):raise ValueError("Invalid bot username")
    token=getpass.getpass("Токен тестового бота (ввод скрыт): ")
    api=Telegram(token)
    me=api.call("getMe")
    if me.get("username","").lower()!=expected.lower():
        raise ValueError("Wrong bot")
    if not me.get("can_read_all_group_messages"):
        raise ValueError("Disable privacy mode with BotFather first")
    command="/memory_id@"+me["username"]
    print("Отправь в своей ТЕСТОВОЙ супергруппе: "+command,flush=True)
    offset=None
    start=time.monotonic()
    group=None
    while time.monotonic()-start<300 and group is None:
        params={"timeout":25,"allowed_updates":["message"]}
        if offset is not None:params["offset"]=offset
        for update in api.call("getUpdates",**params):
            offset=update["update_id"]+1
            msg=update.get("message",{});c=msg.get("chat",{})
            if msg.get("text","").strip().lower()!=command.lower():continue
            if c.get("type")!="supergroup" or not valid_group(c.get("id")):
                print("Нужна супергруппа (в обычной группе нет ссылок на отдельные сообщения).",flush=True);continue
            info=api.call("getChat",chat_id=c["id"])
            if info.get("has_protected_content") or info.get("message_auto_delete_time"):
                print("Группа защищена или автоудаляет сообщения; не подключаю.",flush=True);continue
            print("Найдена группа ID",c["id"],flush=True)
            if input("Разрешить именно эту группу? [yes/no]: ").strip().lower()=="yes":group=c["id"];break
    if group is None:raise ValueError("Group not confirmed")
    staging=Path("/etc/chatmemory.new-"+secrets.token_hex(8))
    staging.mkdir(mode=0o700)
    try:
        (staging/"telegram").write_text(token)
        (staging/"storage").write_bytes(secrets.token_bytes(32))
        (staging/"config").write_text(f"CHATMEMORY_GROUPS={group}\nCHATMEMORY_DATABASE=/var/lib/chatmemory/memory.sqlite\nCHATMEMORY_RETENTION=365\n")
        for p in staging.iterdir():p.chmod(0o600)
        staging.rename(target)
    except Exception:
        for p in staging.iterdir():p.unlink()
        staging.rmdir()
        raise
    print("Локальная конфигурация на сервере создана. Не отправляй ключи и базу наружу.")

if __name__=="__main__":
    try:main()
    except Exception as e:
        print("Настройка остановлена:",type(e).__name__,"(без раскрытия токена или URL).",file=sys.stderr)
        sys.exit(1)
