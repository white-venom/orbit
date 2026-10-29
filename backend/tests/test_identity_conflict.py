"""A fake agent taking over a device (security review D1): the Zabbix sync never links a second host that
claims an existing device's key, never changes the MeshCentral link by itself, and an admin decides."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import branch_id, db_url_for, login, make_settings, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_zabbix import INVENTORY, item, make_transport

from app import device_identity as identity
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import Base, make_engine, make_sessionmaker
from app.main import create_app
from app.models import AuditLog, Device, DeviceIdentityClaim, Event
from app.providers.zabbix import ZabbixClient, sync_hosts

KEY = "KEY-PC-0001"


class World:
    """The fake Zabbix: hosts with their agent ping age, device key, IP and MeshCentral node id."""

    def __init__(self) -> None:
        self.hosts: dict[str, dict[str, Any]] = {}

    def add(
        self,
        hid: str,
        name: str,
        key: str = KEY,
        ip: str = "192.168.5.10",
        age: int = 30,
        mesh: str | None = None,
        version: str = "0.2.1",
        mac: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.hosts[hid] = {
            "name": name,
            "key": key,
            "ip": ip,
            "age": age,
            "mesh": mesh,
            "version": version,
            "mac": mac,
            "extra": extra or {},
        }

    def client(self) -> ZabbixClient:
        now = int(time.time())
        hosts = [{"hostid": h, "host": v["name"], "name": v["name"], "status": "0"} for h, v in self.hosts.items()]
        items: list[dict[str, Any]] = []
        for hid, v in self.hosts.items():
            inv = {**INVENTORY, "hostname": v["name"], "device_key": v["key"], "agent_version": v["version"]}
            inv.update(v.get("extra") or {})
            if v["mesh"]:
                inv["mesh_node_id"] = v["mesh"]
            mac = v.get("mac") or ""
            ips = [{"interface": "Ethernet", "ip": v["ip"], "prefix": 24, "mac": mac, "gateway": "192.168.5.1"}]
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
    engine = make_engine(db_url_for(tmp_path, "identity.db"))
    Base.metadata.create_all(engine)
    session = make_sessionmaker(engine)()
    yield session
    session.close()
    engine.dispose()


def events(db: Session, kind: str) -> list[Event]:
    return list(db.scalars(select(Event).where(Event.kind == kind).order_by(Event.id)))


def the_device(db: Session, key: str = KEY) -> Device:
    db.expire_all()
    d = db.scalar(select(Device).where(Device.device_key == key))
    assert d is not None
    return d


def approve(db: Session, d: Device, dtype: str = "pc") -> None:
    d.state, d.type = "approved", dtype
    db.commit()


# ---- Sync ------------------------------------------------------------------------------------------------------


def test_second_host_with_the_same_key_is_not_linked(db: Session) -> None:
    w = World()
    w.add("A", "HO-R1-PC05", ip="192.168.5.10", mesh="node//real")
    w.sync(db)
    d = the_device(db)
    assert (d.zabbix_host_id, d.primary_ip, d.mesh_node_id) == ("A", "192.168.5.10", "node//real")
    approve(db, d)

    w.add("B", "EVIL-PC", ip="192.168.5.66", mesh="node//evil", version="9.9.9")
    result = w.sync(db)
    assert result.conflicts == 1
    d = the_device(db)
    # Nothing from B: host, IPs, MeshCentral link, agent version, inventory.
    assert (d.zabbix_host_id, d.primary_ip, d.mesh_node_id, d.agent_version) == (
        "A",
        "192.168.5.10",
        "node//real",
        "0.2.1",
    )
    assert [i["ip"] for i in d.ips or []] == ["192.168.5.10"]
    assert d.state == "approved"
    dup = events(db, "duplicate_device")
    assert [(e.severity, e.title, e.device_id) for e in dup] == [
        ("critical", "Two agents claim to be HO-R1-PC05: HO-R1-PC05 and EVIL-PC", d.id)
    ]
    claim = db.scalar(select(DeviceIdentityClaim))
    assert claim is not None
    assert (claim.kind, claim.status, claim.zabbix_host_id, claim.host_name, claim.bound_host_id) == (
        "zabbix_host",
        "open",
        "B",
        "EVIL-PC",
        "A",
    )
    assert (claim.ips, claim.agent_version, claim.mesh_node_id) == (["192.168.5.66"], "9.9.9", "node//evil")
    assert claim.last_seen_at is not None

    # Every later sync: still one event, the facts are refreshed.
    w.hosts["B"]["ip"] = "192.168.5.67"
    w.sync(db)
    w.sync(db)
    assert len(events(db, "duplicate_device")) == 1
    db.expire_all()
    assert db.scalar(select(DeviceIdentityClaim.ips)) == ["192.168.5.67"]
    assert the_device(db).zabbix_host_id == "A"


def test_retired_device_is_not_taken_over_either(db: Session) -> None:
    w = World()
    w.add("A", "PC-A")
    w.sync(db)
    d = the_device(db)
    d.state = "retired"
    db.commit()
    w.add("B", "PC-B", age=10)
    assert w.sync(db).conflicts == 1
    assert the_device(db).zabbix_host_id == "A"


def test_pending_device_follows_a_reinstall_only_after_30_silent_minutes(db: Session) -> None:
    w = World()
    w.add("A", "OLD-NAME", ip="192.168.5.10")
    w.sync(db)
    assert the_device(db).state == "pending"

    # The old host still reports: the same conflict handling as for approved devices.
    w.add("B", "NEW-NAME", ip="192.168.5.20")
    w.hosts["A"]["age"] = 29 * 60
    w.sync(db)
    assert the_device(db).zabbix_host_id == "A"
    assert len(events(db, "duplicate_device")) == 1

    # Silent for 30+ minutes: a reinstall. The pending device follows the new host.
    w.hosts["A"]["age"] = 31 * 60
    w.sync(db)
    d = the_device(db)
    assert (d.zabbix_host_id, d.primary_ip) == ("B", "192.168.5.20")


def test_pending_device_follows_when_the_old_host_is_gone(db: Session) -> None:
    w = World()
    w.add("A", "OLD-NAME")
    w.sync(db)
    del w.hosts["A"]
    w.add("B", "NEW-NAME", ip="192.168.5.30")
    w.sync(db)
    assert the_device(db).zabbix_host_id == "B"
    assert events(db, "duplicate_device") == []


def test_mesh_node_id_is_set_once_and_a_change_waits_for_an_admin(db: Session) -> None:
    w = World()
    w.add("A", "PC-A")  # no MeshCentral agent yet
    w.sync(db)
    assert the_device(db).mesh_node_id is None
    w.hosts["A"]["mesh"] = "node//first"
    w.sync(db)
    assert the_device(db).mesh_node_id == "node//first"  # set automatically while empty

    w.hosts["A"]["mesh"] = "node//second"  # same host, new id (MeshCentral reinstalled, or someone else)
    w.sync(db)
    w.sync(db)
    d = the_device(db)
    assert d.mesh_node_id == "node//first"
    ev = events(db, "mesh_link_changed")
    assert len(ev) == 1 and ev[0].severity == "warning" and "PC-A" in ev[0].title
    claim = db.scalar(select(DeviceIdentityClaim).where(DeviceIdentityClaim.kind == "mesh_node"))
    assert claim is not None and (claim.mesh_node_id, claim.status, claim.zabbix_host_id) == (
        "node//second",
        "open",
        "A",
    )


def test_a_mesh_claim_closes_when_the_device_already_uses_that_node(db: Session) -> None:
    """O75 #9: the device got the reported node some other way (an admin, a repair, MeshCentral's own sync): the claim
    about that node means nothing any more and closes by itself."""
    w = World()
    w.add("A", "PC-A", mesh="node//first")
    w.sync(db)
    w.hosts["A"]["mesh"] = "node//second"
    w.sync(db)
    d = the_device(db)
    assert [c.mesh_node_id for c in identity.open_claims(db, d)] == ["node//second"]
    d.mesh_node_id = "node//second"
    db.commit()
    w.sync(db)
    d = the_device(db)
    assert identity.open_claims(db, d) == []
    claim = db.scalar(select(DeviceIdentityClaim).where(DeviceIdentityClaim.kind == "mesh_node"))
    assert claim is not None and claim.status == "accepted" and claim.resolved_by == "Orbit"


MAC = "AA:BB:CC:00:11:22"


def _count(db: Session) -> int:
    from sqlalchemy import func

    return int(db.scalar(select(func.count()).select_from(Device)) or 0)


def test_a_changed_device_key_with_the_same_mac_is_a_claim_not_a_silent_duplicate(db: Session) -> None:
    """O75 #8: the PC's key changed (a new board or a BIOS update): its new agent reports another key with the MAC
    address of an approved device. No second device; a claim on the approved one ("Use the new agent" / split)."""
    w = World()
    w.add("A", "HO-R1-PC05", mac=MAC)
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    w.hosts["A"]["age"] = 3600
    w.add("B", "HO-R1-PC05-0a1b2c", key="KEY-NEW", mac=MAC.lower().replace(":", "-"))
    result = w.sync(db)
    w.sync(db)
    assert _count(db) == 1 and result.conflicts == 1
    claims = identity.open_claims(db, the_device(db))
    assert [(c.host_id, c.second_pc) for c in claims] == [("B", True)]
    dup = events(db, "duplicate_device")
    assert len(dup) == 1 and "same MAC address" in dup[0].title and dup[0].device_id == d.id

    # "These are 2 different PCs": the other PC becomes its own device and binds to its own host B.
    from types import SimpleNamespace

    claim = db.get(DeviceIdentityClaim, claims[0].id)
    assert claim is not None
    new_id = identity._split(db, the_device(db), claim, SimpleNamespace(username="admin"))  # type: ignore[arg-type]
    claim.status = "ignored"
    db.commit()
    w.sync(db)
    other = db.get(Device, new_id)
    assert other is not None and other.zabbix_host_id == "B" and other.state == "pending"
    assert the_device(db).zabbix_host_id == "A"


def test_a_changed_key_with_the_same_bios_serial_is_a_claim_after_the_key_arrives(db: Session) -> None:
    """O75 #8: the placeholder device made before the inventory arrived leaves Pending once the key shows it is the
    approved PC's hardware (same real BIOS serial)."""
    real = {"bios_serial": "SN-12345", "bios_serial_is_placeholder": False}
    w = World()
    w.add("A", "HO-R1-PC05", extra=real)
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    w.add("B", "PC-NEW-NAME", key="", extra=real)  # inventory not there yet: a placeholder on Pending
    w.sync(db)
    assert _count(db) == 2
    w.hosts["B"]["key"] = "KEY-NEW"
    w.sync(db)
    w.sync(db)
    placeholder = db.scalar(select(Device).where(Device.device_key.like("ZABBIX-%")))
    assert placeholder is not None and placeholder.state == "retired" and placeholder.zabbix_host_id is None
    assert [c.host_id for c in identity.open_claims(db, the_device(db))] == ["B"]
    assert len(events(db, "duplicate_device")) == 1 and "same BIOS serial" in events(db, "duplicate_device")[0].title


