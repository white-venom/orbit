"""Security review 5 Oct 2026, C16 and C17.

C17: a "Remember me" sign-in also ends after auth.remember_idle_days (default 3) without a request. The token carries
its last use (`lu`); the server renews the cookie with a new last use at most once an hour, with the same sign-in id,
start and end, so the remember_days maximum (7) still holds and a step-up grant survives the renewal.

C16: with 2-step verification on, "Confirm it's you" needs the code (the password alone is refused), resetting
someone's password needs that confirmation too, and turning 2FA off needs the password and a current code."""

from __future__ import annotations

import time
from typing import Any

import jwt
import pyotp
import pytest
from conftest import login, make_staff, new_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.models import AuditLog
from app.security import COOKIE_NAME, JWT_ALG, STEP_UP_COOKIE, read_session_token

DAY = 86400
HOUR = 3600


def settings_of(c: TestClient) -> Settings:
    return c.app.state.settings  # type: ignore[attr-defined,no-any-return]


def claims(c: TestClient) -> dict[str, Any]:
    payload = read_session_token(settings_of(c), c.cookies.get(COOKIE_NAME) or "")
    assert payload is not None
    return payload


def forge(c: TestClient, **changes: Any) -> str:
    """The client's own session token with some claims changed (signed with the test key, as the server would)."""
    payload = {**claims(c), **changes}
    for key in [k for k, v in payload.items() if v is None]:
        del payload[key]
    return jwt.encode(payload, settings_of(c).secret_key, algorithm=JWT_ALG)


def put_session(c: TestClient, token: str) -> None:
    c.cookies.delete(COOKIE_NAME)
    c.cookies.set(COOKIE_NAME, token, domain="testserver.local", path="/")


def session_cookies(r: Any) -> list[str]:
    return [v for k, v in r.headers.multi_items() if k == "set-cookie" and v.startswith(f"{COOKIE_NAME}=")]


def token_of(header: str) -> str:
    return header.split(";", 1)[0].split("=", 1)[1]


def audit_details(c: TestClient, action: str) -> list[Any]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return [r.detail for r in db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))]


def remembered(admin: TestClient) -> TestClient:
    c = new_client(admin)
    assert login(c, remember=True).status_code == 200
    return c


def set_options(admin: TestClient, body: dict[str, Any]) -> Any:
    assert admin.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    return admin.patch("/api/auth/options", json=body)


# ---- C17: idle timeout of remembered sign-ins ---------------------------------------------------------------------


def test_a_remembered_token_starts_with_its_last_use(admin: TestClient) -> None:
    c = remembered(admin)
    payload = claims(c)
    assert payload["lu"] == payload["iat"] and payload["exp"] - payload["iat"] == 7 * DAY
    r = c.get("/api/auth/me")
    assert r.status_code == 200 and session_cookies(r) == []  # used just now: no renewal
    assert c.get("/api/auth/options").json()["remember_idle_days"] == 3


def test_use_renews_the_last_use_but_never_the_end(admin: TestClient) -> None:
    c = remembered(admin)
    before = claims(c)
    put_session(c, forge(c, lu=int(time.time()) - 2 * DAY))
    r = c.get("/api/auth/me")
    assert r.status_code == 200
    [header] = session_cookies(r)
    lowered = header.lower()
    for part in ("httponly", "samesite=strict", "path=/"):
        assert part in lowered, part
    after = read_session_token(settings_of(c), token_of(header))
    assert after is not None
    assert abs(after["lu"] - time.time()) < 5
    for key in ("sub", "sv", "iat", "exp", "jti", "rem"):
        assert after[key] == before[key], key  # same sign-in, same 7-day end
    max_age = int(lowered.split("max-age=", 1)[1].split(";", 1)[0])
    assert abs(max_age - (before["exp"] - time.time())) < 5  # the cookie never outlives the token
    put_session(c, token_of(header))
    assert c.get("/api/auth/me").status_code == 200


def test_a_remembered_sign_in_ends_after_the_idle_days(admin: TestClient) -> None:
    c = remembered(admin)
    put_session(c, forge(c, lu=int(time.time()) - 3 * DAY - 60))
    r = c.get("/api/auth/me")
    assert r.status_code == 401 and r.json()["code"] == "not_authenticated"
    assert session_cookies(r) == []


def test_older_tokens_without_last_use_count_from_the_sign_in(admin: TestClient) -> None:
    c = remembered(admin)
    now = int(time.time())
    put_session(c, forge(c, lu=None, iat=now - 4 * DAY))
    assert c.get("/api/auth/me").status_code == 401
    put_session(c, forge(c, lu=None, iat=now - 2 * DAY))
    r = c.get("/api/auth/me")
    assert r.status_code == 200 and len(session_cookies(r)) == 1


def test_sessions_without_remember_have_no_idle_rule(admin: TestClient) -> None:
    c = new_client(admin)
    assert login(c).status_code == 200
    assert "rem" not in claims(c) and "lu" not in claims(c)
    put_session(c, forge(c, lu=int(time.time()) - 20 * DAY))  # ignored without `rem`
    r = c.get("/api/auth/me")
    assert r.status_code == 200 and session_cookies(r) == []


