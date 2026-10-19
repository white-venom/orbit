"""Request 53: the read-only "IPs and ports" panel: FortiOS CMDB rows mapped, read with GET only, a part the profile
can't read becomes a note, Sophos says "not yet", and GET /firewalls/{id}/panel (demo data) in the user's scope."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.firewalls import ApiCredentials, ApiError, read_panel
from app.firewalls.fortigate import map_panel

IFACES = [
    {
        "name": "wan1",
        "alias": "Airtel",
        "role": "wan",
        "ip": "203.0.113.10 255.255.255.248",
        "allowaccess": "ping https",
        "vlanid": 0,
    },
    {"name": "lan", "role": "lan", "ip": "192.168.5.1 255.255.255.0", "allowaccess": "ping https ssh", "status": "up"},
    {"name": "spare", "ip": "0.0.0.0 0.0.0.0", "status": "down"},
]
VIPS = [
    {
        "name": "door",
        "extip": "203.0.113.10",
        "extintf": "wan1",
        "portforward": "enable",
        "extport": "8444",
        "mappedip": [{"range": "192.168.5.67"}],
        "mappedport": "8444",
        "protocol": "tcp",
    },
    {
        "name": "whole",
        "extip": "203.0.113.11",
        "extintf": "wan1",
        "portforward": "disable",
        "mappedip": [{"range": "192.168.5.30"}],
    },
]
POLICIES = [
    {
        "policyid": 7,
        "name": "Door",
        "srcintf": [{"name": "wan1"}],
        "dstintf": [{"name": "lan"}],
        "srcaddr": [{"name": "all"}],
        "dstaddr": [{"name": "door"}],
        "service": [{"name": "Orbit-8444"}, {"name": "HTTPS"}, {"name": "MYSTERY"}],
        "action": "accept",
        "status": "enable",
    },
    {
        "policyid": 8,
        "srcintf": [{"name": "lan"}],
        "dstintf": [{"name": "wan1"}],
        "service": [{"name": "ALL"}],
        "action": "accept",
        "status": "disable",
    },
]
SERVICES = [{"name": "Orbit-8444", "tcp-portrange": "8444 9000-9010:1024-65535", "udp-portrange": "53"}]


def test_mapping() -> None:
    p = map_panel(IFACES, VIPS, POLICIES, SERVICES)
    wan, lan, spare = p["interfaces"]
    assert (wan["ip"], wan["role"], wan["access"], wan["vlan"]) == ("203.0.113.10/29", "wan", ["ping", "https"], None)
    assert lan["ip"] == "192.168.5.1/24" and spare["ip"] is None and spare["enabled"] is False
    door, whole = p["port_forwards"]
    assert (
        door["external_ip"],
        door["external_port"],
        door["internal_ip"],
        door["internal_port"],
        door["protocol"],
    ) == (
        "203.0.113.10",
        "8444",
        "192.168.5.67",
        "8444",
        "tcp",
    )
    assert (whole["external_port"], whole["internal_ip"], whole["protocol"]) == (None, "192.168.5.30", "all")
    rule, off = p["rules"]
    assert rule["from"] == ["wan1"] and rule["destinations"] == ["door"]
    assert [s["ports"] for s in rule["services"]] == ["TCP 8444 9000-9010, UDP 53", "TCP 443", None]
    assert off["enabled"] is False and off["services"][0]["ports"] == "all ports"


def _transport(seen: list[httpx.Request], forbid: tuple[str, ...] = ()) -> httpx.MockTransport:
    tables = {
        "/api/v2/cmdb/system/interface": IFACES,
        "/api/v2/cmdb/firewall/vip": VIPS,
        "/api/v2/cmdb/firewall/policy": POLICIES,
        "/api/v2/cmdb/firewall.service/custom": SERVICES,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path in forbid:
            return httpx.Response(403, json={"status": "error"})
        if request.url.path in tables:
            return httpx.Response(200, json={"results": tables[request.url.path]})
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_reads_with_get_only_and_notes_what_it_cannot_read() -> None:
    seen: list[httpx.Request] = []
    p = read_panel(
        "fortigate",
        "10.0.0.1",
        ApiCredentials(secret="tok"),
        transport=_transport(seen, ("/api/v2/cmdb/firewall/vip",)),
    )
    assert {q.method for q in seen} == {"GET"} and all(q.headers["authorization"] == "Bearer tok" for q in seen)
    assert p["port_forwards"] == [] and len(p["interfaces"]) == 3 and len(p["rules"]) == 2
    assert len(p["notes"]) == 1 and "port-forwards" in p["notes"][0]


def test_a_bad_login_or_sophos_is_an_error() -> None:
    def denied(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={})

    with pytest.raises(ApiError):
        read_panel("fortigate", "10.0.0.1", ApiCredentials(secret="bad"), transport=httpx.MockTransport(denied))
    with pytest.raises(ApiError) as e:
        read_panel("sophos", "10.0.0.2", ApiCredentials(secret="x", username="u"))
    assert e.value.kind == "unsupported"


def test_panel_endpoint_demo(admin: TestClient) -> None:
    fws = admin.get("/api/firewalls").json()
    items = fws["items"] if isinstance(fws, dict) else fws
    assert items, "the demo has firewalls"
    r = admin.get(f"/api/firewalls/{items[0]['id']}/panel")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["interfaces"] and body["port_forwards"] and body["rules"]
    assert "from" in body["rules"][0] and body["notes"]
    assert admin.get("/api/firewalls/999999/panel").status_code == 404
