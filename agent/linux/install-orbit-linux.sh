#!/usr/bin/env bash
# install-orbit-linux.sh - the Orbit agent installer for Linux PCs and servers.
#
# Installs Zabbix Agent 2 (7.0 LTS), the Orbit collectors (one Python program) with their root data timer, and the
# MeshCentral agent, the same way agent/installer/Install-Orbit.ps1 does on Windows. Run it as root on
# Ubuntu 18.04+, Debian 10+ or RHEL / Rocky / AlmaLinux / Oracle Linux 8+. Safe to run again: a re-run changes only
# what is different and keeps the device's identity.
#
#   sudo ./install-orbit-linux.sh               install, or re-run with the same result
#   sudo ./install-orbit-linux.sh --upgrade     keep role, server and port set from /var/lib/orbit/installed.json
#   sudo ./install-orbit-linux.sh --uninstall   remove everything Orbit added (the package configs come back)
#   sudo ./install-orbit-linux.sh --dry-run     show what would be done; change nothing
#
# Options:
#   --server IP[,IP]       Orbit host candidates (default 192.168.5.67,192.168.72.67). The ones on this machine's
#                          own network are tried first; the first that answers on the Zabbix port wins.
#   --port-set main|alt    main: Zabbix 10051, HTTPS 8443 (default). alt: 20051 / 9443 (the test VM).
#   --role auto|pc|server  default auto (a desktop login screen or a laptop = pc, else server)
#   --mesh-id ID           MeshCentral device group id: download the Mesh agent from https://mesh.orbit:<port>
#                          when bin/ has no meshagent (MeshCentral -> group -> Add Agent -> Linux shows the id)
#   --skip-mesh            do not install the MeshCentral agent
#   --force-mesh           reinstall the MeshCentral agent even when it is installed
#   --psk-identity NAME    Zabbix PSK identity (default orbit-agents, or the one of the previous install)
#   -h, --help
#
# Optional settings file next to this script: install-orbit-linux.settings, lines KEY=VALUE with the keys
# ORBIT_SERVER, PORT_SET, ROLE, MESH_ID, PSK_IDENTITY. It is read as data (never run as a script); command-line
# options win.
#
# Package layout (agent/linux/README.md): install-orbit-linux.sh, orbit_setup.py, VERSION, collectors/,
# zabbix/, systemd/ and bin/ (orbit-root-ca.crt, orbit-zabbix.psk, optional packages/zabbix-agent2 .deb / .rpm,
# optional meshagent + meshagent.msh). Log: /var/log/orbit-install.log (root only).

set -Eeuo pipefail
umask 022
export LC_ALL=C
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ORBIT_VERSION=$(tr -d ' \r\n' < "$SCRIPT_DIR/VERSION" 2>/dev/null || true)
[[ "$ORBIT_VERSION" =~ ^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6}$ ]] || ORBIT_VERSION=0.1.0

PREFIX=/opt/orbit
DATA_DIR=/var/lib/orbit
STATE_FILE=$DATA_DIR/installed.json
ZBX_DIR=/etc/zabbix
ZBX_CONF=$ZBX_DIR/zabbix_agent2.conf
ZBX_CONF_BACKUP=$ZBX_CONF.orbit-orig
ZBX_USERPARAM=$ZBX_DIR/zabbix_agent2.d/orbit-linux.conf
PSK_FILE=$ZBX_DIR/orbit-zabbix.psk
UNIT_DIR=/etc/systemd/system
LOG_FILE=/var/log/orbit-install.log
DEFAULT_SERVERS=192.168.5.67,192.168.72.67
ORBIT_NAMES="orbit mesh.orbit zabbix.orbit n8n.orbit"
CONF_MARKER=Orbit-Linux-Agent-Config

MODE=install
DRY=0
SERVERS=""
PORT_SET=""
ROLE=auto
MESH_ID=""
SKIP_MESH=0
FORCE_MESH=0
PSK_IDENTITY=""
WARNINGS=0
DRY_ARGS=()

PY=""
OS_ID=""; OS_LIKE=""; OS_VERSION_ID=""; OS_MAJOR=""; OS_PRETTY=""; UBUNTU_CODENAME=""
PKG_FAMILY=unknown; PKG_TOOL=""; ARCH=""; DEB_ARCH=""
ZBX_BY_ORBIT=0; ZBX_REPO_BY_ORBIT=0; MESH_BY_ORBIT=0; CLOUD_HOSTS=0
PREV_SERVER=""; PREV_PSK_IDENTITY=""
PICKED=""; SRC_IP=""; SERVER_ACTIVE=""; HOST_METADATA=""; DEVICE_KEY=""; ZBX_HOSTNAME=""; ZPORT=10051; HPORT=8443
TLS_TEXT=""; PSK_ID_USED=""; CONFIG_CHANGED=0

