from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import db_url_for
from sqlalchemy.orm import Session

from app.db import Base, make_engine, make_sessionmaker
from app.models import Device, Event, Line
from app.providers.zabbix import (
    ZabbixClient,
    ZabbixError,
    ZabbixProvider,
    map_device_live,
    map_inventory,
    map_line_live,
    map_outside,
    map_sessions,
    sync_hosts,
)

NOW = int(time.time())

INVENTORY = {
    "hostname": "WIN-OBU4J742GQC",
    "logged_in_user": None,
    "manufacturer": "Gigabyte Technology Co., Ltd.",
    "model": "B760M H",
    "bios_serial": "Default string",
    "bios_serial_is_placeholder": True,
    "system_uuid": "03FF0210-04E0-0506-9E06-850700080009",
    "baseboard_serial": "Default string",
    "device_key": "03FF0210-04E0-0506-9E06-850700080009",
    "device_key_source": "system_uuid",
    "cpu": "Intel(R) Core(TM) i5-14600K",
    "cpu_cores": 14,
    "cpu_threads": 20,
    "ram_gb": 32,
    "disks": [{"name": "C:", "size_gb": 243.7, "free_gb": 177.6, "media": "ssd"}],
    "os": {
        "name": "Microsoft Windows Server 2022 Standard",
        "version": "10.0.20348",
        "display_version": "21H2",
        "build": "20348.2700",
        "product_type": "server",
        "install_date": "2024-01-10T00:00:00Z",
        "last_boot_at": "2026-09-22T01:00:00Z",
    },
    "uptime_seconds": 201234,
    "agent_version": "0.1.0",
}
IPS = [
    {
        "interface": "Ethernet",
        "description": "Realtek",
        "family": "ipv4",
        "ip": "192.168.5.67",
        "prefix": 24,
        "mac": "10:FF:E0:06:9E:85",
        "gateway": "192.168.5.1",
        "dhcp": False,
        "apipa": False,
        "speed_mbps": 1000,
    },
    {
        "interface": "Ethernet 2",
        "family": "ipv4",
        "ip": "192.168.10.5",
        "prefix": 24,
        "mac": "10:FF:E0:06:9E:86",
        "gateway": None,
        "dhcp": False,
    },
]
SESSIONS = [
    {
        "session_id": 3,
        "username": "Pankaj",
        "domain": "WIN",
        "state": "active",
        "client_name": "BR1-R1-PC01",
        "client_ip": "10.10.1.100",
        "logon_at": "2026-09-24T03:10:02Z",
        "idle_seconds": 28,
        "processes": [
            {"name": "chrome", "title": "Gmail - Google Chrome", "cpu_pct": 1.2, "mem_mb": 1859.3, "count": 16},
            {"name": "tally", "title": None, "cpu_pct": None, "mem_mb": 200, "count": 1},
        ],
    },
    {
        "session_id": 4,
        "username": "Sujeet",
        "state": "disconnected",
        "client_name": "DESKTOP-X",
        "client_ip": "10.10.2.5",
        "logon_at": "2026-09-24T04:00:00Z",
        "idle_seconds": 900,
        "processes": [],
    },
    {"session_id": 5, "username": "broken"},  # no logon_at -> skipped
]
SECURITY = {
    "antivirus": {"name": "Microsoft Defender Antivirus", "enabled": True, "up_to_date": True, "signature_age_days": 0},
    "windows_update": {"pending_count": None, "last_installed_at": "2026-09-24T09:58:23Z", "reboot_required": False},
}


def item(
    hostid: str, key: str, value: Any, clock: int = NOW, itemid: str | None = None, value_type: int = 4
) -> dict[str, Any]:
    return {
        "itemid": itemid or f"{hostid}-{key}",
        "hostid": hostid,
        "key_": key,
        "lastvalue": value if isinstance(value, str) else json.dumps(value),
        "lastclock": str(clock),
        "value_type": str(value_type),
    }


