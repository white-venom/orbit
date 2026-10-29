#!/usr/bin/env bash
# Orbit VM bootstrap. Run ONCE inside the Ubuntu 24.04 VM (running it again is safe: it repairs/updates).
#
#   From Windows (operator):  scp -P 2222 -i %USERPROFILE%\.ssh\orbit_ed25519 -r <repo> orbit@127.0.0.1:~/orbit-src
#   In the VM:                sudo bash ~/orbit-src/infra/vm/bootstrap.sh
#
# What it does:
#   1. apt upgrade + base tools, timezone, chrony (time sync), unattended security upgrades (no auto reboot)
#   2. Docker Engine + compose plugin from Docker's official apt repo (docs.docker.com/engine/install/ubuntu)
#   3. Docker address pools moved away from 172.17+/16 (office subnets may use those)
#   4. UFW: allow only 22/tcp, 443/tcp, 10051/tcp, 514/udp, 162/udp
#   5. /opt/orbit: copy of the repo (src/), secrets in /opt/orbit/.env (openssl rand), backups/
#   6. MeshCentral config rendered, frontend built in a throw-away node container (if frontend/ exists)
#   7. nightly backup timer (01:30), then "docker compose up -d"
#   8. mesh.orbit gets its fixed certificate (orbit-mesh-cert.sh, signed by Caddy's root CA), Caddy serves it,
#      and MeshCentral is restarted only when its config or that certificate changed (docs/security-review.md, N1)
#   9. Orbit's MeshCentral login for remote control: MeshCentral's login token key and account into .env
#      (ORBIT_MESH_TOKEN_KEY, ORBIT_MESH_USER; never printed), orbit-backend re-created when they change
#
# Options:
#   --source DIR       repo to copy from (default: the repo that contains this script)
#   --git URL          clone/pull from git instead of copying
#   --port-set main|alt  alt = this VM is reached on host port 9443 (test VM while orbit-live runs)
#   --docker-pool CIDR default 10.254.128.0/17 (split into /24 networks)
#   --docker-bip CIDR  default 10.254.127.1/24
#   --timezone TZ      default Asia/Kolkata
#   --skip-ui-build    do not build the frontend
#   --no-start         prepare everything but do not start the stack
#   --host-ips LIST    the Orbit PC's own addresses the dashboard answers on by IP (ORBIT_HOST_IPS in .env), e.g.
#                      "192.168.5.67, 192.168.22.67"; Update-OrbitVM.ps1 reads them from the PC at each deploy
set -Eeuo pipefail

ORBIT_HOME=/opt/orbit
HOST_IPS=""
SRC_DIR=""
GIT_URL=""
PORT_SET=main
DOCKER_POOL="10.254.128.0/17"
DOCKER_BIP="10.254.127.1/24"
TZ_NAME="Asia/Kolkata"
BUILD_UI=auto
START_STACK=yes
GUEST_USER="${SUDO_USER:-orbit}"

log()  { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
info() { printf '   %s\n' "$*"; }
warn() { printf '\033[1;33m   WARNING: %s\033[0m\n' "$*" >&2; }
die()  { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }
trap 'die "failed at line $LINENO: $BASH_COMMAND"' ERR

usage() { sed -n '2,30p' "$0"; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --source)        SRC_DIR="${2:?}"; shift 2 ;;
        --git)           GIT_URL="${2:?}"; shift 2 ;;
        --port-set)      PORT_SET="${2:?}"; shift 2 ;;
        --docker-pool)   DOCKER_POOL="${2:?}"; shift 2 ;;
        --docker-bip)    DOCKER_BIP="${2:?}"; shift 2 ;;
        --timezone)      TZ_NAME="${2:?}"; shift 2 ;;
        --host-ips)      HOST_IPS="${2:?}"; shift 2 ;;
        --skip-ui-build) BUILD_UI=no; shift ;;
        --no-start)      START_STACK=no; shift ;;
        -h|--help)       usage; exit 0 ;;
        *)               die "unknown option: $1 (see --help)" ;;
    esac
done

[[ $EUID -eq 0 ]] || die "run with sudo"
[[ "$PORT_SET" == "main" || "$PORT_SET" == "alt" ]] || die "--port-set must be main or alt"
if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    [[ "${VERSION_ID:-}" == "24.04" ]] || warn "tested on Ubuntu 24.04, this is ${PRETTY_NAME:-unknown}"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -z "$SRC_DIR" && -z "$GIT_URL" ]]; then
    SRC_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
fi
if [[ -n "$SRC_DIR" ]]; then
    [[ -f "$SRC_DIR/infra/docker-compose.yml" ]] || die "$SRC_DIR is not the Orbit repo (infra/docker-compose.yml missing)"
