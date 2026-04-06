#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
CLUSTER_ENV="${ROOT_DIR}/infra/env/cluster.env"
SECRETS_ENV="${ROOT_DIR}/infra/env/secrets.env"

if [ ! -f "$CLUSTER_ENV" ] || [ ! -f "$SECRETS_ENV" ]; then
  echo "Missing infra/env/cluster.env or infra/env/secrets.env. Copy the example files first." >&2
  exit 1
fi

# shellcheck disable=SC1090
source "$CLUSTER_ENV"
# shellcheck disable=SC1090
source "$SECRETS_ENV"

export PUBLIC_DOMAIN GITHUB_REPO_SSH EDGE_PRIVATE_IP APP_PRIVATE_IP DATA_PRIVATE_IP
export EDGE_PUBLIC_IP APP_PUBLIC_IP DATA_PUBLIC_IP MONADIC_NAMESPACE MONADIC_REPO_DIR
export APP_IMAGE_REPO BACKUP_OFFSITE_USER GITHUB_DEPLOY_KEY_PATH BACKUP_KEY_PATH GITHUB_SYNC_INTERVAL
export NTFY_TOPIC_URL OPS_BASIC_AUTH_USER SECRET_KEY DB_NAME DB_USER DB_PASSWORD REDIS_PASSWORD OPS_BASIC_AUTH_HASH

: "${PUBLIC_DOMAIN:?}"
: "${GITHUB_REPO_SSH:?}"
: "${EDGE_PRIVATE_IP:?}"
: "${APP_PRIVATE_IP:?}"
: "${DATA_PRIVATE_IP:?}"
: "${MONADIC_NAMESPACE:=monadic}"
: "${MONADIC_REPO_DIR:=/opt/monadic-src}"
: "${APP_IMAGE_REPO:=${APP_PRIVATE_IP}:5000/monadic-web}"
: "${BACKUP_OFFSITE_USER:=monadicbackup}"
: "${GITHUB_DEPLOY_KEY_PATH:=/root/.ssh/github_monadic_ed25519}"
: "${BACKUP_KEY_PATH:=/root/.ssh/monadic_backup_ed25519}"
: "${GITHUB_SYNC_INTERVAL:=60s}"
: "${NTFY_TOPIC_URL:?}"
: "${OPS_BASIC_AUTH_USER:=ops}"
: "${SECRET_KEY:?}"
: "${DB_NAME:=monadic}"
: "${DB_USER:=monadic}"
: "${DB_PASSWORD:?}"
: "${REDIS_PASSWORD:?}"
: "${OPS_BASIC_AUTH_HASH:?}"

export DATABASE_URL="postgresql://${DB_USER}:${DB_PASSWORD}@${DATA_PRIVATE_IP}:5432/${DB_NAME}?sslmode=disable"
export REDIS_URL="redis://:${REDIS_PASSWORD}@${DATA_PRIVATE_IP}:6379/0"
export ALERT_BRIDGE_LISTEN="127.0.0.1:9098"
export REGISTRY_HOST="${APP_PRIVATE_IP}:5000"

render_template() {
  local src="$1"
  local dst="$2"
  python3 "${ROOT_DIR}/infra/scripts/render_template.py" "$src" "$dst"
}