def host_items() -> list[dict[str, Any]]:
    return [
        item("10101", "agent.ping", "1", value_type=3),
        item("10101", "system.uptime", "201234", value_type=3),
        item("10101", "system.cpu.util", "37.456", value_type=0),
        item("10101", "vm.memory.util", "61.2", value_type=0),
        item("10101", 'net.if.in["Ethernet"]', "1000000", value_type=3),
        item("10101", 'net.if.in["Ethernet 2"]', "500", value_type=3),
        item("10101", 'net.if.out["Ethernet"]', "250000", value_type=3),
        item("10101", "orbit.internet", "lan_only"),
        item("10101", "orbit.inventory", INVENTORY),
        item("10101", "orbit.ips", IPS),
        item(
            "10101",
            "orbit.software",
            [{"name": "AnyDesk", "version": "8.1", "publisher": "AnyDesk", "installed_on": None, "scope": "user"}],
        ),
        item(
            "10101",
            "orbit.ports",
            [{"proto": "tcp", "port": 3389, "address": "0.0.0.0", "process": "svchost", "pid": 1234}],
        ),
        item("10101", "orbit.security", SECURITY),
        item(
            "10101",
            "orbit.idle",
            [
                {"user": "WIN\\SUJEET", "session_id": 5, "last_input_at": "2026-09-25T04:51:12Z", "idle_seconds": 157},
                {"user": "WIN\\PANKAJ", "session_id": 3, "last_input_at": "2026-09-25T04:53:00Z", "idle_seconds": 20},
            ],
        ),
        item("10101", "orbit.sessions", SESSIONS),
        # A stale PC
        item("10102", "agent.ping", "1", clock=NOW - 3600, value_type=3),
        item(
            "10102",
            "orbit.inventory",
            {
                **INVENTORY,
                "bios_serial": "PF3ABC12",
                "bios_serial_is_placeholder": False,
                "device_key": "PF3ABC12",
                "os": {"name": "Windows 11 Pro", "product_type": "workstation"},
            },
        ),
    ]


def make_transport(
    handlers: dict[str, Callable[[dict[str, Any]], Any]], calls: list[dict[str, Any]]
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append({"body": body, "auth": request.headers.get("authorization")})
        method = body["method"]
        if method not in handlers:
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "error": {"code": -32602, "message": "Invalid params.", "data": method},
                    "id": body["id"],
                },
            )
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "result": handlers[method](body["params"]), "id": body["id"]}
        )

    return httpx.MockTransport(handler)


def default_handlers() -> dict[str, Callable[[dict[str, Any]], Any]]:
    return {
        "apiinfo.version": lambda p: "7.0.4",
        "host.get": lambda p: [
            {"hostid": "10101", "host": "WIN-OBU4J742GQC", "name": "WIN-OBU4J742GQC", "status": "0"},
            {"hostid": "10102", "host": "HO-R1-PC05", "name": "HO-R1-PC05", "status": "0"},
            {"hostid": "10200", "host": "LINE-AIRTEL", "name": "LINE-AIRTEL", "status": "0"},
        ],
        "item.get": lambda p: [i for i in host_items() if not p.get("hostids") or i["hostid"] in p["hostids"]],
        "trigger.get": lambda p: [{"triggerid": "1", "priority": "4", "hosts": [{"hostid": "10102"}]}],
        "trend.get": lambda p: [
            {"itemid": p["itemids"][0], "clock": str(NOW - 7200), "value_avg": "0.5"},
            {"itemid": p["itemids"][0], "clock": str(NOW - 3600), "value_avg": "1"},
        ],
        "history.get": lambda p: [{"clock": str(NOW - 60), "value": "10.5"}, {"clock": str(NOW), "value": "12"}],
    }


@pytest.fixture
def calls() -> list[dict[str, Any]]:
    return []


@pytest.fixture
def zclient(calls: list[dict[str, Any]]) -> ZabbixClient:
    return ZabbixClient("http://zabbix.local/zabbix", "TOKEN123", transport=make_transport(default_handlers(), calls))


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(db_url_for(tmp_path, "z.db"))
    Base.metadata.create_all(engine)
    session = make_sessionmaker(engine)()
    yield session
    session.close()
    engine.dispose()


