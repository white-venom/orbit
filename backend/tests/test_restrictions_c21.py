"""Security review items C21.6 to C21.9, C21.14 and C21.15 for the restrictions backend: exceptions that end, looser
changes need the unlock right, RDP hosts need a super admin, rate limits that count only after the identity or token is
verified, invisible characters in the typed user name and reason, a guarded decision on a request, the unlock list
filtered before its limit, and the Wi-Fi name rules kept in one place."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, staff_client
from control_helpers import audit_rows, dev_id, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_restriction_requests import _ask, _fetch, _reset_limits
from test_restrictions import AUTH, SECRET, _effective, _profile_id, _set_identity, _until

from app import agent_updates as au
from app import restrictions as rx
from app import text_rules
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.errors import ApiError
from app.models import RestrictionException, RestrictionRequest, RestrictionUnlock
from app.providers.base import LiveUser, LiveUsers
from app.routers.restriction_requests import _claim
from app.timeutil import utcnow


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _exc_body(**over: Any) -> dict[str, Any]:
    body = {
        "setting": "usb_storage",
        "mode": "enforce",
        "value": "blocked",
        "note": "Audit week, stricter for now",
        "until": _until(7),
    }
    return {**body, **over}


def _post_exc(c: TestClient, pc: int, **over: Any) -> Any:
    return c.post(f"/api/restrictions/devices/{pc}/exceptions", json=_exc_body(**over))


# ---- C21.6: exceptions end ----------------------------------------------------------------------------------------


def test_exception_needs_an_end_time_and_falls_back_to_the_profile(admin: TestClient) -> None:
    step_up(admin, DEV_ADMIN_PASSWORD)
    pc = dev_id(admin, "BR2-R1-PC02")
    body = _exc_body()
    del body["until"]
    r = admin.post(f"/api/restrictions/devices/{pc}/exceptions", json=body)
    assert r.status_code == 422  # required
    assert _post_exc(admin, pc, until=_until(31)).status_code == 422  # at most 30 days
    assert _post_exc(admin, pc, until=_until(-0.01)).status_code == 422  # not in the past
    assert _post_exc(admin, pc, until=_until(0.001)).status_code == 422  # not within 5 minutes
    ok = _post_exc(admin, pc, until=_until(29.9))
    assert ok.status_code == 201, ok.text
    assert ok.json()["active"] is True and ok.json()["created_by"] == "admin" and ok.json()["until"].endswith("Z")
    detail = admin.get(f"/api/restrictions/devices/{pc}").json()
    usb = next(s for s in detail["settings"] if s["key"] == "usb_storage")
    assert usb["source"] == "exception" and usb["exception_by"] == "admin" and usb["exception_until"]
    assert audit_rows(admin, "restrictions.exception")[-1]["to"]["until"]
    # It ends: the profile applies again and the exception stays in the list as history.
    with _db(admin) as db:
        e = db.scalar(select(RestrictionException).where(RestrictionException.device_id == pc))
        e.until = utcnow() - timedelta(minutes=1)
        db.commit()
    assert _effective(admin, "BR2-R1-PC02").settings["usb_storage"]["source"] == "default"
    detail = admin.get(f"/api/restrictions/devices/{pc}").json()
    assert next(s for s in detail["settings"] if s["key"] == "usb_storage")["source"] == "default"
    assert [(x["setting"], x["active"]) for x in detail["exceptions"]] == [("usb_storage", False)]
    assert admin.get("/api/restrictions/exceptions", params={"device_id": pc}).json()[0]["active"] is False
    # A new one replaces the ended one.
    assert _post_exc(admin, pc).status_code == 201
    assert _effective(admin, "BR2-R1-PC02").settings["usb_storage"]["source"] == "exception"


# ---- C21.6: looser changes need the unlock right -----------------------------------------------------------------


def test_looser_exception_needs_the_unlock_right(admin: TestClient) -> None:
    pc = dev_id(admin, "BR2-R1-PC02")
    assert _effective(admin, "BR2-R1-PC02").settings["usb_storage"]["mode"] == "enforce"  # the demo pilot
    assign_only = staff_client(admin, "c21assign", ["restrictions.assign"], {"all": True})
    step_up(assign_only, STAFF_PASSWORD)
    stricter = _post_exc(assign_only, pc)  # read only -> blocked
    assert stricter.status_code == 201, stricter.text
    looser = _post_exc(assign_only, pc, mode="off", value="allowed")
    assert looser.status_code == 403 and "restrictions.unlock" in looser.json()["detail"]
    assert _effective(admin, "BR2-R1-PC02").settings["usb_storage"]["value"] == "blocked"  # unchanged
    refused = [r for r in audit_rows(admin, "restrictions.exception") if r["result"] == "refused"]
    assert refused and refused[-1]["reason"].startswith("needs:")
    # Removing a stricter exception loosens the PC: refused too. An ended exception changes nothing.
    gone = assign_only.delete(f"/api/restrictions/devices/{pc}/exceptions/usb_storage")
    assert gone.status_code == 403
    both = staff_client(admin, "c21both", ["restrictions.assign", "restrictions.unlock"], {"all": True})
    step_up(both, STAFF_PASSWORD)
    assert _post_exc(both, pc, mode="off", value="allowed").status_code == 201
    assert both.delete(f"/api/restrictions/devices/{pc}/exceptions/usb_storage").status_code == 204


def test_looser_room_or_device_profile_needs_the_unlock_right(admin: TestClient) -> None:
    step_up(admin, DEV_ADMIN_PASSWORD)
    settings = {
        sd.key: {
            "mode": "enforce",
            "value": "5" if sd.key == "screen_lock" else sd.values[-1],
            "ssids": ["HO"] if sd.key == "wifi_office_only" else [],
            "sites": ["broker.in"] if sd.key == "websites" else [],  # allow only needs a site
        }
        for sd in rx.SETTINGS
    }
    made = admin.post("/api/restrictions/profiles", json={"name": "Lockdown", "settings": settings})
    assert made.status_code == 201, made.text
    lock, it = made.json()["id"], _profile_id(admin, "IT (open)")
    br1 = next(b for b in admin.get("/api/tree").json() if b["code"] == "BR1")
    room = br1["rooms"][0]["id"]
    staff = staff_client(admin, "c21room", ["restrictions.assign"], {"all": True})
    step_up(staff, STAFF_PASSWORD)

    def put(c: TestClient, target: str, tid: int, pid: int | None) -> Any:
        return c.post("/api/restrictions/assignments", json={"target": target, "target_id": tid, "profile_id": pid})

    assert put(staff, "room", room, lock).status_code == 200  # stricter: allowed with assign only
    r = put(staff, "room", room, it)  # IT (open) blocks less than Lockdown
    assert r.status_code == 403 and "looser" in r.json()["detail"]
    assert put(staff, "room", room, None).status_code == 403  # back to the default, which blocks less
    assert audit_rows(admin, "restrictions.assign_refused")
    pc = dev_id(admin, "BR1-R1-PC01")
    assert put(staff, "device", pc, it).status_code == 403
    both = staff_client(admin, "c21room2", ["restrictions.assign", "restrictions.unlock"], {"all": True})
    step_up(both, STAFF_PASSWORD)
    assert put(both, "room", room, it).status_code == 200


def test_rdp_hosts_need_a_super_admin_for_device_changes(admin: TestClient) -> None:
    rdp = dev_id(admin, "HO-SR-RDP01")
    both = staff_client(admin, "c21rdp", ["restrictions.assign", "restrictions.unlock"], {"all": True})
    step_up(both, STAFF_PASSWORD)
    r = _post_exc(both, rdp)
    assert r.status_code == 403 and "super admin" in r.json()["detail"]
    r = both.post(
        "/api/restrictions/assignments",
        json={"target": "device", "target_id": rdp, "profile_id": _profile_id(admin, "IT (open)")},
    )
    assert r.status_code == 403 and "super admin" in r.json()["detail"]
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert _post_exc(admin, rdp).status_code == 201
    assert both.delete(f"/api/restrictions/devices/{rdp}/exceptions/usb_storage").status_code == 403
    assert admin.delete(f"/api/restrictions/devices/{rdp}/exceptions/usb_storage").status_code == 204


def test_strictness_order() -> None:
    off, report = {"mode": "off", "value": "allowed"}, {"mode": "report", "value": "blocked"}
    ro, blocked = {"mode": "enforce", "value": "read_only"}, {"mode": "enforce", "value": "blocked"}
    assert rx.is_looser("usb_storage", ro, off) and rx.is_looser("usb_storage", ro, report)
    assert rx.is_looser("usb_storage", blocked, ro) and not rx.is_looser("usb_storage", ro, blocked)
    assert not rx.is_looser("usb_storage", off, report)  # report only blocks nothing either
    lock10, lock5, none = (
        {"mode": "enforce", "value": "10"},
        {"mode": "enforce", "value": "5"},
        {"mode": "enforce", "value": "off"},
    )
    assert rx.is_looser("screen_lock", lock5, lock10) and rx.is_looser("screen_lock", lock10, none)
    assert not rx.is_looser("screen_lock", lock10, lock5)
    wifi_a = {"mode": "enforce", "value": "on", "ssids": ["A"]}
    wifi_ab = {"mode": "enforce", "value": "on", "ssids": ["A", "B"]}
    assert rx.is_looser("wifi_office_only", wifi_a, wifi_ab) and not rx.is_looser("wifi_office_only", wifi_ab, wifi_a)


# ---- C21.7: limits count after verification ----------------------------------------------------------------------


def _fresh_limiters(c: TestClient) -> au.RateLimiter:
    lim = au.RateLimiter()
    c.app.state.agent_limiter = lim  # type: ignore[attr-defined]
    c.app.state.agent_fail_limiter = au.RateLimiter()  # type: ignore[attr-defined]
    return lim


def test_failed_policy_checks_use_no_real_budget(admin: TestClient) -> None:
    lim = _fresh_limiters(admin)
    key = _set_identity(admin, "HO-R2-PC07")
    c = TestClient(admin.app)
    bad = {"Authorization": f"Orbit-Agent {'cd' * 32}"}
    codes = [c.get("/api/agent/policy", params={"device_key": key}, headers=bad).status_code for _ in range(12)]
    assert codes[:8] == [403] * 8 and set(codes[8:]) == {429}  # the failure bucket of this key fills up
    for i in range(5):
        assert c.get("/api/agent/policy", params={"device_key": f"NOPE-{i}"}, headers=AUTH).status_code == 404
    assert "global" not in lim._hits and f"policy:{key}" not in lim._hits  # nothing real was used
    r = c.get("/api/agent/policy", params={"device_key": key}, headers={"Authorization": f"Orbit-Agent {SECRET}"})
    assert r.status_code == 200, r.text  # the real PC still gets its policy
    assert len(lim._hits["global"]) == 1 and len(lim._hits[f"policy:{key}"]) == 1


def test_failed_usb_request_checks_use_no_real_budget(admin: TestClient) -> None:
    key, p = _fetch(admin, "HO-R2-PC07")
    lim = _fresh_limiters(admin)
    wrong = [_ask(admin, key, "cd" * 32).status_code for _ in range(10)]
    assert wrong[:8] == [403] * 8 and set(wrong[8:]) == {429}
    c = TestClient(admin.app)
    for i in range(3):
        r = c.get(f"/api/agent/usb-requests/{900000 + i}", headers={"Authorization": f"Orbit-Request {'ab' * 32}"})
        assert r.status_code == 404
    assert (
        "global" not in lim._hits
        and f"usbreq:{key}" not in lim._hits
        and not any(k.startswith("usbpoll") for k in lim._hits)
    )
    r = _ask(admin, key, p["request_token"])
    assert r.status_code == 201, r.text
    assert len(lim._hits[f"usbreq:{key}"]) == 1 and len(lim._hits["global"]) == 1


# ---- C21.8: invisible characters, signed in now ------------------------------------------------------------------


def test_invisible_characters_are_removed_from_the_request_text(admin: TestClient) -> None:
    key, p = _fetch(admin, "HO-R2-PC07")
    _reset_limits(admin)
    r = _ask(admin, key, p["request_token"], username="pan‮kaj​", reason="Copy​ the⁦ KYC scans")
    assert r.status_code == 201, r.text
    with _db(admin) as db:
        row = db.get(RestrictionRequest, r.json()["id"])
        assert row.username == "pankaj" and row.reason == "Copy the KYC scans"
    assert _ask(admin, key, p["request_token"], reason="​​​⁠").status_code == 422
    assert _ask(admin, key, p["request_token"], username="​").status_code == 422
    assert text_rules.strip_invisible("a‍b⠀cㅤd﻿e") == "abcde"
    assert text_rules.strip_invisible("Ünï cödé 日本") == "Ünï cödé 日本"  # visible text stays


def test_requests_tab_shows_whether_the_name_is_signed_in(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    key, p = _fetch(admin, "HO-R2-PC07")
    _reset_limits(admin)
    assert _ask(admin, key, p["request_token"], username="PANKAJ").status_code == 201
    assert _ask(admin, key, p["request_token"], username="meena", reason="Print a letter").status_code == 201
    pc = dev_id(admin, "HO-R2-PC07")
    sessions: dict[int, LiveUsers] = {
        pc: LiveUsers(users=[LiveUser(session_id=2, username="DOM\\pankaj", state="active")])
    }
    monkeypatch.setattr(admin.app.state.provider, "users", lambda devices: sessions)  # type: ignore[attr-defined]

    def mine() -> dict[str, Any]:
        items = admin.get("/api/restrictions/requests").json()["items"]
        return {i["username"]: i["username_signed_in"] for i in items if i["device_id"] == pc}

    assert mine() == {"PANKAJ": True, "meena": False}
    sessions.clear()  # no fresh user data: not known
    assert mine() == {"PANKAJ": None, "meena": None}
    hist = admin.get("/api/restrictions/requests", params={"status": "history"}).json()["items"]
    assert all(i["username_signed_in"] is None for i in hist)


# ---- C21.9: a guarded decision -----------------------------------------------------------------------------------


def test_two_deciders_cannot_both_win(admin: TestClient) -> None:
    pc = dev_id(admin, "HO-R2-PC07")
    now = utcnow()
    with _db(admin) as db:
        r = RestrictionRequest(
            device_id=pc,
            username="pankaj",
            reason="Copy the scans",
            minutes=30,
            state="pending",
            created_at=now,
            expires_at=now + timedelta(hours=1),
        )
        db.add(r)
        db.commit()
        rid = r.id
    first, second = _db(admin), _db(admin)
    with first, second:
        a, b = first.get(RestrictionRequest, rid), second.get(RestrictionRequest, rid)
        assert a.state == "pending" and b.state == "pending"  # both approvers read it as open
        _claim(first, a, now, "approved", SimpleNamespace(username="one"), None)  # type: ignore[arg-type]
        first.commit()
        with pytest.raises(ApiError) as err:  # the second one holds a stale row
            _claim(second, b, now, "declined", SimpleNamespace(username="two"), None)  # type: ignore[arg-type]
        assert err.value.status == 409 and "already approved by one" in err.value.detail
    with _db(admin) as db:
        row = db.get(RestrictionRequest, rid)
        assert (row.state, row.decided_by) == ("approved", "one")
    # An expired request cannot be claimed either.
    with _db(admin) as db:
        r2 = RestrictionRequest(
            device_id=pc,
            username="x",
            reason="old one",
            minutes=30,
            state="pending",
            created_at=now - timedelta(hours=3),
            expires_at=now - timedelta(hours=2),
        )
        db.add(r2)
        db.commit()
        with pytest.raises(ApiError) as err:
            _claim(db, r2, now, "approved", SimpleNamespace(username="one"), None)  # type: ignore[arg-type]
        assert err.value.status == 409


def test_second_approval_over_the_api_is_refused(admin: TestClient) -> None:
    key, p = _fetch(admin, "HO-R2-PC07")
    _reset_limits(admin)
    rid = _ask(admin, key, p["request_token"]).json()["id"]
    step_up(admin, DEV_ADMIN_PASSWORD)
    assert admin.post(f"/api/restrictions/requests/{rid}/approve", json={}).status_code == 200
    again = admin.post(f"/api/restrictions/requests/{rid}/approve", json={})
    assert again.status_code == 409 and again.json()["code"] == "request_decided"
    assert admin.post(f"/api/restrictions/requests/{rid}/decline", json={}).status_code == 409
    assert len(audit_rows(admin, "restrictions.request_approve")) == 1


# ---- C21.14: the unlock list is filtered before its limit ----------------------------------------------------------


def test_unlock_history_filters_by_scope_before_the_limit(admin: TestClient) -> None:
    br1 = next(b for b in admin.get("/api/tree").json() if b["code"] == "BR1")
    mine, other = dev_id(admin, "BR1-R1-PC01"), dev_id(admin, "BR2-R1-PC02")
    now = utcnow()

    def row(device_id: int, reason: str, age: timedelta) -> RestrictionUnlock:
        return RestrictionUnlock(
            device_id=device_id,
            setting="usb_storage",
            starts_at=now - age - timedelta(minutes=30),
            until=now - age,
            reason=reason,
            created_by="admin",
            created_at=now - age - timedelta(minutes=30),
        )

    with _db(admin) as db:
        db.add(row(mine, "old BR1 unlock", timedelta(days=10)))
        db.add_all(row(other, f"other branch {i}", timedelta(hours=2, seconds=i)) for i in range(2100))
        db.commit()
    staff = staff_client(admin, "c21view", ["restrictions.view"], {"branch_ids": [br1["id"]]})
    items = staff.get("/api/restrictions/unlocks", params={"status": "history"}).json()["items"]
    assert "old BR1 unlock" in {i["reason"] for i in items}
    assert all(i["branch_name"] == "Branch 1" for i in items)
    assert len(admin.get("/api/restrictions/unlocks", params={"status": "history"}).json()["items"]) == 500


# ---- C21.15: Wi-Fi names ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("Office-WiFi", True),
        ("Café 5G", True),
        ("a" * 32, True),
        ("a" * 33, False),
        ("é" * 17, False),  # 34 bytes
        ('bad"name', False),
        ("tab\tname", False),
        ("trailing\\", False),
        ("mid\\dle", True),
        ("zero​width", False),
        ("bidi‮flip", False),
        ("", False),
    ],
)
def test_wifi_name_rules_are_in_one_place(name: str, ok: bool) -> None:
    assert (text_rules.ssid_problem(name) is None) is ok
    if ok:
        assert rx.clean_ssids([name]) == [name]
    elif name:
        with pytest.raises(ValueError, match="is refused"):
            rx.clean_ssids([name])


def test_wifi_rules_match_the_agent_check_and_the_api_says_why(admin: TestClient) -> None:
    ps = (Path(__file__).resolve().parents[2] / "agent" / "policy" / "OrbitPolicy.Common.ps1").read_text(
        encoding="utf-8-sig"
    )
    start = ps.index("function Test-PolSsid")
    body = ps[start : ps.index("function Test-PolValue")]
    assert "GetByteCount($Ssid) -gt 32" in body and "EndsWith('\\')" in body and r'[\x00-\x1f\x7f"]' in body
    step_up(admin, DEV_ADMIN_PASSWORD)
    wifi = {"mode": "report", "value": "on", "ssids": ["Office\\"]}
    r = admin.post("/api/restrictions/profiles", json={"name": "Wifi test", "settings": {"wifi_office_only": wifi}})
    assert r.status_code == 422 and "backslash" in r.json()["detail"]
    wifi["ssids"] = ["Of​fice"]
    r = admin.post("/api/restrictions/profiles", json={"name": "Wifi test", "settings": {"wifi_office_only": wifi}})
    assert r.status_code == 422 and "invisible" in r.json()["detail"]
