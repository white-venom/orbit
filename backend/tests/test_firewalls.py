"""Firewall stats (Phase 1, read-only): Zabbix key mapping per brand, WAN/line mapping, health rules,
syslog threat counts and the FortiOS / SFOS API probes. Everything is mocked: no real device is contacted."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.firewalls import ApiCredentials, probe_api
from app.firewalls import credentials as fwcreds
from app.firewalls.fortigate import FortiGateClient
from app.firewalls.sophos import api_version_to_firmware
from app.firewalls.syslog import count_threats, is_blocked_threat, parse_kv
from app.models import Firewall, Line
from app.providers import zabbix_firewall as fwmap
from app.providers.base import LineLive, WanLive
from app.providers.zabbix import ZabbixClient, ZabbixProvider

NOW = int(time.time())
PIN = "ab" * 32


def item(hostid: str, key: str, value: Any, *, name: str = "", tags: dict[str, str] | None = None, vt: int = 0) -> dict:
    return {
        "itemid": f"{hostid}-{key}",
        "hostid": hostid,
        "key_": key,
        "name": name,
        "lastvalue": str(value),
        "lastclock": str(NOW),
        "value_type": str(vt),
        "units": "",
        "tags": [{"tag": k, "value": v} for k, v in (tags or {}).items()],
    }


def iface_items(hostid: str, idx: int, name: str, rx: float, tx: float, oper: int, alias: str = "") -> list[dict]:
    label = f"Interface {name}({alias})"
    tags = {"interface": name, "description": alias}
    return [
        item(hostid, f"net.if.in[ifHCInOctets.{idx}]", rx, name=f"{label}: Bits received", tags=tags),
        item(hostid, f"net.if.out[ifHCOutOctets.{idx}]", tx, name=f"{label}: Bits sent", tags=tags),
        item(hostid, f"net.if.status[ifOperStatus.{idx}]", oper, name=f"{label}: Operational status", tags=tags),
    ]


def fortigate_items(cpu: float = 12, mem: float = 40) -> list[dict]:
    h = "20001"
    return [
        item(h, "system.cpu.util[fgSysCpuUsage.0]", cpu),
        item(h, "vm.memory.util[memoryUsedPercentage.0]", mem),
        item(h, "net.ipv4.sessions[fgSysSesCount.0]", 1834, vt=3),
        item(h, "system.uptime[fgSysUpTime.0]", 864000.5),
        item(h, "system.hw.firmware", "v7.2.8,build1639,240313 (GA.F)", vt=1),
        item(h, "system.hw.model", "FortiGate-40F", vt=1),
        item(h, "system.hw.serialnumber", "FGT40FTK2209XXXX", vt=1),
        item(h, "system.name", "FGT-HO", vt=1),
        item(h, "zabbix[host,snmp,available]", 1, vt=3),
        item(h, "ips.blocked[fgIpsIntrusionsBlocked.0]", 0.01),
        item(
            h,
            "vpn.tunnel.status[fgVpnTunEntStatus.1]",
            2,
            name="VPN HO-to-BR1: Tunnel Status",
            tags={"tunnel": "HO-to-BR1"},
        ),
        item(h, "vpn.tunnel.status[fgVpnTunEntStatus.2]", 1, name="VPN HO-to-BR2: Tunnel Status"),
        *iface_items(h, 5, "wan1", 42_000_000, 8_000_000, 1, alias="Airtel"),
        *iface_items(h, 6, "wan2", 0, 0, 2),
        *iface_items(h, 7, "internal", 1, 1, 1),
    ]


def sophos_items() -> list[dict]:
    h = "20002"
    return [
        item(h, "system.cpu.util[hrProcessorLoad]", 20.5),
        item(h, "vm.memory.util[sfosMemoryPercentUsage.0]", 55, vt=3),
        item(h, "system.uptime[sfosUpTime.0]", 3600),
        item(h, "system.hw.firmware", "SFOS 21.0.0 GA-Build169", vt=1),
        item(h, "system.name", "XGS-BR1", vt=1),
        item(h, "net.tcp.established[tcpCurrEstab.0]", 12, vt=3),
        item(h, "vpn.tunnel.status[sfosIPSecVpnConnStatus.1]", 1, tags={"tunnel": "BR1-to-HO"}),
        item(h, "vpn.tunnel.activated[sfosIPSecVpnActivated.1]", 1),
        item(h, "vpn.tunnel.status[sfosIPSecVpnConnStatus.2]", 0, tags={"tunnel": "old-test"}),
        item(h, "vpn.tunnel.activated[sfosIPSecVpnActivated.2]", 0),
        *iface_items(h, 3, "Port2", 5_000_000, 1_000_000, 1),
    ]


def fw(id_: int, brand: str, host: str | None, name: str = "FW") -> Firewall:
    return Firewall(id=id_, name=name, brand=brand, mgmt_ip="10.0.0.1", zabbix_host_id=host)


SNMP_UP = {"interfaces": [{"type": "2", "available": "1"}]}
SNMP_DOWN = {"interfaces": [{"type": "2", "available": "2"}]}


# ---- mapping --------------------------------------------------------------------------------------


def test_fortigate_mapping_from_official_template_keys() -> None:
    fi = fwmap.index_firewall_items(fortigate_items())
    line = Line(id=1, name="Airtel", kind="leased", static_ips=[], firewall_port="WAN1")
    wans = [fwmap.wan_for_line(1, line, LineLive(), fi)]
    fl = fwmap.map_firewall(fw(1, "fortigate", "20001"), fi, SNMP_UP, [], wans)
    assert (fl.online, fl.snmp_connected) == ("online", True)
    assert (fl.cpu_pct, fl.mem_pct, fl.sessions, fl.uptime_seconds) == (12.0, 40.0, 1834, 864000)
    assert fl.firmware == "v7.2.8,build1639,240313 (GA.F)"
    # fgVpnTunEntStatus: 2 up, 1 down; name from the tag, else from the item name.
    assert fl.vpn_tunnels == [{"name": "HO-to-BR1", "up": True}, {"name": "HO-to-BR2", "up": False}]
    # Line.firewall_port matches ifName case-insensitively; traffic comes from that interface.
    assert wans[0] == WanLive("WAN1", 1, "up", 42_000_000.0, 8_000_000.0)
    assert fl.health == "warning"  # the HO-to-BR2 tunnel is down


def test_sophos_mapping_and_disabled_tunnels() -> None:
    fi = fwmap.index_firewall_items(sophos_items())
    fl = fwmap.map_firewall(fw(2, "sophos", "20002"), fi, SNMP_UP, [], [])
    assert (fl.cpu_pct, fl.mem_pct, fl.uptime_seconds) == (20.5, 55.0, 3600)
    assert fl.sessions is None  # SFOS-FIREWALL-MIB has no connection count
    assert fl.firmware == "SFOS 21.0.0 GA-Build169"
    assert fl.vpn_tunnels == [{"name": "BR1-to-HO", "up": True}]  # the deactivated tunnel is left out
    assert fl.health == "ok"


def test_wan_link_down_and_alias_match() -> None:
    fi = fwmap.index_firewall_items(fortigate_items())
    by_alias = fwmap.wan_for_line(1, Line(id=1, firewall_port="airtel"), LineLive(state="degraded"), fi)
    assert by_alias.state == "degraded" and by_alias.rx_bps == 42_000_000.0
    down = fwmap.wan_for_line(2, Line(id=2, firewall_port="wan2"), LineLive(state="up"), fi)
    assert down.state == "down"
    missing = fwmap.wan_for_line(3, Line(id=3, firewall_port=None), LineLive(state="up", rx_bps=5.0), fi)
    assert missing == WanLive("wan3", 3, "up", 5.0, None)
    fl = fwmap.map_firewall(fw(1, "fortigate", "20001"), fi, SNMP_UP, [], [down])
    assert fl.health == "warning"


def test_health_rules() -> None:
    fi_ok = fwmap.index_firewall_items([i for i in fortigate_items() if "fgVpnTunEntStatus.2" not in i["key_"]])
    f = fw(1, "fortigate", "20001")
    assert fwmap.map_firewall(f, fi_ok, SNMP_UP, [], []).health == "ok"
    # Unreachable -> critical, and old values are not shown as current.
    down = fwmap.map_firewall(f, fi_ok, SNMP_DOWN, [], [])
    assert (down.health, down.online, down.cpu_pct) == ("critical", "offline", None)
    # No SNMP interface info: fall back to zabbix[host,snmp,available].
    assert fwmap.map_firewall(f, fi_ok, None, [], []).online == "online"
    assert fwmap.map_firewall(f, fwmap.FirewallItems(), None, [], []).health == "unknown"
    # > 75 % now -> warning; > 90 % for 5 minutes (>= 3 samples) -> critical.
    hot = fwmap.index_firewall_items([i for i in fortigate_items(cpu=95) if "fgVpnTunEntStatus.2" not in i["key_"]])
    assert fwmap.map_firewall(f, hot, SNMP_UP, [], []).health == "warning"
    rows = [{"clock": NOW - s, "value": "95"} for s in (240, 120, 0)]
    assert fwmap.map_firewall(f, hot, SNMP_UP, [], [], cpu_rows=rows).health == "critical"
    short = rows[:2]
    assert fwmap.map_firewall(f, hot, SNMP_UP, [], [], cpu_rows=short).health == "warning"
    dip = [*rows, {"clock": NOW - 60, "value": "60"}]
    assert fwmap.map_firewall(f, hot, SNMP_UP, [], [], cpu_rows=dip).health == "warning"
    # A High Zabbix problem on the host -> critical.
    assert fwmap.map_firewall(f, fi_ok, SNMP_UP, [{"severity": "4"}], []).health == "critical"
    assert fwmap.map_firewall(f, fi_ok, SNMP_UP, [{"severity": "2"}], []).health == "ok"


def test_line_traffic_from_firewall_interface() -> None:
    fi = fwmap.index_firewall_items(fortigate_items())
    lv = fwmap.apply_iface_to_line(LineLive(), fi.iface("wan1"))
    assert (lv.state, lv.rx_bps, lv.tx_bps) == ("up", 42_000_000.0, 8_000_000.0)
    assert fwmap.apply_iface_to_line(LineLive(state="up"), fi.iface("wan2")).state == "degraded"
    assert fwmap.apply_iface_to_line(LineLive(), fi.iface("wan2")).state == "down"


def test_integrate_rate() -> None:
    rows = [{"clock": 0, "value": "0.5"}, {"clock": 100, "value": "0.5"}, {"clock": 200, "value": "1.5"}]
    assert fwmap.integrate_rate(rows) == 150
    assert fwmap.integrate_rate(rows[:1]) is None


# ---- provider (mocked Zabbix JSON-RPC) ------------------------------------------------------------


def zabbix_transport(calls: list[dict[str, Any]]) -> httpx.MockTransport:
    all_items = fortigate_items() + sophos_items()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        p = body["params"]
        result: Any
        if body["method"] == "item.get":
            result = [i for i in all_items if not p.get("hostids") or i["hostid"] in p["hostids"]]
            if "search" in p:  # the generic per-host items: no firewall items needed there
                result = []
        elif body["method"] == "host.get":
            result = [{"hostid": h, "interfaces": [{"type": "2", "available": "1"}]} for h in p.get("hostids", [])]
        elif body["method"] == "hostinterface.get":
            result = [{"hostid": "20001", "ip": "10.9.0.1"}] if "10.9.0.1" in p["filter"]["ip"] else []
        elif body["method"] == "history.get":
            result = [{"clock": str(NOW - 3600 * k), "value": "0.001"} for k in range(25)]
        else:
            result = []
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": result, "id": body["id"]})

    return httpx.MockTransport(handler)


def test_provider_firewall_live_and_line_traffic(tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []
    client = ZabbixClient("http://z", "t", transport=zabbix_transport(calls))
    now = datetime.now(UTC)
    (tmp_path / f"fw-{now:%Y-%m-%d}.log").write_text(
        f'{now.isoformat()} <185>date=x devname="XGS-BR1" device_serial_id="X21" log_type="IDP" log_subtype="Drop"\n'
        f'{now.isoformat()} <185>device_name="XGS-BR1" log_type="Event" log_subtype="Admin"\n',
        encoding="utf-8",
    )
    provider = ZabbixProvider(client, cache_seconds=0, syslog_dir=str(tmp_path))

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with sessionmaker(engine)() as db:
        fgt = Firewall(name="HO-FGT", brand="fortigate", mgmt_ip="10.0.0.1", zabbix_host_id="20001")
        sph = Firewall(name="BR1-XGS", brand="sophos", mgmt_ip="10.0.1.1", zabbix_host_id="20002")
        db.add_all([fgt, sph])
        db.flush()
        line = Line(name="Airtel", kind="leased", static_ips=[], firewall_id=fgt.id, firewall_port="wan1")
        db.add(line)
        db.flush()

        live = provider.firewall_live([fgt, sph], [line])
        f, s = live[fgt.id], live[sph.id]
        assert (f.cpu_pct, f.sessions, f.online) == (12.0, 1834, "online")
        assert f.wan == [WanLive("wan1", line.id, "up", 42_000_000.0, 8_000_000.0)]
        # FortiGate without syslog lines: blocked-intrusion rate integrated over 24 h (0.001/s * 86400 s).
        assert f.threats_24h == 86
        # Sophos: counted from syslog (matched by SNMP sysName), 1 IDP drop.
        assert s.threats_24h == 1
        assert f.api_connected is False

        # The line's own view gets rx/tx from its firewall interface.
        lv = provider.line_live([line])[line.id]
        assert (lv.rx_bps, lv.tx_bps, lv.state) == (42_000_000.0, 8_000_000.0, "up")
    fw_calls = [c for c in calls if c["method"] == "item.get" and "selectTags" in c["params"]]
    assert fw_calls and "name" in fw_calls[0]["params"]["output"]


# ---- syslog -------------------------------------------------------------------------------------------

FGT_IPS = (
    '<185>date=2026-09-25 time=10:00:01 devname="FGT-HO" devid="FGT40FTK2209XXXX" logid="0419016384" type="utm" '
    'subtype="ips" eventtype="signature" level="alert" srcip=1.2.3.4 action="dropped" attack="Test.Attack"'
)
FGT_WEB = '<189>devname="FGT-HO" devid="FGT40F" type="utm" subtype="webfilter" action="blocked"'
FGT_EVENT = '<189>devname="FGT-HO" devid="FGT40F" type="event" subtype="system" action="login"'
SFOS_IPS = (
    '<30>device_name="SFW" device_serial_id="X21000ABC" log_type="IDP" log_component="Signatures" log_subtype="Drop"'
)
SFOS_AV = '<30>device_name="SFW" device_serial_id="X21000ABC" log_type="Anti-Virus" log_subtype="Virus"'
SFOS_FW = '<30>device_name="SFW" device_serial_id="X21000ABC" log_type="Firewall" log_subtype="Denied"'


def test_threat_rules() -> None:
    assert parse_kv(FGT_IPS)["devname"] == "FGT-HO" and parse_kv(FGT_IPS)["srcip"] == "1.2.3.4"
    assert is_blocked_threat(parse_kv(FGT_IPS))
    assert not is_blocked_threat(parse_kv(FGT_WEB))  # web category blocks are not threats
    assert not is_blocked_threat(parse_kv(FGT_EVENT))
    assert is_blocked_threat(parse_kv(SFOS_IPS)) and is_blocked_threat(parse_kv(SFOS_AV))
    assert not is_blocked_threat(parse_kv(SFOS_FW))


def test_count_threats_window_and_matching(tmp_path: Path) -> None:
    now = datetime(2026, 9, 25, 12, 0, tzinfo=UTC)
    old = now - timedelta(hours=30)
    recent = now - timedelta(hours=2)
    (tmp_path / "fw-2026-09-25.log").write_text(
        "\n".join(
            [
                f"{recent.isoformat()} {FGT_IPS}",
                f"{recent.isoformat()} {FGT_WEB}",
                f"{recent.isoformat()} {SFOS_AV}",
                "garbage line",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "fw-2026-09-24.log").write_text(f"{old.isoformat()} {FGT_IPS}\n", encoding="utf-8")
    stats = count_threats(str(tmp_path), now=now)
    assert stats.threats_for(["fgt-ho"]) == 1  # the 30-hour-old line is outside the window
    assert stats.threats_for(["X21000ABC"]) == 1
    assert stats.threats_for(["other-fw"]) is None  # sent nothing -> unknown, not 0
    assert count_threats(str(tmp_path / "missing"), now=now).threats_for(["fgt-ho"]) is None


# ---- API credentials ------------------------------------------------------------------------------------


def test_credentials_encode_decode_merge() -> None:
    assert fwcreds.encode(ApiCredentials(secret="tok")) == "tok"  # the original plain format
    assert fwcreds.decode("tok") == ApiCredentials(secret="tok")
    full = ApiCredentials(secret="pw", username="orbit-ro", port=4444, cert_sha256=PIN)
    assert fwcreds.decode(fwcreds.encode(full)) == full
    merged = fwcreds.merge(fwcreds.ApiCredentials(secret="old"), {"api_cert_sha256": "AB:" * 31 + "AB"})
    assert merged == ApiCredentials(secret="old", cert_sha256=PIN)
    assert fwcreds.merge(full, {"api_token": None}) is None
    with pytest.raises(ValueError):
        fwcreds.normalize_fingerprint("not-a-fingerprint")


# ---- FortiOS REST (mocked) -----------------------------------------------------------------------------------


def fortios_transport(seen: list[httpx.Request], status_code: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status_code != 200:
            return httpx.Response(status_code, json={"status": "error"})
        path = request.url.path
        if path == "/api/v2/monitor/system/status":
            return httpx.Response(
                200,
                json={
                    "results": {"model_name": "FortiGate", "model_number": "40F", "hostname": "FGT-HO"},
                    "serial": "FGT40FTK2209XXXX",
                    "version": "v7.2.8",
                    "build": 1639,
                },
            )
        if path == "/api/v2/monitor/system/resource/usage":
            return httpx.Response(200, json={"results": {"cpu": [{"current": 7}], "mem": [{"current": 41}]}})
        if path == "/api/v2/monitor/vpn/ipsec":
            return httpx.Response(200, json={"results": [{"name": "HO-to-BR1", "proxyid": [{"status": "up"}]}]})
        if path == "/api/v2/monitor/system/interface":
            return httpx.Response(200, json={"results": {"wan1": {"name": "wan1", "link": True}}})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_fortigate_probe_reads_only() -> None:
    seen: list[httpx.Request] = []
    r = probe_api("fortigate", "10.0.0.1", ApiCredentials(secret="tok"), transport=fortios_transport(seen))
    assert r.ok and r.model == "FortiGate 40F" and r.firmware == "v7.2.8 build1639" and r.hostname == "FGT-HO"
    assert "1/1 IPsec tunnels up" in r.message
    assert {q.method for q in seen} == {"GET"}
    assert all(q.headers["authorization"] == "Bearer tok" for q in seen)
    assert all(q.url.scheme == "https" and q.url.host == "10.0.0.1" and q.url.port in (None, 443) for q in seen)
    assert all(q.url.path.startswith("/api/v2/monitor/") for q in seen)


def test_fortigate_probe_errors_and_timeout() -> None:
    r = probe_api("fortigate", "10.0.0.1", ApiCredentials(secret="bad"), transport=fortios_transport([], 401))
    assert not r.ok and "401" in r.message

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    r = probe_api("fortigate", "10.0.0.1", ApiCredentials(secret="t"), transport=httpx.MockTransport(slow))
    assert not r.ok and "within 5 s (timeout)" in r.message and r.kind == "timeout"
    assert FortiGateClient("10.0.0.1", ApiCredentials(secret="t")).timeout == 5.0


def test_certificate_pin_checked_before_the_token_is_sent() -> None:
    seen: list[httpx.Request] = []
    creds = ApiCredentials(secret="tok", cert_sha256=PIN)
    wrong = probe_api(
        "fortigate", "10.0.0.1", creds, transport=fortios_transport(seen), cert_fetcher=lambda h, p, t: "cd" * 32
    )
    assert not wrong.ok and "does not match" in wrong.message and seen == []  # nothing was sent
    right = probe_api(
        "fortigate", "10.0.0.1", creds, transport=fortios_transport(seen), cert_fetcher=lambda h, p, t: PIN
    )
    assert right.ok and seen


# ---- SFOS XML API (mocked) -------------------------------------------------------------------------------


def sfos_transport(seen: list[dict[str, Any]], answer: str) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"url": str(request.url), "method": request.method, "form": parse_qs(request.content.decode())})
        return httpx.Response(200, text=answer)

    return httpx.MockTransport(handler)


def test_sophos_probe_login() -> None:
    ok_xml = (
        '<Response APIVersion="2100.1" IPS_CAT_VER="1">'
        "<Login><status>Authentication Successful</status></Login></Response>"
    )
    seen: list[dict[str, Any]] = []
    creds = ApiCredentials(secret="p&w<", username="orbit-ro")
    r = probe_api("sophos", "10.0.1.1", creds, transport=sfos_transport(seen, ok_xml))
    assert r.ok and r.firmware == "SFOS 21.0"
    assert seen[0]["url"] == "https://10.0.1.1:4444/webconsole/APIController" and seen[0]["method"] == "POST"
    reqxml = seen[0]["form"]["reqxml"][0]
    assert "<Password>p&amp;w&lt;</Password>" in reqxml and "<Set" not in reqxml and "<Remove" not in reqxml

    bad_xml = '<Response APIVersion="2100.1"><Login><status>Authentication Failure</status></Login></Response>'
    r = probe_api("sophos", "10.0.1.1", creds, transport=sfos_transport([], bad_xml))
    assert not r.ok and "Authentication Failure" in r.message
    ip_xml = (
        '<Response><Status code="534">API operations are not allowed from the requester IP address.</Status></Response>'
    )
    r = probe_api("sophos", "10.0.1.1", creds, transport=sfos_transport([], ip_xml))
    assert not r.ok and "requester IP" in r.message
    r = probe_api("sophos", "10.0.1.1", ApiCredentials(secret="x"), transport=sfos_transport([], ok_xml))
    assert not r.ok and "username" in r.message
    assert api_version_to_firmware("1905.1") == "SFOS 19.5" and api_version_to_firmware("x") is None


# ---- API endpoints ---------------------------------------------------------------------------------------------


def test_firewall_api_login_fields_are_encrypted(admin: TestClient) -> None:
    body = {
        "name": "BR1-XGS",
        "brand": "sophos",
        "mgmt_ip": "10.10.1.1",
        "api_token": "sophos-pass-1",
        "api_username": "orbit-ro",
        "api_cert_sha256": ":".join(["AB"] * 32),
    }
    r = admin.post("/api/firewalls", json=body)
    assert r.status_code == 201, r.text
    new = r.json()
    raw = r.text + admin.get("/api/audit?action=firewall").text
    assert "sophos-pass-1" not in raw and "orbit-ro" not in raw
    audit = admin.get("/api/audit", params={"action": "firewall.create"}).json()["items"][0]["detail"]
    assert audit["api_token_set"] and audit["api_username_set"] and audit["api_cert_pinned"]
    factory = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    box = admin.app.state.secret_box  # type: ignore[attr-defined]
    with factory() as db:
        row = db.get(Firewall, new["id"])
        assert row is not None and "sophos-pass-1" not in (row.api_token_secret or "")
        creds = fwcreds.decode(box.decrypt(row.api_token_secret))
    assert creds == ApiCredentials(secret="sophos-pass-1", username="orbit-ro", cert_sha256=PIN)

    # PATCH merges: a new port keeps the saved password and pin.
    assert admin.patch(f"/api/firewalls/{new['id']}", json={"api_port": 8443}).status_code == 200
    with factory() as db:
        row = db.get(Firewall, new["id"])
        assert fwcreds.decode(box.decrypt(row.api_token_secret)).port == 8443  # type: ignore[union-attr,arg-type]

    bad = admin.patch(f"/api/firewalls/{new['id']}", json={"api_cert_sha256": "zz"})
    assert bad.status_code == 422
    assert admin.post(f"/api/firewalls/{new['id']}/test").json()["api_ok"] is True  # demo mode
    assert admin.delete(f"/api/firewalls/{new['id']}").status_code == 204


def test_firewall_edit_keeps_saved_snmp_and_reports_only_flags(admin: TestClient) -> None:
    snmp = {
        "version": "3",
        "security_name": "orbit",
        "auth_protocol": "sha256",
        "auth_passphrase": "auth-pass-1",
        "priv_protocol": "aes256",
        "priv_passphrase": "priv-pass-1",
    }
    body = {"name": "HO-FGT-EDIT", "brand": "fortigate", "mgmt_ip": "10.10.9.1", "snmp": snmp, "api_token": "tok-9"}
    new = admin.post("/api/firewalls", json=body).json()
    assert new["snmp_saved"] is True and new["api_saved"] is True
    assert "auth-pass-1" not in str(new) and "tok-9" not in str(new) and "snmp" not in new

    # Empty values in an edit keep the saved ones; filled values replace them.
    patch = {"snmp": {"version": "3", "security_name": "", "auth_passphrase": "", "priv_protocol": "aes128"}}
    r = admin.patch(f"/api/firewalls/{new['id']}", json=patch)
    assert r.status_code == 200 and r.json()["snmp_saved"] is True
    factory = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    box = admin.app.state.secret_box  # type: ignore[attr-defined]
    with factory() as db:
        saved = box.decrypt_json(db.get(Firewall, new["id"]).snmp_secret)  # type: ignore[union-attr]
    assert saved == {**snmp, "priv_protocol": "aes128"}

    # A new address never reuses the saved passwords, even when SNMP is sent without them.
    r = admin.patch(f"/api/firewalls/{new['id']}", json={"mgmt_ip": "10.10.9.2", "snmp": {"security_name": "orbit2"}})
    assert r.json()["api_saved"] is False
    with factory() as db:
        assert box.decrypt_json(db.get(Firewall, new["id"]).snmp_secret) == {"security_name": "orbit2"}  # type: ignore[union-attr]

    # null deletes the saved SNMP settings.
    assert admin.patch(f"/api/firewalls/{new['id']}", json={"snmp": None}).json()["snmp_saved"] is False
    assert admin.delete(f"/api/firewalls/{new['id']}").status_code == 204


def test_firewall_found_by_snmp_ip_without_saved_host_id() -> None:
    client = ZabbixClient("http://z", "t", transport=zabbix_transport([]))
    provider = ZabbixProvider(client, cache_seconds=0)
    linked = Firewall(id=7, name="HO-FGT", brand="fortigate", mgmt_ip="10.9.0.1")
    unknown = Firewall(id=8, name="BR9", brand="fortigate", mgmt_ip="10.9.9.9")
    live = provider.firewall_live([linked, unknown], [])
    assert live[7].cpu_pct == 12.0 and live[7].online == "online"
    assert live[8].online == "unknown" and live[8].health == "unknown"
    t = provider.test_firewall(unknown, None, None)
    assert not t.snmp_ok and t.snmp_message and t.snmp_message.startswith("SNMP is not set up")
    assert provider.test_firewall(linked, None, None).snmp_ok