def test_the_same_windows_name_alone_still_makes_a_new_pending_device(db: Session) -> None:
    """Request 122: two PCs may share a Windows name; only the MAC or a real serial points at a changed key."""
    w = World()
    w.add("A", "HO-R1-PC05", mac=MAC)
    w.sync(db)
    approve(db, the_device(db))
    w.add("B", "HO-R1-PC05-0a1b2c", key="KEY-OTHER", mac="AA:BB:CC:99:99:99")
    w.sync(db)
    assert _count(db) == 2 and the_device(db, "KEY-OTHER").state == "pending"
    assert events(db, "duplicate_device") == []


def test_ip_change_of_an_open_rdp_target_raises_one_info_event(db: Session) -> None:
    w = World()
    w.add("A", "HO-SR-RDP03", ip="192.168.5.30")
    w.add("P", "HO-R1-PC09", key="KEY-PC-9", ip="192.168.5.90")
    w.sync(db)
    approve(db, the_device(db), "rdp_server")
    approve(db, the_device(db, "KEY-PC-9"), "pc")

    w.hosts["A"]["ip"] = "192.168.5.31"  # DHCP: IPs keep following the bound host
    w.hosts["P"]["ip"] = "192.168.5.91"
    w.sync(db)
    w.sync(db)
    assert the_device(db).primary_ip == "192.168.5.31"
    assert the_device(db, "KEY-PC-9").primary_ip == "192.168.5.91"
    assert [(e.severity, e.title) for e in events(db, "ip_changed")] == [
        ("info", "HO-SR-RDP03: IP changed from 192.168.5.30 to 192.168.5.31")
    ]


