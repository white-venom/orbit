"""Shared PC device type + Pending type guess, and network purpose ("LAN only" on the trading LAN)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import branch_id, db_url_for, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from test_zabbix import INVENTORY, item, make_transport

from app import risk
from app.db import Base, make_engine, make_sessionmaker
from app.models import Device, LogonEvent, Network, RdpSession
from app.net_purpose import NetIndex, effective_internet, internet_expected
from app.providers.zabbix import ZabbixClient, map_device_live, map_inventory, sync_hosts
from app.timeutil import utcnow
from app.type_guess import guess_device_type

NOW = int(time.time())


def _by_name(c: TestClient, hostname: str, state: str = "approved") -> dict[str, Any]:
    if state == "pending":
        return next(d for d in c.get("/api/devices/pending").json()["items"] if d["hostname"] == hostname)
    items = c.get("/api/devices", params={"q": hostname, "limit": 500}).json()["items"]
    return next(d for d in items if d["hostname"] == hostname)


# ---- Type guess rules ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "expected", "reason_part"),
    [
        (
            dict(os_name="Windows Server 2022", product_type="server", chassis="rack", rdp_users=3),
            "rdp_server",
            "Rack chassis, 3 RDP users",
        ),
        (
            dict(os_name="Windows Server 2022", product_type="server", chassis="rack", rdp_role=True),
            "rdp_server",
            "RDP server",
        ),
        (dict(os_name="Windows Server 2022", product_type="server", chassis="server"), "server", "no RDP users"),
        (
            dict(os_name="Windows Server 2019", product_type="server", chassis="vm", rdp_users=1),
            "rdp_server",
            "Virtual machine, 1 RDP user",
        ),
        (
            dict(os_name="Windows Server 2022", product_type="server", chassis="desktop", users_seen=3),
            "shared_pc",
            "3 users seen",
        ),
        (
            dict(os_name="Windows Server 2022", product_type="server", chassis="desktop", users_seen=1, rdp_role=True),
            "server",
            "1 user seen",
        ),
        (
            dict(os_name="Windows Server 2022", product_type="server", chassis="laptop", users_seen=2),
            "shared_pc",
            "Laptop",
        ),
        (
            dict(os_name="Windows Server 2022", product_type="server", chassis="", rdp_role=True),
            "rdp_server",
            "chassis not reported",
        ),
        (
            dict(os_name="Windows Server 2022", product_type="server", chassis="unknown"),
            "server",
            "chassis not reported",
        ),
        (
            dict(os_name="Windows 11 Pro", product_type="workstation", chassis="desktop", users_seen=4),
            "pc",
            "client Windows",
        ),
        (dict(os_name="Windows 10 Pro", product_type="workstation", rdp_client_seen=True), "rdp_client", "RDP servers"),
        (dict(os_name="Windows 11 Pro", chassis="laptop"), "pc", "Laptop"),
        (dict(rdp_role=True), "rdp_server", "no inventory"),
        (dict(), "pc", "No inventory"),
    ],
)
def test_guess_rules(kwargs: dict[str, Any], expected: str, reason_part: str) -> None:
    g = guess_device_type(**kwargs)
    assert g.type == expected
    assert reason_part in g.reason


# ---- Network purpose: is internet expected? --------------------------------------------------------------------


def _net(cidr: str, purpose: str) -> Network:
    return Network(cidr=cidr, purpose=purpose)


def _dev(*ips: str) -> Device:
    return Device(primary_ip=ips[0] if ips else None, ips=[{"ip": ip} for ip in ips])


INDEX = NetIndex.from_networks(
    [
        _net("192.168.72.0/24", "trading"),
        _net("192.168.5.0/24", "office"),
        _net("192.168.10.0/24", "management"),
        _net("10.0.0.0/8", "branch"),
        _net("10.72.0.0/16", "trading"),  # more specific than 10.0.0.0/8: wins
    ]
)


@pytest.mark.parametrize(
    ("ips", "expected"),
    [
        (("192.168.72.67",), False),  # trading only
        (("192.168.72.67", "192.168.5.67"), True),  # trading + office (the dev PC)
        (("192.168.72.11", "192.168.10.11"), False),  # trading + management NIC: management is neutral
        (("192.168.10.11",), True),  # management only: no trading address
        (("10.72.1.5",), False),  # the most specific network decides
        (("10.1.1.5",), True),
        (("172.16.0.5",), True),  # unknown network
        (("192.168.72.67", "fe80::1", "2001:db8::5"), False),  # link-local and unplanned IPv6 ignored
        ((), True),  # nothing known: warn rather than hide
    ],
)
def test_internet_expected(ips: tuple[str, ...], expected: bool) -> None:
    assert internet_expected(_dev(*ips), INDEX) is expected


def test_no_networks_means_internet_expected() -> None:
    assert internet_expected(_dev("192.168.72.67"), NetIndex()) is True
    assert effective_internet("lan_only", False) == "lan_only_expected"
    assert effective_internet("lan_only", True) == "lan_only"
    assert effective_internet("internet_ok", False) == "internet_ok"


# ---- Risk rules ----------------------------------------------------------------------------------------------


def test_shared_pc_port_rules() -> None:
    ports = [
        {"proto": "tcp", "port": 3389, "address": "0.0.0.0", "process": "svchost"},
        {"proto": "tcp", "port": 445, "address": "0.0.0.0", "process": "System"},
    ]
    shared = {r["port"]: r["severity"] for r in risk.risky_ports(ports, "shared_pc")}
    assert shared == {445: "warning"}  # PC rules, but RDP is expected on a shared PC
    assert {r["port"] for r in risk.risky_ports(ports, "pc")} == {3389, 445}
    assert risk.risky_ports(ports, "server") == []
    assert "shared_pc" in risk.AGENT_TYPES


# ---- Zabbix: chassis, LAN-only trigger, sync guess -------------------------------------------------------------


def test_map_inventory_chassis_and_lan_only_health() -> None:
    inv = map_inventory({"orbit.inventory": item("1", "orbit.inventory", {**INVENTORY, "chassis": "desktop"})})
    assert inv["hardware"]["chassis"] == "desktop"
    items = {"agent.ping": item("1", "agent.ping", "1"), "orbit.internet": item("1", "orbit.internet", "lan_only")}
    at = datetime.fromtimestamp(NOW, UTC)  # the fake items are stamped NOW (import time); judge freshness then
    live = map_device_live(items, at, [{"severity": "2", "scope": "internet"}])
    assert live.health == "warning"  # the LAN-only trigger
    assert live.health_lan_ok == "ok"  # ...ignored where LAN only is normal
    live = map_device_live(items, at, [{"severity": "4", "scope": "availability"}])
    assert live.health == live.health_lan_ok == "critical"


USERS_3 = {
    "v": 1,
    "collected_at": "2026-09-25T08:51:03Z",
    "users": [
        {"session_id": 1, "username": "sujeet", "state": "active", "client_name": None},
        {"session_id": 3, "username": "pankaj", "state": "active", "client_name": "DESKTOP-A"},
        {"session_id": 5, "username": "administrator", "state": "idle", "client_name": "DESKTOP-B"},
    ],
}


def _hosts_and_items(chassis_by_host: dict[str, tuple[str, dict[str, Any], bool]]) -> tuple[list[Any], list[Any]]:
    hosts, items = [], []
    for i, (name, (chassis, users, rdp_role)) in enumerate(chassis_by_host.items()):
        hid = str(20000 + i)
        hosts.append({"hostid": hid, "host": name, "name": name, "status": "0"})
        inv = {**INVENTORY, "device_key": f"KEY-{name}", "chassis": chassis}
        items += [
            item(hid, "agent.ping", "1", value_type=3),
            item(hid, "orbit.inventory", inv),
            item(hid, "orbit.users", users),
        ]
        if rdp_role:
            items.append(item(hid, "orbit.sessions", users["users"]))
    return hosts, items


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(db_url_for(tmp_path, "g.db"))
    Base.metadata.create_all(engine)
    session = make_sessionmaker(engine)()
    yield session
    session.close()
    engine.dispose()


def _client(hosts: list[Any], items: list[Any]) -> ZabbixClient:
    handlers = {
        "host.get": lambda p: hosts,
        "item.get": lambda p: [i for i in items if not p.get("hostids") or i["hostid"] in p["hostids"]],
    }
    return ZabbixClient("http://zabbix.local/zabbix", "T", transport=make_transport(handlers, []))


def test_sync_guesses_type_from_chassis_and_users(db: Session) -> None:
    one_user = {**USERS_3, "users": USERS_3["users"][:1]}
    hosts, items = _hosts_and_items(
        {
            "RACK-RDP": ("rack", USERS_3, True),
            "RACK-APP": ("server", one_user, False),
            "DESK-SHARED": ("desktop", USERS_3, True),  # has the RDP role, but it is a desktop
            "DESK-SERVER": ("desktop", one_user, False),
        }
    )
    sync_hosts(db, _client(hosts, items))
    got = {d.hostname: (d.type, d.type_guess, d.type_guess_reason) for d in db.query(Device).all()}
    assert got["RACK-RDP"] == ("rdp_server", "rdp_server", "Rack chassis, 2 RDP users")
    assert got["RACK-APP"][0] == "server"
    assert got["DESK-SHARED"] == ("shared_pc", "shared_pc", "Desktop chassis with Windows Server, 3 users seen")
    assert got["DESK-SERVER"][0] == "server"

    # Logon history counts as "users seen": the desktop server becomes a shared PC while pending.
    desk = db.query(Device).filter_by(hostname="DESK-SERVER").one()
    for name in ("neha", "amit"):
        db.add(LogonEvent(device_id=desk.id, at=utcnow(), event="logon", username=name, logon_type=10))
    db.commit()
    sync_hosts(db, _client(hosts, items))
    db.refresh(desk)
    assert (desk.type, desk.type_guess) == ("shared_pc", "shared_pc")

    # The admin picks a type while pending: the sync keeps it (and still refreshes the guess).
    rack = db.query(Device).filter_by(hostname="RACK-APP").one()
    rack.type = "rdp_server"
    db.commit()
    sync_hosts(db, _client(hosts, items))
    db.refresh(rack)
    assert rack.type == "rdp_server" and rack.type_guess == "server"

    # After approval the admin's type is final.
    shared = db.query(Device).filter_by(hostname="DESK-SHARED").one()
    shared.state, shared.type = "approved", "server"
    db.commit()
    sync_hosts(db, _client(hosts, items))
    db.refresh(shared)
    assert shared.type == "server"


def test_sync_client_seen_on_rdp_server_is_rdp_client(db: Session) -> None:
    hosts, items = _hosts_and_items({"BR1-R1-PC77": ("desktop", {**USERS_3, "users": USERS_3["users"][:1]}, False)})
    inv = {
        **INVENTORY,
        "device_key": "KEY-BR1-R1-PC77",
        "os": {"name": "Windows 11 Pro", "product_type": "workstation"},
    }
    items = [i for i in items if i["key_"] != "orbit.inventory"] + [item(hosts[0]["hostid"], "orbit.inventory", inv)]
    server = Device(device_key="S1", serial="S1", hostname="HO-SR-RDP01", type="rdp_server", state="approved")
    db.add(server)
    db.flush()
    db.add(RdpSession(server_id=server.id, session_id=2, username="neha", client_name="br1-r1-pc77", logon_at=utcnow()))
    db.commit()
    sync_hosts(db, _client(hosts, items))
    d = db.query(Device).filter_by(hostname="BR1-R1-PC77").one()
    assert d.type == "rdp_client" and "RDP servers" in (d.type_guess_reason or "")


# ---- API (demo data) -----------------------------------------------------------------------------------------------


def test_pending_shows_guess_and_bulk_approve_sets_types(admin: TestClient) -> None:
    pend = {d["hostname"]: d for d in admin.get("/api/devices/pending").json()["items"]}
    shared = pend["WIN-7Q2HD5L8KMN"]
    assert shared["type"] == "shared_pc" and shared["type_guess"] == "shared_pc"
    assert shared["type_guess_reason"] == "Desktop chassis with Windows Server, 3 users seen"
    assert pend["BR1-R2-PC19"]["type_guess"] == "rdp_client"
    assert pend["HO-R2-PC26"]["type_guess"] == "pc"
    assert pend["LAPTOP-SALES04"]["type_guess_reason"].startswith("Laptop")
    assert all(d["type_guess"] is None for d in pend.values() if d["type"] == "unknown")

    room = room_id(admin, "HO", "R1")
    ids = [shared["id"], pend["HO-R2-PC26"]["id"]]
    r = admin.post(
        "/api/devices/approve-bulk",
        json={"ids": ids, "room_id": room, "types": {str(shared["id"]): "server"}},
    )
    assert r.status_code == 200 and r.json()["approved"] == 2, r.text
    assert admin.get(f"/api/devices/{shared['id']}").json()["type"] == "server"
    assert admin.get(f"/api/devices/{pend['HO-R2-PC26']['id']}").json()["type"] == "pc"
    entry = admin.get("/api/audit?action=device.approve_bulk").json()["items"][0]
    assert entry["detail"]["types"] == {str(shared["id"]): "server"}
    bad = admin.post("/api/devices/approve-bulk", json={"ids": ids, "types": {str(ids[0]): "toaster"}})
    assert bad.status_code == 422


def test_shared_pc_detail_filters_and_rules(admin: TestClient) -> None:
    listed = admin.get("/api/devices?type=shared_pc&limit=500").json()
    assert [d["hostname"] for d in listed["items"]] == ["HO-R1-SPC01"]
    d = admin.get(f"/api/devices/{listed['items'][0]['id']}").json()
    assert d["hardware"]["chassis"] == "desktop"
    assert len(d["users"]) == 3 and d["users_count"] == 3  # the Users tab has data
    assert d["remote"]["rdp_address"] == d["primary_ip"]  # RDP doesn't log anyone off on Windows Server
    assert not any(p["port"] == 3389 for p in d["risky_ports"])
    assert d["internet_expected"] is True  # office LAN + trading LAN

    # A shared PC can't serve a branch.
    r = admin.patch(f"/api/devices/{d['id']}", json={"serves_branch_id": branch_id(admin, "BR1")})
    assert r.status_code == 422 and r.json()["code"] == "not_a_server"

    # Bulk change type and CSV import accept it.
    pc = _by_name(admin, "HO-R1-PC01")
    r = admin.post("/api/devices/bulk-update", json={"ids": [pc["id"]], "type": "shared_pc"}).json()
    assert r["updated"] == 1 and _by_name(admin, "HO-R1-PC01")["type"] == "shared_pc"
    csv = "hostname,branch_code,room_code,type\nHO-R1-PC02,HO,R1,Shared PC\n"
    rows = admin.post("/api/devices/import-layout", json={"csv": csv, "dry_run": False}).json()["rows"]
    assert rows[0]["action"] == "update" and rows[0]["type_change"] == {"from": "pc", "to": "shared_pc"}
    export = admin.get("/api/devices/export-layout").text
    assert "HO-R1-SPC01,HO,R1,shared_pc" in export


def test_trading_only_device_lan_only_is_expected(admin: TestClient) -> None:
    trd = _by_name(admin, "HO-R1-TRD01")
    assert trd["internet"] == "lan_only" and trd["internet_expected"] is False
    expected = admin.get("/api/devices?internet=lan_only_expected&limit=500").json()["items"]
    assert "HO-R1-TRD01" in {x["hostname"] for x in expected}
    warn = admin.get("/api/devices?internet=lan_only&limit=500").json()["items"]
    assert "HO-R1-TRD01" not in {x["hostname"] for x in warn}
    assert all(x["internet_expected"] for x in warn)
    ov = admin.get("/api/overview").json()["internet"]
    assert ov["lan_only_expected"] >= 1
    assert ov["lan_only"] == len(warn)

    # Change the trading LAN to "office": LAN only becomes a warning again.
    nets = admin.get("/api/networks").json()["items"]
    trading = next(n for n in nets if n["cidr"] == "192.168.72.0/24")
    r = admin.patch(f"/api/networks/{trading['id']}", json={"purpose": "office"})
    assert r.status_code == 200 and r.json()["purpose"] == "office"
    assert _by_name(admin, "HO-R1-TRD01")["internet_expected"] is True
    entry = admin.get("/api/audit?action=network.update").json()["items"][0]
    assert entry["detail"] == {"purpose": "office", "purpose_from": "trading"}


def test_network_purpose_api(admin: TestClient) -> None:
    body = admin.get("/api/networks").json()
    by_cidr = {n["cidr"]: n for n in body["items"]}
    assert by_cidr["192.168.72.0/24"]["purpose"] == "trading"
    assert by_cidr["192.168.5.0/24"]["purpose"] == "office"
    assert by_cidr["10.10.3.0/24"]["purpose"] == "unknown"  # seen by agents: not set yet
    assert by_cidr["192.168.72.0/24"]["devices_lan_only"] >= 1
    usage = {u["purpose"]: u for u in body["purposes"]}
    assert (
        usage["trading"]["networks"] == 1 and usage["trading"]["devices"] == by_cidr["192.168.72.0/24"]["devices_total"]
    )
    assert [u["purpose"] for u in body["purposes"]] == ["trading", "office", "branch", "management", "unknown"]

    r = admin.post(
        "/api/networks", json={"cidr": "10.99.0.0/24", "source": "agent", "branch_id": branch_id(admin, "HO")}
    )
    assert r.status_code == 201 and r.json()["purpose"] == "unknown"
    r = admin.post("/api/networks", json={"cidr": "10.98.0.0/24", "branch_id": branch_id(admin, "HO")})
    assert r.json()["purpose"] == "office"
    r = admin.post("/api/networks", json={"cidr": "10.97.0.0/24", "purpose": "trading"})
    assert r.json()["purpose"] == "trading"
    assert admin.patch(f"/api/networks/{r.json()['id']}", json={"purpose": "cafe"}).status_code == 422

    viewer = staff_client(admin, "netviewer", ["networks.view"], {"all": True})
    assert viewer.get("/api/networks").status_code == 200
    assert viewer.patch(f"/api/networks/{r.json()['id']}", json={"purpose": "office"}).status_code == 403