# ---------------------------------------------------------------- output
log()  { printf '%s [INFO] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
warn() { printf '%s [WARN] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; WARNINGS=$((WARNINGS + 1)); }
err()  { printf '%s [ERROR] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
die()  { err "$*"; err "=== Orbit $MODE FAILED ==="; exit 1; }
# Reports an unexpected failure once, in the main shell (not for checks inside $(...) that the caller handles).
on_error() {
    if [ "${BASH_SUBSHELL:-0}" -gt 0 ]; then return 0; fi
    err "Unexpected error at line $1 (command: $2)"
    err "=== Orbit $MODE FAILED (see $LOG_FILE) ==="
}
trap 'on_error "$LINENO" "$BASH_COMMAND"' ERR

# True when the text of $2 contains the line-start word $1 (no "grep -q" in a pipe: with pipefail an early exit of
# grep can make the pipe look failed).
has_line() { case $'\n'"$2" in *$'\n'"$1"*) return 0 ;; esac; return 1; }

usage() { sed -n '2,/^# optional meshagent/p' "$0" | sed 's/^# \{0,1\}//'; }

# Runs a command, or only shows it with --dry-run.
do_run() {
    if [ "$DRY" -eq 1 ]; then log "DRY-RUN: $*"; return 0; fi
    "$@"
}

setup_py() { "$PY" -I "$SCRIPT_DIR/orbit_setup.py" "$@"; }
collect_py() { "$PY" -I "$SCRIPT_DIR/collectors/orbit_collect.py" "$@"; }

start_log() {
    [ "$DRY" -eq 1 ] && return 0
    if [ -L "$LOG_FILE" ]; then rm -f "$LOG_FILE"; fi
    touch "$LOG_FILE"
    chmod 600 "$LOG_FILE"
    chown root:root "$LOG_FILE"
    exec > >(tee -a "$LOG_FILE") 2>&1
}

# ---------------------------------------------------------------- arguments and settings
need_value() {
    if [ "$#" -lt 2 ] || [ -z "$2" ]; then echo "$1 needs a value (try --help)" >&2; exit 2; fi
}

parse_args() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --server) need_value "$@"; SERVERS=$2; shift 2 ;;
            --port-set) need_value "$@"; PORT_SET=$2; shift 2 ;;
            --role) need_value "$@"; ROLE=$2; shift 2 ;;
            --mesh-id) need_value "$@"; MESH_ID=$2; shift 2 ;;
            --psk-identity) need_value "$@"; PSK_IDENTITY=$2; shift 2 ;;
            --skip-mesh) SKIP_MESH=1; shift ;;
            --force-mesh) FORCE_MESH=1; shift ;;
            --upgrade) MODE=upgrade; shift ;;
            --uninstall) MODE=uninstall; shift ;;
            --dry-run) DRY=1; DRY_ARGS=(--dry-run); shift ;;
            -h|--help) usage; exit 0 ;;
            *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
        esac
    done
}

load_settings() {
    local f="$SCRIPT_DIR/install-orbit-linux.settings" line key val
    [ -f "$f" ] || return 0
    log "Settings file: $f"
    while IFS= read -r line || [ -n "$line" ]; do
        line=${line%%#*}
        line=${line//$'\r'/}
        case "$line" in *=*) ;; *) continue ;; esac
        key=${line%%=*}
        key=${key//[[:space:]]/}
        val=${line#*=}
        val="${val#"${val%%[![:space:]]*}"}"
        val="${val%"${val##*[![:space:]]}"}"
        val=${val#\"}; val=${val%\"}; val=${val#\'}; val=${val%\'}
        case "$key" in
            ORBIT_SERVER) [ -n "$SERVERS" ] || SERVERS=$val ;;
            PORT_SET) [ -n "$PORT_SET" ] || PORT_SET=$val ;;
            ROLE) [ "$ROLE" != auto ] || ROLE=$val ;;
            MESH_ID) [ -n "$MESH_ID" ] || MESH_ID=$val ;;
            PSK_IDENTITY) [ -n "$PSK_IDENTITY" ] || PSK_IDENTITY=$val ;;
            "") ;;
            *) warn "Settings: unknown key '$key' ignored" ;;
        esac
    done < "$f"
}

validate_options() {
    PORT_SET=$(printf '%s' "${PORT_SET:-main}" | tr '[:upper:]' '[:lower:]')
    case "$PORT_SET" in
        main) ZPORT=10051; HPORT=8443 ;;
        alt) ZPORT=20051; HPORT=9443 ;;
        *) die "--port-set must be main or alt, not '$PORT_SET'" ;;
    esac
    case "$ROLE" in auto|pc|server) ;; *) die "--role must be auto, pc or server, not '$ROLE'" ;; esac
    MESH_ID=${MESH_ID#mesh//}
    # shellcheck disable=SC2016  # a literal "$" in a regular expression
    local mesh_re='^[A-Za-z0-9@$_-]{16,128}$' id_re='^[A-Za-z0-9._-]{1,64}$'
    if [ -n "$MESH_ID" ] && ! [[ "$MESH_ID" =~ $mesh_re ]]; then
        die "--mesh-id does not look like a MeshCentral group id: '$MESH_ID'"
    fi
    if [ -n "$PSK_IDENTITY" ] && ! [[ "$PSK_IDENTITY" =~ $id_re ]]; then
        die "--psk-identity must be 1-64 characters: letters, digits, . _ -"
    fi
}

# ---------------------------------------------------------------- system
detect_os() {
    [ -r /etc/os-release ] || die "/etc/os-release not found: this Linux is not supported"
    # shellcheck disable=SC1091
    OS_ID=$(. /etc/os-release && printf '%s' "${ID:-}")
    # shellcheck disable=SC1091
    OS_LIKE=$(. /etc/os-release && printf '%s' "${ID_LIKE:-}")
    # shellcheck disable=SC1091
    OS_VERSION_ID=$(. /etc/os-release && printf '%s' "${VERSION_ID:-}")
    # shellcheck disable=SC1091
    OS_PRETTY=$(. /etc/os-release && printf '%s' "${PRETTY_NAME:-Linux}")
    # shellcheck disable=SC1091
    UBUNTU_CODENAME=$(. /etc/os-release && printf '%s' "${UBUNTU_CODENAME:-}")
    OS_MAJOR=${OS_VERSION_ID%%.*}
    ARCH=$(uname -m)
    case "$OS_ID" in
        ubuntu|debian) PKG_FAMILY=deb ;;
        rhel|rocky|almalinux|ol|centos) PKG_FAMILY=rpm ;;
        *)
            case " $OS_LIKE " in
                *" debian "*|*" ubuntu "*) PKG_FAMILY=deb ;;
                *" rhel "*|*" fedora "*|*" centos "*) PKG_FAMILY=rpm ;;
                *) PKG_FAMILY=unknown ;;
            esac ;;
    esac
    if [ "$PKG_FAMILY" = deb ]; then
        DEB_ARCH=$(dpkg --print-architecture 2>/dev/null || echo amd64)
    elif [ "$PKG_FAMILY" = rpm ]; then
        if command -v dnf >/dev/null 2>&1; then PKG_TOOL=dnf; else PKG_TOOL=yum; fi
    fi
    log "System: $OS_PRETTY ($OS_ID $OS_VERSION_ID, $ARCH, packages: $PKG_FAMILY)"
    [ -d /run/systemd/system ] || die "systemd is not running: the Orbit Linux agent needs a systemd-based Linux"
}

