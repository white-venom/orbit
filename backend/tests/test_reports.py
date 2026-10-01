"""Work hours and app usage reports (app/reports.py, routers/reports.py): the per-day rows and the per-user summary,
filters, the date range, rights (reports.work_hours / reports.app_usage) and scope, and the Excel files (they open
with openpyxl, have their sheets and headers, and are audited)."""

from __future__ import annotations

import io
from datetime import UTC, date, datetime
from typing import Any

import pytest
from conftest import branch_id, room_id, staff_client
from control_helpers import audit_rows, dev_id
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import delete

from app import reports
from app.models import AppUsageDay, UserActivityDay

DAY1 = date(2026, 9, 28)  # Monday
DAY2 = date(2026, 9, 29)


def utc(day: date, hh: int, mm: int) -> datetime:
    """An IST wall-clock time as UTC (IST = UTC+05:30)."""
    total = hh * 60 + mm - 330
    return datetime(day.year, day.month, day.day, tzinfo=UTC).replace(hour=total // 60, minute=total % 60)


def seed_activity(c: TestClient) -> None:
    """Replaces any demo activity with a known set: ramesh on two PCs, neha in Branch 1."""
    ho1, ho2, br1 = dev_id(c, "HO-R1-PC01"), dev_id(c, "HO-R1-PC02"), dev_id(c, "BR1-R1-PC01")
    rows = [
        # (device, day, user, first IST, last IST, active s, idle s)
        (ho1, DAY1, "ramesh", (9, 0), (18, 0), 6 * 3600, 3 * 3600),
        (ho2, DAY1, "Ramesh", (8, 30), (12, 0), 1800, 600),  # the same user on a second PC, other case
        (ho1, DAY2, "ramesh", (9, 30), (19, 0), 7 * 3600, 3600),
        (br1, DAY1, "neha", (10, 0), (17, 0), 5 * 3600, 2 * 3600),
    ]
    apps = [
        (ho1, DAY1, "ramesh", "excel", "Microsoft Excel", 4 * 3600),
        (ho1, DAY1, "ramesh", "chrome", "Google Chrome", 3600),
        (ho1, DAY2, "ramesh", "EXCEL.EXE", None, 2 * 3600),
        (br1, DAY1, "neha", "chrome", "Google Chrome", 3 * 3600),
        (br1, DAY1, "neha", "odin", "ODIN Diet", 3600),
    ]
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.execute(delete(UserActivityDay))
        db.execute(delete(AppUsageDay))
        for device, day, user, first, last, active, idle in rows:
            db.add(
                UserActivityDay(
                    device_id=device,
                    day=day,
                    username=user,
                    first_active_at=utc(day, *first),
                    last_active_at=utc(day, *last),
                    active_seconds=active,
                    idle_seconds=idle,
                )
            )
        for device, day, user, app, title, seconds in apps:
            db.add(AppUsageDay(device_id=device, day=day, username=user, app=app, app_title=title, seconds=seconds))
        db.commit()


RANGE = {"from": DAY1.isoformat(), "to": DAY2.isoformat()}


def test_work_hours_rows_and_summary(admin: TestClient) -> None:
    seed_activity(admin)
    r = admin.get("/api/reports/work-hours", params=RANGE)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["start"], body["end"]) == ("2026-09-28", "2026-09-29")
    assert body["total_rows"] == 4 and body["truncated"] is False
    assert "keyboard or mouse used within 5 minutes" in body["note"]
    first = body["rows"][0]  # newest day first
    assert first["day"] == "2026-09-29" and first["hostname"] == "HO-R1-PC01" and first["branch_name"] == "Head Office"
    assert first["first_active_at"] == "2026-09-29T04:00:00Z" and first["active_seconds"] == 7 * 3600

    users = {u["username"].lower(): u for u in body["users"]}
    ramesh = users["ramesh"]
    # Two PCs on 28 Sep count as one day: start 08:30 (the earlier PC), end 18:00.
    assert ramesh["days_present"] == 2 and ramesh["pcs"] == ["HO-R1-PC01", "HO-R1-PC02"]
    assert ramesh["avg_start"] == "09:00"  # (08:30 + 09:30) / 2
    assert ramesh["avg_end"] == "18:30"  # (18:00 + 19:00) / 2
    assert ramesh["active_seconds"] == 6 * 3600 + 1800 + 7 * 3600
    assert ramesh["avg_active_seconds"] == ramesh["active_seconds"] // 2
    assert users["neha"]["days_present"] == 1 and users["neha"]["avg_start"] == "10:00"
    assert body["users"][0]["username"].lower() == "ramesh"  # most active first


