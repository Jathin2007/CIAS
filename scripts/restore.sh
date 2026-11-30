#!/usr/bin/env bash
# Restore a RenderGrid database backup.
#   ./scripts/restore.sh <name.dump>              verify: restore into a scratch database, compare row counts
#   ./scripts/restore.sh <name.dump> --from-s3    the same, downloading (and re-hashing) the S3 copy first
#   ./scripts/restore.sh <name.dump> --into-live  replace the live database (asks you to type RESTORE)
set -euo pipefail
cd "$(dirname "$0")/.."
NAME="${1:?usage: $0 <rendergrid-YYYYMMDDTHHMMSSZ.dump> [--from-s3] [--into-live]}"
[[ "$NAME" =~ ^rendergrid-[0-9]{8}T[0-9]{6}Z\.dump$ ]] || { echo "unexpected backup name" >&2; exit 2; }
shift
FROM_S3=0; LIVE=0
for a in "$@"; do case "$a" in --from-s3) FROM_S3=1 ;; --into-live) LIVE=1 ;; *) echo "unknown option $a" >&2; exit 2 ;; esac; done
mkdir -p backups
if [[ $FROM_S3 == 1 ]]; then
  docker compose run --rm --no-deps -T -v "$PWD/backups:/backups" api python -m rendergrid.ops.backup download "$NAME" "/backups/restore-$NAME" >/dev/null
  FILE="backups/restore-$NAME"; echo "Downloaded from S3 and SHA-256 verified: $FILE"
else
  FILE="backups/$NAME"
  [[ -f "$FILE" ]] || { echo "no local $FILE (use --from-s3)" >&2; exit 1; }
  if [[ -f "$FILE.sha256" ]]; then
    [[ "$(shasum -a 256 "$FILE" | cut -d' ' -f1)" == "$(cut -d' ' -f1 "$FILE.sha256")" ]] || { echo "SHA-256 mismatch; refusing" >&2; exit 1; }
    echo "Local SHA-256 verified."
  fi
fi
PSQL=(docker compose exec -T postgres psql -U rendergrid -tA)
counts() { "${PSQL[@]}" -d "$1" -c "SELECT string_agg(t || '=' || n, ' ' ORDER BY t) FROM (SELECT c.relname AS t, (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM %I', c.relname), false, true, '')))[1]::text AS n FROM pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace WHERE s.nspname = 'public' AND c.relkind = 'r') x"; }

if [[ $LIVE == 0 ]]; then
  SCRATCH=rendergrid_restore_check
  "${PSQL[@]}" -d postgres -c "DROP DATABASE IF EXISTS $SCRATCH" >/dev/null
  "${PSQL[@]}" -d postgres -c "CREATE DATABASE $SCRATCH" >/dev/null
  docker compose exec -T postgres pg_restore -U rendergrid -d "$SCRATCH" --no-owner --exit-on-error < "$FILE"
  echo "Restored into scratch database $SCRATCH. Row counts (backup vs live now):"
  B=$(counts "$SCRATCH"); L=$(counts rendergrid)
  python3 - "$B" "$L" <<'PY'
import sys
b = dict(x.split("=") for x in sys.argv[1].split()); l = dict(x.split("=") for x in sys.argv[2].split())
for t in sorted(set(b) | set(l)):
    print(f"  {t:24} backup {b.get(t, '—'):>7}   live {l.get(t, '—'):>7}{'' if b.get(t) == l.get(t) else '   (changed since the backup)'}")
print(f"  {len(b)} tables restored")
PY
  "${PSQL[@]}" -d postgres -c "DROP DATABASE $SCRATCH" >/dev/null
  echo "Scratch database dropped; the live database was not touched."
  exit 0
fi

echo "This REPLACES the live RenderGrid database with $NAME. Media files are not changed."
read -r -p "Type RESTORE to continue: " ok
[[ "$ok" == "RESTORE" ]] || { echo "cancelled"; exit 1; }
docker compose stop api controller cloud-agent frontend >/dev/null 2>&1 || true
docker ps -q --filter label=com.rendergrid.managed-by=controller | xargs -r docker stop >/dev/null
docker compose exec -T postgres pg_restore -U rendergrid -d rendergrid --clean --if-exists --no-owner --exit-on-error < "$FILE"
echo "Live database restored. Starting RenderGrid…"
./scripts/start.sh