def test_the_idle_days_are_a_super_admin_setting(admin: TestClient) -> None:
    r = set_options(admin, {"remember_idle_days": 1})
    assert r.status_code == 200, r.text
    assert r.json()["remember_idle_days"] == 1 and r.json()["allow_remember"] is True
    assert audit_details(admin, "auth.options")[-1] == {"remember_idle_days": {"from": 3, "to": 1}}
    assert new_client(admin).get("/api/auth/options").json()["remember_idle_days"] == 1

    c = remembered(admin)
    put_session(c, forge(c, lu=int(time.time()) - 2 * DAY))
    assert c.get("/api/auth/me").status_code == 401

    for bad in (0, 31, "soon"):
        assert set_options(admin, {"remember_idle_days": bad}).status_code == 422
    # The same value again changes nothing and logs nothing.
    count = len(audit_details(admin, "auth.options"))
    assert set_options(admin, {"remember_idle_days": 1}).status_code == 200
    assert len(audit_details(admin, "auth.options")) == count


def test_a_step_up_grant_survives_the_renewal(admin: TestClient) -> None:
    c = remembered(admin)
    assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    put_session(c, forge(c, lu=int(time.time()) - 2 * HOUR))  # another cookie string, same sign-in
    r = c.get("/api/auth/step-up")
    assert r.json()["active"] is True
    [header] = session_cookies(r)  # renewed in the same response
    put_session(c, token_of(header))
    assert c.get("/api/auth/step-up").json()["active"] is True
    # A grant still never moves to another sign-in of the same user.
    other = remembered(admin)
    other.cookies.set(
        STEP_UP_COOKIE, c.cookies.get(STEP_UP_COOKIE, path="/api") or "", domain="testserver.local", path="/api"
    )
    assert other.get("/api/auth/step-up").json()["active"] is False


def test_logout_is_not_undone_by_a_renewal(admin: TestClient) -> None:
    c = remembered(admin)
    put_session(c, forge(c, lu=int(time.time()) - 2 * HOUR))
    r = c.post("/api/auth/logout")
    assert r.status_code == 204
    [header] = session_cookies(r)  # only the deletion, no renewed cookie after it
    assert token_of(header) in ("", '""')


# ---- C16: 2FA guards "Confirm it's you", password resets and turning 2FA off --------------------------------------


@pytest.fixture
def with_2fa(admin: TestClient) -> pyotp.TOTP:
    secret = admin.post("/api/auth/totp/setup").json()["secret"]
    totp = pyotp.TOTP(secret)
    assert admin.post("/api/auth/totp/enable", json={"code": totp.now()}).status_code == 204
    return totp


def test_step_up_needs_the_code_when_2fa_is_on(admin: TestClient, with_2fa: pyotp.TOTP) -> None:
    assert admin.get("/api/auth/step-up").json()["methods"] == ["totp"]
    r = admin.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD})
    assert r.status_code == 400 and r.json()["code"] == "totp_required"
    assert STEP_UP_COOKIE not in r.headers.get("set-cookie", "")
    assert admin.post("/api/auth/step-up", json={"totp_code": with_2fa.now()}).status_code == 200


def test_reset_password_needs_the_code_when_2fa_is_on(admin: TestClient, with_2fa: pyotp.TOTP) -> None:
    staff = make_staff(admin, "reset.me", ["devices.view"], {"all": True})
    body = {"new_password": "reset-password-9", "admin_password": DEV_ADMIN_PASSWORD}
    admin.cookies.delete(STEP_UP_COOKIE)
    r = admin.post(f"/api/users/{staff['id']}/reset-password", json=body)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert admin.post("/api/auth/step-up", json={"totp_code": with_2fa.now()}).status_code == 200
    r = admin.post(f"/api/users/{staff['id']}/reset-password", json=body)
    assert r.status_code == 204, r.text
    # The password is still checked on top of the code.
    body["admin_password"] = "not-my-password"
    assert admin.post(f"/api/users/{staff['id']}/reset-password", json=body).status_code == 400


def test_turning_2fa_off_needs_password_and_code(admin: TestClient, with_2fa: pyotp.TOTP) -> None:
    code = with_2fa.at(time.time() + 30)  # the enable step used the current one
    r = admin.post("/api/auth/totp/disable", json={"password": DEV_ADMIN_PASSWORD})
    assert r.status_code == 400 and r.json()["code"] == "invalid_totp"
    r = admin.post(
        "/api/auth/totp/disable",
        json={"password": DEV_ADMIN_PASSWORD, "code": "000000" if code != "000000" else "111111"},
    )
    assert r.status_code == 400 and r.json()["code"] == "invalid_totp"
    r = admin.post("/api/auth/totp/disable", json={"password": "wrong-password-1", "code": code})
    assert r.status_code == 400 and r.json()["code"] == "wrong_password"
    assert admin.get("/api/auth/me").json()["totp_enabled"] is True
    assert [d["reason"] for d in audit_details(admin, "auth.totp_disable_denied")] == [
        "invalid_totp",
        "invalid_totp",
        "wrong_password",
    ]
    assert admin.post("/api/auth/totp/disable", json={"password": DEV_ADMIN_PASSWORD, "code": code}).status_code == 204
    assert admin.get("/api/auth/me").json()["totp_enabled"] is False