def test_client_bearer_auth_and_url(zclient: ZabbixClient, calls: list[dict[str, Any]]) -> None:
    assert zclient.url == "http://zabbix.local/zabbix/api_jsonrpc.php"
    assert zclient.api_version() == "7.0.4"
    assert calls[-1]["auth"] is None  # apiinfo.version must be called without auth
    zclient.host_get()
    assert calls[-1]["auth"] == "Bearer TOKEN123"
    assert calls[-1]["body"]["jsonrpc"] == "2.0"


def test_client_errors(zclient: ZabbixClient) -> None:
    with pytest.raises(ZabbixError, match="Invalid params"):
        zclient.call("nope.get", {})
    bad = ZabbixClient("http://z", "t", transport=httpx.MockTransport(lambda r: httpx.Response(500, text="boom")))
    with pytest.raises(ZabbixError):
        bad.host_get()


def _by_key(hostid: str) -> dict[str, dict[str, Any]]:
    return {i["key_"]: i for i in host_items() if i["hostid"] == hostid}


def test_map_device_live() -> None:
    now = datetime.fromtimestamp(NOW, UTC)
    live = map_device_live(_by_key("10101"), now)
    assert live.online == "online"
    assert live.internet == "lan_only"
    assert live.uptime_seconds == 201234
    assert live.cpu_pct == 37.5 and live.ram_pct == 61.2
    assert live.rx_bps == 1000500 and live.tx_bps == 250000
    assert live.logged_in_user == "WIN\\PANKAJ"
    assert live.last_input_at == datetime(2026, 9, 25, 4, 53, tzinfo=UTC)
    assert live.health == "ok"

    stale = map_device_live(_by_key("10102"), now)
    assert stale.online == "offline" and stale.internet == "offline" and stale.health == "critical"
    assert map_device_live({}, now).online == "unknown"

    warn = map_device_live(_by_key("10101"), now, [{"severity": "3"}])
    assert warn.health == "warning"


def test_map_inventory_uses_device_key() -> None:
    inv = map_inventory(_by_key("10101"))
    assert inv["device_key"] == "03FF0210-04E0-0506-9E06-850700080009"
    assert inv["serial"] == inv["device_key"]  # BIOS serial is a placeholder
    assert inv["hardware"]["bios_serial"] == "Default string"
    assert inv["hardware"]["cpu_cores"] == 14 and inv["hardware"]["disks"][0]["media"] == "ssd"
    assert inv["os"] == {
        "name": "Microsoft Windows Server 2022 Standard",
        "version": "21H2",
        "build": "20348.2700",
        "install_date": "2024-01-10T00:00:00Z",
        "last_boot_at": "2026-09-22T01:00:00Z",
    }
    assert inv["ips"][0] == {
        "interface": "Ethernet",
        "description": "Realtek",
        "ip": "192.168.5.67",
        "prefix": 24,
        "mac": "10:FF:E0:06:9E:85",
        "gateway": "192.168.5.1",
        "dhcp": False,
    }
    assert inv["open_ports"] == [{"proto": "tcp", "port": 3389, "address": "0.0.0.0", "process": "svchost"}]
    assert inv["security"]["windows_update"] == {"pending_count": None, "last_installed_at": "2026-09-24T09:58:23Z"}
    assert inv["security"]["antivirus"] == {"name": "Microsoft Defender Antivirus", "enabled": True, "up_to_date": True}
    assert inv["agent_version"] == "0.1.0"

    real = map_inventory(_by_key("10102"))
    assert real["serial"] == "PF3ABC12" and real["device_key"] == "PF3ABC12"


def test_map_sessions() -> None:
    sessions = map_sessions(json.dumps(SESSIONS))
    assert len(sessions) == 2
    s = sessions[0]
    assert s.session_id == 3 and s.username == "Pankaj" and s.state == "active"
    assert s.client_name == "BR1-R1-PC01" and s.logon_at == datetime(2026, 9, 24, 3, 10, 2, tzinfo=UTC)
    assert s.processes[0].name == "chrome" and s.processes[0].mem_mb == 1859.3
    assert s.processes[1].cpu_pct is None
    assert sessions[1].state == "disconnected"
    assert map_sessions("not json") == [] and map_sessions(None) == []


