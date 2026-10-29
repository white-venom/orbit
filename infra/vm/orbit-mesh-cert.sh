#!/usr/bin/env bash
# Makes or renews the fixed TLS certificate that Caddy serves for mesh.orbit (docs/security-review.md, N1).
# Run by bootstrap.sh (as root); safe to run again: it only writes a new certificate when needed.
#
#   orbit-mesh-cert.sh --ca-cert FILE --ca-key FILE --out DIR --name mesh.orbit [--days 730] [--renew-days 60]
#
# Why a fixed certificate: MeshCentral agents send the SHA-384 hash of the TLS certificate they see, and
# MeshCentral only answers when it matches the certificate it expects (it reads that one from Caddy through
# the domain setting certUrl). Caddy's own leaf certificates change every few hours, which would break
# remote-desktop tunnels between two reads. This certificate stays the same for 2 years.
#
# A new certificate (RSA 2048, SAN = --name, --days days, signed directly by the CA) is written when:
#   - the certificate or key is missing, or the key does not belong to the certificate
#   - it is not RSA, or its names are not exactly DNS:<name>
#   - it expires in less than --renew-days days
#   - it was not signed by this CA (for example a new VM with a new Caddy root)
# The CA key is only read in place (never copied) and never printed. The new key is written with mode 0600.
# The previous pair is kept as mesh.crt.prev / mesh.key.prev.
#
# Exit codes: 0 = the current certificate is fine (nothing written), 3 = a new certificate was written,
#             anything else = error (nothing changed).
# Output: "unchanged: ..." or "renewed (<reason>): ...", then "sha384: <hex, lower case, no colons>".
set -Eeuo pipefail
umask 077

CA_CERT="" CA_KEY="" OUT_DIR="" NAME="" IPS="" BASE="mesh" DAYS=730 RENEW_DAYS=60
die() { printf 'orbit-mesh-cert: ERROR: %s\n' "$*" >&2; exit 1; }

# The IP certificate (O143, 29 Oct 2026): --ips "192.168.5.67, 192.168.22.67" --base ip makes ip.crt / ip.key whose
# names are exactly those addresses (IP:...), for the dashboard opened by IP. Behind the VM's NAT Caddy can't see which
# host address a browser dialled, so one certificate with every address is the only one that never shows a warning.
while [[ $# -gt 0 ]]; do
    case "$1" in
        --ca-cert)    CA_CERT="${2:?}"; shift 2 ;;
        --ca-key)     CA_KEY="${2:?}"; shift 2 ;;
        --out)        OUT_DIR="${2:?}"; shift 2 ;;
        --name)       NAME="${2:?}"; shift 2 ;;
        --ips)        IPS="${2:?}"; shift 2 ;;
        --base)       BASE="${2:?}"; shift 2 ;;
        --days)       DAYS="${2:?}"; shift 2 ;;
        --renew-days) RENEW_DAYS="${2:?}"; shift 2 ;;
        *)            die "unknown option: $1" ;;
    esac
done
[[ -n "$CA_CERT" && -n "$CA_KEY" && -n "$OUT_DIR" ]] && [[ -n "$NAME" || -n "$IPS" ]] && [[ -z "$NAME" || -z "$IPS" ]] \
    || die "usage: --ca-cert FILE --ca-key FILE --out DIR (--name HOST | --ips \"IP, IP\") [--base mesh] [--days N] [--renew-days N]"
