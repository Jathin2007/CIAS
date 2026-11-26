#!/usr/bin/env bash
# Read-only environment checks. Changes nothing.
set -uo pipefail
cd "$(dirname "$0")/.."
ok()   { printf '  \033[32mOK\033[0m   %s\n' "$*"; }
warn() { printf '  \033[33mWARN\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31mFAIL\033[0m %s\n' "$*"; FAILED=1; }
FAILED=0

echo "RenderGrid preflight"
[[ "$(uname -m)" == arm64 ]] && ok "Apple Silicon (arm64)" || warn "architecture $(uname -m) — images are multi-arch but untested"

if docker info >/dev/null 2>&1; then
  ok "Docker $(docker version --format '{{.Server.Version}}') reachable"
  MEM=$(docker info --format '{{.MemTotal}}')
  GB=$(python3 -c "print(round($MEM/1024**3,1))")
  python3 -c "import sys; sys.exit(0 if $MEM >= 5.5*1024**3 else 1)" && ok "Docker VM memory ${GB} GiB" \
    || warn "Docker VM memory ${GB} GiB (6 GiB+ recommended)"
else
  bad "Docker is not running"
fi
docker compose version >/dev/null 2>&1 && ok "$(docker compose version)" || bad "docker compose missing"

FREE_GB=$(df -g "$HOME" | awk 'NR==2{print $4}')
(( FREE_GB >= 10 )) && ok "free disk ${FREE_GB} GiB" || warn "free disk ${FREE_GB} GiB (<10 GiB)"

command -v ffmpeg >/dev/null && ok "host ffmpeg (used by demo/smoke scripts only)" || warn "host ffmpeg missing — smoke test needs a video path argument"

for p in "${RG_WEB_PORT:-3000}" "${RG_API_PORT:-8100}"; do
  if lsof -nP -iTCP:"$p" -sTCP:LISTEN >/dev/null 2>&1; then
    docker ps --filter label=com.docker.compose.project=rendergrid --format '{{.Ports}}' 2>/dev/null | grep -q ":$p->" \
      && ok "port $p in use by RenderGrid" || bad "port $p is used by another process (set RG_*_PORT in .env)"
  else
    ok "port $p free"
  fi
done

if curl -fsS -m 3 http://localhost:11434/api/version >/dev/null 2>&1; then
  ok "Ollama reachable on localhost:11434"
  curl -fsS -m 3 http://localhost:11434/api/tags | grep -q '"qwen2.5:3b"' && ok "qwen2.5:3b installed" || warn "qwen2.5:3b not installed"
else
  warn "Ollama not reachable — AI features will report offline; media processing is unaffected"
fi

[[ -f .env ]] && ok ".env present" || warn ".env missing — start.sh will create it"
exit $FAILED