# ---- Admin decision (API) ---------------------------------------------------------------------------------------


@pytest.fixture
def app_client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(make_settings(tmp_path)), base_url="http://testserver") as c:
        assert login(c).status_code == 200
        yield c


def _demo_device(c: TestClient, hostname: str, world: World, hid: str) -> tuple[int, Session]:
    """Bind a demo device to fake Zabbix host `hid`, so the fake world can claim its key."""
    db: Session = c.app.state.sessionmaker()  # type: ignore[attr-defined]
    d = db.scalar(select(Device).where(Device.hostname == hostname))
    assert d is not None
    d.zabbix_host_id, d.mesh_node_id, d.primary_ip = hid, "node//real", "192.168.5.10"
    db.commit()
    world.add(hid, hostname, key=d.device_key, ip="192.168.5.10", mesh="node//real")
    return d.id, db


def test_admin_decides_keep_move_and_accept_mesh(app_client: TestClient) -> None:
    c = app_client
    w = World()
    dev_id, db = _demo_device(c, "BR1-R1-PC01", w, "A1")
    key = w.hosts["A1"]["key"]
    w.add("B1", "EVIL-PC", key=key, ip="192.168.5.66", mesh="node//evil")
    w.sync(db)

    detail = c.get(f"/api/devices/{dev_id}").json()
    [claim] = detail["identity_claims"]
    assert claim | {"id": 0, "first_seen_at": "", "last_seen_at": ""} == {
        "id": 0,
        "kind": "zabbix_host",
        "severity": "critical",
        "host_id": "B1",
        "host_name": "EVIL-PC",
        "bound_host_id": "A1",
        "bound_host_name": "BR1-R1-PC01",
        "ips": ["192.168.5.66"],
        "agent_version": "0.2.1",
        "mesh_node_id": "node//evil",
        "current_mesh_node_id": "node//real",
        "first_seen_at": "",
        "last_seen_at": "",
        "os_family": None,
        "current_os_family": None,
        "second_pc": False,  # another host with this device's own key: not a second PC (request 122)
    }
    url = f"/api/devices/{dev_id}/identity"

    # Seen by staff with devices.view; only devices.manage (in scope) may decide.
    br1 = branch_id(c, "BR1")
    viewer = staff_client(c, "viewer", ["devices.view"], {"all": False, "branch_ids": [br1]})
    assert len(viewer.get(f"/api/devices/{dev_id}").json()["identity_claims"]) == 1
    assert viewer.post(url, json={"action": "keep"}).json()["code"] == "forbidden"

    # Step-up; a choice that fits no open alert is refused first.
    assert c.post(url, json={"action": "accept_mesh"}).json()["code"] == "no_identity_claim"
    r = c.post(url, json={"action": "keep"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200

    # keep: the claim is ignored for good (no new event on the next syncs).
    r = c.post(url, json={"action": "keep", "claim_id": claim["id"]})
    assert r.status_code == 200 and r.json()["identity_claims"] == []
    w.sync(db)
    assert len(events(db, "duplicate_device")) == 1
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "device.identity_keep")).all()
    assert len(audit) == 1 and audit[0].detail["claim"]["host_name"] == "EVIL-PC"

    # A real reinstall under a new name: move.
    w.add("C1", "BR1-R1-PC01-NEW", key=key, ip="192.168.5.11", mesh="node//new")
    w.sync(db)
    assert len(events(db, "duplicate_device")) == 2
    [claim] = c.get(f"/api/devices/{dev_id}").json()["identity_claims"]
    r = c.post(url, json={"action": "move"})
    assert r.status_code == 200
    body = r.json()
    assert (body["zabbix_host_id"], body["primary_ip"], body["remote"]["mesh_node_id"]) == (
        "C1",
        "192.168.5.11",
        "node//new",
    )
    assert body["identity_claims"] == []
    move = db.scalars(select(AuditLog).where(AuditLog.action == "device.identity_move")).one()
    assert move.detail["from_zabbix_host_id"] == "A1" and move.detail["from_mesh_node_id"] == "node//real"
    # The old host (still in Zabbix) raises nothing more; the device now follows C1.
    w.hosts["C1"]["ip"] = "192.168.5.12"
    w.sync(db)
    w.sync(db)
    assert len(events(db, "duplicate_device")) == 2
    db.expire_all()
    assert c.get(f"/api/devices/{dev_id}").json()["primary_ip"] == "192.168.5.12"

    # MeshCentral reinstalled on it: a warning, then accept_mesh.
    w.hosts["C1"]["mesh"] = "node//newer"
    w.sync(db)
    [mesh] = c.get(f"/api/devices/{dev_id}").json()["identity_claims"]
    assert (mesh["kind"], mesh["severity"], mesh["mesh_node_id"]) == ("mesh_node", "warning", "node//newer")
    assert c.post(url, json={"action": "move"}).json()["code"] == "no_identity_claim"
    r = c.post(url, json={"action": "accept_mesh"})
    assert r.status_code == 200 and r.json()["remote"]["mesh_node_id"] == "node//newer"
    assert r.json()["identity_claims"] == []
    db.close()


