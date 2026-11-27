#!/usr/bin/env bash
# Start (or rebuild) the stack. Creates .env with a random DB password on first run.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -f .env ]]; then
  cp .env.example .env
  sed -i '' "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(openssl rand -hex 16)/" .env
  echo "Created .env with a generated database password."
fi
docker compose up --build -d --remove-orphans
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