def test_map_line_live() -> None:
    line = Line(id=1, name="Airtel", kind="leased", static_ips=["203.0.113.10", "203.0.113.11"])
    inside = {
        "icmpping": item("1", "icmpping", "1"),
        "icmppingsec": item("1", "icmppingsec", "0.012"),
        "icmppingloss": item("1", "icmppingloss", "0"),
    }
    probe_ok = {
        "icmpping[203.0.113.10]": item("9", "icmpping[203.0.113.10]", "1"),
        "icmppingsec[203.0.113.10]": item("9", "icmppingsec[203.0.113.10]", "0.03"),
        "icmpping[203.0.113.11]": item("9", "icmpping[203.0.113.11]", "1"),
    }
    lv = map_line_live(line, inside, probe_ok)
    assert lv.state == "up" and lv.latency_ms == 12.0 and lv.inside_ok and lv.outside_ok
    assert lv.static_ip_checks[0].latency_ms == 30.0

    probe_half = {**probe_ok, "icmpping[203.0.113.11]": item("9", "icmpping[203.0.113.11]", "0")}
    assert map_line_live(line, inside, probe_half).state == "degraded"
    down_inside = {**inside, "icmpping": item("1", "icmpping", "0")}
    probe_down = {k: item("9", k, "0") for k in ("icmpping[203.0.113.10]", "icmpping[203.0.113.11]")}
    assert map_line_live(line, down_inside, probe_down).state == "down"
    assert map_line_live(line, {}, {}).state == "unknown"


OUTSIDE = {
    "checked_at": "2026-09-25T07:00:00Z",
    "source_public_ip": "198.51.100.7",
    "targets": [
        # ping OK
        {"ip": "203.0.113.10", "ping_ok": True, "ping_ms": 14, "ports": [{"port": 443, "open": True}]},
        # ping dropped by the firewall, but a port answers -> still reachable, no latency
        {"ip": "203.0.113.11", "ping_ok": False, "ping_ms": None, "ports": [{"port": 443, "open": True}]},
        # nothing answers
        {"ip": "203.0.113.20", "ping_ok": False, "ping_ms": None, "ports": [{"port": 443, "open": False}]},
        {"ip": "203.0.113.21", "ping_ok": False, "ping_ms": None, "ports": []},
    ],
}


def test_map_outside() -> None:
    now = datetime.fromtimestamp(NOW, UTC)
    got = map_outside([item("10103", "orbit.outside", OUTSIDE)], now)
    assert got["203.0.113.10"].outside_ok is True and got["203.0.113.10"].latency_ms == 14.0
    assert got["203.0.113.11"].outside_ok is True and got["203.0.113.11"].latency_ms is None
    assert got["203.0.113.20"].outside_ok is False and got["203.0.113.21"].outside_ok is False

    # Older than 10 minutes -> ignored; broken values -> ignored.
    assert map_outside([item("10103", "orbit.outside", OUTSIDE, clock=NOW - 601)], now) == {}
    assert map_outside([item("10103", "orbit.outside", "not json")], now) == {}
    assert map_outside([item("10103", "orbit.outside", {"targets": [], "error": "no targets file"})], now) == {}

    # Two checkers: the newer value wins per IP.
    newer = {"targets": [{"ip": "203.0.113.10", "ping_ok": False, "ping_ms": None, "ports": []}]}
    both = map_outside(
        [
            item("10104", "orbit.outside", newer, clock=NOW - 10),
            item("10103", "orbit.outside", OUTSIDE, clock=NOW - 60),
        ],
        now,
    )
    assert both["203.0.113.10"].outside_ok is False and both["203.0.113.11"].outside_ok is True