find_python() {
    local p
    for p in /usr/bin/python3 /usr/libexec/platform-python /usr/bin/python3.12 /usr/bin/python3.11 \
             /usr/bin/python3.9 /usr/bin/python3.8 /usr/bin/python3.6; do
        if [ -x "$p" ] && "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 6) else 1)' 2>/dev/null; then
            PY=$p
            return 0
        fi
    done
    return 1
}

ensure_python() {
    if find_python; then
        log "Python: $PY ($("$PY" -c 'import platform; print(platform.python_version())'))"
        return 0
    fi
    if [ "$DRY" -eq 1 ]; then die "No Python 3.6+ found; a real run installs python3 first. The dry run stops here."; fi
    log "No Python 3.6+ found: installing python3"
    case "$PKG_FAMILY" in
        deb) apt-get update -q || warn "apt-get update reported errors"
             DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3 ;;
        rpm) "$PKG_TOOL" install -y python3 ;;
        *) die "Install Python 3.6 or newer, then run this installer again" ;;
    esac
    find_python || die "Python 3.6+ is needed and could not be installed"
    log "Python: $PY"
}

# ---------------------------------------------------------------- Zabbix Agent 2
zbx_binary() {
    if [ -x /usr/sbin/zabbix_agent2 ]; then echo /usr/sbin/zabbix_agent2; return 0; fi
    command -v zabbix_agent2 2>/dev/null || return 1
}

zbx_version() {
    local b
    b=$(zbx_binary) || return 1
    "$b" -V 2>/dev/null | sed -n '1s/.*(Zabbix) \([0-9][0-9.]*\).*/\1/p'
}

# The newest existing file of the given names (version order).
newest_file() {
    local f list=""
    for f in "$@"; do [ -f "$f" ] && list="$list$f"$'\n'; done
    [ -n "$list" ] || return 1
    printf '%s' "$list" | sort -V | tail -n 1
}

bundled_zabbix_package() {
    local dir="$SCRIPT_DIR/bin/packages"
    [ -d "$dir" ] || return 1
    case "$PKG_FAMILY" in
        deb) newest_file "$dir/zabbix-agent2_7.0"*"+${OS_ID}${OS_VERSION_ID}_${DEB_ARCH}.deb" ||
             newest_file "$dir/zabbix-agent2_7.0"*"_${DEB_ARCH}.deb" ;;
        rpm) newest_file "$dir/zabbix-agent2-7.0"*".el${OS_MAJOR}.${ARCH}.rpm" ;;
        *) return 1 ;;
    esac
}

ubuntu_version_of() {
    case "$1" in
        bionic) echo 18.04 ;; focal) echo 20.04 ;; jammy) echo 22.04 ;; noble) echo 24.04 ;;
        *) return 1 ;;
    esac
}

# The zabbix-release package of the official Zabbix 7.0 repository for this distribution (repo.zabbix.com).
zabbix_release_url() {
    local dir ver suffix=""
    case "$PKG_FAMILY" in
        deb)
            [ "$DEB_ARCH" = arm64 ] && suffix=-arm64
            case "$OS_ID" in
                ubuntu) ver=$OS_VERSION_ID; dir=ubuntu ;;
                debian) ver=$OS_MAJOR; dir=debian ;;
                *) [ -n "$UBUNTU_CODENAME" ] || return 1
                   ver=$(ubuntu_version_of "$UBUNTU_CODENAME") || return 1; dir=ubuntu ;;
            esac
            echo "https://repo.zabbix.com/zabbix/7.0/$dir$suffix/pool/main/z/zabbix-release/zabbix-release_latest_7.0+$dir${ver}_all.deb" ;;
        rpm)
            case "$OS_ID" in
                rhel) dir=rhel ;; rocky) dir=rocky ;; almalinux) dir=alma ;; ol) dir=oracle ;; centos) dir=centos ;;
                *) return 1 ;;
            esac
            echo "https://repo.zabbix.com/zabbix/7.0/$dir/$OS_MAJOR/$ARCH/zabbix-release-latest-7.0.el$OS_MAJOR.noarch.rpm" ;;
        *) return 1 ;;
    esac
}

