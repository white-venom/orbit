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
# Package layout (agent/linux/README.md): install-orbit-linux.sh, orbit_setup.py, VERSION, collectors/, updater/
# (the signed updater, run by orbit-agent-update.timer), zabbix/ (configs and Zabbix's repository key), systemd/ and
# bin/ (orbit-root-ca.crt, update-pubkey.txt (the key signed updates are checked with), orbit-zabbix.psk, optional
# packages/ with zabbix-agent2 .deb / .rpm files and their SHA256SUMS,
# optional meshagent + meshagent.msh). Log: /var/log/orbit/install.log (root only).
#
# The installer never runs code from the folder it was unpacked in: it checks that only root or the user who started
# sudo can change that folder, copies the package to a new root-only folder (/var/tmp/orbit-install.*, 0700) and runs
# from there. After a good install it deletes bin/orbit-zabbix.psk and bin/meshagent.msh from the unpacked folder.

set -Eeuo pipefail
umask 022
export LC_ALL=C
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ORBIT_VERSION=$(tr -d ' \r\n' < "$SCRIPT_DIR/VERSION" 2>/dev/null || true)
[[ "$ORBIT_VERSION" =~ ^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,6}$ ]] || ORBIT_VERSION=0.1.1

PREFIX=/opt/orbit
DATA_DIR=/var/lib/orbit
STATE_FILE=$DATA_DIR/installed.json
ZBX_DIR=/etc/zabbix
ZBX_CONF=$ZBX_DIR/zabbix_agent2.conf
ZBX_CONF_BACKUP=$ZBX_CONF.orbit-orig
ZBX_USERPARAM=$ZBX_DIR/zabbix_agent2.d/orbit-linux.conf
PSK_FILE=$ZBX_DIR/orbit-zabbix.psk
UNIT_DIR=/etc/systemd/system
LOG_DIR=/var/log/orbit
LOG_FILE=$LOG_DIR/install.log
STAGE_PREFIX=/var/tmp/orbit-install.
DEFAULT_SERVERS=192.168.5.67,192.168.72.67
ORBIT_NAMES="orbit mesh.orbit zabbix.orbit n8n.orbit"
CONF_MARKER=Orbit-Linux-Agent-Config

# Zabbix packages are checked the way the distribution checks its own (docs/security-review.md C12). The repository
# key ships in this package (the same file as https://repo.zabbix.com/RPM-GPG-KEY-ZABBIX-B5333005) and must be exactly
# the key pinned here: "Zabbix LLC (Apr 2024) <packager@zabbix.com>", valid until 2034-04. It signs the Zabbix 7.0 apt
# repositories (InRelease of bionic, jammy, noble, bookworm) and the 7.0 rpm packages (el8, el9); both signatures were
# checked against this key on 2026-10-05. When Zabbix changes its key, replace the file and these two values together.
ZBX_KEY_FILE=zabbix/zabbix-repo-key-B5333005.asc
ZBX_KEY_FPR=4C3D6F2CC75F5146754FC374D913219AB5333005
ZBX_KEY_SUBKEYS=A0EB744BA39F62BD1DA13D3D942D85F987AC46E0
ZBX_REPO_URL=https://repo.zabbix.com/zabbix/7.0
APT_KEYRING=/etc/apt/keyrings/orbit-zabbix.gpg
APT_SOURCE=/etc/apt/sources.list.d/orbit-zabbix.list
RPM_KEY=/etc/pki/rpm-gpg/RPM-GPG-KEY-ORBIT-ZABBIX-B5333005
RPM_REPO=/etc/yum.repos.d/orbit-zabbix.repo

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
ORIG_DIR=""

PY=""
OS_ID=""; OS_LIKE=""; OS_VERSION_ID=""; OS_MAJOR=""; OS_PRETTY=""; UBUNTU_CODENAME=""; OS_CODENAME=""
PKG_FAMILY=unknown; PKG_TOOL=""; ARCH=""; DEB_ARCH=""
ZBX_BY_ORBIT=0; ZBX_REPO_BY_ORBIT=0; MESH_BY_ORBIT=0; CLOUD_HOSTS=0
PREV_SERVER=""; PREV_PSK_IDENTITY=""
COPIED_FROM=""; COPIED_AT=""; MESH_RESET=0   # L10: this machine is a copy of the one with key COPIED_FROM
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

