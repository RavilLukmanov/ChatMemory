#!/bin/bash
set -euo pipefail
umask 077
[[ "$EUID" == 0 && $# == 1 ]] || { echo "Run using sudo from the authorized server"; exit 1; }
stage="$1"
[[ -d "$stage" && -f "$stage/bot.py" ]] || exit 1
command -v systemctl >/dev/null
command -v apt-get >/dev/null
# First-time installation only; don't overwrite a running program or existing unit.
if systemctl is-active --quiet chatmemory.service; then
  echo "ChatMemory already running; nothing overwritten."
  exit 0
fi
for p in /opt/chatmemory /etc/chatmemory /etc/systemd/system/chatmemory.service /var/lib/chatmemory /usr/local/sbin/chatmemory-import; do
  if [[ -e "$p" && ! -f /opt/chatmemory/.owned-by-chatmemory ]]; then
    echo "Existing path requires manual review: $p";exit 1
  fi
done
if ! /usr/bin/python3 -c 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM' >/dev/null 2>&1; then
  apt-get install -y --no-install-recommends python3-cryptography
fi
/usr/bin/python3 -c 'from cryptography.hazmat.primitives.ciphers.aead import AESGCM; a=AESGCM(AESGCM.generate_key(256)); n=bytes(12); assert a.decrypt(n,a.encrypt(n,b"test",b"context"),b"context")==b"test"'
if id chatmemory >/dev/null 2>&1 && [[ ! -f /opt/chatmemory/.owned-by-chatmemory ]]; then
  echo "Existing user chatmemory needs review"; exit 1
fi
if ! id chatmemory >/dev/null 2>&1; then
  useradd --system --no-create-home --user-group --shell /usr/sbin/nologin chatmemory
fi
install -d -m 0755 -o root -g root /opt/chatmemory
touch /opt/chatmemory/.owned-by-chatmemory
chmod 0644 /opt/chatmemory/.owned-by-chatmemory
for p in bot.py voice.py memory.py crypto.py bootstrap.py test_memory.py; do
  install -m 0644 -o root -g root "$stage/$p" "/opt/chatmemory/$p"
done
install -d -m 0700 -o chatmemory -g chatmemory /var/lib/chatmemory
(cd /opt/chatmemory && runuser -u chatmemory -- /usr/bin/python3 -B -m unittest -q test_memory)
# User enters token directly in their authenticated SSH terminal and approves the group.
(cd /opt/chatmemory && /usr/bin/python3 -B bootstrap.py)
install -m 0644 -o root -g root "$stage/chatmemory.service" /etc/systemd/system/chatmemory.service
install -m 0755 -o root -g root "$stage/chatmemory-import.sh" /usr/local/sbin/chatmemory-import
systemd-analyze verify /etc/systemd/system/chatmemory.service
systemctl daemon-reload
systemctl enable --now chatmemory.service
sleep 3
systemctl is-active --quiet chatmemory.service
systemctl is-enabled --quiet chatmemory.service
echo "ChatMemory service active; enabled on server boot. Test in confirmed Telegram group."
