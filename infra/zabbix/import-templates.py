"""Re-import Orbit's Zabbix templates after a change (no token rotation, unlike zabbix-api-setup.py).

Imports orbit-windows-template.yaml (Orbit Windows, Orbit RDP Server, Orbit Outside Checker), and the
Sophos and switch templates if present. Items, triggers and discovery rules that are no longer in a
template are deleted from that template (so a renamed key doesn't linger as "not supported").
The Zabbix Admin password is read from the first line of stdin. Talks to Zabbix through Caddy
(https://<host>:<port>, Host header zabbix.orbit); TLS is not verified (local VM only).

    Get-OrbitZabbix... | python import-templates.py        (see infra/host/Import-OrbitZabbixTemplates.ps1)
"""

import argparse
import base64
import http.client
import json
import os
import ssl
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ["orbit-windows-template.yaml", "orbit-sophos-sfos-snmp.yaml", "orbit-switch-snmp.yaml"]


def call(conn_args, method, params, token=None):
    host, port, vhost = conn_args
    conn = http.client.HTTPSConnection(host, port, context=ssl._create_unverified_context(), timeout=120)
    headers = {"Content-Type": "application/json-rpc", "Host": f"{vhost}:{port}"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    conn.request("POST", "/api_jsonrpc.php", json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1}), headers)
    data = json.loads(conn.getresponse().read().decode())
    if "error" in data:
        raise RuntimeError(f"{method}: {data['error']}")
    return data["result"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="192.168.5.67")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--vhost", default="zabbix.orbit")
    ap.add_argument("--password-base64", action="store_true", help="stdin line is base64 (from PowerShell)")
    args = ap.parse_args()
    line = sys.stdin.readline().strip().lstrip("﻿")
    pw = base64.b64decode("".join(c for c in line if c.isalnum() or c in "+/=")).decode() if args.password_base64 else line
    c = (args.host, args.port, args.vhost)
    token = call(c, "user.login", {"username": "Admin", "password": pw})
    upd = {"createMissing": True, "updateExisting": True}
    rules = {
        "template_groups": upd, "templates": upd, "graphs": upd, "valueMaps": upd,
        "items": dict(upd, deleteMissing=True), "triggers": dict(upd, deleteMissing=True),
        "discoveryRules": dict(upd, deleteMissing=True), "templateLinkage": {"createMissing": True},
    }
    for name in FILES:
        path = os.path.join(HERE, name)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            call(c, "configuration.import", {"format": "yaml", "source": f.read(), "rules": rules}, token)
        print(f"imported {name}", flush=True)
    call(c, "user.logout", [], token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
