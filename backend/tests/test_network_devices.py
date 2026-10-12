"""Network devices page: managed switches, routers, inferred switches, gateways not added yet, no-data state."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.models import Device
from app.network_devices import _inferred, _ip_sort_key, _uplink_load
from app.providers.base import SwitchLive, SwitchPortLive
from app.providers.demo import DemoProvider
from app.providers.zabbix import map_switch_live
from app.schemas import NetSwitchOut, SwitchPortOut
from app.switches import mac_index


def _get(c: TestClient) -> dict[str, Any]:
    r = c.get("/api/networks/devices")
    assert r.status_code == 200, r.text
    return r.json()


def test_summary_shape_with_demo_data(admin: TestClient) -> None:
    body = _get(admin)
    assert set(body) >= {"summary", "switches", "routers", "inferred", "gateways_not_added", "has_snmp_data", "as_of"}
    assert set(body["summary"]) == {
        "switches_up",
        "switches_down",
        "routers_up",
        "routers_down",
        "ports_with_errors",
        "unmanaged",
    }
    assert body["switches"], "demo data has switches"
    card = body["switches"][0]
    wanted = {"id", "name", "ip", "online", "managed", "model", "firmware", "ports_total", "ports_up"}
    assert wanted | {"error_ports", "busiest_uplink", "ports"} <= set(card)
    managed = [c for c in body["switches"] if c["managed"]]
    assert body["has_snmp_data"] == bool(managed)
    assert body["summary"]["ports_with_errors"] == sum(c["error_ports"] for c in managed)
    assert all(c["ports_up"] <= c["ports_total"] for c in body["switches"])


def test_no_snmp_data_state(admin: TestClient) -> None:
    class NoSwitchData(DemoProvider):
        def switch_live(self, switches: list[Device], known: list[Device]) -> dict[int, SwitchLive]:
            return {}

    admin.app.state.provider = NoSwitchData()  # type: ignore[attr-defined]
    body = _get(admin)
    assert body["has_snmp_data"] is False
    assert body["inferred"] == []
    assert all(not c["managed"] and c["ports"] == [] for c in body["switches"])
    assert body["summary"]["unmanaged"] == len(body["switches"])


def test_gateway_not_added_until_a_router_has_that_ip(admin: TestClient) -> None:
    r = admin.post("/api/networks", json={"cidr": "10.77.0.0/24", "name": "Lab", "gateway": "10.77.0.1"})
    assert r.status_code == 201, r.text
    gws = {g["ip"]: g for g in _get(admin)["gateways_not_added"]}
    assert gws["10.77.0.1"]["networks"] == ["10.77.0.0/24"]
    fw = admin.post("/api/firewalls", json={"name": "LAB-FGT", "brand": "fortigate", "mgmt_ip": "10.77.0.1"})
    assert fw.status_code == 201, fw.text
    body = _get(admin)
    assert "10.77.0.1" not in {g["ip"] for g in body["gateways_not_added"]}
    router = next(x for x in body["routers"] if x["ip"] == "10.77.0.1")
    assert router["gateway_for"] == ["10.77.0.0/24"]


def test_gateway_sort_survives_mixed_ipv4_and_ipv6() -> None:
    seen = {"fe80::1": 2, "10.0.0.9": 2, "10.0.0.2": 2, "not-an-ip": 2, "192.168.1.1": 5}
    order = sorted(seen.items(), key=lambda kv: (-kv[1], *_ip_sort_key(kv[0])))
    assert [k for k, _ in order] == ["192.168.1.1", "10.0.0.2", "10.0.0.9", "fe80::1", "not-an-ip"]


def test_inferred_switch_from_a_busy_port_without_neighbour() -> None:
    sw = Device(id=1, hostname="HO-SW1", type="switch", state="approved", device_key="k1", serial="k1")
    known_sw = Device(
        id=2,
        hostname="HO-SW2",
        type="switch",
        state="approved",
        device_key="k2",
        serial="k2",
        ips=[{"ip": "10.0.0.2", "mac": "AA:00:00:00:00:02"}],
    )
    index = mac_index([sw, known_sw])
    many = [f"BB:00:00:00:00:{i:02X}" for i in range(5)]
    live = {
        1: SwitchLive(
            ports=[
                SwitchPortLive(index=1, name="GE1", oper_up=True, macs=many),  # inferred
                SwitchPortLive(index=2, name="GE2", oper_up=True, macs=many, neighbor="X"),  # LLDP: not inferred
                # known switch behind
                SwitchPortLive(index=3, name="GE3", oper_up=True, macs=[*many, "AA:00:00:00:00:02"]),
                SwitchPortLive(index=4, name="GE4", oper_up=True, macs=many[:2]),  # access port
            ]
        )
    }
    out = _inferred([sw], live, index, {"HO-SW1", "HO-SW2"})
    assert [(i.via_port, i.mac_count) for i in out] == [("GE1", 5)]


def test_busiest_uplink_load() -> None:
    def port(name: str, rx: float, tx: float, uplink: bool, speed: int | None = 1000) -> SwitchPortOut:
        return SwitchPortOut(
            index=1,
            name=name,
            alias="",
            admin_up=True,
            oper_up=True,
            speed_mbps=speed,
            rx_bps=rx,
            tx_bps=tx,
            errors_in=None,
            errors_out=None,
            macs=[],
            uplink=uplink,
            neighbor=None,
            connected_device=None,
        )

    card = NetSwitchOut(
        id=1,
        name="s",
        ip=None,
        online="online",
        managed=True,
        model=None,
        firmware=None,
        uptime_seconds=None,
        ports_total=3,
        ports_up=3,
        error_ports=0,
        busiest_uplink=None,
        ports=[port("GE1", 9e9, 9e9, False), port("GE24", 200e6, 50e6, True), port("GE25", 10e6, 10e6, True, None)],
    )
    up = _uplink_load(card)
    assert up is not None and up.port == "GE24" and up.pct == 20.0


@pytest.mark.parametrize(
    ("descr", "firmware"),
    [
        ("Cisco IOS Software, C2960 Software (C2960-LANBASEK9-M), Version 15.0(2)SE11, RELEASE", "15.0"),
        ("FortiSwitch-148F v7.2.5,build0345", "7.2.5"),
        ("TP-LINK JetStream Switch", None),
    ],
)
def test_firmware_from_sysdescr(descr: str, firmware: str | None) -> None:
    from datetime import UTC, datetime

    live = map_switch_live({"system.descr[sysDescr.0]": {"lastvalue": descr, "clock": "0"}}, datetime.now(UTC))
    assert live is not None and live.firmware == firmware