install_zabbix() {
    local v pkg url tmp
    local -a epel=()
    v=$(zbx_version || true)
    if [ -n "$v" ]; then
        log "Zabbix Agent 2 $v already installed; configuration only"
        case "$v" in 7.0.*) ;; *) warn "Zabbix Agent 2 $v is not 7.0 LTS: it works with the Orbit server, but 7.0 is the tested version" ;; esac
        return 0
    fi
    if [ "$PKG_FAMILY" = rpm ] && compgen -G '/etc/yum.repos.d/epel*.repo' >/dev/null; then
        epel=(--disablerepo='epel*')   # EPEL has its own, older zabbix packages
    fi
    pkg=$(bundled_zabbix_package || true)
    if [ -n "$pkg" ]; then
        log "Installing Zabbix Agent 2 from the package in bin/packages: $(basename "$pkg") (SHA-256 $(sha256sum "$pkg" | cut -c1-16)...)"
        case "$PKG_FAMILY" in
            deb) do_run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q -o Dpkg::Options::=--force-confold "$pkg" ;;
            rpm) do_run "$PKG_TOOL" install -y ${epel[@]+"${epel[@]}"} "$pkg" ;;
        esac
    else
        url=$(zabbix_release_url || true)
        [ -n "$url" ] || die "No zabbix-agent2 package in bin/packages and no official Zabbix 7.0 repository for $OS_PRETTY. Install zabbix-agent2 7.0 by hand, then run this installer again."
        log "Adding the official Zabbix 7.0 repository: $url"
        if [ "$DRY" -eq 1 ]; then
            log "DRY-RUN: download $url, install it, then install zabbix-agent2"
            ZBX_BY_ORBIT=1; ZBX_REPO_BY_ORBIT=1
            return 0
        fi
        tmp=$(mktemp -d /var/tmp/orbit-zbx.XXXXXX)
        setup_py download --url "$url" --out "$tmp/$(basename "$url")" --timeout 120 >/dev/null ||
            die "Could not download $url (no internet here? Put the zabbix-agent2 7.0 package into bin/packages instead)"
        case "$PKG_FAMILY" in
            deb) dpkg -i "$tmp/$(basename "$url")"
                 apt-get update -q || warn "apt-get update reported errors (another repository?)"
                 DEBIAN_FRONTEND=noninteractive apt-get install -y -q -o Dpkg::Options::=--force-confold zabbix-agent2 ;;
            rpm) rpm -Uvh --replacepkgs "$tmp/$(basename "$url")"
                 "$PKG_TOOL" clean all >/dev/null 2>&1 || true
                 "$PKG_TOOL" install -y ${epel[@]+"${epel[@]}"} zabbix-agent2 ;;
        esac
        rm -rf "$tmp"
        ZBX_REPO_BY_ORBIT=1
    fi
    ZBX_BY_ORBIT=1
    [ "$DRY" -eq 1 ] && return 0
    v=$(zbx_version || true)
    [ -n "$v" ] || die "Zabbix Agent 2 is still missing after the package install"
    log "Zabbix Agent 2 $v installed"
}

# ---------------------------------------------------------------- server, hosts file
choose_server() {
    local line
    if [ -z "$SERVERS" ]; then
        SERVERS=$DEFAULT_SERVERS
        if [ -n "$PREV_SERVER" ]; then SERVERS="$PREV_SERVER,$DEFAULT_SERVERS"; fi
    fi
    log "Server candidates: $SERVERS (Zabbix port $ZPORT)"
    line=$(setup_py select-server --candidates "$SERVERS" --port "$ZPORT" || true)
    [ -n "$line" ] || die "Server candidates must be IPv4 addresses: $SERVERS"
    PICKED=${line%% *}
    SRC_IP=${line#* }
    [ "$SRC_IP" = "-" ] && SRC_IP=""
    log "Orbit server: $PICKED; this machine's IP towards it: ${SRC_IP:-not found}"
    [ -n "$SRC_IP" ] || warn "Could not find this machine's IPv4 towards Orbit; HostInterface is left out"
}

hosts_templates() { compgen -G '/etc/cloud/templates/hosts.*.tmpl' || true; }

set_hosts() {
    local st t
    st=$(setup_py hosts --set "$PICKED" ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} || echo failed)
    if [ "$st" != failed ]; then
        log "hosts: $ORBIT_NAMES -> $PICKED ($st)"
        SERVER_ACTIVE="orbit:$ZPORT"
    else
        warn "Could not write /etc/hosts; Zabbix uses the IP directly"
        SERVER_ACTIVE="$PICKED:$ZPORT"
    fi
    if setup_py cloud-hosts-managed; then
        CLOUD_HOSTS=1
        # cloud-init rewrites /etc/hosts from its template at every boot: the Orbit line goes into the template too.
        for t in $(hosts_templates); do
            st=$(setup_py hosts --set "$PICKED" --file "$t" ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} || echo failed)
            if [ "$st" != failed ]; then log "cloud-init hosts template $t: Orbit line $st"
            else warn "Could not add the Orbit line to $t: it may be gone after a reboot"; fi
        done
    fi
}

# ---------------------------------------------------------------- files and folders
copy_files() {
    local f
    if [ "$SCRIPT_DIR" = "$PREFIX" ]; then
        log "Running from $PREFIX: program files kept as they are"
    else
        do_run install -d -m 0755 -o root -g root "$PREFIX" "$PREFIX/collectors" "$PREFIX/zabbix" \
            "$PREFIX/zabbix/zabbix_agent2.d" "$PREFIX/systemd"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/collectors/orbit_collect.py" "$PREFIX/collectors/orbit_collect.py"
        do_run install -m 0755 -o root -g root "$SCRIPT_DIR/install-orbit-linux.sh" "$PREFIX/install-orbit-linux.sh"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/orbit_setup.py" "$PREFIX/orbit_setup.py"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/VERSION" "$PREFIX/VERSION"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/zabbix/zabbix_agent2.conf.template" "$PREFIX/zabbix/zabbix_agent2.conf.template"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/zabbix/zabbix_agent2.d/orbit-linux.conf" "$PREFIX/zabbix/zabbix_agent2.d/orbit-linux.conf"
        for f in orbit-root-collect.service orbit-root-collect.timer; do
            do_run install -m 0644 -o root -g root "$SCRIPT_DIR/systemd/$f" "$PREFIX/systemd/$f"
        done
        if [ -f "$SCRIPT_DIR/README.md" ]; then do_run install -m 0644 -o root -g root "$SCRIPT_DIR/README.md" "$PREFIX/README.md"; fi
        log "Orbit files copied to $PREFIX (version $ORBIT_VERSION)"
    fi
    install_root_ca
}

install_root_ca() {
    local ca="$SCRIPT_DIR/bin/orbit-root-ca.crt" subj iss
    if [ ! -f "$ca" ]; then
        if [ -f "$PREFIX/orbit-root-ca.crt" ]; then log "Root CA: package has none; keeping $PREFIX/orbit-root-ca.crt"
        else warn "No bin/orbit-root-ca.crt: the Mesh agent download with --mesh-id and later signed updates need it"; fi
        return 0
    fi
    if command -v openssl >/dev/null 2>&1; then
        subj=$(openssl x509 -in "$ca" -noout -subject 2>/dev/null | sed 's/^subject= *//') || subj=""
        iss=$(openssl x509 -in "$ca" -noout -issuer 2>/dev/null | sed 's/^issuer= *//') || iss=""
        if [ -z "$subj" ] || [ "$subj" != "$iss" ]; then warn "bin/orbit-root-ca.crt is not a self-signed root CA; skipped"; return 0; fi
    fi
    do_run install -m 0644 -o root -g root "$ca" "$PREFIX/orbit-root-ca.crt"
    log "Root CA pinned as $PREFIX/orbit-root-ca.crt (not added to the system trust store)"
}

