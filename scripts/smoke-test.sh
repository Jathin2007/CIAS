#!/usr/bin/env bash
# End-to-end check against the RUNNING stack: upload → compress → download → verify.
# Uses a real video (generated with host FFmpeg if none is given).
#   ./scripts/smoke-test.sh [path/to/video.mp4]
set -euo pipefail
cd "$(dirname "$0")/.."
API="http://localhost:${RG_API_PORT:-8100}/api/v1"
source "$(dirname "$0")/lib-auth.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

pass() { printf '  \033[32mPASS\033[0m %s\n' "$*"; }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$*"; exit 1; }
json() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }

VIDEO="${1:-}"
if [[ -z "$VIDEO" ]]; then
  VIDEO="$WORK/smoke.mp4"
  ffmpeg -hide_banner -loglevel error -y -f lavfi -i "testsrc2=size=1280x720:rate=30" \
    -f lavfi -i "sine=frequency=330:sample_rate=48000" -t 8 \
    -c:v libx264 -preset ultrafast -crf 16 -pix_fmt yuv420p -c:a aac -b:a 192k "$VIDEO"
fi
echo "Smoke test against $API with $(basename "$VIDEO") ($(du -h "$VIDEO" | cut -f1))"

curl -fsS "$API/health" | json "d['status']" | grep -q ok && pass "API healthy" || fail "API health"

UP=$(rgcurl -fsS -F "file=@$VIDEO;type=video/mp4" "$API/media")
ASSET=$(echo "$UP" | json "d['id']")
[[ "$(echo "$UP" | json "d['sha256']")" == "$(shasum -a 256 "$VIDEO" | cut -d' ' -f1)" ]] \
  && pass "upload stored, checksum matches ($ASSET)" || fail "checksum mismatch"

STRATEGY="${SMOKE_STRATEGY:-single}"
JOB=$(rgcurl -fsS -H 'Content-Type: application/json' \
  -d "{\"input_asset_id\":\"$ASSET\",\"strategy\":\"$STRATEGY\",\"segment_seconds\":2,\"params\":{\"crf\":30,\"preset\":\"veryfast\",\"max_height\":480}}" \
  "$API/jobs" | json "d['id']")
pass "$STRATEGY job queued ($JOB)"

for _ in $(seq 1 180); do
  STATE=$(rgcurl -fsS "$API/jobs/$JOB")
  STATUS=$(echo "$STATE" | json "d['status']")
  [[ "$STATUS" == completed || "$STATUS" == failed || "$STATUS" == cancelled ]] && break
  sleep 1
done
[[ "$STATUS" == completed ]] || fail "job ended as $STATUS: $(echo "$STATE" | json "d['error']")"
OUT=$(echo "$STATE" | json "d['output_asset']['id']")
pass "job completed: $(echo "$STATE" | json "f\"{len(d['tasks'])} task(s) on {len(d['workers'])} worker(s)\"")"

rgcurl -fsS -o "$WORK/out.mp4" "$API/media/$OUT/content?download=true"
H=$(ffprobe -v error -select_streams v:0 -show_entries stream=height -of csv=p=0 "$WORK/out.mp4")
[[ "$H" == 480 ]] && pass "downloaded output is a valid 480p video" || fail "unexpected output height $H"
SRC_F=$(ffprobe -v error -select_streams v:0 -count_packets -show_entries stream=nb_read_packets -of csv=p=0 "$VIDEO")
OUT_F=$(ffprobe -v error -select_streams v:0 -count_packets -show_entries stream=nb_read_packets -of csv=p=0 "$WORK/out.mp4")
[[ "$SRC_F" == "$OUT_F" ]] && pass "frame count preserved ($OUT_F frames)" || fail "frame count $OUT_F != source $SRC_F"
ffprobe -v error -select_streams a:0 -show_entries stream=codec_name -of csv=p=0 "$WORK/out.mp4" | grep -q aac \
  && pass "audio track present" || fail "audio track missing"
IN_B=$(stat -f%z "$VIDEO"); OUT_B=$(stat -f%z "$WORK/out.mp4")
python3 -c "print(f'  size {${IN_B}/1e6:.2f} MB -> {${OUT_B}/1e6:.2f} MB ({(1-${OUT_B}/${IN_B})*100:.1f}% smaller)')"

CODE=$(rgcurl -s -o /dev/null -w '%{http_code}' -H 'Range: bytes=0-1023' "$API/media/$OUT/content")
[[ "$CODE" == 206 ]] && pass "range requests supported (browser playback)" || fail "range request returned $CODE"

echo "All smoke checks passed. Job: http://localhost:${RG_WEB_PORT:-3000}/jobs/$JOB"
