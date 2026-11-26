#!/usr/bin/env bash
# Stop the stack. Volumes (database, queue, media) are preserved.
# Never pass -v here: that would delete user data.
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose down
echo "Stopped. Data volumes kept: rendergrid_rg-pgdata, rendergrid_rg-redis, rendergrid_rg-media"