# /var/lib/orbit 0750 root:zabbix (installed.json, update-id 0600 root), root/ 0750 root:zabbix (root data, written
# by the timer), agent/ 0700 zabbix (the agent's own files). A folder that is a link or not owned by root is
# replaced, so nothing a user prepared in advance is ever used.
prepare_data_dirs() {
    local d
    for d in "$DATA_DIR" "$DATA_DIR/root"; do
        if [ -L "$d" ] || { [ -e "$d" ] && [ ! -d "$d" ]; }; then
            warn "$d was a link or a file, not a folder: removed (a link target is untouched)"
            do_run rm -f "$d"
        elif [ -d "$d" ] && [ "$(stat -c %u "$d")" != 0 ]; then
            warn "$d is not owned by root: moved aside, a new folder is created"
            do_run mv "$d" "$d.old-$(date +%Y%m%d-%H%M%S)"
        fi
        do_run install -d -m 0750 -o root -g zabbix "$d"
    done
    if [ -L "$DATA_DIR/agent" ]; then do_run rm -f "$DATA_DIR/agent"; fi
    do_run install -d -m 0700 -o zabbix -g zabbix "$DATA_DIR/agent"
    log "Data folder ready: $DATA_DIR"
    local st
    st=$(setup_py update-id --file "$DATA_DIR/update-id" ${DRY_ARGS[@]+"${DRY_ARGS[@]}"})
    log "Update identity: $st"
}

setup_root_timer() {
    local u st
    for u in service timer; do
        st=$(setup_py render --template "$SCRIPT_DIR/systemd/orbit-root-collect.$u" --out "$UNIT_DIR/orbit-root-collect.$u" \
            ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} "PYTHON=$PY")
        log "Unit orbit-root-collect.$u: $st"
        [ "$DRY" -eq 1 ] || chmod 0644 "$UNIT_DIR/orbit-root-collect.$u"
    done
    do_run systemctl daemon-reload
    log "Reading the root data once (hardware, ports, firewall, admins, Mesh agent id)"
    do_run "$PY" -I "$PREFIX/collectors/orbit_collect.py" --root-refresh --force --skip-slow ||
        warn "The first root data run reported an error; the timer retries every 5 minutes"
    do_run systemctl enable --now orbit-root-collect.timer
}

# ---------------------------------------------------------------- PSK and agent config
setup_psk() {
    local src="$SCRIPT_DIR/bin/orbit-zabbix.psk" id psk old tmp
    id=${PSK_IDENTITY:-${PREV_PSK_IDENTITY:-orbit-agents}}
    [[ "$id" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || die "PSK identity '$id' is not valid (1-64 characters: letters, digits, . _ -)"
    if [ -f "$src" ]; then
        setup_py psk-check "$src" >/dev/null || die "bin/orbit-zabbix.psk is not a Zabbix PSK (an even number of 32-512 hex digits, e.g. from 'openssl rand -hex 32')"
        psk=$(tr -d ' \t\r\n' < "$src")
        old=""
        [ -f "$PSK_FILE" ] && old=$(tr -d ' \t\r\n' < "$PSK_FILE")
        if [ "$old" = "$psk" ]; then
            log "Zabbix PSK unchanged (identity $id)"
        elif [ "$DRY" -eq 1 ]; then
            log "DRY-RUN: install the Zabbix PSK as $PSK_FILE (identity $id)"
        else
            tmp=$(mktemp "$ZBX_DIR/.orbit-psk.XXXXXX")
            printf '%s' "$psk" > "$tmp"
            chown root:zabbix "$tmp"
            chmod 0640 "$tmp"
            mv -f "$tmp" "$PSK_FILE"
            CONFIG_CHANGED=1
            log "Zabbix PSK installed (identity $id)"
        fi
        psk=""
    elif [ -f "$PSK_FILE" ]; then
        setup_py psk-check "$PSK_FILE" >/dev/null || die "$PSK_FILE is damaged (not a hex PSK)"
        log "Zabbix PSK kept (identity $id)"
    else
        warn "No Zabbix PSK (bin/orbit-zabbix.psk): the agent talks to Zabbix unencrypted"
        TLS_TEXT="# TLS: off. No Zabbix PSK in the installer package (bin/orbit-zabbix.psk); see docs/security-review.md."
        PSK_ID_USED=""
        return 0
    fi
    TLS_TEXT=$(printf '%s\n' "### Encryption: pre-shared key (the key file is readable by root and the zabbix group only)" \
        "TLSConnect=psk" "TLSAccept=psk" "TLSPSKIdentity=$id" "TLSPSKFile=$PSK_FILE")
    PSK_ID_USED=$id
}

configure_zabbix() {
    local plugins st1 st2
    if [ -f "$ZBX_CONF" ] && ! grep -q "$CONF_MARKER" "$ZBX_CONF" && [ ! -e "$ZBX_CONF_BACKUP" ]; then
        do_run cp -p "$ZBX_CONF" "$ZBX_CONF_BACKUP"
        log "The package's own config kept as $ZBX_CONF_BACKUP"
    fi
    do_run install -d -m 0755 "$ZBX_DIR/zabbix_agent2.d"
    plugins="# (no plugins.d folder in this package)"
    [ -d "$ZBX_DIR/zabbix_agent2.d/plugins.d" ] && plugins="Include=$ZBX_DIR/zabbix_agent2.d/plugins.d/*.conf"
    st1=$(setup_py render --template "$SCRIPT_DIR/zabbix/zabbix_agent2.conf.template" --out "$ZBX_CONF" \
        --comment-if-empty HOST_INTERFACE ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} \
        "SERVER_ACTIVE=$SERVER_ACTIVE" "HOSTNAME=$ZBX_HOSTNAME" "HOST_METADATA=$HOST_METADATA" \
        "HOST_INTERFACE=$SRC_IP" "DATA_DIR=$DATA_DIR" "TLS_SETTINGS=$TLS_TEXT" "PLUGINS_INCLUDE=$plugins")
    st2=$(setup_py render --template "$SCRIPT_DIR/zabbix/zabbix_agent2.d/orbit-linux.conf" --out "$ZBX_USERPARAM" \
        ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} "PYTHON=$PY")
    log "zabbix_agent2.conf: $st1; zabbix_agent2.d/orbit-linux.conf: $st2"
    if [ "$DRY" -eq 0 ]; then
        chmod 0644 "$ZBX_CONF" "$ZBX_USERPARAM"
        chown root:root "$ZBX_CONF" "$ZBX_USERPARAM"
    fi
    [ "$st1" = changed ] && CONFIG_CHANGED=1
    [ "$st2" = changed ] && CONFIG_CHANGED=1
    do_run systemctl enable zabbix-agent2
    if [ "$CONFIG_CHANGED" -eq 1 ] || [ "$MODE" != upgrade ] || ! systemctl is-active --quiet zabbix-agent2; then
        do_run systemctl restart zabbix-agent2
        log "Zabbix Agent 2 restarted (ServerActive=$SERVER_ACTIVE, HostMetadata=$HOST_METADATA, HostInterface=${SRC_IP:-none})"
    else
        log "Zabbix Agent 2 config unchanged; not restarted"
    fi
}

