"""One-time Zabbix 7.0 setup for Orbit through the JSON-RPC API. Run it on the host PC (Python 3.10+, no extra packages).

It is safe to run again (it skips or updates what exists). It does:
  1. host groups Orbit, Orbit/Pending, Orbit/Infrastructure, Orbit/Firewalls, Orbit/Switches, Orbit/Lines
  2. imports orbit-windows-template.yaml and orbit-linux-template.yaml (next to this file)
  3. the auto-registration actions from README.md, plus "Orbit - Linux" (metadata "orbit;linux" -> Orbit/Pending +
     "Orbit Linux"; the Windows actions get "does not contain orbit;linux", see orbit_autoreg.py)
  4. user group "Orbit API" (read-write on the Orbit host groups, read on the template groups), user
     "orbit-api" (Admin role; drule.get/dhost.get need it)
     and a fresh API token "orbit-backend" (an older token with that name is deleted)
  5. if the Admin password is still the default "zabbix": sets a random one

It talks to Zabbix through Caddy (https://<host>:<port>, Host header zabbix.orbit). TLS is not verified
(Caddy's internal CA may not be trusted on this PC yet); use it only against the local VM.

Output: ONE JSON line on stdout {"admin_password","api_password","api_token"}. Progress goes to stderr.
Never print stdout to a shared screen. Example (PowerShell, stores each value DPAPI-protected):
    $o = python .\\zabbix-api-setup.py | ConvertFrom-Json
    foreach ($p in 'admin_password','api_password','api_token') {
        ConvertTo-SecureString $o.$p -AsPlainText -Force | ConvertFrom-SecureString |
            Set-Content "E:\\Orbit-VM\\secrets\\orbit-test-zabbix-$($p -replace '_','-').dpapi" }
If Admin already has a new password, pass it with --admin-password-stdin (first line of stdin).
"""
import argparse
import http.client
import json
import os
import secrets
import ssl
import string
import sys

from orbit_autoreg import ensure_linux_actions  # next to this file

HERE = os.path.dirname(os.path.abspath(__file__))


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class Api:
    def __init__(self, host, port, vhost):
        self.host, self.port, self.vhost = host, port, vhost
        self.ctx = ssl._create_unverified_context()
        self.token = None
        self._id = 0

    def call(self, method, params, auth=True):
        self._id += 1
        conn = http.client.HTTPSConnection(self.host, self.port, context=self.ctx, timeout=120)
        headers = {"Content-Type": "application/json-rpc", "Host": f"{self.vhost}:{self.port}"}
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": self._id})
        conn.request("POST", "/api_jsonrpc.php", body, headers)
        data = json.loads(conn.getresponse().read().decode())
        if "error" in data:
            raise RuntimeError(f"{method}: {data['error']}")
        return data["result"]


