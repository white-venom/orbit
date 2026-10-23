-- Orbit: runs once, on the first start of an EMPTY PostgreSQL data volume.
-- One PostgreSQL server, two databases with their own owners.
-- Passwords are set by 02-set-passwords.sh (SQL files cannot read environment variables).
-- Until then the roles have no password and cannot log in over TCP (scram auth).

CREATE ROLE zabbix LOGIN;
CREATE ROLE orbit LOGIN;

-- Zabbix wants UTF-8 (Zabbix docs: createdb -O zabbix -E Unicode -T template0 zabbix).
CREATE DATABASE zabbix OWNER zabbix ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE orbit  OWNER orbit  ENCODING 'UTF8' TEMPLATE template0;

REVOKE ALL ON DATABASE zabbix FROM PUBLIC;
REVOKE ALL ON DATABASE orbit  FROM PUBLIC;
GRANT CONNECT ON DATABASE zabbix TO zabbix;
GRANT CONNECT ON DATABASE orbit  TO orbit;
-- Request 148: database sizes on the Orbit server card (statistics only, no table data).
GRANT pg_read_all_stats TO orbit;
