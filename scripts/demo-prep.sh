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
# A spoken sample for the AI Workspace (macOS text-to-speech; synthetic, but real speech for Whisper).
if [[ ! -f samples/demo-speech-en.mp4 ]] && command -v say >/dev/null; then
  tmp="$(mktemp -d)"
  say -v Samantha -o "$tmp/talk.aiff" "Welcome to RenderGrid. This platform processes video on one laptop. \
A controller watches demand and starts up to three worker containers when jobs arrive. \
Each worker is an unprivileged container with one gigabyte of memory and two processors. \
If a worker crashes, its task is released within five seconds and another worker finishes it. \
Videos can be stored in a private S3 bucket, and tasks can travel through an SQS queue. \
Subtitles like these are produced by the Whisper model running locally, so nothing leaves this machine."
  ffmpeg -hide_banner -loglevel error -y -f lavfi -i "testsrc2=size=1280x720:rate=30" -i "$tmp/talk.aiff" -shortest \
    -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p -c:a aac -b:a 128k samples/demo-speech-en.mp4
  rm -rf "$tmp"
  echo "  generated samples/demo-speech-en.mp4 ($(du -h samples/demo-speech-en.mp4 | cut -f1))"
fi
if [[ -f .api-token ]]; then
  ./scripts/smoke-test.sh samples/demo-720p-20s.mp4
else
  echo "Skipping the smoke test: no .api-token yet. Run ./scripts/create-admin.sh, then this script again."
fi
echo "Ready. Open http://localhost:${RG_WEB_PORT:-3000}/media and upload a file from ./samples"
