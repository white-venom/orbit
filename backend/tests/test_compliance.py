"""Compliance report (app/reports.py compliance_*, routers/compliance.py): the JSON summary and per-device facts, the
logins of the last 30 days, scope (super admins everything, staff their branches), the right reports.compliance,
the Excel file with its sheets, the audit trail and the firm name setting."""

from __future__ import annotations

import io
from datetime import timedelta
from typing import Any

from conftest import branch_id, staff_client
from control_helpers import audit_rows, dev_id, step_up
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import delete, select

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.models import Device, LogonEvent
from app.timeutil import utcnow

SHEETS = [
    "Summary",
    "Assets",
    "Patches",
    "Antivirus",
    "Encryption",
    "Local admins",
    "Screen lock + firewall",
    "Logins (30 days)",
    "Risky ports",
    "Restrictions",  # Phase 3 (tests/test_restrictions.py checks them)
    "Unlocks",
]


def _prepare(c: TestClient) -> None:
    """Known security status, details and logins on two Head Office PCs."""
    now = utcnow()
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        pc1 = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC01"))
        pc2 = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC02"))
        assert pc1 is not None and pc2 is not None
        pc1.alias, pc1.assigned_user, pc1.department, pc1.asset_tag = "Accounts desk 1", "Ramesh", "Accounts", "AST-001"
        pc1.last_seen_at = now
        pc1.security = {
            **(pc1.security or {}),
            "bitlocker": {"volumes": [{"drive": "C:", "protection": "off"}], "system_drive": "off"},
            "local_admins": [{"name": n, "kind": "user", "source": "local"} for n in ("Administrator", "it", "ramesh")],
            "screen_lock": {"enabled": False, "timeout_seconds": None, "source": "user"},
            "firewall": {"domain": True, "private": True, "public": False},
            "windows_update": {"pending_count": 12, "last_installed_at": None},
        }
        db.execute(delete(LogonEvent).where(LogonEvent.device_id == pc1.id))  # the demo's own logins
        pc2.last_seen_at = now - timedelta(days=3)  # not reporting
        pc2.security = {k: v for k, v in (pc2.security or {}).items() if k in ("antivirus", "windows_update")}
        for i, (event, user) in enumerate(
            [("logon", "ramesh"), ("logon", "ramesh"), ("failed", "ramesh"), ("failed", "x")]
        ):
            db.add(
                LogonEvent(
                    device_id=pc1.id,
                    at=now - timedelta(days=2, hours=i * 3),
                    event=event,
                    username=user,
                    logon_type=2 if event == "logon" else None,
                    logon_id=f"L{i}",
                )
            )
        db.add(  # older than 30 days: not counted
            LogonEvent(device_id=pc1.id, at=now - timedelta(days=40), event="failed", username="old", logon_id="L9")
        )
        db.commit()


def _device(body: dict[str, Any], hostname: str) -> dict[str, Any]:
    return next(d for d in body["devices"] if d["hostname"] == hostname)


def test_compliance_json(admin: TestClient) -> None:
    _prepare(admin)
    r = admin.get("/api/reports/compliance")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scope"] == "All branches" and body["generated_by"] and body["firm_name"] == ""
    assert body["can_edit_firm_name"] is True and body["login_days"] == 30 and body["max_local_admins"] == 2
    s = body["summary"]
    # The same devices as the Security page.
    assert s["devices"] == len(body["devices"]) == admin.get("/api/security").json()["totals"]["devices"]
    assert sum(s["updates"].values()) == s["devices"] and sum(s["encryption"].values()) == s["devices"]
    assert s["not_reporting"] >= 1

    pc1 = _device(body, "HO-R1-PC01")
    assert (pc1["alias"], pc1["assigned_user"], pc1["department"], pc1["asset_tag"]) == (
        "Accounts desk 1",
        "Ramesh",
        "Accounts",
        "AST-001",
    )
    assert pc1["reporting"] is True and pc1["updates"] == {"pending": 12, "last_installed_at": None, "state": "overdue"}
    assert pc1["encryption"]["state"] == "off" and pc1["encryption"]["volumes"][0]["drive"] == "C:"
    assert pc1["local_admins"]["state"] == "too_many" and pc1["local_admins"]["count"] == 3
    assert pc1["screen_lock"] == {"state": "off", "minutes": None}
    assert pc1["firewall"]["state"] == "off" and pc1["firewall"]["off_profiles"] == ["public"]
    assert pc1["logins"] == 2 and pc1["failed_logins"] == 2 and pc1["login_users"] == 1
    assert pc1["ips"] and pc1["serial"]

    pc2 = _device(body, "HO-R1-PC02")
    assert pc2["reporting"] is False
    assert pc2["encryption"]["state"] == "not_reported" and pc2["local_admins"]["state"] == "not_reported"

    rows = [r for r in body["logins"] if r["hostname"] == "HO-R1-PC01"]
    assert {(r["username"], r["logins"], r["failed"]) for r in rows} == {("ramesh", 2, 1), ("x", 0, 1)}
    assert s["failed_logins"] >= 2


