#!/usr/bin/env bash
# Verify the 15 acceptance criteria against the running stack; writes docs/evidence/acceptance-*.md
# Takes ~6–10 minutes (it waits for real scale-up, a crash recovery and a scale-down).
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 scripts/acceptance.py "$@"
