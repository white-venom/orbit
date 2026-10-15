"""Orbit Setup's own API (Phase 2b, no session): info, the installer package and enroll with an install code; every
error code, the consent, the branch / room limits, lengths, uses and rate limits; the public Orbit Setup.exe.
Security review 2026-10-01: enroll carries the PC's update identity (B1/B2), used-up codes never download again and
the download count survives a restart (B6), wrong codes never block valid ones (B8)."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import branch_id, login, make_settings, new_client, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import setup as st
from app.config import Settings
from app.main import create_app
from app.models import AgentUpdateStatus, AuditLog, Device, Enrollment, Event, InstallCode, Room, User
from app.timeutil import utcnow

ALL = {"all": True, "branch_ids": [], "room_ids": []}


def ident(n: int) -> dict[str, str]:
    """The header Orbit Setup sends with enroll: the PC's update identity (64 hex digits), one per test PC."""
    return {"Authorization": "Orbit-Agent " + f"{n:02x}" * 32}


def digest(n: int) -> str:
    return st.identity_hash(f"{n:02x}" * 32)


AGENT = ident(0xA1)


@pytest.fixture
def s_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"))


@pytest.fixture
def c(s_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(s_settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        yield client


def folder(c: TestClient) -> Path:
    p = Path(c.app.state.settings.agent_installer_dir)  # type: ignore[attr-defined]
    p.mkdir(parents=True, exist_ok=True)
    return p


def put_zip(c: TestClient, version: str = "0.2.4") -> bytes:
    data = f"PK-fake-installer-{version}".encode() * 50
    (folder(c) / f"Orbit-Agent-Installer-{version}.zip").write_bytes(data)
    return data


def make_code(c: TestClient, **body: Any) -> dict[str, Any]:
    r = c.post("/api/install-codes", json={"label": "New PCs", **body})
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def consent(**over: Any) -> dict[str, Any]:
    return {"accepted": True, "name": "Neha Verma", "version": st.CONSENT_VERSION, **over}


def enroll_body(code: str, room: int, branch: int, **over: Any) -> dict[str, Any]:
    return {
        "code": code,
        "device_key": "SETUP-KEY-0001",
        "hostname": "DESKTOP-NEW01",
        "alias": "Front desk",
        "branch_id": branch,
        "room_id": room,
        "assigned_user": "Neha Verma",
        "department": "Front office",
        "asset_tag": "HO-AST-0999",
        "notes": "Near the entrance\nSecond line",
        "consent": consent(),
        **over,
    }


def device(c: TestClient, hostname: str) -> Device:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname, Device.state != "retired"))
        assert d is not None, hostname
        db.expunge(d)
        return d


def set_code(c: TestClient, code_id: int, **values: Any) -> None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(InstallCode, code_id)
        assert row is not None
        for k, v in values.items():
            setattr(row, k, v)
        db.commit()


def uses(c: TestClient, code_id: int) -> int:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(InstallCode, code_id)
        assert row is not None
        return row.uses


def audit_rows(c: TestClient, action: str) -> list[AuditLog]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


def enroll(client: TestClient, body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    return client.post("/api/setup/enroll", json=body, headers=AGENT if headers is None else headers)


def identity_of(c: TestClient, device_id: int) -> AgentUpdateStatus | None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device_id))
        if row is not None:
            db.expunge(row)
        return row


def updater_claims(c: TestClient, device_key: str, headers: dict[str, str]) -> None:
    """The PC's updater checks in (trust on first use of its identity)."""
    r = new_client(c).get(
        "/api/agent/update-check", params={"device_key": device_key, "version": "0.2.4"}, headers=headers
    )
    assert r.status_code == 200, r.text


# ---- info ------------------------------------------------------------------------------------------------------------


