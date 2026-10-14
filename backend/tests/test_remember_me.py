"""The "Remember me on this computer" box on the sign-in page (user request 2026-10-05).

Unticked: the session cookie has no Max-Age (it ends when the browser closes) and the token lasts session_hours.
Ticked: a persistent cookie and a token of remember_days, marked `rem`. A super admin can turn the option off
(app setting auth.allow_remember): the box is hidden, the server ignores it and remembered sign-ins end."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pyotp
import pytest
from conftest import STAFF_PASSWORD, login, make_settings, new_client, staff_client
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.main import create_app
from app.models import AuditLog
from app.security import COOKIE_NAME, read_session_token

DAY = 86400


def session_cookie_header(r: Any) -> str:
    """The Set-Cookie header of the session cookie in a response."""
    cookies = [v for k, v in r.headers.multi_items() if k == "set-cookie"]
    return next(c for c in cookies if c.startswith(f"{COOKIE_NAME}="))


def claims(c: TestClient) -> dict[str, Any]:
    settings: Settings = c.app.state.settings  # type: ignore[attr-defined]
    payload = read_session_token(settings, c.cookies.get(COOKIE_NAME) or "")
    assert payload is not None
    return payload


def login_details(c: TestClient) -> list[Any]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "auth.login").order_by(AuditLog.id)).all()
        return [r.detail for r in rows]


def options_audit(c: TestClient) -> list[Any]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "auth.options").order_by(AuditLog.id)).all()
        return [(r.username, r.detail) for r in rows]


def set_allow_remember(admin: TestClient, on: bool) -> Any:
    assert admin.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    r = admin.patch("/api/auth/options", json={"allow_remember": on})
    assert r.status_code == 200, r.text
    return r.json()


# ---- The cookie and the token -------------------------------------------------------------------------------------


def test_without_remember_the_cookie_ends_with_the_browser(client: TestClient) -> None:
    r = login(client)
    assert r.status_code == 200, r.text
    header = session_cookie_header(r).lower()
    assert "max-age" not in header and "expires" not in header  # a browser-session cookie
    for part in ("httponly", "samesite=strict", "path=/"):
        assert part in header, part
    payload = claims(client)
    assert payload["exp"] - payload["iat"] == 12 * 3600  # session_hours
    assert "rem" not in payload
    assert login_details(client) == [{"remember": False}]
    assert client.get("/api/auth/me").status_code == 200


def test_with_remember_the_cookie_and_token_last_remember_days(client: TestClient) -> None:
    r = login(client, remember=True)
    assert r.status_code == 200, r.text
    header = session_cookie_header(r).lower()
    assert f"max-age={7 * DAY}" in header
    for part in ("httponly", "samesite=strict", "path=/"):
        assert part in header, part
    payload = claims(client)
    assert payload["exp"] - payload["iat"] == 7 * DAY
    assert payload["rem"] is True
    assert login_details(client) == [{"remember": True}]
    assert client.get("/api/auth/me").status_code == 200


def test_remember_days_comes_from_the_setting(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path, remember_days=3))
    with TestClient(app, base_url="http://testserver") as c:
        r = login(c, remember=True)
        assert f"max-age={3 * DAY}" in session_cookie_header(r).lower()
        payload = claims(c)
        assert payload["exp"] - payload["iat"] == 3 * DAY
        assert c.get("/api/auth/options").json() == {
            "allow_remember": True,
            "remember_days": 3,
            "session_hours": 12,
            "remember_idle_days": 3,
            "step_up_minutes": 30,
        }


@pytest.mark.parametrize("days", [0, 31, -1])
def test_remember_days_must_be_1_to_30(tmp_path: Path, days: int) -> None:
    with pytest.raises(ValidationError):
        make_settings(tmp_path, remember_days=days)


def test_the_2fa_step_keeps_remember(admin: TestClient) -> None:
    secret = admin.post("/api/auth/totp/setup").json()["secret"]
    totp = pyotp.TOTP(secret)
    assert admin.post("/api/auth/totp/enable", json={"code": totp.now()}).status_code == 204

    c = new_client(admin)
    first = login(c, remember=True)  # the password step
    assert first.status_code == 401 and first.json()["code"] == "totp_required"
    assert COOKIE_NAME not in first.headers.get("set-cookie", "")
    r = login(c, totp_code=totp.now(), remember=True)  # the 2FA step sends it again
    assert r.status_code == 200, r.text
    assert f"max-age={7 * DAY}" in session_cookie_header(r).lower()
    assert claims(c)["rem"] is True
    assert login_details(c)[-1] == {"remember": True}


def test_a_password_change_keeps_the_kind_of_session(client: TestClient) -> None:
    remembered = new_client(client)
    assert login(remembered, remember=True).status_code == 200
    body = {"current_password": DEV_ADMIN_PASSWORD, "new_password": "new-password-123"}
    r = remembered.post("/api/auth/change-password", json=body)
    assert r.status_code == 204
    assert f"max-age={7 * DAY}" in session_cookie_header(r).lower()
    assert claims(remembered)["rem"] is True

    plain = new_client(client)
    assert login(plain, "admin", "new-password-123").status_code == 200
    body = {"current_password": "new-password-123", "new_password": "newer-password-456"}
    r = plain.post("/api/auth/change-password", json=body)
    assert r.status_code == 204
    assert "max-age" not in session_cookie_header(r).lower()
    assert "rem" not in claims(plain)


def test_logout_and_password_change_end_remembered_sessions(client: TestClient) -> None:
    remembered = new_client(client)
    assert login(remembered, remember=True).status_code == 200
    token = remembered.cookies.get(COOKIE_NAME)
    assert login(client).status_code == 200
    assert client.post("/api/auth/logout").status_code == 204  # logout ends every session of the user
    stolen = new_client(client)
    stolen.cookies.set(COOKIE_NAME, token or "")
    assert stolen.get("/api/auth/me").status_code == 401

    again = new_client(client)
    assert login(again, remember=True).status_code == 200
    token = again.cookies.get(COOKIE_NAME)
    other = new_client(client)
    assert login(other).status_code == 200
    body = {"current_password": DEV_ADMIN_PASSWORD, "new_password": "new-password-123"}
    assert other.post("/api/auth/change-password", json=body).status_code == 204
    stolen = new_client(client)
    stolen.cookies.set(COOKIE_NAME, token or "")
    assert stolen.get("/api/auth/me").status_code == 401


def test_a_remembered_session_still_needs_step_up(client: TestClient) -> None:
    assert login(client, remember=True).status_code == 200
    r = client.patch("/api/auth/options", json={"allow_remember": False})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"


# ---- The option (super admins) --------------------------------------------------------------------------------------


def test_options_are_public_and_default_on(client: TestClient) -> None:
    r = client.get("/api/auth/options")  # no session
    assert r.status_code == 200
    assert r.json() == {
        "allow_remember": True,
        "remember_days": 7,
        "session_hours": 12,
        "remember_idle_days": 3,
        "step_up_minutes": 30,
    }


def test_turning_it_off_hides_and_ignores_remember(admin: TestClient) -> None:
    assert set_allow_remember(admin, False) == {
        "allow_remember": False,
        "remember_days": 7,
        "session_hours": 12,
        "remember_idle_days": 3,
        "step_up_minutes": 30,
    }
    assert options_audit(admin) == [("admin", {"allow_remember": {"from": True, "to": False}})]
    assert new_client(admin).get("/api/auth/options").json()["allow_remember"] is False  # the page hides the box

    c = new_client(admin)
    r = login(c, remember=True)
    assert r.status_code == 200
    assert "max-age" not in session_cookie_header(r).lower()
    assert "rem" not in claims(c)
    assert login_details(c)[-1] == {"remember": False}
    assert c.get("/api/auth/me").status_code == 200

    # Saving the same value again changes nothing and logs nothing.
    set_allow_remember(admin, False)
    assert len(options_audit(admin)) == 1
    assert set_allow_remember(admin, True)["allow_remember"] is True
    assert options_audit(admin)[-1] == ("admin", {"allow_remember": {"from": False, "to": True}})
    r = login(new_client(admin), remember=True)
    assert f"max-age={7 * DAY}" in session_cookie_header(r).lower()


def test_turning_it_off_ends_remembered_sign_ins(admin: TestClient) -> None:
    remembered = new_client(admin)
    assert login(remembered, remember=True).status_code == 200
    plain = new_client(admin)
    assert login(plain).status_code == 200
    assert remembered.get("/api/auth/me").status_code == 200

    set_allow_remember(admin, False)
    r = remembered.get("/api/auth/me")
    assert r.status_code == 401 and r.json()["code"] == "not_authenticated"
    assert plain.get("/api/auth/me").status_code == 200
    assert admin.get("/api/auth/me").status_code == 200  # the admin's own sign-in was not remembered


def test_only_a_super_admin_changes_it(admin: TestClient) -> None:
    staff = staff_client(admin, "remember.staff", ["devices.view"], {"all": True, "branch_ids": [], "room_ids": []})
    assert staff.post("/api/auth/step-up", json={"password": STAFF_PASSWORD}).status_code == 200
    r = staff.patch("/api/auth/options", json={"allow_remember": False})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert new_client(admin).patch("/api/auth/options", json={"allow_remember": False}).status_code == 401
    assert admin.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    assert admin.patch("/api/auth/options", json={"allow_remember": "maybe"}).status_code == 422
    assert admin.get("/api/auth/options").json()["allow_remember"] is True
    assert options_audit(admin) == []
