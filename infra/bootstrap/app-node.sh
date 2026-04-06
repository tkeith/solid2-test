#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# shellcheck disable=SC1091
source "${ROOT_DIR}/infra/bootstrap/common.sh"

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y docker.io git rsync ufw prometheus prometheus-alertmanager prometheus-blackbox-exporter prometheus-node-exporter curl
systemctl enable --now docker

install -d -m 0755 /etc/monadic
install -m 0640 "$CLUSTER_ENV" /etc/monadic/cluster.env
install -m 0600 "$SECRETS_ENV" /etc/monadic/secrets.env

cat >/etc/docker/daemon.json <<DOCKER
{
  "insecure-registries": ["${REGISTRY_HOST}"]
}
DOCKER
systemctl restart docker

install -d -m 0755 /etc/rancher/k3s
cat >/etc/rancher/k3s/registries.yaml <<REG
mirrors:
  "${REGISTRY_HOST}":
    endpoint:
      - "http://${REGISTRY_HOST}"
configs:
  "${REGISTRY_HOST}":
    tls:
      insecure_skip_verify: true
REG

if ! command -v k3s >/dev/null 2>&1; then
  curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC='server --write-kubeconfig-mode 644' sh -
else
  systemctl restart k3s
fi
sleep 10

mkdir -p /var/lib/monadic-registry
if ! docker ps -a --format '{{.Names}}' | grep -qx monadic-registry; then
  docker run -d --restart unless-stopped --name monadic-registry -p ${REGISTRY_HOST}:5000 -v /var/lib/monadic-registry:/var/lib/registry registry:2
else
  docker start monadic-registry || true
fi

if [[ "$GITHUB_REPO_SSH" == git@* ]] || [[ "$GITHUB_REPO_SSH" == ssh://* ]]; then
  install -d -m 0700 /root/.ssh
  [ -f "$GITHUB_DEPLOY_KEY_PATH" ] || { echo "Missing deploy key at $GITHUB_DEPLOY_KEY_PATH" >&2; exit 1; }
  ssh-keyscan -H github.com >> /root/.ssh/known_hosts 2>/dev/null || true
  export GIT_SSH_COMMAND="ssh -i ${GITHUB_DEPLOY_KEY_PATH} -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes"
fi

if [ ! -d "$MONADIC_REPO_DIR/.git" ]; then
  rm -rf "$MONADIC_REPO_DIR"
  git clone "$GITHUB_REPO_SSH" "$MONADIC_REPO_DIR"
fi

install -d -m 0755 /etc/prometheus/rules /opt/monadic-alerts
render_template "${ROOT_DIR}/infra/monitoring/prometheus.yml.tmpl" /etc/prometheus/prometheus.yml
cp "${ROOT_DIR}/infra/monitoring/rules/monadic-alerts.yml" /etc/prometheus/rules/monadic-alerts.yml
cp "${ROOT_DIR}/infra/monitoring/alertmanager.yml" /etc/prometheus/alertmanager.yml
cp "${ROOT_DIR}/infra/monitoring/blackbox.yml" /etc/prometheus/blackbox.yml
render_template "${ROOT_DIR}/infra/monitoring/prometheus.env.tmpl" /etc/default/prometheus
render_template "${ROOT_DIR}/infra/monitoring/prometheus-alertmanager.env.tmpl" /etc/default/prometheus-alertmanager
cp "${ROOT_DIR}/infra/monitoring/prometheus-blackbox-exporter.env" /etc/default/prometheus-blackbox-exporter
install -m 0755 "${ROOT_DIR}/infra/scripts/monadic-alert-bridge.py" /opt/monadic-alerts/bridge.py
cat >/etc/default/monadic-alert-bridge <<BRIDGE
NTFY_URL=${NTFY_TOPIC_URL}
ALERT_BRIDGE_HOST=127.0.0.1
ALERT_BRIDGE_PORT=9098
BRIDGE
install -m 0644 "${ROOT_DIR}/infra/systemd/monadic-alert-bridge.service" /etc/systemd/system/monadic-alert-bridge.service
promtool check config /etc/prometheus/prometheus.yml
systemctl daemon-reload
systemctl enable --now prometheus-node-exporter prometheus-blackbox-exporter prometheus-alertmanager prometheus monadic-alert-bridge

install -m 0755 "${ROOT_DIR}/infra/scripts/monadic-github-sync-deploy.sh.tmpl" /tmp/monadic-github-sync-deploy.sh.tmpl
render_template /tmp/monadic-github-sync-deploy.sh.tmpl /usr/local/bin/monadic-github-sync-deploy.sh
chmod 0755 /usr/local/bin/monadic-github-sync-deploy.sh
install -m 0644 "${ROOT_DIR}/infra/systemd/monadic-github-sync.service" /etc/systemd/system/monadic-github-sync.service
render_template "${ROOT_DIR}/infra/systemd/monadic-github-sync.timer.tmpl" /etc/systemd/system/monadic-github-sync.timer
systemctl daemon-reload
systemctl enable --now monadic-github-sync.timer

export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
kubectl create namespace "$MONADIC_NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "$MONADIC_NAMESPACE" create secret generic monadic-secrets \
  --from-literal=SECRET_KEY="$SECRET_KEY" \
  --from-literal=DATABASE_URL="$DATABASE_URL" \
  --from-literal=REDIS_URL="$REDIS_URL" \
  --dry-run=client -o yaml | kubectl apply -f -
render_template "${ROOT_DIR}/infra/k8s/monadic-web.yaml.tmpl" /tmp/monadic-web.yaml
kubectl apply -f /tmp/monadic-web.yaml

id -u "$BACKUP_OFFSITE_USER" >/dev/null 2>&1 || useradd --create-home --home-dir /srv/monadic-backups --shell /bin/bash "$BACKUP_OFFSITE_USER"
install -d -o "$BACKUP_OFFSITE_USER" -g "$BACKUP_OFFSITE_USER" -m 0755 /srv/monadic-backups/postgres
install -d -o "$BACKUP_OFFSITE_USER" -g "$BACKUP_OFFSITE_USER" -m 0700 /srv/monadic-backups/.ssh

sed -i 's/^IPV6=.*/IPV6=no/' /etc/default/ufw
ufw --force reset
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw allow from "$EDGE_PRIVATE_IP" to any port 80 proto tcp
ufw allow from "$EDGE_PRIVATE_IP" to any port 9090 proto tcp
ufw allow from "$EDGE_PRIVATE_IP" to any port 9093 proto tcp
ufw allow from "$EDGE_PRIVATE_IP" to any port 9100 proto tcp
ufw allow from "$EDGE_PRIVATE_IP" to any port 5000 proto tcp
ufw allow from "$EDGE_PRIVATE_IP" to any port 6443 proto tcp
ufw allow from "$EDGE_PRIVATE_IP" to any port 10250 proto tcp
ufw allow from "$EDGE_PRIVATE_IP" to any port 8472 proto udp
ufw allow from "$DATA_PRIVATE_IP" to any port 9100 proto tcp
ufw allow from "$APP_PRIVATE_IP" to any port 6443 proto tcp
ufw allow from "$APP_PRIVATE_IP" to any port 10250 proto tcp
ufw allow from "$APP_PRIVATE_IP" to any port 8472 proto udp
ufw --force enable

"${MONADIC_REPO_DIR}/ops/build-and-deploy.sh"
kubectl -n "$MONADIC_NAMESPACE" rollout status deployment/monadic-web --timeout=300s
curl -H "Host: ${PUBLIC_DOMAIN}" -fsS http://127.0.0.1/ready