def test_info_lists_what_the_code_offers(c: TestClient) -> None:
    anon = new_client(c)
    ho = branch_id(c, "HO")
    code = make_code(c, branch_id=ho)
    r = anon.get("/api/setup/info", params={"code": code["code"].lower()})
    assert r.status_code == 200, r.text
    body = r.json()
    keys = {"orbit", "code", "code_required", "branches", "defaults", "consent", "package", "limits", "categories"}
    assert set(body) == keys | {"package_linux", "mesh_id"}  # both: test_setup_linux.py
    assert body["code_required"] is True  # the install code switch is on by default
    assert body["orbit"]["version"]
    assert body["code"]["label"] == "New PCs" and body["code"]["uses_left"] == 10
    assert [b["code"] for b in body["branches"]] == ["HO"]  # the code's branch only
    assert [r["code"] for r in body["branches"][0]["rooms"]] == ["R1", "R2", "R3", "SR"]
    assert body["defaults"] == {"branch_id": ho, "room_id": None}
    assert body["consent"]["version"] == st.CONSENT_VERSION
    assert [s["title"] for s in body["consent"]["sections"]] == [
        "What IT can do on this PC",
        "What Orbit collects",
        "What Orbit never does",
    ]
    text = " ".join(body["consent"]["text"]).lower()
    for word in ("notice", "screen", "restart", "windows updates", "messages", "usb", "crashes", "printers"):
        assert word in text, word
    assert "never records what you type" in text and "never reads your chats, email or files" in text
    assert body["package"] is None  # no installer zip yet
    assert body["limits"]["alias"] == 64 and body["limits"]["notes"] == 2000

    data = put_zip(c)
    pkg = anon.get("/api/setup/info", params={"code": code["code"]}).json()["package"]
    assert pkg == {
        "version": "0.2.4",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
        "filename": "Orbit-Agent-Installer-0.2.4.zip",
        "release": None,  # copied the old way (no signed release): Orbit Setup refuses it (test_agent_releases.py)
    }

    # A room code offers that room only, preselected.
    r3 = room_id(c, "HO", "R3")
    one = anon.get("/api/setup/info", params={"code": make_code(c, room_id=r3)["code"]}).json()
    assert [[r["id"] for r in b["rooms"]] for b in one["branches"]] == [[r3]]
    assert one["defaults"] == {"branch_id": ho, "room_id": r3}
    # No branch: every room the creator manages (the admin: all branches, head office first).
    every = anon.get("/api/setup/info", params={"code": make_code(c)["code"]}).json()
    assert every["branches"][0]["code"] == "HO" and len(every["branches"]) == 4


def test_info_follows_the_creators_scope(c: TestClient) -> None:
    br1 = branch_id(c, "BR1")
    staff = staff_client(
        c,
        "br1it",
        ["devices.view", "devices.install"],
        {"all": False, "branch_ids": [], "room_ids": [room_id(c, "BR1", "R2")]},
    )
    code = staff.post("/api/install-codes", json={"label": "stores"}).json()["code"]
    body = new_client(c).get("/api/setup/info", params={"code": code}).json()
    assert [(b["id"], [r["code"] for r in b["rooms"]]) for b in body["branches"]] == [(br1, ["R2"])]
    assert body["defaults"] == {"branch_id": br1, "room_id": room_id(c, "BR1", "R2")}


def test_code_errors(c: TestClient) -> None:
    anon = new_client(c)

    def err(code: str, **params: Any) -> tuple[int, str]:
        r = anon.get("/api/setup/info", params={"code": code, **params})
        return r.status_code, r.json().get("code", "")

    assert err("ZZZ-ZZZ-ZZ") == (403, "code_unknown")
    assert err("not a code") == (403, "code_unknown")
    assert err("") == (403, "code_required")  # no code at all (the switch is on)
    assert anon.get("/api/setup/info").json()["code"] == "code_required"

    expired = make_code(c)
    set_code(c, expired["id"], expires_at=utcnow() - timedelta(seconds=1))
    assert err(expired["code"]) == (403, "code_expired")

    used = make_code(c, max_uses=1)
    set_code(c, used["id"], uses=1)
    assert err(used["code"]) == (403, "code_used_up")

    revoked = make_code(c)
    assert c.post(f"/api/install-codes/{revoked['id']}/revoke").status_code == 200
    assert err(revoked["code"]) == (403, "code_revoked")

    # The code stops working when its maker loses the right to install Orbit.
    staff = staff_client(c, "maker", ["devices.view", "devices.install"], ALL)
    theirs = staff.post("/api/install-codes", json={"label": "x"}).json()["code"]
    assert anon.get("/api/setup/info", params={"code": theirs}).status_code == 200
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        u = db.scalar(select(User).where(User.username == "maker"))
        assert u is not None
        u.permissions = ["devices.view", "devices.manage"]
        db.commit()
    r = anon.get("/api/setup/info", params={"code": theirs})
    assert r.status_code == 403 and r.json()["code"] == "code_revoked"
    assert "can't add PCs" in r.json()["detail"]