# ---------------------------------------------------------------- MeshCentral agent
find_mesh_binary() {
    local p
    for p in /usr/local/mesh_services/*/meshagent /usr/local/mesh_services/*/*/meshagent /usr/local/mesh/meshagent; do
        if [ -x "$p" ]; then echo "$p"; return 0; fi
    done
    return 1
}

mesh_installed() {
    local units
    units=$(systemctl list-unit-files 2>/dev/null || true)
    has_line meshagent.service "$units" && return 0
    find_mesh_binary >/dev/null
}

mesh_arch_id() {
    case "$ARCH" in
        x86_64) echo 6 ;; i686|i386) echo 5 ;; aarch64) echo 26 ;; armv7l|armv6l) echo 25 ;;
        *) return 1 ;;
    esac
}

mesh_manual_steps() {
    warn "No MeshCentral agent in this package (bin/meshagent + bin/meshagent.msh) and no --mesh-id: Mesh agent skipped"
    log "To add it: open https://mesh.orbit:$HPORT -> device group 'Orbit' -> Add Agent -> Linux / BSD."
    log "  Either run the command shown there on this machine, or copy the group id from it and run"
    log "  sudo $PREFIX/install-orbit-linux.sh --mesh-id <id>   (the download trusts only the Orbit root CA)."
    log "  For a package: put meshagents?id=6 (x86-64) as bin/meshagent and meshsettings?id=<id> as bin/meshagent.msh."
}

install_mesh() {
    local agent="" msh="" tmp archid f
    local -a args=(-fullinstall)
    if [ "$SKIP_MESH" -eq 1 ]; then log "MeshCentral agent skipped (--skip-mesh)"; return 0; fi
    if mesh_installed && [ "$FORCE_MESH" -eq 0 ]; then
        log "MeshCentral agent already installed; skipped (use --force-mesh to reinstall)"
        return 0
    fi
    for f in "$SCRIPT_DIR/bin/meshagent-$ARCH" "$SCRIPT_DIR/bin/meshagent"; do
        if [ -f "$f" ]; then agent=$f; break; fi
    done
    [ -f "$SCRIPT_DIR/bin/meshagent.msh" ] && msh="$SCRIPT_DIR/bin/meshagent.msh"
    if [ -z "$agent" ] && [ -z "$MESH_ID" ]; then mesh_manual_steps; return 0; fi
    if [ "$DRY" -eq 1 ]; then
        log "DRY-RUN: install the MeshCentral agent (${agent:-download with group id $MESH_ID} -fullinstall)"
        return 0
    fi
    tmp=$(mktemp -d /var/tmp/orbit-mesh.XXXXXX)
    chmod 0700 "$tmp"
    if [ -n "$agent" ]; then
        cp "$agent" "$tmp/meshagent"
        [ -n "$msh" ] && cp "$msh" "$tmp/meshagent.msh"
        log "MeshCentral agent from the package: $(basename "$agent")${msh:+ + meshagent.msh}"
    else
        if ! archid=$(mesh_arch_id); then warn "No MeshCentral agent for $ARCH; skipped"; rm -rf "$tmp"; return 0; fi
        if [ ! -f "$PREFIX/orbit-root-ca.crt" ]; then warn "No Orbit root CA to check mesh.orbit with; Mesh agent skipped"; rm -rf "$tmp"; return 0; fi
        log "Downloading the MeshCentral agent from https://mesh.orbit:$HPORT (group $MESH_ID)"
        if ! setup_py download --url "https://mesh.orbit:$HPORT/meshagents?id=$archid" --out "$tmp/meshagent" \
                --ca "$PREFIX/orbit-root-ca.crt" >/dev/null ||
           ! setup_py download --url "https://mesh.orbit:$HPORT/meshsettings?id=$MESH_ID" --out "$tmp/meshagent.msh" \
                --ca "$PREFIX/orbit-root-ca.crt" >/dev/null; then
            warn "MeshCentral agent download failed; skipped (check https://mesh.orbit:$HPORT from this machine)"
            rm -rf "$tmp"
            return 0
        fi
        msh=1
    fi
    chmod 0700 "$tmp/meshagent"
    [ -n "$msh" ] && args+=(--copy-msh=1)
    if (cd "$tmp" && timeout 300 ./meshagent "${args[@]}"); then
        log "MeshCentral agent installed"
        MESH_BY_ORBIT=1
    else
        warn "MeshCentral agent install returned an error (see above)"
    fi
    rm -rf "$tmp"
    "$PY" -I "$PREFIX/collectors/orbit_collect.py" --root-refresh --force --only mesh || true
}

