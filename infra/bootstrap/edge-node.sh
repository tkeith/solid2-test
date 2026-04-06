#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# shellcheck disable=SC1091
source "${ROOT_DIR}/infra/bootstrap/common.sh"

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y caddy ufw prometheus-node-exporter curl

install -d -m 0755 /etc/monadic
install -m 0640 "$CLUSTER_ENV" /etc/monadic/cluster.env
install -m 0600 "$SECRETS_ENV" /etc/monadic/secrets.env
render_template "${ROOT_DIR}/infra/caddy/Caddyfile.edge.tmpl" /etc/caddy/Caddyfile
systemctl restart caddy
systemctl enable --now caddy prometheus-node-exporter

sed -i 's/^IPV6=.*/IPV6=no/' /etc/default/ufw
ufw --force reset
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow from "$APP_PRIVATE_IP" to any port 9100 proto tcp
ufw --force enable

curl -fsS "https://${PUBLIC_DOMAIN}/ready" || true