fi

ENV_FILE="$ORBIT_HOME/.env"
APP_DIR="$ORBIT_HOME/src"
INFRA_DIR="$APP_DIR/infra"

# Reads KEY from the .env file (last match wins).
env_get() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- || true; }
# Sets KEY=value in the .env file (replace or append).
env_set() {
    local key="$1" val="$2"
    if grep -qE "^${key}=" "$ENV_FILE"; then
        sed -i "s|^${key}=.*|${key}=${val}|" "$ENV_FILE"
    else
        printf '%s=%s\n' "$key" "$val" >> "$ENV_FILE"
    fi
}
# The same for secrets: the value never appears on a command line (sed's arguments show in `ps`). The line moves
# to the end of the file; the file stays root-only.
env_set_secret() {
    local key="$1" val="$2" tmp
    tmp="$(mktemp "$ENV_FILE.XXXXXX")" || return 1
    chmod 0600 "$tmp"
    grep -vE "^${key}=" "$ENV_FILE" > "$tmp" || true
    printf '%s=%s\n' "$key" "$val" >> "$tmp"
    mv -f "$tmp" "$ENV_FILE" && chown root:root "$ENV_FILE" && chmod 0600 "$ENV_FILE"
}

# ---------------------------------------------------------------- 1. base system
log "1. Base packages, timezone, time sync, security updates"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get -y -q -o Dpkg::Options::=--force-confold upgrade
apt-get -y -q install ca-certificates curl gnupg jq openssl chrony unattended-upgrades ufw rsync git
timedatectl set-timezone "$TZ_NAME"
systemctl enable --now chrony >/dev/null

cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
cat > /etc/apt/apt.conf.d/52orbit-unattended-upgrades <<'EOF'
// Orbit: security updates only (Ubuntu default origins). Never reboot on its own:
// a VM reboot stops monitoring; reboot by hand after office hours when /var/run/reboot-required exists.
Unattended-Upgrade::Automatic-Reboot "false";
Unattended-Upgrade::Remove-Unused-Dependencies "true";
EOF
systemctl enable --now unattended-upgrades >/dev/null

# ---------------------------------------------------------------- 2. docker
log "2. Docker Engine + compose plugin (official Docker apt repo)"
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    for pkg in docker.io docker-doc docker-compose docker-compose-v2 podman-docker containerd runc; do
        apt-get -y -q remove "$pkg" >/dev/null 2>&1 || true
    done
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    codename="$(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")"
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${codename} stable" \
        > /etc/apt/sources.list.d/docker.list
    apt-get update -q
    apt-get -y -q install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
else
    info "already installed: $(docker --version)"
fi

# ---------------------------------------------------------------- 3. docker daemon settings
log "3. Docker daemon: log rotation, live-restore, address pools $DOCKER_POOL"
mkdir -p /etc/docker
new_daemon="$(jq -n --arg bip "$DOCKER_BIP" --arg pool "$DOCKER_POOL" '{
    "log-driver": "local",
    "log-opts": {"max-size": "20m", "max-file": "5"},
    "live-restore": true,
    "bip": $bip,
    "default-address-pools": [{"base": $pool, "size": 24}]
}')"
if [[ ! -f /etc/docker/daemon.json ]] || [[ "$(jq -S . /etc/docker/daemon.json 2>/dev/null)" != "$(jq -S . <<<"$new_daemon")" ]]; then
    [[ -f /etc/docker/daemon.json ]] && cp /etc/docker/daemon.json "/etc/docker/daemon.json.bak.$(date +%s)"
    printf '%s\n' "$new_daemon" > /etc/docker/daemon.json
    systemctl restart docker
    info "daemon.json written, docker restarted"
    if docker network inspect orbit >/dev/null 2>&1; then
        warn "network 'orbit' already exists with its old subnet. To move it: orbit-compose down && orbit-compose up -d"
    fi
fi
systemctl enable --now docker >/dev/null

# ---------------------------------------------------------------- 4. firewall
log "4. UFW: allow 22/tcp 443/tcp 10051/tcp 514/udp 162/udp"
# Note: ports published by Docker bypass UFW (Docker writes its own iptables rules). That is acceptable here:
# the VM sits behind VirtualBox NAT, so only the forwarded ports can reach it anyway.
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
for rule in 22/tcp 443/tcp 10051/tcp 514/udp 162/udp; do ufw allow "$rule" >/dev/null; done
ufw --force enable >/dev/null
ufw status | sed 's/^/   /'