def test_work_hours_filters(admin: TestClient) -> None:
    seed_activity(admin)
    get = lambda **q: admin.get("/api/reports/work-hours", params={**RANGE, **q}).json()  # noqa: E731
    assert {r["username"] for r in get(branch_id=branch_id(admin, "BR1"))["rows"]} == {"neha"}
    assert {r["hostname"] for r in get(room_id=room_id(admin, "HO", "R1"))["rows"]} == {"HO-R1-PC01", "HO-R1-PC02"}
    assert get(username="RAM")["total_rows"] == 3  # contains, any case
    assert get(device_id=dev_id(admin, "HO-R1-PC02"))["total_rows"] == 1
    one_day = admin.get("/api/reports/work-hours", params={"from": "2026-09-29", "to": "2026-09-29"}).json()
    assert one_day["total_rows"] == 1
    # Default: today (IST) only; nothing seeded for today.
    assert admin.get("/api/reports/work-hours").json()["start"] == reports.ist_today(datetime.now(UTC)).isoformat()
    for bad in (
        {"from": "2026-09-30", "to": "2026-09-01"},
        {"from": "yesterday"},
        {"from": "2025-01-01", "to": "2026-09-30"},
    ):
        r = admin.get("/api/reports/work-hours", params=bad)
        assert r.status_code == 422, bad


def test_rights_and_scope(admin: TestClient) -> None:
    seed_activity(admin)
    br1 = {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    nobody = staff_client(admin, "noreports", ["devices.view"], br1)
    for path in (
        "/api/reports/work-hours",
        "/api/reports/work-hours.xlsx",
        "/api/reports/app-usage",
        "/api/reports/app-usage.xlsx",
    ):
        assert nobody.get(path, params=RANGE).status_code == 403, path
    # One switch per report.
    hours_only = staff_client(admin, "hoursonly", ["reports.work_hours"], br1)
    assert hours_only.get("/api/reports/work-hours", params=RANGE).status_code == 200
    assert hours_only.get("/api/reports/app-usage", params=RANGE).status_code == 403
    apps_only = staff_client(admin, "appsonly", ["reports.app_usage"], br1)
    assert apps_only.get("/api/reports/work-hours", params=RANGE).status_code == 403

    # Staff see only the devices in their scope: Branch 1 has neha only.
    body = hours_only.get("/api/reports/work-hours", params=RANGE).json()
    assert {r["username"] for r in body["rows"]} == {"neha"} and [u["username"] for u in body["users"]] == ["neha"]
    # Asking for another branch shows nothing (not an error, nothing leaks).
    other = hours_only.get("/api/reports/work-hours", params={**RANGE, "branch_id": branch_id(admin, "HO")}).json()
    assert other["rows"] == [] and other["users"] == []
    apps = apps_only.get("/api/reports/app-usage", params=RANGE).json()
    assert {a["app"] for a in apps["apps"]} == {"chrome", "odin"}


def _sheet_headers(content: bytes) -> dict[str, list[Any]]:
    wb = load_workbook(io.BytesIO(content))
    return {ws.title: [c.value for c in ws[1]] for ws in wb.worksheets}


def test_work_hours_excel(admin: TestClient) -> None:
    seed_activity(admin)
    r = admin.get("/api/reports/work-hours.xlsx", params=RANGE)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == reports.XLSX_MEDIA
    assert 'filename="orbit-work-hours-2026-09-28-to-2026-09-29.xlsx"' in r.headers["content-disposition"]
    headers = _sheet_headers(r.content)
    assert list(headers) == ["Daily", "Summary", "About"]
    assert headers["Daily"][:3] == ["Date", "User", "PC"] and "Active hours" in headers["Daily"]
    assert headers["Summary"][:4] == ["User", "Days present", "Average start (IST)", "Average end (IST)"]
    wb = load_workbook(io.BytesIO(r.content))
    daily = wb["Daily"]
    assert daily.freeze_panes == "A2" and daily.auto_filter.ref
    assert daily.max_row == 5  # header + 4 rows
    row = [c.value for c in daily[2]]
    assert row[0] == datetime(2026, 9, 29) and row[1] == "ramesh" and row[2] == "HO-R1-PC01"
    assert row[6] == datetime(2026, 9, 29, 9, 30)  # IST, shown as a time
    assert row[8] == 7.0
    audit = audit_rows(admin, "report.work_hours_download")[-1]
    assert audit["username"] == "admin" and audit["from"] == "2026-09-28" and audit["rows"] == 4


def test_app_usage_json_and_excel(admin: TestClient) -> None:
    seed_activity(admin)
    body = admin.get("/api/reports/app-usage", params=RANGE).json()
    top = body["apps"][0]
    # "excel" and "EXCEL.EXE" are one app; its name is the product name the agent sent.
    assert (top["app"], top["title"], top["seconds"], top["users"], top["pcs"]) == (
        "excel",
        "Microsoft Excel",
        6 * 3600,
        1,
        1,
    )
    chrome = next(a for a in body["apps"] if a["app"] == "chrome")
    assert chrome["users"] == 2 and chrome["pcs"] == 2 and chrome["seconds"] == 4 * 3600
    assert body["total_seconds"] == 11 * 3600 and body["more_apps"] == 0
    ramesh = next(u for u in body["users"] if u["username"] == "ramesh")
    assert ramesh["seconds"] == 7 * 3600 and ramesh["apps"][0]["app"] == "excel" and ramesh["app_count"] == 2
    assert admin.get("/api/reports/app-usage", params={**RANGE, "username": "neha"}).json()["total_seconds"] == 4 * 3600

    r = admin.get("/api/reports/app-usage.xlsx", params=RANGE)
    assert r.status_code == 200
    headers = _sheet_headers(r.content)
    assert list(headers) == ["Top apps", "By user", "Daily", "About"]
    assert headers["Top apps"] == ["App", "Name", "Hours", "Share %", "Users", "PCs"]
    assert headers["By user"][:3] == ["User", "App", "Name"]
    assert audit_rows(admin, "report.app_usage_download")[-1]["apps"] == 3


def test_excel_text_never_becomes_a_formula(admin: TestClient) -> None:
    seed_activity(admin)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.add(
            UserActivityDay(
                device_id=dev_id(admin, "HO-R1-PC03"),
                day=DAY1,
                username='=HYPERLINK("http://x")\x07',
                active_seconds=60,
                idle_seconds=0,
            )
        )
        db.commit()
    wb = load_workbook(io.BytesIO(admin.get("/api/reports/work-hours.xlsx", params=RANGE).content))
    cells = [c for row in wb["Daily"].iter_rows() for c in row if isinstance(c.value, str) and "HYPERLINK" in c.value]
    assert cells and all(c.data_type == "s" for c in cells)
    assert all("\x07" not in c.value for c in cells)


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [(None, None), (0, "00:00"), (545.4, "09:05"), (1439.6, "00:00")],
)
def test_hhmm(minutes: float | None, expected: str | None) -> None:
    assert reports.hhmm(minutes) == expected