uninstall_mesh() {
    local bin
    if ! bin=$(find_mesh_binary); then log "MeshCentral agent not found; nothing to remove"; return 0; fi
    if [ "$DRY" -eq 1 ]; then log "DRY-RUN: $bin -fulluninstall"; return 0; fi
    if (cd "$(dirname "$bin")" && timeout 120 "$bin" -fulluninstall); then log "MeshCentral agent removed"
    else warn "MeshCentral agent uninstall returned an error"; fi
}

# ---------------------------------------------------------------- state, self-check
load_previous_state() {
    [ -f "$STATE_FILE" ] || return 0
    PREV_SERVER=$(setup_py state-get --file "$STATE_FILE" server_ip 2>/dev/null || true)
    PREV_PSK_IDENTITY=$(setup_py state-get --file "$STATE_FILE" zabbix_psk_identity 2>/dev/null || true)
    [ "$(setup_py state-get --file "$STATE_FILE" zabbix_installed_by_orbit 2>/dev/null || true)" = true ] && ZBX_BY_ORBIT=1
    [ "$(setup_py state-get --file "$STATE_FILE" zabbix_repo_by_orbit 2>/dev/null || true)" = true ] && ZBX_REPO_BY_ORBIT=1
    [ "$(setup_py state-get --file "$STATE_FILE" mesh_installed_by_orbit 2>/dev/null || true)" = true ] && MESH_BY_ORBIT=1
    [ "$(setup_py state-get --file "$STATE_FILE" hosts_cloud_template 2>/dev/null || true)" = true ] && CLOUD_HOSTS=1
    if [ "$MODE" = upgrade ]; then
        local v
        v=$(setup_py state-get --file "$STATE_FILE" role 2>/dev/null || true)
        if [ "$ROLE" = auto ] && [ -n "$v" ]; then ROLE=$v; fi
        v=$(setup_py state-get --file "$STATE_FILE" port_set 2>/dev/null || true)
        if [ -z "$PORT_SET" ] && [ -n "$v" ]; then PORT_SET=$v; fi
        v=$(setup_py state-get --file "$STATE_FILE" mesh_id 2>/dev/null || true)
        if [ -z "$MESH_ID" ] && [ -n "$v" ]; then MESH_ID=$v; fi
        log "Upgrade $(setup_py state-get --file "$STATE_FILE" version 2>/dev/null || echo '?') -> $ORBIT_VERSION (role $ROLE, port set ${PORT_SET:-main})"
    fi
}

write_state() {
    setup_py state-write --file "$STATE_FILE" ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} \
        "platform=linux" "version=$ORBIT_VERSION" "role=$ROLE" "port_set=$PORT_SET" "server_ip=$PICKED" \
        "server_active=$SERVER_ACTIVE" "host_metadata=$HOST_METADATA" "host_interface=$SRC_IP" \
        "hostname=$ZBX_HOSTNAME" "device_key=$DEVICE_KEY" "dashboard=https://orbit:$HPORT" \
        "zabbix_psk_identity=$PSK_ID_USED" "mesh_id=$MESH_ID" "python=$PY" \
        "zabbix_installed_by_orbit=$([ "$ZBX_BY_ORBIT" -eq 1 ] && echo true || echo false)" \
        "zabbix_repo_by_orbit=$([ "$ZBX_REPO_BY_ORBIT" -eq 1 ] && echo true || echo false)" \
        "mesh_installed_by_orbit=$([ "$MESH_BY_ORBIT" -eq 1 ] && echo true || echo false)" \
        "hosts_cloud_template=$([ "$CLOUD_HOSTS" -eq 1 ] && echo true || echo false)" \
        "installed_at=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    if [ "$DRY" -eq 0 ]; then
        chown root:zabbix "$STATE_FILE"
        chmod 0640 "$STATE_FILE"
        # version.txt last: "this version is fully installed".
        printf '%s' "$ORBIT_VERSION" > "$PREFIX/version.txt"
        chmod 0644 "$PREFIX/version.txt"
    fi
}

self_check() {
    local out key2 zbx
    [ "$DRY" -eq 1 ] && return 0
    sleep 2
    if systemctl is-active --quiet zabbix-agent2; then log "Self-check: zabbix-agent2 is running"
    else warn "Self-check: zabbix-agent2 is not running (journalctl -u zabbix-agent2)"; fi
    zbx=$(zbx_binary || true)
    out=$(timeout 60 "$zbx" -c "$ZBX_CONF" -t orbit.inventory 2>/dev/null || true)
    case "$out" in
        *'[s|{'*device_key*) log "Self-check: zabbix_agent2 -t orbit.inventory OK ($(printf '%s' "$out" | wc -c) bytes)" ;;
        *) warn "Self-check: zabbix_agent2 -t orbit.inventory gave no inventory: ${out:0:300}" ;;
    esac
    out=$(timeout 60 runuser -u zabbix -- "$PY" -I "$PREFIX/collectors/orbit_collect.py" orbit.inventory 2>/dev/null || true)
    key2=$(printf '%s' "$out" | "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("device_key") or "")' 2>/dev/null || true)
    if [ -n "$DEVICE_KEY" ] && [ "$key2" = "$DEVICE_KEY" ]; then
        log "Self-check: the zabbix user reads the same device key"
    else
        warn "Self-check: the zabbix user reads device key '${key2:-none}', the installer '$DEVICE_KEY' (see $DATA_DIR/root/hw.json)"
    fi
    out=$(ss -ltn 2>/dev/null || true)
    case "$out" in
        *:10050[[:space:]]*) warn "Self-check: something listens on TCP 10050; the Orbit agent itself must not (Server= is empty)" ;;
    esac
    if systemctl is-active --quiet orbit-root-collect.timer; then log "Self-check: orbit-root-collect.timer is active"
    else warn "Self-check: orbit-root-collect.timer is not active"; fi
    if [ "$SKIP_MESH" -eq 0 ]; then
        if systemctl is-active --quiet meshagent; then log "Self-check: MeshCentral agent is running"
        else warn "Self-check: MeshCentral agent is not running (remote control needs it)"; fi
    fi
}