def new_password(n=24):
    a = string.ascii_letters + string.digits
    return "".join(secrets.choice(a) for _ in range(n)) + "-7a"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8443, help="8443 (Main port set) or 9443 (Alt)")
    ap.add_argument("--vhost", default="zabbix.orbit")
    ap.add_argument("--template", default=os.path.join(HERE, "orbit-windows-template.yaml"))
    ap.add_argument("--admin-password-stdin", action="store_true")
    args = ap.parse_args()

    api = Api(args.host, args.port, args.vhost)
    log("Zabbix API", api.call("apiinfo.version", {}, auth=False))
    admin_pw = "zabbix"
    if args.admin_password_stdin:
        admin_pw = sys.stdin.readline().strip().lstrip("\ufeff")
    api.token = api.call("user.login", {"username": "Admin", "password": admin_pw}, auth=False)

    groups = {}
    for name in ["Orbit", "Orbit/Pending", "Orbit/Infrastructure", "Orbit/Firewalls", "Orbit/Switches", "Orbit/Lines"]:
        g = api.call("hostgroup.get", {"filter": {"name": [name]}})
        groups[name] = g[0]["groupid"] if g else api.call("hostgroup.create", {"name": name})["groupids"][0]
    log("host groups", groups)

    with open(args.template, encoding="utf-8") as f:
        src = f.read()
    upd = {"createMissing": True, "updateExisting": True}
    rules = {
        "template_groups": upd, "templates": upd, "graphs": upd, "valueMaps": upd,
        "items": dict(upd, deleteMissing=False), "triggers": dict(upd, deleteMissing=False),
        "discoveryRules": dict(upd, deleteMissing=False), "templateLinkage": {"createMissing": True},
    }
    api.call("configuration.import", {"format": "yaml", "source": src, "rules": rules})
    # Linux PCs and servers (the Orbit Linux agent): template "Orbit Linux".
    linux_tpl = os.path.join(HERE, "orbit-linux-template.yaml")
    with open(linux_tpl, encoding="utf-8") as f:
        api.call("configuration.import", {"format": "yaml", "source": f.read(), "rules": rules})
    log("imported", os.path.basename(linux_tpl))
    # Sophos firewall template (FortiGate uses Zabbix's own "FortiGate by SNMP"); see README "Firewalls".
    sophos_tpl = os.path.join(HERE, "orbit-sophos-sfos-snmp.yaml")
    if os.path.exists(sophos_tpl):
        with open(sophos_tpl, encoding="utf-8") as f:
            api.call("configuration.import", {"format": "yaml", "source": f.read(), "rules": rules})
        log("imported", os.path.basename(sophos_tpl))
    names = ["Orbit Windows", "Orbit RDP Server", "Orbit Linux", "Linux by Zabbix agent active"]
    tpls = {t["host"]: t["templateid"] for t in api.call("template.get", {"output": ["host"], "filter": {"host": names}})}
    missing = [n for n in names if n not in tpls]
    if missing:
        raise RuntimeError(f"templates missing after import: {missing}")
    log("templates", tpls)

    # Auto-registration: eventsource 2; condition 24 = host metadata, operator 2 = contains.
    def ops(group, *templates, inventory=True):
        o = [{"operationtype": 2}, {"operationtype": 4, "opgroup": [{"groupid": group}]},
             {"operationtype": 6, "optemplate": [{"templateid": t} for t in templates]}]
        if inventory:
            o.append({"operationtype": 10, "opinventory": {"inventory_mode": 1}})
        return o

    pend = groups["Orbit/Pending"]
    actions = [
        ("Orbit - RDP servers", "orbit;rdp_server", ops(pend, tpls["Orbit Windows"], tpls["Orbit RDP Server"])),
        ("Orbit - servers", "orbit;server", ops(pend, tpls["Orbit Windows"])),
        ("Orbit - PCs", "orbit;pc", ops(pend, tpls["Orbit Windows"])),
        ("Orbit - VM itself", "orbit;orbit_vm", ops(groups["Orbit/Infrastructure"], tpls["Linux by Zabbix agent active"], inventory=False)),
    ]
    for name, meta, operations in actions:
        if api.call("action.get", {"output": ["actionid"], "filter": {"name": [name]}}):
            log("action exists:", name)
            continue
        api.call("action.create", {
            "name": name, "eventsource": 2, "status": 0,
            "filter": {"evaltype": 0, "conditions": [{"conditiontype": 24, "operator": 2, "value": meta}]},
            "operations": operations,
        })
        log("action created:", name)
    # Linux agents (orbit;linux;<pc|server>;key=...): their own action; the Windows actions above never take them.
    ensure_linux_actions(api.call, pend, log)

    # Read-write: the backend links the line checker template, sets its IP macro, adds switch and line hosts.
    rights = {
        "hostgroup_rights": [{"id": gid, "permission": 3} for gid in groups.values()],   # 3 = read-write
        "templategroup_rights": [{"id": g["groupid"], "permission": 2}                   # 2 = read
                                 for g in api.call("templategroup.get", {"output": ["groupid"]})],
    }
    ug = api.call("usergroup.get", {"output": ["usrgrpid"], "filter": {"name": ["Orbit API"]}})
    if ug:
        ugid = ug[0]["usrgrpid"]
        api.call("usergroup.update", dict(rights, usrgrpid=ugid))
    else:
        ugid = api.call("usergroup.create", dict(rights, name="Orbit API", gui_access=3))["usrgrpids"][0]
    role = api.call("role.get", {"output": ["roleid"], "filter": {"name": ["Admin role"]}})[0]["roleid"]
    api_pw = new_password()
    u = api.call("user.get", {"output": ["userid"], "filter": {"username": ["orbit-api"]}})
    user = {"passwd": api_pw, "roleid": role, "usrgrps": [{"usrgrpid": ugid}]}
    if u:
        uid = u[0]["userid"]
        api.call("user.update", dict(user, userid=uid))
    else:
        uid = api.call("user.create", dict(user, username="orbit-api", name="Orbit", surname="backend"))["userids"][0]
    for t in api.call("token.get", {"output": ["tokenid"], "filter": {"name": ["orbit-backend"], "userid": uid}}):
        api.call("token.delete", [t["tokenid"]])
    tid = api.call("token.create", {"name": "orbit-backend", "userid": uid, "status": 0,
                                    "description": "Orbit backend (ORBIT_ZABBIX_TOKEN)"})["tokenids"][0]
    token = api.call("token.generate", [tid])[0]["token"]
    log("user orbit-api and token orbit-backend ready")

    new_admin = admin_pw
    if admin_pw == "zabbix":   # last step: it ends the current session
        new_admin = new_password()
        api.call("user.update", {"userid": "1", "current_passwd": admin_pw, "passwd": new_admin})
        log("default Admin password replaced")
    print(json.dumps({"admin_password": new_admin, "api_password": api_pw, "api_token": token}))


if __name__ == "__main__":
    main()
