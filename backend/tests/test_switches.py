"""Managed switch ports (req 20): MAC matching, demo data, Zabbix mapping and switch host creation."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from conftest import room_id, staff_client
from fastapi.testclient import TestClient

from app.models import Device
from app.providers.base import SwitchLive, SwitchPortLive
from app.providers.demo import DemoProvider, _is_online
from app.providers.zabbix import (
    ZabbixClient,
    ZabbixError,
    ZabbixProvider,
    ensure_switch_host,
    map_device_live,
    map_switch_live,
    switch_host_payload,
)
from app.switches import mac_index, match_ports, norm_mac

NOW = int(time.time())


# ---- MAC matching -------------------------------------------------------------------------------


def test_norm_mac() -> None:
    assert norm_mac("10-ff-e0-06-9e-85") == "10:FF:E0:06:9E:85"
    assert norm_mac("10:FF:E0:06:9E:85") == "10:FF:E0:06:9E:85"
    assert norm_mac("10ff.e006.9e85") == "10:FF:E0:06:9E:85"
    for bad in ("", None, "00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF", "12:34"):
        assert norm_mac(bad) is None


def _dev(id_: int, hostname: str, mac: str, type_: str = "pc", state: str = "approved") -> Device:
    return Device(
        id=id_,
        hostname=hostname,
        type=type_,
        state=state,
        device_key=hostname,
        serial=hostname,
        ips=[{"interface": "Ethernet", "ip": f"10.0.0.{id_}", "prefix": 24, "mac": mac}],
    )


def test_match_ports_connected_device_and_uplinks() -> None:
    pc1 = _dev(1, "HO-R1-PC01", "AA-00-00-00-00-01")
    pc2 = _dev(2, "HO-R1-PC02", "aa:00:00:00:00:02")
    old = _dev(3, "OLD-PC", "AA:00:00:00:00:01", state="retired")  # retired: ignored
    fw = _dev(4, "HO-FGT-01", "AA:00:00:00:00:04", type_="firewall")
    index = mac_index([pc1, pc2, old, fw])
    assert index["AA:00:00:00:00:01"].id == 1

    live = SwitchLive(
        ports=[
            SwitchPortLive(index=2, name="GE2", oper_up=True, macs=["AA:00:00:00:00:02"]),
            SwitchPortLive(index=1, name="GE1", oper_up=True, macs=["aa0000000001", "BB:00:00:00:00:99"]),
            # > 3 MACs: an unmanaged switch or the uplink, even if a known PC is among them
            SwitchPortLive(
                index=3,
                name="GE3",
                oper_up=True,
                macs=["AA:00:00:00:00:02"] + [f"BB:00:00:00:00:1{i}" for i in range(3)],
            ),
            SwitchPortLive(index=4, name="GE4", oper_up=True, macs=["CC:00:00:00:00:01"], neighbor_is_switch=True),
            SwitchPortLive(index=5, name="GE5", oper_up=True, macs=["CC:00:00:00:00:02"], neighbor="ho-sr-sw02"),
            SwitchPortLive(index=6, name="GE6", oper_up=True, macs=["AA:00:00:00:00:04"]),  # the firewall
            SwitchPortLive(index=7, name="GE7", oper_up=False),
        ]
    )
    ports = match_ports(live, index, {"HO-SR-SW02"})
    assert [p.port.index for p in ports] == [1, 2, 3, 4, 5, 6, 7]
    by = {p.port.index: p for p in ports}
    assert by[1].device is pc1 and not by[1].uplink and by[1].macs == ["AA:00:00:00:00:01", "BB:00:00:00:00:99"]
    assert by[2].device is pc2
    for n in (3, 4, 5, 6):
        assert by[n].uplink and by[n].device is None, n
    assert by[7].device is None and not by[7].uplink and by[7].macs == []


# ---- Demo data through the API -------------------------------------------------------------------


def _stable_time() -> datetime:
    """A time at which the demo switch HO-SR-SW02, BR1-R1-SW01 and HO-R2-PC01 are all online."""
    base = datetime(2026, 9, 25, 6, 0, tzinfo=UTC)
    for h in range(500):
        t = base + timedelta(hours=h)
        ts = t.timestamp()
        if all(
            _is_online(n, k, ts) for n, k in (("HO-SR-SW02", "switch"), ("BR1-R1-SW01", "switch"), ("HO-R2-PC01", "pc"))
        ):
            return t
    raise AssertionError("no stable demo time")


@pytest.fixture
def demo_admin(admin: TestClient) -> TestClient:
    fixed = _stable_time()
    admin.app.state.provider = DemoProvider(now_fn=lambda: fixed)  # type: ignore[attr-defined]
    return admin


def _find(c: TestClient, q: str) -> dict[str, Any]:
    items = c.get(f"/api/devices?q={q}").json()["items"]
    return next(d for d in items if d["hostname"] == q)


def test_demo_switch_ports(demo_admin: TestClient) -> None:
    sw = _find(demo_admin, "HO-SR-SW02")
    d = demo_admin.get(f"/api/devices/{sw['id']}").json()
    assert d["connected_switch_port"] is None
    s = d["switch"]
    assert s["model"] and s["uptime_seconds"] > 0
    ports = {p["index"]: p for p in s["ports"]}
    assert len(ports) == 48
    assert set(ports[1]) == {
        "index",
        "name",
        "alias",
        "admin_up",
        "oper_up",
        "speed_mbps",
        "rx_bps",
        "tx_bps",
        "errors_in",
        "errors_out",
        "macs",
        "uplink",
        "neighbor",
        "connected_device",
    }
    # Port 21 = HO-SR-FS01 with a bad cable (errors), port 48 = LLDP link to the other switch.
    assert ports[21]["connected_device"]["hostname"] == "HO-SR-FS01" and ports[21]["errors_in"] > 0
    assert ports[48]["uplink"] and ports[48]["neighbor"] == "HO-SR-SW01" and ports[48]["connected_device"] is None
    # HO-R2-PC01 sits on port 23 and is online at the fixed time.
    assert ports[23]["oper_up"] and ports[23]["connected_device"]["hostname"] == "HO-R2-PC01"
    assert ports[23]["speed_mbps"] in (100, 1000) and len(ports[23]["macs"]) == 1

    pc = _find(demo_admin, "HO-R2-PC01")
    pd = demo_admin.get(f"/api/devices/{pc['id']}").json()
    assert pd["switch"] is None
    assert pd["connected_switch_port"] == {"switch_id": sw["id"], "switch_name": "HO-SR-SW02", "port_name": "GE23"}
    assert norm_mac(pd["ips"][0]["mac"]) in ports[23]["macs"]


def test_demo_branch_switch_unmanaged_room_and_disabled_ports(demo_admin: TestClient) -> None:
    sw = _find(demo_admin, "BR1-R1-SW01")
    ports = {p["index"]: p for p in demo_admin.get(f"/api/devices/{sw['id']}").json()["switch"]["ports"]}
    assert len(ports) == 24
    assert not ports[22]["admin_up"] and not ports[22]["oper_up"] and ports[22]["speed_mbps"] is None
    assert ports[20]["uplink"] and len(ports[20]["macs"]) > 3  # BR1 Stores behind an unmanaged switch
    assert ports[24]["uplink"] and ports[24]["alias"].startswith("Uplink")
    down = [p for p in ports.values() if p["admin_up"] and not p["oper_up"]]
    assert all(p["macs"] == [] and p["connected_device"] is None for p in down)


def test_switch_port_hidden_outside_scope(demo_admin: TestClient) -> None:
    # A staff user who sees only HO Accounts: the PC is visible, the server-room switch is not.
    staff = staff_client(
        demo_admin,
        "accounts.it",
        ["devices.view"],
        {"all": False, "branch_ids": [], "room_ids": [room_id(demo_admin, "HO", "R1")]},
    )
    staff.app.state.provider = demo_admin.app.state.provider  # type: ignore[attr-defined]
    pc = _find(staff, "HO-R1-PC01")
    assert staff.get(f"/api/devices/{pc['id']}").json()["connected_switch_port"] is None


# ---- Zabbix mapping ------------------------------------------------------------------------------


def _item(key: str, value: Any, clock: int = NOW) -> dict[str, Any]:
    return {
        "itemid": key,
        "hostid": "20001",
        "key_": key,
        "lastvalue": value if isinstance(value, str) else json.dumps(value),
        "lastclock": str(clock),
    }


def switch_items(clock: int = NOW) -> dict[str, dict[str, Any]]:
    items = [
        _item(
            "orbit.switch.ports",
            [
                {
                    "index": 1,
                    "name": "Gi1/0/1",
                    "descr": "GigabitEthernet1/0/1",
                    "alias": "Accounts 1",
                    "type": 6,
                    "admin": 1,
                    "oper": 1,
                    "speed_mbps": 1000,
                },
                {
                    "index": 2,
                    "name": "Gi1/0/2",
                    "descr": "GigabitEthernet1/0/2",
                    "alias": "",
                    "type": 6,
                    "admin": 1,
                    "oper": 2,
                    "speed_mbps": 1000,
                },
                {
                    "index": 3,
                    "name": "Gi1/0/3",
                    "descr": "GigabitEthernet1/0/3",
                    "alias": "",
                    "type": 6,
                    "admin": 2,
                    "oper": 2,
                    "speed_mbps": 0,
                },
                {
                    "index": 48,
                    "name": "Gi1/0/48",
                    "descr": "GigabitEthernet1/0/48",
                    "alias": "Core",
                    "type": 117,
                    "admin": 1,
                    "oper": 1,
                    "speed_mbps": 10000,
                },
                {
                    "index": 100,
                    "name": "Vlan1",
                    "descr": "Vlan1",
                    "alias": "",
                    "type": 53,
                    "admin": 1,
                    "oper": 1,
                    "speed_mbps": 1000,
                },
            ],
            clock,
        ),
        _item("net.if.in[ifHCInOctets.1]", "2500000"),
        _item("net.if.out[ifHCOutOctets.1]", "800000"),
        _item("net.if.in.errors[ifInErrors.1]", "1.5"),
        _item("net.if.out.errors[ifOutErrors.1]", "0"),
        _item("net.if.status[ifOperStatus.1]", "1"),
        _item("net.if.in[ifHCInOctets.100]", "999"),  # VLAN interface: not a port
        _item("net.if.in[ifHCInOctets.48]", "90000000"),
        _item(
            "orbit.switch.fdb",
            {
                "base_ports": {"1": 1, "2": 2, "3": 3, "48": 48},
                "fdb": [
                    {"mac": "aa:00:00:00:00:01", "port": 1, "vlan": 1},
                    {"mac": "AA:00:00:00:00:01", "port": 1, "vlan": 20},  # same MAC, other VLAN
                    {"mac": "BB:00:00:00:00:01", "port": 48, "vlan": 1},
                    {"mac": "CC:00:00:00:00:01", "port": 0, "vlan": 1},  # switch itself
                ],
            },
        ),
        _item(
            "orbit.switch.lldp",
            {
                "local_ports": {"49": {"id": "Gi1/0/48", "desc": "GigabitEthernet1/0/48"}},
                "neighbors": [
                    {"local_port": 49, "sys_name": "CORE-SW", "port_id": "Te1/1/1", "caps": ["bridge", "router"]},
                    {"local_port": 1, "sys_name": "SEP001122", "port_id": "Port 1", "caps": ["bridge", "telephone"]},
                ],
            },
        ),
        _item("orbit.switch.model", "C9200L-48T-4G"),
        _item("system.descr[sysDescr.0]", "Cisco IOS Software, C9200L"),
        _item("system.hw.uptime[hrSystemUptime.0]", "864000"),
        _item("icmpping", "1"),
    ]
    return {i["key_"]: i for i in items}


def test_map_switch_live() -> None:
    now = datetime.fromtimestamp(NOW, UTC)
    live = map_switch_live(switch_items(), now)
    assert live is not None
    assert live.model == "C9200L-48T-4G" and live.uptime_seconds == 864000
    ports = {p.index: p for p in live.ports}
    assert sorted(ports) == [1, 2, 3, 48]  # the VLAN interface is dropped
    p1 = ports[1]
    assert (p1.name, p1.alias, p1.admin_up, p1.oper_up, p1.speed_mbps) == ("Gi1/0/1", "Accounts 1", True, True, 1000)
    assert (p1.rx_bps, p1.tx_bps, p1.errors_in, p1.errors_out) == (2500000, 800000, 1.5, 0)
    assert p1.macs == ["AA:00:00:00:00:01"]
    assert p1.neighbor == "SEP001122" and not p1.neighbor_is_switch  # an IP phone is not a switch
    assert not ports[2].oper_up and ports[2].speed_mbps is None and ports[2].admin_up
    assert not ports[3].admin_up
    p48 = ports[48]
    assert p48.speed_mbps == 10000 and p48.macs == ["BB:00:00:00:00:01"]
    assert p48.neighbor == "CORE-SW" and p48.neighbor_is_switch  # matched through lldpLocPortId

    # Stale port table: nothing is shown as up.
    stale = map_switch_live(switch_items(clock=NOW - 7200), now)
    assert stale is not None and not any(p.oper_up or p.macs for p in stale.ports) and stale.uptime_seconds is None

    # No orbit.switch.ports item yet: ports come from the interface items alone.
    only_if = {k: v for k, v in switch_items().items() if k.startswith("net.if.")}
    fallback = map_switch_live(only_if, now)
    assert fallback is not None and {p.index for p in fallback.ports} == {1, 48, 100}
    assert {p.index: p.oper_up for p in fallback.ports}[1] is True
    assert map_switch_live({}, now) is None

    # A switch host has no agent.ping: ICMP ping decides online/offline.
    assert map_device_live(switch_items(), now).online == "online"


# ---- Zabbix host creation (mocked API) ------------------------------------------------------------


def _transport(handlers: dict[str, Any], calls: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        fn = handlers.get(body["method"])
        if fn is None:
            err = {"code": -32602, "message": "Invalid params.", "data": body["method"]}
            return httpx.Response(200, json={"jsonrpc": "2.0", "error": err, "id": body["id"]})
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": fn(body["params"]), "id": body["id"]})

    return httpx.MockTransport(handler)


TEMPLATES = ["Network Generic Device by SNMP", "Orbit Switch SNMP"]


def _handlers(existing: list[dict[str, Any]] | None = None, templates: list[str] | None = None) -> dict[str, Any]:
    known = {"Network Generic Device by SNMP": "10001", "Orbit Switch SNMP": "10002", "Cisco IOS by SNMP": "10003"}
    names = templates if templates is not None else list(known)
    return {
        "host.get": lambda p: existing or [],
        "template.get": lambda p: [
            {"templateid": known[n], "host": n} for n in p["filter"]["host"] if n in names and n in known
        ],
        "hostgroup.get": lambda p: [],
        "hostgroup.create": lambda p: {"groupids": ["77"]},
        "host.create": lambda p: {"hostids": ["20001"]},
        "item.get": lambda p: [],
        "trigger.get": lambda p: [],
    }


def test_ensure_switch_host_creates_snmp_host() -> None:
    calls: list[dict[str, Any]] = []
    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(), calls))
    hostid = ensure_switch_host(
        client, "HO SR/SW#3", "192.168.10.13", {"version": "2c", "community": "s3cret"}, TEMPLATES, "Orbit/Switches"
    )
    assert hostid == "20001"
    assert [c["method"] for c in calls] == [
        "host.get",
        "template.get",
        "hostgroup.get",
        "hostgroup.create",
        "host.create",
    ]
    assert calls[0]["params"]["filter"] == {"host": ["HO SR-SW-3"]}
    create = calls[-1]["params"]
    assert create["host"] == "HO SR-SW-3" and create["name"] == "HO SR/SW#3"
    assert create["groups"] == [{"groupid": "77"}]
    assert create["templates"] == [{"templateid": "10001"}, {"templateid": "10002"}]
    iface = create["interfaces"][0]
    assert (iface["type"], iface["ip"], iface["port"], iface["useip"]) == (2, "192.168.10.13", "161", 1)
    assert iface["details"] == {"version": 2, "bulk": 1, "community": "{$SNMP_COMMUNITY}"}
    assert create["macros"] == [{"macro": "{$SNMP_COMMUNITY}", "value": "s3cret", "type": 1}]


def test_ensure_switch_host_links_existing_and_vendor_template() -> None:
    calls: list[dict[str, Any]] = []
    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(existing=[{"hostid": "555"}]), calls))
    assert ensure_switch_host(client, "SW1", "10.0.0.2", None, TEMPLATES, "Orbit/Switches") == "555"
    assert [c["method"] for c in calls] == ["host.get"]

    calls.clear()
    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(), calls))
    ensure_switch_host(client, "SW1", "10.0.0.2", {"vendor_template": "Cisco IOS by SNMP"}, TEMPLATES, "G")
    tpl = next(c for c in calls if c["method"] == "template.get")
    assert tpl["params"]["filter"]["host"] == ["Cisco IOS by SNMP", "Orbit Switch SNMP"]

    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(templates=TEMPLATES[:1]), []))
    with pytest.raises(ZabbixError, match="Orbit Switch SNMP"):
        ensure_switch_host(client, "SW2", "10.0.0.3", None, TEMPLATES, "G")


def test_switch_host_payload_snmpv3() -> None:
    snmp = {
        "version": "3",
        "security_name": "orbit",
        "auth_protocol": "sha256",
        "auth_passphrase": "a-pass",
        "priv_protocol": "aes128",
        "priv_passphrase": "p-pass",
        "port": 1161,
    }
    p = switch_host_payload("SW", "10.0.0.2", snmp, ["1"], "9")
    d = p["interfaces"][0]["details"]
    assert p["interfaces"][0]["port"] == "1161"
    assert d["version"] == 3 and d["securitylevel"] == 2 and d["authprotocol"] == 3 and d["privprotocol"] == 1
    assert d["securityname"] == "{$ORBIT.SNMPV3.USER}" and d["authpassphrase"] == "{$ORBIT.SNMPV3.AUTH}"
    macros = {m["macro"]: m for m in p["macros"]}
    assert macros["{$ORBIT.SNMPV3.AUTH}"]["type"] == 1 and macros["{$ORBIT.SNMPV3.PRIV}"]["value"] == "p-pass"
    assert macros["{$ORBIT.SNMPV3.USER}"]["type"] == 0
    auth_only = switch_host_payload("SW", "10.0.0.2", {**snmp, "priv_passphrase": None}, ["1"], "9")
    assert auth_only["interfaces"][0]["details"]["securitylevel"] == 1


def test_add_switch_in_zabbix_mode_creates_host(admin: TestClient) -> None:
    calls: list[dict[str, Any]] = []
    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(), calls))
    admin.app.state.provider = ZabbixProvider(client, cache_seconds=0)  # type: ignore[attr-defined]
    room = room_id(admin, "BR1", "R2")
    body = {
        "hostname": "BR1-R2-SW01",
        "type": "switch",
        "ip": "10.10.1.3",
        "room_id": room,
        "snmp": {"version": "2c", "community": "very-secret"},
    }
    r = admin.post("/api/devices", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["zabbix_host_id"] == "20001"
    assert any(c["method"] == "host.create" for c in calls)
    audit = admin.get("/api/audit?action=device.create").json()["items"][0]
    assert "very-secret" not in json.dumps(audit) and audit["detail"]["zabbix_host_id"] == "20001"

    # The same Zabbix host can't be linked to a second device.
    admin.app.state.provider = ZabbixProvider(  # type: ignore[attr-defined]
        ZabbixClient("http://z", "T", transport=_transport(_handlers(existing=[{"hostid": "20001"}]), [])),
        cache_seconds=0,
    )
    r = admin.post("/api/devices", json={**body, "hostname": "BR1-R2-SW01-B", "ip": "10.10.1.4"})
    assert r.status_code == 409 and r.json()["code"] == "zabbix_host_linked"

    # Zabbix refuses (template not imported): 502, and no device is created.
    admin.app.state.provider = ZabbixProvider(  # type: ignore[attr-defined]
        ZabbixClient("http://z", "T", transport=_transport(_handlers(templates=[]), [])), cache_seconds=0
    )
    r = admin.post("/api/devices", json={**body, "hostname": "BR1-R2-SW09", "ip": "10.10.1.9"})
    assert r.status_code == 502 and r.json()["code"] == "zabbix_error"
    # A printer never touches Zabbix.
    r = admin.post("/api/devices", json={**body, "hostname": "BR1-R2-PRN09", "type": "printer", "snmp": None})
    assert r.status_code == 201 and r.json()["zabbix_host_id"] is None
