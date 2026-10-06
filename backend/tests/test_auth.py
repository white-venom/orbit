from __future__ import annotations

import time

import pyotp
from conftest import login, new_client
from fastapi.testclient import TestClient

from app.security import COOKIE_NAME


def test_login_me_logout(client: TestClient) -> None:
    r = login(client)
    assert r.status_code == 200
    user = r.json()["user"]
    assert user["username"] == "admin"
    assert user["role"] == "super_admin"
    assert "firewall.control" in user["permissions"]
    assert user["scope"] == {"all": True, "branch_ids": [], "room_ids": []}
    assert COOKIE_NAME in r.headers["set-cookie"]
    assert "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=strict" in r.headers["set-cookie"].lower()

    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["last_login_at"] is not None

    assert client.post("/api/auth/logout").status_code == 204
    r = client.get("/api/auth/me")
    assert r.status_code == 401
    assert r.json()["code"] == "not_authenticated"


def test_old_cookie_is_invalid_after_logout(client: TestClient) -> None:
    login(client)
    token = client.cookies.get(COOKIE_NAME)
    client.post("/api/auth/logout")
    other = new_client(client)
    other.cookies.set(COOKIE_NAME, token)
    assert other.get("/api/auth/me").status_code == 401


def test_bad_login(client: TestClient) -> None:
    r = login(client, "admin", "wrong-password")
    assert r.status_code == 401
    assert r.json() == {"detail": "Wrong username or password", "code": "invalid_credentials"}
    r = login(client, "nobody", "whatever-password")
    assert r.json()["code"] == "invalid_credentials"


def test_requires_session(client: TestClient) -> None:
    for path in ["/api/overview", "/api/devices", "/api/tree", "/api/users"]:
        r = client.get(path)
        assert r.status_code == 401
        assert r.json()["code"] == "not_authenticated"
    assert client.get("/api/health").status_code == 200


def test_lockout_after_five_failures(client: TestClient) -> None:
    for _ in range(5):
        assert login(client, "admin", "bad-password").status_code == 401
    r = login(client)  # even the right password is refused while locked
    assert r.status_code == 429
    assert r.json()["code"] == "too_many_attempts"
    assert "Retry-After" in r.headers
    # Different username is not locked.
    assert login(client, "someone", "x").json()["code"] == "invalid_credentials"


def test_failed_and_successful_logins_are_audited(client: TestClient) -> None:
    login(client, "admin", "bad-password")
    login(client)
    items = client.get("/api/audit?action=auth").json()["items"]
    actions = [i["action"] for i in items]
    assert "auth.login_failed" in actions
    assert "auth.login" in actions
    # The filter box matches any part of the key: "login" (what a person types) finds both.
    by_word = {i["action"] for i in client.get("/api/audit?action=login").json()["items"]}
    assert {"auth.login", "auth.login_failed"} <= by_word
    assert all("login" in a for a in by_word)


def test_totp_flow(admin: TestClient) -> None:
    setup = admin.post("/api/auth/totp/setup").json()
    assert setup["otpauth_uri"].startswith("otpauth://totp/")
    totp = pyotp.TOTP(setup["secret"])
    assert admin.get("/api/auth/me").json()["totp_enabled"] is False

    bad = admin.post("/api/auth/totp/enable", json={"code": "000000" if totp.now() != "000000" else "111111"})
    assert bad.status_code == 400
    assert admin.post("/api/auth/totp/enable", json={"code": totp.now()}).status_code == 204
    assert admin.get("/api/auth/me").json()["totp_enabled"] is True

    c = new_client(admin)
    r = login(c)
    assert r.status_code == 401
    assert r.json()["code"] == "totp_required"
    wrong = "123456" if totp.now() != "123456" else "654321"
    r = login(c, totp_code=wrong)
    assert r.status_code == 401
    assert r.json()["code"] == "invalid_totp"
    r = login(c, totp_code=totp.now())
    assert r.status_code == 200

    # Turning it off needs the password and a fresh code (the sign-in used the current one).
    next_code = totp.at(time.time() + 30)
    assert c.post("/api/auth/totp/disable", json={"password": "nope-nope-nope", "code": next_code}).status_code == 400
    r = c.post("/api/auth/totp/disable", json={"password": "orbit-admin-123"})
    assert r.status_code == 400 and r.json()["code"] == "invalid_totp"
    assert c.get("/api/auth/me").json()["totp_enabled"] is True
    r = c.post("/api/auth/totp/disable", json={"password": "orbit-admin-123", "code": next_code})
    assert r.status_code == 204, r.text
    assert login(new_client(admin)).status_code == 200


def test_change_password(admin: TestClient) -> None:
    r = admin.post(
        "/api/auth/change-password", json={"current_password": "wrong-wrong", "new_password": "new-password-123"}
    )
    assert r.status_code == 400
    r = admin.post("/api/auth/change-password", json={"current_password": "orbit-admin-123", "new_password": "short"})
    assert r.status_code == 422
    assert r.json()["code"] == "validation_error"
    r = admin.post(
        "/api/auth/change-password", json={"current_password": "orbit-admin-123", "new_password": "new-password-123"}
    )
    assert r.status_code == 204
    assert admin.get("/api/auth/me").status_code == 200  # this browser stays logged in
    c = new_client(admin)
    assert login(c).status_code == 401
    assert login(c, "admin", "new-password-123").status_code == 200
