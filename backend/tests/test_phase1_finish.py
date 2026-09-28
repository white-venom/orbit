"""Phase 1 finish: networks from agent IPs, network add/remove rules, ignore/restore unknown devices,
approve an unknown device as a printer, and the "not reported" security device filter."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import branch_id, db_url_for, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_zabbix import INVENTORY, item, make_transport

from app.agent_networks import ensure_agent_networks, subnet_of
from app.db import Base, make_engine, make_sessionmaker
from app.discovery import HostFind, RunStats, apply_finds
from app.models import AuditLog, Branch, Device, Network, Room
from app.providers.zabbix import ZabbixClient, sync_hosts
from app.timeutil import utcnow


def _ip(
    ip: str, prefix: int = 24, interface: str = "Ethernet", gateway: str | None = None, **extra: Any
) -> dict[str, Any]:
    return {"interface": interface, "ip": ip, "prefix": prefix, "mac": "", "gateway": gateway, "dhcp": False, **extra}


# ---- Which addresses describe an office subnet -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (_ip("192.168.20.15"), "192.168.20.0/24"),
        (_ip("10.40.3.9", 16), "10.40.0.0/16"),
        (_ip("172.20.1.5", 30), "172.20.1.4/30"),
        (_ip("169.254.10.20", 16), None),  # APIPA / link-local
        (_ip("127.0.0.1", 8), None),  # loopback
        (_ip("8.8.8.8"), None),  # public
        (_ip("100.64.1.2", 10), None),  # CGNAT (Tailscale)
        (_ip("192.168.20.15", 32), None),  # host route, no subnet
        (_ip("10.0.0.1", 6), None),  # absurdly large
        (_ip("fd00::5", 64), None),  # IPv6 is not listed
        (_ip("10.212.134.200", interface="Ethernet 3", description="Fortinet SSL VPN Virtual Ethernet Adapter"), None),
        (_ip("10.8.0.6", interface="OpenVPN TAP-Windows6"), None),
        (_ip("172.29.64.1", 20, interface="vEthernet (Default Switch)"), None),
        (_ip("172.24.16.1", 20, interface="vEthernet (WSL)"), None),
        (_ip("192.168.56.1", interface="VirtualBox Host-Only Network"), None),
        (_ip("10.6.0.2", interface="wg0"), None),
        (_ip("192.168.5.67", interface="vEthernet (Orbit external)"), "192.168.5.0/24"),  # a real LAN on Hyper-V
        ({"ip": "not-an-ip", "prefix": 24}, None),
        ("junk", None),
    ],
)
def test_subnet_of(entry: Any, expected: str | None) -> None:
    net = subnet_of(entry)
    assert (str(net) if net else None) == expected


# ---- ensure_agent_networks on a bare database -------------------------------------------------------------------


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(db_url_for(tmp_path, "nets.db"))
    Base.metadata.create_all(engine)
    session = make_sessionmaker(engine)()
    yield session
    session.close()
    engine.dispose()


def _layout(db: Session) -> dict[str, Room]:
    rooms: dict[str, Room] = {}
    for code in ("HO", "BR1"):
        b = Branch(name=code, code=code)
        db.add(b)
        db.flush()
        r = Room(branch_id=b.id, name="R1", code="R1")
        db.add(r)
        db.flush()
        rooms[code] = r
    return rooms


def _agent(db: Session, name: str, room: Room | None, *ips: dict[str, Any], **kw: Any) -> Device:
    d = Device(
        device_key=f"K-{name}",
        serial=f"K-{name}",
        hostname=name,
        type="pc",
        state="approved" if room else "pending",
        room_id=room.id if room else None,
        discovered_by=kw.pop("discovered_by", "agent"),
        primary_ip=ips[0]["ip"] if ips else None,
        ips=list(ips),
        **kw,
    )
    db.add(d)
    db.flush()
    return d


def _nets(db: Session) -> dict[str, Network]:
    return {n.cidr: n for n in db.scalars(select(Network)).all()}


def test_ensure_agent_networks_creates_rows_with_branch_and_gateway(db: Session) -> None:
    rooms = _layout(db)
    _agent(db, "HO-R1-PC01", rooms["HO"], _ip("192.168.20.11", gateway="192.168.20.1"))
    _agent(db, "HO-R1-PC02", rooms["HO"], _ip("192.168.20.12", gateway="192.168.20.1"), _ip("169.254.3.4", 16))
    _agent(db, "PENDING-PC", None, _ip("192.168.20.13", gateway="192.168.20.254"))  # no room: no branch vote
    # A subnet used by two branches: no branch.
    _agent(db, "HO-R1-PC03", rooms["HO"], _ip("10.50.0.5"))
    _agent(db, "BR1-R1-PC01", rooms["BR1"], _ip("10.50.0.6"))
    # A VPN adapter and a scan-found device are ignored.
    _agent(db, "HO-R1-PC04", rooms["HO"], _ip("10.212.134.9", description="FortiClient VPN adapter"))
    _agent(db, "SCAN-1", None, _ip("192.168.99.9", interface="scan"), discovered_by="scan")
    # A gateway outside the subnet is not taken.
    _agent(db, "BR1-R1-PC02", rooms["BR1"], _ip("10.60.1.5", gateway="10.99.0.1"))

    assert ensure_agent_networks(db) == 3
    nets = _nets(db)
    assert set(nets) == {"192.168.20.0/24", "10.50.0.0/24", "10.60.1.0/24"}
    n = nets["192.168.20.0/24"]
    assert (n.source, n.purpose, n.name, n.vlan) == ("agent", "unknown", None, None)
    assert n.gateway == "192.168.20.1"  # most devices report it
    assert n.branch_id == rooms["HO"].branch_id
    assert nets["10.50.0.0/24"].branch_id is None
    assert nets["10.60.1.0/24"].gateway is None
    # Nothing new on the next run.
    assert ensure_agent_networks(db) == 0


def test_ensure_agent_networks_never_overwrites_admin_fields(db: Session) -> None:
    rooms = _layout(db)
    edited = Network(cidr="192.168.30.0/24", name="Accounts", source="agent", purpose="trading", vlan=30)
    untouched = Network(cidr="192.168.31.0/24", source="agent", purpose="unknown")
    manual = Network(cidr="192.168.32.0/24", name="Lab", source="manual", purpose="office")
    broad = Network(cidr="10.0.0.0/8", name="Trading WAN", source="manual", purpose="trading")
    db.add_all([edited, untouched, manual, broad])
    db.flush()
    db.add(AuditLog(action="network.update", target_type="network", target_id=edited.id, detail={"branch_id": None}))
    for i, cidr in enumerate(("192.168.30", "192.168.31", "192.168.32")):
        _agent(db, f"HO-R1-PC{i}", rooms["HO"], _ip(f"{cidr}.20", gateway=f"{cidr}.1"))
    _agent(db, "HO-R1-PC9", rooms["HO"], _ip("10.20.30.40"))  # inside the admin's 10.0.0.0/8

    assert ensure_agent_networks(db) == 0  # the /24 inside 10.0.0.0/8 is not split off
    db.refresh(edited)
    db.refresh(untouched)
    db.refresh(manual)
    assert (edited.name, edited.purpose, edited.vlan, edited.branch_id) == ("Accounts", "trading", 30, None)
    assert edited.gateway == "192.168.30.1"  # an empty gateway is filled
    assert untouched.branch_id == rooms["HO"].branch_id  # never edited: the branch is filled
    assert manual.branch_id is None and manual.name == "Lab"  # manual rows keep their branch
    assert "10.20.30.0/24" not in _nets(db)


def _client(hosts: list[Any], items: list[Any]) -> ZabbixClient:
    handlers = {
        "host.get": lambda p: hosts,
        "item.get": lambda p: [i for i in items if not p.get("hostids") or i["hostid"] in p["hostids"]],
    }
    return ZabbixClient("http://zabbix.local/zabbix", "T", transport=make_transport(handlers, []))


def test_zabbix_sync_lists_agent_subnets(db: Session) -> None:
    hosts = [{"hostid": "30001", "host": "BR4-R1-PC01", "name": "BR4-R1-PC01", "status": "0"}]
    ips = [
        {**_ip("10.10.4.21", gateway="10.10.4.1"), "description": "Realtek PCIe GbE"},
        {**_ip("10.212.134.2"), "interface": "Ethernet 4", "description": "Fortinet SSL VPN Virtual Ethernet Adapter"},
        {**_ip("169.254.1.9", 16), "interface": "Ethernet 5"},
    ]
    items = [
        item("30001", "agent.ping", "1", value_type=3),
        item("30001", "orbit.inventory", {**INVENTORY, "device_key": "KEY-BR4"}),
        item("30001", "orbit.ips", ips),
    ]
    result = sync_hosts(db, _client(hosts, items))
    assert result.created == 1 and result.networks_created == 1
    n = _nets(db)["10.10.4.0/24"]
    assert (n.source, n.purpose, n.gateway, n.branch_id) == ("agent", "unknown", "10.10.4.1", None)
    d = db.scalar(select(Device).where(Device.hostname == "BR4-R1-PC01"))
    assert d is not None and d.ips and d.ips[1]["description"].startswith("Fortinet")
    # The admin names it; the next sync keeps the name and creates nothing.
    n.name, n.purpose = "Branch 4 LAN", "branch"
    db.commit()
    assert sync_hosts(db, _client(hosts, items)).networks_created == 0
    db.refresh(n)
    assert (n.name, n.purpose) == ("Branch 4 LAN", "branch")


# ---- Networks API: add, edit, remove rules -----------------------------------------------------------------------


def test_network_add_edit_and_remove_rules(admin: TestClient) -> None:
    ho = branch_id(admin, "HO")
    r = admin.post(
        "/api/networks",
        json={"cidr": "10.44.0.9/24", "name": "Guest Wi-Fi", "purpose": "internet", "branch_id": ho,
              "gateway": "10.44.0.1", "vlan": 44},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    n = r.json()
    assert (n["cidr"], n["source"], n["purpose"], n["vlan"]) == ("10.44.0.0/24", "manual", "internet", 44)
    r = admin.patch(f"/api/networks/{n['id']}", json={"name": "Guest", "gateway": "10.44.0.254", "vlan": None})
    assert r.status_code == 200 and r.json()["vlan"] is None and r.json()["gateway"] == "10.44.0.254"
    assert admin.patch(f"/api/networks/{n['id']}", json={"gateway": "nope"}).status_code == 422
    assert admin.delete(f"/api/networks/{n['id']}").status_code == 204

    nets = {x["cidr"]: x for x in admin.get("/api/networks").json()["items"]}
    # From the firewall: can't be removed in Orbit.
    r = admin.delete(f"/api/networks/{nets['10.10.1.0/24']['id']}")
    assert r.status_code == 409 and r.json()["code"] == "network_from_firewall"
    # An agent network with devices: can't be removed while devices use it.
    agent_net = nets["10.10.3.0/24"]
    assert agent_net["source"] == "agent" and agent_net["devices_total"] > 0
    r = admin.delete(f"/api/networks/{agent_net['id']}")
    assert r.status_code == 409 and r.json()["code"] == "network_in_use"
    assert "still has" in r.json()["detail"]
    # An empty agent network can go.
    r = admin.post("/api/networks", json={"cidr": "10.45.0.0/24", "source": "agent", "branch_id": ho})
    assert admin.delete(f"/api/networks/{r.json()['id']}").status_code == 204


def test_demo_seed_adds_no_extra_agent_networks(admin: TestClient) -> None:
    # Every demo agent address is already inside a seeded network.
    assert len(admin.get("/api/networks").json()["items"]) == 6


# ---- Unknown devices: approve as printer, ignore, restore ---------------------------------------------------------


def _unknown(admin: TestClient) -> list[dict[str, Any]]:
    return [d for d in admin.get("/api/devices/pending").json()["items"] if d["discovered_by"] == "scan"]


def test_approve_unknown_as_printer_with_a_name(admin: TestClient) -> None:
    dev = next(d for d in _unknown(admin) if d["primary_ip"] == "192.168.5.201")
    rid = room_id(admin, "HO", "R1")
    r = admin.post(
        f"/api/devices/{dev['id']}/approve", json={"room_id": rid, "type": "printer", "hostname": "HO-R1-PRN09"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["type"], body["state"], body["hostname"], body["room_id"]) == (
        "printer",
        "approved",
        "HO-R1-PRN09",
        rid,
    )
    audit = admin.get("/api/audit?action=device.approve").json()["items"][0]
    assert audit["detail"]["hostname_from"] == "192.168.5.201" and audit["detail"]["type"] == "printer"
    assert admin.post(f"/api/devices/{dev['id']}/approve", json={"room_id": rid, "hostname": ""}).status_code == 422


def test_ignore_hides_from_pending_scan_keeps_it_hidden_restore_brings_it_back(admin: TestClient) -> None:
    dev = next(d for d in _unknown(admin) if d["primary_ip"] == "192.168.5.202")
    r = admin.post(f"/api/devices/{dev['id']}/ignore")
    assert r.status_code == 200, r.text
    assert r.json()["ignored_by"] == "admin" and r.json()["guessed_kind"] == "linux"
    assert dev["id"] not in {d["id"] for d in _unknown(admin)}
    ignored = admin.get("/api/devices/ignored").json()
    assert ignored["total"] == 1 and ignored["items"][0]["primary_ip"] == "192.168.5.202"
    assert admin.get("/api/audit?action=device.ignore").json()["total"] == 1
    # Twice: not pending any more.
    assert admin.post(f"/api/devices/{dev['id']}/ignore").json()["code"] == "not_pending"

    # The next network scan finds the same IP again: it stays hidden (last seen is updated).
    factory = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as db:
        before = db.get(Device, dev["id"]).last_seen_at
        stats = RunStats(id="t", trigger="manual", started_at=utcnow())
        apply_finds(db, [HostFind(ip="192.168.5.202", ports={22}, sources={"probe"})], utcnow(), stats)
        db.commit()
        d = db.get(Device, dev["id"])
        assert d.state == "retired" and stats.new == 0
        assert d.last_seen_at is not None and (before is None or d.last_seen_at >= before)
    assert dev["id"] not in {d["id"] for d in _unknown(admin)}

    r = admin.post(f"/api/devices/{dev['id']}/restore")
    assert r.status_code == 200 and r.json()["state"] == "pending"
    assert dev["id"] in {d["id"] for d in _unknown(admin)}
    assert admin.get("/api/devices/ignored").json()["total"] == 0
    assert admin.get("/api/audit?action=device.restore").json()["total"] == 1
    assert admin.post(f"/api/devices/{dev['id']}/restore").json()["code"] == "not_ignored"


def test_only_scan_devices_can_be_ignored_and_staff_rules(admin: TestClient) -> None:
    agent = next(d for d in admin.get("/api/devices/pending").json()["items"] if d["discovered_by"] == "agent")
    r = admin.post(f"/api/devices/{agent['id']}/ignore")
    assert r.status_code == 409 and r.json()["code"] == "not_unknown"
    scan = _unknown(admin)[0]
    viewer = staff_client(admin, "viewer1", ["devices.view"], {"all": True})
    assert viewer.post(f"/api/devices/{scan['id']}/ignore").status_code == 403
    assert viewer.get("/api/devices/ignored").status_code == 200
    # Branch-limited staff can't see roomless unknown devices at all.
    br1 = staff_client(admin, "br1mgr", ["devices.view", "devices.manage"], {"branch_ids": [branch_id(admin, "BR1")]})
    assert br1.post(f"/api/devices/{scan['id']}/ignore").status_code == 404


# ---- "Not reported" antivirus / updates -------------------------------------------------------------------------


def test_demo_trading_pc_does_not_report_windows_update(admin: TestClient) -> None:
    upd = admin.get("/api/devices?not_reported=updates").json()
    assert [d["hostname"] for d in upd["items"]] == ["HO-R1-TRD01"]
    assert admin.get("/api/devices?not_reported=antivirus").json()["total"] == 0
    assert admin.get("/api/security").json()["updates"]["unknown"] == 1


def test_not_reported_filter_matches_security_counts(admin: TestClient) -> None:
    # A device without the agent (here: a scan find approved as a server) is not "not reported" for ever.
    scan = next(d for d in _unknown(admin) if d["primary_ip"] == "192.168.5.202")
    rid = room_id(admin, "HO", "SR")
    assert admin.post(f"/api/devices/{scan['id']}/approve", json={"room_id": rid, "type": "server"}).status_code == 200
    factory = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as db:
        pcs = list(db.scalars(select(Device).where(Device.hostname.in_(["HO-R1-PC01", "HO-R1-PC02"]))).all())
        assert len(pcs) == 2
        pcs[0].security = None  # a new agent: nothing reported yet
        pcs[1].security = {
            "antivirus": {"name": "Defender", "enabled": True, "up_to_date": True},
            "windows_update": None,
        }
        db.commit()
    sec = admin.get("/api/security").json()
    av = admin.get("/api/devices?not_reported=antivirus&limit=500").json()
    upd = admin.get("/api/devices?not_reported=updates&limit=500").json()
    assert av["total"] == sec["antivirus"]["unknown"] >= 1
    assert upd["total"] == sec["updates"]["unknown"] >= 2
    assert "HO-R1-PC01" in {d["hostname"] for d in av["items"]}
    assert {"HO-R1-PC01", "HO-R1-PC02"} <= {d["hostname"] for d in upd["items"]}
    # Devices without the agent, switches and printers never count as "not reported".
    assert all(d["discovered_by"] == "agent" and d["type"] not in ("switch", "printer") for d in upd["items"])
    assert scan["id"] not in {d["id"] for d in upd["items"]}
    assert admin.get("/api/devices?not_reported=disks").status_code == 422
    # Scope applies like everywhere else.
    br1 = staff_client(admin, "br1view", ["devices.view"], {"branch_ids": [branch_id(admin, "BR1")]})
    assert br1.get("/api/devices?not_reported=antivirus").json()["total"] == 0