# The log is /var/log/orbit/install.log (folder root 0700, file 0600). /var/log itself can be group-writable
# (root:syslog 0775 on Ubuntu), so the checks are made on the folder the shell has entered, never by path: inside a
# folder only root can write nothing can be a planted link, and swapping the path afterwards changes nothing.
start_log() {
    local here st
    [ "$DRY" -eq 1 ] && return 0
    if [ ! -e "$LOG_DIR" ] && [ ! -L "$LOG_DIR" ]; then mkdir -m 0700 "$LOG_DIR" 2>/dev/null || true; fi
    if [ -L "$LOG_DIR" ] || [ ! -d "$LOG_DIR" ]; then
        echo "$LOG_DIR is a link or a file, not a folder: remove it, then run the installer again" >&2
        exit 1
    fi
    here=$(pwd -P)
    cd -P -- "$LOG_DIR"
    if [ "$(stat -c %u .)" != 0 ]; then
        cd -- "$here"
        echo "$LOG_DIR does not belong to root: remove it, then run the installer again" >&2
        exit 1
    fi
    chmod 0700 .
    # From here only root can add or rename anything in this folder. A name someone left while it was open to
    # others (a link, a hard link to another file, a file of another user) is removed, never written through.
    st=$(stat -c '%u %h %F' install.log 2>/dev/null || true)
    case "$st" in ""|"0 1 regular file"|"0 1 regular empty file") ;; *) rm -f install.log ;; esac
    umask 077
    : >> install.log
    chmod 0600 install.log
    exec > >(tee -a install.log) 2>&1
    umask 022
    cd -- "$here"
}

# ---------------------------------------------------------------- package folder (docs/security-review.md C20)
# Everything runs from a fresh root-only copy of the package (mktemp -d, 0700), never from the folder it was
# unpacked in, so nobody can change a file between a check and its use. That folder must not be open to other users
# either: they could have changed a file before the copy.

# True for a group that only root or the user who started sudo can be in: gid 0, or that user's own private group
# (Ubuntu gives every user one, and folders like ~/Downloads are group-writable for it).
gid_trusted() {
    local gid=$1 line
    [ "$gid" = 0 ] && return 0
    { [ -n "${SUDO_GID:-}" ] && [ "$gid" = "$SUDO_GID" ] && [ -n "${SUDO_USER:-}" ]; } || return 1
    line=$(getent group "$gid" 2>/dev/null) || return 1
    case "${line##*:}" in ""|"$SUDO_USER") ;; *) return 1 ;; esac
    ! awk -F: -v g="$gid" -v u="$SUDO_USER" '$4 == g && $1 != u { found = 1 } END { exit !found }' /etc/passwd
}

