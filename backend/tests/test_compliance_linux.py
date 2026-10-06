"""The compliance report (app/reports.py, routers/compliance.py) on a Linux device: its own rules (package updates,
LUKS, the Linux firewall, sudo members) and "not applicable" for the Windows-only ones (antivirus, screen lock,
Windows activation, Windows Firewall profiles), on the page and in the Excel file; restrictions don't apply to it."""

from __future__ import annotations

import io
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select

from app.models import Device
from app.timeutil import iso, utcnow

LINUX_PC = "HO-R1-PC05"


def _make_linux(c: TestClient) -> None:
    now = utcnow()
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == LINUX_PC))
        assert d is not None
        d.os = {"family": "linux", "name": "Ubuntu 24.04.1 LTS", "build": "6.8.0-45-generic"}
        d.security = {
            "linux_updates": {
                "pending_count": 12,
                "security_count": 3,
                "reboot_required": False,
                "last_upgrade_at": iso(now - timedelta(days=2)),
                "manager": "apt",
            },
            "luks": {"root": "off", "volumes": [{"device": "/dev/sda2", "mount": "/", "encrypted": False}]},
            "linux_firewall": {"enabled": False, "tool": "ufw"},
            "local_admins": [{"name": "it", "kind": "user", "source": "local"}],
            # Windows-shaped values must never count on a Linux device.
            "antivirus": {"enabled": False, "up_to_date": False, "name": "Old AV"},
            "screen_lock": {"enabled": False},
            "firewall": {"domain": False, "private": False, "public": False},
            "windows_update": {"pending_count": 50},
        }
        db.commit()


def _rows(wb: Any, sheet: str) -> list[list[Any]]:
    return [[c.value for c in r] for r in wb[sheet].iter_rows(min_row=2) if r[0].value == LINUX_PC]


def test_linux_device_in_the_compliance_report(admin: TestClient) -> None:
    _make_linux(admin)
    body = admin.get("/api/reports/compliance").json()
    lx = next(x for x in body["devices"] if x["hostname"] == LINUX_PC)
    assert lx["os_family"] == "linux"
    assert lx["updates"]["pending"] == 3 and lx["updates"]["state"] == "pending"  # the security updates
    assert lx["antivirus"] == {"state": "not_applicable", "name": None}
    assert lx["screen_lock"] == {"state": "not_applicable", "minutes": None}
    assert lx["activation"] == "not_applicable"
    assert lx["encryption"] == {
        "state": "off",
        "volumes": [{"drive": "/", "protection": "off", "status": "/dev/sda2", "method": None}],
    }
    assert lx["firewall"] == {
        "state": "off",
        "off_profiles": [],
        "profiles": {"domain": None, "private": None, "public": None},
        "tool": "ufw",
    }
    assert lx["local_admins"]["state"] == "ok" and lx["local_admins"]["count"] == 1
    win = next(x for x in body["devices"] if x["hostname"] == "HO-R1-PC06")
    assert win["os_family"] in ("windows", None) and win["firewall"]["tool"] is None
    assert win["antivirus"]["state"] != "not_applicable"

    s = body["summary"]
    assert s["linux"] == 1
    assert s["antivirus"]["not_applicable"] == 1 and s["screen_lock"]["not_applicable"] == 1
    assert s["activation"]["not_applicable"] == 1
    for key in ("updates", "antivirus", "encryption", "screen_lock", "firewall", "activation"):
        assert sum(s[key].values()) == s["devices"], key
    # Restrictions are for Windows: the Linux device is counted as not applicable, not listed.
    part = body["restrictions"]
    assert LINUX_PC not in {x["hostname"] for x in part["devices"]} and part["summary"]["not_applicable"] == 1

    wb = load_workbook(io.BytesIO(admin.get("/api/reports/compliance.xlsx").content))
    assert _rows(wb, "Antivirus")[0][3] == "Not applicable (Linux)"
    assert _rows(wb, "Screen lock + firewall")[0][2:] == ["Not applicable (Linux)", None, "Off (ufw)", None, None, None]
    assert _rows(wb, "Patches")[0][4:6] == ["Pending", 3]
    enc = _rows(wb, "Encryption")[0]
    assert enc[2:6] == ["Not encrypted", "/", "Off", "/dev/sda2"]
    assert _rows(wb, "Restrictions")[0][3] == "Not applicable (Linux: no restriction engine)"
    summary = {row[0].value: row[1].value for row in wb["Summary"].iter_rows(min_row=3) if row[0].value}
    assert summary["Linux devices (the Windows-only checks are not applicable)"] == 1
    assert summary["Updates (Windows and Linux): pending"] >= 1 and "Windows updates: pending" not in summary
    assert summary["Restrictions: not applicable (Linux)"] == 1
    assert summary["Firewall off (Windows: any profile; Linux)"] >= 1


def test_windows_only_fleet_keeps_its_labels(admin: TestClient) -> None:
    wb = load_workbook(io.BytesIO(admin.get("/api/reports/compliance.xlsx").content))
    summary = {row[0].value: row[1].value for row in wb["Summary"].iter_rows(min_row=3) if row[0].value}
    assert "Windows updates: pending" in summary and "Windows Firewall off (any profile)" in summary
    assert not any(str(k).startswith("Linux devices") for k in summary)
    assert admin.get("/api/reports/compliance").json()["summary"]["linux"] == 0
