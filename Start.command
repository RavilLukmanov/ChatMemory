#!/bin/zsh
set -eu
cd -- "${0:A:h}"
umask 077
export PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin
if [[ ! -x chatmemory-crypto || crypto.swift -nt chatmemory-crypto ]]; then
  /usr/bin/swiftc -O -module-cache-path "${TMPDIR:-/tmp}/chatmemory-module-cache" crypto.swift -o chatmemory-crypto
  chmod 700 chatmemory-crypto
fi
echo "ChatMemory: только локальный индекс, без внешнего ИИ."
echo "1 — узнать ID группы; 2 — запустить; 3 — импорт истории; 4 — создать новый ключ"
read 'choice?Выбор: '
case "$choice" in
  1) exec python3 bot.py discover ;;
  4) echo "Сохрани этот ключ в своём менеджере паролей, не отправляй в чат:"
     python3 -c 'import secrets; print(secrets.token_hex(32))'
     echo "Потеря ключа означает потерю доступа к индексу."
     exit ;;
  2|3)
    read 'groups?ID разрешённых супергрупп через запятую: '
    export CHATMEMORY_GROUPS="$groups"
    if [[ "$choice" == "2" ]]; then exec python3 bot.py run; fi
    read 'chat?ID группы для импорта: '
    read 'file?Полный путь к локальному result.json (можно перетащить файл): '
    file="${file% }"
    exec python3 bot.py import --chat "$chat" --file "$file"
    ;;
  *) echo "Неизвестный выбор"; exit 1 ;;
esac