def guessing_events(c: TestClient) -> list[Event]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(Event).where(Event.kind == st.GUESSING_EVENT)))


def test_wrong_codes_are_rate_limited_for_all_pcs_together(c: TestClient) -> None:
    anon = new_client(c)
    good = make_code(c)["code"]
    # The same wrong code again and again: limited on its own, without using up the budget for everyone.
    for _ in range(st.WRONG_SAME[0]):
        assert anon.get("/api/setup/info", params={"code": "AAA-AAA-AA"}).status_code == 403
    r = anon.get("/api/setup/info", params={"code": "AAA-AAA-AA"})
    assert r.status_code == 429 and r.json()["code"] == "too_many_requests" and r.headers["retry-after"]
    assert anon.get("/api/setup/info", params={"code": good}).status_code == 200
    assert guessing_events(c) == []
    # Many different wrong codes: then wrong codes wait ...
    budget = st.WRONG_GLOBAL[0] - st.WRONG_SAME[0]
    for i in range(budget):
        assert anon.get("/api/setup/info", params={"code": f"BBB-BBB-{i:02d}"[:10]}).status_code == 403
    r = anon.get("/api/setup/info", params={"code": "CCC-CCC-CC"})
    assert r.status_code == 429 and r.headers["retry-after"]
    # ... but nobody can lock the office out: valid codes keep working (B8).
    assert anon.get("/api/setup/info", params={"code": good}).status_code == 200
    assert enroll(anon, enroll_body(good, room_id(c, "HO", "R1"), branch_id(c, "HO"))).status_code == 200
    # One warning event for the Overview, and no second one within the hour.
    [ev] = guessing_events(c)
    assert ev.severity == "warning" and "wrong install codes" in ev.title and "valid codes still work" in ev.title
    c.app.state.setup_limiter = st.SetupLimiter()  # type: ignore[attr-defined]  # a new 10-minute window
    for i in range(st.WRONG_GLOBAL[0]):
        assert anon.get("/api/setup/info", params={"code": f"DDD-DDD-{i:02d}"[:10]}).status_code == 403
    assert len(guessing_events(c)) == 1
    # The per-minute cap for every Orbit Setup call stays, valid codes included.
    lim = st.limiter_for(c.app.state)
    for _ in range(st.ALL_CALLS[0]):
        lim.hit("setup:all", *st.ALL_CALLS)
    assert anon.get("/api/setup/info", params={"code": good}).status_code == 429


# ---- package --------------------------------------------------------------------------------------------------------


def test_package_download_with_a_code(c: TestClient, s_settings: Settings) -> None:
    anon = new_client(c)
    code = make_code(c, max_uses=1)
    r = anon.get("/api/setup/package", params={"code": code["code"]})
    assert r.status_code == 404 and r.json()["code"] == "no_installer"
    data = put_zip(c)
    r = anon.get("/api/setup/package", params={"code": code["code"], "device_key": "KEY-1"})
    assert r.status_code == 200 and r.content == data
    assert r.headers["content-type"] == "application/zip"
    assert 'filename="Orbit-Agent-Installer-0.2.4.zip"' in r.headers["content-disposition"]
    row = [a for a in audit_rows(c, "agent.installer_download") if a.detail.get("via") == "setup"][-1]
    assert row.username == f"Orbit Setup (code …{code['hint']})" and row.user_id is None
    assert row.detail["code_id"] == code["id"] and row.detail["device_key"] == "KEY-1"
    # At most max_uses times 3 downloads per code, counted in the database (shown on the Install codes page) ...
    for _ in range(2):
        assert anon.get("/api/setup/package", params={"code": code["code"]}).status_code == 200
    r = anon.get("/api/setup/package", params={"code": code["code"]})
    assert r.status_code == 429 and r.json()["code"] == "too_many_requests"
    item = next(i for i in c.get("/api/install-codes").json()["items"] if i["id"] == code["id"])
    assert item["downloads"] == 3
    # ... so a restart (a deploy) doesn't reset it.
    with TestClient(create_app(s_settings), base_url="http://testserver") as restarted:
        r = restarted.get("/api/setup/package", params={"code": code["code"]})
        assert r.status_code == 429 and r.json()["code"] == "too_many_requests"
    bad = anon.get("/api/setup/package", params={"code": "ZZZ-ZZZ-ZZ"})
    assert bad.status_code == 403 and bad.json()["code"] == "code_unknown"


