#!/bin/bash
# Read-only check of the mesh.orbit certificate and MeshCentral's agent certificate check
# (docs/security-review.md, N1). Run by infra/host/Test-OrbitMeshTls.ps1; changes nothing.
# The sudo password arrives base64-encoded on stdin. Argument: the MeshCentral host name (default mesh.orbit).
# Output: "KEY: value" lines, then "LOG:" and "AGENT:" lines. Never prints keys or secrets
# (from /opt/orbit/.env it reads only MESH_TLS_MODE and MESH_AGENT_HASH_CHECK).
set -uo pipefail
IFS= read -r LINE
PW="$(printf %s "$LINE" | tr -cd 'A-Za-z0-9+/=' | base64 -d)"
unset LINE
S() { printf "%s\n" "$PW" | sudo -S -p "" "$@"; }

MESH_NAME="${1:-mesh.orbit}"
ENV_FILE=/opt/orbit/.env
CRT=/opt/orbit/mesh-cert/mesh.crt
CONF=/opt/orbit/meshcentral/config.json
MC=orbit-meshcentral-1
CADDY=orbit-caddy-1
hex384() { cut -d= -f2 | tr -d ':' | tr 'A-F' 'a-f'; }
env_val() { S grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2-; }
# Reads settings from a MeshCentral config on stdin (keys may be in any case: MeshCentral lower-cases them).
conf_view() {
    jq -r 'def lk: with_entries(.key |= ascii_downcase);
      (.settings // {} | lk) as $s | ((.domains // {})[""] // {} | lk) as $d
      | "CERTURL: \($d.certurl // "-")",
        "IGNOREAGENTHASHCHECK: \(if $s | has("ignoreagenthashcheck") then $s.ignoreagenthashcheck else "not set" end)",
        "FORCE2FACTOR: \((($d.passwordrequirements // {}) | lk).force2factor // false)"' 2>/dev/null
}

echo "ENV_MESH_TLS_MODE: $(env_val MESH_TLS_MODE || true)"
echo "ENV_MESH_AGENT_HASH_CHECK: $(env_val MESH_AGENT_HASH_CHECK || true)"

# --- the fixed certificate on disk
if S test -s "$CRT"; then
    echo "FIXED_CERT: present"
    echo "FIXED_SHA384: $(S openssl x509 -in "$CRT" -noout -fingerprint -sha384 | hex384)"
    echo "FIXED_NOT_AFTER: $(S openssl x509 -in "$CRT" -noout -enddate | cut -d= -f2)"
    echo "FIXED_SAN: $(S openssl x509 -in "$CRT" -noout -ext subjectAltName | sed -n '2,$p' | tr -d ' ' | paste -sd, -)"
    echo "FIXED_KEY_FILE: $(S stat -c '%a %U' /opt/orbit/mesh-cert/mesh.key 2>/dev/null || echo missing)"
    root="$(S docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$CADDY" 2>/dev/null)/caddy/pki/authorities/local/root.crt"
    if S openssl verify -CAfile "$root" "$CRT" >/dev/null 2>&1; then echo "FIXED_SIGNED_BY_ORBIT_ROOT: yes"; else echo "FIXED_SIGNED_BY_ORBIT_ROOT: no"; fi
else
    echo "FIXED_CERT: missing"
fi

# --- what Caddy serves inside the VM (MeshCentral reads the same through certUrl)
echo "SERVED_IN_VM_SHA384: $(timeout 10 openssl s_client -connect 127.0.0.1:443 -servername "$MESH_NAME" </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha384 2>/dev/null | hex384)"
echo "CADDY_ENV_MESH_TLS_MODE: $(S docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$CADDY" 2>/dev/null | sed -n 's/^MESH_TLS_MODE=//p')"

# --- MeshCentral config: the rendered file, and the copy the running container sees
conf_view < "$CONF" | sed 's/^/CONF_FILE_/'
running="$(S docker exec "$MC" cat /opt/meshcentral/meshcentral-data/config.json 2>/dev/null)"
printf '%s\n' "$running" | conf_view | sed 's/^/CONF_RUNNING_/'
if [ "$(printf '%s\n' "$running" | jq -S -c . 2>/dev/null)" = "$(jq -S -c . "$CONF" 2>/dev/null)" ]; then
    echo "CONF_RUNNING_SAME_AS_FILE: yes"
else
    echo "CONF_RUNNING_SAME_AS_FILE: no (the container still sees an older file; it reads it again when restarted)"
fi

# --- MeshCentral process
started="$(S docker inspect -f '{{.State.StartedAt}}' "$MC" 2>/dev/null)"
echo "MC_STATE: $(S docker inspect -f '{{.State.Status}}' "$MC" 2>/dev/null)"
echo "MC_STARTED: $(date -d "$started" '+%Y-%m-%d %H:%M:%S' 2>/dev/null)"
echo "MC_STARTED_EPOCH: $(date -d "$started" +%s 2>/dev/null || echo 0)"
echo "NOW_EPOCH: $(date +%s)"
echo "MC_VERSION: $(S docker exec "$MC" sh -c 'grep -m1 "\"version\"" /opt/meshcentral/meshcentral/package.json' 2>/dev/null | tr -dc '0-9.')"
echo "MC_TCP_CONNECTIONS: $(S docker exec "$MC" sh -c 'cat /proc/net/tcp /proc/net/tcp6 2>/dev/null' | awk '$2 ~ /:114E$/ && $4 == "01"' | wc -l)"

# --- MeshCentral log since its last start: certificate and agent lines
S docker logs --since "$started" "$MC" 2>&1 \
    | grep -E 'Loaded web certificate|SHA384 (cert|key) hash|Failed to load web certificate|bad web cert hash|Agent reported web cert hash|hash checking is being skipped|bad signature|server running on port' \
    | tail -n 40 | sed 's/^/LOG: /'

# --- agents: last connect / disconnect per device from MeshCentral's database (NeDB, newest line wins).
# A "lastconnect" record with cause 1 is written only after an agent passed the full authentication.
since_ms="$(( $(date -d "$started" +%s 2>/dev/null || echo 0) * 1000 ))"
S docker exec "$MC" cat /opt/meshcentral/meshcentral-data/meshcentral.db 2>/dev/null | jq -R -s -r --argjson since "$since_ms" '
    reduce (split("\n")[] | fromjson? | select(type == "object" and has("_id"))) as $d ({n: {}, l: {}};
        if $d["$$deleted"] == true then del(.n[$d._id]) | del(.l[$d._id | ltrimstr("lc")])
        elif $d.type? == "node" then .n[$d._id] = $d.name
        elif $d.type? == "lastconnect" then .l[$d._id | ltrimstr("lc")] = $d
        else . end)
    | .n as $names | .l | to_entries[] | select($names[.key] != null)
    | "AGENT: \($names[.key]) | \(if .value.cause == 1 and .value.time >= $since then "connected" else "not connected" end) | last \(if .value.cause == 1 then "connect" else "disconnect" end) \(.value.time / 1000 | floor | strflocaltime("%Y-%m-%d %H:%M:%S")) | \(.value.addr // "-")"' \
    2>/dev/null || echo "AGENT: (could not read MeshCentral's database)"
unset PW
