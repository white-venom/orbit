"""Lab bug L10: a PC copied from a disk image with Orbit installed carries the original PC's Orbit identity (Zabbix
HostMetadata key, update identity, MeshCentral node id). Orbit must never merge the two PCs:
- the Zabbix sync never lets a second PC on the same host (same Windows name) overwrite the device (no serial flip);
- an update identity that another device already has is refused (409 identity_in_use) with one warning;
- a MeshCentral node id another device already uses is never linked by itself;
- a PC whose agent reports copied_from shows on Pending as "Copy of <original>? ...", without a room suggestion."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import db_url_for, login, make_settings
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_zabbix import INVENTORY, item, make_transport

from app import agent_updates as au
from app import setup as st
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import Base, make_engine, make_sessionmaker
from app.models import AgentUpdateStatus, AuditLog, Branch, Device, DeviceIdentityClaim, Event, InstallCode, Room, User
from app.providers.demo import DemoProvider
from app.providers.zabbix import ZabbixClient, sync_hosts
from app.timeutil import utcnow
from app.views import summaries

ORIGINAL = "KEY-LAB-02"
COPY = "KEY-LAB-04"


class World:
    """A fake Zabbix: hosts with their agent ping age, device key, IP, MeshCentral node id and extra inventory."""

    def __init__(self) -> None:
        self.hosts: dict[str, dict[str, Any]] = {}

    def add(self, hid: str, name: str, key: str, ip: str = "10.0.2.15", mesh: str | None = None, **extra: Any) -> None:
        self.hosts[hid] = {"name": name, "key": key, "ip": ip, "age": 30, "mesh": mesh, "extra": extra}

    def client(self) -> ZabbixClient:
        now = int(time.time())
        hosts = [{"hostid": h, "host": v["name"], "name": v["name"], "status": "0"} for h, v in self.hosts.items()]
        items: list[dict[str, Any]] = []
        for hid, v in self.hosts.items():
            inv = {**INVENTORY, "hostname": v["name"], "device_key": v["key"], "agent_version": "0.3.0", **v["extra"]}
            if v["mesh"]:
                inv["mesh_node_id"] = v["mesh"]
            ips = [{"interface": "Ethernet", "ip": v["ip"], "prefix": 24, "mac": "", "gateway": "10.0.2.2"}]
            items += [
                item(hid, "agent.ping", "1", clock=now - v["age"], value_type=3),
                item(hid, "orbit.inventory", inv, clock=now - v["age"]),
                item(hid, "orbit.ips", ips, clock=now - v["age"]),
            ]
        handlers = {
            "host.get": lambda p: hosts,
            "item.get": lambda p: [i for i in items if not p.get("hostids") or i["hostid"] in p["hostids"]],
        }
        return ZabbixClient("http://zabbix.local/zabbix", "T", transport=make_transport(handlers, []))

    def sync(self, db: Session) -> Any:
        return sync_hosts(db, self.client())


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(db_url_for(tmp_path, "copied.db"))
    Base.metadata.create_all(engine)
    session = make_sessionmaker(engine)()
    yield session
    session.close()
    engine.dispose()


def by_key(db: Session, key: str) -> Device | None:
    db.expire_all()
    return db.scalar(select(Device).where(Device.device_key == key))


def copied_events(db: Session) -> list[Event]:
    return list(db.scalars(select(Event).where(Event.kind == "copied_pc").order_by(Event.id)))


# ---- Zabbix sync -------------------------------------------------------------------------------------------------


def test_a_copy_with_the_same_windows_name_never_overwrites_the_device(db: Session) -> None:
    """LAB-04 (a clone of LAB-02) runs with the same Windows name, so both agents report into ONE Zabbix host. Before:
    the device's serial flipped to the clone's. Now nothing of the clone is used and one warning is raised."""
    w = World()
    w.add("H", "ORBIT-LAB-02", ORIGINAL, ip="10.0.2.15", mesh="node//lab02")
    w.sync(db)
    d = by_key(db, ORIGINAL)
    assert d is not None
    d.state = "approved"
    db.commit()

    # The clone's inventory arrives through the same host.
    w.hosts["H"].update(key=COPY, ip="10.0.2.99", mesh="node//lab04")
    w.hosts["H"]["extra"] = {"copied_from": ORIGINAL}
    for _ in range(3):
        assert w.sync(db).conflicts == 1
    d = by_key(db, ORIGINAL)
    assert d is not None
    assert (d.serial, d.device_key, d.primary_ip, d.mesh_node_id) == (ORIGINAL, ORIGINAL, "10.0.2.15", "node//lab02")
    assert by_key(db, COPY) is None  # never merged, never a second device on the same host
    [ev] = copied_events(db)
    assert ev.severity == "warning" and ev.device_id == d.id
    assert ev.title.startswith("Possible copied PC: a second PC reports as ORBIT-LAB-02 (serial KEY-LAB-04)")
    claim = db.scalar(select(DeviceIdentityClaim).where(DeviceIdentityClaim.device_id == d.id))
    assert claim is not None and (claim.kind, claim.status, claim.claim_key) == (
        "zabbix_host",
        "open",
        "H#key=KEY-LAB-04",
    )
    assert claim.ips == ["10.0.2.99"] and claim.mesh_node_id == "node//lab04"
    assert db.scalar(select(Event.id).where(Event.kind == "mesh_link_changed")) is None

    # The original reports again: the device follows it as before.
    w.hosts["H"].update(key=ORIGINAL, ip="10.0.2.16", mesh="node//lab02")
    w.hosts["H"]["extra"] = {}
    assert w.sync(db).conflicts == 0
    d = by_key(db, ORIGINAL)
    assert d is not None and (d.serial, d.primary_ip) == (ORIGINAL, "10.0.2.16")
    assert len(copied_events(db)) == 1


def test_a_renamed_copy_lands_on_pending_with_a_copy_note_and_never_takes_the_mesh_link(db: Session) -> None:
    w = World()
    w.add("H", "ORBIT-LAB-02", ORIGINAL, mesh="node//lab02")
    w.sync(db)
    orig = by_key(db, ORIGINAL)
    assert orig is not None
    orig.state, orig.alias = "approved", "Lab PC 2"
    db.commit()

    # The clone got its own name: its own Zabbix host. Its Mesh agent was not renewed yet (the original's node id).
    w.add("H4", "ORBIT-LAB-04", COPY, ip="10.0.2.44", mesh="node//lab02", copied_from=ORIGINAL)
    w.sync(db)
    copy = by_key(db, COPY)
    assert copy is not None and copy.state == "pending" and copy.zabbix_host_id == "H4"
    assert copy.mesh_node_id is None  # never the original's remote control link
    assert by_key(db, ORIGINAL).mesh_node_id == "node//lab02"  # type: ignore[union-attr]
    mesh = db.scalar(select(DeviceIdentityClaim).where(DeviceIdentityClaim.device_id == copy.id))
    assert mesh is not None and (mesh.kind, mesh.mesh_node_id) == ("mesh_node", "node//lab02")
    [ev] = list(db.scalars(select(Event).where(Event.kind == "mesh_link_changed")))
    assert ev.title.startswith("Possible copied PC: ORBIT-LAB-04 reports the remote control link of Lab PC 2")
    assert copy.hardware is not None and copy.hardware["copied_from"] == ORIGINAL

    [(_, _, s)] = summaries(db, DemoProvider(), [copy])
    assert (s.placement_note, s.suggested_room_id) == ("Copy of Lab PC 2? Its Orbit identity is being renewed", None)

    # The clone's agent renewed its identity and its Mesh agent: the new node id is linked, the note says so.
    w.hosts["H4"]["mesh"] = "node//lab04"
    w.hosts["H4"]["extra"] = {"copied_from": ORIGINAL, "identity_renewed": True}
    w.sync(db)
    copy = by_key(db, COPY)
    assert copy is not None and copy.mesh_node_id == "node//lab04"
    [(_, _, s)] = summaries(db, DemoProvider(), [copy])
    assert s.placement_note == "Copy of Lab PC 2? Its Orbit identity was renewed"

    # After approval the note goes (Pending only); a copy of an unknown PC says so.
    copy.hardware = {**copy.hardware, "copied_from": "KEY-GONE"}  # type: ignore[dict-item]
    db.commit()
    [(_, _, s)] = summaries(db, DemoProvider(), [copy])
    assert s.placement_note == "Copy of another PC? Its Orbit identity was renewed"
    copy.state = "approved"
    db.commit()
    [(_, _, s)] = summaries(db, DemoProvider(), [copy])
    assert s.placement_note is None


def test_a_retired_device_lets_its_host_go_to_the_other_pc(db: Session) -> None:
    w = World()
    w.add("H", "SALES-PC-1", ORIGINAL)
    w.sync(db)
    old = by_key(db, ORIGINAL)
    assert old is not None
    old.state = "retired"
    db.commit()
    w.hosts["H"]["key"] = COPY  # another PC got the same Windows name later
    assert w.sync(db).created == 1
    new = by_key(db, COPY)
    assert new is not None and new.state == "pending" and new.zabbix_host_id == "H"
    old = by_key(db, ORIGINAL)
    assert old is not None and old.state == "retired" and old.zabbix_host_id is None and old.serial == ORIGINAL


def test_placeholder_keys_still_get_their_first_inventory(db: Session) -> None:
    w = World()
    w.add("P", "DESKTOP-NEW", "")  # registered, no inventory yet
    w.sync(db)
    w.hosts["P"]["key"] = "KEY-NEW-1"
    w.sync(db)
    d = by_key(db, "KEY-NEW-1")
    assert d is not None and d.zabbix_host_id == "P" and copied_events(db) == []


# ---- Orbit Setup enroll (identity already bound to another device) ---------------------------------------------------


def _code(db: Session) -> tuple[InstallCode, Room]:
    b = Branch(name="Head Office", code="HO", is_head_office=True)
    db.add(b)
    db.flush()
    room = Room(branch_id=b.id, name="Lab", code="LAB")
    db.add(room)
    db.add(User(username="boss", role="super_admin", password_hash="x", permissions=[], scope={}))
    code = InstallCode(
        code_hash=st.hash_code("K7P4QXM2"),
        hint="M2",
        label="lab",
        max_uses=5,
        uses=0,
        expires_at=utcnow() + timedelta(hours=1),
        created_by="boss",
    )
    db.add(code)
    db.commit()
    return code, room


def _enroll(db: Session, code: InstallCode, room: Room, key: str, identity: str) -> st.EnrollResult:
    result = st.enroll(
        db,
        code,
        device_key=key,
        identity=identity,
        hostname="ORBIT-LAB-04",
        room=room,
        details={"alias": "Clone"},
        consent_name="Asha",
        now=utcnow(),
    )
    db.commit()
    return result


def test_enroll_with_the_identity_of_another_device_is_refused(db: Session) -> None:
    code, room = _code(db)
    w = World()
    w.add("H", "ORBIT-LAB-02", ORIGINAL)
    w.sync(db)
    orig = by_key(db, ORIGINAL)
    assert orig is not None
    shared = st.identity_hash("ab" * 32)
    db.add(AgentUpdateStatus(device_id=orig.id, secret_hash=shared, checks=1, last_ip=""))
    db.commit()

    # The clone (no device yet, or a pending one without identity) enrolls with the original's identity.
    with pytest.raises(st.IdentityInUseError) as err:
        _enroll(db, code, room, COPY, shared)
    db.rollback()
    assert (err.value.status, err.value.code, err.value.other_id) == (409, "identity_in_use", orig.id)
    w.add("H4", "ORBIT-LAB-04", COPY)
    w.sync(db)
    copy = by_key(db, COPY)
    assert copy is not None
    with pytest.raises(st.IdentityInUseError):
        _enroll(db, code, room, COPY, shared)
    db.rollback()
    assert db.scalar(select(InstallCode.uses)) == 0  # nothing counted
    assert st.device_identity(db, copy) is None  # never claimed

    # The original itself, and the clone with its own new identity, are fine.
    assert _enroll(db, code, room, ORIGINAL, shared).state == "pending"
    assert _enroll(db, code, room, COPY, st.identity_hash("cd" * 32)).state == "pending"
    db.expire_all()
    assert st.device_identity(db, copy) == st.identity_hash("cd" * 32)


def test_a_waiting_enrollment_from_a_copy_is_never_applied(db: Session) -> None:
    """An enrollment sent before the shared identity was bound elsewhere: the sync must not claim it for the copy."""
    code, room = _code(db)
    shared = st.identity_hash("ab" * 32)
    assert _enroll(db, code, room, COPY, shared).state == "waiting"
    w = World()
    w.add("H", "ORBIT-LAB-02", ORIGINAL)
    w.sync(db)
    orig = by_key(db, ORIGINAL)
    assert orig is not None
    db.add(AgentUpdateStatus(device_id=orig.id, secret_hash=shared, checks=1, last_ip=""))
    db.commit()
    w.add("H4", "ORBIT-LAB-04", COPY)
    w.sync(db)
    copy = by_key(db, COPY)
    assert copy is not None and copy.alias is None and st.device_identity(db, copy) is None
    [ev] = copied_events(db)
    assert (
        ev.device_id == copy.id
        and ev.title == "Possible copied PC: ORBIT-LAB-04 uses the Orbit identity of ORBIT-LAB-02"
    )
    w.sync(db)
    assert len(copied_events(db)) == 1


# ---- the updater's check-in (API) -----------------------------------------------------------------------------------


@pytest.fixture
def app_client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app_for(tmp_path), base_url="http://testserver") as c:
        assert login(c).status_code == 200
        assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
        yield c


def create_app_for(tmp_path: Path) -> Any:
    from app.main import create_app

    return create_app(make_settings(tmp_path, agent_packages_dir=str(tmp_path / "packages")))


def two_pcs(c: TestClient) -> tuple[Device, Device]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        pcs = [d for d in au.agent_devices(db) if d.type == "pc" and d.state == "approved"]
        for d in pcs[:2]:
            db.expunge(d)
        return pcs[0], pcs[1]


def agent(secret: str) -> dict[str, str]:
    return {"Authorization": "Orbit-Agent " + secret}


def test_update_check_with_the_identity_of_another_device_is_refused(app_client: TestClient) -> None:
    c = app_client
    a, b = two_pcs(c)
    shared = agent("ab" * 32)
    check = "/api/agent/update-check"
    assert c.get(check, params={"device_key": a.device_key, "version": "0.2.6"}, headers=shared).status_code == 200

    # The copy (b's key, a's identity): refused, with one warning however often it asks.
    for _ in range(3):
        r = c.get(check, params={"device_key": b.device_key, "version": "0.2.6"}, headers=shared)
        assert r.status_code == 409 and r.json()["code"] == "identity_in_use"
    rep = {"device_key": b.device_key, "version": "0.2.6", "status": "updated"}
    assert c.post("/api/agent/report", json=rep, headers=shared).status_code == 409
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        evs = list(db.scalars(select(Event).where(Event.kind == "copied_pc")))
        assert [(e.severity, e.device_id) for e in evs] == [("warning", b.id)]
        assert evs[0].title == f"Possible copied PC: {b.hostname} uses the Orbit identity of {a.alias or a.hostname}"
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == b.id))
        assert row is None or row.secret_hash is None  # nothing claimed

    # The original keeps working; the copy with its own new identity (agent 0.3.0 renews it) is accepted.
    assert c.get(check, params={"device_key": a.device_key, "version": "0.2.6"}, headers=shared).status_code == 200
    own = agent("cd" * 32)
    assert c.get(check, params={"device_key": b.device_key, "version": "0.3.0"}, headers=own).status_code == 200


def test_use_the_new_agent_takes_over_the_new_hardware_key(app_client: TestClient) -> None:
    """A second PC on the device's own host: "Keep current" ignores it for good; "Use the new agent" (a new mainboard
    under the old disk) gives the device the new key, so the next syncs follow it."""
    c = app_client
    w = World()
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == "BR1-R1-PC01"))
        assert d is not None
        d.zabbix_host_id, d.mesh_node_id = "A1", "node//old"
        db.commit()
        dev_id, old_key = d.id, d.device_key
        w.add("A1", "BR1-R1-PC01", old_key, ip="192.168.5.10", mesh="node//old")
        w.sync(db)
        w.hosts["A1"].update(key="NEW-BOARD-1", ip="192.168.5.11", mesh="node//new")
        w.sync(db)
    [claim] = c.get(f"/api/devices/{dev_id}").json()["identity_claims"]
    assert (claim["kind"], claim["host_id"]) == ("zabbix_host", "A1")
    assert claim["host_name"] == "BR1-R1-PC01 (other hardware: NEW-BOARD-1)"
    r = c.post(f"/api/devices/{dev_id}/identity", json={"action": "move", "claim_id": claim["id"]})
    assert r.status_code == 200, r.text
    assert (r.json()["primary_ip"], r.json()["remote"]["mesh_node_id"]) == ("192.168.5.11", "node//new")
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        moved = db.get(Device, dev_id)
        assert moved is not None and moved.device_key == "NEW-BOARD-1"
        audit = db.scalars(select(AuditLog).where(AuditLog.action == "device.identity_move")).one()
        assert audit.detail["from_device_key"] == old_key
        w.hosts["A1"]["ip"] = "192.168.5.12"
        assert w.sync(db).conflicts == 0
        db.expire_all()
        assert db.get(Device, dev_id).primary_ip == "192.168.5.12"  # type: ignore[union-attr]
