"""Remote, one user's session on a server or shared PC (queue item T4): the desktop asks for a chosen Windows session
(tsid in the guest link, read by Orbit's add-on for MeshCentral's guest page), checked against live data; consent on
multi-user machines is never silent; MeshCentral's single desktop stream per device (join or refuse); the tested
MeshCentral version; "Shadow this session" (mstsc /shadow, built and audited here); rights, guard rails and audit."""

from __future__ import annotations

import base64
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
from app.models import AppSetting, AuditLog, Device
from app.providers.base import LiveUser, LiveUsers
from app.remote import (
    SESSION_PICKER_MARK,
    SessionViewStatus,
    check_session,
    consent_for,
    desktop_stream,
    is_console,
    multi_user,
    session_url,
    session_view_status,
    shadow_command,
    shadow_host,
    tagged_guest_name,
)
from app.timeutil import utcnow

REPO = Path(__file__).resolve().parents[2]
SERVER = "HO-SR-RDP01"  # an RDP server that serves branch BR1 in the demo data
EVERYWHERE = {"all": True, "branch_ids": [], "room_ids": []}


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


def users_now(age: timedelta = timedelta(0)) -> LiveUsers:
    """1 = the console user, 3 = an active Remote Desktop user, 4 = a disconnected one, 6 = a Remote Desktop user
    whose client sent no name."""
    return LiveUsers(
        collected_at=utcnow() - age,
        users=[
            LiveUser(session_id=1, username="admin", state="active", station="Console"),
            LiveUser(
                session_id=3,
                username="pankaj",
                state="active",
                station="RDP-Tcp#3",
                client_name="BR1-R1-PC01",
                client_ip="192.168.5.68",
            ),
            LiveUser(session_id=4, username="ravi", state="disconnected"),
            LiveUser(session_id=6, username="kiosk", state="idle", station="RDP-Tcp#6"),
        ],
    )


def live_on(c: TestClient, monkeypatch: pytest.MonkeyPatch, hostname: str, lu: LiveUsers | None) -> int:
    """The provider reports `lu` for this machine (None = no fresh data); other machines as before."""
    target = dev(c, hostname).id
    provider = c.app.state.provider  # type: ignore[attr-defined]
    original = type(provider).users.__get__(provider)

    def users(devices: list[Device]) -> dict[int, LiveUsers]:
        out = original([d for d in devices if d.id != target])
        if lu is not None and any(d.id == target for d in devices):
            out[target] = lu
        return out

    monkeypatch.setattr(provider, "users", users)
    return target


def viewer_key(guest: str, user: str = "user//orbitadmin") -> str:
    return f"{user}/guest:{base64.b64encode(guest.encode()).decode()}"


# ---- helpers -------------------------------------------------------------------------------------------------------


def test_session_url_keeps_meshcentral_link() -> None:
    assert (
        session_url("https://mesh.orbit:8443/sharing?c=ab@$cd", 3) == "https://mesh.orbit:8443/sharing?c=ab@$cd&tsid=3"
    )
    assert session_url("https://mesh.orbit/sharing", 0) == "https://mesh.orbit/sharing?tsid=0"
    assert session_url("https://m/sharing?c=x#top", 12) == "https://m/sharing?c=x&tsid=12#top"
    assert session_url("https://m/sharing?c=x", "console") == "https://m/sharing?c=x&orbit=console"


def test_shadow_host_and_command() -> None:
    d = Device(hostname="SRV1", rdp_address="rdp.example:3390\r\nfull address:s:evil", primary_ip="10.0.0.5")
    assert shadow_host(d) == "rdp.example:3390"
    assert shadow_host(Device(hostname="SRV1", primary_ip="10.0.0.5")) == "10.0.0.5"
    assert shadow_host(Device(hostname="SRV1")) == "SRV1"
    assert shadow_command("10.0.0.5", 3, control=False, no_prompt=False) == "mstsc /v:10.0.0.5 /shadow:3"
    assert shadow_command("rdp01:3390", 3, control=True, no_prompt=True) == (
        "mstsc /v:rdp01:3390 /shadow:3 /control /noConsentPrompt"
    )
    assert shadow_command("srv & del x", 2, control=False, no_prompt=False) == "mstsc /v:srvdelx /shadow:2"


