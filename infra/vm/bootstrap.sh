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
set -Eeuo pipefail

ORBIT_HOME=/opt/orbit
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
chmod +x "$INFRA_DIR/vm/bootstrap.sh" "$INFRA_DIR/backup/orbit-backup.sh" 2>/dev/null || true

cat > /usr/local/bin/orbit-compose <<EOF
#!/bin/sh
# Orbit: docker compose with the right project, file and secrets.
exec docker compose --project-name orbit --project-directory "$INFRA_DIR" \\
    --env-file "$ENV_FILE" -f "$INFRA_DIR/docker-compose.yml" "\$@"
EOF
chmod 0755 /usr/local/bin/orbit-compose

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
env_set TZ "$TZ_NAME"
if [[ "$PORT_SET" == "alt" ]]; then env_set ORBIT_PUBLIC_HTTPS_PORT 9443; else env_set ORBIT_PUBLIC_HTTPS_PORT 8443; fi
chown root:root "$ENV_FILE"; chmod 0600 "$ENV_FILE"

# ---------------------------------------------------------------- 6. config + UI
log "6. MeshCentral config and dashboard files"
mesh_host="$(env_get MESH_SITE_NAME)"; mesh_host="${mesh_host:-mesh.orbit}"
https_port="$(env_get ORBIT_PUBLIC_HTTPS_PORT)"; https_port="${https_port:-8443}"
jq --arg host "$mesh_host" --argjson port "$https_port" \
   '.settings.cert = $host | .settings.aliasPort = $port' \
   "$INFRA_DIR/meshcentral/config.json" > "$ORBIT_HOME/meshcentral/config.json.new"
mv "$ORBIT_HOME/meshcentral/config.json.new" "$ORBIT_HOME/meshcentral/config.json"
chmod 0644 "$ORBIT_HOME/meshcentral/config.json"
info "MeshCentral: https://$mesh_host:$https_port"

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
orbit-compose pull --ignore-buildable --quiet
if [[ -f "$APP_DIR/backend/Dockerfile" ]]; then
    orbit-compose up -d --build
else
    warn "backend/Dockerfile not found yet; starting everything except orbit-backend"
    orbit-compose up -d --no-deps postgres zabbix-server zabbix-web zabbix-agent meshcentral syslog
    orbit-compose up -d --no-deps caddy
fi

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

orbit-compose ps

log "Done"
cat <<EOF
   Dashboard      : https://$(env_get ORBIT_SITE_NAME):$https_port     (user: $(env_get ORBIT_BOOTSTRAP_ADMIN_USER))
   MeshCentral    : https://$mesh_host:$https_port     (create the admin account NOW; first account becomes admin)
   Zabbix UI      : https://$(env_get ZABBIX_SITE_NAME):$https_port     (Admin / zabbix -> change it immediately)
   Secrets        : $ENV_FILE  (root only: sudo grep BOOTSTRAP_ADMIN_PASSWORD $ENV_FILE)
   Root CA cert   : $ORBIT_HOME/orbit-root-ca.crt  (copy to Windows: scp -P <ssh port> $GUEST_USER@127.0.0.1:$ORBIT_HOME/orbit-root-ca.crt .)
   Compose        : orbit-compose ps | logs -f <service> | up -d | down
   Backups        : $ORBIT_HOME/backups  (nightly 01:30, pulled to Windows by Pull-OrbitBackup.ps1)
EOF
