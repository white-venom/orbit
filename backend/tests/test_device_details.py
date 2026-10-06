"""Device details from Orbit Setup (Phase 2b): the Zabbix sync applies an enrollment to a pending device once, approval
copies it and preselects the requested room, the dashboard edits the details (PATCH + search), the PC's own "Change
details" (tray icon, agent auth), and the consent rule for remote sessions.
Security review 2026-10-01 (B1): an enrollment reaches the device only with the device's identity (or claims it), the
tray's /agent/details never claims an identity, and a room chosen on an approved PC is a request, not a move."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import branch_id, db_url_for, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_identity_conflict import World
from test_remote import step_up, use_mesh

from app import setup as st
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import Base, make_engine, make_sessionmaker
from app.models import (
    AgentUpdateStatus,
    AppSetting,
    AuditLog,
    Branch,
    Device,
    Enrollment,
    Event,
    InstallCode,
    Room,
    User,
)
from app.timeutil import utcnow

AGENT = {"Authorization": "Orbit-Agent " + "a1" * 32}
OTHER_AGENT = {"Authorization": "Orbit-Agent " + "b2" * 32}
PC_ID = st.identity_hash("a1" * 32)  # what Orbit keeps of AGENT's identity
OTHER_ID = st.identity_hash("b2" * 32)


def updater_claims(c: TestClient, device_key: str, headers: dict[str, str] = AGENT) -> None:
    """The PC's updater checks in once: its identity is the device's from now on (trust on first use)."""
    anon = TestClient(c.app, base_url="http://testserver")
    r = anon.get("/api/agent/update-check", params={"device_key": device_key, "version": "0.2.4"}, headers=headers)
    assert r.status_code == 200, r.text


def device(c: TestClient, hostname: str) -> Device:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == hostname, Device.state != "retired"))
        assert d is not None, hostname
        db.expunge(d)
        return d


def add_enrollment(c: TestClient, hostname: str, room: int, **values: Any) -> None:
    """An enrollment Orbit Setup sent that the sync hasn't applied yet (device_id empty)."""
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
                consent_by=values.pop("consent_by", "Asha"),
                consent_version=st.CONSENT_VERSION,
                source="setup",
                created_at=now,
                updated_at=now,
                **values,
            )
        )
        db.commit()


def pending_item(c: TestClient, device_id: int) -> dict[str, Any]:
    return next(x for x in c.get("/api/devices/pending").json()["items"] if x["id"] == device_id)


# ---- the Zabbix sync ------------------------------------------------------------------------------------------------


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = make_engine(db_url_for(tmp_path, "setup-sync.db"))
    Base.metadata.create_all(engine)
    session = make_sessionmaker(engine)()
    yield session
    session.close()
    engine.dispose()


def _world_code(db: Session) -> tuple[InstallCode, Room]:
    b = Branch(name="Head Office", code="HO", is_head_office=True)
    db.add(b)
    db.flush()
    room = Room(branch_id=b.id, name="Accounts", code="R1")
    db.add(room)
    db.add(User(username="boss", role="super_admin", password_hash="x", permissions=[], scope={}))
    code = InstallCode(
        code_hash=st.hash_code("K7P4QXM2"),
        hint="M2",
        label="x",
        max_uses=5,
        uses=0,
        expires_at=utcnow() + timedelta(hours=1),
        created_by="boss",
    )
    db.add(code)
    db.commit()
    return code, room


def _enroll(db: Session, code: InstallCode, room: Room, key: str, alias: str, identity: str = PC_ID) -> st.EnrollResult:
    result = st.enroll(
        db,
        code,
        device_key=key,
        identity=identity,
        hostname="DESKTOP-ABC",
        room=room,
        details={"alias": alias, "assigned_user": "Asha", "department": "Accounts", "asset_tag": "A-1"},
        consent_name="Asha",
        now=utcnow(),
    )
    db.commit()
    return result


