# Monadic deployment operations

## Manual deploy on the app node

```bash
cd /opt/monadic-src
/opt/monadic-src/ops/build-and-deploy.sh
```

## GitHub canonical production flow

Production polls the `main` branch of this repository every minute.
When a new commit appears, the app node automatically:

1. fetches the repo
2. checks out the new commit
3. builds a new container image
4. pushes it to the private registry
5. rolls the Kubernetes deployment

That means a normal push to `main` is enough to update production.