def test_compliance_scope_and_right(admin: TestClient) -> None:
    br1 = {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    nobody = staff_client(admin, "nocompliance", ["devices.view", "reports.work_hours"], br1)
    assert nobody.get("/api/reports/compliance").status_code == 403
    assert nobody.get("/api/reports/compliance.xlsx").status_code == 403

    staff = staff_client(admin, "auditor", ["reports.compliance"], br1)
    body = staff.get("/api/reports/compliance").json()
    assert body["scope"] == "Branch 1" and body["can_edit_firm_name"] is False
    # Branch 1's PCs, plus the Head Office servers that serve Branch 1 (staff see those read-only).
    assert body["devices"] and all(
        d["branch_name"] == "Branch 1" or d["type"] in ("server", "rdp_server") for d in body["devices"]
    )
    assert any(d["branch_name"] == "Branch 1" for d in body["devices"])
    assert body["summary"]["devices"] < admin.get("/api/reports/compliance").json()["summary"]["devices"]


def test_compliance_excel(admin: TestClient) -> None:
    _prepare(admin)
    r = admin.get("/api/reports/compliance.xlsx")
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith('attachment; filename="orbit-compliance-')
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == SHEETS
    assets = wb["Assets"]
    header = [c.value for c in assets[1]]
    assert header[:4] == ["Name", "Alias", "Type", "Branch → Room"]
    assert {"User", "Department", "Asset tag", "Serial", "OS build", "IP addresses", "Last seen (IST)"} <= set(header)
    assert assets.freeze_panes == "A2"
    names = [row[0].value for row in assets.iter_rows(min_row=2)]
    assert "HO-R1-PC01" in names
    admins = [[c.value for c in row] for row in wb["Local admins"].iter_rows(min_row=2) if row[0].value == "HO-R1-PC01"]
    assert [a[4] for a in admins] == ["Administrator", "it", "ramesh"] and admins[0][2] == "Too many"
    logins = [[c.value for c in row] for row in wb["Logins (30 days)"].iter_rows(min_row=2)]
    assert ["HO-R1-PC01", "ramesh", 2, 1] in [row[:4] for row in logins]
    summary = {row[0].value: row[1].value for row in wb["Summary"].iter_rows(min_row=3) if row[0].value}
    assert summary["Scope"] == "All branches" and summary["More than 2 local admin accounts"] >= 1
    entry = audit_rows(admin, "report.compliance_download")[-1]
    assert entry["username"] == "admin" and entry["devices"] >= 140 and entry["scope"] == "All branches"


def test_firm_name_setting(admin: TestClient) -> None:
    staff = staff_client(admin, "auditor2", ["reports.compliance"], {"all": True})
    assert staff.patch("/api/reports/settings", json={"firm_name": "X"}).status_code == 403
    r = admin.patch("/api/reports/settings", json={"firm_name": "Acme  Broking\tLtd"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.patch("/api/reports/settings", json={"firm_name": "Acme  Broking\tLtd"})
    assert r.status_code == 200 and r.json() == {"firm_name": "Acme Broking Ltd"}
    assert admin.get("/api/reports/compliance").json()["firm_name"] == "Acme Broking Ltd"
    wb = load_workbook(io.BytesIO(admin.get("/api/reports/compliance.xlsx").content))
    assert wb["Summary"]["A1"].value == "Acme Broking Ltd: Orbit compliance report"
    assert audit_rows(admin, "report.settings")[-1]["firm_name"] == {"from": "", "to": "Acme Broking Ltd"}
    assert admin.patch("/api/reports/settings", json={"firm_name": "x" * 121}).status_code == 422
    assert dev_id(admin, "HO-R1-PC01")  # the demo data is intact