def test_a_used_up_code_never_downloads_again(c: TestClient) -> None:
    """B6: a device_key that once enrolled with a code (staff see it, some are guessable) no longer opens the
    installer package of a used-up code. Only the PC itself (its identity) may send its details again."""
    anon = new_client(c)
    put_zip(c)
    ho, r1 = branch_id(c, "HO"), room_id(c, "HO", "R1")
    code = make_code(c, max_uses=1)
    assert enroll(anon, enroll_body(code["code"], r1, ho, device_key="KEY-USED-1")).status_code == 200
    for path in ("/api/setup/info", "/api/setup/package"):
        r = anon.get(path, params={"code": code["code"], "device_key": "KEY-USED-1"})
        assert r.status_code == 403 and r.json()["code"] == "code_used_up", path
    again = enroll(anon, enroll_body(code["code"], r1, ho, device_key="KEY-USED-1", alias="Again"))
    assert again.status_code == 200 and again.json()["counted"] is False
    other = enroll(anon, enroll_body(code["code"], r1, ho, device_key="KEY-USED-1"), ident(0x77))
    assert other.status_code == 403 and other.json()["code"] == "code_used_up"  # its key alone is not enough
    expired = make_code(c)
    assert enroll(anon, enroll_body(expired["code"], r1, ho, device_key="KEY-EXP-1")).status_code == 200
    set_code(c, expired["id"], expires_at=utcnow() - timedelta(seconds=1))
    r = anon.get("/api/setup/package", params={"code": expired["code"], "device_key": "KEY-EXP-1"})
    assert r.status_code == 403 and r.json()["code"] == "code_expired"


# ---- enroll ---------------------------------------------------------------------------------------------------------


def test_enroll_for_a_pc_orbit_has_not_seen_yet(c: TestClient) -> None:
    anon = new_client(c)
    ho, r1 = branch_id(c, "HO"), room_id(c, "HO", "R1")
    code = make_code(c, branch_id=ho, max_uses=2)
    r = enroll(anon, enroll_body(code["code"], r1, ho))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "waiting" and body["device_id"] is None and body["counted"] is True
    assert body["uses_left"] == 1 and "Pending" in body["message"]
    assert uses(c, code["id"]) == 1
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        e = db.scalar(select(Enrollment).where(Enrollment.device_key == "SETUP-KEY-0001"))
        assert e is not None
        assert (e.alias, e.room_id, e.branch_id, e.source) == ("Front desk", r1, ho, "setup")
        assert (e.assigned_user, e.department, e.asset_tag) == ("Neha Verma", "Front office", "HO-AST-0999")
        assert e.notes == "Near the entrance\nSecond line"
        assert (e.consent_by, e.consent_version) == ("Neha Verma", st.CONSENT_VERSION) and e.consent_at is not None
        assert e.install_code_id == code["id"] and e.device_id is None and e.hostname == "DESKTOP-NEW01"
        assert e.identity_hash == digest(0xA1)  # only the hash of the PC's identity is kept
    [row] = audit_rows(c, "setup.enroll")
    assert row.username == f"Orbit Setup (code …{code['hint']})"
    assert row.detail["room"] == "Head Office → Accounts" and row.detail["counted"] is True
    assert row.target_type == "enrollment"
    assert "a1" * 32 not in str(row.detail)

    # Setup again on the same PC: the enrollment changes, the code isn't used again.
    again = enroll(anon, enroll_body(code["code"], room_id(c, "HO", "R2"), ho, alias="Desk 2"))
    assert again.status_code == 200 and again.json()["counted"] is False and again.json()["uses_left"] == 1
    assert uses(c, code["id"]) == 1
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(Enrollment).where(Enrollment.device_key == "SETUP-KEY-0001")).all()
        assert len(rows) == 1 and rows[0].alias == "Desk 2" and rows[0].room_id == room_id(c, "HO", "R2")

    # Someone else with a valid code and this PC's key (B2): refused, nothing changes, no use counted, audited.
    hijack = enroll(anon, enroll_body(code["code"], r1, ho, alias="Taken"), ident(0x66))
    assert hijack.status_code == 403 and hijack.json()["code"] == "agent_identity_mismatch"
    assert "super admin can reset" in hijack.json()["detail"]
    [refused] = audit_rows(c, "setup.enroll_refused")
    assert refused.detail["reason"] == "agent_identity_mismatch" and refused.detail["device_key"] == "SETUP-KEY-0001"
    assert refused.target_type == "enrollment"
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        e = db.scalar(select(Enrollment).where(Enrollment.device_key == "SETUP-KEY-0001"))
        assert e is not None and e.alias == "Desk 2" and e.identity_hash == digest(0xA1)
    assert uses(c, code["id"]) == 1

    # Another PC uses the last one; then the code is used up for new PCs, but this PC may send its details again.
    other = enroll(anon, enroll_body(code["code"], r1, ho, device_key="SETUP-KEY-0002"), ident(2))
    assert other.status_code == 200 and other.json()["uses_left"] == 0
    third = enroll(anon, enroll_body(code["code"], r1, ho, device_key="SETUP-KEY-0003"), ident(3))
    assert third.status_code == 403 and third.json()["code"] == "code_used_up"
    # The setup information and the package need a code with uses left, even for a PC that enrolled with it (B6).
    info = anon.get("/api/setup/info", params={"code": code["code"], "device_key": "SETUP-KEY-0002"})
    assert info.status_code == 403 and info.json()["code"] == "code_used_up"
    assert anon.get("/api/setup/info", params={"code": code["code"]}).json()["code"] == "code_used_up"
    rerun = enroll(anon, enroll_body(code["code"], r1, ho, device_key="SETUP-KEY-0002"), ident(2))
    assert rerun.status_code == 200 and rerun.json()["counted"] is False
    # Its key with another identity: the used-up code doesn't let it through.
    stranger = enroll(anon, enroll_body(code["code"], r1, ho, device_key="SETUP-KEY-0002"), ident(9))
    assert stranger.status_code == 403 and stranger.json()["code"] == "code_used_up"