def test_console_and_multi_user_rules() -> None:
    lu = users_now()
    assert [u.session_id for u in lu.users if is_console(u)] == [1]
    # Without a station (older data): session 1 without a client is the console; anything else is a user.
    assert is_console(LiveUser(session_id=1, username="a", state="active"))
    assert not is_console(LiveUser(session_id=1, username="a", state="active", client_name="PC9"))
    assert not is_console(LiveUser(session_id=2, username="a", state="active"))
    assert not is_console(LiveUser(session_id=1, username="a", state="active", station="RDP-Tcp#0"))
    pc = Device(hostname="PC1", type="pc", os={"name": "Windows 11 Pro"})
    assert multi_user(Device(hostname="R", type="rdp_server"), None)
    assert multi_user(Device(hostname="S", type="shared_pc"), None)
    assert multi_user(
        Device(hostname="W", type="server", os={"name": "Windows Server 2022"}), None
    )  # any Windows server
    assert not multi_user(Device(hostname="U", type="server", os={"name": "Ubuntu 24.04", "family": "linux"}), None)
    assert not multi_user(pc, None)
    assert not multi_user(pc, LiveUsers(users=[lu.users[0]]))  # only the person at the desk
    assert not multi_user(pc, LiveUsers(users=[lu.users[0], lu.users[2]]))  # plus a disconnected user: no screen
    assert multi_user(pc, lu)  # someone works on it over Remote Desktop
    linux = Device(hostname="L", type="rdp_server", os={"name": "Ubuntu 24.04", "family": "linux"})
    assert not multi_user(linux, lu)


def test_check_session_wants_fresh_data_the_same_user_and_a_screen() -> None:
    lu = users_now()
    found, code, _ = check_session(lu, 3, "PANKAJ", "server")
    assert found is not None and found.username == "pankaj" and code is None
    assert check_session(lu, 6, "kiosk", "server")[0] is not None  # no client name: still a user
    assert check_session(lu, 9, "pankaj", "server")[1] == "session_changed"
    assert check_session(lu, 3, "amit", "server")[1] == "session_changed"  # Windows reused the id
    assert check_session(lu, 4, "ravi", "server")[1] == "session_disconnected"
    stale = check_session(users_now(timedelta(minutes=3)), 3, "pankaj", "server")
    assert stale[1] == "session_changed" and "last 2 minutes" in (stale[2] or "")
    assert check_session(None, 3, "pankaj", "server")[1] == "session_changed"
    assert check_session(LiveUsers(users=lu.users), 3, "pankaj", "server")[1] == "session_changed"  # no timestamp


@respx.mock
def test_session_view_status_needs_the_addon_and_the_tested_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote_mod, "_VIEW_CACHE", {})
    clock = [1000.0]
    monkeypatch.setattr(remote_mod.time, "monotonic", lambda: clock[0])
    addon = respx.get("http://mc:4430/scripts/custom.js").mock(return_value=httpx.Response(404))
    version = respx.get("http://mc:4430/orbit-version").mock(
        return_value=httpx.Response(200, text="MeshCentral v1.2.6")
    )
    assert session_view_status(DisabledMesh(), "http://mc:4430/") == SessionViewStatus(
        False, None, remote_mod.ADDON_MISSING
    )
    clock[0] += 10  # a miss is checked again after 30 s
    assert not session_view_status(DisabledMesh(), "http://mc:4430").ready and addon.call_count == 1
    clock[0] += 30
    addon.mock(return_value=httpx.Response(200, text=f"/* {SESSION_PICKER_MARK} */"))
    assert session_view_status(DisabledMesh(), "http://mc:4430") == SessionViewStatus(True, "1.2.6", None)
    clock[0] += 300  # a hit holds for 10 minutes
    assert session_view_status(DisabledMesh(), "http://mc:4430").ready and addon.call_count == 2
    # 1.3.0 (same guest page) is tested too; 1.2.6 stays for the way back.
    monkeypatch.setattr(remote_mod, "_VIEW_CACHE", {})
    version.mock(return_value=httpx.Response(200, text="MeshCentral v1.3.0"))
    assert session_view_status(DisabledMesh(), "http://mc:4430") == SessionViewStatus(True, "1.3.0", None)
    # Another MeshCentral version: console only, and why.
    monkeypatch.setattr(remote_mod, "_VIEW_CACHE", {})
    version.mock(return_value=httpx.Response(200, text="MeshCentral v1.2.7"))
    st = session_view_status(DisabledMesh(), "http://mc:4430")
    assert (st.ready, st.version) == (False, "1.2.7") and "isn't the version Orbit tested" in (st.reason or "")
    monkeypatch.setattr(remote_mod, "_VIEW_CACHE", {})
    version.mock(return_value=httpx.Response(404))
    st = session_view_status(DisabledMesh(), "http://mc:4430")
    assert not st.ready and "can't read MeshCentral's version" in (st.reason or "")
    monkeypatch.setattr(remote_mod, "_VIEW_CACHE", {})
    addon.mock(side_effect=httpx.ConnectError("refused"))
    assert not session_view_status(DisabledMesh(), "http://mc:4430").ready
    assert not session_view_status(DisabledMesh(), "").ready
    assert session_view_status(FakeMesh(), "").ready  # demo mode and tests


