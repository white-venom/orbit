#!/usr/bin/env bash
# Orbit nightly backup (inside the VM). Installed by bootstrap.sh as /usr/local/sbin/orbit-backup,
# run by orbit-backup.timer at 01:30. Manual run: sudo orbit-backup
#
# Writes /opt/orbit/backups/<yyyy-mm-dd_HHMM>/ :
#   globals.sql          PostgreSQL roles
#   orbit.dump           Orbit database (pg_dump custom format; restore with pg_restore)
#   zabbix.dump          Zabbix database (raw history* tables skipped unless ORBIT_BACKUP_ZABBIX_HISTORY=yes;
#                        trends, config, events and inventory are always included)
#   meshcentral.tar.gz   MeshCentral data + files (device list, agent certs, users)
#   caddy-data.tar.gz    Caddy local CA (keep it: a new CA means re-trusting the root cert on every PC)
#   door-ca.tar.gz       the outside door's CA (private key; without it every PC outside needs a new certificate)
#   policy-key.tar.gz    the restriction-policy signing key (private; without it PCs distrust a rebuilt server's policies)
#   n8n.tar.gz           n8n data (only if the n8n container exists)
#   agent-packages.tar.gz, orbit-releases-packages.tar.gz   signed agent update packages (host-published, uploaded)
#   orbit-secrets.tar.gz /opt/orbit/.env + rendered configs  (SECRETS: the backup folder is root:orbit 0750)
#   SHA256SUMS
# Keeps ORBIT_BACKUP_KEEP_DAYS (14) days. Also deletes firewall syslog files older than ORBIT_SYSLOG_KEEP_DAYS (30),
# and the traffic / web filter files (usage/) older than ORBIT_SYSLOG_USAGE_KEEP_DAYS (3).
# Windows pulls the folders with infra/host/Pull-OrbitBackup.ps1 (scp over the 127.0.0.1:2222 forward).
set -Eeuo pipefail

ENV_FILE=/opt/orbit/.env
COMPOSE=/usr/local/bin/orbit-compose
trap 'echo "orbit-backup: FAILED at line $LINENO: $BASH_COMMAND" >&2' ERR

env_get() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- || true; }

BACKUP_ROOT="$(env_get ORBIT_BACKUP_DIR)";          BACKUP_ROOT="${BACKUP_ROOT:-/opt/orbit/backups}"
KEEP_DAYS="$(env_get ORBIT_BACKUP_KEEP_DAYS)";      KEEP_DAYS="${KEEP_DAYS:-14}"
ZBX_HISTORY="$(env_get ORBIT_BACKUP_ZABBIX_HISTORY)"; ZBX_HISTORY="${ZBX_HISTORY:-no}"
SYSLOG_DAYS="$(env_get ORBIT_SYSLOG_KEEP_DAYS)";    SYSLOG_DAYS="${SYSLOG_DAYS:-30}"
USAGE_DAYS="$(env_get ORBIT_SYSLOG_USAGE_KEEP_DAYS)"; USAGE_DAYS="${USAGE_DAYS:-3}"
GROUP="$(stat -c %G "$BACKUP_ROOT" 2>/dev/null || echo root)"

[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }
mkdir -p "$BACKUP_ROOT"

# Free space check: need at least 2x the last backup (or 2 GB).
last_dir="$(find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -name '20*' ! -name '*.partial' | sort | tail -n 1)"
last_size_kb=1048576
if [[ -n "$last_dir" ]]; then last_size_kb="$(du -sk "$last_dir" | cut -f1)"; fi
need_kb=$(( last_size_kb * 2 ))
if (( need_kb < 2097152 )); then need_kb=2097152; fi
free_kb="$(df -Pk "$BACKUP_ROOT" | awk 'NR==2 {print $4}')"
if (( free_kb < need_kb )); then
    echo "orbit-backup: not enough space in $BACKUP_ROOT (free ${free_kb} KB, need ${need_kb} KB)" >&2
    exit 1
fi

stamp="$(date +%F_%H%M)"
work="$BACKUP_ROOT/$stamp.partial"
final="$BACKUP_ROOT/$stamp"
rm -rf "$work"; mkdir -p "$work"
echo "orbit-backup: writing $final"

