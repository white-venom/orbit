"""PDF exports (T9, routers/exports.py): the firm's name for the PDF title and the audit entry of each saved PDF."""

from __future__ import annotations

from conftest import room_id, staff_client
from control_helpers import audit_rows, dev_id
from fastapi.testclient import TestClient


def test_info_gives_the_firm_name_to_any_signed_in_user(admin: TestClient) -> None:
    assert admin.get("/api/exports/info").json() == {"firm_name": ""}
    staff = staff_client(admin, "viewer", ["devices.view"], {"all": True})
    assert staff.get("/api/exports/info").status_code == 200
    staff.post("/api/auth/logout")
    assert staff.get("/api/exports/info").status_code == 401


def test_log_records_page_sections_and_rows(admin: TestClient) -> None:
    body = {"page": "devices", "title": "Devices\nreport\t2026", "sections": ["devices", "devices"], "rows": 152}
    r = admin.post("/api/exports/log", json=body)
    assert r.status_code == 204, r.text
    entry = audit_rows(admin, "export.pdf")[-1]
    assert entry["page"] == "devices" and entry["sections"] == ["devices"] and entry["rows"] == 152
    assert entry["title"] == "Devices report 2026" and entry["format"] == "pdf"
    assert entry["target_type"] is None and entry["target_id"] is None


def test_log_names_the_device_only_when_the_user_sees_it(admin: TestClient) -> None:
    pc = dev_id(admin, "HO-R1-PC01")
    assert (
        admin.post(
            "/api/exports/log", json={"page": "device", "sections": ["summary"], "rows": 0, "device_id": pc}
        ).status_code
        == 204
    )
    entry = audit_rows(admin, "export.pdf")[-1]
    assert entry["target_type"] == "device" and entry["target_id"] == pc

    # Staff limited to a Branch 1 room: a head-office device is not named (the export itself is still recorded).
    staff = staff_client(admin, "roomonly", ["devices.view"], {"all": False, "room_ids": [room_id(admin, "BR1", "R1")]})
    assert staff.post("/api/exports/log", json={"page": "device", "rows": 3, "device_id": pc}).status_code == 204
    entry = audit_rows(admin, "export.pdf")[-1]
    assert entry["username"] == "roomonly" and entry["target_id"] is None and entry["rows"] == 3


def test_log_validates_its_input(admin: TestClient) -> None:
    for bad in (
        {"page": "", "rows": 1},
        {"page": "Devices!", "rows": 1},
        {"page": "devices", "rows": -1},
        {"page": "devices", "rows": 1, "sections": ["x" * 65]},
        {"page": "devices", "rows": 1, "sections": [f"s{i}" for i in range(41)]},
        {"page": "devices", "rows": 1, "extra": True},
        {"page": "devices", "rows": 1, "title": "x" * 201},
    ):
        assert admin.post("/api/exports/log", json=bad).status_code == 422, bad
    assert audit_rows(admin, "export.pdf") == []
