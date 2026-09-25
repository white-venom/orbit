#!/bin/bash
# Read-only summary of what is in the live Orbit database (run by infra/host/Get-OrbitLiveStatus.ps1).
# The sudo password arrives base64-encoded on stdin.
set -euo pipefail
IFS= read -r LINE
PW="$(printf %s "$LINE" | tr -cd 'A-Za-z0-9+/=' | base64 -d)"
unset LINE
S() { printf "%s\n" "$PW" | sudo -S -p "" "$@"; }
Q() { S docker exec orbit-postgres-1 sh -c "psql -U \"\$POSTGRES_USER\" -d orbit -tAF ' | ' -c \"$1\""; }

echo "--- devices (type | state | found by | count)"
Q "select type, state, coalesce(discovered_by, '-'), count(*) from devices group by 1,2,3 order by 4 desc"
echo "--- totals (branches | rooms | lines | firewalls | users | rdp sessions | logon events)"
Q "select (select count(*) from branches), (select count(*) from rooms), (select count(*) from lines), (select count(*) from firewalls), (select count(*) from users), (select count(*) from rdp_sessions), (select count(*) from logon_events)"
if [ "${1:-}" = "--admin-password" ]; then
  echo "ADMINPW:$(S grep -m1 '^ORBIT_BOOTSTRAP_ADMIN_PASSWORD=' /opt/orbit/.env | cut -d= -f2- | base64 -w0)"
fi
unset PW
