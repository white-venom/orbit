"""Agentless RDP-connected PCs: created from RDP session data, presence, merge with agent devices."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import login, make_settings, room_id
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import make_sessionmaker
from app.live import session_hosts
from app.main import create_app
from app.models import Device, Event, RdpSession
from app.providers.base import LiveSession
from app.providers.demo import DemoProvider
from app.rdp_clients import MERGED_BY_KEY, PENDING_NOTE, device_key_for, merge_into_agents
from app.timeutil import utcnow


class ExtraSessionsProvider(DemoProvider):
    """Demo provider plus extra sessions (client name, client IP, state) on the first RDP server with data."""

    def __init__(self) -> None:
        super().__init__()
        self.extra: list[tuple[str, str | None, str]] = []
        self.ids: dict[str, int] = {}  # one stable session id per client name

    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        out = super().sessions(servers)
        if self.extra and out:
            sid = min(out)
            logon = utcnow().replace(minute=0, second=0) - timedelta(hours=1)
            for n, (name, ip, state) in enumerate(self.extra):
                out[sid].append(
                    LiveSession(
                        session_id=self.ids.setdefault(name, 900 + len(self.ids)),
                        username=f"user{n}",
                        state=state,
                        logon_at=logon,
                        client_name=name,
                        client_ip=ip,
                        idle_seconds=30,
                    )
                )
        return out


@pytest.fixture
def env(tmp_path: Path) -> Iterator[tuple[TestClient, ExtraSessionsProvider, Any]]:
    app = create_app(make_settings(tmp_path))
    with TestClient(app, base_url="http://testserver") as c:
        provider = ExtraSessionsProvider()
        app.state.provider = provider  # every refresh (API or direct) sees the extra sessions
        assert login(c).status_code == 200
        yield c, provider, make_sessionmaker(app.state.engine)


def _named(db: Session, *names: str) -> list[Device]:
    return list(db.scalars(select(Device).where(Device.hostname.in_(names), Device.state != "retired")).all())


def test_demo_has_agentless_rdp_clients(admin: TestClient) -> None:
    items = admin.get("/api/devices?type=rdp_client&limit=500").json()["items"]
    agentless = [d for d in items if d["discovered_by"] == "rdp"]
    with_agent = [d for d in items if d["discovered_by"] == "agent"]
    assert agentless and with_agent
    assert all(d["online"] in ("online", "unknown") and d["internet"] == "unknown" for d in agentless)
    assert any(d["online"] == "online" for d in agentless)
    offline = admin.get("/api/devices?online=offline&limit=500").json()["items"]
    assert not [d for d in offline if d["discovered_by"] == "rdp"]  # never counted as offline

    d = admin.get(f"/api/devices/{agentless[0]['id']}").json()
    assert d["serial"] == device_key_for(d["hostname"])
    assert d["software"] == [] and d["open_ports"] == [] and d["agent_version"] is None
    assert d["hardware"]["manufacturer"] == "" and d["security_issues"] == []
    assert d["ips"] and d["ips"][0]["ip"] == d["primary_ip"]
    assert d["session_history"] and all(s["client_device_id"] == d["id"] for s in d["session_history"])
    assert all(s["ended_at"] for s in d["session_history"])

    ids = {x["id"] for x in agentless}
    assert all(i["device_id"] not in ids for i in admin.get("/api/security").json()["issues"])
    assert admin.get("/api/overview").json()["systems"]["total"] == 174


def test_sessions_create_devices_once(env: tuple[TestClient, ExtraSessionsProvider, Any]) -> None:
    c, provider, factory = env
    with factory() as db:
        agent_pc = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC01"))
        assert agent_pc is not None and agent_pc.primary_ip
        agent_pc.last_seen_at = utcnow()
        agent_id, agent_ip = agent_pc.id, agent_pc.primary_ip
        # History from before the PC was known (no device link yet).
        db.add(
            RdpSession(
                server_id=db.scalar(select(Device.id).where(Device.hostname == "HO-SR-RDP01")),
                session_id=5,
                username="old.user",
                state="disconnected",
                client_name="br3-r1-pc99",
                client_ip="10.10.3.199",
                logon_at=utcnow() - timedelta(days=2),
                ended_at=utcnow() - timedelta(days=2) + timedelta(hours=4),
            )
        )
        db.commit()

    provider.extra = [
        ("BR3-R1-PC99", "10.10.3.199", "active"),  # naming rule -> approved in BR3 / R1
        ("RECEPTION-LAPTOP", "10.10.9.5", "idle"),  # no naming rule -> pending
        ("SOMEPC", agent_ip, "active"),  # unknown name, recent agent IP -> that agent device
        ("NAT-A", "10.10.8.8", "active"),  # two names behind one IP: never matched by IP
        ("NAT-B", "10.10.8.8", "active"),
        ("", "10.10.3.50", "active"),  # console session: nothing to identify
    ]
    c.get("/api/rdp/sessions")  # triggers the live refresh
    c.get("/api/rdp/sessions")  # a second refresh must not duplicate anything

    with factory() as db:
        [pc99] = _named(db, "BR3-R1-PC99")
        assert pc99.type == "rdp_client" and pc99.discovered_by == "rdp" and pc99.state == "approved"
        assert pc99.room is not None and pc99.room.code == "R1" and pc99.room.branch.code == "BR3"
        assert pc99.primary_ip == "10.10.3.199" and pc99.device_key == "RDP-BR3-R1-PC99"
        old = db.scalar(select(RdpSession).where(RdpSession.username == "old.user"))
        assert old is not None and old.client_device_id == pc99.id  # history back-linked

        [lap] = _named(db, "RECEPTION-LAPTOP")
        assert lap.state == "pending" and lap.room_id is None
        # The server serves a branch in the demo (no default room, no "General" room) -> pending with a hint.
        srv = db.scalar(select(Device).where(Device.hostname == lap.hardware["discovery"]["last_server"]))
        assert srv is not None
        if srv.serves_branch_id is None:
            assert lap.notes == PENDING_NOTE
        else:
            assert lap.notes == f"Connects to {srv.hostname} (serves {srv.serves_branch.name}) — choose a room"

        assert not _named(db, "SOMEPC")
        some = db.scalar(select(RdpSession).where(RdpSession.client_name == "SOMEPC"))
        assert some is not None and some.client_device_id == agent_id
        assert len(_named(db, "NAT-A")) == 1 and len(_named(db, "NAT-B")) == 1
        console = db.scalar(select(RdpSession).where(RdpSession.client_ip == "10.10.3.50"))
        assert console is not None and console.client_device_id is None

        events = db.scalars(select(Event).where(Event.kind == "new_device", Event.device_id == pc99.id)).all()
        assert len(events) == 1 and "BR3-R1-PC99" in events[0].title and events[0].room_id == pc99.room_id
        pc99_id, lap_id = pc99.id, lap.id

    body = c.get(f"/api/devices/{pc99_id}").json()
    assert body["discovered_by"] == "rdp" and body["online"] == "online" and body["internet"] == "unknown"
    assert body["logged_in_user"] == "user0" and body["last_input_at"] is not None
    assert any(s["client_name"] == "BR3-R1-PC99" for s in body["sessions"])
    pend = {d["hostname"]: d for d in c.get("/api/devices/pending").json()["items"]}
    assert pend["RECEPTION-LAPTOP"]["discovered_by"] == "rdp"
    assert pend["RECEPTION-LAPTOP"]["online"] == "online"  # idle session counts as present

    # Session over -> "unknown", never "offline", and no offline event.
    provider.extra = [("RECEPTION-LAPTOP", "10.10.9.5", "active")]
    c.get("/api/rdp/sessions")
    body = c.get(f"/api/devices/{pc99_id}").json()
    assert body["online"] == "unknown"
    assert body["session_history"] and body["session_history"][0]["client_name"] == "BR3-R1-PC99"
    with factory() as db:
        assert not db.scalars(select(Event).where(Event.kind == "device_offline", Event.device_id == pc99_id)).all()

    # Retired by an admin: stays hidden even though it keeps connecting.
    assert c.delete(f"/api/devices/{lap_id}").status_code == 204
    c.get("/api/rdp/sessions")
    with factory() as db:
        assert not _named(db, "RECEPTION-LAPTOP")
        s = db.scalar(
            select(RdpSession)
            .where(RdpSession.client_name == "RECEPTION-LAPTOP", RdpSession.ended_at.is_(None))
            .order_by(RdpSession.id.desc())
        )
        assert s is not None and s.client_device_id is None


def test_agent_device_takes_over(env: tuple[TestClient, ExtraSessionsProvider, Any]) -> None:
    c, provider, factory = env
    provider.extra = [("BR3-R1-PC99", "10.10.3.199", "active")]
    c.get("/api/rdp/sessions")
    with factory() as db:
        [rdp_only] = _named(db, "BR3-R1-PC99")
        rdp_id = rdp_only.id
        # The Orbit agent is installed on that PC and registers (same name, other case).
        agent = Device(
            device_key="BIOS-SERIAL-99",
            serial="BIOS-SERIAL-99",
            hostname="br3-r1-pc99",
            type="rdp_client",
            state="pending",
            discovered_by="agent",
        )
        db.add(agent)
        db.commit()
        agent_id = agent.id

    c.get("/api/rdp/sessions")
    c.get("/api/rdp/sessions")
    with factory() as db:
        old = db.get(Device, rdp_id)
        assert old is not None and old.state == "retired" and old.retired_at is not None
        assert old.hardware is not None and old.hardware["discovery"]["superseded_by"] == agent_id
        assert MERGED_BY_KEY not in old.hardware["discovery"]  # merged by its name
        rows = db.scalars(select(RdpSession).where(RdpSession.client_name == "BR3-R1-PC99")).all()
        assert rows and {r.client_device_id for r in rows} == {agent_id}
        assert [d.id for d in _named(db, "BR3-R1-PC99", "br3-r1-pc99")] == [agent_id]
        assert db.query(Event).filter_by(kind="new_device", device_id=rdp_id).count() == 1
    assert c.get(f"/api/devices/{rdp_id}").json()["state"] == "retired"


def test_netbios_truncated_client_name_matches(env: tuple[TestClient, ExtraSessionsProvider, Any]) -> None:
    c, provider, factory = env
    with factory() as db:
        long_pc = Device(
            device_key="LONG-1",
            serial="LONG-1",
            hostname="ACCOUNTS-DESKTOP-042",
            type="pc",
            state="approved",
            discovered_by="agent",
        )
        db.add(long_pc)
        db.commit()
        long_id = long_pc.id
    provider.extra = [("ACCOUNTS-DESKTO", "172.16.0.9", "active")]  # CLIENTNAME keeps only 15 characters
    c.get("/api/rdp/sessions")
    with factory() as db:
        s = db.scalar(select(RdpSession).where(RdpSession.client_name == "ACCOUNTS-DESKTO"))
        assert s is not None and s.client_device_id == long_id
        assert not _named(db, "ACCOUNTS-DESKTO")


# ---- merge by address (request 69) ---------------------------------------------------------------------------------


def _add_device(
    factory: Any,
    hostname: str,
    ip: str,
    *,
    source: str = "agent",
    state: str = "approved",
    seen_ago: timedelta | None = timedelta(minutes=2),
) -> int:
    with factory() as db:
        d = Device(
            device_key=f"KEY-{hostname}",
            serial=f"KEY-{hostname}",
            hostname=hostname,
            type="pc",
            state=state,
            discovered_by=source,
            primary_ip=ip,
            ips=[{"interface": "Ethernet", "ip": ip, "prefix": 24, "mac": "", "gateway": None, "dhcp": True}],
            last_seen_at=utcnow() - seen_ago if seen_ago is not None else None,
        )
        db.add(d)
        db.commit()
        return d.id


def _record(factory: Any, name: str) -> Device:
    with factory() as db:
        [r] = [d for d in _named(db, name) if d.discovered_by == "rdp"]
        db.expunge(r)
        return r


def _record_state(factory: Any, record_id: int) -> tuple[str, dict[str, Any]]:
    with factory() as db:
        r = db.get(Device, record_id)
        assert r is not None and r.hardware is not None
        return r.state, dict(r.hardware.get("discovery") or {})


def test_rdp_record_merges_into_the_agent_device_at_the_same_address(
    env: tuple[TestClient, ExtraSessionsProvider, Any],
) -> None:
    """The live case: RDP client "manik" and the agent device DESKTOP-3M2L8UG at the same address."""
    c, provider, factory = env
    provider.extra = [("manik", "10.88.5.246", "active")]
    c.get("/api/rdp/sessions")
    record = _record(factory, "manik")
    room = room_id(c, "HO", "R2")
    with factory() as db:  # an admin had placed the RDP-connected PC
        r = db.get(Device, record.id)
        assert r is not None
        r.state, r.room_id = "approved", room
        db.commit()
    agent_id = _add_device(factory, "DESKTOP-3M2L8UG", "10.88.5.246", state="pending")

    c.get("/api/rdp/sessions")
    c.get("/api/rdp/sessions")
    state, info = _record_state(factory, record.id)
    assert state == "retired" and info["superseded_by"] == agent_id and info["auto_retired"] is True
    assert info[MERGED_BY_KEY] == "ip"
    with factory() as db:
        rows = db.scalars(select(RdpSession).where(RdpSession.client_name == "manik")).all()
        assert rows and {r.client_device_id for r in rows} == {agent_id}
        assert not _named(db, "manik")
        assert db.query(Event).filter_by(kind="new_device", device_id=record.id).count() == 1
    pending = {d["id"]: d for d in c.get("/api/devices/pending").json()["items"]}
    assert pending[agent_id]["suggested_room_id"] == room  # the record's room, suggested on Pending

    # The link holds like a name match: new addresses (DHCP) that no longer match bring no record back.
    with factory() as db:
        a = db.get(Device, agent_id)
        assert a is not None
        a.primary_ip = "10.88.5.250"
        a.ips = [{"interface": "Ethernet", "ip": "10.88.5.250", "prefix": 24, "mac": "", "gateway": None}]
        db.commit()
    provider.extra = [("manik", "10.88.5.251", "active")]
    c.get("/api/rdp/sessions")
    with factory() as db:
        assert not _named(db, "manik")
        rows = db.scalars(select(RdpSession).where(RdpSession.client_name == "manik")).all()
        assert {r.client_device_id for r in rows} == {agent_id}
    assert _record_state(factory, record.id)[0] == "retired"


def test_old_session_from_a_reused_address_does_not_merge(env: tuple[TestClient, ExtraSessionsProvider, Any]) -> None:
    """DHCP gave the address of a PC last seen over RDP days ago to another PC that now has the agent."""
    c, provider, factory = env
    provider.extra = [("OLDPC", "10.88.6.20", "active")]
    c.get("/api/rdp/sessions")
    provider.extra = []
    c.get("/api/rdp/sessions")  # its session ends
    record = _record(factory, "OLDPC")
    old = utcnow() - timedelta(days=3)
    with factory() as db:
        for s in db.scalars(select(RdpSession).where(RdpSession.client_device_id == record.id)).all():
            s.logon_at, s.updated_at, s.ended_at = old - timedelta(hours=2), old, old
        db.commit()
    agent_id = _add_device(factory, "DESKTOP-NEW01", "10.88.6.20")
    c.get("/api/rdp/sessions")
    state, info = _record_state(factory, record.id)
    assert state != "retired" and "superseded_by" not in info
    with factory() as db:
        assert {d.id for d in _named(db, "OLDPC", "DESKTOP-NEW01")} == {record.id, agent_id}


def test_shared_address_does_not_merge(env: tuple[TestClient, ExtraSessionsProvider, Any]) -> None:
    """Two devices have the address (NAT, a shared or reused address): whose PC it is can't be told."""
    c, provider, factory = env
    provider.extra = [("RDP-ONLY-7", "10.88.7.7", "active")]
    c.get("/api/rdp/sessions")
    record = _record(factory, "RDP-ONLY-7")
    _add_device(factory, "DESKTOP-AAA", "10.88.7.7")
    _add_device(factory, "PRINTER-7", "10.88.7.7", source="manual", seen_ago=None)
    c.get("/api/rdp/sessions")
    state, info = _record_state(factory, record.id)
    assert state != "retired" and "superseded_by" not in info

    # An agent device not seen within 24 h doesn't count either (merged straight away here: the demo data would
    # mark the new device as seen at the next refresh).
    provider.extra = [("RDP-ONLY-8", "10.88.7.8", "active")]
    c.get("/api/rdp/sessions")
    stale = _record(factory, "RDP-ONLY-8")
    bbb = _add_device(factory, "DESKTOP-BBB", "10.88.7.8", seen_ago=timedelta(days=2))
    with factory() as db:
        assert merge_into_agents(db, utcnow()) == 0
        d = db.get(Device, bbb)
        assert d is not None
        d.last_seen_at = utcnow() - timedelta(hours=1)
        assert merge_into_agents(db, utcnow()) == 1  # seen an hour ago: the same PC
        db.commit()
    assert _record_state(factory, stale.id)[1]["superseded_by"] == bbb