# ---------------------------------------------------------------- 5. /opt/orbit
log "5. /opt/orbit (code, secrets, backups)"
install -d -m 0755 "$ORBIT_HOME" "$ORBIT_HOME/meshcentral"
# Signed agent update packages (Publish-OrbitAgentUpdate.ps1), mounted read-only into the backend.
install -d -m 0755 "$ORBIT_HOME/agent-packages"
# Agent installer zips for new PCs (New-OrbitInstallerZip.ps1 -Upload), mounted read-only into the backend.
install -d -m 0755 "$ORBIT_HOME/agent-installer"
install -d -m 2750 -o root -g "$GUEST_USER" "$ORBIT_HOME/backups" 2>/dev/null || install -d -m 0750 "$ORBIT_HOME/backups"

if [[ -n "$GIT_URL" ]]; then
    if [[ -d "$APP_DIR/.git" ]]; then git -C "$APP_DIR" pull --ff-only; else git clone "$GIT_URL" "$APP_DIR"; fi
elif [[ "$(realpath "$SRC_DIR")" != "$(realpath -m "$APP_DIR")" ]]; then
    rsync -a --delete \
        --exclude '.git/' --exclude 'node_modules/' --exclude '.venv/' --exclude '__pycache__/' \
        --exclude '.env' --exclude 'chat-backup/' --exclude 'frontend/dist/' \
        "$SRC_DIR/" "$APP_DIR/"
    info "copied $SRC_DIR -> $APP_DIR"
fi
chmod +x "$INFRA_DIR/vm/bootstrap.sh" "$INFRA_DIR/backup/orbit-backup.sh" "$INFRA_DIR/vm/orbit-mesh-cert.sh" 2>/dev/null || true

cat > /usr/local/bin/orbit-compose <<EOF
#!/bin/sh
# Orbit: docker compose with the right project, file and secrets.
exec docker compose --project-name orbit --project-directory "$INFRA_DIR" \\
    --env-file "$ENV_FILE" -f "$INFRA_DIR/docker-compose.yml" "\$@"
EOF
chmod 0755 /usr/local/bin/orbit-compose
# Rollback switch for MeshCentral's agent certificate check: sudo orbit-mesh-hashcheck off|on|status
install -m 0755 "$INFRA_DIR/vm/orbit-mesh-hashcheck.sh" /usr/local/sbin/orbit-mesh-hashcheck
# The fixed mesh.orbit certificate and key (root only; mounted read-only into Caddy)
install -d -m 0700 "$ORBIT_HOME/mesh-cert"
# The dashboard's by-IP certificate: every ORBIT_HOST_IPS address in one (O143; root only, read-only in Caddy)
install -d -m 0700 "$ORBIT_HOME/ip-cert"

# Secrets: create .env once; later runs only add keys that are new in .env.example.
if [[ ! -f "$ENV_FILE" ]]; then
    install -m 0600 /dev/null "$ENV_FILE"
    info "creating $ENV_FILE with new random secrets"
fi
while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" =~ ^([A-Z0-9_]+)=(.*)$ ]] || continue
    key="${BASH_REMATCH[1]}"; val="${BASH_REMATCH[2]}"
    grep -qE "^${key}=" "$ENV_FILE" && continue
    if [[ "$val" == "__GENERATE__" ]]; then val="$(openssl rand -hex 24)"; fi
    printf '%s=%s\n' "$key" "$val" >> "$ENV_FILE"
done < "$INFRA_DIR/.env.example"
# MeshCentral is pinned (Orbit's add-on for its guest page is tested with that version only): an older .env with
# ":latest", no tag or no value gets the pin from .env.example; any other explicit pin is left alone.
mesh_image="$(env_get MESHCENTRAL_IMAGE)"
mesh_pin="$(grep -E '^MESHCENTRAL_IMAGE=' "$INFRA_DIR/.env.example" | tail -n 1 | cut -d= -f2-)"
if [[ -n "$mesh_pin" && ( -z "$mesh_image" || "$mesh_image" == *:latest || "${mesh_image##*/}" != *:* ) ]]; then
    env_set MESHCENTRAL_IMAGE "$mesh_pin"
    info "MESHCENTRAL_IMAGE ${mesh_image:-(not set)} -> $mesh_pin (the MeshCentral version Orbit is tested with)"
fi
env_set TZ "$TZ_NAME"
# The Orbit PC's own addresses (only digits, dots, commas and spaces are accepted; anything else keeps the old value).
if [[ -n "$HOST_IPS" ]]; then
    if [[ "$HOST_IPS" =~ ^[0-9.,\ ]+$ ]]; then env_set ORBIT_HOST_IPS "$HOST_IPS"; else warn "--host-ips ignored (unexpected characters)"; fi
