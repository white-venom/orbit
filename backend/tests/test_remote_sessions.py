"""Remote, one user's session on a server or shared PC (queue item T4): the desktop of a chosen Windows session through
MeshCentral (tsid in the guest link, read by Orbit's add-on for MeshCentral's guest page), the "Shadow this session"
fallback (mstsc /shadow), consent per target (a server's console never prompts; users' sessions have their own
setting), rights, guard rails and audit."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from conftest import STAFF_PASSWORD, branch_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import remote as remote_mod
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.mesh import DisabledMesh, FakeMesh, MeshNodeInfo
from app.mesh.sync import sync_nodes
from app.models import AppSetting, AuditLog, Device, RdpSession
from app.remote import SESSION_PICKER_MARK, consent_for, session_picker_ready, session_url, shadow_host
from app.timeutil import utcnow

REPO = Path(__file__).resolve().parents[2]
SERVER = "HO-SR-RDP01"


def dev(c: TestClient, hostname: str) -> Device:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname, Device.state != "retired"))
        assert d is not None, hostname
        db.expunge(d)
        return d


def audit(c: TestClient, action: str) -> list[dict[str, Any]]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
        return [{"username": r.username, "target_id": r.target_id, **r.detail} for r in rows]


def step_up(c: TestClient, password: str) -> None:
    assert c.post("/api/auth/step-up", json={"password": password}).status_code == 200


def use_mesh(c: TestClient) -> FakeMesh:
    mesh = FakeMesh()
    c.app.state.mesh = mesh  # type: ignore[attr-defined]
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        for d in db.scalars(select(Device).where(Device.mesh_node_id.is_not(None))):
            node = str(d.mesh_node_id)
            mesh.nodes[node] = MeshNodeInfo(node_id=node, name=d.hostname, online=True)
        sync_nodes(db, mesh)
    return mesh


def sessions_on(c: TestClient, hostname: str) -> int:
    """The server's open sessions replaced by known ones: 1 = the console user, 3 = an active Remote Desktop user,
    4 = a disconnected one. Returns the server's id."""
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname, Device.state != "retired"))
        assert d is not None
        now = utcnow()
        for r in db.scalars(select(RdpSession).where(RdpSession.server_id == d.id, RdpSession.ended_at.is_(None))):
            r.ended_at = now
        db.add_all(
            [
                RdpSession(server_id=d.id, session_id=1, username="admin", state="active", logon_at=now),
                RdpSession(
                    server_id=d.id,
                    session_id=3,
                    username="pankaj",
                    state="active",
                    client_name="BR1-R1-PC01",
                    client_ip="192.168.5.68",
                    logon_at=now - timedelta(hours=2),
                ),
                RdpSession(server_id=d.id, session_id=4, username="ravi", state="disconnected", logon_at=now),
                # An ended session with the same id as a live one: never chosen.
                RdpSession(
                    server_id=d.id,
                    session_id=5,
                    username="old",
                    state="active",
                    logon_at=now - timedelta(days=1),
                    ended_at=now - timedelta(hours=1),
                ),
            ]
        )
        db.commit()
        return d.id


# ---- helpers -------------------------------------------------------------------------------------------------------


def test_session_url_keeps_meshcentral_link() -> None:
    assert (
        session_url("https://mesh.orbit:8443/sharing?c=ab@$cd", 3) == "https://mesh.orbit:8443/sharing?c=ab@$cd&tsid=3"
    )
    assert session_url("https://mesh.orbit/sharing", 0) == "https://mesh.orbit/sharing?tsid=0"
    assert session_url("https://m/sharing?c=x#top", 12) == "https://m/sharing?c=x&tsid=12#top"


def test_shadow_host_is_one_line() -> None:
    d = Device(hostname="SRV1", rdp_address="rdp.example:3390\r\nfull address:s:evil", primary_ip="10.0.0.5")
    assert shadow_host(d) == "rdp.example:3390"
    assert shadow_host(Device(hostname="SRV1", primary_ip="10.0.0.5")) == "10.0.0.5"
    assert shadow_host(Device(hostname="SRV1")) == "SRV1"


