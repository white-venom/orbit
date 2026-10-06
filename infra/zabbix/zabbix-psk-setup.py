"""Turn on Zabbix pre-shared-key (PSK) encryption for the Orbit agents, in safe steps (security review 2026-09-28).

Why: without it the agents' data crosses the LAN in clear text, and any device on the LAN can auto-register as a
new "PC" or send data in the name of an existing PC (active checks only need the host name).

It changes two places, nothing else (no token rotation, unlike zabbix-api-setup.py):
  - Administration > General > Autoregistration: which connections may register new hosts
  - every host linked to the template "Orbit Windows" or "Orbit Linux": which connections Zabbix accepts from that
    agent (the Linux agent's installer carries the same key file)
  (the VM's own agent "orbit-vm" stays unencrypted; it talks to Zabbix inside the VM only)

Modes:
  both      accept unencrypted AND PSK (step 1: nothing breaks; agents move to PSK one by one)
  psk-only  accept PSK only (step 3: after every agent runs with the key; see docs/security-review.md)
  off       accept unencrypted only (undo)

The key file holds the hex PSK, made once with (path: agent/installer/bin/orbit-zabbix.psk)
    python -c "import secrets,sys; open(sys.argv[1],'w').write(secrets.token_hex(32))" <path>
The same file goes into the agent installer zip (bin/orbit-zabbix.psk). Never commit it (.gitignore: *.psk).
The Zabbix Admin password is read from the first line of stdin. Talks to Zabbix through Caddy
(https://<host>:<port>, Host header zabbix.orbit); TLS is not verified (local VM only).

    see infra/host/Set-OrbitZabbixPsk.ps1 (reads the Admin password from the DPAPI file)
"""

import argparse
import base64
import http.client
import json
import re
import ssl
import sys

# Zabbix API values: tls_accept is a bit mask (1 = unencrypted, 2 = PSK, 4 = certificate).
MODES = {"both": 3, "psk-only": 2, "off": 1}
TEMPLATE = "Orbit Windows"
LINUX_TEMPLATE = "Orbit Linux"  # optional: older setups have not imported it yet
PSK_RE = re.compile(r"^[0-9a-fA-F]{32,512}$")
IDENTITY_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def call(conn_args, method, params, token=None):
    host, port, vhost = conn_args
    conn = http.client.HTTPSConnection(host, port, context=ssl._create_unverified_context(), timeout=120)
    headers = {"Content-Type": "application/json-rpc", "Host": f"{vhost}:{port}"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1})
    conn.request("POST", "/api_jsonrpc.php", body, headers)
    data = json.loads(conn.getresponse().read().decode())
    if "error" in data:
        raise RuntimeError(f"{method}: {data['error']}")
    return data["result"]


def read_psk(path):
    with open(path, "rb") as f:
        raw = f.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("utf-16")  # e.g. written with ">" in Windows PowerShell 5.1
    psk = text.strip()
    if not PSK_RE.fullmatch(psk) or len(psk) % 2:
        raise ValueError(f"{path} is not a Zabbix PSK (an even number of 32-512 hex digits)")
    return psk


def tls_params(mode, identity, psk):
    """The TLS fields for autoregistration.update / host.update. The PSK is sent only when it is used."""
    p = {"tls_accept": MODES[mode]}
    if mode != "off":
        p.update({"tls_psk_identity": identity, "tls_psk": psk})
    return p


def apply(c, token, mode, identity, psk, dry_run=False, out=print):
    """Sets autoregistration and every "Orbit Windows" / "Orbit Linux" host. Returns the number of hosts changed."""
    tpl = call(
        c, "template.get", {"output": ["templateid", "host"], "filter": {"host": [TEMPLATE, LINUX_TEMPLATE]}}, token
    )
    if not any(t.get("host") == TEMPLATE for t in tpl):
        raise RuntimeError(f"template '{TEMPLATE}' not found: run zabbix-api-setup.py first")
    hosts = call(
        c,
        "host.get",
        {"output": ["hostid", "host", "tls_accept"], "templateids": [t["templateid"] for t in tpl]},
        token,
    )
    params = tls_params(mode, identity, psk)
    names = " / ".join(f"'{t.get('host')}'" for t in tpl)
    out(f"mode {mode}: autoregistration and {len(hosts)} {names} hosts accept tls_accept={params['tls_accept']}")
    if dry_run:
        for h in hosts:
            out(f"  would set {h['host']} (now tls_accept={h.get('tls_accept')})")
        return 0
    call(c, "autoregistration.update", params, token)
    for h in hosts:
        call(c, "host.update", {"hostid": h["hostid"], **params}, token)
    return len(hosts)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--mode", choices=sorted(MODES), required=True)
    ap.add_argument("--psk-file", help="hex PSK file (needed for 'both' and 'psk-only')")
    ap.add_argument(
        "--identity", default="orbit-agents", help="PSK identity (same as the installer's ZabbixPskIdentity)"
    )
    ap.add_argument("--host", default="192.168.5.67")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--vhost", default="zabbix.orbit")
    ap.add_argument("--password-base64", action="store_true", help="stdin line is base64 (from PowerShell)")
    ap.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    args = ap.parse_args()

    if not IDENTITY_RE.fullmatch(args.identity):
        ap.error("--identity: 1-64 characters, letters, digits, . _ -")
    psk = ""
    if args.mode != "off":
        if not args.psk_file:
            ap.error("--psk-file is needed for this mode")
        psk = read_psk(args.psk_file)

    line = sys.stdin.readline().strip().lstrip("\ufeff")
    pw = (
        base64.b64decode("".join(ch for ch in line if ch.isalnum() or ch in "+/=")).decode()
        if args.password_base64
        else line
    )
    c = (args.host, args.port, args.vhost)
    token = call(c, "user.login", {"username": "Admin", "password": pw})
    try:
        n = apply(c, token, args.mode, args.identity, psk, args.dry_run, out=lambda s: print(s, flush=True))
    finally:
        call(c, "user.logout", [], token)
    if not args.dry_run:
        print(f"done: autoregistration + {n} hosts set to '{args.mode}'", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