def _identity(db: Session, d: Device) -> str | None:
    db.expire_all()
    return st.device_identity(db, d)


def test_sync_applies_the_enrollment_once(db: Session) -> None:
    code, room = _world_code(db)
    assert _enroll(db, code, room, "KEY-PC-0001", "Accounts 1").state == "waiting"
    w = World()
    w.add("A", "DESKTOP-ABC")  # reports device key KEY-PC-0001
    w.sync(db)
    d = db.scalar(select(Device).where(Device.device_key == "KEY-PC-0001"))
    assert d is not None and d.state == "pending" and d.room_id is None  # never approved by itself
    assert (d.alias, d.assigned_user, d.department, d.asset_tag) == ("Accounts 1", "Asha", "Accounts", "A-1")
    assert d.consent_by == "Asha" and d.consent_version == st.CONSENT_VERSION and d.consent_at is not None
    assert st.requested_room(db, d) is not None
    # The new device takes the identity the enrollment came with: its updater must send the same one.
    assert _identity(db, d) == PC_ID

    # IT changes the name on the dashboard: the next sync keeps it (the enrollment was applied once).
    d.alias = "Renamed by IT"
    db.commit()
    w.sync(db)
    db.expire_all()
    assert db.scalar(select(Device.alias).where(Device.device_key == "KEY-PC-0001")) == "Renamed by IT"

    # A newer enrollment (Setup run again) is applied at once to the pending device.
    assert _enroll(db, code, room, "KEY-PC-0001", "Accounts 1 again").state == "pending"
    db.expire_all()
    assert db.scalar(select(Device.alias).where(Device.device_key == "KEY-PC-0001")) == "Accounts 1 again"

    # Setup again from another installation (a copied key): refused; the device keeps its details.
    with pytest.raises(st.IdentityMismatchError):
        _enroll(db, code, room, "KEY-PC-0001", "Hijacked", identity=OTHER_ID)
    db.rollback()
    assert db.scalar(select(Device.alias).where(Device.device_key == "KEY-PC-0001")) == "Accounts 1 again"


def test_an_early_approval_still_gets_the_details_when_the_inventory_arrives(db: Session) -> None:
    """Lab bug L9: the PC showed on Pending before its first inventory (placeholder key ZABBIX-<host>) and was approved
    at once; when the real key arrived the enrollment must still be applied (details it has none of + consent), and the
    device keeps the room it was approved into."""
    code, room = _world_code(db)
    assert _enroll(db, code, room, "KEY-PC-0005", "Early approved").state == "waiting"
    other = Room(branch_id=room.branch_id, name="Dealing", code="R9")
    db.add(other)
    db.commit()
    w = World()
    w.add("E", "DESKTOP-EEE", key="")  # no inventory yet
    w.sync(db)
    d = db.scalar(select(Device).where(Device.hostname == "DESKTOP-EEE"))
    assert d is not None and d.device_key.startswith("ZABBIX-") and d.alias is None
    from app.providers.demo import DemoProvider
    from app.views import FIRST_REPORT_NOTE, summaries

    [(_, _, s)] = summaries(db, DemoProvider(), [d])  # the Pending row says to wait for the first report
    assert s.placement_note == FIRST_REPORT_NOTE
    d.state, d.room_id = "approved", other.id  # an admin approves it right away
    db.commit()

    w.hosts["E"]["key"] = "KEY-PC-0005"  # the first inventory arrives
    w.sync(db)
    db.commit()
    db.expire_all()
    d = db.scalar(select(Device).where(Device.hostname == "DESKTOP-EEE"))
    assert d is not None and d.device_key == "KEY-PC-0005"
    assert d.alias == "Early approved" and d.consent_by == "Asha" and d.consent_at is not None
    assert d.room_id == other.id  # never moved by the enrollment
    assert _identity(db, d) == PC_ID  # the enrollment's identity is the device's now

    # A later admin edit is kept: the enrollment is applied once, not on every sync.
    d.alias = "Renamed by IT"
    db.commit()
    w.sync(db)
    db.commit()
    db.expire_all()
    assert db.scalar(select(Device.alias).where(Device.hostname == "DESKTOP-EEE")) == "Renamed by IT"


