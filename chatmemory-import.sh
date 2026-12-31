#!/bin/bash
set -euo pipefail
umask 077
dry=()
if [[ ${1:-} == --dry-run ]]; then
  dry=(--dry-run)
  shift
fi
if [[ $EUID -ne 0 || $# -ne 1 || ! "$1" =~ ^-100[0-9]+$ ]]; then
  echo 'Usage (root): chatmemory-import [--dry-run] -100... < result.json' >&2
  exit 1
fi
group="$1"
grep -Eq "^CHATMEMORY_GROUPS=(-?[0-9]+,)*${group}(,-?[0-9]+)*$" /etc/chatmemory/config || { echo "Group not allowed"; exit 1; }
systemctl is-active --quiet chatmemory.service || { echo "Bot must be running before import; collect historical consent first"; exit 1; }
systemctl stop chatmemory.service
trap 'systemctl start chatmemory.service' EXIT
systemd-run --quiet --wait --pipe --collect --unit="chatmemory-import-$$" \
  --property=User=chatmemory --property=Group=chatmemory \
  --property=EnvironmentFile=/etc/chatmemory/config \
  --property=LoadCredential=telegram:/etc/chatmemory/telegram \
  --property=LoadCredential=storage:/etc/chatmemory/storage \
  --property=UMask=0077 --property=ProtectSystem=strict --property=ProtectHome=yes \
  --property=NoNewPrivileges=yes --property=ReadWritePaths=/var/lib/chatmemory \
  --property=MemoryMax=512M --property=CPUQuota=40% \
  /usr/bin/python3 -B /opt/chatmemory/bot.py import --chat "$group" --stdin "${dry[@]}"
