#!/usr/bin/env bash
# Report container state and API/worker health for the running stack.
set -uo pipefail
cd "$(dirname "$0")/.."
API="http://localhost:${RG_API_PORT:-8100}/api/v1"
source "$(dirname "$0")/lib-auth.sh"
docker compose ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
echo
curl -fsS -m 5 "$API/health" && echo || echo "API health endpoint unreachable"
rgcurl -fsS -m 5 "$API/system/overview" | python3 -c "
import sys, json
d = json.load(sys.stdin)
w = d['workers']
print(f\"workers: {w['total']} ({w['busy']} busy, {w['idle']} idle)  queue: {d['queue']['length']}  jobs: {d['jobs']}\")
ai = d['ai']
print(f\"ollama: {'reachable' if ai['reachable'] else 'unreachable'} model={ai['model']} installed={ai.get('model_installed')}\")
" 2>/dev/null || echo "overview unavailable"
docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}' $(docker compose ps -q) $(docker ps -q --filter label=com.rendergrid.managed-by=controller) 2>/dev/null