def test_enroll_needs_the_pcs_identity(c: TestClient) -> None:
    """Orbit Setup 0.2.5 and older send no identity: 426 with a plain message (Orbit is installed, details not
    sent). A broken header: 401. Neither counts a use."""
    anon = new_client(c)
    ho, r1 = branch_id(c, "HO"), room_id(c, "HO", "R1")
    code = make_code(c, branch_id=ho)
    r = anon.post("/api/setup/enroll", json=enroll_body(code["code"], r1, ho))
    assert r.status_code == 426 and r.json()["code"] == "setup_outdated"
    assert "newest Orbit Setup" in r.json()["detail"] and "Pending" in r.json()["detail"]
    for bad in ("Orbit-Agent xyz", "Bearer " + "a1" * 32, "Orbit-Agent " + "a1" * 10):
        r = anon.post("/api/setup/enroll", json=enroll_body(code["code"], r1, ho), headers={"Authorization": bad})
        assert r.status_code == 401 and r.json()["code"] == "agent_auth_required", bad
    assert uses(c, code["id"]) == 0


def test_enroll_refusals(c: TestClient) -> None:
    anon = new_client(c)
    ho, br1 = branch_id(c, "HO"), branch_id(c, "BR1")
    r1 = room_id(c, "HO", "R1")
    code = make_code(c, branch_id=ho)["code"]

    def post(**over: Any) -> tuple[int, str]:
        r = enroll(anon, enroll_body(code, r1, ho, **over))
        return r.status_code, r.json().get("code", "")

    assert post(consent=consent(accepted=False)) == (422, "consent_required")
    assert post(consent=consent(version="2020-01-01")) == (422, "consent_required")
    assert post(consent=consent(name="  ")) == (422, "validation_error")
    assert post(room_id=room_id(c, "BR1", "R1"), branch_id=br1) == (422, "invalid_room")  # not offered by the code
    assert post(branch_id=br1) == (422, "invalid_room")  # the room isn't in that branch
    assert post(room_id=999999) == (422, "invalid_room")
    assert post(alias="x" * 65) == (422, "validation_error")
    assert post(alias="   ") == (422, "validation_error")
    assert post(alias="bad\x07name") == (422, "validation_error")
    assert post(asset_tag="t" * 65) == (422, "validation_error")
    assert post(department="d" * 81) == (422, "validation_error")
    assert post(assigned_user="u" * 121) == (422, "validation_error")
    assert post(notes="n" * 2001) == (422, "validation_error")
    assert post(notes="tab\tand\nnew line") == (200, "")  # line breaks are fine in notes
    wrong = enroll(anon, enroll_body("ZZZ-ZZZ-ZZ", r1, ho))
    assert (wrong.status_code, wrong.json()["code"]) == (403, "code_unknown")
    body = enroll_body(code, r1, ho)
    del body["consent"]
    assert enroll(anon, body).status_code == 422
    # Refusals never count a use.
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalar(select(InstallCode).where(InstallCode.code_hash == st.hash_code(code.replace("-", ""))))
        assert row is not None and row.uses == 1


