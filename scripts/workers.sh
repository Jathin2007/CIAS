#!/usr/bin/env bash
# Control the worker pool through the controller's policy (never touches Docker directly).
#   ./scripts/workers.sh 2       pin the pool at exactly 2 workers (autoscale off)
#   ./scripts/workers.sh auto    autoscale between 1 and 3 workers (default policy)
set -euo pipefail
API="http://localhost:${RG_API_PORT:-8100}/api/v1"
source "$(dirname "$0")/lib-auth.sh"
case "${1:-}" in
  auto) BODY='{"autoscale":true,"min_workers":1,"max_workers":3}'; WANT="" ;;
  1|2|3) BODY="{\"autoscale\":false,\"min_workers\":$1,\"max_workers\":$1}"; WANT="$1" ;;
  *) echo "usage: $0 <1|2|3|auto>" >&2; exit 2 ;;
esac
rgcurl -fsS -X PUT -H 'Content-Type: application/json' -d "$BODY" "$API/cluster/policy" >/dev/null
echo "policy set: $BODY"
[[ -z "$WANT" ]] && exit 0
for _ in $(seq 1 60); do   # scale-down waits for hysteresis (≈30 s) and only drains idle workers
  ACTIVE=$(rgcurl -fsS "$API/cluster" | python3 -c "import sys,json;s=json.load(sys.stdin)['state'] or {};print(sum(1 for w in s.get('workers',[]) if w['health']=='healthy'))")
  [[ "$ACTIVE" == "$WANT" ]] && { echo "$ACTIVE healthy worker(s)"; exit 0; }
  sleep 2
done
echo "pool has $ACTIVE healthy worker(s) after 120 s (wanted $WANT)" >&2; exit 1
