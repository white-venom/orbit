"""The install code switch (Admin > Install codes): on (the default) Orbit Setup needs a code; off it goes without one
and the PC lands on Pending with its details. The setting (super admin + "Confirm it's you", audited, one warning
event when switched off), the setup information, the package (60 downloads per 10 minutes without a code) and enroll
in both modes, and Orbit Setup 0.2.x, which always sends whatever was typed."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import branch_id, login, make_settings, new_client, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_setup import (
    AGENT,
    audit_rows,
    device,
    digest,
    enroll,
    enroll_body,
    ident,
    identity_of,
    make_code,
    put_zip,
    set_code,
    updater_claims,
    uses,
)

from app import setup as st
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.main import create_app
from app.models import Enrollment, Event
from app.timeutil import utcnow

ALL = {"all": True, "branch_ids": [], "room_ids": []}


@pytest.fixture
def c(tmp_path: Path) -> Iterator[TestClient]:
    settings: Settings = make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"))
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        yield client


def switch(c: TestClient, on: bool) -> dict[str, Any]:
    assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    r = c.patch("/api/install-codes/settings", json={"require_code": on})
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def off_events(c: TestClient) -> list[Event]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(Event).where(Event.kind == st.CODE_OFF_EVENT)))


def no_code_body(room: int, branch: int, code: str | None = None, **over: Any) -> dict[str, Any]:
    """What Orbit Setup sends without a code (code given: what an older Setup sends, the typed text)."""
    body = enroll_body(code or "", room, branch, **over)
    if code is None:
        del body["code"]
    return body


# ---- the setting ----------------------------------------------------------------------------------------------------


def test_the_switch_needs_a_super_admin_who_confirmed_it_is_them(c: TestClient) -> None:
    assert c.get("/api/install-codes/settings").json() == {"public_url": None, "require_code": True}
    installer = staff_client(c, "installer", ["devices.view", "devices.install"], ALL)
    assert installer.get("/api/install-codes/settings").json()["require_code"] is True  # the Install agent dialog
    viewer = staff_client(c, "viewer", ["devices.view"], ALL)
    assert viewer.get("/api/install-codes/settings").status_code == 403
    assert installer.patch("/api/install-codes/settings", json={"require_code": False}).status_code == 403

    assert (
        c.patch("/api/install-codes/settings", json={"public_url": "https://orbit-setup.vercel.app"}).status_code == 200
    )
    # Off without "Confirm it's you": refused, nothing changes.
    r = c.patch("/api/install-codes/settings", json={"require_code": False})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert c.get("/api/install-codes/settings").json()["require_code"] is True and off_events(c) == []

    assert switch(c, False) == {"public_url": "https://orbit-setup.vercel.app", "require_code": False}  # address kept
    [row] = [a for a in audit_rows(c, "setup.settings") if "require_code" in a.detail]
    assert row.detail == {"require_code": {"from": True, "to": False}} and row.username == "admin"
    [ev] = off_events(c)
    assert ev.severity == "warning" and "no longer asks for an install code" in ev.title and "admin" in ev.title
    # The same value again: no audit row, no second event.
    assert c.patch("/api/install-codes/settings", json={"require_code": False}).json()["require_code"] is False
    assert len([a for a in audit_rows(c, "setup.settings") if "require_code" in a.detail]) == 1
    # The address alone still needs no confirmation and leaves the switch as it is.
    fresh = new_client(c)
    assert login(fresh).status_code == 200
    r = fresh.patch("/api/install-codes/settings", json={"public_url": None})
    assert r.status_code == 200 and r.json() == {"public_url": None, "require_code": False}
    # Back on: audited, no warning event.
    assert switch(c, True)["require_code"] is True
    assert [a.detail for a in audit_rows(c, "setup.settings") if "require_code" in a.detail][-1] == {
        "require_code": {"from": False, "to": True}
    }
    assert len(off_events(c)) == 1


# ---- the setup information ------------------------------------------------------------------------------------------


def test_info_in_both_modes(c: TestClient) -> None:
    anon = new_client(c)
    ho = branch_id(c, "HO")
    r = anon.get("/api/setup/info")
    assert r.status_code == 403 and r.json()["code"] == "code_required" and "install code" in r.json()["detail"]
    valid = make_code(c, branch_id=ho)["code"]
    expired = make_code(c)
    set_code(c, expired["id"], expires_at=utcnow() - timedelta(seconds=1))

    switch(c, False)
    body = anon.get("/api/setup/info").json()
    assert body["code"] is None and body["code_required"] is False
    assert body["defaults"] == {"branch_id": None, "room_id": None}
    assert body["branches"][0]["code"] == "HO" and len(body["branches"]) == 4  # every branch with rooms
    assert all(b["rooms"] for b in body["branches"])
    assert body["consent"]["version"] == st.CONSENT_VERSION and body["limits"]["alias"] == 64
    # Orbit Setup 0.2.x sends whatever was typed: ignored unless it is a valid code (no wrong-code budget used).
    for typed in ("", "hello", "ZZZ-ZZZ-ZZ", expired["code"]):
        got = anon.get("/api/setup/info", params={"code": typed})
        assert got.status_code == 200 and got.json()["code"] is None, typed
    for i in range(st.WRONG_GLOBAL[0] + 5):
        assert anon.get("/api/setup/info", params={"code": f"QQQ-QQQ-{i:02d}"[:10]}).status_code == 200
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.scalar(select(Event.id).where(Event.kind == st.GUESSING_EVENT)) is None
    # A valid code still preselects its branch and shows its uses.
    one = anon.get("/api/setup/info", params={"code": valid.lower()}).json()
    assert one["code"]["label"] == "New PCs" and one["code_required"] is False
    assert [b["code"] for b in one["branches"]] == ["HO"] and one["defaults"]["branch_id"] == ho

    switch(c, True)
    assert anon.get("/api/setup/info", params={"code": "hello"}).json()["code"] == "code_unknown"
    assert anon.get("/api/setup/info", params={"code": valid}).json()["code_required"] is True


# ---- the package ----------------------------------------------------------------------------------------------------


def test_package_without_a_code(c: TestClient) -> None:
    anon = new_client(c)
    data = put_zip(c)
    r = anon.get("/api/setup/package")
    assert r.status_code == 403 and r.json()["code"] == "code_required"

    switch(c, False)
    r = anon.get("/api/setup/package", params={"device_key": "KEY-OPEN-1"})
    assert r.status_code == 200 and r.content == data
    row = [a for a in audit_rows(c, "agent.installer_download") if a.detail.get("via") == "setup"][-1]
    assert row.username == st.NO_CODE_ACTOR and row.detail["code_id"] is None
    assert row.detail["device_key"] == "KEY-OPEN-1"
    # An old Orbit Setup with an unknown code: the same.
    assert anon.get("/api/setup/package", params={"code": "ZZZ-ZZZ-ZZ"}).status_code == 200
    # A valid code is still counted in the database.
    code = make_code(c, max_uses=1)
    assert anon.get("/api/setup/package", params={"code": code["code"]}).status_code == 200
    assert next(i for i in c.get("/api/install-codes").json()["items"] if i["id"] == code["id"])["downloads"] == 1
    # Without a code: 60 downloads per 10 minutes for all PCs together.
    lim = st.limiter_for(c.app.state)
    for _ in range(st.OPEN_PACKAGES[0] - 2):  # 2 open downloads above
        lim.hit("setup:package:open", *st.OPEN_PACKAGES)
    r = anon.get("/api/setup/package")
    assert r.status_code == 429 and r.json()["code"] == "too_many_requests" and r.headers["retry-after"]
    # ... while a valid code still downloads.
    assert anon.get("/api/setup/package", params={"code": code["code"]}).status_code == 200


# ---- enroll ---------------------------------------------------------------------------------------------------------


def test_enroll_without_a_code(c: TestClient) -> None:
    anon = new_client(c)
    br2, br2_r1 = branch_id(c, "BR2"), room_id(c, "BR2", "R1")
    r = enroll(anon, no_code_body(br2_r1, br2))
    assert r.status_code == 403 and r.json()["code"] == "code_required"
    assert enroll(anon, no_code_body(br2_r1, br2, code="hello")).json()["code"] == "code_unknown"

    switch(c, False)
    # No identity: still 426 for an old Orbit Setup (before 0.2.6), with or without a code.
    assert anon.post("/api/setup/enroll", json=no_code_body(br2_r1, br2)).status_code == 426
    r = enroll(anon, no_code_body(br2_r1, br2))  # any room of any branch
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "waiting" and body["counted"] is False and body["uses_left"] is None
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        e = db.scalar(select(Enrollment).where(Enrollment.device_key == "SETUP-KEY-0001"))
        assert e is not None and e.install_code_id is None and e.source == "setup" and e.room_id == br2_r1
        assert e.identity_hash == digest(0xA1) and e.consent_by == "Neha Verma"
    [row] = audit_rows(c, "setup.enroll")
    assert row.username == st.NO_CODE_ACTOR and row.detail["code_id"] is None and row.detail["counted"] is False
    # Orbit Setup 0.2.x sends what was typed: an unknown code is ignored.
    again = enroll(anon, no_code_body(br2_r1, br2, code="K7P-4QX-M2", alias="Again"))
    assert again.status_code == 200 and again.json()["state"] == "waiting"
    # Another identity for the same PC: refused like with a code.
    hijack = enroll(anon, no_code_body(br2_r1, br2, alias="Taken"), ident(0x66))
    assert hijack.status_code == 403 and hijack.json()["code"] == "agent_identity_mismatch"
    [refused] = audit_rows(c, "setup.enroll_refused")
    assert refused.username == st.NO_CODE_ACTOR and refused.detail["code_id"] is None
    # Validation as before.
    assert enroll(anon, no_code_body(999999, br2)).json()["code"] == "invalid_room"
    assert (
        enroll(anon, no_code_body(br2_r1, br2, consent={"accepted": False, "name": "x", "version": "v"})).status_code
        == 422
    )

    # A valid code still counts its use and limits the rooms to its own.
    ho = branch_id(c, "HO")
    code = make_code(c, branch_id=ho, max_uses=2)
    other = enroll(anon, no_code_body(br2_r1, br2, code=code["code"], device_key="SETUP-KEY-0002"), ident(2))
    assert other.status_code == 422 and other.json()["code"] == "invalid_room"
    ok = enroll(
        anon, no_code_body(room_id(c, "HO", "R1"), ho, code=code["code"], device_key="SETUP-KEY-0002"), ident(2)
    )
    assert ok.status_code == 200 and ok.json()["counted"] is True and ok.json()["uses_left"] == 1
    assert uses(c, code["id"]) == 1


def test_a_pending_pc_without_a_code_waits_for_an_admin(c: TestClient) -> None:
    """Without a code the PC lands on Pending with its details and requested room; its identity is claimed (trust on
    first use, like the updater); branch staff don't get it in their scope from the room it asked for."""
    switch(c, False)
    pc = device(c, "HO-R3-PC16")  # pending, no identity yet
    br1, br1_r2 = branch_id(c, "BR1"), room_id(c, "BR1", "R2")
    staff = staff_client(
        c,
        "br1it",
        ["devices.view", "devices.manage", "devices.install"],
        {"all": False, "branch_ids": [br1], "room_ids": []},
    )
    r = enroll(new_client(c), no_code_body(br1_r2, br1, device_key=pc.device_key))
    assert r.status_code == 200 and r.json()["state"] == "pending" and r.json()["device_id"] == pc.id
    row = identity_of(c, pc.id)
    assert row is not None and row.secret_hash == digest(0xA1)
    d = c.get(f"/api/devices/{pc.id}").json()
    assert d["state"] == "pending" and d["room_id"] is None and d["alias"] == "Front desk"
    item = next(x for x in c.get("/api/devices/pending").json()["items"] if x["id"] == pc.id)
    assert item["suggested_room_id"] == br1_r2 and item["placement_note"].startswith(
        "Requested in Orbit Setup: Branch 1 → "
    )
    assert pc.id not in {x["id"] for x in staff.get("/api/devices/pending").json()["items"]}
    # The admin approves it there.
    ok = c.post("/api/devices/approve-bulk", json={"ids": [pc.id], "use_requested_room": True})
    assert ok.status_code == 200 and ok.json()["approved"] == 1, ok.text


def test_an_approved_pc_without_a_code_must_prove_its_identity(c: TestClient) -> None:
    switch(c, False)
    pc = device(c, "HO-R1-PC07")  # approved, its updater hasn't checked in yet
    body = no_code_body(room_id(c, "HO", "R3"), branch_id(c, "HO"), device_key=pc.device_key)
    r = enroll(new_client(c), body)
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_unknown" and "15 minutes" in r.json()["detail"]
    row = identity_of(c, pc.id)
    assert row is None or row.secret_hash is None  # nothing claimed
    updater_claims(c, pc.device_key, AGENT)
    r = enroll(new_client(c), body)
    assert r.status_code == 200 and r.json()["state"] == "approved"
    d = c.get(f"/api/devices/{pc.id}").json()
    assert d["room_id"] == pc.room_id and d["consent"]["by"] == "Neha Verma"