def test_enroll_applies_at_once_to_a_pending_pc(c: TestClient) -> None:
    anon = new_client(c)
    pc = device(c, "HO-R3-PC16")  # pending, no enrollment, no update identity yet
    before = identity_of(c, pc.id)
    assert before is None or before.secret_hash is None
    ho, r2 = branch_id(c, "HO"), room_id(c, "HO", "R2")
    code = make_code(c)
    r = enroll(anon, enroll_body(code["code"], r2, ho, device_key=pc.device_key))
    assert r.status_code == 200 and r.json()["state"] == "pending" and r.json()["device_id"] == pc.id
    # The device had no identity: it gets the one Orbit Setup sent (the install code vouches for it), so nobody can
    # take it in the minutes before the updater's first check (B1).
    row = identity_of(c, pc.id)
    assert row is not None and row.secret_hash == digest(0xA1)
    d = c.get(f"/api/devices/{pc.id}").json()
    assert (d["alias"], d["assigned_user"], d["department"], d["asset_tag"]) == (
        "Front desk",
        "Neha Verma",
        "Front office",
        "HO-AST-0999",
    )
    assert d["consent"]["by"] == "Neha Verma" and d["consent"]["version"] == st.CONSENT_VERSION
    assert d["state"] == "pending" and d["room_id"] is None  # nothing is approved automatically
    assert d["enrollment"]["source"] == "setup" and d["enrollment"]["room_name"] == "Sales"
    assert d["enrollment"]["branch_name"] == "Head Office"
    item = next(x for x in c.get("/api/devices/pending").json()["items"] if x["id"] == pc.id)
    assert item["suggested_room_id"] == r2 and item["placement_note"] == "Requested in Orbit Setup: Head Office → Sales"
    [audited] = [a for a in audit_rows(c, "setup.enroll") if a.target_id == pc.id]
    assert audited.target_type == "device" and audited.detail["state"] == "pending"

    # Another identity with a valid code: refused and audited; the device keeps what it has; the Agent updates page
    # shows the mismatch like the updater's.
    r = enroll(
        anon,
        enroll_body(code["code"], room_id(c, "BR1", "R1"), branch_id(c, "BR1"), device_key=pc.device_key, alias="X"),
        ident(0x66),
    )
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_mismatch"
    [refused] = [a for a in audit_rows(c, "setup.enroll_refused") if a.target_id == pc.id]
    assert refused.target_type == "device" and refused.username == f"Orbit Setup (code …{code['hint']})"
    d = c.get(f"/api/devices/{pc.id}").json()
    assert d["alias"] == "Front desk" and d["enrollment"]["room_name"] == "Sales"
    row = identity_of(c, pc.id)
    assert row is not None and row.secret_hash == digest(0xA1) and row.identity_mismatch_at is not None
    # The PC itself may use "Change details" at once: its identity is known now.
    r = new_client(c).get("/api/agent/details", params={"device_key": pc.device_key}, headers=AGENT)
    assert r.status_code == 200 and r.json()["alias"] == "Front desk"