# ---------------------------------------------------------------- uninstall
uninstall() {
    local t pkg units
    log "=== Orbit uninstall started on $(hostname) ==="
    load_previous_state
    units=$(systemctl list-unit-files 2>/dev/null || true)
    if has_line orbit-root-collect.timer "$units"; then
        do_run systemctl disable --now orbit-root-collect.timer || true
    fi
    do_run rm -f "$UNIT_DIR/orbit-root-collect.service" "$UNIT_DIR/orbit-root-collect.timer"
    do_run systemctl daemon-reload
    log "Root data timer removed"

    uninstall_mesh

    if [ "$ZBX_BY_ORBIT" -eq 1 ]; then
        do_run systemctl disable --now zabbix-agent2 || true
        case "$PKG_FAMILY" in
            deb) pkg=zabbix-agent2; [ "$ZBX_REPO_BY_ORBIT" -eq 1 ] && pkg="zabbix-agent2 zabbix-release"
                 # shellcheck disable=SC2086
                 do_run env DEBIAN_FRONTEND=noninteractive apt-get purge -y -q $pkg || warn "Package removal reported an error" ;;
            rpm) pkg=zabbix-agent2; [ "$ZBX_REPO_BY_ORBIT" -eq 1 ] && pkg="zabbix-agent2 zabbix-release"
                 # shellcheck disable=SC2086
                 do_run "$PKG_TOOL" remove -y $pkg || warn "Package removal reported an error" ;;
        esac
        do_run rm -f "$ZBX_USERPARAM" "$PSK_FILE" "$ZBX_CONF_BACKUP"
        if [ -f "$ZBX_CONF" ] && grep -q "$CONF_MARKER" "$ZBX_CONF"; then do_run rm -f "$ZBX_CONF"; fi
        log "Zabbix Agent 2 removed (Orbit had installed it)"
    else
        do_run rm -f "$ZBX_USERPARAM" "$PSK_FILE"
        if [ -f "$ZBX_CONF_BACKUP" ]; then
            do_run mv -f "$ZBX_CONF_BACKUP" "$ZBX_CONF"
            log "Zabbix Agent 2 config restored from $ZBX_CONF_BACKUP"
        fi
        if systemctl is-active --quiet zabbix-agent2; then do_run systemctl restart zabbix-agent2 || true; fi
        log "Zabbix Agent 2 kept (it was there before Orbit)"
    fi

    setup_py hosts --remove ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} >/dev/null && log "hosts: Orbit line removed"
    for t in $(hosts_templates); do
        setup_py hosts --remove --file "$t" ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} >/dev/null || true
    done
    do_run rm -rf "$DATA_DIR"
    do_run rm -rf "$PREFIX"
    log "Removed $PREFIX and $DATA_DIR (the log $LOG_FILE is kept)"
    log "=== Orbit uninstall finished ==="
}

# ---------------------------------------------------------------- main
main() {
    parse_args "$@"
    if [ "$(id -u)" -ne 0 ]; then
        echo "Run the Orbit installer as root, e.g.: sudo $0 $*" >&2
        exit 1
    fi
    start_log
    local how=""
    [ "$DRY" -eq 0 ] || how=" (dry run: nothing is changed)"
    log "=== Orbit Linux agent $ORBIT_VERSION: $MODE$how on $(hostname) ==="
    detect_os
    ensure_python
    if [ "$MODE" = uninstall ]; then uninstall; exit 0; fi

    if [ "$MODE" = upgrade ] && [ ! -f "$STATE_FILE" ]; then die "Upgrade: Orbit is not installed here ($STATE_FILE missing); run a normal install"; fi
    load_settings
    load_previous_state
    validate_options

    install_zabbix
    if [ "$DRY" -eq 0 ]; then id zabbix >/dev/null 2>&1 || die "The zabbix user is missing after the Zabbix Agent 2 install"; fi

    if [ "$ROLE" = auto ]; then ROLE=$(collect_py --role 2>/dev/null || echo server); fi
    case "$ROLE" in pc|server) ;; *) ROLE=server ;; esac
    log "Role: $ROLE"

    choose_server
    set_hosts
    copy_files
    prepare_data_dirs
    setup_root_timer

    local keyinfo
    keyinfo=$(collect_py --device-key 2>/dev/null || true)
    DEVICE_KEY=$(printf '%s\n' "$keyinfo" | sed -n 1p)
    [ -n "$DEVICE_KEY" ] || warn "device_key not available; HostMetadata without key"
    log "Device key: ${DEVICE_KEY:-none} (from $(printf '%s\n' "$keyinfo" | sed -n 2p))"
    HOST_METADATA=$(setup_py metadata --role "$ROLE" --key "$DEVICE_KEY")
    ZBX_HOSTNAME=$(setup_py hostname-clean "$(hostname -s 2>/dev/null || hostname)")
    log "Zabbix host name: $ZBX_HOSTNAME; HostMetadata: $HOST_METADATA"

    setup_psk
    configure_zabbix
    install_mesh
    write_state
    self_check
    if [ "$WARNINGS" -gt 0 ]; then log "Finished with $WARNINGS warning(s); see above"; fi
    log "Dashboard: https://orbit:$HPORT (the machine appears under Pending once Zabbix registers it)"
    log "=== Orbit install finished OK ==="
}

main "$@"
