#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
# shellcheck disable=SC1091
source "${ROOT_DIR}/infra/bootstrap/common.sh"

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y postgresql redis-server rsync openssh-client prometheus-node-exporter ufw curl

install -d -m 0755 /etc/monadic /var/lib/prometheus/node-exporter-textfile
install -m 0640 "$CLUSTER_ENV" /etc/monadic/cluster.env
install -m 0600 "$SECRETS_ENV" /etc/monadic/secrets.env
cp "${ROOT_DIR}/infra/monitoring/prometheus-node-exporter-textfile.env" /etc/default/prometheus-node-exporter
systemctl restart prometheus-node-exporter

PG_VERSION=$(psql -V | awk '{print $3}' | cut -d. -f1)
PG_DIR="/etc/postgresql/${PG_VERSION}/main"
python3 - <<PY
from pathlib import Path
import re
pg = Path('${PG_DIR}/postgresql.conf')
text = pg.read_text()
line = "listen_addresses = '127.0.0.1,${DATA_PRIVATE_IP}'"
if re.search(r'^#?listen_addresses\s*=.*$', text, flags=re.M):
    text = re.sub(r'^#?listen_addresses\s*=.*$', line, text, flags=re.M)
else:
    text += '\n' + line + '\n'
pg.write_text(text)
PY
for host in "$EDGE_PRIVATE_IP" "$APP_PRIVATE_IP" "$DATA_PRIVATE_IP"; do
  grep -q "$host/32" "$PG_DIR/pg_hba.conf" || echo "host    all             all             ${host}/32            scram-sha-256" >> "$PG_DIR/pg_hba.conf"
done
systemctl restart postgresql
sleep 2
sudo -u postgres psql -v ON_ERROR_STOP=1 <<SQL
DO \$\$
BEGIN
   IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '${DB_USER}') THEN
      CREATE ROLE ${DB_USER} LOGIN PASSWORD '${DB_PASSWORD}';
   ELSE
      ALTER ROLE ${DB_USER} WITH LOGIN PASSWORD '${DB_PASSWORD}';
   END IF;
END
\$\$;
SQL
sudo -u postgres psql -Atqc "SELECT 1 FROM pg_database WHERE datname='${DB_NAME}'" | grep -q 1 || sudo -u postgres createdb -O "${DB_USER}" "${DB_NAME}"

python3 - <<PY
from pathlib import Path
import re
path = Path('/etc/redis/redis.conf')
text = path.read_text()
if re.search(r'^bind .*$', text, flags=re.M):
    text = re.sub(r'^bind .*$', 'bind 127.0.0.1 ${DATA_PRIVATE_IP}', text, flags=re.M)
else:
    text += '\nbind 127.0.0.1 ${DATA_PRIVATE_IP}\n'
if re.search(r'^protected-mode .*$', text, flags=re.M):
    text = re.sub(r'^protected-mode .*$', 'protected-mode yes', text, flags=re.M)
else:
    text += '\nprotected-mode yes\n'
if re.search(r'^#?\s*requirepass .*$', text, flags=re.M):
    text = re.sub(r'^#?\s*requirepass .*$', 'requirepass ${REDIS_PASSWORD}', text, flags=re.M)
else:
    text += '\nrequirepass ${REDIS_PASSWORD}\n'
for key, value in [('appendonly', 'yes'), ('maxmemory', '128mb'), ('maxmemory-policy', 'allkeys-lru')]:
    pat = rf'^#?\s*{re.escape(key)} .*?$'
    rep = f'{key} {value}'
    if re.search(pat, text, flags=re.M):
        text = re.sub(pat, rep, text, flags=re.M)
    else:
        text += '\n' + rep + '\n'
path.write_text(text)
PY
systemctl restart redis-server

render_template "${ROOT_DIR}/infra/backups/monadic-pg-backup.sh.tmpl" /usr/local/bin/monadic-pg-backup.sh
render_template "${ROOT_DIR}/infra/backups/monadic-pg-restore.sh.tmpl" /usr/local/bin/monadic-pg-restore.sh
chmod 0750 /usr/local/bin/monadic-pg-backup.sh /usr/local/bin/monadic-pg-restore.sh
install -m 0644 "${ROOT_DIR}/infra/systemd/monadic-pg-backup.service" /etc/systemd/system/monadic-pg-backup.service
install -m 0644 "${ROOT_DIR}/infra/systemd/monadic-pg-backup.timer" /etc/systemd/system/monadic-pg-backup.timer
systemctl daemon-reload
systemctl enable --now monadic-pg-backup.timer prometheus-node-exporter

sed -i 's/^IPV6=.*/IPV6=no/' /etc/default/ufw
ufw --force reset
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw allow from "$APP_PRIVATE_IP" to any port 5432 proto tcp
ufw allow from "$APP_PRIVATE_IP" to any port 6379 proto tcp
ufw allow from "$APP_PRIVATE_IP" to any port 9100 proto tcp
ufw --force enable

/usr/local/bin/monadic-pg-backup.sh || true
psql "postgresql://${DB_USER}:${DB_PASSWORD}@${DATA_PRIVATE_IP}:5432/${DB_NAME}?sslmode=disable" -c 'select current_database(), current_user;'
REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h "$DATA_PRIVATE_IP" PING
