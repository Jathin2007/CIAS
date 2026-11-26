#!/usr/bin/env bash
# Set the number of media worker containers (1–3). Manual until the Phase 3
# controller scales automatically. Scaling down sends SIGTERM: a busy worker
# finishes its current task first (stop_grace_period 60 s); if it is killed
# anyway, the task's lease expires and another worker picks it up.
#   ./scripts/workers.sh 3
set -euo pipefail
cd "$(dirname "$0")/.."
N="${1:-}"
MAX=3
if ! [[ "$N" =~ ^[0-9]+$ ]] || (( N < 1 || N > MAX )); then
  echo "usage: $0 <1-$MAX>   (current: $(docker compose ps -q worker | wc -l | tr -d ' '))" >&2
  exit 2
fi
docker compose up -d --no-recreate --scale worker="$N" worker
docker compose ps worker --format 'table {{.Name}}\t{{.State}}\t{{.Status}}'
