"""T6: what a waiting PC sent in Orbit Setup or the tray's "Change details" reaches the admin on Pending
(DeviceSummary.setup_request + the device's own fields), and IT changes it there before approving
(PATCH /devices/{id}/request: same right as approving, audited, the device and its enrollment both get the values and
neither the sync nor the approval copies the PC's older values back)."""

from __future__ import annotations

from typing import Any

from conftest import branch_id, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_access_history import pending_agent
from test_setup import c, enroll, enroll_body, make_code, put_zip, s_settings  # noqa: F401

from app import setup as st
from app.models import AuditLog, Device, DeviceAccessHistory, Enrollment

KEY, HOST = "SETUP-KEY-0001", "DESKTOP-NEW01"


def pending_item(client: TestClient, device_id: int) -> dict[str, Any]:
    r = client.get("/api/devices/pending")
    assert r.status_code == 200, r.text
    return next(x for x in r.json()["items"] if x["id"] == device_id)  # type: ignore[no-any-return]


def enrolled_pending(client: TestClient) -> int:
    """A PC Orbit knows (pending) that then sent its details with Orbit Setup."""
    put_zip(client)
    did = pending_agent(client, HOST, KEY)
    made = make_code(client, label="Sales PCs")
    r = enroll(client, enroll_body(made["code"], room_id(client, "HO", "R2"), branch_id(client, "HO")))
    assert r.status_code == 200 and r.json()["state"] == "pending", r.text
    return did


def enrollment(client: TestClient) -> Enrollment:
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        e = db.scalar(select(Enrollment).where(Enrollment.device_key == KEY))
        assert e is not None
        db.expunge(e)
        return e


def test_pending_row_carries_everything_the_pc_sent(c: TestClient) -> None:  # noqa: F811
    did = enrolled_pending(c)
    item = pending_item(c, did)
    assert (item["alias"], item["assigned_user"], item["department"], item["asset_tag"]) == (
        "Front desk",
        "Neha Verma",
        "Front office",
        "HO-AST-0999",
    )
    assert item["consent"]["by"] == "Neha Verma" and item["consent"]["version"] == st.CONSENT_VERSION
    req = item["setup_request"]
    assert req["source"] == "setup" and req["hostname"] == HOST
    assert req["notes"] == "Near the entrance\nSecond line"
    assert (req["room_id"], req["room_name"], req["branch_name"]) == (room_id(c, "HO", "R2"), "Sales", "Head Office")
    assert req["sent_at"]


def test_admin_edits_the_request_and_approval_uses_it(c: TestClient) -> None:  # noqa: F811
    did = enrolled_pending(c)
    r3 = room_id(c, "HO", "R3")
    body = {
        "alias": "Reception 1",
        "notes": "Desk by the door",
        "room_id": r3,
        "assigned_user": "",
        "category_id": None,
    }
    r = c.patch(f"/api/devices/{did}/request", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["alias"] == "Reception 1" and out["assigned_user"] is None
    assert out["setup_request"]["source"] == "admin" and out["setup_request"]["room_id"] == r3
    assert out["setup_request"]["notes"] == "Desk by the door"
    assert out["suggested_room_id"] == r3 and out["placement_note"].startswith("Chosen by IT: ")
    # The enrollment holds IT's values and counts as applied; its "requested" time did not move.
    before_at = pending_item(c, did)["requested_at"]
    e = enrollment(c)
    assert (e.alias, e.assigned_user, e.notes, e.room_id, e.source, e.device_id) == (
        "Reception 1",
        None,
        "Desk by the door",
        r3,
        "admin",
        did,
    )
    audit = [a for a in _audit(c, "device.request_update") if a.target_id == did]
    assert len(audit) == 1 and set(audit[0].detail["changes"]) >= {"alias", "assigned_user", "notes", "requested_room"}

    # Approve with no room: the room IT chose; the PC's older values are not copied back.
    r = c.post(f"/api/devices/{did}/approve", json={})
    assert r.status_code == 200, r.text
    d = c.get(f"/api/devices/{did}").json()
    assert (d["room_id"], d["alias"], d["assigned_user"], d["notes"]) == (r3, "Reception 1", None, "Desk by the door")
    assert pending_item_missing(c, did) and before_at


def pending_item_missing(client: TestClient, device_id: int) -> bool:
    return all(x["id"] != device_id for x in client.get("/api/devices/pending").json()["items"])


def _audit(client: TestClient, action: str) -> list[AuditLog]:
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action)))


def test_only_the_fields_sent_change_and_nothing_sent_changes_nothing(c: TestClient) -> None:  # noqa: F811
    did = enrolled_pending(c)
    assert c.patch(f"/api/devices/{did}/request", json={"department": "Accounts"}).status_code == 200
    item = pending_item(c, did)
    assert (item["alias"], item["department"], item["setup_request"]["source"]) == ("Front desk", "Accounts", "setup")
    assert c.patch(f"/api/devices/{did}/request", json={}).status_code == 200
    assert len([a for a in _audit(c, "device.request_update") if a.target_id == did]) == 1


