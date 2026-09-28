"""RDP hosts: shared PCs and PCs that host sessions from other machines show up everywhere RDP servers do, sessions
of a machine that is no longer a host end, and the audit / overview names (live audit 2026-09-28)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import login, make_settings
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import make_sessionmaker
from app.main import create_app
from app.models import Device, Event, RdpSession
from app.providers.base import LiveSession
from app.providers.demo import DemoProvider
from app.timeutil import utcnow

LOGON = utcnow().replace(microsecond=0) - timedelta(hours=3)


def _s(sid: int, user: str, state: str = "active", client: str | None = None, ip: str | None = None) -> LiveSession:
    return LiveSession(
        session_id=sid, username=user, state=state, logon_at=LOGON, client_name=client, client_ip=ip, idle_seconds=5
    )


class HostProvider(DemoProvider):
    """Demo provider; `replace[hostname]` sets that machine's live sessions (like its orbit.users item)."""

    def __init__(self) -> None:
        super().__init__()
        self.replace: dict[str, list[LiveSession]] = {}

    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        out = super().sessions(servers)
        for d in servers:
            if d.hostname in self.replace:
                out[d.id] = list(self.replace[d.hostname])
        return out


Env = tuple[TestClient, HostProvider, Any]


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    app = create_app(make_settings(tmp_path))
    with TestClient(app, base_url="http://testserver") as c:
        provider = HostProvider()
        app.state.provider = provider
        assert login(c).status_code == 200
        yield c, provider, make_sessionmaker(app.state.engine)


def _id(factory: Any, hostname: str) -> int:
    with factory() as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname, Device.state != "retired"))
        assert d is not None
        return int(d.id)


def test_pc_hosting_remote_sessions_is_an_rdp_host(env: Env) -> None:
    c, provider, factory = env
    pc_id = _id(factory, "HO-R1-PC05")
    # Like WIN-OBU4J742GQC typed "PC": three people on it over RDP, one of them from a PC Orbit doesn't know yet.
    provider.replace["HO-R1-PC05"] = [
        _s(1, "Administrator", "idle", "DESKTOP-E7RVTJK", "192.168.0.70"),
        _s(3, "Pankaj", "active", "HO-R3-PC02", "192.168.5.71"),
        _s(5, "Sujeet", "disconnected"),  # disconnected: Windows drops the client name
    ]
    live = c.get("/api/rdp/sessions").json()["items"]
    mine = [s for s in live if s["server_id"] == pc_id]
    # The two remote sessions; the disconnected one without a client name was never a known RDP session here.
    assert sorted(s["username"] for s in mine) == ["Administrator", "Pankaj"]

    hosts = {s["id"]: s for s in c.get("/api/rdp/servers").json()["items"]}
    assert pc_id in hosts and hosts[pc_id]["type"] == "pc" and hosts[pc_id]["sessions_idle"] == 1
    ov = c.get("/api/overview").json()["rdp_servers"]
    assert ov["hosts_by_type"].get("pc") == 1 and sum(ov["hosts_by_type"].values()) == ov["total"]
    total_sessions = ov["sessions_active"] + ov["sessions_idle"] + ov["sessions_disconnected"]
    assert total_sessions == len(live)

    d = c.get(f"/api/devices/{pc_id}").json()
    assert d["session_host"] is True and d["sessions_count"] == 2
    assert {s["server_id"] for s in d["sessions"]} == {pc_id}
    # The unknown client PC was added as an agentless RDP-connected PC (pending), like for RDP servers.
    with factory() as db:
        new = db.scalar(select(Device).where(Device.hostname == "DESKTOP-E7RVTJK"))
        assert new is not None and new.type == "rdp_client" and new.discovered_by == "rdp" and new.state == "pending"
        row = db.scalar(select(RdpSession).where(RdpSession.server_id == pc_id, RdpSession.username == "Administrator"))
        assert row is not None and row.client_device_id == new.id

    # The remote session disconnects (no client name any more): still the same session, still recorded.
    provider.replace["HO-R1-PC05"] = [
        _s(1, "Administrator", "disconnected"),
        _s(3, "Pankaj", "active", "HO-R3-PC02", "192.168.5.71"),
    ]
    c.get("/api/rdp/sessions")
    d = c.get(f"/api/devices/{pc_id}").json()
    states = {s["username"]: (s["state"], s["client_name"]) for s in d["sessions"]}
    assert states == {"Administrator": ("disconnected", None), "Pankaj": ("active", "HO-R3-PC02")}

    # Only the console user left: no longer an RDP host, its sessions end and move to the history.
    provider.replace["HO-R1-PC05"] = [_s(9, "neha.ho", "active")]
    c.get("/api/rdp/sessions")
    d = c.get(f"/api/devices/{pc_id}").json()
    assert d["session_host"] is False and d["sessions"] == [] and d["sessions_count"] is None
    assert {s["username"] for s in d["session_history"]} >= {"Administrator", "Pankaj"}
    assert pc_id not in {s["id"] for s in c.get("/api/rdp/servers").json()["items"]}


