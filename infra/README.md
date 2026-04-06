# Infrastructure

This directory contains the non-application pieces required to reproduce the Monadic production stack on fresh Debian nodes.

## Contents

- `env/` — example environment and secret files
- `bootstrap/` — node bootstrap scripts for edge, app, and data roles
- `scripts/` — operational helper scripts
- `k8s/` — Kubernetes manifests/templates
- `caddy/` — edge reverse proxy template
- `monitoring/` — Prometheus, Alertmanager, blackbox, and alert rules
- `backups/` — PostgreSQL backup and restore script templates
- `systemd/` — systemd unit files and timers

## Design goals

- keep real secrets out of git
- make fresh-cluster rebuilds reproducible
- document the exact moving pieces used in production today
