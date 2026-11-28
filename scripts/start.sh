#!/usr/bin/env bash
# Start (or rebuild) the stack. Creates .env with a random DB password on first run.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -f .env ]]; then
  cp .env.example .env
  sed -i '' "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(openssl rand -hex 16)/" .env
  echo "Created .env with a generated database password."
fi
# Fill in settings added after this .env was created, without touching existing values.
while IFS= read -r line; do
  key="${line%%=*}"
  [[ "$line" =~ ^[A-Z_]+= ]] && ! grep -q "^${key}=" .env && echo "$line" >> .env
done < .env.example
for tok in RG_AWS_BROKER_TOKEN RG_AWS_WORKER_BROKER_TOKEN; do
  if grep -qE "^${tok}=[[:space:]]*(#.*)?$" .env; then
    sed -i '' -E "s/^${tok}=.*$/${tok}=$(openssl rand -hex 24)/" .env
  fi
done
MODE=$(grep -E '^RG_STORAGE_MODE=' .env | cut -d= -f2 | awk '{print $1}')
QMODE=$(grep -E '^RG_QUEUE_MODE=' .env | cut -d= -f2 | awk '{print $1}')
PROFILE_ARGS=()
if [[ "$MODE" == "s3" || "$QMODE" == "sqs" ]]; then
  PROFILE_ARGS=(--profile aws)
  echo "Hybrid cloud mode: storage=$MODE, dispatch=$QMODE (credentials via the broker)."
  aws sts get-caller-identity --profile "$(grep -E '^AWS_PROFILE=' .env | cut -d= -f2)" >/dev/null 2>&1 \
    || echo "WARNING: your AWS session looks expired; run: aws login --profile rendergrid"
else
  echo "Local mode: no AWS connection will be made."
fi
# ${arr[@]+...}: macOS bash 3.2 treats an empty array as unbound under set -u (local mode).
docker compose ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} up --build -d --remove-orphans
echo "Waiting for the API to become healthy…"
for _ in $(seq 1 60); do
  if curl -fsS -m 2 "http://localhost:${RG_API_PORT:-8100}/api/v1/health" >/dev/null 2>&1; then
    echo "RenderGrid is up:"
    echo "  App       http://localhost:${RG_WEB_PORT:-3000}"
    echo "  API docs  http://localhost:${RG_API_PORT:-8100}/docs"
    exit 0
  fi
  sleep 2
done
echo "API did not become healthy in time. Check: docker compose logs api" >&2
exit 1