def test_sync_matches_the_installers_key_spelling(db: Session) -> None:
    code, room = _world_code(db)
    _enroll(db, code, room, "KEY PC/0002", "Spelled differently")
    w = World()
    w.add("B", "DESKTOP-XYZ", key="KEYPC0002")
    w.sync(db)
    d = db.scalar(select(Device).where(Device.device_key == "KEYPC0002"))
    assert d is not None and d.alias == "Spelled differently"


def test_sync_never_applies_an_enrollment_from_another_identity(db: Session) -> None:
    """The device's updater already has its identity; an enrollment sent with another one (someone with a code and
    the device_key) is never used: no details, no consent, no requested room; one warning event."""
    code, room = _world_code(db)
    w = World()
    w.add("C", "DESKTOP-CCC", key="KEY-PC-0003")
    w.sync(db)
    d = db.scalar(select(Device).where(Device.device_key == "KEY-PC-0003"))
    assert d is not None
    st.claim_identity(db, d, PC_ID)  # what the updater's first check does
    now = utcnow()
    db.add(
        Enrollment(
            device_key="KEY-PC-0003",
            install_code_id=code.id,
            hostname="DESKTOP-CCC",
            alias="Not mine",
            branch_id=room.branch_id,
            room_id=room.id,
            consent_at=now,
            consent_by="Mallory",
            consent_version=st.CONSENT_VERSION,
            source="setup",
            identity_hash=OTHER_ID,
            created_at=now,
            updated_at=now,
        )
    )
    db.commit()
    for _ in range(2):
        w.sync(db)
        db.commit()
    db.expire_all()
    assert d.alias is None and d.consent_by is None
    assert st.requested_room(db, d) is None and st.requested_rooms(db, [d]) == {}
    events = db.scalars(select(Event).where(Event.kind == st.IDENTITY_EVENT, Event.device_id == d.id)).all()
    assert len(events) == 1 and events[0].severity == "warning"
    assert _identity(db, d) == PC_ID  # unchanged


def test_sync_applies_a_legacy_enrollment(db: Session) -> None:
    """Sent by Orbit Setup 0.2.5 before identities existed (identity_hash NULL after the migration): applied as
    before, and it claims no identity (the updater's first check does)."""
    code, room = _world_code(db)
    now = utcnow()
    db.add(
        Enrollment(
            device_key="KEY-PC-0004",
            install_code_id=code.id,
            hostname="DESKTOP-DDD",
            alias="Old Setup",
            branch_id=room.branch_id,
            room_id=room.id,
            consent_at=now,
            consent_by="Asha",
            consent_version=st.CONSENT_VERSION,
            source="setup",
            created_at=now,
            updated_at=now,
        )
    )
    db.commit()
    w = World()
    w.add("D", "DESKTOP-DDD", key="KEY-PC-0004")
    w.sync(db)
    db.commit()
    d = db.scalar(select(Device).where(Device.device_key == "KEY-PC-0004"))
    assert d is not None and d.alias == "Old Setup" and d.consent_by == "Asha"
    assert st.requested_room(db, d) is not None
    assert _identity(db, d) is None
    # Not enough for branch staff to approve it (scope.asked_ids): no identity proved the requested room.
    assert st.requested_rooms(db, [d], verified_only=True) == {} and st.requested_rooms(db, [d]) != {}


# ---- approval --------------------------------------------------------------------------------------------------------