@respx.mock
def test_session_picker_ready_checks_meshcentral_once_in_a_while(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote_mod, "_PICKER_CACHE", {})
    clock = [1000.0]
    monkeypatch.setattr(remote_mod.time, "monotonic", lambda: clock[0])
    route = respx.get("http://mc:4430/scripts/custom.js").mock(return_value=httpx.Response(404))
    assert session_picker_ready(DisabledMesh(), "http://mc:4430/") is False
    clock[0] += 10  # a miss is checked again after 30 s
    assert session_picker_ready(DisabledMesh(), "http://mc:4430") is False and route.call_count == 1
    clock[0] += 30
    route.mock(return_value=httpx.Response(200, text=f"/* {SESSION_PICKER_MARK} */"))
    assert session_picker_ready(DisabledMesh(), "http://mc:4430") is True and route.call_count == 2
    clock[0] += 300  # a hit holds for 10 minutes
    assert session_picker_ready(DisabledMesh(), "http://mc:4430") is True and route.call_count == 2
    # MeshCentral's own custom.js (no marker) or no answer: not ready.
    monkeypatch.setattr(remote_mod, "_PICKER_CACHE", {})
    route.mock(return_value=httpx.Response(200, text="// MeshCentral"))
    assert session_picker_ready(DisabledMesh(), "http://mc:4430") is False
    monkeypatch.setattr(remote_mod, "_PICKER_CACHE", {})
    route.mock(side_effect=httpx.ConnectError("refused"))
    assert session_picker_ready(DisabledMesh(), "http://mc:4430") is False
    assert session_picker_ready(DisabledMesh(), "") is False
    assert session_picker_ready(FakeMesh(), "") is True  # demo mode and tests


