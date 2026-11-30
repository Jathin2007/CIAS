#!/usr/bin/env bash
# Back up the RenderGrid database (custom-format pg_dump) to ./backups, and to S3 in hybrid mode.
#   ./scripts/backup.sh              backup now (keeps the 7 newest local copies)
#   ./scripts/backup.sh list         list local and S3 backups
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p backups
MODE=$(grep -E '^RG_STORAGE_MODE=' .env 2>/dev/null | cut -d= -f2 || echo local)
run_s3() { docker compose run --rm --no-deps -T -v "$PWD/backups:/backups" api python -m rendergrid.ops.backup "$@"; }

if [[ "${1:-}" == "list" ]]; then
  echo "Local:"; ls -l backups/*.dump 2>/dev/null | awk '{print "  " $NF " " $5 " bytes"}' || echo "  (none)"
  if [[ "$MODE" == "s3" ]]; then echo "S3:"; run_s3 list | python3 -c "import sys,json;[print('  %s %s bytes sha256 %s…' % (b['name'], b['bytes'], (b['sha256'] or '?')[:12])) for b in json.load(sys.stdin)]"; fi
  exit 0
fi

NAME="rendergrid-$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose exec -T postgres pg_dump -U rendergrid -d rendergrid -Fc -Z 6 > "backups/$NAME"
# A dump that pg_restore cannot list is not a backup.
ENTRIES=$(docker compose exec -T postgres pg_restore --list < "backups/$NAME" | grep -cv '^;' || true)
[[ "$ENTRIES" -gt 0 ]] || { echo "pg_restore cannot read the dump; aborting" >&2; rm -f "backups/$NAME"; exit 1; }
SHA=$(shasum -a 256 "backups/$NAME" | cut -d' ' -f1)
echo "$SHA  $NAME" > "backups/$NAME.sha256"
echo "Local backup: backups/$NAME ($(wc -c < "backups/$NAME" | tr -d ' ') bytes, $ENTRIES archive entries, sha256 ${SHA:0:16}…)"
if [[ "$MODE" == "s3" ]]; then
  run_s3 upload "/backups/$NAME" | python3 -c "import sys,json;d=json.load(sys.stdin);print('S3 backup:', d['key'], d['bytes'], 'bytes, version', d['version_id'], ', S3 checksum verified' if d['s3_checksum_verified'] else '')"
else
  echo "Local mode: not uploaded (switch to hybrid mode to keep backups in S3)."
fi
ls -1t backups/*.dump | tail -n +8 | while read -r old; do rm -f "$old" "$old.sha256"; done
