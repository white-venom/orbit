"""Install codes for Orbit Setup (Phase 2b): the code format and hashing, create / list / revoke, expiry and uses,
the rights (devices.install) and the manage scope, the staff limits (B6), and the public download page address."""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from typing import Any

from conftest import branch_id, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import setup as st
from app.models import AuditLog, InstallCode
from app.timeutil import parse_ts, utcnow

CODE_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{3}-[0-9A-HJKMNP-TV-Z]{3}-[0-9A-HJKMNP-TV-Z]{2}$")
ALL = {"all": True, "branch_ids": [], "room_ids": []}


def make_code(c: TestClient, **body: Any) -> dict[str, Any]:
    r = c.post("/api/install-codes", json={"label": "Accounts PCs", **body})
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def code_row(c: TestClient, code_id: int) -> InstallCode:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(InstallCode, code_id)
        assert row is not None
        db.expunge(row)
        return row


def set_row(c: TestClient, code_id: int, **values: Any) -> None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(InstallCode, code_id)
        assert row is not None
        for k, v in values.items():
            setattr(row, k, v)
        db.commit()


def audit_rows(c: TestClient, action: str) -> list[AuditLog]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


# ---- the code itself -----------------------------------------------------------------------------------------------


def test_code_alphabet_has_no_look_alikes_and_40_bits() -> None:
    assert len(st.CODE_ALPHABET) == 32 and len(set(st.CODE_ALPHABET)) == 32
    assert not set("ILOU") & set(st.CODE_ALPHABET)
    assert len(st.CODE_ALPHABET) ** st.CODE_LENGTH >= 2**40
    codes = {st.new_code() for _ in range(200)}
    assert len(codes) == 200  # random, not repeating
    for n in codes:
        assert len(n) == 8 and all(ch in st.CODE_ALPHABET for ch in n)
        assert CODE_RE.match(st.format_code(n))


def test_code_input_is_forgiving() -> None:
    assert st.normalize_code("k7p-4qx-m2") == "K7P4QXM2"
    assert st.normalize_code("  K7P 4QX M2 ") == "K7P4QXM2"
    # O reads as 0, I and L as 1 (neither appears in a code).
    assert st.normalize_code("OAB-IL1-23") == "0AB11123"
    for bad in ("", None, "K7P-4QX", "K7P-4QX-M2X", "K7P-4QX-M!", "U7P-4QX-M2"):
        assert st.normalize_code(bad) is None
    assert st.hash_code("K7P4QXM2") == hashlib.sha256(b"K7P4QXM2").hexdigest()
    assert st.code_hint("K7P4QXM2") == "M2"


# ---- create / list / revoke ----------------------------------------------------------------------------------------


def test_create_shows_the_code_once_and_stores_only_its_hash(admin: TestClient) -> None:
    ho = branch_id(admin, "HO")
    body = make_code(admin, branch_id=ho)
    code = body["code"]
    assert CODE_RE.match(code)
    normalized = code.replace("-", "")
    assert body["hint"] == normalized[-2:]
    assert body["state"] == "active" and body["uses"] == 0 and body["uses_left"] == 10 and body["max_uses"] == 10
    assert body["downloads"] == 0
    assert body["branch_id"] == ho and body["branch_name"] == "Head Office" and body["room_id"] is None
    assert body["created_by"] == "admin" and body["revoked"] is False and body["last_used_at"] is None
    # Valid 24 hours by default.
    expires = parse_ts(body["expires_at"])
    assert expires is not None and expires > utcnow() + timedelta(hours=23)
    row = code_row(admin, body["id"])
    assert row.code_hash == hashlib.sha256(normalized.encode()).hexdigest()
    assert timedelta(hours=23, minutes=59) <= row.expires_at - row.created_at <= timedelta(hours=24)

    listed = admin.get("/api/install-codes").json()
    assert set(listed) == {"items", "total", "public_url", "can_edit_public_url"}
    item = next(i for i in listed["items"] if i["id"] == body["id"])
    assert "code" not in item  # never again
    # Nowhere in the audit log either.
    [made] = [a for a in audit_rows(admin, "install_code.create") if a.target_id == body["id"]]
    assert code not in str(made.detail) and normalized not in str(made.detail)
    assert made.detail["hint"] == body["hint"] and made.detail["branch_id"] == ho


