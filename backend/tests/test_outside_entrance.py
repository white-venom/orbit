"""The outside entrance for PCs on other networks (infra/caddy/Caddyfile, port 8444; docs/setup/outside-networks.md).

Caddy passes on only the paths in the 8444 site's `@pc path ...` matcher. These tests keep that list and the backend
in step: every route a PC calls without a user session gets through, and no route that needs a dashboard session
does (a new dashboard route under /api/agent/ would fail here). The VM and host port lists must carry the port too.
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


def _site_block(name: str) -> str:
    text = CADDYFILE.read_text(encoding="utf-8")
    m = re.search(r"^\{\$" + name + r"\}:8444 \{\n(.*?)^\}", text, re.S | re.M)
    assert m, f"the Caddyfile has no 8444 site for {{${name}}}"
    return m.group(1)


def _matcher(name: str, matcher: str) -> list[str]:
    m = re.search(r"^\s*@" + matcher + r" path (.+)$", _site_block(name), re.M)
    assert m, f"no '@{matcher} path' line in the 8444 site for {{${name}}}"
    return m.group(1).split()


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


def test_the_port_reaches_the_vm() -> None:
    compose = (REPO / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    assert '- "8444:8444"' in compose
    common = (REPO / "infra" / "host" / "OrbitVM.Common.ps1").read_text(encoding="utf-8")
    assert re.search(r"Main = \[ordered\]@\{[^}]*outside = 8444", common)
    assert re.search(r"Alt  = \[ordered\]@\{[^}]*outside = 9444", common)
    assert re.search(r"OrbitGuestPorts = \[ordered\]@\{[^}]*outside = 8444", common)
    host = (REPO / "infra" / "host" / "Setup-OrbitHost.ps1").read_text(encoding="utf-8")
    assert "Port = 8444" in host and "Outside = $true" in host


def test_caddy_marks_outside_requests_and_strips_the_mark_on_the_office_site() -> None:
    outside = _site_block("ORBIT_SITE_NAME")
    assert re.search(r"^\s*request_header X-Orbit-Entrance outside$", outside, re.M)
    text = CADDYFILE.read_text(encoding="utf-8")
    office = re.search(r"^\{\$ORBIT_SITE_NAME\}, \{\$ORBIT_HOST_IPS\} \{\n(.*?)^\}", text, re.S | re.M)
    assert office and re.search(r"^\s*request_header -X-Orbit-Entrance$", office.group(1), re.M)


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