fi
if [[ "$PORT_SET" == "alt" ]]; then env_set ORBIT_PUBLIC_HTTPS_PORT 9443; else env_set ORBIT_PUBLIC_HTTPS_PORT 8443; fi
chown root:root "$ENV_FILE"; chmod 0600 "$ENV_FILE"

# ---------------------------------------------------------------- 6. config + UI
log "6. MeshCentral config and dashboard files"
mesh_host="$(env_get MESH_SITE_NAME)"; mesh_host="${mesh_host:-mesh.orbit}"
https_port="$(env_get ORBIT_PUBLIC_HTTPS_PORT)"; https_port="${https_port:-8443}"
# MeshCentral offers 2-step verification only when its certificate name contains a dot.
[[ "$mesh_host" == *.* ]] || warn "MESH_SITE_NAME '$mesh_host' has no dot: MeshCentral then offers no 2-step verification"
# Agent certificate check (docs/security-review.md, N1): on = ignoreAgentHashCheck false. "off" is the rollback.
hash_check="$(env_get MESH_AGENT_HASH_CHECK)"
if [[ "$hash_check" != "on" && "$hash_check" != "off" ]]; then
    warn "MESH_AGENT_HASH_CHECK='$hash_check' is not on/off; using on"
    hash_check=on
fi
[[ "$hash_check" == "off" ]] && warn "MeshCentral agent certificate check is OFF (MESH_AGENT_HASH_CHECK=off). Turn it on: sudo orbit-mesh-hashcheck on"
jq --arg host "$mesh_host" --argjson port "$https_port" --argjson ignore "$([[ "$hash_check" == "off" ]] && echo true || echo false)" \
   '.settings.cert = $host | .settings.aliasPort = $port | .settings.ignoreAgentHashCheck = $ignore' \
   "$INFRA_DIR/meshcentral/config.json" > "$ORBIT_HOME/meshcentral/config.json.new"
mv "$ORBIT_HOME/meshcentral/config.json.new" "$ORBIT_HOME/meshcentral/config.json"
chmod 0644 "$ORBIT_HOME/meshcentral/config.json"
info "MeshCentral: https://$mesh_host:$https_port (agent certificate check: $hash_check)"

ui_dist="$(env_get ORBIT_UI_DIST)"; ui_dist="${ui_dist:-$APP_DIR/frontend/dist}"
if [[ -f "$APP_DIR/frontend/package.json" && "$BUILD_UI" != "no" ]]; then
    info "building the frontend in a node:22-alpine container (no Node on the VM)"
    docker run --rm -v "$APP_DIR/frontend:/app" -w /app node:22-alpine \
        sh -c 'if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi && npm run build'
    ui_dist="$APP_DIR/frontend/dist"
    env_set ORBIT_UI_DIST "$ui_dist"
fi
if [[ ! -f "$ui_dist/index.html" ]]; then
    warn "no frontend build found; serving a placeholder page"
    ui_dist="$ORBIT_HOME/ui-placeholder"
    mkdir -p "$ui_dist"
    printf '%s\n' '<!doctype html><title>Orbit</title><h1>Orbit</h1><p>Dashboard not built yet. API: <a href="/api/health">/api/health</a></p>' > "$ui_dist/index.html"
    env_set ORBIT_UI_DIST "$ui_dist"
fi

# ---------------------------------------------------------------- 7. backups
log "7. Nightly backup timer (01:30)"
install -m 0755 "$INFRA_DIR/backup/orbit-backup.sh" /usr/local/sbin/orbit-backup
install -m 0644 "$INFRA_DIR/backup/orbit-backup.service" /etc/systemd/system/orbit-backup.service
install -m 0644 "$INFRA_DIR/backup/orbit-backup.timer" /etc/systemd/system/orbit-backup.timer
systemctl daemon-reload
systemctl enable --now orbit-backup.timer >/dev/null
systemctl list-timers orbit-backup.timer --no-pager | sed 's/^/   /'

# ---------------------------------------------------------------- 8. start
if [[ "$START_STACK" != "yes" ]]; then
    log "Prepared. Not starting (--no-start). Start later with: orbit-compose up -d"
    exit 0
fi

log "8. Starting the Orbit stack"
# mesh.orbit TLS (docs/security-review.md, N1). Caddy serves a fixed certificate for mesh.orbit
# (MESH_TLS_MODE=file) once it exists. Without its files Caddy would not start at all, so fall back to
# Caddy's internal certificate until it is made again below.
MESH_CERT_DIR="$ORBIT_HOME/mesh-cert"
MESH_STATE="$ORBIT_HOME/meshcentral/.applied"
if [[ "$(env_get MESH_TLS_MODE)" == "file" ]] && ! [[ -s "$MESH_CERT_DIR/mesh.crt" && -s "$MESH_CERT_DIR/mesh.key" ]]; then
    warn "mesh.orbit certificate files are missing; Caddy uses its internal certificate until they are made again"
    env_set MESH_TLS_MODE internal
