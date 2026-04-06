# Monadic

Monadic is a self-hosted social web app with profiles, follows, posts, replies, likes, reposts, direct messages, search, and hashtag discovery.

## Stack

- Python / Flask
- PostgreSQL
- Redis
- Kubernetes (K3s)
- Caddy at the edge

## Local configuration

The app is configured through environment variables:

- `SECRET_KEY`
- `DATABASE_URL`
- `REDIS_URL`
- `HOST`
- `PORT`
- `APP_TITLE`

See `Dockerfile`, `requirements.txt`, and `ops/build-and-deploy.sh` for the current deployment flow.

## Notes

Secrets are intentionally not committed to this repository.

## Production deploy flow

GitHub is the canonical source of truth for production. The app node polls `main`, detects new commits, builds a new container image, and rolls the Kubernetes deployment automatically.

That means a push to this repository's `main` branch is picked up by production automatically.

## Infrastructure as code-ish contents

This repository now includes the operational files used to rebuild the cluster shape from scratch:

- `infra/bootstrap/`
- `infra/k8s/`
- `infra/caddy/`
- `infra/monitoring/`
- `infra/backups/`
- `infra/systemd/`
- `docs/BOOTSTRAP.md`
- `docs/ARCHITECTURE.md`

Real secrets are still intentionally excluded.