def test_approval_copies_the_enrollment_and_uses_the_requested_room(admin: TestClient) -> None:
    pc = device(admin, "LAPTOP-SALES04")
    target = room_id(admin, "BR1", "R1")
    add_enrollment(admin, "LAPTOP-SALES04", target, alias="Billing laptop", asset_tag="BR1-AST-7")
    item = pending_item(admin, pc.id)
    assert item["suggested_room_id"] == target
    assert item["placement_note"] == "Requested in Orbit Setup: Branch 1 → Billing"
    assert item["alias"] is None  # not applied yet (the sync or the approval does it)

    other = device(admin, "HO-R3-PC16")  # no enrollment: a room is still needed
    r = admin.post(f"/api/devices/{other.id}/approve", json={})
    assert r.status_code == 422 and "room_id" in r.json()["detail"]

    r = admin.post(f"/api/devices/{pc.id}/approve", json={"type": "pc"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "approved" and body["room_id"] == target
    assert body["alias"] == "Billing laptop" and body["asset_tag"] == "BR1-AST-7"
    assert body["consent"]["by"] == "Asha" and body["consent"]["version"] == st.CONSENT_VERSION
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        e = db.scalar(select(Enrollment).where(Enrollment.device_key == pc.device_key))
        assert e is not None and e.device_id == pc.id  # applied
        row = db.scalars(select(AuditLog).where(AuditLog.action == "device.approve", AuditLog.target_id == pc.id)).one()
        assert row.detail["room_id"] == target and "alias" in row.detail["setup_fields"]


def test_bulk_approval_to_the_requested_rooms(admin: TestClient) -> None:
    a, b, c = device(admin, "HO-R2-PC26"), device(admin, "HO-R3-PC16"), device(admin, "LAPTOP-SALES04")
    br1r1, br2r2 = room_id(admin, "BR1", "R1"), room_id(admin, "BR2", "R2")
    add_enrollment(admin, "HO-R2-PC26", br1r1)
    add_enrollment(admin, "LAPTOP-SALES04", br2r2)
    # Without the flag nothing changes (the old behaviour).
    r = admin.post("/api/devices/approve-bulk", json={"ids": [a.id, b.id, c.id]}).json()
    assert r["approved"] == 0
    # The naming rule wins, then the requested room; a device with neither is skipped.
    body = {"ids": [a.id, b.id, c.id], "use_naming_rule": True, "use_requested_room": True}
    r = admin.post("/api/devices/approve-bulk", json=body).json()
    assert r["approved"] == 3 and r["skipped"] == []
    rooms = {x: admin.get(f"/api/devices/{x}").json()["room_id"] for x in (a.id, b.id, c.id)}
    assert rooms == {a.id: room_id(admin, "HO", "R2"), b.id: room_id(admin, "HO", "R3"), c.id: br2r2}
    assert admin.get(f"/api/devices/{c.id}").json()["alias"] == "LAPTOP-SALES04 alias"


def test_an_admins_edit_is_never_overwritten_by_an_old_enrollment(admin: TestClient) -> None:
    pc = device(admin, "DESKTOP-7GH2K1Q")  # the demo PC that came through Orbit Setup (applied)
    item = pending_item(admin, pc.id)
    assert item["alias"] == "Sales desk 26" and item["consent"]["by"] == "Neha Verma"
    assert item["suggested_room_id"] == room_id(admin, "HO", "R2")
    assert admin.patch(f"/api/devices/{pc.id}", json={"alias": "Reception"}).status_code == 200
    r = admin.post("/api/devices/approve-bulk", json={"ids": [pc.id], "use_requested_room": True}).json()
    assert r["approved"] == 1
    d = admin.get(f"/api/devices/{pc.id}").json()
    assert d["alias"] == "Reception" and d["room_id"] == room_id(admin, "HO", "R2")
    assert d["enrollment"]["source"] == "setup" and d["enrollment"]["room_name"] == "Sales"


# ---- dashboard edits and search ------------------------------------------------------------------------------------


def test_patch_details_and_search(admin: TestClient) -> None:
    pc = device(admin, "HO-R1-PC05")
    r = admin.patch(
        f"/api/devices/{pc.id}",
        json={"alias": "  Cashier 5 ", "assigned_user": "Ravi Kumar", "department": "Cash desk", "asset_tag": "AT-55"},
    )
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["alias"], d["assigned_user"], d["department"], d["asset_tag"]) == (
        "Cashier 5",
        "Ravi Kumar",
        "Cash desk",
        "AT-55",
    )
    assert d["hostname"] == "HO-R1-PC05"  # the Windows name stays
    for q in ("cashier 5", "RAVI", "cash desk", "at-55"):
        found = admin.get("/api/devices", params={"q": q}).json()["items"]
        assert [x["id"] for x in found] == [pc.id], q
    row = admin.get("/api/audit?action=device.update").json()["items"][0]
    assert row["target_id"] == pc.id and row["detail"]["alias"] == "Cashier 5"

    for bad in ({"alias": "x" * 65}, {"asset_tag": "y" * 65}, {"department": "z" * 81}, {"alias": "a\x00b"}):
        assert admin.patch(f"/api/devices/{pc.id}", json=bad).status_code == 422, bad
    cleared = admin.patch(f"/api/devices/{pc.id}", json={"alias": "", "assigned_user": None}).json()
    assert cleared["alias"] is None and cleared["assigned_user"] is None and cleared["asset_tag"] == "AT-55"

    viewer = staff_client(admin, "viewer", ["devices.view"], {"all": True, "branch_ids": [], "room_ids": []})
    assert viewer.patch(f"/api/devices/{pc.id}", json={"alias": "x"}).status_code == 403
    br1 = staff_client(
        admin, "br1manager", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    )
    assert br1.patch(f"/api/devices/{pc.id}", json={"alias": "x"}).status_code == 404


# ---- consent and remote sessions -------------------------------------------------------------------------------------


def test_recorded_consent_turns_prompt_into_notify(admin: TestClient) -> None:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.add(AppSetting(key="remote.consent", value={"pc": "prompt"}, updated_by="test"))
        db.commit()
    use_mesh(admin, {})
    step_up(admin, DEV_ADMIN_PASSWORD)
    agreed, other = device(admin, "HO-R2-PC03"), device(admin, "HO-R1-PC01")
    assert agreed.consent_at is not None and other.consent_at is None
    r = admin.post(f"/api/devices/{agreed.id}/remote", json={"kinds": ["desktop"]})
    assert r.status_code == 200, r.text
    assert r.json()["consent"] == "notify"
    assert admin.post(f"/api/devices/{other.id}/remote", json={"kinds": ["desktop"]}).json()["consent"] == "prompt"


# ---- the tray icon: "Change details" on the PC ----------------------------------------------------------------------


def _status(c: TestClient, device_id: int) -> AgentUpdateStatus | None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device_id))
        if row is not None:
            db.expunge(row)
        return row


