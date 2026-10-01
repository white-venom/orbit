"""Orbit Setup's own API (Phase 2b, no session): info, the installer package and enroll with an install code; every
error code, the consent, the branch / room limits, lengths, uses and rate limits; the public Orbit Setup.exe."""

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
from app.models import AuditLog, Device, Enrollment, InstallCode, User
from app.timeutil import utcnow

ALL = {"all": True, "branch_ids": [], "room_ids": []}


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


# ---- info ------------------------------------------------------------------------------------------------------------


def test_info_lists_what_the_code_offers(c: TestClient) -> None:
    anon = new_client(c)
    ho = branch_id(c, "HO")
    code = make_code(c, branch_id=ho)
    r = anon.get("/api/setup/info", params={"code": code["code"].lower()})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"orbit", "code", "branches", "defaults", "consent", "package", "limits"}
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
    assert anon.get("/api/setup/info").status_code == 422  # no code at all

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


def test_wrong_codes_are_rate_limited_for_all_pcs_together(c: TestClient) -> None:
    anon = new_client(c)
    good = make_code(c)["code"]
    # The same wrong code again and again: limited on its own, without using up the budget for everyone.
    for _ in range(st.WRONG_SAME[0]):
        assert anon.get("/api/setup/info", params={"code": "AAA-AAA-AA"}).status_code == 403
    r = anon.get("/api/setup/info", params={"code": "AAA-AAA-AA"})
    assert r.status_code == 429 and r.json()["code"] == "too_many_requests" and r.headers["retry-after"]
    assert anon.get("/api/setup/info", params={"code": good}).status_code == 200
    # Many different wrong codes: then every code check waits, even a right one (so guessing gets nowhere).
    budget = st.WRONG_GLOBAL[0] - st.WRONG_SAME[0]
    for i in range(budget):
        assert anon.get("/api/setup/info", params={"code": f"BBB-BBB-{i:02d}"[:10]}).status_code == 403
    assert anon.get("/api/setup/info", params={"code": good}).status_code == 429
    assert anon.post("/api/setup/enroll", json={**enroll_body(good, 1, 1)}).status_code == 429


# ---- package --------------------------------------------------------------------------------------------------------


def test_package_download_with_a_code(c: TestClient) -> None:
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
    # At most max_uses times 3 downloads per code.
    for _ in range(2):
        assert anon.get("/api/setup/package", params={"code": code["code"]}).status_code == 200
    r = anon.get("/api/setup/package", params={"code": code["code"]})
    assert r.status_code == 429 and r.json()["code"] == "too_many_requests"
    bad = anon.get("/api/setup/package", params={"code": "ZZZ-ZZZ-ZZ"})
    assert bad.status_code == 403 and bad.json()["code"] == "code_unknown"


# ---- enroll ---------------------------------------------------------------------------------------------------------


def test_enroll_for_a_pc_orbit_has_not_seen_yet(c: TestClient) -> None:
    anon = new_client(c)
    ho, r1 = branch_id(c, "HO"), room_id(c, "HO", "R1")
    code = make_code(c, branch_id=ho, max_uses=2)
    r = anon.post("/api/setup/enroll", json=enroll_body(code["code"], r1, ho))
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
    [row] = audit_rows(c, "setup.enroll")
    assert row.username == f"Orbit Setup (code …{code['hint']})"
    assert row.detail["room"] == "Head Office → Accounts" and row.detail["counted"] is True
    assert row.target_type == "enrollment"

    # Setup again on the same PC: the enrollment changes, the code isn't used again.
    again = anon.post("/api/setup/enroll", json=enroll_body(code["code"], room_id(c, "HO", "R2"), ho, alias="Desk 2"))
    assert again.status_code == 200 and again.json()["counted"] is False and again.json()["uses_left"] == 1
    assert uses(c, code["id"]) == 1
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(Enrollment).where(Enrollment.device_key == "SETUP-KEY-0001")).all()
        assert len(rows) == 1 and rows[0].alias == "Desk 2" and rows[0].room_id == room_id(c, "HO", "R2")

    # Another PC uses the last one; then the code is used up for new PCs, but this PC may run Setup again.
    other = anon.post("/api/setup/enroll", json=enroll_body(code["code"], r1, ho, device_key="SETUP-KEY-0002"))
    assert other.status_code == 200 and other.json()["uses_left"] == 0
    third = anon.post("/api/setup/enroll", json=enroll_body(code["code"], r1, ho, device_key="SETUP-KEY-0003"))
    assert third.status_code == 403 and third.json()["code"] == "code_used_up"
    info = anon.get("/api/setup/info", params={"code": code["code"], "device_key": "SETUP-KEY-0002"})
    assert info.status_code == 200
    assert anon.get("/api/setup/info", params={"code": code["code"]}).json()["code"] == "code_used_up"
    rerun = anon.post("/api/setup/enroll", json=enroll_body(code["code"], r1, ho, device_key="SETUP-KEY-0002"))
    assert rerun.status_code == 200 and rerun.json()["counted"] is False


def test_enroll_refusals(c: TestClient) -> None:
    anon = new_client(c)
    ho, br1 = branch_id(c, "HO"), branch_id(c, "BR1")
    r1 = room_id(c, "HO", "R1")
    code = make_code(c, branch_id=ho)["code"]

    def post(**over: Any) -> tuple[int, str]:
        r = anon.post("/api/setup/enroll", json=enroll_body(code, r1, ho, **over))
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
    wrong = anon.post("/api/setup/enroll", json=enroll_body("ZZZ-ZZZ-ZZ", r1, ho))
    assert (wrong.status_code, wrong.json()["code"]) == (403, "code_unknown")
    body = enroll_body(code, r1, ho)
    del body["consent"]
    assert anon.post("/api/setup/enroll", json=body).status_code == 422
    # Refusals never count a use.
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalar(select(InstallCode).where(InstallCode.code_hash == st.hash_code(code.replace("-", ""))))
        assert row is not None and row.uses == 1


def test_enroll_applies_at_once_to_a_pending_pc(c: TestClient) -> None:
    anon = new_client(c)
    pc = device(c, "HO-R3-PC16")  # pending, no enrollment
    ho, r2 = branch_id(c, "HO"), room_id(c, "HO", "R2")
    code = make_code(c)
    r = anon.post("/api/setup/enroll", json=enroll_body(code["code"], r2, ho, device_key=pc.device_key))
    assert r.status_code == 200 and r.json()["state"] == "pending" and r.json()["device_id"] == pc.id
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
    [row] = [a for a in audit_rows(c, "setup.enroll") if a.target_id == pc.id]
    assert row.target_type == "device" and row.detail["state"] == "pending"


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
    r = new_client(c).post("/api/setup/enroll", json=enroll_body(code, br1_r2, br1, device_key=pc.device_key))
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
    code = make_code(c)
    r = anon.post(
        "/api/setup/enroll",
        json=enroll_body(code["code"], room_id(c, "HO", "R3"), branch_id(c, "HO"), device_key=pc.device_key),
    )
    assert r.status_code == 200 and r.json()["state"] == "approved"
    d = c.get(f"/api/devices/{pc.id}").json()
    assert d["alias"] == "Accounts 7"  # already set: kept
    assert d["assigned_user"] == "Neha Verma" and d["asset_tag"] == "HO-AST-0999"  # were empty: filled
    assert d["room_id"] == pc.room_id  # never moved by Setup
    assert d["consent"]["by"] == "Neha Verma"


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