def test_map_line_live_with_outside_checker() -> None:
    now = datetime.fromtimestamp(NOW, UTC)
    outside = map_outside([item("10103", "orbit.outside", OUTSIDE)], now)
    inside = {"icmpping": item("1", "icmpping", "1"), "icmppingsec": item("1", "icmppingsec", "0.012")}

    ok_line = Line(id=1, name="Airtel", kind="leased", static_ips=["203.0.113.10", "203.0.113.11"])
    lv = map_line_live(ok_line, inside, {}, outside)
    assert [(c.ip, c.outside_ok, c.latency_ms) for c in lv.static_ip_checks] == [
        ("203.0.113.10", True, 14.0),
        ("203.0.113.11", True, None),
    ]
    assert lv.outside_ok is True and lv.state == "up"

    # One of its IPs answers -> the line is reachable from outside (but degraded).
    half = Line(id=2, name="Jio", kind="leased", static_ips=["203.0.113.20", "203.0.113.10"])
    lv = map_line_live(half, inside, {}, outside)
    assert lv.outside_ok is True and lv.state == "degraded"

    dead = Line(id=3, name="BSNL", kind="leased", static_ips=["203.0.113.20", "203.0.113.21"])
    lv = map_line_live(dead, {}, {}, outside)
    assert lv.outside_ok is False and [c.outside_ok for c in lv.static_ip_checks] == [False, False]

    # IP not covered by the checker, no probe -> unknown.
    other = Line(id=4, name="Other", kind="leased", static_ips=["203.0.113.99"])
    lv = map_line_live(other, {}, {}, outside)
    assert lv.outside_ok is None and lv.static_ip_checks[0].outside_ok is None and lv.state == "unknown"


def test_provider_line_live_reads_outside_checker(calls: list[dict[str, Any]]) -> None:
    # The provider compares with the real clock: take it now, not NOW (set at import; a long suite makes it stale).
    now = int(time.time())
    fresh = [item("10103", "orbit.outside", OUTSIDE, clock=now - 30)]
    stale = [item("10103", "orbit.outside", OUTSIDE, clock=now - 3600)]
    current = {"items": fresh}

    def item_get(p: dict[str, Any]) -> list[dict[str, Any]]:
        if p.get("filter", {}).get("key_") == "orbit.outside":
            return current["items"]
        return []

    handlers = {**default_handlers(), "item.get": item_get, "host.get": lambda p: []}
    client = ZabbixClient("http://z", "t", transport=make_transport(handlers, calls))
    provider = ZabbixProvider(client, cache_seconds=0)
    lines = [
        Line(id=1, name="Airtel", kind="leased", static_ips=["203.0.113.10", "203.0.113.20"]),
        Line(id=2, name="Jio", kind="leased", static_ips=["203.0.113.20", "203.0.113.21"]),
        Line(id=3, name="Broadband", kind="broadband", static_ips=[]),
    ]
    live = provider.line_live(lines)
    assert live[1].outside_ok is True
    assert [(c.outside_ok, c.latency_ms) for c in live[1].static_ip_checks] == [(True, 14.0), (False, None)]
    assert live[2].outside_ok is False
    assert live[3].outside_ok is None and live[3].static_ip_checks == []
    sent = [c["body"]["params"] for c in calls if c["body"]["method"] == "item.get"]
    assert {"key_": "orbit.outside"} in [s.get("filter") for s in sent]

    current["items"] = stale  # no data within 10 minutes -> unknown
    live = provider.line_live(lines)
    assert live[1].outside_ok is None and all(c.outside_ok is None for c in live[1].static_ip_checks)
    assert live[1].state == "unknown"


