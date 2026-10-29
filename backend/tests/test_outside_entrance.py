"""The outside door for PCs on other networks (infra/caddy/Caddyfile; docs/setup/outside-door-safety.md).

Port 8444 (the door): without a client certificate Caddy passes only the `@enroll path ...` list; with one, only the
tunnel. Port 8445 (inside the VM, the tunnels' far end): the `@pc path ...` list, what the Orbit programs on a PC call.
These tests keep those lists and the backend in step: every route a PC calls without a user session gets through, and
no route that needs a dashboard session does (a new dashboard route under /api/agent/ would fail here). The VM and
host port lists must carry the door's ports too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from conftest import make_settings
from fastapi.testclient import TestClient

from app import agent_updates as au
from app import setup as st
from app.deps import session_user
from app.main import create_app

REPO = Path(__file__).resolve().parents[2]
CADDYFILE = REPO / "infra" / "caddy" / "Caddyfile"

# Routes that must answer through the outside entrance: Orbit Setup and everything a PC's Orbit programs call.
PC_ROUTES = ("/api/health", "/api/setup/info", "/api/setup/package", "/api/setup/enroll")
PC_PREFIX = "/api/agent/"

# Dashboard routes without a user session that must still stay office-only.
OFFICE_ONLY = (
    "/api/auth/login",
    "/api/setup/download-info",
    "/api/setup/Orbit-Setup.exe",
    "/api/agent-installer/download",
    "/api/agent-updates/releases",
    "/api/devices",
)


def _site_block(name: str, port: int = 8445) -> str:
    text = CADDYFILE.read_text(encoding="utf-8")
    m = re.search(r"^\{\$" + name + r"\}:" + str(port) + r" \{\n(.*?)^\}", text, re.S | re.M)
    assert m, f"the Caddyfile has no {port} site for {{${name}}}"
    return m.group(1)


def _matcher(name: str, matcher: str, port: int = 8445) -> list[str]:
    m = re.search(r"^\s*@" + matcher + r" path (.+)$", _site_block(name, port), re.M)
    assert m, f"no '@{matcher} path' line in the {port} site for {{${name}}}"
    return m.group(1).split()


DOOR_ENROLL = ["/api/health", "/api/setup/info", "/api/setup/package", "/api/setup/enroll", "/api/door/certificate"]


def _passes(path: str, patterns: list[str]) -> bool:
    """Caddy's path matcher: an exact path, or a prefix when the pattern ends with '*' (path parameters filled in)."""
    sample = re.sub(r"\{[^}]+\}", "x", path)
    return any(sample.startswith(p[:-1]) if p.endswith("*") else sample == p for p in patterns)


@dataclass
class _Route:
    path: str
    methods: set[str]
    dependant: Any


def _needs_user(route: _Route) -> bool:
    stack = [route.dependant]
    while stack:
        d = stack.pop()
        if d.call is session_user:
            return True
        stack.extend(d.dependencies)
    return False


def _api_routes(tmp_path: Path) -> list[_Route]:
    """Every API route with its full path. Newer FastAPI keeps included routers nested (their routes come from
    effective_route_contexts()); older versions list APIRoute objects directly. Both carry path, methods, dependant."""
    app = create_app(make_settings(tmp_path))
    out: list[_Route] = []
    for r in app.routes:
        items = r.effective_route_contexts() if hasattr(r, "effective_route_contexts") else [r]
        for x in items:
            if getattr(x, "dependant", None) is not None:
                out.append(_Route(x.path, set(x.methods or ()), x.dependant))
    return out


def test_every_pc_route_gets_through(tmp_path: Path) -> None:
    patterns = _matcher("ORBIT_SITE_NAME", "pc")
    routes = _api_routes(tmp_path)
    paths = {r.path for r in routes}
    for p in PC_ROUTES:
        assert p in paths, f"{p} is gone from the backend: update the Caddyfile's outside entrance"
        assert _passes(p, patterns), f"{p} is not passed by the outside entrance"
    agent = [r.path for r in routes if r.path.startswith(PC_PREFIX)]
    assert agent, "no /api/agent/ routes found"
    assert all(_passes(p, patterns) for p in agent)


def test_nothing_that_needs_a_signed_in_user_gets_through(tmp_path: Path) -> None:
    patterns = _matcher("ORBIT_SITE_NAME", "pc")
    leaked = sorted(
        f"{sorted(r.methods)} {r.path}" for r in _api_routes(tmp_path) if _passes(r.path, patterns) and _needs_user(r)
    )
    assert leaked == [], f"dashboard routes reachable from outside: {leaked}"


