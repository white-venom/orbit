"""Install codes shown again ("Show code": kept encrypted, after "Confirm it's you", audited, only working codes made
since migration 0018, never in a list) and the PCs that joined with each code."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from conftest import STAFF_PASSWORD, branch_id, new_client, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_setup import enroll, enroll_body, ident

from app import setup as st
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.models import AuditLog, Device, InstallCode
from app.timeutil import utcnow

ALL = {"all": True, "branch_ids": [], "room_ids": []}


def make_code(c: TestClient, **body: Any) -> dict[str, Any]:
    r = c.post("/api/install-codes", json={"label": "Accounts PCs", **body})
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def set_row(c: TestClient, code_id: int, **values: Any) -> None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(InstallCode, code_id)
        assert row is not None
        for k, v in values.items():
            setattr(row, k, v)
        db.commit()


def reveals(c: TestClient) -> list[AuditLog]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(AuditLog).where(AuditLog.action == "install_code.reveal").order_by(AuditLog.id)))


def step_up(c: TestClient, password: str = DEV_ADMIN_PASSWORD) -> None:
    assert c.post("/api/auth/step-up", json={"password": password}).status_code == 200


def test_show_a_code_again(admin: TestClient) -> None:
    made = make_code(admin)
    code = made["code"]
    assert made["stored"] is True and made["pcs"] == 0
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(InstallCode, made["id"])
        assert row is not None and row.code_secret and code.replace("-", "") not in row.code_secret  # encrypted
    listed = admin.get("/api/install-codes")
    assert code not in listed.text and code.replace("-", "") not in listed.text  # never in a list
    item = next(i for i in listed.json()["items"] if i["id"] == made["id"])
    assert item["stored"] is True and "code" not in item

    # "Confirm it's you" first.
    r = admin.post(f"/api/install-codes/{made['id']}/reveal")
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert reveals(admin) == []
    step_up(admin)
    r = admin.post(f"/api/install-codes/{made['id']}/reveal")
    assert r.status_code == 200 and r.json()["code"] == code and r.json()["label"] == "Accounts PCs"
    [row] = reveals(admin)
    assert row.username == "admin" and row.target_id == made["id"]
    assert row.detail == {"label": "Accounts PCs", "hint": made["hint"]} and code not in str(row.detail)
    assert admin.post("/api/install-codes/999999/reveal").status_code == 404

    # Expired, cancelled and used-up codes stay masked (no confirmation needed to learn that).
    for values in ({"expires_at": utcnow() - timedelta(minutes=1)}, {"revoked": True}, {"uses": 10}):
        other = make_code(admin)
        set_row(admin, other["id"], **values)
        r = new_client(admin).post(f"/api/install-codes/{other['id']}/reveal")
        assert r.status_code in (401, 403)  # no session at all
        r = admin.post(f"/api/install-codes/{other['id']}/reveal")
        assert r.status_code == 409 and r.json()["code"] == "code_not_active", values
    # Made before codes were kept: says so.
    old = make_code(admin)
    set_row(admin, old["id"], code_secret=None)
    assert next(i for i in admin.get("/api/install-codes").json()["items"] if i["id"] == old["id"])["stored"] is False
    r = admin.post(f"/api/install-codes/{old['id']}/reveal")
    assert r.status_code == 409 and r.json()["code"] == "code_not_stored"
    assert r.json()["detail"] == "Made before codes could be shown again: make a new code."
    # Another key (or a changed value): never a wrong code.
    broken = make_code(admin)
    set_row(admin, broken["id"], code_secret=admin.app.state.secret_box.encrypt("AAAAAAAA"))  # type: ignore[attr-defined]
    r = admin.post(f"/api/install-codes/{broken['id']}/reveal")
    assert r.status_code == 409 and r.json()["code"] == "code_unreadable"
    assert len(reveals(admin)) == 1


def test_who_may_show_a_code(admin: TestClient) -> None:
    br1, br2 = branch_id(admin, "BR1"), branch_id(admin, "BR2")
    admins_br1 = make_code(admin, branch_id=br1)
    admins_br2 = make_code(admin, branch_id=br2)
    staff = staff_client(
        admin, "br1it", ["devices.view", "devices.install"], {"all": False, "branch_ids": [br1], "room_ids": []}
    )
    own = staff.post("/api/install-codes", json={"label": "BR1 PCs"}).json()
    step_up(staff, STAFF_PASSWORD)
    assert staff.post(f"/api/install-codes/{own['id']}/reveal").json()["code"] == own["code"]  # their own
    assert staff.post(f"/api/install-codes/{admins_br1['id']}/reveal").json()["code"] == admins_br1["code"]  # in scope
    assert staff.post(f"/api/install-codes/{admins_br2['id']}/reveal").status_code == 404  # outside their branches
    # The right to install Orbit is needed.
    manager = staff_client(admin, "manager", ["devices.view", "devices.manage"], ALL)
    assert manager.post(f"/api/install-codes/{own['id']}/reveal").status_code == 403
    assert {r.username for r in reveals(admin)} == {"br1it"}
    # A super admin sees every code.
    step_up(admin)
    assert admin.post(f"/api/install-codes/{own['id']}/reveal").json()["code"] == own["code"]


def test_the_pcs_that_joined_with_a_code(admin: TestClient) -> None:
    anon = new_client(admin)
    ho, r1, r2 = branch_id(admin, "HO"), room_id(admin, "HO", "R1"), room_id(admin, "HO", "R2")
    code = make_code(admin, branch_id=ho)
    other = make_code(admin, branch_id=ho)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        pc = db.scalar(select(Device).where(Device.hostname == "HO-R3-PC16"))
        assert pc is not None and pc.state == "pending"
        pc_id, pc_key = pc.id, pc.device_key
    # A PC Orbit hasn't seen yet, a pending demo PC, and one PC with the other code.
    assert (
        enroll(anon, enroll_body(code["code"], r1, ho, device_key="NEW-PC-1", hostname="DESKTOP-NEW1")).status_code
        == 200
    )
    r = enroll(anon, enroll_body(code["code"], r2, ho, device_key=pc_key, alias="Sales 16"), ident(0x16))
    assert r.status_code == 200 and r.json()["state"] == "pending"
    assert enroll(anon, enroll_body(other["code"], r1, ho, device_key="NEW-PC-2"), ident(0x22)).status_code == 200

    counts = {i["id"]: i["pcs"] for i in admin.get("/api/install-codes").json()["items"]}
    assert counts[code["id"]] == 2 and counts[other["id"]] == 1
    body = admin.get(f"/api/install-codes/{code['id']}/pcs").json()
    assert body["total"] == 2
    by_host = {p["hostname"]: p for p in body["items"]}
    waiting = by_host["DESKTOP-NEW1"]
    assert waiting["state"] == "waiting" and waiting["device_id"] is None and waiting["alias"] == "Front desk"
    assert waiting["room"] == "Head Office → Accounts" and waiting["enrolled_at"].endswith("Z")
    pending = by_host["HO-R3-PC16"]
    assert pending["state"] == "pending" and pending["device_id"] == pc_id and pending["alias"] == "Sales 16"
    assert pending["room"] == "Head Office → Sales"

    # Approved, then retired: the list follows the device.
    assert admin.post(f"/api/devices/{pc_id}/approve", json={"room_id": r2}).status_code == 200
    states = {p["hostname"]: p["state"] for p in admin.get(f"/api/install-codes/{code['id']}/pcs").json()["items"]}
    assert states["HO-R3-PC16"] == "approved"
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, pc_id)
        assert d is not None
        d.state, d.retired_at = "retired", utcnow()
        db.commit()
    states = {p["hostname"]: p["state"] for p in admin.get(f"/api/install-codes/{code['id']}/pcs").json()["items"]}
    assert states["HO-R3-PC16"] == "retired"

    # Staff who see the code but not the device get no link to it; others don't see the code at all.
    br1 = branch_id(admin, "BR1")
    br1_staff = staff_client(
        admin, "br1it", ["devices.view", "devices.install"], {"all": False, "branch_ids": [br1], "room_ids": []}
    )
    assert br1_staff.get(f"/api/install-codes/{code['id']}/pcs").status_code == 404
    ho_staff = staff_client(
        admin, "hoit", ["devices.view", "devices.install"], {"all": False, "branch_ids": [], "room_ids": [r1]}
    )
    theirs = ho_staff.post("/api/install-codes", json={"label": "Accounts"}).json()
    assert enroll(anon, enroll_body(theirs["code"], r1, ho, device_key="NEW-PC-3"), ident(0x33)).status_code == 200
    [p] = ho_staff.get(f"/api/install-codes/{theirs['id']}/pcs").json()["items"]
    assert p["state"] == "waiting" and p["device_id"] is None
    assert st.joined_state(None) == "waiting"
    assert admin.get("/api/install-codes/999999/pcs").status_code == 404