def test_create_with_a_room_and_the_limits(admin: TestClient) -> None:
    r2 = room_id(admin, "HO", "R2")
    body = make_code(admin, room_id=r2, valid_hours=720, max_uses=500)
    assert body["room_id"] == r2 and body["room_name"] == "Sales" and body["branch_name"] == "Head Office"
    assert body["uses_left"] == 500
    for bad in ({"valid_hours": 0}, {"valid_hours": 721}, {"max_uses": 0}, {"max_uses": 501}, {"label": ""}):
        assert admin.post("/api/install-codes", json={"label": "x", **bad}).status_code == 422, bad
    assert admin.post("/api/install-codes", json={"label": "   "}).status_code == 422
    assert admin.post("/api/install-codes", json={"label": "a\x07b"}).status_code == 422
    other = branch_id(admin, "BR1")
    r = admin.post("/api/install-codes", json={"label": "x", "branch_id": other, "room_id": r2})
    assert r.status_code == 422 and r.json()["code"] == "room_not_in_branch"
    assert admin.post("/api/install-codes", json={"label": "x", "room_id": 999999}).status_code == 404
    assert admin.post("/api/install-codes", json={"label": "x", "branch_id": 999999}).status_code == 404


def test_staff_codes_are_shorter_and_smaller(admin: TestClient) -> None:
    """B6: a code unlocks the installer package (Zabbix PSK, MeshCentral agent). Staff codes work for at most 7 days
    and 50 PCs; super admins keep 30 days and 500 PCs."""
    staff = staff_client(admin, "installer", ["devices.view", "devices.install"], ALL)
    ok = staff.post("/api/install-codes", json={"label": "x", "valid_hours": 168, "max_uses": 50})
    assert ok.status_code == 201, ok.text
    assert ok.json()["max_uses"] == 50 and ok.json()["downloads"] == 0
    for bad in ({"valid_hours": 169}, {"valid_hours": 720}, {"max_uses": 51}, {"max_uses": 500}):
        r = staff.post("/api/install-codes", json={"label": "x", **bad})
        assert r.status_code == 422 and r.json()["code"] == "code_limit", bad
        assert "7 days and 50 PCs" in r.json()["detail"] and "super admin" in r.json()["detail"]
    assert len([a for a in audit_rows(admin, "install_code.create") if a.username == "installer"]) == 1
    big = make_code(admin, valid_hours=720, max_uses=500)
    assert big["max_uses"] == 500


def test_states_expired_used_up_and_revoke(admin: TestClient) -> None:
    a, b, c = make_code(admin), make_code(admin), make_code(admin, max_uses=2)
    set_row(admin, a["id"], expires_at=utcnow() - timedelta(minutes=1))
    set_row(admin, c["id"], uses=2)
    states = {i["id"]: i["state"] for i in admin.get("/api/install-codes").json()["items"]}
    assert states[a["id"]] == "expired" and states[b["id"]] == "active" and states[c["id"]] == "used_up"

    r = admin.post(f"/api/install-codes/{b['id']}/revoke")
    assert r.status_code == 200 and r.json()["state"] == "revoked" and r.json()["revoked"] is True
    assert admin.post(f"/api/install-codes/{b['id']}/revoke").status_code == 200  # twice: no change
    rows = [x for x in audit_rows(admin, "install_code.revoke") if x.target_id == b["id"]]
    assert len(rows) == 1 and rows[0].detail["hint"] == b["hint"]
    assert admin.post("/api/install-codes/999999/revoke").status_code == 404
    # Revoked wins over expired / used up.
    set_row(admin, c["id"], revoked=True)
    states = {i["id"]: i["state"] for i in admin.get("/api/install-codes").json()["items"]}
    assert states[c["id"]] == "revoked"
    # Newest first.
    ids = [i["id"] for i in admin.get("/api/install-codes").json()["items"]]
    assert ids.index(c["id"]) < ids.index(a["id"])