def test_office_only_routes_stay_inside() -> None:
    patterns = _matcher("ORBIT_SITE_NAME", "pc")
    for p in OFFICE_ONLY:
        assert not _passes(p, patterns), f"{p} must not be reachable from outside"
    assert not _passes("/", patterns) and not _passes("/index.html", patterns), (
        "the dashboard page must not be served outside"
    )
    block = _site_block("ORBIT_SITE_NAME")
    assert "respond " in block and "403" in block, "everything else must be refused"


def test_meshcentral_outside_only_for_its_agents() -> None:
    patterns = _matcher("MESH_SITE_NAME", "agent")
    assert sorted(patterns) == ["/agent.ashx", "/meshrelay.ashx"]
    block = _site_block("MESH_SITE_NAME")
    # The same fixed certificate as the office site, so the agents' certificate check keeps working.
    assert "import mesh_tls_{$MESH_TLS_MODE:internal}" in block
    assert "respond 404" in block
    # MeshCentral never answers on the door itself: only through a PC's tunnel (to 8445).
    assert "{$MESH_SITE_NAME}:8444" not in CADDYFILE.read_text(encoding="utf-8")


def test_the_door_without_a_certificate_answers_only_enrollment(tmp_path: Path) -> None:
    enroll = _matcher("ORBIT_SITE_NAME", "enroll", 8444)
    assert enroll == DOOR_ENROLL
    routes = _api_routes(tmp_path)
    by_path = {r.path: r for r in routes}
    for p in enroll:
        assert p in by_path, f"{p} is gone from the backend: update the Caddyfile's door"
        assert not _needs_user(by_path[p]), f"{p} needs a signed-in user: it must not be on the door"
    block = _site_block("ORBIT_SITE_NAME", 8444)
    # Client certificates from the door CA, checked in the handshake when given.
    assert re.search(
        r"client_auth \{\s*mode verify_if_given\s*trust_pool file /etc/caddy/door/door-ca\.crt\s*\}", block
    )
    # The tunnel only with a certificate; the guard's question only from this host; everything else 403.
    has_cert = r"expression \{http\.request\.tls\.client\.certificate_der_base64\} != \"\""
    assert re.search(r"@tunnel \{\s*path /api/door/tunnel\s*" + has_cert + r"\s*\}", block)
    assert re.search(r"@guard \{\s*path /api/door/guard\s*remote_ip 127\.0\.0\.1/32\s*\}", block)
    assert block.rstrip().endswith(
        'respond "Orbit: this address is only for the Orbit programs on office PCs." 403\n\t}'
    )
    # Only the tunnel gets the certificate's SHA-256; the others never pass a client's own value.
    assert block.count("request_header X-Orbit-Door-Cert {http.request.tls.client.fingerprint}") == 1
    assert block.count("request_header -X-Orbit-Door-Cert") == 2
    assert "/api/agent" not in block and "reverse_proxy meshcentral" not in block


def test_the_door_and_its_far_end_need_the_proxy_line() -> None:
    text = CADDYFILE.read_text(encoding="utf-8")
    for port in (8444, 8445):
        m = re.search(r"servers :" + str(port) + r" \{(.*?)\n\t\}", text, re.S)
        assert m, f"no servers :{port} block"
        assert re.search(r"proxy_protocol \{[^}]*fallback_policy require", m.group(1)), port
    assert re.search(r"log door_tls \{[^}]*/var/log/orbit-door/tls\.log", text, re.S)
    assert "include http.stdlib" in text