# --- PostgreSQL
$COMPOSE exec -T postgres pg_dumpall -U postgres --globals-only > "$work/globals.sql"
$COMPOSE exec -T postgres pg_dump -U postgres -Fc -d orbit > "$work/orbit.dump"
zbx_args=(-U postgres -Fc -d zabbix)
if [[ "$ZBX_HISTORY" != "yes" ]]; then
    zbx_args+=(--exclude-table-data='history*')
fi
$COMPOSE exec -T postgres pg_dump "${zbx_args[@]}" > "$work/zabbix.dump"

# --- MeshCentral (NeDB files; copied while running, MeshCentral's own autoBackup is a second copy)
$COMPOSE exec -T meshcentral tar czf - -C /opt/meshcentral meshcentral-data meshcentral-files > "$work/meshcentral.tar.gz"

# --- Caddy local CA
$COMPOSE exec -T caddy tar czf - -C /data caddy > "$work/caddy-data.tar.gz"

# --- the outside door's CA (backend/app/door_ca.py, volume orbit-door-ca). Restore: put the folder back into the
# volume (owner 10001, key mode 600) before the stack starts; the door-ca job then copies its certificate for Caddy.
if $COMPOSE exec -T orbit-backend test -d /srv/orbit-door-ca; then
    $COMPOSE exec -T orbit-backend tar czf - -C /srv orbit-door-ca > "$work/door-ca.tar.gz"
fi

# --- the restriction-policy signing key (backend policy signing, volume orbit-policy-key). Without it a rebuilt
# server signs with a new key and every PC distrusts its policy until it gets the new public key. Restore: put the
# folder back into the volume (owner 10001, key mode 600) before the stack starts.
if $COMPOSE exec -T orbit-backend test -d /srv/orbit-policy-key; then
    $COMPOSE exec -T orbit-backend tar czf - -C /srv orbit-policy-key > "$work/policy-key.tar.gz"
fi

# --- n8n (phase 5, only if running)
if [[ -n "$($COMPOSE ps -q n8n 2>/dev/null)" ]]; then
    $COMPOSE exec -T n8n tar czf - -C /home/node .n8n > "$work/n8n.tar.gz"
fi

# --- signed agent update packages (public files; the DB rows point at them)
if [[ -d /opt/orbit/agent-packages ]]; then
    tar czf "$work/agent-packages.tar.gz" -C /opt/orbit agent-packages
fi
# The update packages of release bundles uploaded on the dashboard (volume orbit-releases). Their installer zips are
# left out (large, and they carry the Zabbix key): the host PC keeps every Orbit-Release-<version>.zip to upload again.
if $COMPOSE exec -T orbit-backend test -d /srv/orbit-releases/packages; then
    $COMPOSE exec -T orbit-backend tar czf - -C /srv/orbit-releases packages > "$work/orbit-releases-packages.tar.gz"
fi

# --- secrets and rendered config
secret_files=(.env meshcentral/config.json)
[[ -f /opt/orbit/orbit-root-ca.crt ]] && secret_files+=(orbit-root-ca.crt)
tar czf "$work/orbit-secrets.tar.gz" -C /opt/orbit "${secret_files[@]}"

# --- checksums, permissions, publish
( cd "$work" && sha256sum -- * > SHA256SUMS )
chown -R "root:$GROUP" "$work"
chmod 0750 "$work"; chmod 0640 "$work"/*
mv "$work" "$final"
echo "orbit-backup: done, $(du -sh "$final" | cut -f1)"

# --- retention
find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -name '20*' -mtime +"$KEEP_DAYS" -print -exec rm -rf {} +
find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -name '*.partial' -mtime +1 -exec rm -rf {} +
$COMPOSE exec -T syslog find /var/log/orbit-syslog -type f -name 'fw-*.log' -mtime +"$SYSLOG_DAYS" -delete || true
# Per-firewall copies follow the same retention. Traffic / web filter logs (usage/) are only the raw input of
# "data used per site", whose counts live in the Orbit database, so they are kept a few days only.
$COMPOSE exec -T syslog find /var/log/orbit-syslog/by-firewall -type f -name '*.log' -mtime +"$SYSLOG_DAYS" -delete || true
$COMPOSE exec -T syslog find /var/log/orbit-syslog/usage -type f -name 'usage-*.log' -mtime +"$USAGE_DAYS" -delete || true
# syslog-ng's own messages and counters, and the over-the-rate-limit samples (intake limits, security review C6).
$COMPOSE exec -T syslog find /var/log/orbit-syslog/intake -type f -name '*.log' -mtime +"$SYSLOG_DAYS" -delete || true
