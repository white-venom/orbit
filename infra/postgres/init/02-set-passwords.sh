#!/bin/bash
# Orbit: runs once after 01-create-dbs.sql, on the first start of an empty data volume.
# The postgres image sources *.sh files in /docker-entrypoint-initdb.d, so this runs even without +x.
# To change a password later:  orbit-compose exec postgres psql -U postgres -c "ALTER ROLE orbit PASSWORD '...'"
set -e

if [ -z "${ZABBIX_DB_PASSWORD:-}" ] || [ -z "${ORBIT_DB_PASSWORD:-}" ]; then
    echo "02-set-passwords.sh: ZABBIX_DB_PASSWORD and ORBIT_DB_PASSWORD must be set" >&2
    exit 1
fi

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
    -v zpw="$ZABBIX_DB_PASSWORD" -v opw="$ORBIT_DB_PASSWORD" <<'EOSQL'
ALTER ROLE zabbix WITH PASSWORD :'zpw';
ALTER ROLE orbit  WITH PASSWORD :'opw';
EOSQL

echo "02-set-passwords.sh: passwords set for roles zabbix and orbit"
