#!/bin/bash
# Read-only check of Orbit's MeshCentral login (Phase 2 remote control, backend/app/mesh/client.py). Run by
# infra/host/Test-OrbitMeshLink.ps1; changes nothing. The sudo password arrives base64-encoded on stdin.
# Output: "KEY: value" lines. Never prints the login token key or anything derived from it: only whether it is set,
# its length, and whether two copies are the same. The backend's own check (python -m app.mesh.check) prints counts
# only, never device names.
set -uo pipefail
IFS= read -r LINE
PW="$(printf %s "$LINE" | tr -cd 'A-Za-z0-9+/=' | base64 -d)"
unset LINE
S() { printf "%s\n" "$PW" | sudo -S -p "" "$@"; }

ENV_FILE=/opt/orbit/.env
MC=orbit-meshcentral-1
MESH_DB=/opt/meshcentral/meshcentral-data/meshcentral.db
env_val() { S grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2-; }

key="$(env_val ORBIT_MESH_TOKEN_KEY)"
user="$(env_val ORBIT_MESH_USER)"
if [ -n "$key" ]; then echo "ENV_TOKEN_KEY: set (${#key} hex characters)"; else echo "ENV_TOKEN_KEY: missing"; fi
echo "ENV_MESH_USER: ${user:-(not set)}"
echo "ENV_DATA_SOURCE: $(env_val ORBIT_DATA_SOURCE)"

# MeshCentral's side: its key (compared, never shown) and the account.
db="$(S docker exec "$MC" cat "$MESH_DB" 2>/dev/null)"
if [ -z "$db" ]; then
    echo "MESH_DB: not readable"
else
    dbkey="$(printf '%s\n' "$db" | jq -R -r 'fromjson? | select(type == "object" and ._id == "LoginCookieEncryptionKey") | .key // empty' 2>/dev/null | tail -n 1)"
    if [ -z "$dbkey" ]; then echo "MESH_DB_KEY: not found"
    elif [ "$dbkey" = "$key" ]; then echo "MESH_DB_KEY: same as .env"
    else echo "MESH_DB_KEY: differs from .env"; fi
    unset dbkey
    account="$(printf '%s\n' "$db" | jq -R -s -r --arg u "$user" '
        reduce (split("\n")[] | fromjson? | select(type == "object" and has("_id"))) as $d ({};
            if $d["$$deleted"] == true then del(.[$d._id]) else .[$d._id] = $d end)
        | .[$u] // empty | if .siteadmin == 4294967295 then "site admin" else "not a site admin" end' 2>/dev/null)"
    echo "MESH_ACCOUNT: ${account:-not found}"
    echo "MESH_GROUP_ORBIT: $(printf '%s\n' "$db" | jq -R -s -r '
        reduce (split("\n")[] | fromjson? | select(type == "object" and has("_id"))) as $d ({};
            if $d["$$deleted"] == true then del(.[$d._id]) else .[$d._id] = $d end)
        | [.[] | select(.type? == "mesh" and (.deleted // null) == null and ((.name // "") | ascii_downcase) == "orbit")]
        | length' 2>/dev/null)"
fi
unset db key

# The running backend: does it have the key (length only), and can it log in?
be="$(S orbit-compose ps -q orbit-backend 2>/dev/null | head -n 1)"
if [ -z "$be" ]; then
    echo "BACKEND: not running"
else
    echo "BACKEND: running"
    n="$(S docker exec "$be" sh -c 'printf %s "${ORBIT_MESH_TOKEN_KEY:-}" | wc -c' 2>/dev/null | tr -dc '0-9')"
    if [ "${n:-0}" -gt 0 ]; then echo "BACKEND_TOKEN_KEY: set ($n hex characters)"; else echo "BACKEND_TOKEN_KEY: missing"; fi
    echo "BACKEND_MESH_USER: $(S docker exec "$be" sh -c 'printf %s "${ORBIT_MESH_USER:-}"' 2>/dev/null)"
    S docker exec "$be" python -m app.mesh.check 2>/dev/null | grep -E '^[A-Z_]+: ' | sed 's/^/CHECK_/'
fi
unset PW
