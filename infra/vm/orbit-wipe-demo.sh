#!/bin/bash
# Remove demo data from the live Orbit database, keeping user accounts (logins) and the schema.
# 1) pg_dump backup to /opt/orbit/backups/pre-wipe-<time>.sql.gz  2) truncate every table except
# users + alembic_version  3) restart the backend. In data_source=zabbix the backend never re-seeds
# demo data; real devices come back from Zabbix. Run by infra/host/Clear-OrbitDemoData.ps1.
# The sudo password arrives base64-encoded on stdin.
set -euo pipefail
IFS= read -r LINE
PW="$(printf %s "$LINE" | tr -cd 'A-Za-z0-9+/=' | base64 -d)"
unset LINE
S() { printf "%s\n" "$PW" | sudo -S -p "" "$@"; }

SRC="$(S grep -m1 '^ORBIT_DATA_SOURCE=' /opt/orbit/.env | cut -d= -f2- || true)"
if [ "$SRC" = "demo" ]; then echo "ORBIT_DATA_SOURCE=demo: demo data would be seeded again. Stopping."; exit 1; fi

TS="$(date +%Y%m%d-%H%M%S)"
S mkdir -p /opt/orbit/backups
S sh -c "docker exec orbit-postgres-1 sh -c 'pg_dump -U \"\$POSTGRES_USER\" -d orbit' | gzip > /opt/orbit/backups/pre-wipe-$TS.sql.gz"
echo "backup: /opt/orbit/backups/pre-wipe-$TS.sql.gz ($(S du -h /opt/orbit/backups/pre-wipe-$TS.sql.gz | cut -f1))"

# The SQL goes in as a file: a quoted heredoc keeps $$ literal (inside double quotes the shell
# would replace it with its process id).
SQLF="$(mktemp)"
cat > "$SQLF" <<'SQL'
DO $wipe$ DECLARE t text; BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename NOT IN ('users', 'alembic_version') LOOP
    EXECUTE format('TRUNCATE TABLE %I RESTART IDENTITY CASCADE', t);
  END LOOP;
END $wipe$;
SQL
S docker cp "$SQLF" orbit-postgres-1:/tmp/orbit-wipe.sql
rm -f "$SQLF"
S docker exec orbit-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d orbit -v ON_ERROR_STOP=1 -f /tmp/orbit-wipe.sql && rm -f /tmp/orbit-wipe.sql'
echo "tables emptied (users kept)"
S docker restart orbit-orbit-backend-1 >/dev/null
echo "backend restarted"
unset PW
