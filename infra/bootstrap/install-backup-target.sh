#!/usr/bin/env bash
set -euo pipefail
if [ $# -ne 1 ]; then
  echo "usage: $0 /path/to/data-node-backup-key.pub" >&2
  exit 1
fi
PUBKEY_FILE="$1"
if [ ! -f "$PUBKEY_FILE" ]; then
  echo "missing pubkey file: $PUBKEY_FILE" >&2
  exit 1
fi
id -u monadicbackup >/dev/null 2>&1 || useradd --create-home --home-dir /srv/monadic-backups --shell /bin/bash monadicbackup
install -d -o monadicbackup -g monadicbackup -m 0755 /srv/monadic-backups/postgres
install -d -o monadicbackup -g monadicbackup -m 0700 /srv/monadic-backups/.ssh
grep -qxF "$(cat "$PUBKEY_FILE")" /srv/monadic-backups/.ssh/authorized_keys 2>/dev/null || cat "$PUBKEY_FILE" >> /srv/monadic-backups/.ssh/authorized_keys
chown monadicbackup:monadicbackup /srv/monadic-backups/.ssh/authorized_keys
chmod 0600 /srv/monadic-backups/.ssh/authorized_keys