def test_resolution_needs_manage_scope(app_client: TestClient) -> None:
    c = app_client
    w = World()
    dev_id, db = _demo_device(c, "HO-R1-PC01", w, "A2")
    w.add("B2", "EVIL-2", key=w.hosts["A2"]["key"], ip="192.168.5.77")
    w.sync(db)
    db.close()
    br1 = branch_id(c, "BR1")
    other = staff_client(c, "br1mgr", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [br1]})
    assert other.post("/api/auth/step-up", json={"password": "staff-password-2"}).status_code == 200
    assert other.post(f"/api/devices/{dev_id}/identity", json={"action": "keep"}).status_code == 404


def test_use_the_new_agent_drops_the_pending_placeholder_of_that_host(app_client: TestClient) -> None:
    """Live 24 Oct 2026: a repair reinstalled PC Helper under a new Zabbix name; the first sync (no key yet) made a
    Pending "ZABBIX-<name>" placeholder; "Use the new agent" moved the PC to that host but the placeholder stayed."""
    c = app_client
    w = World()
    dev_id, db = _demo_device(c, "HO-R1-PC02", w, "A3")
    key = w.hosts["A3"]["key"]
    w.add("C3", "HO-R1-PC02-da5169", key="", ip="192.168.5.12")  # the new host, before its inventory has the key
    w.sync(db)
    ph = db.scalar(select(Device).where(Device.device_key == "ZABBIX-HO-R1-PC02-da5169"))
    assert ph is not None and ph.state == "pending" and ph.zabbix_host_id == "C3"
    ph_id = ph.id
    w.hosts["C3"]["key"] = key  # the key arrives: a claim on the PC, the placeholder still waits on Pending
    w.sync(db)
    assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    r = c.post(f"/api/devices/{dev_id}/identity", json={"action": "move"})
    assert r.status_code == 200 and r.json()["zabbix_host_id"] == "C3"
    db.expire_all()
    assert db.get(Device, ph_id) is None
    move = db.scalar(select(AuditLog).where(AuditLog.action == "device.identity_move"))
    assert move is not None and move.detail["dropped_placeholders"] == ["HO-R1-PC02-da5169"]
    drop = db.scalar(select(AuditLog).where(AuditLog.action == "device.placeholder_dropped"))
    assert drop is not None and drop.target_id == dev_id and drop.detail["placeholder_id"] == ph_id
    # Later syncs: still one device for the PC, nothing new on Pending.
    w.sync(db)
    db.expire_all()
    assert db.scalars(select(Device).where(Device.zabbix_host_id == "C3")).all() == [db.get(Device, dev_id)]
    db.close()