def test_the_addon_ships_with_meshcentral() -> None:
    """The marker the backend looks for is in the add-on, and MeshCentral's container gets the folder."""
    addon = (REPO / "infra" / "meshcentral" / "web" / "public" / "scripts" / "custom.js").read_text(encoding="utf-8")
    assert SESSION_PICKER_MARK in addon and "tsid" in addon and "connectDesktop" in addon
    compose = (REPO / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./meshcentral/web:/opt/meshcentral/meshcentral-web:ro" in compose


# ---- consent ---------------------------------------------------------------------------------------------------------


def test_consent_users_sessions_setting_and_no_prompt_on_server_consoles(admin: TestClient) -> None:
    got = admin.get("/api/remote/settings").json()["consent"]
    assert got["rdp_session"] == "notify" and got["rdp_server"] == "none" and got["shared_pc"] == "notify"
    step_up(admin, DEV_ADMIN_PASSWORD)
    for t in ("server", "rdp_server"):
        r = admin.patch("/api/remote/settings", json={"consent": {t: "prompt"}})
        assert r.status_code == 422 and "nobody sits at their console" in r.text
    r = admin.patch("/api/remote/settings", json={"consent": {"rdp_session": "prompt", "shared_pc": "prompt"}})
    assert r.status_code == 200
    assert r.json()["consent"]["rdp_session"] == "prompt" and r.json()["consent"]["shared_pc"] == "prompt"
    assert audit(admin, "remote.settings")[-1]["consent"]["rdp_session"] == {"from": "notify", "to": "prompt"}

    # "Ask first" stored for RDP servers before this change acts as "notify" and shows so.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(AppSetting, "remote.consent")
        assert row is not None
        row.value = {**row.value, "rdp_server": "prompt"}
        db.commit()
    assert admin.get("/api/remote/settings").json()["consent"]["rdp_server"] == "notify"
    use_mesh(admin)
    server_id = sessions_on(admin, SERVER)
    console = admin.post(f"/api/devices/{server_id}/remote", json={"kinds": ["desktop"]}).json()
    assert console["consent"] == "notify" and console["session"] is None
    # A chosen user's session uses the users' sessions setting (that user is asked in their own session).
    chosen = admin.post(f"/api/devices/{server_id}/remote", json={"kinds": ["desktop"], "session_id": 3}).json()
    assert chosen["consent"] == "prompt"
    # A shared PC's console keeps its own setting: someone may sit at the desk.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert consent_for(db, "shared_pc") == "prompt" and consent_for(db, "rdp_server") == "notify"


# ---- the desktop of one user's session ----------------------------------------------------------------------------


def test_admin_opens_one_users_session(admin: TestClient) -> None:
    mesh = use_mesh(admin)
    server_id = sessions_on(admin, SERVER)
    r = admin.post(f"/api/devices/{server_id}/remote", json={"kinds": ["desktop"], "session_id": 3})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)

    r = admin.post(f"/api/devices/{server_id}/remote", json={"kinds": ["desktop"], "session_id": 3})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["url"].startswith("https://mesh.orbit:8443/sharing?c=demo-") and body["url"].endswith("&tsid=3")
    assert body["session"] == {"session_id": 3, "username": "pankaj", "client_name": "BR1-R1-PC01", "state": "active"}
    assert body["consent"] == "notify" and body["kinds"] == ["desktop"]
    call = mesh.calls_of("share_link")[-1]
    assert call.args["kinds"] == ["desktop"] and call.args["consent"] == "notify"
    entry = audit(admin, "remote.session")[-1]
    assert entry["result"] == "ok"
    assert entry["session"] == {"id": 3, "user": "pankaj", "client": "BR1-R1-PC01", "state": "active"}
    assert body["url"] not in str(entry)

    # View only works for a session too; the console stays the default (no tsid).
    r = admin.post(f"/api/devices/{server_id}/remote", json={"kinds": ["desktop"], "view_only": True, "session_id": 1})
    assert r.status_code == 200 and r.json()["url"].endswith("&tsid=1") and r.json()["view_only"] is True
    r = admin.post(f"/api/devices/{server_id}/remote", json={"kinds": ["desktop"]})
    assert r.status_code == 200 and "tsid=" not in r.json()["url"] and r.json()["session"] is None


