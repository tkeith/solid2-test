# Monadic deployment operations

## Manual deploy

```bash
cd /opt/monadic-src
/opt/monadic-src/ops/build-and-deploy.sh
```

## Git push deploy

Push changes to the bare repository on the app node and the post-receive hook will rebuild and roll out the app:

```bash
git push production main
```

## GitHub canonical production flow

Production now polls the `main` branch of this GitHub repository every minute.
When a new commit appears, the app node automatically pulls it, builds a new image, and rolls out the Kubernetes deployment.