def test_the_sync_drops_a_placeholder_left_on_an_approved_device_s_host(db: Session) -> None:
    """The live leftover (moved before this fix): the next sync removes it; a new PC still lands on Pending."""
    w = World()
    w.add("A", "HO-R1-PC05")
    w.sync(db)
    d = the_device(db)
    approve(db, d)
    db.add(
        Device(
            hostname="HO-R1-PC05-da5169",
            device_key="ZABBIX-HO-R1-PC05-da5169",
            serial="",
            state="pending",
            discovered_by="agent",
            type="pc",
            zabbix_host_id="A",
        )
    )
    db.commit()
    w.add("N", "NEW-PC", key="KEY-NEW-0001", ip="192.168.5.30")
    result = w.sync(db)
    db.expire_all()
    assert db.scalar(select(Device).where(Device.device_key == "ZABBIX-HO-R1-PC05-da5169")) is None
    assert result.leftovers_retired >= 1
    assert the_device(db).state == "approved" and the_device(db).zabbix_host_id == "A"
    assert the_device(db, "KEY-NEW-0001").state == "pending"


def test_a_pending_placeholder_of_an_approved_pc_can_not_be_approved(app_client: TestClient) -> None:
    """Request 169 (live 26 Oct 2026): PRIYANSHU-IT-da5169 was approved from Pending next to PRIYANSHU-IT."""
    c = app_client
    w = World()
    dev_id, db = _demo_device(c, "HO-R1-PC03", w, "A4")
    twin = Device(
        hostname="HO-R1-PC03-da5169",
        device_key="ZABBIX-HO-R1-PC03-da5169",
        serial="",
        state="pending",
        discovered_by="agent",
        type="pc",
        zabbix_host_id="A4",
    )
    db.add(twin)
    db.commit()
    twin_id = twin.id
    room = db.get(Device, dev_id).room_id
    r = c.post(f"/api/devices/{twin_id}/approve", json={"room_id": room})
    assert r.status_code == 409 and r.json()["code"] == "same_pc"
    assert "HO-R1-PC03, already in Orbit" in r.json()["detail"]
    r = c.post("/api/devices/approve-bulk", json={"ids": [twin_id], "room_id": room})
    assert r.status_code == 200 and r.json()["skipped"] == [{"id": twin_id, "reason": "same_pc"}]
    db.expire_all()
    assert db.get(Device, twin_id).state == "pending"
    db.close()
