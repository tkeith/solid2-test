#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# shellcheck disable=SC1091
source "${ROOT_DIR}/infra/bootstrap/common.sh"
install -d -m 0700 /root/.ssh
if [ ! -f "$BACKUP_KEY_PATH" ]; then
  ssh-keygen -t ed25519 -N '' -f "$BACKUP_KEY_PATH" -C monadic-backup
fi
cat "${BACKUP_KEY_PATH}.pub"