def test_pc_details_auth(admin: TestClient) -> None:
    pc = device(admin, "HO-R2-PC03")
    anon = TestClient(admin.app, base_url="http://testserver")
    r = anon.get("/api/agent/details", params={"device_key": pc.device_key})
    assert r.status_code == 401 and r.json()["code"] == "agent_auth_required"
    r = anon.get("/api/agent/details", params={"device_key": "NO-SUCH-PC"}, headers=AGENT)
    assert r.status_code == 404 and r.json()["code"] == "unknown_device"
    # B1: this route never takes a new identity. A device without one (the updater hasn't checked in) can't be
    # claimed here with a device_key and any random identity.
    r = anon.get("/api/agent/details", params={"device_key": pc.device_key}, headers=AGENT)
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_unknown"
    r = anon.post("/api/agent/details", json={"device_key": pc.device_key, "alias": "x"}, headers=OTHER_AGENT)
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_unknown"
    row = _status(admin, pc.id)
    assert row is None or row.secret_hash is None
    assert admin.get(f"/api/devices/{pc.id}").json()["alias"] == "Sales desk 3"

    updater_claims(admin, pc.device_key)
    r = anon.get("/api/agent/details", params={"device_key": pc.device_key}, headers=AGENT)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["device_id"] == pc.id and body["state"] == "approved" and body["alias"] == "Sales desk 3"
    assert body["room_id"] == pc.room_id and body["consent"]["by"] == "Rahul Mehta"
    assert body["requested_room_id"] is None and body["requested_branch_id"] is None
    assert len(body["branches"]) == 4 and body["limits"]["alias"] == 64
    # Another identity is refused.
    r = anon.get("/api/agent/details", params={"device_key": pc.device_key}, headers=OTHER_AGENT)
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_mismatch"
    r = anon.post("/api/agent/details", json={"device_key": pc.device_key, "alias": "x"}, headers=OTHER_AGENT)
    assert r.status_code == 403
    row = _status(admin, pc.id)
    assert row is not None and row.secret_hash == PC_ID


