from __future__ import annotations

from datetime import UTC, datetime

import pytest
from conftest import branch_id, room_id, staff_client
from fastapi.testclient import TestClient

from app import risk

NOW = datetime(2026, 9, 25, 6, 0, tzinfo=UTC)


def port(p: int, proto: str = "tcp", address: str = "0.0.0.0", process: str = "x.exe") -> dict:
    return {"proto": proto, "port": p, "address": address, "process": process}


# ---- rule table ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("p", "proto", "dtype", "severity"),
    [
        (21, "tcp", "pc", "critical"),
        (21, "tcp", "server", "warning"),
        (23, "tcp", "rdp_server", "critical"),
        (69, "udp", "pc", "warning"),
        (135, "tcp", "pc", "info"),
        (135, "tcp", "server", None),
        (139, "tcp", "rdp_client", "warning"),
        (445, "tcp", "pc", "warning"),
        (445, "tcp", "server", None),
        (3389, "tcp", "pc", "warning"),
        (3389, "udp", "rdp_client", "warning"),
        (3389, "tcp", "server", None),
        (3389, "tcp", "rdp_server", None),
        (5900, "tcp", "pc", "critical"),
        (5903, "tcp", "pc", "critical"),
        (5904, "tcp", "pc", None),
        (5938, "tcp", "pc", "critical"),
        (7070, "tcp", "pc", "critical"),
        (1433, "tcp", "pc", "warning"),
        (1433, "tcp", "server", "info"),
        (3306, "tcp", "pc", "warning"),
        (5432, "tcp", "pc", "warning"),
        (6379, "tcp", "pc", "critical"),
        (6379, "tcp", "server", "warning"),
        (27017, "tcp", "pc", "critical"),
        (9200, "tcp", "pc", "critical"),
        (11211, "udp", "pc", "critical"),
        (161, "udp", "pc", "warning"),
        (161, "tcp", "pc", None),
        (1900, "udp", "pc", "info"),
        (8080, "tcp", "pc", "info"),
        (8000, "tcp", "server", "info"),
        (8888, "tcp", "pc", "info"),
        (5353, "udp", "pc", None),
        (443, "tcp", "pc", None),
    ],
)
def test_port_rules(p: int, proto: str, dtype: str, severity: str | None) -> None:
    r = risk.classify_port(port(p, proto), dtype)
    if severity is None:
        assert r is None
    else:
        assert r is not None and r["severity"] == severity
        assert r["reason"] and r["fix"] and r["name"]


@pytest.mark.parametrize("address", ["127.0.0.1", "127.0.0.53", "::1", "[::1]", "localhost"])
def test_loopback_is_never_risky(address: str) -> None:
    assert risk.classify_port(port(7070, address=address), "pc") is None
    assert risk.classify_port(port(6379, address=address), "pc") is None


@pytest.mark.parametrize("address", ["0.0.0.0", "::", "192.168.5.20", "fe80::1%12", ""])
def test_reachable_addresses_are_risky(address: str) -> None:
    assert risk.classify_port(port(7070, address=address), "pc") is not None


def test_remote_tools_matched_by_program_name() -> None:
    r = risk.classify_port(port(50001, process="AnyDesk.exe"), "pc")
    assert r is not None and r["name"] == "AnyDesk"
    r = risk.classify_port(port(5800, process="winvnc"), "pc")  # Zabbix agent reports names without .exe
    assert r is not None and r["name"] == "VNC"
    assert risk.classify_port(port(50001, process="chrome.exe"), "pc") is None


def test_risky_ports_sorted_and_deduplicated() -> None:
    ports = [port(8080), port(7070), port(7070), port(445), port(5432, address="127.0.0.1"), {"bad": 1}]
    out = risk.risky_ports(ports, "pc")
    assert [r["port"] for r in out] == [7070, 445, 8080]


def test_issues_antivirus_updates_ports_disks() -> None:
    security = {
        "antivirus": {"name": "Microsoft Defender Antivirus", "enabled": False, "up_to_date": False},
        "windows_update": {"pending_count": 3, "last_installed_at": "2026-09-20T00:00:00Z"},
    }
    hardware = {
        "disks": [
            {"name": "C:", "size_gb": 100, "free_gb": 4},
            {"name": "D:", "size_gb": 100, "free_gb": 10},
            {"name": "E:", "size_gb": 100, "free_gb": 50},
        ]
    }
    ports = [port(3389), port(3389, "udp"), port(445)]
    issues = risk.security_issues("pc", ports, security, hardware, NOW)
    kinds = [(i["kind"], i["severity"]) for i in issues]
    assert ("antivirus_off", "critical") in kinds
    assert not any(k == "antivirus_outdated" for k, _ in kinds)  # off already covers it
    assert ("updates_pending", "warning") in kinds
    assert ("disk_low", "critical") in kinds and ("disk_low", "warning") in kinds
    rdp = [i for i in issues if i["kind"] == "risky_port" and i["port"] == 3389]
    assert len(rdp) == 1  # TCP + UDP give one issue
    assert issues[0]["severity"] == "critical"
    # Servers: RDP and SMB are expected, no port issues.
    assert not [i for i in risk.security_issues("rdp_server", ports, None, None, NOW) if i["kind"] == "risky_port"]