def test_pc_hosting_sessions_gets_no_turn_off_rdp_advice(env: Env) -> None:
    """Live audit: the Security page told the admin to turn off Remote Desktop on a "PC" three people use over RDP."""
    c, provider, factory = env
    pc_id = _id(factory, "HO-R1-PC07")
    with factory() as db:
        d = db.get(Device, pc_id)
        assert d is not None
        d.open_ports = [{"proto": "tcp", "port": 3389, "address": "0.0.0.0", "process": "svchost"}]
        db.commit()

    def rdp_issue_on_device() -> bool:
        issues = c.get(f"/api/devices/{pc_id}").json()["security_issues"]
        return any(i.get("port") == 3389 for i in issues)

    def rdp_issue_on_security_page() -> bool:
        issues = c.get("/api/security").json()["issues"]
        return any(i["device_id"] == pc_id and i.get("port") == 3389 for i in issues)

    assert rdp_issue_on_device() and rdp_issue_on_security_page()  # a normal PC with RDP on: warned
    provider.replace["HO-R1-PC07"] = [_s(2, "Pankaj", "active", "HO-R3-PC02", "192.168.5.71")]
    c.get("/api/rdp/sessions")  # records the hosted session
    assert not rdp_issue_on_device() and not rdp_issue_on_security_page()


def test_pc_with_console_user_only_is_not_a_host(env: Env) -> None:
    c, provider, factory = env
    pc_id = _id(factory, "HO-R1-PC06")
    provider.replace["HO-R1-PC06"] = [_s(1, "someone", "active")]
    c.get("/api/rdp/sessions")
    with factory() as db:
        assert db.scalar(select(RdpSession.id).where(RdpSession.server_id == pc_id)) is None
    assert c.get(f"/api/devices/{pc_id}").json()["session_host"] is False


def test_sessions_end_when_a_host_is_retyped(env: Env) -> None:
    """The live bug: WIN-OBU4J742GQC was an RDP server for 8 minutes; its sessions stayed "open" for days after the
    type changed, so the RDP page and the Overview showed old sessions no one updated any more."""
    c, _, factory = env
    srv_id = _id(factory, "HO-SR-RDP01")
    c.get("/api/rdp/sessions")
    with factory() as db:
        assert db.scalars(select(RdpSession).where(RdpSession.server_id == srv_id, RdpSession.ended_at.is_(None))).all()
    r = c.post("/api/devices/bulk-update", json={"ids": [srv_id], "type": "other"})
    assert r.status_code == 200, r.text
    live = c.get("/api/rdp/sessions").json()["items"]
    assert srv_id not in {s["server_id"] for s in live}
    with factory() as db:
        assert not db.scalars(
            select(RdpSession).where(RdpSession.server_id == srv_id, RdpSession.ended_at.is_(None))
        ).all()


def test_shared_pc_is_always_a_host(env: Env) -> None:
    c, _, factory = env
    with factory() as db:
        spc = db.scalar(select(Device).where(Device.type == "shared_pc", Device.state == "approved"))
        assert spc is not None
        spc_id = spc.id
    c.get("/api/rdp/sessions")
    d = c.get(f"/api/devices/{spc_id}").json()
    assert d["session_host"] is True and d["sessions_count"] is not None
    assert d["remote"]["rdp_address"]  # "Open RDP"
    if d["online"] == "online":
        hosted = [s for s in d["sessions"] if s["server_id"] == spc_id]
        assert hosted and any(s["client_name"] is None for s in hosted)  # the person at the desk (console)
        assert any(s["client_device_id"] for s in hosted)  # colleagues' PCs, matched to their devices
    servers = c.get("/api/rdp/servers").json()["items"]
    assert spc_id in {s["id"] for s in servers}


def test_approved_new_device_event_shows_outcome(env: Env) -> None:
    c, _, factory = env
    pending = {d["hostname"]: d["id"] for d in c.get("/api/devices/pending").json()["items"]}
    dev_id = pending["DESKTOP-7GH2K1Q"]
    r = c.post("/api/devices/approve-bulk", json={"ids": [dev_id], "use_naming_rule": False, "room_id": None})
    if r.status_code != 200:  # room is required by some setups: pick one
        room = c.get("/api/tree").json()[0]["rooms"][0]["id"]
        r = c.post("/api/devices/approve-bulk", json={"ids": [dev_id], "use_naming_rule": False, "room_id": room})
    assert r.status_code == 200, r.text
    events = c.get("/api/overview").json()["recent_events"]
    ev = next((e for e in events if e["device_id"] == dev_id and e["kind"] == "new_device"), None)
    if ev is None:  # older than the latest 20: check the builder directly
        with factory() as db:
            stored = db.scalar(select(Event).where(Event.device_id == dev_id, Event.kind == "new_device"))
            assert stored is not None and "waiting for approval" in stored.title  # history unchanged
        return
    assert ev["outcome"] == "approved" and "waiting for approval" in ev["title"]
    still = [e for e in events if e["kind"] == "new_device" and e["outcome"] is None]
    assert all(e["device_id"] != dev_id for e in still)


def test_audit_names_targets(env: Env) -> None:
    c, _, _ = env
    items = c.get("/api/audit?limit=50").json()["items"]
    login_row = next(i for i in items if i["action"] == "auth.login")
    assert login_row["target_type"] == "user" and login_row["target_name"] == "admin"
    pending = c.get("/api/devices/pending").json()["items"]
    target = next(d for d in pending if d["type"] != "unknown")
    room = c.get("/api/tree").json()[0]["rooms"][0]["id"]
    r = c.post("/api/devices/approve-bulk", json={"ids": [target["id"]], "use_naming_rule": False, "room_id": room})
    assert r.status_code == 200, r.text
    row = next(i for i in c.get("/api/audit?action=approve&limit=5").json()["items"])
    assert row["target_id"] is None and row["target_name"] == target["hostname"]
