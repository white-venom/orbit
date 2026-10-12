"""Phase 3 "Ask IT for USB access" (app/restriction_requests.py, routers/restriction_requests.py,
docs/policy-contract.md section 5): the request token in the policy answer (fresh each time, hashed, the one before
still valid, gone when the device gets no policy), the tray's routes (auth, rules, limits, expiry, event), the
dashboard's Requests list, approve (an unlock through the unlock endpoint, step-up, audit) and decline (note, audit),
rights and scope, migration 0017."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from alembic.config import Config
from conftest import STAFF_PASSWORD, db_url_for, staff_client
from control_helpers import audit_rows, dev_id, link_devices, step_up
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from alembic import command
from app import agent_updates as au
from app import restriction_requests as rq
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import BACKEND_DIR, make_engine
from app.models import (
    AgentUpdateStatus,
    ControlJob,
    Device,
    Event,
    RestrictionRequest,
    RestrictionRequestToken,
    RestrictionUnlock,
)
from app.setup import identity_hash
from app.timeutil import utcnow

SECRET = "ab" * 32
AUTH = {"Authorization": f"Orbit-Agent {SECRET}"}


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _reset_limits(c: TestClient) -> None:
    c.app.state.agent_limiter = au.RateLimiter()  # type: ignore[attr-defined]


def _fetch(c: TestClient, hostname: str) -> tuple[str, dict[str, Any]]:
    """The device fetches its policy as its policy engine would (with its update identity): (device_key, answer)."""
    with _db(c) as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname, Device.state != "retired"))
        assert d is not None, hostname
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        if row is None:
            row = AgentUpdateStatus(device_id=d.id, checks=0)
            db.add(row)
        row.secret_hash = identity_hash(SECRET)
        db.commit()
        key = str(d.device_key)
    r = TestClient(c.app).get("/api/agent/policy", params={"device_key": key}, headers=AUTH)
    assert r.status_code == 200, r.text
    return key, json.loads(r.json()["policy"])  # the signature itself is checked in test_restrictions.py


def _tray(token: str) -> dict[str, str]:
    return {"Authorization": f"Orbit-Request {token}"}


def _ask(c: TestClient, key: str, token: str, **over: Any) -> Any:
    body = {"device_key": key, "username": "pankaj", "reason": "Copy the client's KYC scans", "minutes": 60, **over}
    return TestClient(c.app).post("/api/agent/usb-requests", json=body, headers=_tray(token))


def _status(c: TestClient, request_id: int, token: str) -> Any:
    return TestClient(c.app).get(f"/api/agent/usb-requests/{request_id}", headers=_tray(token))


# ---- the token ---------------------------------------------------------------------------------------------------


def test_policy_answer_carries_a_fresh_hashed_token(admin: TestClient) -> None:
    key, p1 = _fetch(admin, "HO-R2-PC07")
    t1 = p1["request_token"]
    assert rq.TOKEN_RE.match(t1)
    _, p2 = _fetch(admin, "HO-R2-PC07")
    t2 = p2["request_token"]
    assert t2 != t1 and p2["policy_version"] == p1["policy_version"]  # the token is not part of the version
    pc = dev_id(admin, "HO-R2-PC07")
    with _db(admin) as db:
        row = db.scalar(select(RestrictionRequestToken).where(RestrictionRequestToken.device_id == pc))
        assert row.token_hash == rq.token_hash(t2) and row.prev_hash == rq.token_hash(t1)  # only hashes are kept
        assert rq.token_ok(db, pc, t2) and rq.token_ok(db, pc, t1)  # the one before still works
    _fetch(admin, "HO-R2-PC07")
    with _db(admin) as db:
        assert not rq.token_ok(db, pc, t1) and rq.token_ok(db, pc, t2)
        assert not rq.token_ok(db, pc, "zz" * 32) and not rq.token_ok(db, pc, "")
    # A device that gets no policy any more: no token in the answer, and the stored one is gone.
    with _db(admin) as db:
        db.get(Device, pc).state = "retired"
        db.commit()
    r = TestClient(admin.app).get("/api/agent/policy", params={"device_key": key}, headers=AUTH)
    off = json.loads(r.json()["policy"])
    assert r.status_code == 200 and "request_token" not in off and off["settings"] == {}
    with _db(admin) as db:
        assert db.scalar(select(RestrictionRequestToken).where(RestrictionRequestToken.device_id == pc)) is None


# ---- the tray's routes ---------------------------------------------------------------------------------------------


def test_tray_request_auth_rules_and_event(admin: TestClient) -> None:
    key, p = _fetch(admin, "HO-R2-PC07")  # demo pilot: USB storage enforced read only
    token = p["request_token"]
    c = TestClient(admin.app)
    body = {"device_key": key, "username": "pankaj", "reason": "Copy the client's KYC scans", "minutes": 60}
    r = c.post("/api/agent/usb-requests", json=body)
    assert (r.status_code, r.json()["code"]) == (401, "request_token_required")
    r = c.post("/api/agent/usb-requests", json=body, headers={"Authorization": f"Orbit-Agent {SECRET}"})
    assert r.status_code == 401  # the update identity scheme is not accepted here
    r = _ask(admin, key, "cd" * 32)
    assert (r.status_code, r.json()["code"]) == (403, "request_token_invalid")
    r = _ask(admin, "NO-SUCH-KEY", token)
    assert (r.status_code, r.json()["code"]) == (404, "unknown_device")
    # Another PC's token is refused.
    _, other = _fetch(admin, "HO-R2-PC08")
    assert _ask(admin, key, other["request_token"]).json()["code"] == "request_token_invalid"
    assert _ask(admin, key, token, minutes=45).status_code == 422
    assert _ask(admin, key, token, reason=" a ").status_code == 422
    assert _ask(admin, key, token, reason="x" * 201).status_code == 422
    _reset_limits(admin)
    r = _ask(admin, key, token)
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["state"] == "pending" and s["minutes"] == 60 and s["poll_seconds"] == 30 and s["until"] is None
    assert s["expires_at"] > s["created_at"]
    with _db(admin) as db:
        events = db.scalars(select(Event).where(Event.kind == "usb_access_requested")).all()
        assert len(events) == 1 and events[0].severity == "info"
        assert "HO-R2-PC07" in events[0].title and "pankaj" in events[0].title and "KYC" in events[0].title
        stored = db.get(RestrictionRequest, s["id"])
        assert stored.username == "pankaj" and stored.reason == "Copy the client's KYC scans"
    # Polling: the same token (or the next one after a fetch) sees it; another PC's token does not.
    assert _status(admin, s["id"], token).json()["state"] == "pending"
    _, p2 = _fetch(admin, "HO-R2-PC07")
    assert _status(admin, s["id"], p2["request_token"]).status_code == 200
    assert _status(admin, s["id"], token).status_code == 200  # the one before
    assert _status(admin, s["id"], other["request_token"]).json()["code"] == "request_token_invalid"
    assert _status(admin, 999999, token).json()["code"] == "unknown_request"
    assert TestClient(admin.app).get(f"/api/agent/usb-requests/{s['id']}").status_code == 401


def test_tray_request_limits_expiry_and_when_nothing_to_ask(admin: TestClient) -> None:
    key, p = _fetch(admin, "HO-R2-PC07")
    token = p["request_token"]
    ids = [_ask(admin, key, token, reason=f"Request number {i}").json()["id"] for i in range(3)]
    r = _ask(admin, key, token)
    assert (r.status_code, r.json()["code"]) == (429, "too_many_open")
    # Unanswered for an hour: expired (the PC and the dashboard see it), and the PC may ask again.
    with _db(admin) as db:
        for i in ids:
            db.get(RestrictionRequest, i).expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert _status(admin, ids[0], token).json()["state"] == "expired"
    _reset_limits(admin)
    hist = admin.get("/api/restrictions/requests", params={"status": "history"}).json()["items"]
    assert {i for i in ids} <= {h["id"] for h in hist if h["state"] == "expired"}
    # 10 in 24 hours per PC
    with _db(admin) as db:
        d = db.scalar(select(Device).where(Device.hostname == "HO-R2-PC07"))
        for n in range(7):
            at = utcnow() - timedelta(hours=2, minutes=n)
            db.add(
                RestrictionRequest(
                    device_id=d.id,
                    username="x",
                    reason="older",
                    minutes=30,
                    state="declined",
                    created_at=at,
                    expires_at=at + rq.EXPIRES_AFTER,
                )
            )
        db.commit()
    r = _ask(admin, key, token)
    assert (r.status_code, r.json()["code"]) == (429, "daily_limit")
    # The rate limit per PC comes first after 6 tries in 10 minutes.
    codes = [_ask(admin, key, token).json()["code"] for _ in range(6)]
    assert codes[-1] == "too_many_requests"
    _reset_limits(admin)
    # USB storage not blocked here (IT room: allowed), paused, already unlocked, longer than IT allows.
    key3, p3 = _fetch(admin, "HO-R3-PC01")
    r = _ask(admin, key3, p3["request_token"])
    assert (r.status_code, r.json()["code"]) == (409, "usb_not_blocked")
    key8, p8 = _fetch(admin, "HO-R2-PC08")
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.post("/api/restrictions/pause", json={"on": True, "reason": "Test pause"}).status_code == 200
    assert _ask(admin, key8, p8["request_token"]).json()["code"] == "usb_not_blocked"
    assert admin.post("/api/restrictions/pause", json={"on": False}).status_code == 200
    pc8 = dev_id(admin, "HO-R2-PC08")
    u = admin.post(
        f"/api/restrictions/devices/{pc8}/unlocks", json={"setting": "usb_storage", "minutes": 30, "reason": "x y z"}
    )
    assert u.status_code == 201, u.text
    r = _ask(admin, key8, p8["request_token"])
    assert (r.status_code, r.json()["code"]) == (409, "already_unlocked") and "until" in r.json()["detail"]
    assert admin.post(f"/api/restrictions/devices/{pc8}/unlocks/{u.json()['id']}/end").status_code == 200
    assert admin.patch("/api/restrictions/settings", json={"unlock_max_minutes": 60}).status_code == 200
    r = _ask(admin, key8, p8["request_token"], minutes=120)
    assert r.status_code == 422 and "at most 1 hour" in r.json()["detail"]
    assert _ask(admin, key8, p8["request_token"], minutes=60).status_code == 201


# ---- the dashboard ---------------------------------------------------------------------------------------------


def test_dashboard_list_approve_and_decline(admin: TestClient) -> None:
    link_devices(admin, ["HO-R2-PC07"])
    key, p = _fetch(admin, "HO-R2-PC07")
    token = p["request_token"]
    first = _ask(admin, key, token, minutes=30).json()
    second = _ask(admin, key, token, reason="Print a client's letter", minutes=120).json()
    lst = admin.get("/api/restrictions/requests").json()
    mine = [i for i in lst["items"] if i["device_id"] == dev_id(admin, "HO-R2-PC07")]
    assert [i["id"] for i in mine] == [first["id"], second["id"]]  # oldest first
    assert lst["pending"] == len(lst["items"]) >= 2 and mine[0]["can_decide"] and mine[0]["username"] == "pankaj"
    assert mine[0]["branch_name"] == "Head Office" and mine[0]["state"] == "pending"
    # Approve: step-up first, then an unlock through the unlock endpoint (job, event, audit).
    r = admin.post(f"/api/restrictions/requests/{first['id']}/approve", json={})
    assert r.json()["code"] == "step_up_required"
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/restrictions/requests/{first['id']}/approve", json={"note": "Only the KYC folder, please"})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["state"] == "approved" and a["decided_by"] == "admin" and a["active"] and a["unlock_id"] and a["until"]
    with _db(admin) as db:
        u = db.get(RestrictionUnlock, a["unlock_id"])
        assert u.setting == "usb_storage" and u.created_by == "admin"
        assert u.reason == "Asked on the PC by pankaj: Copy the client's KYC scans"
        assert round((u.until - u.starts_at).total_seconds() / 60) == 30
        assert db.scalar(select(ControlJob).where(ControlJob.kind == "policy.apply")) is not None
    st = _status(admin, first["id"], token).json()
    assert st["state"] == "approved" and st["active"] and st["until"] == a["until"]
    assert st["note"] == "Only the KYC folder, please"
    assert "decided_by" not in st  # the PC user sees the answer, not who gave it
    # The agent gets the unlock with its policy.
    _, p2 = _fetch(admin, "HO-R2-PC07")
    assert [x["id"] for x in p2["unlocks"]] == [a["unlock_id"]]
    again = admin.post(f"/api/restrictions/requests/{first['id']}/approve", json={})
    assert (again.status_code, again.json()["code"]) == (409, "request_decided")
    rows = audit_rows(admin, "restrictions.request_approve")
    assert (
        rows[-1]["request_id"] == first["id"] and rows[-1]["unlock_id"] == a["unlock_id"] and rows[-1]["minutes"] == 30
    )
    assert audit_rows(admin, "restrictions.unlock")[-1]["reason"].startswith("Asked on the PC by pankaj")
    # Decline with a note (no step-up needed); the PC user sees the note.
    r = admin.post(f"/api/restrictions/requests/{second['id']}/decline", json={"note": " Use the shared   printer "})
    assert r.status_code == 200 and r.json()["state"] == "declined" and r.json()["note"] == "Use the shared printer"
    st = _status(admin, second["id"], p2["request_token"]).json()
    assert st["state"] == "declined" and st["note"] == "Use the shared printer" and st["until"] is None
    assert audit_rows(admin, "restrictions.request_decline")[-1]["note"] == "Use the shared printer"
    # Expired: neither approve nor decline (the unlock is ended first: no request while USB is unlocked).
    pc = dev_id(admin, "HO-R2-PC07")
    assert admin.post(f"/api/restrictions/devices/{pc}/unlocks/{a['unlock_id']}/end").status_code == 200
    third = _ask(admin, key, p2["request_token"]).json()
    with _db(admin) as db:
        db.get(RestrictionRequest, third["id"]).expires_at = utcnow() - timedelta(minutes=1)
        db.commit()
    r = admin.post(f"/api/restrictions/requests/{third['id']}/decline", json={})
    assert (r.status_code, r.json()["code"]) == (409, "request_expired")
    hist = admin.get("/api/restrictions/requests", params={"status": "history"}).json()["items"]
    by_id = {h["id"]: h for h in hist}
    assert by_id[first["id"]]["state"] == "approved" and by_id[second["id"]]["state"] == "declined"
    assert by_id[third["id"]]["state"] == "expired" and not by_id[third["id"]]["can_decide"]
    assert admin.post("/api/restrictions/requests/999999/decline", json={}).status_code == 404


def test_rights_and_scope(admin: TestClient) -> None:
    key, p = _fetch(admin, "BR1-R1-PC03")
    req = _ask(admin, key, p["request_token"]).json()
    br1 = next(b for b in admin.get("/api/tree").json() if b["code"] == "BR1")
    br2 = next(b for b in admin.get("/api/tree").json() if b["code"] == "BR2")
    nobody = staff_client(admin, "noreq", ["devices.view"], {"all": True})
    assert nobody.get("/api/restrictions/requests").status_code == 403
    assert nobody.get("/api/restrictions/requests/count").status_code == 403
    viewer = staff_client(admin, "reqview", ["restrictions.view"], {"branch_ids": [br1["id"]]})
    items = viewer.get("/api/restrictions/requests").json()["items"]
    assert [i["id"] for i in items] == [req["id"]] and not items[0]["can_decide"]
    # The nav badge's count: the same number as the list, in the same view scope.
    assert viewer.get("/api/restrictions/requests/count").json()["pending"] == 1
    everyone = admin.get("/api/restrictions/requests").json()["pending"]
    assert admin.get("/api/restrictions/requests/count").json()["pending"] == everyone >= 2
    r = viewer.post(f"/api/restrictions/requests/{req['id']}/decline", json={})
    assert r.status_code == 403
    assert audit_rows(admin, "restrictions.request_decline")[-1]["reason"] == "missing_permission:restrictions.unlock"
    other = staff_client(admin, "reqother", ["restrictions.unlock"], {"branch_ids": [br2["id"]]})
    assert req["id"] not in {i["id"] for i in other.get("/api/restrictions/requests").json()["items"]}
    assert other.post(f"/api/restrictions/requests/{req['id']}/approve", json={}).status_code == 404
    staff = staff_client(admin, "reqstaff", ["restrictions.unlock"], {"branch_ids": [br1["id"]]})
    assert staff.get("/api/restrictions/requests").json()["items"][0]["can_decide"] is True
    r = staff.post(f"/api/restrictions/requests/{req['id']}/approve", json={"minutes": 30})
    assert r.json()["code"] == "step_up_required"
    step_up(staff, STAFF_PASSWORD)
    r = staff.post(f"/api/restrictions/requests/{req['id']}/approve", json={"minutes": 30})
    assert r.status_code == 200 and r.json()["decided_by"] == "reqstaff", r.text


def test_demo_seed_has_requests(admin: TestClient) -> None:
    lst = admin.get("/api/restrictions/requests").json()
    assert lst["pending"] >= 1 and all(i["state"] == "pending" for i in lst["items"])
    hist = admin.get("/api/restrictions/requests", params={"status": "history"}).json()["items"]
    states = {h["state"] for h in hist}
    assert {"approved", "declined"} <= states
    approved = next(h for h in hist if h["state"] == "approved")
    assert approved["unlock_id"] and approved["active"] and approved["hostname"] == "HO-R2-PC04"


# ---- migration -------------------------------------------------------------------------------------------------


def test_migration_0017_has_the_request_tables(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m17r.db")
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    tables = {"restriction_requests", "restriction_request_tokens"}
    command.upgrade(cfg, "0017")
    engine = make_engine(url)
    assert tables <= set(inspect(engine).get_table_names())
    engine.dispose()
    command.downgrade(cfg, "0016")
    engine = make_engine(url)
    assert not (tables & set(inspect(engine).get_table_names()))
    engine.dispose()
