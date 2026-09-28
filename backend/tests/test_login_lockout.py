"""Login lockout with known-browser cookies (security review 2026-09-28).

Behind VirtualBox NAT every browser reaches Orbit from the same IP, so a plain username + IP lockout would let
anyone on the LAN keep a super admin locked out. A browser that logged in before has its own failure counter."""

from __future__ import annotations

from datetime import timedelta

from conftest import STAFF_PASSWORD, login, new_client, staff_client
from fastapi.testclient import TestClient

from app.security import (
    COOKIE_NAME,
    DEVICE_COOKIE,
    DEVICE_PURPOSE,
    LoginLimiter,
    make_device_token,
    make_purpose_token,
    make_session_token,
    read_device_nonce,
)
from app.timeutil import utcnow


def _lock_out(c: TestClient, username: str = "admin") -> None:
    for _ in range(5):
        assert login(c, username, "wrong-password-1").status_code == 401
    assert login(c, username, "wrong-password-1").status_code == 429


def test_login_sets_a_known_browser_cookie(client: TestClient) -> None:
    r = login(client)
    assert r.status_code == 200
    cookies = [v for k, v in r.headers.multi_items() if k == "set-cookie"]
    device = next(c for c in cookies if c.startswith(f"{DEVICE_COOKIE}="))
    low = device.lower()
    assert "httponly" in low and "samesite=strict" in low and "path=/api" in low
    assert "max-age=15552000" in low  # 180 days
    # Logout ends the session but keeps the known-browser cookie.
    first = client.cookies.get(DEVICE_COOKIE)
    assert client.post("/api/auth/logout").status_code == 204
    assert client.cookies.get(DEVICE_COOKIE) == first
    # The next login keeps the browser's nonce (one counter per browser, not one per login).
    login(client)
    settings = client.app.state.settings  # type: ignore[attr-defined]
    assert read_device_nonce(settings, client.cookies.get(DEVICE_COOKIE), "admin") == read_device_nonce(
        settings, first, "admin"
    )


def test_known_browser_is_not_locked_out_by_others(admin: TestClient) -> None:
    assert admin.post("/api/auth/logout").status_code == 204  # logged out, known-browser cookie kept
    attacker = new_client(admin)
    _lock_out(attacker)
    # Any unknown browser is locked for this username, even with the right password...
    assert login(new_client(admin)).status_code == 429
    # ...but the admin's own browser still logs in.
    r = login(admin)
    assert r.status_code == 200, r.text
    items = admin.get("/api/audit", params={"action": "auth.login_locked"}).json()["items"]
    assert items and items[0]["detail"]["known_browser"] is False


def test_known_browser_has_its_own_lock(admin: TestClient) -> None:
    _lock_out(admin)
    r = login(admin)
    assert r.status_code == 429
    # Wrong passwords from the known browser don't lock other browsers.
    assert login(new_client(admin)).status_code == 200
    items = admin.get("/api/audit", params={"action": "auth.login_locked"}).json()["items"]
    assert items and items[0]["detail"]["known_browser"] is True


def test_cookie_is_bound_to_the_username(admin: TestClient) -> None:
    staff = staff_client(admin, "staff1", ["devices.view"], {"all": True})
    assert staff.post("/api/auth/logout").status_code == 204
    _lock_out(new_client(admin), "staff1")
    # The admin's known-browser cookie doesn't open staff1's lock...
    assert login(admin, "staff1", STAFF_PASSWORD).status_code == 429
    # ...staff1's own browser does.
    assert login(staff, "staff1", STAFF_PASSWORD).status_code == 200


def test_forged_expired_or_wrong_purpose_cookies_count_as_unknown(admin: TestClient) -> None:
    settings = admin.app.state.settings  # type: ignore[attr-defined]
    nonce = "0" * 32
    expired = make_purpose_token(
        settings,
        DEVICE_PURPOSE,
        {"usr": "admin", "nonce": nonce},
        timedelta(days=1),
        now=utcnow() - timedelta(days=3),
    )
    other_key = make_device_token(
        settings.model_copy(update={"secret_key": "another-secret-key-long-enough-1234"}), "admin"
    )
    session = make_session_token(settings, 1, 1)
    bad_nonce = make_device_token(settings, "admin", nonce="not-hex")
    for token in (expired, other_key, session, bad_nonce, "garbage"):
        assert read_device_nonce(settings, token, "admin") is None, token

    _lock_out(new_client(admin))
    for token in (expired, other_key, session, bad_nonce):
        c = new_client(admin)
        c.cookies.set(DEVICE_COOKIE, token)
        assert login(c).status_code == 429
    # A known-browser cookie can never be used as a session.
    c = new_client(admin)
    c.cookies.set(COOKIE_NAME, make_device_token(settings, "admin"))
    assert c.get("/api/auth/me").status_code == 401


def test_limiter_memory_stays_bounded() -> None:
    lim = LoginLimiter(max_failures=5, lock_seconds=300)
    lim.MAX_KEYS = 50
    for _ in range(5):
        lim.failure("victim", "10.0.2.2")
    assert lim.locked_for("victim", "10.0.2.2") > 0
    # Old failures (e.g. a flood of random usernames) are dropped; a running lock is kept.
    lim._failures.update({(f"user{i}", "10.0.2.2"): [-1000.0] for i in range(200)})
    lim.failure("one-more", "10.0.2.2")
    assert len(lim._failures) < 50
    assert lim.locked_for("victim", "10.0.2.2") > 0
