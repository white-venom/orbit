#!/usr/bin/env bash
# Orbit: intake limits in front of Zabbix's SNMP trap handler (docs/security-review.md C6: anyone who reaches UDP 162
# can send). snmptrapd runs this once per trap ("traphandle default" in infra/snmptraps/snmptrapd.conf), one trap at a
# time, with the trap on stdin: line 1 the sender's host name, line 2 the transport
# ("UDP: [10.0.2.2]:40000->[172.18.0.5]:1162"), then one "OID value" line per variable binding.
#
# A trap goes on to the image's own handler (/usr/sbin/zabbix_trap_handler.sh, which appends it to snmptraps.log for
# the Zabbix server) unless it is
#   size  larger than ORBIT_TRAP_MAX_BYTES (8 KB);
#   rate  over ORBIT_TRAP_RATE (600) traps in this minute from its sender, or over ORBIT_TRAP_RATE_ALL (3000) from all
#         senders together. The sender is snmpTrapAddress.0 when the trap carries it, else the transport address
#         (VirtualBox NAT shows every sender as one address, so the total limit is the one that counts most);
#   full  arriving while snmptraps.log is over ORBIT_TRAP_LOG_MAX_BYTES (100 MB) and can't be moved aside. The image
#         runs no logrotate, so this script moves a full snmptraps.log to snmptraps.log.1 (replacing the one before);
#         the Zabbix server notices the new file and goes on with it.
# Counters per UTC hour: orbit-intake/traps-YYYY-MM-DDTHH.txt next to snmptraps.log, lines "received N", "passed N",
# "size N", "rate N", "full N"; read by orbit-backend (backend/app/firewalls/intake.py) for the Firewalls page.
# Counter files older than 2 days are deleted here. A dropped trap is never written anywhere else.
set -u

TRAP_DIR="${ORBIT_TRAP_DIR:-${ZABBIX_USER_HOME_DIR:-/var/lib/zabbix}/snmptraps}"
HANDLER="${ORBIT_TRAP_HANDLER:-/usr/sbin/zabbix_trap_handler.sh}"
STATE_DIR="${ORBIT_TRAP_STATE_DIR:-/tmp/orbit-trap-limit}"
MAX_BYTES="${ORBIT_TRAP_MAX_BYTES:-8192}"
RATE="${ORBIT_TRAP_RATE:-600}"
RATE_ALL="${ORBIT_TRAP_RATE_ALL:-3000}"
LOG_MAX_BYTES="${ORBIT_TRAP_LOG_MAX_BYTES:-104857600}"
for v in MAX_BYTES RATE RATE_ALL LOG_MAX_BYTES; do
    [[ "${!v}" =~ ^[0-9]{1,12}$ ]] || exit 0   # a broken setting drops nothing silently: it stops here, uncounted
done

COUNT_DIR="$TRAP_DIR/orbit-intake"
utc_hour() {
    # The counter file's hour in UTC whatever the container's TZ (orbit-backend reads them by UTC hour).
    local -x TZ=UTC0   # exported: bash only re-reads the time zone for an exported TZ
    printf -v HOUR '%(%Y-%m-%dT%H)T' "$NOW"
}
printf -v NOW '%(%s)T' -1
utc_hour
MINUTE=$(( NOW / 60 ))

count() {
    # Adds 1 to "received" and to the given outcome in this hour's counter file.
    local file="$COUNT_DIR/traps-$HOUR.txt" k v
    local -A c=([received]=0 [passed]=0 [size]=0 [rate]=0 [full]=0)
    if [[ -f "$file" ]]; then
        while read -r k v; do
            [[ -n "${c[$k]+x}" && "$v" =~ ^[0-9]{1,15}$ ]] && c[$k]=$v
        done < "$file"
    else
        mkdir -p "$COUNT_DIR" 2>/dev/null
        find "$COUNT_DIR" -name 'traps-*.txt' -mmin +2880 -delete 2>/dev/null
    fi
    c[received]=$(( c[received] + 1 ))
    c[$1]=$(( c[$1] + 1 ))
    printf 'received %d\npassed %d\nsize %d\nrate %d\nfull %d\n' \
        "${c[received]}" "${c[passed]}" "${c[size]}" "${c[rate]}" "${c[full]}" 2>/dev/null > "$file"
}

# At most MAX_BYTES + 1 characters are read: more means too large (the rest is never read).
trap_text=""
IFS= read -r -d '' -n $(( MAX_BYTES + 1 )) trap_text
if (( ${#trap_text} > MAX_BYTES )); then
    count size
    exit 0
fi

# The sender: snmpTrapAddress.0 if the trap has it, else the transport source; only address characters are kept.
sender=""
n=0
while IFS= read -r line; do
    n=$(( n + 1 ))
    if (( n == 2 )) && [[ "$line" =~ \[([^]]+)\] ]]; then
        sender="${BASH_REMATCH[1]}"
    elif [[ "$line" =~ ^[^[:space:]]*(snmpTrapAddress\.0|1\.3\.6\.1\.6\.3\.18\.1\.3\.0)[[:space:]]+(.*)$ ]]; then
        sender="${BASH_REMATCH[2]}"
    fi
done <<< "$trap_text"
sender="${sender//[^0-9A-Fa-f.:]/}"
sender="${sender:0:45}"
[[ -n "$sender" ]] || sender="unknown"

# Fixed one-minute windows: one small file per sender and one for all senders, in STATE_DIR.
bump() {
    # Echoes the new count of window $1 (0 when it can't be stored: then the limit can't be applied either).
    local file="$STATE_DIR/$MINUTE-$1" n=0
    [[ -f "$file" ]] && read -r n < "$file"
    [[ "$n" =~ ^[0-9]{1,12}$ ]] || n=0
    n=$(( n + 1 ))
    printf '%d\n' "$n" 2>/dev/null > "$file" || n=0
    echo "$n"
}
if [[ ! -f "$STATE_DIR/$MINUTE-all" ]]; then
    mkdir -p "$STATE_DIR" 2>/dev/null
    for f in "$STATE_DIR"/*; do
        [[ -e "$f" && "$f" != "$STATE_DIR/$MINUTE-"* ]] && rm -f -- "$f"
    done
fi
all=$(bump all)
mine=$(bump "s-$sender")
if (( all > RATE_ALL || mine > RATE )); then
    count rate
    exit 0
fi

# snmptraps.log over its limit: move it aside (Zabbix follows), or drop the trap if that fails.
log="$TRAP_DIR/snmptraps.log"
size=0
if [[ -f "$log" ]]; then
    size=$(stat -c %s "$log" 2>/dev/null || wc -c < "$log" 2>/dev/null || echo 0)
    size="${size//[^0-9]/}"
fi
if [[ -n "$size" ]] && (( size > LOG_MAX_BYTES )); then
    if ! mv -f -- "$log" "$log.1" 2>/dev/null; then
        count full
        exit 0
    fi
fi

count passed
printf '%s' "$trap_text" | "${BASH:-/bin/bash}" "$HANDLER"
exit 0
