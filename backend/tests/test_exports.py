"""PDF exports (T9, routers/exports.py): the firm's name for the PDF title, the audit entry of each saved PDF (known
pages only, clean one-line text, rate limited), and the device events' date range the export asks for."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from conftest import room_id, staff_client
from control_helpers import audit_rows, dev_id
from fastapi.testclient import TestClient

from app.models import DeviceEvent
from app.routers.exports import EXPORT_PAGES, LOG_LIMIT


def _log(c: TestClient, **body: object) -> int:
    return c.post("/api/exports/log", json={"page": "devices", "rows": 1, **body}).status_code


def test_info_gives_the_firm_name_to_any_signed_in_user(admin: TestClient) -> None:
    assert admin.get("/api/exports/info").json() == {"firm_name": ""}
    staff = staff_client(admin, "viewer", ["devices.view"], {"all": True})
    assert staff.get("/api/exports/info").status_code == 200
    staff.post("/api/auth/logout")
    assert staff.get("/api/exports/info").status_code == 401
    assert staff.post("/api/exports/log", json={"page": "devices", "rows": 1}).status_code == 401


def test_log_records_page_sections_rows_and_note(admin: TestClient) -> None:
    body = {
        "page": "devices",
        "title": "Devices\nreport\t2026",
        "note": "For the IT review",
        "sections": ["devices", "devices"],
        "rows": 152,
    }
    r = admin.post("/api/exports/log", json=body)
    assert r.status_code == 204, r.text
    entry = audit_rows(admin, "export.pdf")[-1]
    assert entry["page"] == "devices" and entry["sections"] == ["devices"] and entry["rows"] == 152
    assert entry["title"] == "Devices report 2026" and entry["format"] == "pdf"
    assert entry["note"] == "For the IT review"
    assert entry["target_type"] is None and entry["target_id"] is None


def test_log_strips_control_and_bidi_characters(admin: TestClient) -> None:
    # A right-to-left override would make the audit line read backwards; C1 controls are invisible.
    title = "Q3 \u202ereport\u202c \u2066x\u2069 \x85 done \u200f"
    assert _log(admin, title=title, note="a\u202eb\x9fc") == 204
    entry = audit_rows(admin, "export.pdf")[-1]
    assert entry["title"] == "Q3 report x done"
    assert entry["note"] == "a b c"


def test_log_names_the_device_only_when_the_user_sees_it(admin: TestClient) -> None:
    pc = dev_id(admin, "HO-R1-PC01")
    assert _log(admin, page="device", sections=["summary"], rows=0, device_id=pc) == 204
    entry = audit_rows(admin, "export.pdf")[-1]
    assert entry["target_type"] == "device" and entry["target_id"] == pc

    # Staff limited to a Branch 1 room: a head-office device is not named (the export itself is still recorded).
    staff = staff_client(admin, "roomonly", ["devices.view"], {"all": False, "room_ids": [room_id(admin, "BR1", "R1")]})
    assert _log(staff, page="device", rows=3, device_id=pc) == 204
    entry = audit_rows(admin, "export.pdf")[-1]
    assert entry["username"] == "roomonly" and entry["target_id"] is None and entry["rows"] == 3


def test_log_validates_its_input(admin: TestClient) -> None:
    for bad in (
        {"page": "", "rows": 1},
        {"page": "Devices!", "rows": 1},
        {"page": "not-a-page", "rows": 1},  # only pages that have an Export button
        {"page": "devices", "rows": -1},
        {"page": "devices", "rows": 1, "sections": ["x" * 65]},
        {"page": "devices", "rows": 1, "sections": [f"s{i}" for i in range(41)]},
        {"page": "devices", "rows": 1, "extra": True},
        {"page": "devices", "rows": 1, "title": "x" * 201},
        {"page": "devices", "rows": 1, "note": "x" * 501},
    ):
        assert admin.post("/api/exports/log", json=bad).status_code == 422, bad
    assert audit_rows(admin, "export.pdf") == []
    assert {"devices", "device", "audit", "staff", "copy-paste"} <= EXPORT_PAGES and len(EXPORT_PAGES) == 32


def test_log_refuses_other_sites_and_is_rate_limited(admin: TestClient) -> None:
    r = admin.post("/api/exports/log", json={"page": "devices", "rows": 1}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "bad_origin"
    limit = LOG_LIMIT[0]
    assert all(_log(admin) == 204 for _ in range(limit))
    r = admin.post("/api/exports/log", json={"page": "devices", "rows": 1})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert len(audit_rows(admin, "export.pdf")) == limit
    # Per user: another account is not held back.
    staff = staff_client(admin, "other", ["devices.view"], {"all": True})
    assert _log(staff) == 204


def test_device_events_follow_the_export_dates(admin: TestClient) -> None:
    pc = dev_id(admin, "HO-R1-PC02")
    base = datetime(2026, 9, 1, 6, 0, tzinfo=UTC)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        for i in range(10):  # one event a day, 1 to 10 Sep
            db.add(
                DeviceEvent(
                    device_id=pc, at=base + timedelta(days=i), kind="app_crash", title=f"crash {i}", key=f"t9-{i}"
                )
            )
        db.commit()
    q = {"from": "2026-09-03T00:00:00+05:30", "to": "2026-09-05T23:59:59+05:30", "kind": "app_crash"}
    body = admin.get(f"/api/devices/{pc}/events", params=q).json()
    assert [e["title"] for e in body["items"]] == ["crash 4", "crash 3", "crash 2"] and body["total"] == 3
    page = admin.get(f"/api/devices/{pc}/events", params={**q, "limit": 1, "offset": 1}).json()
    assert [e["title"] for e in page["items"]] == ["crash 3"] and page["total"] == 3
    assert admin.get(f"/api/devices/{pc}/events", params={"from": "yesterday"}).status_code == 422
