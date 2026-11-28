#!/usr/bin/env bash
# Create a RenderGrid account (default: the first admin) and a script token for the shell scripts.
#   ./scripts/create-admin.sh [username] [role]       role: admin (default) | operator | viewer
# The password is typed at a hidden prompt inside the api container — never passed as an argument.
set -euo pipefail
cd "$(dirname "$0")/.."
USER_NAME="${1:-admin}"
ROLE="${2:-admin}"
docker compose exec api python -m rendergrid.manage create-user "$USER_NAME" --role "$ROLE"
if [[ "$ROLE" == "admin" ]]; then
  TOKEN=$(docker compose exec -T api python -m rendergrid.manage issue-token "$USER_NAME" | tr -d '\r')
  [[ "$TOKEN" == rgt_* ]] || { echo "could not issue a script token" >&2; exit 1; }
  umask 077
  printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" > .api-token
  chmod 600 .api-token
  echo "Script token written to .api-token (git-ignored, mode 600; valid 90 days; revocable on the Security page)."
fi
echo "Sign in at http://localhost:${RG_WEB_PORT:-3000}/login"