def test_the_name_match_comes_before_the_address(env: tuple[TestClient, ExtraSessionsProvider, Any]) -> None:
    c, provider, factory = env
    provider.extra = [("NAMED-PC", "10.88.8.8", "active")]
    c.get("/api/rdp/sessions")
    record = _record(factory, "NAMED-PC")
    by_ip = _add_device(factory, "DESKTOP-CCC", "10.88.8.8")
    by_name = _add_device(factory, "named-pc", "10.88.9.9", state="pending")
    c.get("/api/rdp/sessions")
    state, info = _record_state(factory, record.id)
    assert state == "retired" and info["superseded_by"] == by_name != by_ip and MERGED_BY_KEY not in info


# ---- Request 104: who counts as a host, and a session never links to its own server ---------------------------------


def _ls(session_id: int, state: str, client: str | None) -> LiveSession:
    return LiveSession(
        session_id=session_id, username="u", state=state, logon_at=utcnow(), client_name=client, idle_seconds=5
    )


def test_pc_is_a_host_only_while_it_has_a_client_name_or_a_known_disconnected_session() -> None:
    pc = Device(id=7, hostname="PC-7", type="pc", state="approved", discovered_by="agent")
    logon = utcnow()
    known = RdpSession(server_id=7, session_id=3, logon_at=logon, state="active")
    console = LiveSession(session_id=3, username="u", state="active", logon_at=logon, client_name=None)
    # Back at the console: active (or idle) without a client name, even though the row is known -> not a host.
    assert session_hosts([pc], {7: [console]}, {7: [known]}) == []
    idle = LiveSession(session_id=3, username="u", state="idle", logon_at=logon, client_name="")
    assert session_hosts([pc], {7: [idle]}, {7: [known]}) == []
    # Disconnected: Windows dropped the client name, the known session stays.
    gone = LiveSession(session_id=3, username="u", state="disconnected", logon_at=logon, client_name=None)
    [(d, sessions)] = session_hosts([pc], {7: [gone]}, {7: [known]})
    assert d is pc and sessions == [gone]
    # A disconnected session that is not known yet does not make a host.
    assert session_hosts([pc], {7: [gone]}, {}) == []
    # A client name now: a hosted session, known or not.
    [(_, sessions)] = session_hosts([pc], {7: [_ls(4, "active", "LAPTOP-1")]}, {})
    assert len(sessions or []) == 1