def test_provider_device_live_and_sessions(zclient: ZabbixClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # The fake items are stamped with NOW (module import time); the full suite runs longer than the
    # 3-minute freshness window, so judge freshness at NOW.
    monkeypatch.setattr("app.providers.zabbix.utcnow", lambda: datetime.fromtimestamp(NOW, UTC))
    provider = ZabbixProvider(zclient)
    d1 = Device(
        id=1, device_key="k1", serial="k1", hostname="WIN", type="rdp_server", state="approved", zabbix_host_id="10101"
    )
    d2 = Device(id=2, device_key="k2", serial="k2", hostname="PC", type="pc", state="approved", zabbix_host_id="10102")
    d3 = Device(id=3, device_key="k3", serial="k3", hostname="SW", type="switch", state="approved")
    live = provider.device_live([d1, d2, d3])
    assert live[1].online == "online" and live[1].health == "ok"
    assert live[2].online == "offline"
    assert live[3].online == "unknown"
    sessions = provider.sessions([d1])
    assert [s.session_id for s in sessions[1]] == [3, 4]
    pts = provider.device_metrics(d1, "cpu", "1h")
    assert [p[1] for p in pts] == [10.5, 12.0]
    pts7 = provider.device_metrics(d1, "cpu", "7d")
    assert [p[1] for p in pts7] == [0.5, 1.0]


def test_sync_hosts_creates_pending_and_updates(db: Session, zclient: ZabbixClient) -> None:
    db.add(Line(name="Airtel", kind="leased", isp="Airtel", static_ips=[], zabbix_host_id="10200"))
    db.commit()
    result = sync_hosts(db, zclient)
    assert (result.created, result.updated) == (2, 0)
    server = db.query(Device).filter_by(zabbix_host_id="10101").one()
    assert server.state == "pending"
    assert server.type == "rdp_server"  # it has orbit.sessions
    assert server.device_key == "03FF0210-04E0-0506-9E06-850700080009"
    assert server.serial == server.device_key
    assert server.primary_ip == "192.168.5.67"
    assert server.hardware["model"] == "B760M H"
    assert server.software[0]["name"] == "AnyDesk"
    pc = db.query(Device).filter_by(zabbix_host_id="10102").one()
    assert pc.serial == "PF3ABC12" and pc.type == "pc"
    assert db.query(Event).filter_by(kind="new_device").count() == 2
    assert db.query(Device).filter_by(hostname="LINE-AIRTEL").count() == 0

    # Second run: same identity -> update, no duplicates. An approved device stays approved.
    server.state = "approved"
    db.commit()
    result = sync_hosts(db, zclient)
    assert (result.created, result.updated) == (0, 2)
    assert db.query(Device).count() == 2
    assert db.query(Device).filter_by(zabbix_host_id="10101").one().state == "approved"

    # The admin says this approved machine is a shared PC, not an RDP server: sync must keep it.
    server = db.query(Device).filter_by(zabbix_host_id="10101").one()
    server.type = "pc"
    db.commit()
    sync_hosts(db, zclient)
    assert db.query(Device).filter_by(zabbix_host_id="10101").one().type == "pc"


def test_map_inventory_cleans_nul_characters_in_software() -> None:
    items = {
        "orbit.software": item(
            "1",
            "orbit.software",
            [
                {
                    "name": "Mesh Agent\u0000",
                    "version": "2026-02-16\u0000\u0000",
                    "publisher": "",
                    "installed_on": None,
                },
                {"name": "\u0000", "version": "1"},  # nothing left: dropped
            ],
        )
    }
    assert map_inventory(items)["software"] == [
        {"name": "Mesh Agent", "version": "2026-02-16", "publisher": "", "installed_on": None}
    ]


def test_sync_skips_hosts_without_orbit_items(db: Session, calls: list[dict[str, Any]]) -> None:
    # The Orbit VM monitors itself with the Linux template: agent.ping but no orbit.* items. It is not a device.
    vm = [
        item("10300", "agent.ping", "1", value_type=3),
        item("10300", "system.cpu.util", "3.1", value_type=0),
    ]
    handlers = {
        **default_handlers(),
        "host.get": lambda p: [
            {"hostid": "10102", "host": "HO-R1-PC05", "name": "HO-R1-PC05", "status": "0"},
            {"hostid": "10300", "host": "orbit-vm", "name": "orbit-vm", "status": "0"},
        ],
        "item.get": lambda p: [i for i in host_items() + vm if not p.get("hostids") or i["hostid"] in p["hostids"]],
    }
    client = ZabbixClient("http://z", "t", transport=make_transport(handlers, calls))
    result = sync_hosts(db, client)
    assert result.created == 1
    assert db.query(Device).filter_by(hostname="orbit-vm").count() == 0
    assert db.query(Device).filter_by(zabbix_host_id="10102").count() == 1


def test_sync_brings_back_retired_device_only_after_a_quiet_gap(db: Session, zclient: ZabbixClient) -> None:
    sync_hosts(db, zclient)
    pc = db.query(Device).filter_by(zabbix_host_id="10102").one()  # its agent.ping is from NOW - 3600
    pc.state, pc.room_id, pc.approved_at = "approved", None, datetime.now(UTC)
    db.commit()
    seen = pc.last_seen_at

    # Retired while its agent keeps reporting (no gap): stays retired.
    pc.state, pc.retired_at = "retired", datetime.now(UTC)
    db.commit()
    result = sync_hosts(db, zclient)
    assert result.revived == 0
    assert db.query(Device).filter_by(zabbix_host_id="10102").one().state == "retired"

    # The agent was quiet (last seen 2 h ago) and now reports again (reinstalled): back to Pending.
    pc = db.query(Device).filter_by(zabbix_host_id="10102").one()
    pc.last_seen_at = seen - timedelta(hours=1)
    db.commit()
    result = sync_hosts(db, zclient)
    assert result.revived == 1
    pc = db.query(Device).filter_by(zabbix_host_id="10102").one()
    assert (pc.state, pc.retired_at, pc.room_id, pc.approved_at) == ("pending", None, None, None)
    assert pc.last_seen_at == seen
    assert db.query(Event).filter(Event.title.like("Retired device is reporting again%")).count() == 1


def test_sync_never_moves_an_approved_device_to_another_zabbix_host(db: Session, zclient: ZabbixClient) -> None:
    # Security review D1: an approved device whose key a new Zabbix host reports stays on its old host (even a
    # gone one) until an admin decides; the new host is kept as a claim (test_identity_conflict.py has the rest).
    db.add(
        Device(
            device_key="PF3ABC12",
            serial="PF3ABC12",
            hostname="OLD-NAME",
            type="pc",
            state="approved",
            zabbix_host_id="99999",
            last_seen_at=datetime.now(UTC) - timedelta(days=2),
        )
    )
    db.commit()
    result = sync_hosts(db, zclient)
    assert result.conflicts == 1
    d = db.query(Device).filter_by(device_key="PF3ABC12").one()
    assert d.zabbix_host_id == "99999" and d.state == "approved"
    assert db.query(Event).filter_by(kind="duplicate_device", device_id=d.id).count() == 1


def test_regular_refresh_reads_the_mapped_orbit_keys_but_not_the_separately_read_ones() -> None:
    """Every orbit.* key the provider maps is in the 30-second refresh; the large items with their own readers
    (neighbour tables, work hours / app usage, PC events) are not; every orbit.* key of the templates is one or
    the other, so a new item needs a deliberate choice."""
    import re

    from app import discovery, pc_data
    from app.providers import zabbix as z

    prefixes = z.ITEM_SEARCH_PREFIXES
    mapped = [v for k, v in vars(z).items() if k.startswith("KEY_") and isinstance(v, str) and v.startswith("orbit.")]
    assert len(mapped) >= 15
    for key in mapped:
        assert any(key.startswith(p) for p in prefixes), key
    assert z.KEY_LINECHECK_PREFIX in z.ORBIT_ITEM_PREFIXES
    for key in (discovery.KEY_NEIGHBORS, pc_data.KEY_ACTIVITY, pc_data.KEY_EVENTS):
        assert key in z.SEPARATELY_READ_KEYS
        assert not any(key.startswith(p) for p in prefixes), key
    templates = Path(__file__).resolve().parents[2] / "infra" / "zabbix"
    keys = {
        k
        for f in templates.glob("*.yaml")
        for k in re.findall(r"key:\s*'?(orbit\.[A-Za-z0-9_.]+)", f.read_text("utf-8"))
    }
    assert "orbit.inventory" in keys
    for key in keys:
        # A master item (orbit.linecheck) counts as covered when its dependent items (orbit.linecheck.*) are read.
        assert key in z.SEPARATELY_READ_KEYS or any(f"{key}.".startswith(p) for p in prefixes), key
