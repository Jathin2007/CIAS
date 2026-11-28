#!/usr/bin/env bash
# Switch between offline local mode and AWS hybrid mode, then restart (data is kept).
#   ./scripts/mode.sh local     Postgres+Redis dispatch, volume storage; works with Wi-Fi off
#   ./scripts/mode.sh hybrid    S3 storage + SQS dispatch (needs internet and `aws login --profile rendergrid`)
#   ./scripts/mode.sh           show the current mode
# Only the two mode lines in .env are changed; queue URLs, role ARNs and tokens stay as they are.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -f .env ]] || { echo "No .env yet: run ./scripts/start.sh once first." >&2; exit 1; }
show() { grep -E '^RG_(STORAGE|QUEUE)_MODE=' .env || echo "(defaults: local)"; }
case "${1:-}" in
  "") show; exit 0 ;;
  local) S=local; Q=local ;;
  hybrid)
    grep -qE '^RG_S3_BUCKET=.+' .env && grep -qE '^RG_SQS_TASK_QUEUE_URL=.+' .env \
      || { echo "Hybrid mode needs RG_S3_BUCKET and RG_SQS_TASK_QUEUE_URL in .env (see .env.example)." >&2; exit 1; }
    S=s3; Q=sqs ;;
  *) echo "usage: $0 [local|hybrid]" >&2; exit 2 ;;
esac
set_key() { if grep -qE "^$1=" .env; then sed -i '' -E "s|^$1=.*|$1=$2|" .env; else printf '%s=%s\n' "$1" "$2" >> .env; fi; }
set_key RG_STORAGE_MODE "$S"
set_key RG_QUEUE_MODE "$Q"
show
if [[ "$1" == local ]]; then
  # The AWS profile's containers are not needed offline; stop them (volumes and data are untouched).
  docker compose --profile aws stop aws-broker cloud-agent >/dev/null 2>&1 || true
fi
./scripts/start.sh