fi
IP_CERT_DIR="$ORBIT_HOME/ip-cert"
if [[ "$(env_get IP_TLS_MODE)" == "file" ]] && ! [[ -s "$IP_CERT_DIR/ip.crt" && -s "$IP_CERT_DIR/ip.key" ]]; then
    warn "the by-IP certificate files are missing; Caddy uses its internal certificates until they are made again"
    env_set IP_TLS_MODE internal
fi
orbit-compose pull --ignore-buildable --quiet
if [[ -f "$APP_DIR/backend/Dockerfile" ]]; then
    orbit-compose up -d --build
else
    warn "backend/Dockerfile not found yet; starting everything except orbit-backend"
    orbit-compose up -d --no-deps postgres zabbix-server zabbix-web zabbix-agent meshcentral syslog
    orbit-compose up -d --no-deps caddy
fi

# Request 148: the Orbit server card shows the Zabbix database size too. pg_database_size() on another database needs
# CONNECT on it or the read-only pg_read_all_stats role; the role reads statistics only, never table data. Idempotent.
for _ in $(seq 1 15); do
    if orbit-compose exec -T postgres psql -U postgres -d postgres -qtAc "GRANT pg_read_all_stats TO orbit" >/dev/null 2>&1; then
        break
    fi
    sleep 2
done

info "waiting for Caddy's local CA root certificate..."
for _ in $(seq 1 30); do
    if orbit-compose exec -T caddy test -f /data/caddy/pki/authorities/local/root.crt 2>/dev/null; then
        orbit-compose exec -T caddy cat /data/caddy/pki/authorities/local/root.crt > "$ORBIT_HOME/orbit-root-ca.crt"
        chmod 0644 "$ORBIT_HOME/orbit-root-ca.crt"
        break
    fi
    sleep 2
done
[[ -s "$ORBIT_HOME/orbit-root-ca.crt" ]] || warn "root certificate not found yet; re-run this script later"

# SHA-384 of a certificate (lower case hex, no colons): the value MeshCentral and its agents compare.
file_sha384() { openssl x509 -in "$1" -noout -fingerprint -sha384 2>/dev/null | cut -d= -f2 | tr -d ':' | tr 'A-F' 'a-f' || true; }
# The same for the certificate Caddy serves for host name $1 on this VM's port 443 (empty if none).
served_sha384() {
    timeout 10 openssl s_client -connect 127.0.0.1:443 -servername "$1" </dev/null 2>/dev/null \
        | openssl x509 -noout -fingerprint -sha384 2>/dev/null | cut -d= -f2 | tr -d ':' | tr 'A-F' 'a-f' || true
}
# Waits up to $3 seconds until the log of container $1 since its last start matches the regex $2.
log_wait() {
    local since
    since="$(docker inspect -f '{{.State.StartedAt}}' "$1" 2>/dev/null)" || return 1
    for _ in $(seq 1 $(( $3 / 3 ))); do
        if docker logs --since "$since" "$1" 2>&1 | grep -E "$2" >/dev/null; then return 0; fi
        sleep 3
    done
    return 1
}

# Makes or renews the fixed mesh.orbit certificate (signed by Caddy's root CA, read in place in the caddy-data
# volume, never copied) and makes Caddy serve it. Returns 1 with a warning on any problem. Agents keep working
# then: MeshCentral reads whatever certificate Caddy serves (certUrl).
mesh_tls_setup() {
    local caddy_id ca_dir out rc=0 want got=""
    caddy_id="$(orbit-compose ps -q caddy 2>/dev/null || true)"
    [[ -n "$caddy_id" ]] || { warn "mesh.orbit certificate: the caddy container is not running"; return 1; }
    ca_dir="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$caddy_id")/caddy/pki/authorities/local"
    [[ -s "$ca_dir/root.crt" && -s "$ca_dir/root.key" ]] || { warn "mesh.orbit certificate: Caddy's root CA not found yet; re-run this script later"; return 1; }
    out="$(bash "$INFRA_DIR/vm/orbit-mesh-cert.sh" --ca-cert "$ca_dir/root.crt" --ca-key "$ca_dir/root.key" \
        --out "$MESH_CERT_DIR" --name "$mesh_host" 2>&1)" || rc=$?
    printf '%s\n' "$out" | sed 's/^/   /'
    [[ "$rc" == 0 || "$rc" == 3 ]] || { warn "mesh.orbit certificate could not be made (exit $rc)"; return 1; }
    if [[ "$(env_get MESH_TLS_MODE)" != "file" ]]; then
        env_set MESH_TLS_MODE file
        info "Caddy: mesh.orbit now uses the fixed certificate (re-creating the caddy container)"
        orbit-compose up -d --no-deps caddy || { warn "could not re-create caddy"; return 1; }
    elif [[ "$rc" == 3 ]]; then
        info "Caddy: new mesh.orbit certificate, restarting caddy"
        orbit-compose restart caddy >/dev/null || { warn "could not restart caddy"; return 1; }
    fi
    want="$(file_sha384 "$MESH_CERT_DIR/mesh.crt")"
    for _ in $(seq 1 30); do
        got="$(served_sha384 "$mesh_host")"
        if [[ -n "$got" && "$got" == "$want" ]]; then info "Caddy serves the fixed $mesh_host certificate (SHA-384 ${want:0:16}...)"; return 0; fi
        sleep 2
    done
    warn "Caddy does not serve the fixed $mesh_host certificate (served: ${got:-nothing}, expected: $want)"
    return 1
}