[[ -r "$CA_CERT" && -r "$CA_KEY" ]] || die "CA certificate or key not readable"
[[ "$BASE" =~ ^[a-z][a-z0-9-]{0,31}$ ]] || die "invalid --base: $BASE"
if [[ -n "$NAME" ]]; then
    [[ "$NAME" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || die "invalid host name: $NAME"
    WANT_SAN="DNS:$NAME"
    SUBJECT="/CN=$NAME"
else
    ip_list=()
    IFS=', ' read -r -a parts <<< "$IPS"
    for ip in "${parts[@]}"; do
        [[ -z "$ip" ]] && continue
        [[ "$ip" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] || die "invalid IPv4 address: $ip"
        for o in "${BASH_REMATCH[@]:1}"; do (( o <= 255 )) || die "invalid IPv4 address: $ip"; done
        [[ " ${ip_list[*]-} " == *" $ip "* ]] || ip_list+=("$ip")
    done
    (( ${#ip_list[@]} > 0 && ${#ip_list[@]} <= 32 )) || die "--ips needs 1 to 32 addresses"
    WANT_SAN="$(printf 'IPAddress:%s,' "${ip_list[@]}")"; WANT_SAN="${WANT_SAN%,}"
    SUBJECT="/CN=Orbit by IP"
fi
[[ "$DAYS" =~ ^[0-9]+$ && "$RENEW_DAYS" =~ ^[0-9]+$ ]] || die "--days and --renew-days must be numbers"
(( DAYS > RENEW_DAYS && DAYS <= 825 )) || die "--days must be more than --renew-days and at most 825 (browser limit)"

CRT="$OUT_DIR/$BASE.crt"
KEY="$OUT_DIR/$BASE.key"

sha384_of() { openssl x509 -in "$1" -noout -fingerprint -sha384 | cut -d= -f2 | tr -d ':' | tr 'A-F' 'a-f'; }

# Prints why the certificate at $1 (key $2) must be replaced; prints nothing when it is fine.
problem_with() {
    local crt="$1" key="$2" san text
    [[ -s "$crt" && -s "$key" ]] || { echo "missing"; return; }
    text="$(openssl x509 -in "$crt" -noout -text 2>/dev/null)" || { echo "unreadable certificate"; return; }
    [[ "$(openssl x509 -in "$crt" -noout -pubkey 2>/dev/null)" == "$(openssl pkey -in "$key" -pubout 2>/dev/null)" ]] \
        || { echo "key does not match the certificate"; return; }
    [[ "$text" == *"Public Key Algorithm: rsaEncryption"* ]] || { echo "not RSA"; return; }
    san="$(openssl x509 -in "$crt" -noout -ext subjectAltName 2>/dev/null | sed -n '2,$p' | tr -d ' \t' | tr '\n' ',' | sed 's/,$//')"
    [[ "$san" == "$WANT_SAN" ]] || { echo "names are '${san:-none}', want $WANT_SAN"; return; }
    openssl x509 -in "$crt" -noout -checkend $(( RENEW_DAYS * 86400 )) >/dev/null 2>&1 \
        || { echo "expires $(openssl x509 -in "$crt" -noout -enddate | cut -d= -f2) (less than $RENEW_DAYS days left)"; return; }
    openssl verify -CAfile "$CA_CERT" -purpose sslserver "$crt" >/dev/null 2>&1 || { echo "not signed by this CA"; return; }
}

reason="$(problem_with "$CRT" "$KEY")"
if [[ -z "$reason" ]]; then
    echo "unchanged: $CRT valid until $(openssl x509 -in "$CRT" -noout -enddate | cut -d= -f2)"
    echo "sha384: $(sha384_of "$CRT")"
    exit 0
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$work/mesh.key" 2>/dev/null || die "could not make the RSA key"
openssl req -new -key "$work/mesh.key" -subj "$SUBJECT" -out "$work/mesh.csr" || die "could not make the certificate request"
cat > "$work/ext.cnf" <<EOF
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = $(printf '%s' "$WANT_SAN" | sed -e 's/IPAddress:/IP:/g' -e 's/,/, /g')
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
EOF
openssl x509 -req -in "$work/mesh.csr" -CA "$CA_CERT" -CAkey "$CA_KEY" \
    -set_serial "0x$(openssl rand -hex 16)" -days "$DAYS" -sha256 -extfile "$work/ext.cnf" \
    -out "$work/mesh.crt" 2>/dev/null || die "could not sign the certificate with the CA"
# The new pair must pass the same checks before it replaces anything.
check="$(problem_with "$work/mesh.crt" "$work/mesh.key")"
[[ -z "$check" ]] || die "the new certificate failed its own check: $check"

install -d -m 0700 "$OUT_DIR"
[[ -f "$CRT" ]] && cp -p "$CRT" "$CRT.prev"
[[ -f "$KEY" ]] && cp -p "$KEY" "$KEY.prev"
install -m 0600 "$work/mesh.key" "$KEY.new"
install -m 0644 "$work/mesh.crt" "$CRT.new"
mv -f "$KEY.new" "$KEY"
mv -f "$CRT.new" "$CRT"
echo "renewed ($reason): $CRT valid until $(openssl x509 -in "$CRT" -noout -enddate | cut -d= -f2)"
echo "sha384: $(sha384_of "$CRT")"
exit 3