def test_desktop_stream_reads_what_each_link_asked_for() -> None:
    mesh = FakeMesh()
    mesh.nodes["n1"] = MeshNodeInfo(node_id="n1", name="R")
    assert desktop_stream(mesh, "n1") is None
    user = type("U", (), {"full_name": "Asha Rao", "username": "asha"})()
    assert tagged_guest_name(user, 3) == "Orbit: Asha Rao (session 3)"
    assert tagged_guest_name(user, "console") == "Orbit: Asha Rao (console)"
    mesh.nodes["n1"].desktop_viewers = {viewer_key("Orbit: Asha Rao (session 3)"): 1}
    stream = desktop_stream(mesh, "n1")
    assert stream is not None and (stream.target, stream.viewers) == (3, 1)
    mesh.nodes["n1"].desktop_viewers = {viewer_key("Orbit: Asha Rao (console)"): 2}
    stream = desktop_stream(mesh, "n1")
    assert stream is not None and (stream.target, stream.viewers) == ("console", 2)
    # Orbit can't tell: someone in MeshCentral itself, an untagged name, a broken key, or two different screens.
    for keys in (
        {"user//admin": 1},
        {viewer_key("Orbit: Asha"): 1},
        {"user//x/guest:%%%": 1},
        {viewer_key("Orbit: A (session 3)"): 1, viewer_key("Orbit: B (console)"): 1},
    ):
        mesh.nodes["n1"].desktop_viewers = keys
        stream = desktop_stream(mesh, "n1")
        assert stream is not None and stream.target is None, keys
    assert desktop_stream(mesh, "other") is None