# Restarts MeshCentral only when its rendered config, the mesh.orbit certificate or the TLS mode changed since
# the last successful run (its config is a bind mount, and "up -d" does not restart it for a new file).
# After the restart MeshCentral reads the certificate from Caddy (certUrl) and logs its SHA-384.
mesh_state() {
    { cat "$ORBIT_HOME/meshcentral/config.json"
      if [[ -f "$MESH_CERT_DIR/mesh.crt" ]]; then cat "$MESH_CERT_DIR/mesh.crt"; fi
      echo "tls=$(env_get MESH_TLS_MODE)"; } | sha256sum | cut -d' ' -f1
}
mesh_apply() {
    local want mc_id since started loaded served
    want="$(mesh_state)"
    if [[ -f "$MESH_STATE" && "$(cat "$MESH_STATE")" == "$want" ]]; then
        info "MeshCentral: config and certificate unchanged (not restarted)"; return 0
    fi
    mc_id="$(orbit-compose ps -q meshcentral 2>/dev/null || true)"
    [[ -n "$mc_id" ]] || { warn "MeshCentral is not running"; return 1; }
    # A new MeshCentral makes its own keys on its first start (can take minutes): never restart it in the middle.
    started="$(date -d "$(docker inspect -f '{{.State.StartedAt}}' "$mc_id")" +%s 2>/dev/null || echo 0)"
    if (( $(date +%s) - started < 600 )); then
        log_wait "$mc_id" 'server running on port' 300 || { warn "MeshCentral has not finished starting; restart it later: sudo orbit-compose restart meshcentral"; return 1; }
    fi
    info "MeshCentral: config or certificate changed, restarting it (agents reconnect by themselves)"
    orbit-compose restart meshcentral >/dev/null || { warn "could not restart meshcentral"; return 1; }
    log_wait "$mc_id" 'Loaded web certificate from|Failed to load web certificate' 120 \
        || { warn "MeshCentral has not read the certificate from Caddy yet (it reads it again when an agent connects)"; return 1; }
    since="$(docker inspect -f '{{.State.StartedAt}}' "$mc_id")"
    loaded="$(docker logs --since "$since" "$mc_id" 2>&1 | sed -n 's/.*SHA384 cert hash: *\([0-9a-f]*\).*/\1/p' | tail -n 1)"
    served="$(served_sha384 "$mesh_host")"
    if [[ -n "$loaded" && "$loaded" == "$served" ]]; then
        info "MeshCentral expects the certificate Caddy serves (SHA-384 ${loaded:0:16}...)"
        echo "$want" > "$MESH_STATE"
        return 0
    fi
    warn "MeshCentral expects ${loaded:-nothing} but Caddy serves ${served:-nothing} (check: infra\\host\\Test-OrbitMeshTls.ps1)"
    return 1
}