def test_pc_details_only_for_devices_with_the_agent(admin: TestClient) -> None:
    """Switches and printers added by hand, scan finds and RDP-only clients have no Orbit agent and no identity."""
    anon = TestClient(admin.app, base_url="http://testserver")
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        others = db.scalars(
            select(Device).where(Device.discovered_by != "agent", Device.state.in_(("pending", "approved")))
        ).all()
        keys = {d.discovered_by: d.device_key for d in others}
        for d in others[:3]:
            st.claim_identity(db, d, PC_ID)  # even with an identity (e.g. made by hand) they stay out
        db.commit()
    assert keys, "the demo data has devices without the agent"
    for kind, key in keys.items():
        r = anon.get("/api/agent/details", params={"device_key": key}, headers=AGENT)
        assert r.status_code == 404 and r.json()["code"] == "unknown_device", kind


def test_pc_details_room_change_on_an_approved_pc_is_a_request(admin: TestClient) -> None:
    """B1: a local admin on the PC (or anyone with its identity) never moves an approved device. Another room becomes
    a request: kept on the enrollment, shown on the device page, one info event; IT moves the PC on the dashboard."""
    pc = device(admin, "HO-R2-PC03")
    updater_claims(admin, pc.device_key)
    anon = TestClient(admin.app, base_url="http://testserver")
    target = room_id(admin, "BR1", "R2")
    body = {
        "device_key": pc.device_key,
        "alias": "Stores desk",
        "assigned_user": "Rahul Mehta",
        "department": "",
        "asset_tag": "HO-AST-0203",
        "branch_id": branch_id(admin, "BR1"),
        "room_id": target,
    }
    r = anon.post("/api/agent/details", json=body, headers=AGENT)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["alias"] == "Stores desk" and out["department"] is None
    assert out["room_id"] == pc.room_id  # stays where it is
    assert out["requested_room_id"] == target and out["requested_branch_id"] == branch_id(admin, "BR1")
    d = admin.get(f"/api/devices/{pc.id}").json()
    assert d["room_id"] == pc.room_id and d["alias"] == "Stores desk" and d["department"] is None
    assert d["enrollment"]["source"] == "pc" and d["enrollment"]["room_name"] == "Stores"
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.scalars(select(Event).where(Event.device_id == pc.id, Event.kind == "device_moved")).all() == []
        [ev] = db.scalars(select(Event).where(Event.device_id == pc.id, Event.kind == st.ROOM_REQUEST_EVENT)).all()
        assert ev.severity == "info" and ev.room_id == pc.room_id
        assert ev.title == (
            "Room change requested on the PC: Stores desk from Head Office → Sales to Branch 1 → Stores. "
            "Move it on the dashboard to approve."
        )
        [row] = db.scalars(
            select(AuditLog).where(AuditLog.action == "device.update", AuditLog.target_id == pc.id)
        ).all()
        assert row.username == "Changed on the PC" and row.user_id is None and row.detail["via"] == "pc"
        assert row.detail["changes"]["alias"] == {"from": "Sales desk 3", "to": "Stores desk"}
        assert row.detail["changes"]["requested_room"] == {"from": None, "to": "Branch 1 → Stores"}
        assert "room" not in row.detail["changes"]
    # Only rooms that exist, in the given branch.
    for bad in ({"room_id": 999999}, {"branch_id": branch_id(admin, "HO"), "room_id": target}, {"branch_id": 1}):
        r = anon.post("/api/agent/details", json={**body, **bad}, headers=AGENT)
        assert r.status_code == 422 and r.json()["code"] == "invalid_room", bad
    assert anon.post("/api/agent/details", json={**body, "alias": " "}, headers=AGENT).status_code == 422
    # The same request again: no new audit entry, no second event; the tray shows the open request.
    anon.post("/api/agent/details", json=body, headers=AGENT)
    got = anon.get("/api/agent/details", params={"device_key": pc.device_key}, headers=AGENT).json()
    assert got["room_id"] == pc.room_id and got["requested_room_id"] == target
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "device.update", AuditLog.target_id == pc.id))
        assert len(rows.all()) == 1
        assert len(db.scalars(select(Event).where(Event.kind == st.ROOM_REQUEST_EVENT)).all()) == 1
    # Choosing the PC's own room again withdraws the request.
    r = anon.post("/api/agent/details", json={**body, "branch_id": None, "room_id": pc.room_id}, headers=AGENT)
    assert r.status_code == 200 and r.json()["requested_room_id"] is None and r.json()["room_id"] == pc.room_id
    # IT carries out a request on the dashboard: then nothing is open any more.
    anon.post("/api/agent/details", json=body, headers=AGENT)
    assert admin.patch(f"/api/devices/{pc.id}", json={"room_id": target}).status_code == 200
    got = anon.get("/api/agent/details", params={"device_key": pc.device_key}, headers=AGENT).json()
    assert got["room_id"] == target and got["requested_room_id"] is None


