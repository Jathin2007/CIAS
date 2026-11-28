#!/usr/bin/env bash
# Prepare for a live demonstration: preflight, start, generate sample videos, smoke test.
# Sample videos are synthetic (FFmpeg test patterns) and written to ./samples (git-ignored).
set -euo pipefail
cd "$(dirname "$0")/.."
./scripts/preflight.sh || { echo "Preflight reported failures; fix them first." >&2; exit 1; }
./scripts/start.sh
mkdir -p samples
gen() { # name size seconds
  [[ -f "samples/$1" ]] && return
  ffmpeg -hide_banner -loglevel error -y -f lavfi -i "testsrc2=size=$2:rate=30" \
    -f lavfi -i "sine=frequency=440:sample_rate=48000" -t "$3" \
    -c:v libx264 -preset veryfast -crf 14 -pix_fmt yuv420p -c:a aac -b:a 192k "samples/$1"
  echo "  generated samples/$1 ($(du -h "samples/$1" | cut -f1))"
}
echo "Sample videos:"
gen demo-720p-20s.mp4 1280x720 20
gen demo-1080p-30s.mp4 1920x1080 30
if [[ -f .api-token ]]; then
  ./scripts/smoke-test.sh samples/demo-720p-20s.mp4
else
  echo "Skipping the smoke test: no .api-token yet. Run ./scripts/create-admin.sh, then this script again."
fi
echo "Ready. Open http://localhost:${RG_WEB_PORT:-3000}/media and upload a file from ./samples"