def test_session_refusals(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    mesh = use_mesh(admin)
    server_id = sessions_on(admin, SERVER)
    step_up(admin, DEV_ADMIN_PASSWORD)
    url = f"/api/devices/{server_id}/remote"
    # The desktop alone, a real session id.
    for bad in (
        {"kinds": ["terminal"], "session_id": 3},
        {"kinds": ["desktop", "files"], "session_id": 3},
        {"kinds": ["desktop"], "session_id": -1},
        {"kinds": ["desktop"], "session_id": 70000},
    ):
        assert admin.post(url, json=bad).status_code == 422, bad
    calls = len(mesh.calls_of("share_link"))

    r = admin.post(url, json={"kinds": ["desktop"], "session_id": 9})
    assert r.status_code == 409 and r.json()["code"] == "session_gone"
    r = admin.post(url, json={"kinds": ["desktop"], "session_id": 5})  # ended
    assert r.status_code == 409 and r.json()["code"] == "session_gone"
    r = admin.post(url, json={"kinds": ["desktop"], "session_id": 4})
    assert r.status_code == 409 and r.json()["code"] == "session_disconnected" and "ravi" in r.json()["detail"]
    reasons = [e["reason"] for e in audit(admin, "remote.session") if e["result"] == "refused"]
    assert reasons[-3:] == ["session_gone", "session_gone", "session_disconnected"]

    # MeshCentral without Orbit's add-on: refused before any link is made, with the way out.
    monkeypatch.setattr("app.routers.remote.session_picker_ready", lambda mesh, url: False)
    r = admin.post(url, json={"kinds": ["desktop"], "session_id": 3})
    assert r.status_code == 409 and r.json()["code"] == "session_view_unavailable"
    assert "Shadow this session" in r.json()["detail"]
    assert audit(admin, "remote.session")[-1]["reason"] == "session_view_unavailable"
    assert len(mesh.calls_of("share_link")) == calls
    # The console still works then.
    assert admin.post(url, json={"kinds": ["desktop"]}).status_code == 200

    # A Linux machine has no Windows sessions.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, server_id)
        assert d is not None
        d.os = {"name": "Ubuntu 24.04.1 LTS", "family": "linux"}
        db.commit()
    r = admin.post(url, json={"kinds": ["desktop"], "session_id": 3})
    assert r.status_code == 409 and r.json()["code"] == "windows_only"


def test_rights_for_a_users_session(admin: TestClient) -> None:
    use_mesh(admin)
    server_id = sessions_on(admin, SERVER)
    everywhere = {"all": True, "branch_ids": [], "room_ids": []}
    viewer = staff_client(admin, "sessviewer", ["devices.view", "remote.view"], everywhere)
    step_up(viewer, STAFF_PASSWORD)
    ok = viewer.post(
        f"/api/devices/{server_id}/remote", json={"kinds": ["desktop"], "view_only": True, "session_id": 3}
    )
    assert ok.status_code == 200 and ok.json()["view_only"] is True
    r = viewer.post(f"/api/devices/{server_id}/remote", json={"kinds": ["desktop"], "session_id": 3})
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: remote.control"

    # A head office server that only serves the staff member's branch: view only, never controlled.
    br1 = staff_client(
        admin, "sessbr1", ["devices.view", "remote.control"], {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    )
    step_up(br1, STAFF_PASSWORD)
    r = br1.post(f"/api/devices/{server_id}/remote", json={"kinds": ["desktop"], "session_id": 3})
    assert r.status_code in (403, 404)


# ---- Shadow this session (mstsc /shadow) ----------------------------------------------------------------------------


def test_shadow_gives_the_parts_of_the_command_and_is_audited(admin: TestClient) -> None:
    server_id = sessions_on(admin, SERVER)
    url = f"/api/devices/{server_id}/remote/shadow"
    r = admin.post(url, json={"session_id": 3})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(url, json={"session_id": 3})
    assert r.status_code == 200, r.text
    server = dev(admin, SERVER)
    assert r.json() == {
        "host": server.rdp_address or server.primary_ip or server.hostname,
        "session_id": 3,
        "username": "pankaj",
        "client_name": "BR1-R1-PC01",
        "control_allowed": True,
    }
    entry = audit(admin, "remote.shadow")[-1]
    assert entry["result"] == "ok" and entry["session"]["user"] == "pankaj" and entry["control_allowed"] is True

    assert admin.post(url, json={"session_id": 4}).json()["code"] == "session_disconnected"
    assert admin.post(url, json={"session_id": 9}).json()["code"] == "session_gone"
    assert admin.post(url, json={"session_id": -2}).status_code == 422
    # Shadowing doesn't need MeshCentral.
    admin.app.state.mesh = DisabledMesh()  # type: ignore[attr-defined]
    assert admin.post(url, json={"session_id": 1}).status_code == 200

    everywhere = {"all": True, "branch_ids": [], "room_ids": []}
    viewer = staff_client(admin, "shadowviewer", ["devices.view", "remote.view"], everywhere)
    step_up(viewer, STAFF_PASSWORD)
    got = viewer.post(url, json={"session_id": 3})
    assert got.status_code == 200 and got.json()["control_allowed"] is False
    nobody = staff_client(admin, "shadownobody", ["devices.view"], everywhere)
    step_up(nobody, STAFF_PASSWORD)
    r = nobody.post(url, json={"session_id": 3})
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: remote.view"
    assert audit(admin, "remote.shadow")[-1]["reason"] == "missing_permission:remote.view"


def test_shadow_needs_a_login(client: TestClient) -> None:
    assert client.post("/api/devices/1/remote/shadow", json={"session_id": 1}).status_code == 401