def test_time_on_two_pcs_at_once_counts_once() -> None:
    """A PC and the RDP server it works on both see the same keyboard: the day's active time is at most its span."""

    def row(host: str, active: int, idle: int) -> reports.WorkRow:
        return reports.WorkRow(
            day=DAY1,
            username="neha",
            device_id=1,
            hostname=host,
            alias=None,
            branch_name=None,
            room_name=None,
            first_active_at=utc(DAY1, 9, 0),
            last_active_at=utc(DAY1, 17, 55),
            active_seconds=active,
            idle_seconds=idle,
        )

    (s,) = reports.work_summary([row("BR1-R1-PC01", 7 * 3600, 3600), row("HO-SR-RDP01", 7 * 3600, 3600)])
    assert s.active_seconds == 9 * 3600  # 09:00-17:55 plus the last 5-minute window, not 14 hours
    assert s.idle_seconds == 0
    (one,) = reports.work_summary([row("BR1-R1-PC01", 7 * 3600, 3600)])
    assert (one.active_seconds, one.idle_seconds) == (7 * 3600, 3600)


def test_a_server_that_serves_the_branch_is_not_in_its_staffs_reports(admin: TestClient) -> None:
    """Security review B5: HO-SR-RDP01 serves Branch 1, so Branch 1 staff may SEE it, but its work hours belong to
    users of every branch. Personal reports use the manage scope: the server's rows stay out."""
    seed_activity(admin)
    rdp = dev_id(admin, "HO-SR-RDP01")
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.add(
            UserActivityDay(
                device_id=rdp,
                day=DAY1,
                username="ajay.br2",
                first_active_at=utc(DAY1, 9, 0),
                last_active_at=utc(DAY1, 17, 0),
                active_seconds=6 * 3600,
                idle_seconds=3600,
            )
        )
        db.commit()
    br1 = {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    staff = staff_client(admin, "br1hours", ["devices.view", "reports.work_hours", "reports.compliance"], br1)
    assert staff.get(f"/api/devices/{rdp}").status_code == 200  # seen: it serves Branch 1
    body = staff.get("/api/reports/work-hours", params=RANGE).json()
    assert {r["username"] for r in body["rows"]} == {"neha"}
    everyone = admin.get("/api/reports/work-hours", params=RANGE).json()
    assert "ajay.br2" in {r["username"] for r in everyone["rows"]}
