"""Test-only MeshCentral stand-in: a WebSocket server on 127.0.0.1 that checks Orbit's login cookie like MeshCentral
1.2.6 (webserver.js PerformWSSessionAuth) and answers with the message shapes MeshCentral sends (meshuser.js,
agents/meshcore.js). Used by tests/test_mesh_client.py; never used in production.

What it copies from MeshCentral:
- login: ?auth=<cookie>; a bad cookie, unknown user or expired cookie -> {"action": "close", "cause": "noauth"}; else
  "serverinfo", then "userinfo".
- "meshes" answers with `tag` only (no responseid); "nodes" with {nodes: {<meshid>: [node, ...]}}.
- createDeviceShareLink: the request echoed with url / publicid / result "OK" / expire in ms; an unknown node gets
  {"action": "deviceShares", "result": "Invalid node id"} (MeshCentral uses that action name there).
- removeDeviceShare: first {removed: <share> | null}, then {result: "OK" | "Invalid device share identifier."}.
- runcommands with reply: the agent's output comes as {"action": "msg", "type": "runcommands", "result": <text>};
  a PC that is off gets {"action": "runcommands", "result": "Agent not connected"}.
- poweraction: {"result": "ok"} per node; wakedevices (one node): "Used N device(s) to send wake packets", etc.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

from websockets.sync.server import ServerConnection, serve

from app.mesh.client import read_login_cookie

ORBIT_GROUP = "mesh//AAAAORBIT"
OTHER_GROUP = "mesh//BBBBOTHER"
PC1, PC2, SERVER1, OTHER_PC = "node//PC1xxxx", "node//PC2xxxx", "node//SRV1xxx", "node//OTHERxx"

# The agent's side of runcommands: (script text, shell) -> (output, exit code).
Agent = Callable[[str, str], tuple[str, int]]

_QUIET = logging.getLogger("tests.mesh_fake_server")
_QUIET.setLevel(logging.CRITICAL)


def _default_agent(script: str, shell: str) -> tuple[str, int]:
    first = next((ln.strip() for ln in script.splitlines() if ln.strip()), "")
    code = 3 if "exit 3" in script else 0
    return f"ran ({shell}): {first}\r\n", code


class FakeMeshCentral:
    def __init__(self, key: bytes, users: tuple[str, ...] = ("user//orbitadmin",)) -> None:
        self.key = key
        self.users = set(users)
        self.meshes: list[dict[str, Any]] = [
            {"_id": ORBIT_GROUP, "name": "Orbit", "mtype": 2},
            {"_id": OTHER_GROUP, "name": "Lab", "mtype": 2},
        ]
        now_ms = int(time.time() * 1000)
        self.nodes: dict[str, list[dict[str, Any]]] = {
            ORBIT_GROUP: [
                {
                    "_id": PC1,
                    "name": "HO-R1-PC01",
                    "conn": 1,
                    "pwr": 1,
                    "agct": now_ms - 60_000,
                    "ip": "10.0.2.2",
                    "osdesc": "Windows 10 Pro",
                    "agent": {"id": 4},
                },
                {"_id": PC2, "name": "HO-R1-PC02", "conn": 0, "agent": {"id": 4}},
                {"_id": SERVER1, "name": "HO-SR-RDP01", "conn": 1 | 8, "agct": now_ms, "agent": {"id": 4}},
            ],
            OTHER_GROUP: [{"_id": OTHER_PC, "name": "LAB-PC", "conn": 1, "agent": {"id": 4}}],
        }
        self.shares: dict[str, dict[str, Any]] = {}
        self.received: list[dict[str, Any]] = []
        self.cookies: list[str] = []
        self.silent: set[str] = set()  # actions that get no answer at all
        self.agent: Agent = _default_agent
        self.scripts: list[tuple[str, str]] = []  # what the fake agent ran: (script, shell)
        self.wake_result: dict[str, str] = {}
        # A quiet logger: the websockets server logs each request line (with Orbit's login cookie) at debug level,
        # which would make test_the_login_cookie_is_never_logged see the test server's log, not Orbit's.
        self._server = serve(self._handle, "127.0.0.1", 0, compression=None, logger=_QUIET)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    # -- lifecycle

    def __enter__(self) -> FakeMeshCentral:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._thread.join(timeout=5)

    @property
    def url(self) -> str:
        port = self._server.socket.getsockname()[1]
        return f"http://127.0.0.1:{port}"

    def all_nodes(self) -> dict[str, dict[str, Any]]:
        return {n["_id"]: n for docs in self.nodes.values() for n in docs}

    # -- login (webserver.js PerformWSSessionAuth, cookie of format {u, a: 3})

    def _login(self, cookie: str) -> str | None:
        try:
            c = read_login_cookie(self.key, cookie)
        except ValueError:
            return None
        if not isinstance(c.get("time"), int | float):
            return None
        dtime = time.time() - c["time"]
        expire = c.get("expire")
        limit = expire * 60 if isinstance(expire, int | float) and expire != 0 else 60 * 60
        if dtime > limit or dtime < -30:
            return None
        if c.get("a") == 3 and c.get("u") in self.users:
            return str(c["u"])
        return None

    def _handle(self, ws: ServerConnection) -> None:
        path = ws.request.path if ws.request is not None else ""
        cookie = parse_qs(urlsplit(path).query).get("auth", [""])[0]
        self.cookies.append(cookie)
        user = self._login(cookie)
        if user is None:
            ws.send(json.dumps({"action": "close", "cause": "noauth", "msg": "noauth"}))
            ws.close()
            return
        ws.send(json.dumps({"action": "serverinfo", "serverinfo": {"domain": "", "name": "mesh.orbit"}}))
        ws.send(json.dumps({"action": "userinfo", "userinfo": {"_id": user, "siteadmin": 4294967295}}))
        for raw in ws:
            msg = json.loads(raw)
            self.received.append(msg)
            if msg.get("action") in self.silent:
                continue
            for reply in self._answer(msg):
                ws.send(json.dumps(reply))

    # -- answers (meshuser.js)

    def _answer(self, m: dict[str, Any]) -> list[dict[str, Any]]:
        action, rid = m.get("action"), m.get("responseid")
        nodes = self.all_nodes()
        if action == "meshes":
            return [{"action": "meshes", "meshes": self.meshes, "tag": m.get("tag")}]
        if action == "nodes":
            return [{"action": "nodes", "responseid": rid, "nodes": self.nodes, "tag": m.get("tag")}]
        if action == "createDeviceShareLink":
            if m.get("nodeid") not in nodes:
                return [{"action": "deviceShares", "responseid": rid, "result": "Invalid node id"}]
            if not isinstance(m.get("expire"), int) or not 1 <= int(m.get("p", 0)) <= 31:
                return [{"action": "createDeviceShareLink", "responseid": rid, "result": "Invalid expire time"}]
            publicid = secrets.token_urlsafe(9).replace("-", "@").replace("_", "A")
            expire_ms = int(time.time() * 1000) + 60_000 * m["expire"]
            self.shares[publicid] = {"publicid": publicid, "guestName": m.get("guestname"), "nodeid": m["nodeid"]}
            return [
                {
                    **m,
                    "url": f"https://mesh.orbit:443/sharing?c=INVITE{publicid}",
                    "publicid": publicid,
                    "start": int(time.time() * 1000),
                    "expire": expire_ms,
                    "result": "OK",
                }
            ]
        if action == "removeDeviceShare":
            if m.get("nodeid") not in nodes:
                return [{"action": "deviceShares", "responseid": rid, "result": "Invalid node id"}]
            removed = self.shares.pop(str(m.get("publicid")), None)
            first = {
                "action": "removeDeviceShare",
                "responseid": rid,
                "nodeid": m["nodeid"],
                "publicid": m.get("publicid"),
            }
            second = {"action": "removeDeviceShare", "responseid": rid}
            return [
                first | {"removed": removed},
                second | {"result": "OK" if removed else "Invalid device share identifier."},
            ]
        if action == "runcommands":
            return self._run(m, nodes)
        if action == "poweraction":
            return [{"action": "poweraction", "responseid": rid, "result": "ok"} for _ in m.get("nodeids", [])]
        if action == "wakedevices":
            node = (m.get("nodeids") or [""])[0]
            if node not in nodes:
                return [{"action": "wakedevices", "responseid": rid, "result": "Invalid nodeid"}]
            result = self.wake_result.get(node, "Used 2 device(s) to send wake packets")
            return [{"action": "wakedevices", "responseid": rid, "result": result}]
        return []

    def _run(self, m: dict[str, Any], nodes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        rid = m.get("responseid")
        node = (m.get("nodeids") or [""])[0]
        if node not in nodes:
            return [{"action": "runcommands", "responseid": rid, "result": "Invalid nodeid"}]
        if not (nodes[node].get("conn", 0) & 1):
            return [{"action": "runcommands", "responseid": rid, "result": "Agent not connected"}]
        cmds = str(m.get("cmds") or "")
        if m.get("type") == 3:  # the Linux shell: the bash launcher (app/mesh/client.py build_sh_launcher)
            payload = re.search(r"printf '%s' '([A-Za-z0-9+/=]*)'\|base64 -d", cmds)
            marker = re.search(r"echo '(ORBIT-EXIT-[0-9a-f]+=)'\"\$c\"", cmds)
            shell = "bash"
        else:
            payload = re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", cmds)
            marker = re.search(r"WriteLine\('(ORBIT-EXIT-[0-9a-f]+=)'\+\$c\)", cmds)
            shell = "cmd" if "cmd.exe" in cmds else "powershell"
        if payload is None or marker is None:
            return [{"action": "msg", "type": "runcommands", "result": "garbled", "responseid": rid, "nodeid": node}]
        script = base64.b64decode(payload.group(1)).decode("utf-8-sig")
        self.scripts.append((script, shell))
        output, code = self.agent(script, shell)
        noise = [
            {"action": "event", "event": {"action": "runcommands", "nodeid": node}},
            # Another session's command output reaches every session with rights on the device: ignored by id.
            {"action": "msg", "type": "runcommands", "result": "someone else's", "responseid": "other", "nodeid": node},
        ]
        text = f"{output}\r\n{marker.group(1)}{code}\r\n"
        return [*noise, {"action": "msg", "type": "runcommands", "result": text, "responseid": rid, "nodeid": node}]