# Prints why the package folder must not be used, or nothing when it is fine:
# - nothing in it is a link, device or pipe (the Orbit tarball has none);
# - it and everything in it belongs to root or the user who started sudo, and nobody else can write to it (group
#   write only for a group of gid_trusted);
# - every folder above it belongs to root or that user, and others can write to it only with the sticky bit (like
#   /tmp, where nobody can rename or replace a folder that isn't theirs).
untrusted_reason() {
    local top d st rest uid gid mode m bad
    local -a others=(! -uid 0)
    top=$(cd -P -- "$1" 2>/dev/null && pwd) || { echo "cannot open $1"; return 0; }
    if [ -n "${SUDO_UID:-}" ]; then others+=(! -uid "$SUDO_UID"); fi
    bad=$(find "$top" -mindepth 1 ! -type f ! -type d -print -quit 2>/dev/null || true)
    if [ -n "$bad" ]; then echo "$bad is a link or a special file (the Orbit package has none)"; return 0; fi
    bad=$(find "$top" "${others[@]}" -print -quit 2>/dev/null || true)
    if [ -n "$bad" ]; then echo "$bad belongs to another user"; return 0; fi
    bad=$(find "$top" -perm -0002 -print -quit 2>/dev/null || true)
    if [ -n "$bad" ]; then echo "every user can change $bad"; return 0; fi
    for gid in $(find "$top" -perm -0020 -printf '%G\n' 2>/dev/null | sort -u); do
        if ! gid_trusted "$gid"; then echo "the group $gid can change files in $top"; return 0; fi
    done
    d=$top
    while [ "$d" != / ]; do
        d=$(dirname -- "$d")
        st=$(stat -c '%u %g %a' -- "$d" 2>/dev/null) || { echo "cannot check $d"; return 0; }
        uid=${st%% *}; rest=${st#* }; gid=${rest%% *}; mode=${rest#* }
        if [ "$uid" != 0 ] && [ "$uid" != "${SUDO_UID:-0}" ]; then echo "$d belongs to another user (uid $uid)"; return 0; fi
        m=$((8#$mode))
        if (( m & 8#1000 )); then continue; fi
        if (( m & 8#0002 )); then echo "every user can change $d"; return 0; fi
        if (( m & 8#0020 )) && ! gid_trusted "$gid"; then echo "the group $gid can change $d"; return 0; fi
    done
    return 0
}

# Checks the unpacked folder, copies it to a new root-only folder and runs the copy (exec: this process never reads
# another line from the unpacked folder).
stage_package() {
    local reason stage bad
    reason=$(untrusted_reason "$SCRIPT_DIR")
    if [ -n "$reason" ]; then
        echo "Not run from $SCRIPT_DIR: $reason." >&2
        echo "Other users could have changed the installer there. Unpack the tarball into a folder only you (or root)" >&2
        echo "can change, for example a new folder in your home folder, and run it again from there." >&2
        exit 1
    fi
    stage=$(mktemp -d "${STAGE_PREFIX}XXXXXX") || { echo "Could not create a work folder in /var/tmp" >&2; exit 1; }
    chmod 0700 "$stage"
    if ! cp -R -P -- "$SCRIPT_DIR/." "$stage/"; then
        rm -rf -- "$stage"
        echo "Could not copy the package to $stage (disk full?)" >&2
        exit 1
    fi
    bad=$(find "$stage" -mindepth 1 ! -type f ! -type d -print -quit 2>/dev/null || true)
    if [ -n "$bad" ]; then
        rm -rf -- "$stage"
        echo "The package holds a link or a special file (${bad#"$stage"/}): unpack the tarball again" >&2
        exit 1
    fi
    chown -R root:root -- "$stage"
    chmod -R go-rwx -- "$stage"
    exec "$BASH" "$stage/install-orbit-linux.sh" --staged-from "$SCRIPT_DIR" "$@"
}

# The run from the root-only copy: it must be one made by stage_package. It is deleted when the run ends (it holds
# the Zabbix key); a stop by Ctrl+C or a signal ends the run the same way.
enter_stage() {
    local st
    case "$SCRIPT_DIR" in "$STAGE_PREFIX"*) ;; *) echo "--staged-from is used by the installer itself only" >&2; exit 2 ;; esac
    st=$(stat -c '%u %a' -- "$SCRIPT_DIR" 2>/dev/null || true)
    if [ -L "$SCRIPT_DIR" ] || [ "$st" != "0 700" ]; then echo "$SCRIPT_DIR is not a root-only work folder" >&2; exit 2; fi
    trap 'cd /; rm -rf -- "$SCRIPT_DIR"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM HUP
    cd -- "$SCRIPT_DIR"
}

# After a good install the Zabbix key and the Mesh settings are not needed in the unpacked folder any more (the
# root-only copy is deleted anyway). They are deleted there as the folder's owner, never as root in a folder that
# belongs to someone else.
remove_package_secrets() {
    local d="$ORIG_DIR/bin" uid f gone=""
    { [ "$DRY" -eq 0 ] && [ -n "$ORIG_DIR" ] && [ "$ORIG_DIR" != "$PREFIX" ]; } || return 0
    { [ -d "$d" ] && [ ! -L "$d" ]; } || return 0
    uid=$(stat -c %u -- "$d" 2>/dev/null) || return 0
    for f in orbit-zabbix.psk meshagent.msh; do
        [ -f "$d/$f" ] || continue
        if [ "$uid" = 0 ]; then
            rm -f -- "$d/$f" || { warn "Could not delete $d/$f: delete it by hand"; continue; }
        elif [ -n "${SUDO_USER:-}" ] && [ "$uid" = "${SUDO_UID:-}" ]; then
            runuser -u "$SUDO_USER" -- rm -f -- "$d/$f" || { warn "Could not delete $d/$f: delete it by hand"; continue; }
        else
            warn "$d/$f is still there (the folder belongs to uid $uid): delete it by hand"
            continue
        fi
        gone="$gone $f"
    done
    if [ -n "$gone" ]; then log "Deleted from $d (not needed after the install):$gone"; fi
    case "$gone" in
        *orbit-zabbix.psk*) log "The tarball still holds the Zabbix key: delete it too (rm -f Orbit-Agent-Linux-*.tar.gz)" ;;
    esac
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
            --staged-from) need_value "$@"; ORIG_DIR=$2; shift 2 ;;   # set by stage_package only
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
    # shellcheck disable=SC1091
    OS_CODENAME=$(. /etc/os-release && printf '%s' "${VERSION_CODENAME:-}")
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

# Exit 0 when the shipped key file is exactly the pinned Zabbix key (that primary key, only the pinned subkey).
# With an argument it also writes the key there, unarmored, for apt's signed-by=.
zabbix_key_ok() {
    setup_py pgp-key --file "$SCRIPT_DIR/$ZBX_KEY_FILE" --fingerprint "$ZBX_KEY_FPR" --subkeys "$ZBX_KEY_SUBKEYS" \
        ${1:+--keyring-out "$1"} >/dev/null
}

# rpm -K against the pinned Zabbix key only: a temporary rpm database holds just that key, so a package signed by
# any other key, or not signed, fails. "digests signatures OK" is the wording of rpm 4.14+ (RHEL 8 and newer).
rpm_signed_by_zabbix() {
    local db out rc=0
    db=$(mktemp -d /var/tmp/orbit-rpmdb.XXXXXX) || return 1
    if rpm --dbpath "$db" --define "_keyringpath $db/pubkeys" --initdb &&
       rpm --dbpath "$db" --define "_keyringpath $db/pubkeys" --import "$SCRIPT_DIR/$ZBX_KEY_FILE"; then
        out=$(LC_ALL=C rpm --dbpath "$db" --define "_keyringpath $db/pubkeys" -K "$1" 2>&1) || rc=1
    else
        rc=1
    fi
    rm -rf -- "$db"
    [ "$rc" -eq 0 ] || return 1
    case "$out" in
        *"NOT OK"*|*NOKEY*|*MISSING*) return 1 ;;
        *": digests signatures OK"*) return 0 ;;
    esac
    return 1
}

# A package from bin/packages is used only when it is the one listed in bin/packages/SHA256SUMS (written when the
# tarball is built; .deb files carry no signature of their own), and an .rpm only when it also carries a valid
# signature of the pinned Zabbix key.
check_bundled_package() {
    local pkg=$1 out
    out=$(setup_py sha256-check --sums "$SCRIPT_DIR/bin/packages/SHA256SUMS" --file "$pkg" 2>&1) ||
        die "$(basename "$pkg") failed its check (${out#orbit_setup: }). Build the tarball again with New-OrbitLinuxInstaller.ps1, which lists the packages in SHA256SUMS."
    log "$(basename "$pkg"): SHA-256 matches bin/packages/SHA256SUMS (${out#ok })"
    if [ "$PKG_FAMILY" = rpm ]; then
        rpm_signed_by_zabbix "$pkg" || die "$(basename "$pkg") is not signed by the Zabbix key $ZBX_KEY_FPR: not installed"
        log "$(basename "$pkg"): signed by the Zabbix key $ZBX_KEY_FPR"
    fi
}

# The official Zabbix 7.0 repository for this distribution: "<base URL> <suite>" (apt) or the base URL (dnf).
zabbix_repo() {
    local dir suite="" suffix=""
    case "$PKG_FAMILY" in
        deb)
            if [ "$DEB_ARCH" = arm64 ]; then suffix=-arm64; fi
            case "$OS_ID" in
                ubuntu) dir=ubuntu; suite=${UBUNTU_CODENAME:-$OS_CODENAME} ;;
                debian) dir=debian; suite=$OS_CODENAME ;;
                *) dir=ubuntu; suite=$UBUNTU_CODENAME ;;   # Ubuntu-based (Mint, Pop!_OS): Ubuntu's suite
            esac
            [[ "$suite" =~ ^[a-z]{2,20}$ ]] || return 1
            echo "$ZBX_REPO_URL/$dir$suffix $suite" ;;
        rpm)
            case "$OS_ID" in
                rhel) dir=rhel ;; rocky) dir=rocky ;; almalinux) dir=alma ;; ol) dir=oracle ;; centos) dir=centos ;;
                *) return 1 ;;
            esac
            [[ "$OS_MAJOR" =~ ^[0-9]{1,3}$ ]] || return 1
            # shellcheck disable=SC2016  # $basearch is filled in by dnf
            echo "$ZBX_REPO_URL/$dir/$OS_MAJOR/"'$basearch/' ;;
        *) return 1 ;;
    esac
}

