# Sourced by the scripts that call the API. The script token lives in .api-token (git-ignored,
# mode 600) as a curl config line, so it is never on a command line where `ps` could show it.
# Create it with ./scripts/create-admin.sh (or `python -m rendergrid.manage issue-token <user>`).
RG_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RG_TOKEN_FILE="${RG_TOKEN_FILE:-$RG_ROOT/.api-token}"
rgcurl() {
  if [[ ! -f "$RG_TOKEN_FILE" ]]; then
    echo "No API token at $RG_TOKEN_FILE — run ./scripts/create-admin.sh first" >&2
    return 22
  fi
  curl -K "$RG_TOKEN_FILE" "$@"
}