def test_open_rows_of_a_pc_back_at_the_console_end(env: tuple[TestClient, ExtraSessionsProvider, Any]) -> None:
    c, _provider, factory = env
    with factory() as db:
        pc = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC01"))
        assert pc is not None
        pc_id = pc.id
        db.add(RdpSession(server_id=pc_id, session_id=2, logon_at=utcnow(), state="active", username="x"))
        db.commit()

    class Console(ExtraSessionsProvider):
        def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
            out = super().sessions(servers)
            for s in servers:
                if s.id == pc_id:
                    out[s.id] = [_ls(2, "active", None)]
            return out

    c.app.state.provider = Console()  # type: ignore[attr-defined]
    c.get("/api/rdp/sessions")
    with factory() as db:
        rows = db.scalars(select(RdpSession).where(RdpSession.server_id == pc_id)).all()
        assert rows and all(r.ended_at is not None for r in rows)


def test_session_never_links_to_its_own_server(env: tuple[TestClient, ExtraSessionsProvider, Any]) -> None:
    """A client name equal to the host's own name (or an old row that already points at its server) never links."""
    c, provider, factory = env
    with factory() as db:
        server = db.scalar(select(Device).where(Device.hostname == "HO-SR-RDP01"))
        assert server is not None
        server_id, server_ip = server.id, server.primary_ip
        db.add(
            RdpSession(
                server_id=server_id,
                session_id=7777,
                username="u",
                logon_at=utcnow() - timedelta(days=1),
                ended_at=utcnow() - timedelta(hours=20),
                state="disconnected",
                client_device_id=server_id,  # bad row from before the guard
            )
        )
        db.commit()
    provider.extra = [("HO-SR-RDP01", server_ip, "active"), ("ho-sr-rdp01", None, "idle")]
    c.get("/api/rdp/sessions")
    c.get("/api/rdp/sessions")
    with factory() as db:
        assert not db.scalars(select(RdpSession).where(RdpSession.client_device_id == RdpSession.server_id)).all()
        assert db.scalar(select(RdpSession).where(RdpSession.session_id == 7777)).client_device_id is None
        assert not [d for d in _named(db, "HO-SR-RDP01") if d.discovered_by == "rdp"]  # no record made for it
    for s in c.get("/api/rdp/sessions").json()["items"]:
        assert s["client_device_id"] != s["server_id"]


def test_rdp_only_record_is_not_merged_into_the_server_its_sessions_are_on(
    env: tuple[TestClient, ExtraSessionsProvider, Any],
) -> None:
    _c, _provider, factory = env
    with factory() as db:
        server = db.scalar(select(Device).where(Device.hostname == "HO-SR-RDP01"))
        assert server is not None
        rec = Device(
            device_key="RDP-HO-SR-RDP01",
            serial="RDP-HO-SR-RDP01",
            hostname="HO-SR-RDP01",
            type="rdp_client",
            state="pending",
            discovered_by="rdp",
        )
        db.add(rec)
        db.flush()
        db.add(
            RdpSession(
                server_id=server.id,
                session_id=8888,
                username="u",
                logon_at=utcnow(),
                state="active",
                client_device_id=rec.id,
            )
        )
        db.commit()
        assert merge_into_agents(db, utcnow()) == 0
        db.refresh(rec)
        assert rec.state != "retired"
        assert db.scalar(select(RdpSession).where(RdpSession.session_id == 8888)).client_device_id == rec.id