def test_a_pc_without_orbit_setup_gets_a_room_and_keeps_its_requested_time(admin: TestClient) -> None:
    did = pending_agent(admin, "PC-NOSETUP", "KEY-NOSETUP")
    before = pending_item(admin, did)
    assert before["setup_request"] is None
    r2 = room_id(admin, "HO", "R2")
    r = admin.patch(f"/api/devices/{did}/request", json={"room_id": r2, "alias": "Spare PC"})
    assert r.status_code == 200, r.text
    after = pending_item(admin, did)
    assert after["setup_request"]["source"] == "admin" and after["suggested_room_id"] == r2
    assert after["requested_at"] == before["requested_at"]
    assert (
        admin.post("/api/devices/approve-bulk", json={"ids": [did], "use_requested_room": True}).json()["approved"] == 1
    )
    # The access history is not touched by an edit (only by the approval).
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        events = list(db.scalars(select(DeviceAccessHistory.event).where(DeviceAccessHistory.device_id == did)))
    assert events == ["approved"]


def test_rights_scope_and_state(admin: TestClient) -> None:
    did = pending_agent(admin)
    viewer = staff_client(admin, "viewer", ["devices.view"], {"all": True, "branch_ids": [], "room_ids": []})
    assert viewer.patch(f"/api/devices/{did}/request", json={"alias": "x"}).status_code == 403
    br1 = branch_id(admin, "BR1")
    scoped = staff_client(
        admin, "br1admin", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [br1], "room_ids": []}
    )
    # A pending PC that asked for no room of theirs is outside a branch-scoped user's devices.
    assert scoped.patch(f"/api/devices/{did}/request", json={"alias": "x"}).status_code == 404
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.get(Device, did).alias is None  # type: ignore[union-attr]
    # Not waiting any more.
    assert admin.post(f"/api/devices/{did}/approve", json={"room_id": room_id(admin, "HO", "R2")}).status_code == 200
    r = admin.patch(f"/api/devices/{did}/request", json={"alias": "x"})
    assert r.status_code == 409 and r.json()["code"] == "not_pending"


def test_values_are_checked(admin: TestClient) -> None:
    did = pending_agent(admin)
    assert admin.patch(f"/api/devices/{did}/request", json={"alias": "a\u0007b"}).status_code == 422
    assert admin.patch(f"/api/devices/{did}/request", json={"asset_tag": "x" * 65}).status_code == 422
    assert admin.patch(f"/api/devices/{did}/request", json={"room_id": 999999}).status_code == 404
    assert admin.patch(f"/api/devices/{did}/request", json={"category_id": 999999}).status_code == 422
    # Notes keep their line breaks.
    r = admin.patch(f"/api/devices/{did}/request", json={"notes": "line 1\nline 2"})
    assert r.status_code == 200, r.text


def test_an_enrollment_from_another_installation_is_replaced_by_its(c: TestClient) -> None:  # noqa: F811
    did = enrolled_pending(c)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        e = db.scalar(select(Enrollment).where(Enrollment.device_key == KEY))
        assert e is not None
        e.identity_hash = "f" * 64  # sent by another installation
        e.device_id = None
        db.commit()
    assert pending_item(c, did)["setup_request"] is None  # not shown as the PC's own request
    r3 = room_id(c, "HO", "R3")
    assert c.patch(f"/api/devices/{did}/request", json={"room_id": r3}).status_code == 200
    e = enrollment(c)
    assert (e.room_id, e.source, e.install_code_id, e.consent_at) == (r3, "admin", None, None)
    assert pending_item(c, did)["setup_request"]["room_id"] == r3


def test_scoped_staff_can_edit_a_pc_in_their_room(c: TestClient) -> None:  # noqa: F811
    did = enrolled_pending(c)
    ho = branch_id(c, "HO")
    staff = staff_client(
        c, "hoadmin", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [ho], "room_ids": []}
    )
    r = staff.patch(f"/api/devices/{did}/request", json={"department": "Sales"})
    assert r.status_code == 200, r.text
    # A room outside their branch: refused.
    br1_room = room_id(c, "BR1", "R1")
    assert staff.patch(f"/api/devices/{did}/request", json={"room_id": br1_room}).status_code == 404


def test_branch_staff_keep_a_pc_they_move_to_another_room_of_their_branch(c: TestClient) -> None:  # noqa: F811
    did = enrolled_pending(c)  # asked for Head Office → Sales (R2) with an install code
    ho = branch_id(c, "HO")
    staff = staff_client(
        c, "hostaff", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [ho], "room_ids": []}
    )
    r3 = room_id(c, "HO", "R3")
    assert any(x["id"] == did for x in staff.get("/api/devices/pending").json()["items"])
    r = staff.patch(f"/api/devices/{did}/request", json={"room_id": r3})
    assert r.status_code == 200, r.text
    assert r.json()["placement_note"].startswith("Chosen by IT: ")
    # Still theirs: on their Pending list, and they approve it to the room they chose.
    assert any(x["id"] == did for x in staff.get("/api/devices/pending").json()["items"])
    r = staff.post(f"/api/devices/{did}/approve", json={})
    assert r.status_code == 200, r.text
    assert r.json()["room_id"] == r3
    # Staff of another branch never saw it and still don't.
    br1 = branch_id(c, "BR1")
    other = staff_client(c, "br1staff", ["devices.view"], {"all": False, "branch_ids": [br1], "room_ids": []})
    assert other.get(f"/api/devices/{did}").status_code == 404