# A Zabbix 7.0 repository this machine already has (not Orbit's) is used as it is: a second apt source for the same
# address with another key would make apt refuse every source ("Conflicting values set for option Signed-By").
existing_zabbix_repo() {
    local f
    for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources /etc/yum.repos.d/*.repo; do
        [ -f "$f" ] || continue
        if [ "$f" = "$APT_SOURCE" ] || [ "$f" = "$RPM_REPO" ]; then continue; fi
        if grep -qsE '^[^#]*repo\.zabbix\.com/zabbix/7\.0([/[:space:]]|$)' "$f"; then echo "$f"; return 0; fi
    done
    return 1
}

# Adds the official Zabbix 7.0 repository, trusting only the pinned key from this package (never a key or a
# zabbix-release package downloaded at install time).
add_zabbix_repo() {
    local repo tmp
    repo=$(zabbix_repo) || die "No zabbix-agent2 package in bin/packages and no official Zabbix 7.0 repository for $OS_PRETTY. Install zabbix-agent2 7.0 by hand, then run this installer again."
    zabbix_key_ok || die "$ZBX_KEY_FILE is missing or is not the pinned Zabbix key $ZBX_KEY_FPR: the package is damaged, build it again"
    log "Zabbix repository key checked: $ZBX_KEY_FPR (shipped in the package, pinned in this script)"
    if [ "$DRY" -eq 1 ]; then
        log "DRY-RUN: add the Zabbix 7.0 repository $repo, trusting only that key"
        ZBX_REPO_BY_ORBIT=1
        return 0
    fi
    tmp=$(mktemp -p "$SCRIPT_DIR" .orbit-zabbix-repo.XXXXXX)
    case "$PKG_FAMILY" in
        deb)
            install -d -m 0755 -o root -g root /etc/apt/keyrings
            zabbix_key_ok "$APT_KEYRING" || die "Could not write $APT_KEYRING"
            chown root:root "$APT_KEYRING"
            printf '%s\n' "# Zabbix 7.0, added by the Orbit installer (removed by its --uninstall)." \
                "# Trusts only the Zabbix key $ZBX_KEY_FPR ($APT_KEYRING)." \
                "deb [signed-by=$APT_KEYRING] ${repo% *} ${repo##* } main" > "$tmp"
            install -m 0644 -o root -g root "$tmp" "$APT_SOURCE"
            log "apt source $APT_SOURCE: ${repo% *} ${repo##* } main (signed-by $APT_KEYRING)" ;;
        rpm)
            install -d -m 0755 -o root -g root /etc/pki/rpm-gpg
            install -m 0644 -o root -g root "$SCRIPT_DIR/$ZBX_KEY_FILE" "$RPM_KEY"
            # The same key dnf would import from Zabbix's own zabbix-release package; kept by --uninstall, because
            # another Zabbix repository may use it too.
            rpm --import "$RPM_KEY"
            printf '%s\n' "# Zabbix 7.0, added by the Orbit installer (removed by its --uninstall)." \
                "# Every package must carry a signature of the Zabbix key $ZBX_KEY_FPR (gpgcheck=1). Zabbix does not sign" \
                "# the repository metadata (there is no repomd.xml.asc), so repo_gpgcheck stays off." \
                "[orbit-zabbix]" "name=Zabbix 7.0 (official repository, added by Orbit)" "baseurl=$repo" \
                "enabled=1" "gpgcheck=1" "repo_gpgcheck=0" "gpgkey=file://$RPM_KEY" > "$tmp"
            install -m 0644 -o root -g root "$tmp" "$RPM_REPO"
            log "dnf repository $RPM_REPO: $repo (gpgcheck=1 with $RPM_KEY)" ;;
    esac
    rm -f -- "$tmp"
    ZBX_REPO_BY_ORBIT=1
}

# Removes what add_zabbix_repo added (the key imported into the rpm database stays, see above).
remove_zabbix_repo() {
    do_run rm -f -- "$APT_SOURCE" "$APT_KEYRING" "$RPM_REPO" "$RPM_KEY"
}

install_zabbix() {
    local v pkg existing="" ok=1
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
        log "Installing Zabbix Agent 2 from the package in bin/packages: $(basename "$pkg")"
        check_bundled_package "$pkg"
        case "$PKG_FAMILY" in
            deb) do_run env DEBIAN_FRONTEND=noninteractive apt-get install -y -q -o Dpkg::Options::=--force-confold "$pkg" ;;
            rpm) do_run "$PKG_TOOL" install -y ${epel[@]+"${epel[@]}"} "$pkg" ;;
        esac
    else
        existing=$(existing_zabbix_repo || true)
        if [ -n "$existing" ]; then
            log "This machine already has a Zabbix 7.0 repository ($existing): used as it is"
        else
            add_zabbix_repo
        fi
        if [ "$DRY" -eq 1 ]; then
            log "DRY-RUN: install zabbix-agent2 from the Zabbix repository"
            ZBX_BY_ORBIT=1
            return 0
        fi
        case "$PKG_FAMILY" in
            deb) apt-get update -q || warn "apt-get update reported errors (another repository?)"
                 DEBIAN_FRONTEND=noninteractive apt-get install -y -q -o Dpkg::Options::=--force-confold zabbix-agent2 || ok=0 ;;
            rpm) "$PKG_TOOL" install -y ${epel[@]+"${epel[@]}"} zabbix-agent2 || ok=0 ;;
        esac
        if [ "$ok" -eq 0 ]; then
            if [ -z "$existing" ]; then remove_zabbix_repo; ZBX_REPO_BY_ORBIT=0; fi
            die "zabbix-agent2 could not be installed from the Zabbix repository (no internet here? Put the zabbix-agent2 7.0 package into bin/packages instead)"
        fi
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
            "$PREFIX/zabbix/zabbix_agent2.d" "$PREFIX/systemd" "$PREFIX/updater"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/collectors/orbit_collect.py" "$PREFIX/collectors/orbit_collect.py"
        do_run install -m 0755 -o root -g root "$SCRIPT_DIR/install-orbit-linux.sh" "$PREFIX/install-orbit-linux.sh"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/orbit_setup.py" "$PREFIX/orbit_setup.py"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/VERSION" "$PREFIX/VERSION"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/zabbix/zabbix_agent2.conf.template" "$PREFIX/zabbix/zabbix_agent2.conf.template"
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/zabbix/zabbix_agent2.d/orbit-linux.conf" "$PREFIX/zabbix/zabbix_agent2.d/orbit-linux.conf"
        for f in orbit-root-collect.service orbit-root-collect.timer orbit-agent-update.service orbit-agent-update.timer; do
            do_run install -m 0644 -o root -g root "$SCRIPT_DIR/systemd/$f" "$PREFIX/systemd/$f"
        done
        # The signed updater (run as root by orbit-agent-update.timer; agent/linux/updater/orbit_updater.py).
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/updater/orbit_updater.py" "$PREFIX/updater/orbit_updater.py"
        copy_live_files
        if [ -f "$SCRIPT_DIR/README.md" ]; then do_run install -m 0644 -o root -g root "$SCRIPT_DIR/README.md" "$PREFIX/README.md"; fi
        log "Orbit files copied to $PREFIX (version $ORBIT_VERSION)"
    fi
    install_root_ca
    install_update_key
}

# The public key every signed Linux agent update must be signed with (the same key as on Windows,
# agent/installer/update-pubkey.txt, shipped as bin/update-pubkey.txt). A package without it keeps the installed one.
install_update_key() {
    local key="$SCRIPT_DIR/bin/update-pubkey.txt"
    if [ ! -f "$key" ]; then
        if [ -f "$PREFIX/update-pubkey.txt" ]; then log "Update key: package has none; keeping $PREFIX/update-pubkey.txt"
        else warn "No bin/update-pubkey.txt: automatic agent updates stay off until a package with the key is installed"; fi
        return 0
    fi
    if ! grep -q '"RSA-PKCS1-SHA256"' "$key"; then warn "bin/update-pubkey.txt is not an Orbit update key; skipped"; return 0; fi
    do_run install -m 0644 -o root -g root "$key" "$PREFIX/update-pubkey.txt"
    log "Update key installed as $PREFIX/update-pubkey.txt (only updates signed with it are installed)"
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

# The signed updater: orbit-agent-update.timer starts orbit-agent-update.service (5 minutes after boot, then every
# 15 minutes). On an update this script runs inside that service: it only re-writes the units and enables the timer,
# never restarts the service itself. Set up at the end of a run, once installed.json is written.
setup_update_timer() {
    local u st
    if [ ! -f "$PREFIX/updater/orbit_updater.py" ] && [ "$DRY" -eq 0 ]; then
        warn "No $PREFIX/updater/orbit_updater.py: automatic agent updates are off"
        return 0
    fi
    for u in service timer; do
        st=$(setup_py render --template "$SCRIPT_DIR/systemd/orbit-agent-update.$u" --out "$UNIT_DIR/orbit-agent-update.$u" \
            ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} "PYTHON=$PY")
        log "Unit orbit-agent-update.$u: $st"
        [ "$DRY" -eq 1 ] || chmod 0644 "$UNIT_DIR/orbit-agent-update.$u"
    done
    do_run systemctl daemon-reload
    do_run systemctl enable --now orbit-agent-update.timer
}

# ---------------------------------------------------------------- Orbit Live (docs/live-updates.md)
# orbit-live.service (root): instant pushes (sign-ins, USB, in use / away), the machine's details right after the
# install, and the copy records of the desktop sessions, which the recorder /opt/orbit/clip/orbit_clip.py (started in
# every desktop session by /etc/xdg/autostart/orbit-clip.desktop) hands over on /run/orbit/clip.sock.
LIVE_UNIT=orbit-live.service
CLIP_AUTOSTART=/etc/xdg/autostart/orbit-clip.desktop

copy_live_files() {
    local f
    [ -f "$SCRIPT_DIR/updater/orbit_live.py" ] || return 0
    do_run install -d -m 0755 -o root -g root "$PREFIX/clip"
    do_run install -m 0644 -o root -g root "$SCRIPT_DIR/updater/orbit_live.py" "$PREFIX/updater/orbit_live.py"
    for f in orbit_clip.py orbit-clip.desktop; do
        do_run install -m 0644 -o root -g root "$SCRIPT_DIR/clip/$f" "$PREFIX/clip/$f"
    done
    do_run install -m 0644 -o root -g root "$SCRIPT_DIR/systemd/$LIVE_UNIT" "$PREFIX/systemd/$LIVE_UNIT"
}

# Set up at the end of a run, once installed.json is written. On an update (inside orbit-agent-update.service) the
# service is restarted, so the new files run at once. Never fails the install: without it the dashboard updates
# through Zabbix as before.
setup_live_service() {
    local st
    if [ ! -f "$PREFIX/updater/orbit_live.py" ] && [ "$DRY" -eq 0 ]; then
        warn "No $PREFIX/updater/orbit_live.py: Orbit Live (instant updates, copy report) is off"
        return 0
    fi
    st=$(setup_py render --template "$SCRIPT_DIR/systemd/$LIVE_UNIT" --out "$UNIT_DIR/$LIVE_UNIT" \
        ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} "PYTHON=$PY") || { warn "Unit $LIVE_UNIT not written"; return 0; }
    log "Unit $LIVE_UNIT: $st"
    [ "$DRY" -eq 1 ] || chmod 0644 "$UNIT_DIR/$LIVE_UNIT"
    do_run systemctl daemon-reload
    do_run systemctl enable "$LIVE_UNIT" || warn "Could not enable $LIVE_UNIT"
    do_run systemctl restart "$LIVE_UNIT" || warn "Could not start $LIVE_UNIT (journalctl -u orbit-live)"
    if [ -d /etc/xdg/autostart ] || [ "$ROLE" = pc ]; then
        do_run install -d -m 0755 -o root -g root /etc/xdg/autostart
        st=$(setup_py render --template "$SCRIPT_DIR/clip/orbit-clip.desktop" --out "$CLIP_AUTOSTART" \
            ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} "PYTHON=$PY") || { warn "$CLIP_AUTOSTART not written"; return 0; }
        log "Copy recorder for desktop sessions: $CLIP_AUTOSTART ($st; starts at the next sign-in)"
        [ "$DRY" -eq 1 ] || chmod 0644 "$CLIP_AUTOSTART"
    fi
}

remove_live_service() {
    local units
    units=$(systemctl list-unit-files 2>/dev/null || true)
    if has_line "$LIVE_UNIT" "$units"; then
        do_run systemctl disable --now "$LIVE_UNIT" || true
    fi
    do_run rm -f "$UNIT_DIR/$LIVE_UNIT" "$CLIP_AUTOSTART"
    log "Orbit Live and the copy recorder removed"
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

# Only a MeshCentral agent that Orbit installed is removed (mesh_installed_by_orbit in installed.json): one that was
# there before Orbit, or one Orbit can't tell about (no state file), is kept.
uninstall_mesh() {
    local bin
    if ! bin=$(find_mesh_binary); then log "MeshCentral agent not found; nothing to remove"; return 0; fi
    if [ "$MESH_BY_ORBIT" -ne 1 ]; then
        log "MeshCentral agent kept: Orbit did not install it (to remove it: cd $(dirname "$bin") && sudo ./meshagent -fulluninstall)"
        return 0
    fi
    if [ "$DRY" -eq 1 ]; then log "DRY-RUN: $bin -fulluninstall"; return 0; fi
    if (cd "$(dirname "$bin")" && timeout 120 "$bin" -fulluninstall); then log "MeshCentral agent removed"
    else warn "MeshCentral agent uninstall returned an error"; fi
}

# ---------------------------------------------------------------- copied machines (lab bug L10)
# A machine made from a disk image with Orbit installed carries the original's identity: installed.json and the HostMetadata
# key=, the update identity and the MeshCentral node id. When installed.json's key is none of this machine's own serials,
# UUID or MACs (orbit_collect.py --copy-check), it gets its own: a new update-id, HostMetadata key= of this machine (written
# below as always), copied_from in installed.json (orbit.inventory reports it, Orbit's Pending page says "Copy of ...?").
check_copy() {
    local copied st
    copied=$(collect_py --copy-check 2>/dev/null | sed -n 1p || true)
    [ -n "$copied" ] || return 0
    st=$(setup_py update-id --renew --file "$DATA_DIR/update-id" ${DRY_ARGS[@]+"${DRY_ARGS[@]}"})
    COPIED_FROM=$copied
    COPIED_AT=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
    MESH_RESET=1
    warn "This machine is a copy of $copied: new Orbit identity made (update identity $st, device key ${DEVICE_KEY:-none})"
}

# The MeshCentral agent of a copy still has the original's node id. At its next start it makes a new one by itself when
# its network cards' MAC addresses are not the ones it recorded (the agent's own check, the normal case for a copy); a
# copy that kept the original's MAC addresses needs its Mesh agent reinstalled (-fulluninstall, then --force-mesh).
reset_mesh_identity() {
    [ "$MESH_RESET" -eq 1 ] || return 0
    if [ "$SKIP_MESH" -eq 1 ] || ! mesh_installed; then return 0; fi
    if [ "$DRY" -eq 1 ]; then log "DRY-RUN: restart the MeshCentral agent (new node id for this copy)"; return 0; fi
    if systemctl restart meshagent >/dev/null 2>&1; then
        log "MeshCentral agent restarted: with other network cards than the original it makes a new node id by itself"
    else
        warn "MeshCentral agent restart failed (systemctl restart meshagent)"
    fi
    warn "If this copy kept the original's MAC addresses, reinstall its MeshCentral agent: run 'meshagent -fulluninstall' in its folder, then sudo $PREFIX/install-orbit-linux.sh --force-mesh"
    "$PY" -I "$PREFIX/collectors/orbit_collect.py" --root-refresh --force --only mesh >/dev/null 2>&1 || true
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
    COPIED_FROM=$(setup_py state-get --file "$STATE_FILE" copied_from 2>/dev/null || true)
    COPIED_AT=$(setup_py state-get --file "$STATE_FILE" copied_at 2>/dev/null || true)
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
    local -a copy_args=()
    [ -n "$COPIED_FROM" ] && copy_args=("copied_from=$COPIED_FROM" "copied_at=$COPIED_AT")
    setup_py state-write --file "$STATE_FILE" ${DRY_ARGS[@]+"${DRY_ARGS[@]}"} ${copy_args[@]+"${copy_args[@]}"} \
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
    # As the zabbix user, like the agent itself: root never runs the collectors on the zabbix user's files (C13).
    out=$(timeout 60 runuser -u zabbix -- "$zbx" -c "$ZBX_CONF" -t orbit.inventory 2>/dev/null || true)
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
    if [ -f "$PREFIX/update-pubkey.txt" ] && systemctl is-active --quiet orbit-agent-update.timer; then
        log "Self-check: automatic agent updates are on (orbit-agent-update.timer)"
    else warn "Self-check: automatic agent updates are off (no update key, or orbit-agent-update.timer is not active)"; fi
    if systemctl is-active --quiet "$LIVE_UNIT"; then log "Self-check: Orbit Live is running ($LIVE_UNIT)"
    else warn "Self-check: Orbit Live is not running (journalctl -u orbit-live); the dashboard updates through Zabbix"; fi
    if [ "$SKIP_MESH" -eq 0 ]; then
        if systemctl is-active --quiet meshagent; then log "Self-check: MeshCentral agent is running"
        else warn "Self-check: MeshCentral agent is not running (remote control needs it)"; fi
    fi
}

# ---------------------------------------------------------------- uninstall
uninstall() {
    local t units
    log "=== Orbit uninstall started on $(hostname) ==="
    load_previous_state
    units=$(systemctl list-unit-files 2>/dev/null || true)
    if has_line orbit-root-collect.timer "$units"; then
        do_run systemctl disable --now orbit-root-collect.timer || true
    fi
    do_run rm -f "$UNIT_DIR/orbit-root-collect.service" "$UNIT_DIR/orbit-root-collect.timer"
    if has_line orbit-agent-update.timer "$units"; then
        do_run systemctl disable --now orbit-agent-update.timer || true
    fi
    do_run rm -f "$UNIT_DIR/orbit-agent-update.service" "$UNIT_DIR/orbit-agent-update.timer"
    remove_live_service
    do_run systemctl daemon-reload
    log "Root data timer and update timer removed"

    uninstall_mesh

    if [ "$ZBX_BY_ORBIT" -eq 1 ]; then
        do_run systemctl disable --now zabbix-agent2 || true
        case "$PKG_FAMILY" in
            deb) do_run env DEBIAN_FRONTEND=noninteractive apt-get purge -y -q zabbix-agent2 || warn "Package removal reported an error" ;;
            rpm) do_run "$PKG_TOOL" remove -y zabbix-agent2 || warn "Package removal reported an error" ;;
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
    if [ "$ZBX_REPO_BY_ORBIT" -eq 1 ]; then
        remove_zabbix_repo
        log "Zabbix repository definition and key file removed (Orbit had added them)"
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
    if [ -z "$ORIG_DIR" ]; then stage_package "$@"; fi   # does not return: runs the root-only copy
    enter_stage
    start_log
    local how=""
    [ "$DRY" -eq 0 ] || how=" (dry run: nothing is changed)"
    log "=== Orbit Linux agent $ORBIT_VERSION: $MODE$how on $(hostname) ==="
    log "Package: $ORIG_DIR (run from the root-only copy $SCRIPT_DIR)"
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
    check_copy
    HOST_METADATA=$(setup_py metadata --role "$ROLE" --key "$DEVICE_KEY")
    ZBX_HOSTNAME=$(setup_py hostname-clean "$(hostname -s 2>/dev/null || hostname)")
    log "Zabbix host name: $ZBX_HOSTNAME; HostMetadata: $HOST_METADATA"

    setup_psk
    configure_zabbix
    install_mesh
    reset_mesh_identity
    write_state
    setup_update_timer
    setup_live_service
    self_check
    remove_package_secrets
    if [ "$WARNINGS" -gt 0 ]; then log "Finished with $WARNINGS warning(s); see above"; fi
    log "Dashboard: https://orbit:$HPORT (the machine appears under Pending once Zabbix registers it)"
    log "=== Orbit install finished OK ==="
}

main "$@"
