# Architecture

Monadic currently runs as a three-node layout:

1. **Edge node**
   - public DNS target
   - Caddy TLS termination
   - reverse proxy to the Kubernetes app ingress
   - protected routes for Prometheus and Alertmanager

2. **App node**
   - K3s single-node cluster
   - Monadic web deployment
   - private Docker registry
   - Prometheus / Alertmanager / blackbox exporter / node_exporter
   - GitHub polling auto-deploy service
   - off-node backup storage target

3. **Data node**
   - PostgreSQL
   - Redis
   - PostgreSQL backup / restore tooling
   - node_exporter with textfile backup metrics

## Traffic flow

- `https://monadic.dev` -> edge node (Caddy)
- edge node -> app node private IP on port 80
- app pods -> data node private IP on PostgreSQL / Redis ports

## State separation

- application containers are stateless
- PostgreSQL is the primary system of record
- Redis is used for caching / ephemeral support services
- backups are generated on the data node and copied to the app node

## Deployment flow

- GitHub `main` is the canonical production branch
- app node polls GitHub every minute
- when a new commit is detected:
  - repo is updated locally
  - a new image is built and pushed to the private registry
  - Kubernetes deployment is rolled out
