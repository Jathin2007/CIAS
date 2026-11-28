#!/usr/bin/env bash
# Stop the stack. Volumes (database, queue, media) are preserved.
# Never pass -v here: that would delete user data.
set -euo pipefail
cd "$(dirname "$0")/.."
# 1. Stop the controller first so it does not replace workers while we stop them.
docker compose stop controller >/dev/null 2>&1 || true
# 2. Stop controller-managed workers gracefully (SIGTERM: a busy worker finishes its task, ≤60 s).
WORKERS=$(docker ps -aq --filter label=com.rendergrid.managed-by=controller --filter label=com.rendergrid.project=rendergrid)
if [[ -n "$WORKERS" ]]; then
  docker stop -t 60 $WORKERS >/dev/null
  docker rm $WORKERS >/dev/null
  echo "Stopped $(echo "$WORKERS" | wc -l | tr -d ' ') worker container(s)."
fi
# 3. Everything else.
docker compose --profile aws down
echo "Stopped. Data volumes kept: rendergrid_rg-pgdata, rendergrid_rg-redis, rendergrid_rg-media"