def test_pc_details_on_a_pending_pc_change_the_request(admin: TestClient) -> None:
    pc = device(admin, "LAPTOP-SALES04")
    updater_claims(admin, pc.device_key)
    anon = TestClient(admin.app, base_url="http://testserver")
    target = room_id(admin, "HO", "R3")
    ho_staff = staff_client(
        admin, "hoit", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [branch_id(admin, "HO")]}
    )
    body = {"device_key": pc.device_key, "alias": "IT laptop", "branch_id": branch_id(admin, "HO"), "room_id": target}
    r = anon.post("/api/agent/details", json=body, headers=AGENT)
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "pending" and r.json()["room_id"] == target
    assert r.json()["requested_room_id"] is None  # for a pending PC, room_id is the request
    item = pending_item(admin, pc.id)
    assert item["room_id"] is None and item["alias"] == "IT laptop"
    assert item["suggested_room_id"] == target and item["placement_note"] == "Chosen on the PC: Head Office → IT"
    # A room chosen on the PC (every room is offered there) never puts the PC in branch staff's hands.
    assert pc.id not in {x["id"] for x in ho_staff.get("/api/devices/pending").json()["items"]}
    # Keep the room: branch and room left out.
    r = anon.post("/api/agent/details", json={"device_key": pc.device_key, "alias": "IT laptop 2"}, headers=AGENT)
    assert r.json()["room_id"] == target and r.json()["alias"] == "IT laptop 2"


def test_pc_details_rate_limit(admin: TestClient) -> None:
    pc = device(admin, "HO-R3-PC04")
    updater_claims(admin, pc.device_key)
    anon = TestClient(admin.app, base_url="http://testserver")
    for _ in range(st.PC_DETAILS[0]):
        assert anon.get("/api/agent/details", params={"device_key": pc.device_key}, headers=AGENT).status_code == 200
    r = anon.get("/api/agent/details", params={"device_key": pc.device_key}, headers=AGENT)
    assert r.status_code == 429 and r.headers["retry-after"]
