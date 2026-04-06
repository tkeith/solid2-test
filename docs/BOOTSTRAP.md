# Fresh cluster bootstrap

These steps describe how to rebuild the current Monadic production shape from this repository.

## Prerequisites

- 3 Debian 13 hosts
  - edge node
  - app node
  - data node
- DNS for your public domain pointed at the edge node
- private networking between all 3 nodes
- this repository cloned on each node (or available to copy)

## 1. Prepare configuration

Copy the example env files:

```bash
cp infra/env/cluster.env.example infra/env/cluster.env
cp infra/env/secrets.env.example infra/env/secrets.env
```

Fill in:

- private IPs
- public IPs
- domain
- passwords / secrets
- `OPS_BASIC_AUTH_HASH` generated via:

```bash
caddy hash-password --plaintext 'your-ops-password'
```

## 2. GitHub deploy access

If you want SSH-based sync, place a GitHub deploy key on the app node at the path defined by `GITHUB_DEPLOY_KEY_PATH`.

For a public repo you can also use an HTTPS remote in `GITHUB_REPO_SSH`.

## 3. Bootstrap nodes

Suggested order:

### Data node

```bash
bash infra/bootstrap/data-node.sh
```

Generate a backup key:

```bash
bash infra/bootstrap/generate-backup-key.sh > /tmp/monadic-backup.pub
```

### App node

```bash
bash infra/bootstrap/app-node.sh
bash infra/bootstrap/install-backup-target.sh /path/to/monadic-backup.pub
```

### Edge node

```bash
bash infra/bootstrap/edge-node.sh
```

## 4. Verify

- app readiness: `https://your-domain/ready`
- Prometheus: `https://your-domain/ops/prometheus/`
- Alertmanager: `https://your-domain/ops/alerts/`
- data backup timer: `systemctl list-timers monadic-pg-backup.timer`
- app GitHub sync timer: `systemctl list-timers monadic-github-sync.timer`

## 5. First deployment model

Production automatically deploys from GitHub `main` once the app node bootstrap is complete.
