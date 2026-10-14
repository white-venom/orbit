"""Step-up confirmation ("confirm it's you"): the endpoint, the cookie and its binding, the lockout, and where
it is required now (a super admin changing the other one, agent update actions). Security review D2."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pyotp
import pytest
from conftest import STAFF_PASSWORD, login, make_staff, new_client, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.app_settings import set_setting
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.models import AgentRollout, AgentUpdateStatus, AuditLog, Event, User
from app.security import (
    COOKIE_NAME,
    STEP_UP_COOKIE,
    STEP_UP_DEFAULT_MINUTES,
    make_purpose_token,
    make_step_up_token,
    session_fingerprint,
    step_up_minutes,
)
from app.timeutil import utcnow

# make_staff's temporary password.
TEMP_PASSWORD = "staff-password-1"


def step_up(c: TestClient, password: str = DEV_ADMIN_PASSWORD) -> Any:
    return c.post("/api/auth/step-up", json={"password": password})


def active(c: TestClient) -> bool:
    return bool(c.get("/api/auth/step-up").json()["active"])


def get_grant(c: TestClient) -> str:
    value = c.cookies.get(STEP_UP_COOKIE, path="/api")
    assert value
    return value


def set_grant(c: TestClient, value: str) -> None:
    """Put a step-up cookie into the client as the server would (replacing any other)."""
    c.cookies.delete(STEP_UP_COOKIE)
    c.cookies.set(STEP_UP_COOKIE, value, domain="testserver.local", path="/api")


def drop_grant(c: TestClient) -> None:
    c.cookies.delete(STEP_UP_COOKIE)


def audit_entries(c: TestClient, action: str) -> list[dict[str, Any]]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
        return [{"username": r.username, "detail": r.detail, "target_id": r.target_id} for r in rows]


def event_titles(c: TestClient, kind: str) -> list[str]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return [e.title for e in db.scalars(select(Event).where(Event.kind == kind).order_by(Event.id))]


# ---- The endpoint and the cookie ---------------------------------------------------------------------------


def test_step_up_with_password_sets_a_short_session_bound_cookie(admin: TestClient) -> None:
    assert admin.get("/api/auth/step-up").json() == {
        "active": False,
        "expires_at": None,
        "methods": ["password"],
        "minutes": 30,
    }

    r = step_up(admin)
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{STEP_UP_COOKIE}=")
    for part in ("HttpOnly", "Path=/api", "SameSite=strict", f"Max-Age={STEP_UP_DEFAULT_MINUTES * 60}"):
        assert part.lower() in cookie.lower(), part
    state = admin.get("/api/auth/step-up").json()
    assert state["active"] is True and state["expires_at"] == r.json()["expires_at"]
    assert [a["detail"] for a in audit_entries(admin, "auth.step_up")] == [{"method": "password"}]


def test_step_up_body_rules_and_wrong_password(admin: TestClient) -> None:
    assert admin.post("/api/auth/step-up", json={}).status_code == 422
    both = {"password": DEV_ADMIN_PASSWORD, "totp_code": "123456"}
    assert admin.post("/api/auth/step-up", json=both).status_code == 422
    r = admin.post("/api/auth/step-up", json={"totp_code": "123456"})
    assert r.status_code == 400 and r.json()["code"] == "totp_not_enabled"
    r = step_up(admin, "not-my-password")
    assert r.status_code == 400 and r.json()["code"] == "wrong_password"
    assert STEP_UP_COOKIE not in r.headers.get("set-cookie", "")
    assert not active(admin)
    assert audit_entries(admin, "auth.step_up_denied")[-1]["detail"] == {
        "method": "password",
        "reason": "wrong_password",
    }


def test_wrong_step_up_passwords_share_the_login_lockout(admin: TestClient) -> None:
    for _ in range(5):
        assert step_up(admin, "wrong-password-1").status_code == 400
    r = step_up(admin)
    assert r.status_code == 429 and r.json()["code"] == "too_many_attempts" and "Retry-After" in r.headers
    # The same counter as sign-ins from this browser.
    assert login(admin).status_code == 429
    assert audit_entries(admin, "auth.step_up_locked")


def test_grant_is_bound_to_the_session(admin: TestClient) -> None:
    assert step_up(admin).status_code == 200
    grant = get_grant(admin)

    # Copied into another browser that is signed in as the same user: not valid there (another session).
    other = new_client(admin)
    assert login(other).status_code == 200
    set_grant(other, grant)
    assert not active(other)
    assert active(admin)  # the other sign-in didn't end this session

    # A new sign-in in this browser replaces the session: the old grant no longer fits.
    assert login(admin).status_code == 200
    set_grant(admin, grant)
    assert not active(admin)

    # Logout ends it and deletes the cookie.
    assert step_up(admin).status_code == 200
    grant = get_grant(admin)
    r = admin.post("/api/auth/logout")
    assert r.status_code == 204 and f"{STEP_UP_COOKIE}=" in r.headers.get("set-cookie", "")
    assert login(admin).status_code == 200
    set_grant(admin, grant)
    assert not active(admin)


def test_grant_dies_with_a_password_change(admin: TestClient) -> None:
    c = staff_client(admin, "stepstaff", ["devices.view"], {"all": True})
    assert step_up(c, STAFF_PASSWORD).status_code == 200
    grant = get_grant(c)
    r = c.post(
        "/api/auth/change-password", json={"current_password": STAFF_PASSWORD, "new_password": "staff-password-3"}
    )
    assert r.status_code == 204 and f"{STEP_UP_COOKIE}=" in r.headers.get("set-cookie", "")
    assert not active(c)
    set_grant(c, grant)  # even when the browser kept it
    assert not active(c)


def test_expired_or_forged_grants_are_refused(admin: TestClient) -> None:
    me = admin.get("/api/auth/me").json()
    session = admin.cookies.get(COOKIE_NAME)
    assert session
    settings = admin.app.state.settings  # type: ignore[attr-defined]
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        user = db.get(User, me["id"])
        assert user is not None
        sv = user.session_version
    past = utcnow() - timedelta(minutes=STEP_UP_DEFAULT_MINUTES, seconds=5)
    set_grant(admin, make_step_up_token(settings, me["id"], sv, session, now=past)[0])
    assert not active(admin)
    set_grant(admin, make_step_up_token(settings, me["id"], sv, session)[0])
    assert active(admin)
    # The session cookie itself is no grant; a grant for another user or an old session_version doesn't count.
    set_grant(admin, session)
    assert not active(admin)
    set_grant(admin, make_step_up_token(settings, me["id"] + 1, sv, session)[0])
    assert not active(admin)
    set_grant(admin, make_step_up_token(settings, me["id"], sv - 1, session)[0])
    assert not active(admin)


def test_super_admin_with_2fa_can_use_a_code_once(admin: TestClient) -> None:
    secret = admin.post("/api/auth/totp/setup").json()["secret"]
    totp = pyotp.TOTP(secret)
    assert admin.post("/api/auth/totp/enable", json={"code": totp.now()}).status_code == 204
    # With 2FA on, the code is required: the password alone no longer confirms (security review C16).
    assert admin.get("/api/auth/step-up").json()["methods"] == ["totp"]

    code = totp.now()
    r = admin.post("/api/auth/step-up", json={"totp_code": code})
    assert r.status_code == 200, r.text
    assert active(admin)
    assert audit_entries(admin, "auth.step_up")[-1]["detail"] == {"method": "totp"}
    # The same code again: refused (single use), and audited.
    r = admin.post("/api/auth/step-up", json={"totp_code": code})
    assert r.status_code == 400 and r.json()["code"] == "invalid_totp"
    assert audit_entries(admin, "auth.step_up_denied")[-1]["detail"] == {"method": "totp", "reason": "totp_reused"}
    assert admin.post("/api/auth/step-up", json={"totp_code": "000000"}).status_code == 400
    # The password alone is refused (and audited).
    r = step_up(admin)
    assert r.status_code == 400 and r.json()["code"] == "totp_required"
    assert audit_entries(admin, "auth.step_up_denied")[-1]["detail"] == {
        "method": "password",
        "reason": "totp_required",
    }


# ---- Super admin accounts (D2) --------------------------------------------------------------------------------


def _second_super_admin(admin: TestClient) -> dict[str, Any]:
    assert step_up(admin).status_code == 200
    boss = make_staff(admin, "boss2", [], {"all": True}, role="super_admin")
    drop_grant(admin)
    return boss


def test_creating_a_super_admin_needs_step_up_and_raises_an_event(admin: TestClient) -> None:
    body = {"username": "boss2", "role": "super_admin", "password": "long-enough-pass", "permissions": [], "scope": {}}
    r = admin.post("/api/users", json=body)
    assert r.status_code == 403 and r.json() == {
        "detail": "Confirm it's you: enter your password",
        "code": "step_up_required",
    }
    assert admin.get("/api/users").json()["total"] == 1
    # Staff accounts need no confirmation.
    make_staff(admin, "plain", ["devices.view"], {"all": True})
    assert event_titles(admin, "admin_account_changed") == []

    assert step_up(admin).status_code == 200
    assert admin.post("/api/users", json=body).status_code == 201
    assert event_titles(admin, "admin_account_changed") == ["Super admin admin created the super admin account boss2"]


def test_changing_the_other_super_admin_needs_step_up(admin: TestClient) -> None:
    boss = _second_super_admin(admin)
    url = f"/api/users/{boss['id']}"
    for body in ({"is_active": False}, {"role": "staff"}, {"full_name": "Someone Else"}, {"permissions": ["rdp.view"]}):
        r = admin.patch(url, json=body)
        assert r.status_code == 403 and r.json()["code"] == "step_up_required", body
    boss_now = next(u for u in admin.get("/api/users").json()["items"] if u["id"] == boss["id"])
    assert boss_now["is_active"] is True and boss_now["role"] == "super_admin"
    # Nothing really changes: no confirmation needed, no event.
    assert admin.patch(url, json={"full_name": boss["full_name"]}).status_code == 200
    assert len(event_titles(admin, "admin_account_changed")) == 1  # the creation

    assert step_up(admin).status_code == 200
    r = admin.patch(url, json={"designation": "Head of IT", "is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert (
        event_titles(admin, "admin_account_changed")[-1] == "Super admin admin changed boss2: deactivated, designation"
    )
    assert admin.patch(url, json={"is_active": True, "role": "staff"}).status_code == 200
    assert event_titles(admin, "admin_account_changed")[-1] == (
        "Super admin admin changed boss2: demoted to staff, reactivated"
    )
    recent = admin.get("/api/overview").json()["recent_events"]
    assert any(e["kind"] == "admin_account_changed" and e["severity"] == "warning" for e in recent)


def test_promoting_staff_and_own_edits(admin: TestClient) -> None:
    staff = make_staff(admin, "riya", ["devices.view"], {"all": True})
    r = admin.patch(f"/api/users/{staff['id']}", json={"role": "super_admin"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    # Staff edits need nothing extra.
    assert admin.patch(f"/api/users/{staff['id']}", json={"designation": "IT"}).status_code == 200
    # Your own name: no confirmation (it is not another super admin's account).
    me = admin.get("/api/auth/me").json()
    assert admin.patch(f"/api/users/{me['id']}", json={"full_name": "Pankaj"}).status_code == 200
    assert step_up(admin).status_code == 200
    assert admin.patch(f"/api/users/{staff['id']}", json={"role": "super_admin"}).status_code == 200
    assert event_titles(admin, "admin_account_changed") == ["Super admin admin changed riya: made super admin"]


def test_super_admin_password_reset_raises_an_event(admin: TestClient) -> None:
    boss = _second_super_admin(admin)
    staff = make_staff(admin, "kiran", ["devices.view"], {"all": True})
    body = {"new_password": "another-pass-99", "admin_password": DEV_ADMIN_PASSWORD}
    # Reset keeps its own password check (no grant needed).
    assert admin.post(f"/api/users/{staff['id']}/reset-password", json=body).status_code == 204
    assert admin.post(f"/api/users/{boss['id']}/reset-password", json=body).status_code == 204
    titles = event_titles(admin, "admin_account_changed")
    assert titles == [
        "Super admin admin created the super admin account boss2",
        "Super admin admin reset the password of the super admin boss2",
    ]


def test_the_second_super_admin_needs_it_too(admin: TestClient) -> None:
    _second_super_admin(admin)
    c = new_client(admin)
    assert login(c, "boss2", TEMP_PASSWORD).status_code == 200
    body = {"current_password": TEMP_PASSWORD, "new_password": "boss2-own-pass-1"}
    assert c.post("/api/auth/change-password", json=body).status_code == 204
    me = admin.get("/api/auth/me").json()
    r = c.patch(f"/api/users/{me['id']}", json={"is_active": False})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert step_up(c, "boss2-own-pass-1").status_code == 200
    assert c.patch(f"/api/users/{me['id']}", json={"designation": "Owner"}).status_code == 200
    assert event_titles(admin, "admin_account_changed")[-1] == "Super admin boss2 changed admin: designation"


# ---- Agent update actions push code to PCs --------------------------------------------------------------------


def test_agent_update_actions_need_step_up(admin: TestClient) -> None:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rollout = db.scalars(select(AgentRollout)).first()
        dev_id = db.scalar(select(AgentUpdateStatus.device_id))
        assert rollout is not None and dev_id is not None
        rid = rollout.id
    all_body = {"version": "0.2.0", "target": "all", "percent": 50}

    def needs(r: Any) -> None:
        assert r.status_code == 403 and r.json()["code"] == "step_up_required", r.text

    needs(admin.post("/api/agent-updates/rollouts", json=all_body))
    needs(admin.post(f"/api/agent-updates/devices/{dev_id}/reset-identity"))
    # Stopping code from going out never asks.
    assert admin.post(f"/api/agent-updates/rollouts/{rid}/pause").status_code == 200
    needs(admin.post(f"/api/agent-updates/rollouts/{rid}/resume"))

    assert step_up(admin).status_code == 200
    new = admin.post("/api/agent-updates/rollouts", json=all_body)
    assert new.status_code == 201
    assert admin.post(f"/api/agent-updates/rollouts/{rid}/resume").status_code == 200

    drop_grant(admin)
    new_id = new.json()["id"]
    # Narrowing is fine without; widening sends the version to more PCs.
    assert admin.patch(f"/api/agent-updates/rollouts/{new_id}", json={"percent": 25}).status_code == 200
    needs(admin.patch(f"/api/agent-updates/rollouts/{new_id}", json={"percent": 100}))
    assert step_up(admin).status_code == 200
    assert admin.patch(f"/api/agent-updates/rollouts/{new_id}", json={"percent": 100}).json()["percent"] == 100
    assert admin.post(f"/api/agent-updates/devices/{dev_id}/reset-identity").status_code == 204


def test_staff_get_forbidden_not_the_password_prompt(admin: TestClient) -> None:
    c = staff_client(admin, "updstaff", ["devices.view", "devices.manage"], {"all": True})
    for path in ("/api/agent-updates/rollouts", "/api/agent-updates/rollouts/1/resume"):
        r = c.post(path, json={"version": "0.2.0", "target": "all"})
        assert r.status_code == 403 and r.json()["code"] == "forbidden", path
    # Staff can confirm it's them too (Phase 2 control actions use it).
    assert step_up(c, STAFF_PASSWORD).status_code == 200
    assert active(c)


# ---- How long one confirmation lasts (Settings > Sign-in: 5, 15, 30 or 60 minutes) ---------------------------


def set_minutes(c: TestClient, minutes: Any) -> Any:
    assert step_up(c).status_code == 200
    return c.patch("/api/auth/options", json={"step_up_minutes": minutes})


def grant_seconds(c: TestClient) -> tuple[int, int]:
    """(Max-Age of the cookie, seconds until the token expires) of a fresh confirmation."""
    r = step_up(c)
    assert r.status_code == 200, r.text
    max_age = int(r.headers["set-cookie"].lower().split("max-age=")[1].split(";")[0])
    left = (datetime.fromisoformat(r.json()["expires_at"].replace("Z", "+00:00")) - utcnow()).total_seconds()
    return max_age, round(left)


def test_the_default_is_30_minutes(admin: TestClient) -> None:
    assert admin.get("/api/auth/options").json()["step_up_minutes"] == 30
    assert admin.get("/api/auth/step-up").json()["minutes"] == 30
    max_age, left = grant_seconds(admin)
    assert max_age == 30 * 60 and abs(left - 30 * 60) <= 5


@pytest.mark.parametrize("minutes", [5, 15, 30, 60])
def test_each_choice_sets_cookie_and_token_time(admin: TestClient, minutes: int) -> None:
    r = set_minutes(admin, minutes)
    assert r.status_code == 200 and r.json()["step_up_minutes"] == minutes
    assert admin.get("/api/auth/step-up").json()["minutes"] == minutes
    max_age, left = grant_seconds(admin)
    assert max_age == minutes * 60 and abs(left - minutes * 60) <= 5
    assert active(admin)


@pytest.mark.parametrize("bad", [0, 1, 10, 45, 61, 120, 300, "30", "soon", None])
def test_only_the_four_choices_are_accepted(admin: TestClient, bad: Any) -> None:
    if bad is None:  # nothing sent = nothing changed
        assert set_minutes(admin, None).json()["step_up_minutes"] == 30
        return
    assert set_minutes(admin, bad).status_code == 422
    assert admin.get("/api/auth/options").json()["step_up_minutes"] == 30
    assert audit_entries(admin, "auth.options") == []


def test_a_stored_value_outside_the_list_falls_back_to_30(admin: TestClient) -> None:
    for stored in (7, 600, "15", None, True):
        with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            set_setting(db, "auth.step_up_minutes", stored, None)
            db.commit()
        assert admin.get("/api/auth/step-up").json()["minutes"] == 30, stored
        assert grant_seconds(admin)[0] == 30 * 60
    assert [step_up_minutes(v) for v in (5, 15, 30, 60, 90, 0, -5, "5", 5.0, None)] == [
        5,
        15,
        30,
        60,
        30,
        30,
        30,
        30,
        30,
        30,
    ]


def test_the_server_never_issues_or_accepts_more_than_60_minutes(admin: TestClient) -> None:
    me = admin.get("/api/auth/me").json()
    session = admin.cookies.get(COOKIE_NAME)
    assert session
    settings = admin.app.state.settings  # type: ignore[attr-defined]
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        user = db.get(User, me["id"])
        assert user is not None
        sv = user.session_version
    _, exp = make_step_up_token(settings, me["id"], sv, session, minutes=24 * 60)
    assert round((exp - utcnow()).total_seconds()) <= 60 * 60 + 5
    # A token that carries a longer time (e.g. forged by an older build) is refused.
    claims = {"sub": str(me["id"]), "sv": sv, "sid": session_fingerprint(session, settings)}
    long_token = make_purpose_token(settings, "step-up", claims, timedelta(minutes=61))
    set_grant(admin, long_token)
    assert not active(admin)
    ok_token = make_purpose_token(settings, "step-up", claims, timedelta(minutes=60))
    set_grant(admin, ok_token)
    assert active(admin)


def test_changing_the_setting_needs_confirm_its_you_and_is_audited(admin: TestClient) -> None:
    r = admin.patch("/api/auth/options", json={"step_up_minutes": 60})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert set_minutes(admin, 60).status_code == 200
    assert audit_entries(admin, "auth.options")[-1]["detail"] == {"step_up_minutes": {"from": 30, "to": 60}}
    n = len(audit_entries(admin, "auth.options"))
    assert set_minutes(admin, 60).status_code == 200  # same value: nothing logged
    assert len(audit_entries(admin, "auth.options")) == n


def test_only_a_super_admin_changes_it(admin: TestClient) -> None:
    staff = staff_client(admin, "stepup.staff", ["devices.view"], {"all": True, "branch_ids": [], "room_ids": []})
    assert step_up(staff, STAFF_PASSWORD).status_code == 200
    r = staff.patch("/api/auth/options", json={"step_up_minutes": 60})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert new_client(admin).patch("/api/auth/options", json={"step_up_minutes": 60}).status_code == 401
    assert admin.get("/api/auth/options").json()["step_up_minutes"] == 30
    assert staff.get("/api/auth/step-up").json()["minutes"] == 30  # staff can read it for the dialog text


def test_a_change_does_not_stretch_a_grant_already_issued(admin: TestClient) -> None:
    assert set_minutes(admin, 5).status_code == 200
    assert step_up(admin).status_code == 200
    first = admin.get("/api/auth/step-up").json()["expires_at"]
    # A super admin raises it in another browser; this browser's cookie keeps its own end.
    other = new_client(admin)
    assert login(other).status_code == 200
    assert set_minutes(other, 60).status_code == 200
    assert admin.get("/api/auth/step-up").json()["expires_at"] == first
    me = admin.get("/api/auth/me").json()
    session = admin.cookies.get(COOKIE_NAME)
    assert session
    settings = admin.app.state.settings  # type: ignore[attr-defined]
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        user = db.get(User, me["id"])
        assert user is not None
        sv = user.session_version
    # With 5 minutes chosen, a grant issued 6 minutes ago is over, even though 60 is chosen now.
    past = utcnow() - timedelta(minutes=6)
    set_grant(admin, make_step_up_token(settings, me["id"], sv, session, now=past, minutes=5)[0])
    assert not active(admin)
    # And one chosen at 60 minutes, 59 minutes ago, still counts.
    past = utcnow() - timedelta(minutes=59)
    set_grant(admin, make_step_up_token(settings, me["id"], sv, session, now=past, minutes=60)[0])
    assert active(admin)


def test_signing_out_clears_the_cookie(admin: TestClient) -> None:
    assert set_minutes(admin, 60).status_code == 200
    r = admin.post("/api/auth/logout")
    assert r.status_code in (200, 204)
    assert f"{STEP_UP_COOKIE}=" in r.headers.get("set-cookie", "") or STEP_UP_COOKIE in str(r.headers.raw)
    assert admin.cookies.get(STEP_UP_COOKIE, path="/api") is None
