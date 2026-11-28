#!/usr/bin/env bash
# Run the same video through the single and segmented strategies on the current
# worker pool and print measured wall-clock times. Results are whatever this
# machine produces — they are reported as measured, favourable or not.
#   ./scripts/compare-strategies.sh path/to/video.mp4 [segment_seconds] [preset]
set -euo pipefail
cd "$(dirname "$0")/.."
API="http://localhost:${RG_API_PORT:-8100}/api/v1"
source "$(dirname "$0")/lib-auth.sh"
VIDEO="${1:?usage: $0 video.mp4 [segment_seconds] [preset]}"
SEG="${2:-6}"
PRESET="${3:-veryfast}"
WORKERS=$(rgcurl -fsS "$API/cluster" | python3 -c "import sys,json;s=json.load(sys.stdin)['state'] or {};print(sum(1 for w in s.get('workers',[]) if w['health']=='healthy'))")

ASSET=$(rgcurl -fsS -F "file=@$VIDEO;type=video/mp4" "$API/media" | python3 -c "import sys,json;print(json.load(sys.stdin)['id'])")
run() { # strategy
  local body="{\"input_asset_id\":\"$ASSET\",\"strategy\":\"$1\",\"segment_seconds\":$SEG,\"mode\":\"turbo\",\"params\":{\"crf\":26,\"preset\":\"$PRESET\"}}"
  local job; job=$(rgcurl -fsS -H 'Content-Type: application/json' -d "$body" "$API/jobs" | python3 -c "import sys,json;print(json.load(sys.stdin)['id'])")
  while :; do
    s=$(rgcurl -fsS "$API/jobs/$job" | python3 -c "import sys,json;print(json.load(sys.stdin)['status'])")
    [[ "$s" == completed || "$s" == failed || "$s" == cancelled ]] && break
    sleep 1
  done
  rgcurl -fsS "$API/jobs/$job" | python3 -c "
import sys, json
from datetime import datetime
d = json.load(sys.stdin)
p = lambda t: datetime.fromisoformat(t.replace('Z', '+00:00'))
wall = (p(d['finished_at']) - p(d['created_at'])).total_seconds() if d['finished_at'] else float('nan')
busy = sum((p(t['finished_at']) - p(t['started_at'])).total_seconds() for t in d['tasks'] if t['started_at'] and t['finished_at'])
out = d['output_asset'] or {}
print(f\"{d['strategy']:<10} {d['status']:<9} wall {wall:7.2f}s  task-time {busy:7.2f}s  tasks {len(d['tasks']):>3}  \"
      f\"workers {len(d['workers'])}  frames {out.get('video_frames') or '-'}  output {out.get('size_bytes', 0)/1e6:.2f} MB  job {d['id'][:8]}\")
"
}
echo "Video $(basename "$VIDEO") · preset $PRESET · segments ${SEG}s · $WORKERS worker container(s) on one machine"
run single
run segmented