def test_branch_staff_approve_the_pcs_that_asked_for_their_rooms(c: TestClient) -> None:
    """A pending PC has no room yet: branch staff see and approve it once Orbit Setup asked for one of their rooms."""
    pc = device(c, "HO-R3-PC16")  # pending, no enrollment
    br1, br1_r2 = branch_id(c, "BR1"), room_id(c, "BR1", "R2")
    rights = ["devices.view", "devices.manage", "devices.install"]
    staff = staff_client(c, "br1it", rights, {"all": False, "branch_ids": [br1], "room_ids": []})
    other = staff_client(c, "br2it", rights, {"all": False, "branch_ids": [branch_id(c, "BR2")], "room_ids": []})

    def pending(client: TestClient) -> set[int]:
        return {x["id"] for x in client.get("/api/devices/pending").json()["items"]}

    before = pending(staff)
    assert pc.id not in before and staff.get(f"/api/devices/{pc.id}").status_code == 404
    code = staff.post("/api/install-codes", json={"label": "BR1 PCs"}).json()["code"]
    r = enroll(new_client(c), enroll_body(code, br1_r2, br1, device_key=pc.device_key))
    assert r.status_code == 200 and r.json()["state"] == "pending", r.text

    assert pending(staff) == before | {pc.id}  # this PC only, not every PC waiting without a room
    assert staff.get(f"/api/devices/{pc.id}").status_code == 200
    assert pc.id not in pending(other) and other.get(f"/api/devices/{pc.id}").status_code == 404
    no = other.post("/api/devices/approve-bulk", json={"ids": [pc.id], "use_requested_room": True}).json()
    assert no["approved"] == 0 and no["skipped"] == [{"id": pc.id, "reason": "not_found"}]
    ok = staff.post("/api/devices/approve-bulk", json={"ids": [pc.id], "use_requested_room": True})
    assert ok.status_code == 200 and ok.json()["approved"] == 1, ok.text
    d = device(c, "HO-R3-PC16")
    assert (d.state, d.room_id) == ("approved", br1_r2)


def test_enroll_on_an_approved_pc_keeps_its_details_and_room(c: TestClient) -> None:
    anon = new_client(c)
    pc = device(c, "HO-R1-PC07")
    assert c.patch(f"/api/devices/{pc.id}", json={"alias": "Accounts 7"}).status_code == 200
    updater_claims(c, pc.device_key, AGENT)  # the PC's updater has checked in
    code = make_code(c)
    body = enroll_body(code["code"], room_id(c, "HO", "R3"), branch_id(c, "HO"), device_key=pc.device_key)
    r = enroll(anon, body)
    assert r.status_code == 200 and r.json()["state"] == "approved"
    d = c.get(f"/api/devices/{pc.id}").json()
    assert d["alias"] == "Accounts 7"  # already set: kept
    assert d["assigned_user"] == "Neha Verma" and d["asset_tag"] == "HO-AST-0999"  # were empty: filled
    assert d["room_id"] == pc.room_id  # never moved by Setup
    assert d["consent"]["by"] == "Neha Verma"
    # B2: with a valid code and the device_key alone, nobody can replace the consent (it turns "prompt" into
    # "notify" for remote sessions).
    fake = {**body, "consent": consent(name="Someone Else")}
    r = enroll(anon, fake, ident(0x66))
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_mismatch"
    assert c.get(f"/api/devices/{pc.id}").json()["consent"]["by"] == "Neha Verma"


def test_staff_cannot_take_another_branchs_pending_pc(c: TestClient) -> None:
    """The review's experiment (B2): Branch 1 staff used their own code to move a Head Office pending PC into
    Branch 1. Now the PC's identity decides: an enroll from elsewhere is refused; the PC stays out of their scope."""
    pc = device(c, "HO-R3-PC16")
    ho, r2 = branch_id(c, "HO"), room_id(c, "HO", "R2")
    assert enroll(new_client(c), enroll_body(make_code(c)["code"], r2, ho, device_key=pc.device_key)).status_code == 200
    br1 = branch_id(c, "BR1")
    rights = ["devices.view", "devices.manage", "devices.install"]
    staff = staff_client(c, "br1it", rights, {"all": False, "branch_ids": [br1], "room_ids": []})
    theirs = staff.post("/api/install-codes", json={"label": "BR1 PCs"}).json()["code"]
    r = enroll(new_client(c), enroll_body(theirs, room_id(c, "BR1", "R1"), br1, device_key=pc.device_key), ident(0x42))
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_mismatch"
    assert pc.id not in {x["id"] for x in staff.get("/api/devices/pending").json()["items"]}
    no = staff.post("/api/devices/approve-bulk", json={"ids": [pc.id], "use_requested_room": True}).json()
    assert no["approved"] == 0


def add_legacy_enrollment(c: TestClient, hostname: str, room: int, **values: Any) -> None:
    """An enrollment Orbit Setup 0.2.5 sent before this change: no identity hash (the migration leaves it NULL)."""
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        r = db.get(Room, room)
        assert d is not None and r is not None
        now = utcnow()
        db.add(
            Enrollment(
                device_key=d.device_key,
                hostname=d.hostname,
                alias=values.pop("alias", f"{hostname} alias"),
                branch_id=r.branch_id,
                room_id=r.id,
                consent_at=now - timedelta(minutes=5),
                consent_by="Asha",
                consent_version=st.CONSENT_VERSION,
                source="setup",
                created_at=now,
                updated_at=now,
                **values,
            )
        )
        db.commit()


