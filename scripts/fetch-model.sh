#!/usr/bin/env bash
# Download the pinned Whisper speech model into the rg-models volume (once; needs internet).
# Afterwards transcription and subtitles work fully offline. ~148 MB (Systran/faster-whisper-base,
# MIT licence, pinned revision; the weights file is checked against its published SHA-256).
#   ./scripts/fetch-model.sh            (run ./scripts/start.sh first: it creates the volume)
set -euo pipefail
cd "$(dirname "$0")/.."
docker volume inspect rendergrid_rg-models >/dev/null 2>&1 \
  || { echo "The rg-models volume does not exist yet: run ./scripts/start.sh first." >&2; exit 1; }
# The volume starts root-owned; give the image's unprivileged user (uid 10001) a place to write.
docker run --rm --user 0 --network none -v rendergrid_rg-models:/m rendergrid/python:dev \
  sh -c 'mkdir -p /m/whisper && chown 10001:10001 /m /m/whisper'
# A one-off API container (it has the internet-facing edge network) with the volume writable at /models-rw.
docker compose run --rm --no-deps -T -v rendergrid_rg-models:/models-rw api \
  python -m rendergrid.speech.fetch --model "${1:-base}" --dest /models-rw