# O143 (29 Oct 2026): the dashboard opened by IP. Behind the VM's NAT Caddy can't tell which host address a browser
# dialled, so it served the 192.168.5.67 certificate for every address (a warning on 22.67, 25.67, 71.67, 72.67).
# One certificate with every ORBIT_HOST_IPS address (signed by Caddy's root, like mesh.orbit's) fixes that; it is
# renewed when the address list changes (a new office cable). Any problem keeps Caddy's own certificates.
ip_tls_setup() {
    local caddy_id ca_dir ips out rc=0 want got=""
    ips="$(env_get ORBIT_HOST_IPS)"
    [[ -n "$ips" ]] || { warn "by-IP certificate: ORBIT_HOST_IPS is empty"; return 1; }
    caddy_id="$(orbit-compose ps -q caddy 2>/dev/null || true)"
    [[ -n "$caddy_id" ]] || { warn "by-IP certificate: the caddy container is not running"; return 1; }
    ca_dir="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$caddy_id")/caddy/pki/authorities/local"
    [[ -s "$ca_dir/root.crt" && -s "$ca_dir/root.key" ]] || { warn "by-IP certificate: Caddy's root CA not found yet"; return 1; }
    out="$(bash "$INFRA_DIR/vm/orbit-mesh-cert.sh" --ca-cert "$ca_dir/root.crt" --ca-key "$ca_dir/root.key" \
        --out "$IP_CERT_DIR" --ips "$ips" --base ip 2>&1)" || rc=$?
    printf '%s\n' "$out" | grep -v '^sha384:' | sed 's/^/   /'
    [[ "$rc" == 0 || "$rc" == 3 ]] || { warn "the by-IP certificate could not be made (exit $rc)"; return 1; }
    if [[ "$(env_get IP_TLS_MODE)" != "file" ]]; then
        env_set IP_TLS_MODE file
        info "Caddy: the dashboard by IP now uses one certificate for $ips (re-creating the caddy container)"
        orbit-compose up -d --no-deps caddy || { warn "could not re-create caddy"; env_set IP_TLS_MODE internal; return 1; }
    elif [[ "$rc" == 3 ]]; then
        info "Caddy: new by-IP certificate, restarting caddy"
        orbit-compose restart caddy >/dev/null || { warn "could not restart caddy"; return 1; }
    fi
    # The check a browser makes: no host name sent (default_sni), the certificate must be ours.
    want="$(file_sha384 "$IP_CERT_DIR/ip.crt")"
    for _ in $(seq 1 30); do
        got="$(timeout 10 openssl s_client -connect 127.0.0.1:443 -noservername </dev/null 2>/dev/null \
            | openssl x509 -noout -fingerprint -sha384 2>/dev/null | cut -d= -f2 | tr -d ':' | tr 'A-F' 'a-f' || true)"
        if [[ -n "$got" && "$got" == "$want" ]]; then info "Caddy serves the by-IP certificate for $ips"; return 0; fi
        sleep 2
    done
    warn "Caddy does not serve the by-IP certificate (served: ${got:-nothing}); back to its own certificates"
    env_set IP_TLS_MODE internal
    orbit-compose up -d --no-deps caddy >/dev/null 2>&1 || true
    return 1
}

log "mesh.orbit certificate and MeshCentral (agent certificate check)"
mesh_tls_setup || warn "mesh.orbit keeps Caddy's internal certificate for now; agents still connect"
log "the dashboard's by-IP certificate (every office address)"
ip_tls_setup || warn "the dashboard by IP keeps Caddy's own certificates for now (a warning on the other office addresses)"
mesh_apply || warn "MeshCentral may still use its old settings; re-run this script or: sudo orbit-compose restart meshcentral"
if [[ "$(env_get MESH_TLS_MODE)" != "file" && "$hash_check" == "on" ]]; then
    warn "agent certificate check is on without the fixed certificate: remote-desktop tunnels may fail for a few minutes after each Caddy certificate renewal"
fi

