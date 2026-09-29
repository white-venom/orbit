#!/usr/bin/env bash
# Turns MeshCentral's agent certificate check on or off (docs/security-review.md, N1).
# Installed by bootstrap.sh as /usr/local/sbin/orbit-mesh-hashcheck. In the VM:
#   sudo orbit-mesh-hashcheck status
#   sudo orbit-mesh-hashcheck off    ROLLBACK: agents connect even when the TLS certificate they see is not
#                                    the expected one (the old, unsafe setting ignoreAgentHashCheck: true)
#   sudo orbit-mesh-hashcheck on     the check back on (the default)
# on/off restart MeshCentral (about 10 seconds; the agents reconnect by themselves). The choice is kept in
# /opt/orbit/.env (MESH_AGENT_HASH_CHECK), so the next bootstrap.sh / Update-OrbitVM.ps1 keeps it.
set -Eeuo pipefail

ORBIT_HOME=/opt/orbit
ENV_FILE="$ORBIT_HOME/.env"
CONF="$ORBIT_HOME/meshcentral/config.json"

[[ $EUID -eq 0 ]] || { echo "run with sudo" >&2; exit 1; }
[[ -f "$CONF" && -f "$ENV_FILE" ]] || { echo "Orbit is not set up here ($CONF or $ENV_FILE missing)" >&2; exit 1; }

env_get() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- || true; }
env_set() {
    if grep -qE "^$1=" "$ENV_FILE"; then sed -i "s|^$1=.*|$1=$2|" "$ENV_FILE"; else printf '%s=%s\n' "$1" "$2" >> "$ENV_FILE"; fi
}
show() {
    echo "MESH_AGENT_HASH_CHECK in $ENV_FILE : $(env_get MESH_AGENT_HASH_CHECK)"
    echo "ignoreAgentHashCheck in $CONF  : $(jq -r '.settings | if has("ignoreAgentHashCheck") then .ignoreAgentHashCheck else "not set (= false)" end' "$CONF")"
    echo "certUrl in $CONF               : $(jq -r '.domains[""].certUrl // "not set"' "$CONF")"
}

case "${1:-status}" in
    status) show; exit 0 ;;
    on)     mode=on;  ignore=false ;;
    off)    mode=off; ignore=true ;;
    *)      echo "usage: sudo orbit-mesh-hashcheck on|off|status" >&2; exit 2 ;;
esac

env_set MESH_AGENT_HASH_CHECK "$mode"
jq --argjson v "$ignore" '.settings.ignoreAgentHashCheck = $v' "$CONF" > "$CONF.new"
chmod 0644 "$CONF.new"
mv "$CONF.new" "$CONF"
echo "Restarting MeshCentral..."
/usr/local/bin/orbit-compose restart meshcentral >/dev/null
show
if [[ "$mode" == off ]]; then
    echo "The check is OFF: a LAN man-in-the-middle could control the agents again. Turn it back on with: sudo orbit-mesh-hashcheck on"
fi