@pytest.mark.parametrize(
    ("pending", "last", "severity"),
    [
        (0, "2026-01-01T00:00:00Z", None),
        (None, "2026-01-01T00:00:00Z", None),
        (2, "2026-09-20T00:00:00Z", "warning"),
        (10, "2026-09-20T00:00:00Z", "critical"),
        (1, "2026-08-01T00:00:00Z", "critical"),
        (1, None, "warning"),
    ],
)
def test_update_severity(pending: int | None, last: str | None, severity: str | None) -> None:
    sec = {"antivirus": None, "windows_update": {"pending_count": pending, "last_installed_at": last}}
    issues = [i for i in risk.security_issues("pc", [], sec, {}, NOW) if i["kind"] == "updates_pending"]
    assert [i["severity"] for i in issues] == ([severity] if severity else [])


def test_outdated_antivirus_is_warning() -> None:
    sec = {"antivirus": {"name": "Defender", "enabled": True, "up_to_date": False}}
    issues = risk.security_issues("pc", [], sec, {}, NOW)
    assert [(i["kind"], i["severity"]) for i in issues] == [("antivirus_outdated", "warning")]


# ---- API --------------------------------------------------------------------------------


def test_fleet_shape_and_demo_variety(admin: TestClient) -> None:
    r = admin.get("/api/security")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {
        "as_of",
        "totals",
        "antivirus",
        "updates",
        "activation",
        "risky_ports",
        "issues",
        # Security status from agent 0.2.4 (test_security_status.py)
        "encryption",
        "screen_lock",
        "firewall",
        "local_admins",
        # Phase 3: devices by restriction state (test_restrictions.py)
        "restrictions",
    }
    assert body["as_of"].endswith("Z")
    t = body["totals"]
    assert set(t) == {"devices", "with_issues", "critical", "warning", "linux"}  # linux: test_linux_devices.py
    assert t["linux"] == 0  # the demo has no Linux devices
    assert t["devices"] >= 140  # agentless RDP clients (seen only via RDP) are left out
    assert 0 < t["with_issues"] < t["devices"]
    assert t["critical"] + t["warning"] == t["with_issues"]
    assert sum(body["antivirus"].values()) == t["devices"]
    assert sum(body["updates"].values()) == t["devices"]
    assert body["antivirus"]["off"] >= 2 and body["antivirus"]["outdated"] >= 1
    assert body["updates"]["pending"] > 0

    names = {g["name"] for g in body["risky_ports"]}
    assert {"AnyDesk", "TeamViewer", "VNC", "SMB file sharing"} <= names
    g = body["risky_ports"][0]
    assert set(g) == {"port", "proto", "name", "severity", "device_count"}
    assert g["severity"] == "critical"

    issue = body["issues"][0]
    assert set(issue) == {
        "device_id",
        "hostname",
        "user_name",
        "branch_name",
        "room_name",
        "kind",
        "severity",
        "title",
        "detail",
        "port",
    }
    kinds = {i["kind"] for i in body["issues"]}
    assert {"antivirus_off", "antivirus_outdated", "updates_pending", "risky_port", "disk_low"} <= kinds
    # Loopback-only PostgreSQL on HO-R3-PC06 is not reported.
    assert not [i for i in body["issues"] if i["hostname"] == "HO-R3-PC06" and i["port"] == 5432]
    sev = [i["severity"] for i in body["issues"]]
    order = {"critical": 0, "warning": 1, "info": 2}
    assert sev == sorted(sev, key=order.__getitem__)


def test_device_detail_has_risky_ports_and_issues(admin: TestClient) -> None:
    pc = admin.get("/api/devices?q=HO-R2-PC07").json()["items"][0]
    d = admin.get(f"/api/devices/{pc['id']}").json()
    tv = [p for p in d["risky_ports"] if p["port"] == 5938]
    assert tv and tv[0]["severity"] == "critical" and tv[0]["name"] == "TeamViewer"
    assert set(tv[0]) == {"proto", "port", "address", "process", "name", "severity", "reason", "fix"}
    assert any(i["kind"] == "risky_port" and i["port"] == 5938 for i in d["security_issues"])

    server = admin.get("/api/devices?q=HO-SR-RDP01").json()["items"][0]
    sd = admin.get(f"/api/devices/{server['id']}").json()
    assert not [p for p in sd["risky_ports"] if p["port"] in (3389, 445, 135)]


def test_fleet_scope_and_permission(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    c = staff_client(admin, "br1sec", ["devices.view"], {"all": False, "branch_ids": [br1], "room_ids": []})
    body = c.get("/api/security").json()
    # Branch 1 devices, plus the head office RDP servers that serve Branch 1 (read-only).
    served = {d["id"] for d in c.get("/api/devices?type=rdp_server").json()["items"]}
    assert body["issues"] and all(i["branch_name"] == "Branch 1" or i["device_id"] in served for i in body["issues"])
    br1_agents = [
        d
        for d in c.get("/api/devices?limit=500").json()["items"]
        if d["type"] in ("pc", "server", "rdp_server", "rdp_client") and d["discovered_by"] != "rdp"
    ]
    assert body["totals"]["devices"] == len(br1_agents)

    rid = room_id(admin, "HO", "R3")
    rc = staff_client(admin, "itsec", ["devices.view"], {"all": False, "branch_ids": [], "room_ids": [rid]})
    rb = rc.get("/api/security").json()
    assert rb["issues"] and all(i["room_name"] == "IT" for i in rb["issues"])

    empty = staff_client(admin, "nosec", ["devices.view"], {"all": False, "branch_ids": [], "room_ids": []})
    eb = empty.get("/api/security").json()
    assert eb["totals"] == {"devices": 0, "with_issues": 0, "critical": 0, "warning": 0, "linux": 0}
    assert eb["issues"] == [] and eb["risky_ports"] == []

    denied = staff_client(admin, "nodevices", ["rdp.view"], {"all": True})
    r = denied.get("/api/security")
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
