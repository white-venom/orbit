"""Re-import Orbit's Zabbix templates after a change (no token rotation, unlike zabbix-api-setup.py).

Imports orbit-windows-template.yaml (Orbit Windows, Orbit RDP Server, Orbit Outside Checker, Orbit Line
Checker), orbit-linux-template.yaml (Orbit Linux), and the Sophos and switch templates if present. Items, triggers
and discovery rules that are no longer in a template are deleted from that template (so a renamed key doesn't linger
as "not supported"). It also makes sure the "Orbit API" user group has read-write on the Orbit host groups and read
on the templates (see ensure_api_rights), and that the auto-registration action for Linux agents exists ("Orbit -
Linux"; the Windows actions exclude "orbit;linux"; see orbit_autoreg.py).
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

from orbit_autoreg import ensure_linux_actions  # next to this file

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = [
    "orbit-windows-template.yaml",
    "orbit-linux-template.yaml",
    "orbit-sophos-sfos-snmp.yaml",
    "orbit-switch-snmp.yaml",
]
# Host groups the backend uses. Only a super admin may create host groups, so they are made here.
API_GROUPS = ["Orbit", "Orbit/Pending", "Orbit/Infrastructure", "Orbit/Firewalls", "Orbit/Switches", "Orbit/Lines"]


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


def ensure_api_rights(c, token) -> None:
    """The backend's user (group "Orbit API") changes Orbit hosts: it links the line checker template to
    a PC, sets that PC's IP macro, and adds switch and line hosts. Give the group read-write on every
    Orbit host group and read on the template groups (needed to find a template to link)."""
    for name in API_GROUPS:
        if not call(c, "hostgroup.get", {"output": ["groupid"], "filter": {"name": [name]}}, token):
            call(c, "hostgroup.create", {"name": name}, token)
    ug = call(c, "usergroup.get", {"output": ["usrgrpid"], "filter": {"name": ["Orbit API"]}}, token)
    if not ug:
        print("user group 'Orbit API' not found: run zabbix-api-setup.py first", flush=True)
        return
    hgroups = call(c, "hostgroup.get", {"output": ["groupid", "name"]}, token)
    tgroups = call(c, "templategroup.get", {"output": ["groupid"]}, token)
    orbit = [g for g in hgroups if g["name"] == "Orbit" or g["name"].startswith("Orbit/")]
    call(c, "usergroup.update", {
        "usrgrpid": ug[0]["usrgrpid"],
        "hostgroup_rights": [{"id": g["groupid"], "permission": 3} for g in orbit],   # 3 = read-write
        "templategroup_rights": [{"id": g["groupid"], "permission": 2} for g in tgroups],   # 2 = read
    }, token)
    print(f"user group 'Orbit API': read-write on {len(orbit)} Orbit host groups, read on templates", flush=True)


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
    ensure_api_rights(c, token)
    pending = call(c, "hostgroup.get", {"output": ["groupid"], "filter": {"name": ["Orbit/Pending"]}}, token)
    ensure_linux_actions(
        lambda method, params: call(c, method, params, token),
        str(pending[0]["groupid"]),
        lambda *a: print(*a, flush=True),
    )
    call(c, "user.logout", [], token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
