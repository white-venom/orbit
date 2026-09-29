"""Live-audit fixes: network charts (all cards added up), the Networks → devices link (all IPs), open ports and
risky software on the Security page, "today / yesterday" for the last update, and the Agent updates list."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import login
from fastapi.testclient import TestClient
from test_zabbix import NOW, make_transport

from app import risk
from app.models import AgentUpdateStatus, Device
from app.providers.demo import DEMO_SHARED_PC, DEMO_TRADING_PC
from app.providers.zabbix import ZabbixClient, ZabbixProvider, sum_series


def ts(sec: int) -> datetime:
    return datetime.fromtimestamp(sec, UTC)


# ---- 1. Network chart: every network card, added up per time bucket ---------------------------------------


def test_sum_series_adds_cards_with_offset_timestamps() -> None:
    base = 1_790_000_040  # a minute boundary
    nic_a = [(ts(base + 60 * i + 37), 1000.0 + i) for i in range(10)]  # collected at :37
    nic_b = [(ts(base + 60 * i + 52), 50.0) for i in range(10)]  # at :52
    got = sum_series([nic_a, nic_b])
    assert len(got) == 10  # one point per minute, not 20 half-filled ones
    assert [v for _, v in got] == [1050.0 + i for i in range(10)]
    assert all(int(t.timestamp()) % 60 == 0 for t, _ in got)


def test_sum_series_keeps_real_gaps_and_fills_one_late_sample() -> None:
    base = 1_790_000_040
    minutes = [m for m in range(20) if not 5 <= m < 15]  # both cards silent for 10 minutes (PC off)
    nic_a = [(ts(base + 60 * m + 5), 10.0) for m in minutes]
    nic_b = [(ts(base + 60 * m + 30), 1.0) for m in minutes if m != 17]  # one late / lost sample
    got = {int(t.timestamp()): v for t, v in sum_series([nic_a, nic_b])}
    assert sorted(got) == [base + 60 * m for m in minutes]  # no invented points inside the gap
    assert got[base + 60 * 17] == 11.0  # the missing sample of card B is taken from its neighbour: no dip


def test_sum_series_single_and_empty() -> None:
    one = [(ts(100), 1.0), (ts(40), 2.0)]
    assert sum_series([one, []]) == sorted(one)
    assert sum_series([]) == [] and sum_series([[], []]) == []


def _metrics_provider(calls: list[dict[str, Any]]) -> ZabbixProvider:
    items = [
        {"itemid": "11", "hostid": "10101", "key_": 'net.if.in["{GUID-A}"]', "value_type": "3", "lastvalue": "5"},
        {"itemid": "12", "hostid": "10101", "key_": 'net.if.in["{GUID-B}"]', "value_type": "3", "lastvalue": "7"},
        {"itemid": "21", "hostid": "10101", "key_": 'net.if.out["{GUID-A}"]', "value_type": "3", "lastvalue": "1"},
        {"itemid": "31", "hostid": "10101", "key_": "system.cpu.util", "value_type": "0", "lastvalue": "3"},
    ]
    start = NOW - NOW % 60 - 600
    offset = {"11": 7, "12": 41, "21": 9, "31": 3}
    value = {"11": 1000.0, "12": 24.0, "21": 300.0, "31": 12.5}

    def history(p: dict[str, Any]) -> list[dict[str, Any]]:
        (iid,) = p["itemids"]
        return [
            {"itemid": iid, "clock": str(start + 60 * i + offset[iid]), "value": str(value[iid])} for i in range(10)
        ]

    def trends(p: dict[str, Any]) -> list[dict[str, Any]]:
        (iid,) = p["itemids"]
        hour = NOW - NOW % 3600
        return [{"itemid": iid, "clock": str(hour - 3600 * i), "value_avg": str(value[iid])} for i in range(3)]

    handlers = {"item.get": lambda p: items, "history.get": history, "trend.get": trends}
    return ZabbixProvider(ZabbixClient("http://z", "t", transport=make_transport(handlers, calls)), cache_seconds=0)


@pytest.mark.parametrize("range_", ["1h", "24h", "7d"])
def test_device_network_chart_adds_every_card(range_: str) -> None:
    calls: list[dict[str, Any]] = []
    provider = _metrics_provider(calls)
    d = Device(id=1, device_key="k", serial="k", hostname="PC", type="pc", state="approved", zabbix_host_id="10101")
    rx = provider.device_metrics(d, "rx", range_)
    assert rx and {v for _, v in rx} == {1024.0}  # 1000 + 24: both cards, like the "now" value
    assert len(rx) == (3 if range_ == "7d" else 10)
    tx = provider.device_metrics(d, "tx", range_)
    assert {v for _, v in tx} == {300.0}
    cpu = provider.device_metrics(d, "cpu", range_)  # single item: unchanged
    assert {v for _, v in cpu} == {12.5} and len(cpu) == (3 if range_ == "7d" else 10)
    method = "trend.get" if range_ == "7d" else "history.get"
    asked = [c["body"]["params"]["itemids"] for c in calls if c["body"]["method"] == method]
    assert ["11"] in asked and ["12"] in asked


# ---- 2. Networks → devices: all of a device's IPs ------------------------------------------------------------


def test_device_list_network_filter_matches_networks_page(admin: TestClient) -> None:
    nets = {n["cidr"]: n for n in admin.get("/api/networks").json()["items"]}
    trading = nets["192.168.72.0/24"]
    r = admin.get("/api/devices", params={"network": "192.168.72.0/24", "limit": 500})
    assert r.status_code == 200
    names = {d["hostname"] for d in r.json()["items"]}
    assert r.json()["total"] == trading["devices_total"]
    # The shared PC's primary IP is on the office LAN; its second card is on the trading LAN.
    shared = next(d for d in admin.get("/api/devices", params={"q": DEMO_SHARED_PC}).json()["items"])
    assert not shared["primary_ip"].startswith("192.168.72.")
    assert {DEMO_SHARED_PC, DEMO_TRADING_PC} <= names
    # The old text search only found primary IPs, so it missed the shared PC.
    by_text = admin.get("/api/devices", params={"q": "192.168.72.", "limit": 500}).json()["items"]
    assert DEMO_SHARED_PC not in {d["hostname"] for d in by_text}
    # Every network row agrees with its device list.
    for n in nets.values():
        got = admin.get("/api/devices", params={"network": n["cidr"], "limit": 1}).json()["total"]
        assert got == n["devices_total"], n["cidr"]
    # A host address is widened to its network; garbage is a clear 422.
    widened = admin.get("/api/devices", params={"network": "192.168.72.9/24"}).json()
    assert widened["total"] == trading["devices_total"]
    bad = admin.get("/api/devices", params={"network": "192.168.72"})
    assert bad.status_code == 422 and "not a valid network" in bad.json()["detail"]


# ---- 3. Open ports: one service, many addresses ----------------------------------------------------------------

RDP_EVERYWHERE = [
    {"proto": "tcp", "port": 3389, "address": "0.0.0.0", "process": "svchost"},
    {"proto": "tcp", "port": 3389, "address": "::", "process": "svchost"},
    {"proto": "udp", "port": 3389, "address": "0.0.0.0", "process": "svchost"},
    {"proto": "udp", "port": 3389, "address": "::", "process": "svchost"},
    {"proto": "tcp", "port": 5900, "address": "0.0.0.0", "process": "vncserver"},
    {"proto": "tcp", "port": 5900, "address": "::", "process": "vncserver"},
    {"proto": "tcp", "port": 139, "address": "192.168.5.68", "process": "System"},
    {"proto": "tcp", "port": 139, "address": "192.168.72.68", "process": "System"},
    {"proto": "udp", "port": 1900, "address": "127.0.0.1", "process": "svchost"},  # loopback: never risky
]


def test_risky_services_count_each_service_once() -> None:
    services = risk.risky_services(RDP_EVERYWHERE, "pc")
    assert [(s["port"], s["name"], s["severity"]) for s in services] == [
        (5900, "VNC", "critical"),
        (139, "NetBIOS file sharing", "warning"),
        (3389, "Remote Desktop (RDP)", "warning"),
    ]
    assert next(s for s in services if s["port"] == 3389)["protos"] == ["tcp", "udp"]
    now = datetime.now(UTC)
    issues = [i for i in risk.security_issues("pc", RDP_EVERYWHERE, {}, {}, now) if i["kind"] == "risky_port"]
    assert [i["port"] for i in issues] == [5900, 139, 3389]  # worst first, one per service


def test_security_page_risky_ports_count_devices_once(admin: TestClient) -> None:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.query(Device).filter_by(hostname=DEMO_TRADING_PC).one()
        d.open_ports = RDP_EVERYWHERE
        db.commit()
        dev_id = d.id
    page = admin.get("/api/security").json()
    issues = [i for i in page["issues"] if i["device_id"] == dev_id and i["kind"] == "risky_port"]
    assert sorted(i["port"] for i in issues) == [139, 3389, 5900]
    vnc = next(g for g in page["risky_ports"] if g["port"] == 5900)
    assert vnc["severity"] == "critical" and vnc["proto"] == "tcp" and vnc["device_count"] >= 1
    detail = admin.get(f"/api/devices/{dev_id}").json()
    assert [i["port"] for i in detail["security_issues"] if i["kind"] == "risky_port"] == [5900, 139, 3389]


# ---- 8. Risky software -------------------------------------------------------------------------------------------


def _sw(*names: str) -> list[dict[str, Any]]:
    return [{"name": n, "version": "1.0", "publisher": "", "installed_on": None} for n in names]


def test_risky_software_rules() -> None:
    found = risk.risky_software(
        _sw(
            "UltraViewer",
            "RealVNC Server",
            "VNC Viewer 7.12",  # a viewer only connects out
            "Mesh Agent",  # Orbit's own remote access
            "Zabbix Agent 2 (64-bit)",
            "Microsoft Teams",
            "µTorrent",
            "qBittorrent 4.6.2",
            "Steam",
            "Steamworks Common Redistributables",
            "TightVNC",
            "TightVNC Viewer",  # same rule as TightVNC: one finding
            "Google Chrome",
            "Chrome Remote Desktop Host",
        )
    )
    by_rule = {f["rule"]: f for f in found}
    assert set(by_rule) == {
        "UltraViewer",
        "RealVNC Server",
        "µTorrent",
        "qBittorrent",
        "Steam",
        "TightVNC",
        "Chrome Remote Desktop",
    }
    assert by_rule["UltraViewer"]["severity"] == "critical" and by_rule["UltraViewer"]["category"] == "remote_control"
    assert by_rule["qBittorrent"]["severity"] == "warning" and by_rule["Steam"]["category"] == "game"
    assert "Fix" not in by_rule["UltraViewer"]["reason"] and "Uninstall UltraViewer" in by_rule["UltraViewer"]["fix"]
    assert [f["severity"] for f in found] == sorted((f["severity"] for f in found), key=risk.SEVERITY_ORDER.__getitem__)
    assert risk.risky_software(_sw("AnyDesk\x00")) and risk.risky_software(None) == []


def test_risky_software_issues_skip_tools_whose_port_is_already_flagged() -> None:
    now = datetime.now(UTC)
    ports = [{"proto": "tcp", "port": 7070, "address": "0.0.0.0", "process": "AnyDesk"}]
    issues = risk.security_issues("pc", ports, {}, {}, now, software=_sw("AnyDesk", "UltraViewer", "Steam"))
    titles = [(i["kind"], i["title"], i["severity"]) for i in issues]
    assert ("risky_port", "AnyDesk open on port 7070 (AnyDesk)", "critical") in titles
    assert ("risky_software", "UltraViewer installed", "critical") in titles
    assert ("risky_software", "Steam installed", "warning") in titles
    assert not any(t == "AnyDesk installed" for _, t, _ in titles)  # the open port already says it
    ultra = next(i for i in issues if i["title"] == "UltraViewer installed")
    assert ultra["detail"].startswith("Remote-control tool. ") and "Fix: Uninstall UltraViewer" in ultra["detail"]


def test_risky_software_on_device_page_and_security_page(admin: TestClient) -> None:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.query(Device).filter_by(hostname=DEMO_TRADING_PC).one()
        d.software = [*(d.software or []), *_sw("UltraViewer", "RealVNC Server")]
        db.commit()
        dev_id = d.id
    detail = admin.get(f"/api/devices/{dev_id}").json()
    assert {s["rule"] for s in detail["risky_software"]} >= {"UltraViewer", "RealVNC Server"}
    kinds = {(i["kind"], i["title"]) for i in detail["security_issues"]}
    assert ("risky_software", "UltraViewer installed") in kinds
    assert ("risky_software", "RealVNC Server installed") in kinds
    page = admin.get("/api/security").json()
    mine = [i for i in page["issues"] if i["device_id"] == dev_id and i["kind"] == "risky_software"]
    assert {i["title"] for i in mine} >= {"UltraViewer installed", "RealVNC Server installed"}
    assert all(i["severity"] == "critical" for i in mine)


# ---- 6. "Last update installed today / yesterday / N days ago" ---------------------------------------------------


def test_days_ago_text_uses_india_calendar_days() -> None:
    now = datetime(2026, 9, 28, 9, 0, tzinfo=UTC)  # 14:30 IST
    assert risk.days_ago_text(now - timedelta(hours=2), now) == "today"
    assert risk.days_ago_text(datetime(2026, 9, 27, 19, 0, tzinfo=UTC), now) == "today"  # 00:30 IST on the 28th
    assert risk.days_ago_text(now - timedelta(hours=23), now) == "yesterday"
    assert risk.days_ago_text(now - timedelta(days=3), now) == "3 days ago"


@pytest.mark.parametrize(("hours", "text"), [(23, "yesterday"), (2, "today"), (24 * 5, "5 days ago")])
def test_updates_pending_detail_never_says_0_days(hours: int, text: str) -> None:
    now = datetime(2026, 9, 28, 9, 0, tzinfo=UTC)
    last = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sec = {"windows_update": {"pending_count": 2, "last_installed_at": last}}
    (issue,) = risk.security_issues("pc", [], sec, {}, now)
    assert issue["detail"] == f"2 Windows updates waiting to install. Last update installed {text}."
    assert "0 days" not in issue["detail"]


# ---- 5. Agent updates: devices with no Orbit agent are not listed ----------------------------------------------------


def test_agent_updates_leaves_out_devices_without_an_orbit_agent(client: TestClient) -> None:
    assert login(client).status_code == 200
    # Creating a rollout needs "confirm it's you" (test_step_up.py).
    assert client.post("/api/auth/step-up", json={"password": "orbit-admin-123"}).status_code == 200
    before = client.get("/api/agent-updates").json()
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.query(Device).filter_by(hostname=DEMO_TRADING_PC).one()
        d.agent_version = None  # like the Orbit VM's own Zabbix host, approved by mistake
        db.query(AgentUpdateStatus).filter_by(device_id=d.id).delete()
        db.commit()
        dev_id = d.id
    page = client.get("/api/agent-updates").json()
    assert dev_id not in {x["device_id"] for x in page["devices"]}
    t = page["totals"]
    assert t["no_agent_version"] == before["totals"]["no_agent_version"] + 1
    assert t["devices"] == len(page["devices"]) == before["totals"]["devices"] - 1
    # A PC with an old agent (0.1.0, no updater) stays listed as "not checking in".
    assert any(x["state"] == "not_checking_in" and x["current_version"] == "0.1.0" for x in page["devices"])
    # Room targets read "Branch → Room".
    room = client.get("/api/tree").json()[0]["rooms"][0]
    body = {"version": "0.2.0", "target": "rooms", "target_ids": [room["id"]]}
    r = client.post("/api/agent-updates/rollouts", json=body)
    assert r.status_code == 201 and " → " in r.json()["target_labels"][0]