def test_rights_and_scope(admin: TestClient) -> None:
    br1, br2 = branch_id(admin, "BR1"), branch_id(admin, "BR2")
    admins_br2 = make_code(admin, branch_id=br2)
    admins_all = make_code(admin)

    manager = staff_client(admin, "manager", ["devices.view", "devices.manage"], ALL)
    assert manager.get("/api/install-codes").status_code == 403  # devices.install is its own right
    assert manager.post("/api/install-codes", json={"label": "x"}).status_code == 403

    br1_staff = staff_client(
        admin, "br1it", ["devices.view", "devices.install"], {"all": False, "branch_ids": [br1], "room_ids": []}
    )
    mine = br1_staff.post("/api/install-codes", json={"label": "BR1 billing", "room_id": room_id(admin, "BR1", "R1")})
    assert mine.status_code == 201, mine.text
    for body in ({"branch_id": br2}, {"room_id": room_id(admin, "BR2", "R1")}):
        r = br1_staff.post("/api/install-codes", json={"label": "x", **body})
        assert r.status_code == 403, body
    # No branch: the code offers the rooms the maker manages (Branch 1).
    free = br1_staff.post("/api/install-codes", json={"label": "any of mine"})
    assert free.status_code == 201
    admins_br1 = make_code(admin, branch_id=br1)

    seen = {i["id"] for i in br1_staff.get("/api/install-codes").json()["items"]}
    assert {mine.json()["id"], free.json()["id"], admins_br1["id"]} <= seen
    assert admins_br2["id"] not in seen and admins_all["id"] not in seen
    assert br1_staff.post(f"/api/install-codes/{admins_br2['id']}/revoke").status_code == 404
    assert br1_staff.post(f"/api/install-codes/{admins_br1['id']}/revoke").status_code == 200
    # The admin sees everything.
    assert {mine.json()["id"], free.json()["id"]} <= {i["id"] for i in admin.get("/api/install-codes").json()["items"]}
    assert br1_staff.get("/api/install-codes").json()["can_edit_public_url"] is False

    nothing = staff_client(
        admin, "noscope", ["devices.view", "devices.install"], {"all": False, "branch_ids": [], "room_ids": []}
    )
    r = nothing.post("/api/install-codes", json={"label": "x"})
    assert r.status_code == 422 and r.json()["code"] == "no_rooms"


def test_public_url_setting(admin: TestClient) -> None:
    assert admin.get("/api/install-codes").json()["public_url"] is None
    assert admin.get("/api/install-codes").json()["can_edit_public_url"] is True
    r = admin.patch("/api/install-codes/settings", json={"public_url": "https://orbit-setup.vercel.app/"})
    assert r.status_code == 200 and r.json() == {"public_url": "https://orbit-setup.vercel.app", "require_code": True}
    assert admin.get("/api/install-codes").json()["public_url"] == "https://orbit-setup.vercel.app"
    [row] = audit_rows(admin, "setup.settings")
    assert row.detail == {"public_url": {"from": None, "to": "https://orbit-setup.vercel.app"}}
    for bad in ("http://orbit-setup.vercel.app", "orbit-setup.vercel.app", "https://x.app/a b", "https://" + "a" * 300):
        r = admin.patch("/api/install-codes/settings", json={"public_url": bad})
        assert r.status_code == 422, bad
    assert admin.patch("/api/install-codes/settings", json={"public_url": ""}).json() == {
        "public_url": None,
        "require_code": True,
    }
    assert admin.get("/api/install-codes").json()["public_url"] is None

    staff = staff_client(admin, "installer", ["devices.view", "devices.install"], ALL)
    assert staff.patch("/api/install-codes/settings", json={"public_url": None}).status_code == 403