def test_the_port_reaches_the_vm() -> None:
    compose = (REPO / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    assert '- "8444:8444"' in compose
    assert '"8445' not in compose  # the tunnels' far end is never published
    common = (REPO / "infra" / "host" / "OrbitVM.Common.ps1").read_text(encoding="utf-8")
    # The VM's rule "outside" listens on 127.0.0.1 only; the door guard owns the public port.
    assert re.search(r"Main = \[ordered\]@\{[^}]*outside = 18444", common)
    assert re.search(r"Alt  = \[ordered\]@\{[^}]*outside = 19444", common)
    assert re.search(r"OrbitGuestPorts = \[ordered\]@\{[^}]*outside = 8444", common)
    assert re.search(r"OrbitLoopbackRules = @\('ssh', 'outside'\)", common)
    assert re.search(r"OrbitDoorPorts = @\{ Main = 8444; Alt = 9444 \}", common)
    host = (REPO / "infra" / "host" / "Setup-OrbitHost.ps1").read_text(encoding="utf-8")
    assert "Port = 8444" in host and "Outside = $true" in host
    assert "'Orbit - Zabbix agents on other networks (TCP 10051)'" in host  # only in the list of rules to remove
    assert "Port = 10051; Test = $false; Device = $false; Outside = $true" not in host


def test_caddy_marks_outside_requests_and_strips_the_mark_on_the_office_site() -> None:
    for port in (8444, 8445):
        outside = _site_block("ORBIT_SITE_NAME", port)
        assert re.search(r"^\s*request_header X-Orbit-Entrance outside$", outside, re.M), port
    assert re.search(r"^\s*request_header -X-Orbit-Door-Cert$", _site_block("ORBIT_SITE_NAME", 8445), re.M)
    text = CADDYFILE.read_text(encoding="utf-8")
    # The office dashboard's rules are one snippet (O143: the name site and the by-IP site have their own TLS).
    office = re.search(r"^\(orbit_dashboard\) \{\n(.*?)^\}", text, re.S | re.M)
    assert office and re.search(r"^\s*request_header -X-Orbit-Entrance$", office.group(1), re.M)
    assert re.search(r"^\s*request_header -X-Orbit-Door-Cert$", office.group(1), re.M)
    # Both office sites use it, so neither can pass the outside mark on.
    for site in (r"\{\$ORBIT_SITE_NAME\}", r"\{\$ORBIT_HOST_IPS\}"):
        block = re.search(r"^" + site + r" \{\n(.*?)^\}", text, re.S | re.M)
        assert block and re.search(r"^\s*import orbit_dashboard$", block.group(1), re.M), site


OUTSIDE = {"X-Orbit-Entrance": "outside"}
AGENT = {"Authorization": "Orbit-Agent " + "ab" * 16}


def test_an_outside_flood_does_not_block_office_pcs(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    with TestClient(app, base_url="http://testserver") as c:
        lim = app.state.agent_limiter
        for _ in range(au.GLOBAL_LIMIT[0]):  # the outside global bucket is used up
            lim.hit("outside|global", *au.GLOBAL_LIMIT)
        q = "/api/agent/update-check?device_key=PC-1&version=0.2.6"
        assert c.get(q, headers={**AGENT, **OUTSIDE}).status_code == 429
        office = c.get(q, headers=AGENT)
        assert office.status_code == 200, office.text
        assert office.json()["reason"] == "unknown_device"


def test_outside_setup_calls_have_their_own_budget(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    with TestClient(app, base_url="http://testserver") as c:
        lim = st.limiter_for(app.state)
        for _ in range(st.ALL_CALLS[0]):
            lim.hit("outside|setup:all", *st.ALL_CALLS)
        assert c.get("/api/setup/info?code=K7P4QXM2", headers=OUTSIDE).status_code == 429
        office = c.get("/api/setup/info?code=K7P4QXM2")
        assert office.status_code != 429, office.text  # a wrong code is refused, but not rate-limited


def test_only_the_word_outside_counts_as_outside(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    with TestClient(app, base_url="http://testserver") as c:
        lim = app.state.agent_limiter
        for _ in range(au.GLOBAL_LIMIT[0]):
            lim.hit("global", *au.GLOBAL_LIMIT)  # the office global bucket is used up
        q = "/api/agent/update-check?device_key=PC-1&version=0.2.6"
        for value in ("office", "", "outside-ish", "1"):
            assert c.get(q, headers={**AGENT, "X-Orbit-Entrance": value}).status_code == 429, value
        assert c.get(q, headers={**AGENT, "X-Orbit-Entrance": " Outside "}).status_code == 200


def test_the_door_site_has_slowloris_timeouts() -> None:
    """L9: the door's server block (port 8444) closes slow clients: header 10 s, body 30 s, idle 2 min."""
    text = CADDYFILE.read_text(encoding="utf-8")
    m = re.search(r"servers :8444 \{(.*?)\n\t\}\n", text, re.S)
    assert m, "the Caddyfile has no `servers :8444` block"
    block = m.group(1)
    assert re.search(r"timeouts \{[^}]*read_header 10s[^}]*read_body 30s[^}]*idle 2m[^}]*\}", block, re.S)