# Orbit's MeshCentral login (Phase 2 remote control, backend/app/mesh/client.py): MeshCentral's login token key and
# the MeshCentral account Orbit acts as go into .env (root only, never printed); orbit-backend is re-created when they
# change. The key is read from MeshCentral's own database file, read-only. `meshcentral --logintokenkey` prints the
# same key, but it starts a second MeshCentral process that loads and rewrites (compacts) that database file while
# the server is running, so it is not used here. Returns 1 with a warning on any problem; never stops the bootstrap.
MESH_DB=/opt/meshcentral/meshcentral-data/meshcentral.db
mesh_login_setup() {
    local mc_id conf_key="" key="" db="" users="" user="" cur_user cur_key changed=no
    mc_id="$(orbit-compose ps -q meshcentral 2>/dev/null || true)"
    [[ -n "$mc_id" ]] || { warn "MeshCentral login: the meshcentral container is not running"; return 1; }
    # A key in MeshCentral's config would win over the one in its database (meshcentral.js).
    conf_key="$(jq -r '(.settings // {}) | with_entries(.key |= ascii_downcase) | .logincookieencryptionkey // empty' \
        "$ORBIT_HOME/meshcentral/config.json" 2>/dev/null || true)"
    # MeshCentral makes its key at its first start: wait for it a little.
    for _ in $(seq 1 20); do
        db="$(docker exec "$mc_id" cat "$MESH_DB" 2>/dev/null || true)"
        key="$conf_key"
        if [[ -z "$key" ]]; then
            key="$(printf '%s\n' "$db" | jq -R -r 'fromjson? | select(type == "object" and ._id == "LoginCookieEncryptionKey") | .key // empty' 2>/dev/null | tail -n 1 || true)"
        fi
        [[ -n "$db" && "$key" =~ ^[0-9a-fA-F]{160,}$ ]] && break
        sleep 3
    done
    if [[ -z "$db" ]]; then
        warn "MeshCentral login: could not read MeshCentral's database file ($MESH_DB)"; return 1
    fi
    if ! [[ "$key" =~ ^[0-9a-fA-F]{160,}$ ]]; then
        warn "MeshCentral login: MeshCentral has no login token key yet (it makes one when it starts); re-run this script in a few minutes"
        key=""; return 1
    fi
    # Accounts of the default domain, oldest first: "<user id> admin|user" (only ids and rights, nothing else).
    users="$(printf '%s\n' "$db" | jq -R -s -r '
        reduce (split("\n")[] | fromjson? | select(type == "object" and has("_id"))) as $d ({};
            if $d["$$deleted"] == true then del(.[$d._id]) else .[$d._id] = $d end)
        | [.[] | select(.type? == "user" and ((.domain // "") == ""))] | sort_by(.creation // 0)[]
        | "\(._id) \(if .siteadmin == 4294967295 then "admin" else "user" end)"' 2>/dev/null || true)"
    db=""
    cur_user="$(env_get ORBIT_MESH_USER)"
    # Keep an account set by hand while it exists; else the oldest full site admin (who made the Orbit device group).
    if [[ -n "$cur_user" ]] && printf '%s\n' "$users" | awk -v u="$cur_user" '$1 == u { f = 1 } END { exit !f }'; then
        user="$cur_user"
    else
        user="$(printf '%s\n' "$users" | awk '$2 == "admin" { print $1; exit }')"
    fi
    if [[ -z "$user" ]]; then
        warn "MeshCentral login: MeshCentral has no admin account yet. Create it (https://$mesh_host:$https_port), then run this script again"
        key=""; return 1
    fi
    if ! [[ "$user" =~ ^user//[A-Za-z0-9._@~-]+$ ]]; then
        warn "MeshCentral login: unexpected MeshCentral account id '$user'"; key=""; return 1
    fi
    cur_key="$(env_get ORBIT_MESH_TOKEN_KEY)"
    if [[ "$cur_key" != "$key" ]]; then env_set_secret ORBIT_MESH_TOKEN_KEY "$key" || { key=""; cur_key=""; return 1; }; changed=yes; fi
    key=""; cur_key=""
    if [[ "$cur_user" != "$user" ]]; then env_set_secret ORBIT_MESH_USER "$user" || return 1; changed=yes; fi
    info "MeshCentral login: Orbit acts as $user; login token key set (not shown)"
    if [[ "$changed" == "yes" ]]; then
        info "re-creating orbit-backend with the new MeshCentral login"
        orbit-compose up -d --no-deps orbit-backend >/dev/null || { warn "could not re-create orbit-backend"; return 1; }
    fi
    return 0
}

log "Orbit's MeshCentral login (remote control)"
mesh_login_setup || warn "remote control stays off until this works; run this script again (check: infra\\host\\Test-OrbitMeshLink.ps1)"

orbit-compose ps

log "Done"
cat <<EOF
   Dashboard      : https://$(env_get ORBIT_SITE_NAME):$https_port     (user: $(env_get ORBIT_BOOTSTRAP_ADMIN_USER))
   MeshCentral    : https://$mesh_host:$https_port     (create the admin account NOW; first account becomes admin)
   Mesh TLS       : $(env_get MESH_TLS_MODE) certificate, agent certificate check $hash_check  (rollback: sudo orbit-mesh-hashcheck off)
   Remote control : Orbit acts as $(env_get ORBIT_MESH_USER) in MeshCentral  (check: infra\host\Test-OrbitMeshLink.ps1)
   Zabbix UI      : https://$(env_get ZABBIX_SITE_NAME):$https_port     (Admin / zabbix -> change it immediately)
   Secrets        : $ENV_FILE  (root only: sudo grep BOOTSTRAP_ADMIN_PASSWORD $ENV_FILE)
   Root CA cert   : $ORBIT_HOME/orbit-root-ca.crt  (copy to Windows: scp -P <ssh port> $GUEST_USER@127.0.0.1:$ORBIT_HOME/orbit-root-ca.crt .)
   Compose        : orbit-compose ps | logs -f <service> | up -d | down
   Backups        : $ORBIT_HOME/backups  (nightly 01:30, pulled to Windows by Pull-OrbitBackup.ps1)
EOF
