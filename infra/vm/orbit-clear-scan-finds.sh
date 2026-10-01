#!/bin/bash
# Remove the bogus "Unknown device" rows of one network-discovery run (run by infra/host/Clear-OrbitScanFinds.ps1).
# stdin line 1: the sudo password (base64).
# Args: <run id> [--from <UTC> --to <UTC>] [--apply] [--skip-referenced]
# Without --apply it is a dry run (nothing changes). With --apply: first a pg_dump backup of the Orbit database to
# /opt/orbit/backups/pre-scan-purge-<time>.sql.gz, then the backend's own CLI deletes (app/discovery_cli.py).
set -euo pipefail
IFS= read -r LINE
PW="$(printf %s "$LINE" | tr -cd 'A-Za-z0-9+/=' | base64 -d)"
unset LINE
S() { printf "%s\n" "$PW" | sudo -S -p "" "$@"; }

RUN="${1:-}"
shift || true
if ! [[ "$RUN" =~ ^[0-9a-f]{6,32}$ ]]; then echo "not a run id: '$RUN'"; exit 2; fi
ARGS=(purge-scan-run --run "$RUN")
APPLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --from|--to)
      if ! [[ "${2:-}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then echo "not a UTC time: '${2:-}'"; exit 2; fi
      ARGS+=("$1" "$2"); shift 2 ;;
    --apply) APPLY=1; ARGS+=(--apply); shift ;;
    --skip-referenced) ARGS+=(--skip-referenced); shift ;;
    *) echo "unknown option: $1"; exit 2 ;;
  esac
done

if [ "$APPLY" = 1 ]; then
  TS="$(date +%Y%m%d-%H%M%S)"
  S mkdir -p /opt/orbit/backups
  S sh -c "docker exec orbit-postgres-1 sh -c 'pg_dump -U \"\$POSTGRES_USER\" -d orbit' | gzip > /opt/orbit/backups/pre-scan-purge-$TS.sql.gz"
  echo "backup: /opt/orbit/backups/pre-scan-purge-$TS.sql.gz ($(S du -h /opt/orbit/backups/pre-scan-purge-$TS.sql.gz | cut -f1))"
fi

rc=0
# stderr too, so the host script sees e.g. "No module named app.discovery_cli" (backend not deployed yet).
S /usr/local/bin/orbit-compose exec -T orbit-backend python -m app.discovery_cli "${ARGS[@]}" 2>&1 || rc=$?
unset PW
exit $rc