def test_legacy_enrollments_keep_working(c: TestClient) -> None:
    """Enrollments that exist when this change is deployed (Orbit Setup 0.2.5: no identity) still reach the device on
    the Pending page and on approval as before (details, consent, requested room). A new enroll for the same PC must
    carry the identity, and once the PC's updater has claimed one, later enrolls must match it."""
    a, b = device(c, "LAPTOP-SALES04"), device(c, "HO-R3-PC16")
    br1_r1, ho_r2 = room_id(c, "BR1", "R1"), room_id(c, "HO", "R2")
    add_legacy_enrollment(c, "LAPTOP-SALES04", br1_r1, alias="Billing laptop")
    add_legacy_enrollment(c, "HO-R3-PC16", ho_r2, alias="Sales 16")

    # As today: the Pending page suggests the room, approval copies the details and the consent.
    item = next(x for x in c.get("/api/devices/pending").json()["items"] if x["id"] == a.id)
    assert (
        item["suggested_room_id"] == br1_r1 and item["placement_note"] == "Requested in Orbit Setup: Branch 1 → Billing"
    )
    r = c.post(f"/api/devices/{a.id}/approve", json={})
    assert r.status_code == 200, r.text
    assert r.json()["room_id"] == br1_r1 and r.json()["alias"] == "Billing laptop"
    assert r.json()["consent"]["by"] == "Asha"
    assert identity_of(c, a.id) is None or identity_of(c, a.id).secret_hash is None  # type: ignore[union-attr]

    # A new enroll for the other PC: without an identity it is refused (Orbit Setup 0.2.5) ...
    anon = new_client(c)
    code = make_code(c)["code"]
    body = enroll_body(code, ho_r2, branch_id(c, "HO"), device_key=b.device_key, alias="Sales 16 new")
    assert anon.post("/api/setup/enroll", json=body).status_code == 426
    # ... once the PC's updater has claimed its identity, only that identity may enroll ...
    updater_claims(c, b.device_key, ident(0x31))
    r = enroll(anon, body, ident(0x32))
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_mismatch"
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        e = db.scalar(select(Enrollment).where(Enrollment.device_key == b.device_key))
        assert e is not None and e.alias == "Sales 16" and e.identity_hash is None  # untouched
    r = enroll(anon, body, ident(0x31))
    assert r.status_code == 200 and r.json()["state"] == "pending", r.text
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        e = db.scalar(select(Enrollment).where(Enrollment.device_key == b.device_key))
        assert e is not None and e.identity_hash == digest(0x31) and e.alias == "Sales 16 new"
    assert c.get(f"/api/devices/{b.id}").json()["alias"] == "Sales 16 new"


# ---- Orbit Setup.exe and the public page ----------------------------------------------------------------------------


def test_setup_exe_download(c: TestClient) -> None:
    anon = new_client(c)
    info = anon.get("/api/setup/download-info").json()
    assert info == {
        "available": False,
        "filename": "Orbit Setup.exe",
        "version": None,
        "size_bytes": None,
        "sha256": None,
        "built_at": None,
    }
    r = anon.get("/api/setup/Orbit-Setup.exe")
    assert r.status_code == 404 and r.headers["content-type"].startswith("text/plain")
    assert "not on this Orbit server" in r.text and str(folder(c)) not in r.text

    (folder(c) / "Orbit-Setup-1.0.0.exe").write_bytes(b"MZ-old" * 10)
    newest = b"MZ-new" * 20
    (folder(c) / "Orbit-Setup-1.2.0.exe").write_bytes(newest)
    (folder(c) / "Orbit-Setup.exe").write_bytes(b"MZ-unversioned")
    (folder(c) / "Orbit-Setup-9.9.9.txt").write_bytes(b"not an exe")
    info = anon.get("/api/setup/download-info").json()
    assert info["available"] is True and info["version"] == "1.2.0" and info["size_bytes"] == len(newest)
    assert info["sha256"] == hashlib.sha256(newest).hexdigest() and info["built_at"].endswith("Z")
    r = anon.get("/api/setup/Orbit-Setup.exe")
    assert r.status_code == 200 and r.content == newest
    assert r.headers["content-type"] == "application/octet-stream"
    assert "Orbit%20Setup.exe" in r.headers["content-disposition"]