def test_the_addon_ships_with_a_pinned_meshcentral() -> None:
    """The marker the backend looks for is in the add-on, MeshCentral's container gets the folder, the image is the
    tested version, and MeshCentral tells its version."""
    addon = (REPO / "infra" / "meshcentral" / "web" / "public" / "scripts" / "custom.js").read_text(encoding="utf-8")
    assert SESSION_PICKER_MARK in addon and "tsid" in addon and "connectDesktop" in addon
    compose = (REPO / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./meshcentral/web:/opt/meshcentral/meshcentral-web:ro" in compose
    assert "${MESHCENTRAL_IMAGE:-ghcr.io/ylianst/meshcentral:1.3.0}" in compose
    env = (REPO / "infra" / ".env.example").read_text(encoding="utf-8")
    assert "MESHCENTRAL_IMAGE=ghcr.io/ylianst/meshcentral:1.3.0" in env
    config = (REPO / "infra" / "meshcentral" / "config.json").read_text(encoding="utf-8")
    assert '"orbit-version": "~showversion"' in config
    # The deploy moves an older VM .env (":latest" / no tag / no value) to the pin; other pins stay.
    bootstrap = (REPO / "infra" / "vm" / "bootstrap.sh").read_text(encoding="utf-8")
    assert 'env_set MESHCENTRAL_IMAGE "$mesh_pin"' in bootstrap and '"$mesh_image" == *:latest' in bootstrap


# ---- consent -------------------------------------------------------------------------------------------------------


def test_a_saved_ask_first_for_servers_is_converted_once_and_audited(admin: TestClient) -> None:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.add(AppSetting(key="remote.consent", value={"rdp_server": "prompt", "pc": "prompt"}, updated_by="test"))
        db.commit()
    got = admin.get("/api/remote/settings").json()["consent"]
    assert (got["rdp_server"], got["pc"]) == ("notify", "prompt")
    entries = [e for e in audit(admin, "remote.settings") if e.get("automatic")]
    assert len(entries) == 1 and entries[0]["username"] == "Orbit"
    assert entries[0]["consent"] == {"rdp_server": {"from": "prompt", "to": "notify"}}
    admin.get("/api/remote/settings")
    assert len([e for e in audit(admin, "remote.settings") if e.get("automatic")]) == 1  # once
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(AppSetting, "remote.consent")
        assert row is not None and row.value["rdp_server"] == "notify" and row.value["pc"] == "prompt"


def test_desktop_on_a_multi_user_machine_is_never_silent(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    mesh = use_mesh(admin)
    server_id = live_on(admin, monkeypatch, SERVER, users_now())
    got = admin.get("/api/remote/settings").json()["consent"]
    assert (got["rdp_session"], got["rdp_server"], got["shared_pc"]) == ("notify", "none", "notify")
    step_up(admin, DEV_ADMIN_PASSWORD)
    for t in ("server", "rdp_server"):
        r = admin.patch("/api/remote/settings", json={"consent": {t: "prompt"}})
        assert r.status_code == 422 and "nobody sits at their console" in r.text

    # RDP servers are set to "No notice", but a desktop link there tells (an edited link could ask for any session).
    url = f"/api/devices/{server_id}/remote"
    console = admin.post(url, json={"kinds": ["desktop"]})
    assert console.status_code == 200
    assert console.json()["consent"] == "notify" and console.json()["multi_user"] is True
    assert console.json()["url"].endswith("&orbit=console")  # the add-on checks it again when the desktop opens
    assert mesh.calls_of("share_link")[-1].args["consent"] == "notify"
    assert mesh.calls_of("share_link")[-1].args["guest_name"] == "Orbit: Super Admin (console)"
    entry = audit(admin, "remote.session")[-1]
    assert entry["consent"] == "notify" and entry["consent_raised"] and entry["session_requested"] == "console"
    assert "chosen in the browser" in entry["session_note"]
    # A terminal shows no screen: the setting applies as it is.
    terminal = admin.post(url, json={"kinds": ["terminal"]}).json()
    assert (terminal["consent"], terminal["multi_user"]) == ("none", False) and "orbit=" not in terminal["url"]
    assert mesh.calls_of("share_link")[-1].args["guest_name"] == "Orbit: Super Admin"
    # A plain Windows server too (Remote Desktop users can sign in any time); a PC's desktop keeps its own setting.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        srv = db.scalar(select(Device).where(Device.type == "server", Device.mesh_node_id.is_not(None)))
        assert srv is not None
        srv.os = {"name": "Windows Server 2022 Standard"}
        db.commit()
        srv_id = srv.id
    out = admin.post(f"/api/devices/{srv_id}/remote", json={"kinds": ["desktop"]}).json()
    assert (out["consent"], out["multi_user"]) == ("notify", True)

    # "Ask first" for users' sessions: the chosen user is asked in their own session.
    assert admin.patch("/api/remote/settings", json={"consent": {"rdp_session": "prompt"}}).status_code == 200
    chosen = admin.post(url, json={"kinds": ["desktop"], "session_id": 3, "session_user": "pankaj"})
    assert chosen.status_code == 200 and chosen.json()["consent"] == "prompt"
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert consent_for(db, "rdp_server") == "none" and consent_for(db, "shared_pc") == "notify"


# ---- the desktop of one user's session -----------------------------------------------------------------------------


def test_admin_asks_for_one_users_session(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    mesh = use_mesh(admin)
    server_id = live_on(admin, monkeypatch, SERVER, users_now())
    url = f"/api/devices/{server_id}/remote"
    body = {"kinds": ["desktop"], "session_id": 3, "session_user": "pankaj"}
    r = admin.post(url, json=body)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)

    r = admin.post(url, json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["url"].startswith("https://mesh.orbit:8443/sharing?c=demo-") and out["url"].endswith("&tsid=3")
    assert out["session"] == {
        "session_id": 3,
        "username": "pankaj",
        "client_name": "BR1-R1-PC01",
        "state": "active",
        "station": "RDP-Tcp#3",
    }
    assert (out["consent"], out["kinds"], out["joined"], out["multi_user"]) == ("notify", ["desktop"], None, True)
    call = mesh.calls_of("share_link")[-1]
    assert call.args["kinds"] == ["desktop"] and call.args["guest_name"] == "Orbit: Super Admin (session 3)"
    entry = audit(admin, "remote.session")[-1]
    assert entry["result"] == "ok" and entry["consent"] == "notify"
    assert entry["session_requested"] == {
        "id": 3,
        "user": "pankaj",
        "client": "BR1-R1-PC01",
        "station": "RDP-Tcp#3",
        "state": "active",
        "chosen_in": "browser",
    }
    assert out["url"] not in str(entry)

    # A user whose client sent no name is still a user; view only works for a session too.
    r = admin.post(url, json={"kinds": ["desktop"], "view_only": True, "session_id": 6, "session_user": "kiosk"})
    assert r.status_code == 200 and r.json()["url"].endswith("&tsid=6") and r.json()["view_only"] is True
    r = admin.post(url, json={"kinds": ["desktop"]})
    assert r.status_code == 200 and "tsid=" not in r.json()["url"] and r.json()["session"] is None
    assert r.json()["url"].endswith("&orbit=console")


def test_session_refusals(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    mesh = use_mesh(admin)
    server_id = live_on(admin, monkeypatch, SERVER, users_now())
    step_up(admin, DEV_ADMIN_PASSWORD)
    url = f"/api/devices/{server_id}/remote"
    for bad in (
        {"kinds": ["terminal"], "session_id": 3, "session_user": "pankaj"},
        {"kinds": ["desktop", "files"], "session_id": 3, "session_user": "pankaj"},
        {"kinds": ["desktop"], "session_id": 3},  # whose session?
        {"kinds": ["desktop"], "session_id": -1, "session_user": "pankaj"},
        {"kinds": ["desktop"], "session_id": 70000, "session_user": "pankaj"},
    ):
        assert admin.post(url, json=bad).status_code == 422, bad
    calls = len(mesh.calls_of("share_link"))

    def refused(body: dict[str, Any], code: str) -> dict[str, Any]:
        r = admin.post(url, json={"kinds": ["desktop"], **body})
        assert r.status_code == 409 and r.json()["code"] == code, r.text
        assert audit(admin, "remote.session")[-1]["reason"] == code
        return r.json()  # type: ignore[no-any-return]

    refused({"session_id": 9, "session_user": "pankaj"}, "session_changed")
    refused({"session_id": 3, "session_user": "amit"}, "session_changed")  # the id belongs to someone else now
    assert "ravi" in refused({"session_id": 4, "session_user": "ravi"}, "session_disconnected")["detail"]
    # MeshCentral without the add-on, or another version: the console only, with the way out.
    monkeypatch.setattr(
        "app.routers.remote.session_view_status",
        lambda mesh, url: SessionViewStatus(False, "1.2.7", "MeshCentral 1.2.7 isn't the version Orbit tested"),
    )
    detail = refused({"session_id": 3, "session_user": "pankaj"}, "session_view_unavailable")["detail"]
    assert (
        detail == "MeshCentral 1.2.7 isn't the version Orbit tested. Use Shadow this session or Screenshot meanwhile."
    )
    assert audit(admin, "remote.session")[-1]["meshcentral_version"] == "1.2.7"
    assert admin.post(url, json={"kinds": ["desktop"]}).status_code == 200  # the console still works
    # Old live data (no list from the last 2 minutes), or none.
    live_on(admin, monkeypatch, SERVER, users_now(timedelta(minutes=3)))
    refused({"session_id": 3, "session_user": "pankaj"}, "session_changed")
    live_on(admin, monkeypatch, SERVER, None)
    refused({"session_id": 3, "session_user": "pankaj"}, "session_changed")
    # A Linux machine has no Windows sessions.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, server_id)
        assert d is not None
        d.os = {"name": "Ubuntu 24.04.1 LTS", "family": "linux"}
        db.commit()
    refused({"session_id": 3, "session_user": "pankaj"}, "windows_only")
    assert len(mesh.calls_of("share_link")) == calls + 1  # only the console link was made


def test_one_desktop_stream_per_device(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """MeshCentral keeps one desktop per device: a link that would land on another screen is refused; the same
    screen is joined, and said so."""
    mesh = use_mesh(admin)
    server_id = live_on(admin, monkeypatch, SERVER, users_now())
    step_up(admin, DEV_ADMIN_PASSWORD)
    url = f"/api/devices/{server_id}/remote"
    node = mesh.nodes[str(dev(admin, SERVER).mesh_node_id)]
    node.desktop_viewers = {viewer_key("Orbit: Asha Rao (session 3)"): 1}

    r = admin.post(url, json={"kinds": ["desktop"]})
    assert r.status_code == 409 and r.json()["code"] == "desktop_in_use"
    assert r.json()["detail"] == (
        "Someone is already viewing pankaj's session (3) on this server: a new desktop link would join that screen. "
        "Pick pankaj's session (3), or try again when they have closed it."
    )
    entry = audit(admin, "remote.session")[-1]
    assert entry["reason"] == "desktop_in_use" and entry["running_desktop"] == {"shows": 3, "viewers": 1}

    r = admin.post(url, json={"kinds": ["desktop"], "view_only": True, "session_id": 3, "session_user": "pankaj"})
    assert r.status_code == 200 and r.json()["joined"] == "pankaj's session (3)"
    assert audit(admin, "remote.session")[-1]["joins"] == "pankaj's session (3)"

    node.desktop_viewers = {"user//admin": 1}  # someone in MeshCentral itself: Orbit can't tell which screen
    for body in ({"kinds": ["desktop"]}, {"kinds": ["desktop"], "session_id": 3, "session_user": "pankaj"}):
        r = admin.post(url, json=body)
        assert r.status_code == 409 and r.json()["code"] == "desktop_in_use"
        assert r.json()["detail"].endswith("Try again when they have closed it.")
    # Terminal and files don't use the desktop.
    assert admin.post(url, json={"kinds": ["terminal"]}).status_code == 200
    node.desktop_viewers = {}
    assert admin.post(url, json={"kinds": ["desktop"]}).json()["joined"] is None


def test_rights_for_a_users_session(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    use_mesh(admin)
    server_id = live_on(admin, monkeypatch, SERVER, users_now())
    url = f"/api/devices/{server_id}/remote"
    viewer = staff_client(admin, "sessviewer", ["devices.view", "remote.view"], EVERYWHERE)
    step_up(viewer, STAFF_PASSWORD)
    body = {"kinds": ["desktop"], "session_id": 3, "session_user": "pankaj"}
    ok = viewer.post(url, json={**body, "view_only": True})
    assert ok.status_code == 200 and ok.json()["view_only"] is True
    r = viewer.post(url, json=body)
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: remote.control"

    # A head office server that only serves the staff member's branch: they see it, but never control it.
    br1 = staff_client(
        admin, "sessbr1", ["devices.view", "remote.control"], {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    )
    step_up(br1, STAFF_PASSWORD)
    assert br1.get(f"/api/devices/{server_id}").json()["view_only"] is True
    r = br1.post(url, json=body)
    assert r.status_code == 403 and "serves your branch" in r.json()["detail"]
    assert audit(admin, "remote.session")[-1]["reason"] == "view_only"
    r = br1.post(f"{url}/shadow", json={"session_id": 3, "session_user": "pankaj"})
    assert r.status_code == 403 and "serves your branch" in r.json()["detail"]
    assert audit(admin, "remote.shadow")[-1]["reason"] == "view_only"


def test_session_view_endpoint(admin: TestClient) -> None:
    got = admin.get("/api/remote/session-view")
    assert got.status_code == 200
    assert got.json() == {"ready": True, "version": None, "tested_versions": ["1.2.6", "1.3.0"], "reason": None}
    nobody = staff_client(admin, "viewnobody", ["devices.view"], EVERYWHERE)
    r = nobody.get("/api/remote/session-view")
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: remote.view"
    viewer = staff_client(admin, "viewviewer", ["devices.view", "remote.view"], EVERYWHERE)
    assert viewer.get("/api/remote/session-view").status_code == 200


# ---- Shadow this session (mstsc /shadow) ----------------------------------------------------------------------------


def test_shadow_command_is_built_here_with_only_the_allowed_flags(
    admin: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    server_id = live_on(admin, monkeypatch, SERVER, users_now())
    url = f"/api/devices/{server_id}/remote/shadow"
    who = {"session_id": 3, "session_user": "pankaj"}
    r = admin.post(url, json=who)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    server = dev(admin, SERVER)
    host = server.rdp_address or server.primary_ip or server.hostname
    r = admin.post(url, json=who)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "command": f"mstsc /v:{host} /shadow:3",
        "host": host,
        "session_id": 3,
        "username": "pankaj",
        "client_name": "BR1-R1-PC01",
        "control": False,
        "no_consent_prompt": False,
        "control_allowed": True,
        "no_prompt_allowed": False,  # users' sessions are on "Notice and bar" by default
    }
    r = admin.post(url, json={**who, "control": True})
    assert r.status_code == 200 and r.json()["command"] == f"mstsc /v:{host} /shadow:3 /control"
    entry = audit(admin, "remote.shadow")[-1]
    assert entry["result"] == "ok" and (entry["control"], entry["no_consent_prompt"]) == (True, False)
    assert entry["session_requested"]["user"] == "pankaj"

    # Windows shadowing has no notice-only mode: /noConsentPrompt only when users' sessions are on "No notice".
    for mode in ("notify", "prompt"):
        assert admin.patch("/api/remote/settings", json={"consent": {"rdp_session": mode}}).status_code == 200
        r = admin.post(url, json={**who, "no_consent_prompt": True})
        assert r.status_code == 403 and r.json()["code"] == "consent_not_none", mode
        assert audit(admin, "remote.shadow")[-1]["reason"] == "consent_not_none"
        assert admin.post(url, json=who).json()["no_prompt_allowed"] is False
    assert admin.patch("/api/remote/settings", json={"consent": {"rdp_session": "none"}}).status_code == 200
    assert admin.post(url, json=who).json()["no_prompt_allowed"] is True
    r = admin.post(url, json={**who, "control": True, "no_consent_prompt": True})
    assert r.status_code == 200 and r.json()["command"] == f"mstsc /v:{host} /shadow:3 /control /noConsentPrompt"
    assert (audit(admin, "remote.shadow")[-1]["control"], audit(admin, "remote.shadow")[-1]["no_consent_prompt"]) == (
        True,
        True,
    )

    r = admin.post(url, json={"session_id": 4, "session_user": "ravi"})
    assert r.status_code == 409 and r.json()["code"] == "session_disconnected"
    r = admin.post(url, json={"session_id": 3, "session_user": "amit"})
    assert r.status_code == 409 and r.json()["code"] == "session_changed"
    assert admin.post(url, json={"session_id": -2, "session_user": "x"}).status_code == 422
    assert admin.post(url, json={"session_id": 3}).status_code == 422
    # Shadowing doesn't need MeshCentral.
    admin.app.state.mesh = DisabledMesh()  # type: ignore[attr-defined]
    assert admin.post(url, json=who).status_code == 200

    viewer = staff_client(admin, "shadowviewer", ["devices.view", "remote.view"], EVERYWHERE)
    step_up(viewer, STAFF_PASSWORD)
    got = viewer.post(url, json=who)
    assert got.status_code == 200
    assert (got.json()["control_allowed"], got.json()["no_prompt_allowed"]) == (False, False)
    for flags in ({"control": True}, {"no_consent_prompt": True}):
        r = viewer.post(url, json={**who, **flags})
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission: remote.control"
        assert audit(admin, "remote.shadow")[-1]["reason"] == "missing_permission:remote.control"
    nobody = staff_client(admin, "shadownobody", ["devices.view"], EVERYWHERE)
    step_up(nobody, STAFF_PASSWORD)
    r = nobody.post(url, json=who)
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: remote.view"
    assert audit(admin, "remote.shadow")[-1]["reason"] == "missing_permission:remote.view"


def test_shadow_and_session_view_need_a_login(client: TestClient) -> None:
    assert client.post("/api/devices/1/remote/shadow", json={"session_id": 1, "session_user": "a"}).status_code == 401
    assert client.get("/api/remote/session-view").status_code == 401
