"""Regression tests for the 2026-09-25 security review: temporary passwords, step-up lockout, TOTP replay,
CSRF/origin checks, security headers, scope escalation through writes and firewall credential handling."""

from __future__ import annotations

from pathlib import Path

import jwt
import pyotp
import pytest
from conftest import (
    branch_id,
    db_url_for,
    login,
    make_settings,
    make_staff,
    new_client,
    room_id,
    staff_client,
)
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from app.bootstrap import DEV_ADMIN_PASSWORD, DEV_SECRET, InsecureConfigError, ensure_admin, warn_insecure
from app.db import Base, make_engine, make_sessionmaker, run_migrations
from app.discovery import expand_targets
from app.main import create_app
from app.models import Firewall, User
from app.security import COOKIE_NAME

# ---- temporary passwords ------------------------------------------------------------------


def test_new_user_must_change_temporary_password(admin: TestClient) -> None:
    make_staff(admin, "temp1", ["devices.view"], {"all": True})
    c = new_client(admin)
    r = login(c, "temp1", "staff-password-1")
    assert r.status_code == 200
    assert r.json()["user"]["must_change_password"] is True
    assert c.get("/api/auth/me").json()["must_change_password"] is True

    for method, path in (("get", "/api/overview"), ("get", "/api/devices"), ("post", "/api/auth/totp/setup")):
        r = getattr(c, method)(path)
        assert r.status_code == 403, path
        assert r.json()["code"] == "password_change_required"

    same = {"current_password": "staff-password-1", "new_password": "staff-password-1"}
    r = c.post("/api/auth/change-password", json=same)
    assert r.status_code == 400 and r.json()["code"] == "same_password"

    ok = {"current_password": "staff-password-1", "new_password": "my-own-password-1"}
    assert c.post("/api/auth/change-password", json=ok).status_code == 204
    assert c.get("/api/auth/me").json()["must_change_password"] is False
    assert c.get("/api/devices").status_code == 200

    items = admin.get("/api/audit", params={"action": "auth.change_password"}).json()["items"]
    assert items[0]["detail"] == {"was_temporary": True}


def test_reset_password_is_temporary_and_logout_allowed(admin: TestClient) -> None:
    u = make_staff(admin, "temp2", ["devices.view"], {"all": True})
    body = {"new_password": "reset-password-9", "admin_password": DEV_ADMIN_PASSWORD}
    assert admin.post(f"/api/users/{u['id']}/reset-password", json=body).status_code == 204
    listed = {x["username"]: x for x in admin.get("/api/users").json()["items"]}
    assert listed["temp2"]["must_change_password"] is True
    c = new_client(admin)
    assert login(c, "temp2", "reset-password-9").json()["user"]["must_change_password"] is True
    assert c.get("/api/tree").json()["code"] == "password_change_required"
    assert c.post("/api/auth/logout").status_code == 204


def test_bootstrap_admin_flag_only_outside_demo(tmp_path: Path) -> None:
    for source, expected in (("demo", False), ("zabbix", True)):
        settings = make_settings(tmp_path, database_url=db_url_for(tmp_path, f"{source}.db"), data_source=source)
        engine = make_engine(settings.database_url)
        Base.metadata.create_all(engine)
        with make_sessionmaker(engine)() as db:
            ensure_admin(db, settings)
            admin = db.scalar(select(User))
            assert admin is not None and admin.must_change_password is expected, source
        engine.dispose()


def test_migration_adds_must_change_password(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "mig.db")
    run_migrations(url)
    cols = {c["name"] for c in inspect(make_engine(url)).get_columns("users")}
    assert "must_change_password" in cols


# ---- step-up password checks share the login lockout ------------------------------------------


def test_change_password_wrong_current_locks_out(admin: TestClient) -> None:
    wrong = {"current_password": "not-my-password", "new_password": "new-password-123"}
    for _ in range(5):
        assert admin.post("/api/auth/change-password", json=wrong).status_code == 400
    right = {"current_password": DEV_ADMIN_PASSWORD, "new_password": "new-password-123"}
    r = admin.post("/api/auth/change-password", json=right)
    assert r.status_code == 429 and r.json()["code"] == "too_many_attempts"
    assert "Retry-After" in r.headers
    # The same lock also blocks password guessing at the login form of this browser...
    assert login(admin).status_code == 429
    # ...but not other browsers (their own counter; test_login_lockout.py).
    assert login(new_client(admin)).status_code == 200


def test_totp_disable_and_reset_password_lock_out(admin: TestClient) -> None:
    u = make_staff(admin, "victim", ["devices.view"], {"all": True})
    body = {"new_password": "reset-password-9", "admin_password": "guess-guess-guess"}
    for _ in range(5):
        assert admin.post(f"/api/users/{u['id']}/reset-password", json=body).status_code == 400
    body["admin_password"] = DEV_ADMIN_PASSWORD
    assert admin.post(f"/api/users/{u['id']}/reset-password", json=body).status_code == 429

    # 2-step verification is for super admins only; staff can't set it up.
    c = staff_client(admin, "totpuser", ["devices.view"], {"all": True})
    r = c.post("/api/auth/totp/setup")
    assert r.status_code == 403
    assert r.json()["code"] == "forbidden"
    assert c.post("/api/auth/totp/enable", json={"code": "123456"}).status_code == 403


def test_totp_disable_locks_out(admin: TestClient) -> None:
    setup = admin.post("/api/auth/totp/setup").json()
    assert admin.post("/api/auth/totp/enable", json={"code": pyotp.TOTP(setup["secret"]).now()}).status_code == 204
    for _ in range(5):
        assert admin.post("/api/auth/totp/disable", json={"password": "guess-guess-guess"}).status_code == 400
    assert admin.post("/api/auth/totp/disable", json={"password": DEV_ADMIN_PASSWORD}).status_code == 429


# ---- TOTP ---------------------------------------------------------------------------------------


def test_totp_code_cannot_be_replayed_and_setup_needs_disable(admin: TestClient) -> None:
    setup = admin.post("/api/auth/totp/setup").json()
    totp = pyotp.TOTP(setup["secret"])
    assert admin.post("/api/auth/totp/enable", json={"code": totp.now()}).status_code == 204

    r = admin.post("/api/auth/totp/setup")
    assert r.status_code == 409 and r.json()["code"] == "totp_already_enabled"

    code = totp.now()
    assert login(new_client(admin), totp_code=code).status_code == 200
    r = login(new_client(admin), totp_code=code)
    assert r.status_code == 401 and r.json()["code"] == "invalid_totp"


# ---- session tokens ------------------------------------------------------------------------------


def test_forged_or_incomplete_tokens_are_refused(admin: TestClient) -> None:
    settings = admin.app.state.settings  # type: ignore[attr-defined]
    good = {"sub": "1", "sv": 1, "iat": 1_900_000_000, "exp": 4_000_000_000}
    no_exp = {k: v for k, v in good.items() if k != "exp"}
    tokens = [
        jwt.encode(no_exp, settings.secret_key, algorithm="HS256"),  # never expires
        jwt.encode(good, "another-secret-that-is-long-enough-1234", algorithm="HS256"),
        jwt.encode(good, None, algorithm="none"),  # type: ignore[arg-type]
    ]
    for token in tokens:
        c = new_client(admin)
        c.cookies.set(COOKIE_NAME, token)
        assert c.get("/api/auth/me").status_code == 401


# ---- CSRF / origin / body type --------------------------------------------------------------------


def test_cross_origin_writes_are_blocked(client: TestClient) -> None:
    creds = {"username": "admin", "password": DEV_ADMIN_PASSWORD}
    for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
        r = client.post("/api/auth/login", json=creds, headers=headers)
        assert r.status_code == 403, headers
        assert r.json()["code"] == "bad_origin"
        assert r.headers["x-frame-options"] == "DENY"
    # Same origin as the Host header (what a browser on https://orbit:8443 sends) is fine.
    assert client.post("/api/auth/login", json=creds, headers={"Origin": "http://testserver"}).status_code == 200
    r = client.post(
        "/api/auth/logout",
        headers={"Origin": "https://orbit:8443", "Host": "orbit:8443", "Sec-Fetch-Site": "same-origin"},
    )
    assert r.status_code == 204
    # GET is never blocked.
    assert client.get("/api/health", headers={"Origin": "https://evil.example"}).status_code == 200


def test_configured_origin_is_allowed(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, allowed_origins="https://orbit:8443")
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8000") as c:
        r = c.post(
            "/api/auth/login",
            json={"username": "admin", "password": DEV_ADMIN_PASSWORD},
            headers={"Origin": "https://orbit:8443"},
        )
        assert r.status_code == 200
        r = c.post(
            "/api/auth/logout", headers={"Origin": "https://192.168.5.67:8443", "Content-Type": "application/json"}
        )
        assert r.status_code == 403


@pytest.mark.parametrize(
    ("content", "ctype"),
    [
        ('{"username": "admin", "password": "orbit-admin-123"}', "text/plain"),
        ("username=admin&password=orbit-admin-123", "application/x-www-form-urlencoded"),
        ("--x\r\n\r\n--x--", "multipart/form-data; boundary=x"),
    ],
)
def test_non_json_bodies_are_refused(client: TestClient, content: str, ctype: str) -> None:
    r = client.post("/api/auth/login", content=content, headers={"Content-Type": ctype})
    assert r.status_code == 415
    assert r.json()["code"] == "unsupported_media_type"


# ---- headers, errors, prod settings ---------------------------------------------------------------


def test_security_headers_on_api(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "access-control-allow-origin" not in r.headers  # CORS stays closed by default


def test_unhandled_error_hides_details(settings: object) -> None:
    app = create_app(settings)  # type: ignore[arg-type]

    @app.get("/api/boom")
    def boom() -> None:
        raise RuntimeError("secret internal detail")

    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/api/boom")
    assert r.status_code == 500
    assert r.json() == {"detail": "Something went wrong on the server", "code": "server_error"}
    assert "secret internal detail" not in r.text


def test_prod_refuses_weak_secret_and_hides_docs(tmp_path: Path) -> None:
    for secret in (DEV_SECRET, "short-secret"):
        with pytest.raises(InsecureConfigError):
            warn_insecure(make_settings(tmp_path, env="prod", secret_key=secret))
    warn_insecure(make_settings(tmp_path, env="prod"))  # the test secret is long enough
    with TestClient(create_app(make_settings(tmp_path, env="prod"))) as c:
        assert c.get("/api/openapi.json").status_code == 404
        assert c.get("/api/docs").status_code == 404


# ---- scope can't be widened through writes -----------------------------------------------------------


def test_branch_manager_cannot_reach_other_branches(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    ho = branch_id(admin, "HO")
    ho_room = room_id(admin, "HO", "R3")
    br1_room = next(r["id"] for b in admin.get("/api/tree").json() if b["id"] == br1 for r in b["rooms"])
    c = staff_client(admin, "br1mgr", ["devices.view", "devices.manage"], {"all": False, "branch_ids": [br1]})

    # Pull another branch's room (and its PCs) into my branch.
    assert c.patch(f"/api/rooms/{ho_room}", json={"branch_id": br1}).status_code == 404
    # Push my room into another branch.
    assert c.patch(f"/api/rooms/{br1_room}", json={"branch_id": ho}).status_code == 404
    assert c.patch(f"/api/rooms/{br1_room}", json={"name": "Renamed"}).status_code == 200
    assert c.post("/api/rooms", json={"branch_id": ho, "name": "X", "code": "X1"}).status_code == 404
    assert c.post("/api/rooms", json={"branch_id": br1, "name": "X", "code": "X1"}).status_code == 201

    # Branches are for all-branch managers only.
    r = c.post("/api/branches", json={"name": "New", "code": "NEW"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert c.patch(f"/api/branches/{br1}", json={"name": "Mine"}).status_code == 403
    assert c.patch(f"/api/branches/{ho}", json={"name": "Theirs"}).status_code == 404

    # Lines / firewalls / networks only in my branch.
    assert c.post("/api/lines", json={"name": "L", "kind": "broadband"}).status_code == 403
    assert c.post("/api/lines", json={"name": "L", "kind": "broadband", "branch_id": ho}).status_code == 404
    assert c.post("/api/lines", json={"name": "L", "kind": "broadband", "branch_id": br1}).status_code == 201
    fw = {"name": "F", "brand": "fortigate", "mgmt_ip": "10.9.9.1", "branch_id": ho}
    assert c.post("/api/firewalls", json=fw).status_code == 404
    assert c.post("/api/networks", json={"cidr": "10.77.0.0/24"}).status_code == 403
    assert c.post("/api/networks", json={"cidr": "10.77.0.0/24", "branch_id": br1}).status_code == 201

    # Scans cover every network, so a branch manager can't start one.
    r = c.post("/api/discovery/run")
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


# ---- firewall credentials and targets ----------------------------------------------------------------


def test_firewall_credentials_follow_the_address(admin: TestClient) -> None:
    fw = {
        "name": "FW-T",
        "brand": "fortigate",
        "mgmt_ip": "10.9.9.1",
        "api_token": "tok-123",
        "snmp": {"community": "c"},
    }
    created = admin.post("/api/firewalls", json=fw).json()
    assert "tok-123" not in str(created)

    for bad in ("127.0.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1"):
        r = admin.patch(f"/api/firewalls/{created['id']}", json={"mgmt_ip": bad})
        assert r.status_code == 422, bad

    assert admin.patch(f"/api/firewalls/{created['id']}", json={"mgmt_ip": "10.9.9.2"}).status_code == 200
    factory = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as db:
        row = db.get(Firewall, created["id"])
        assert row is not None and row.api_token_secret is None and row.snmp_secret is None
    audit = admin.get("/api/audit", params={"action": "firewall.update"}).json()["items"][0]
    assert audit["detail"]["saved_credentials_cleared"] is True

    # New address together with new credentials keeps the new ones.
    body = {"mgmt_ip": "10.9.9.3", "api_token": "tok-456"}
    assert admin.patch(f"/api/firewalls/{created['id']}", json=body).status_code == 200
    with factory() as db:
        row = db.get(Firewall, created["id"])
        assert row is not None and row.api_token_secret is not None


def test_scan_skips_public_ranges_from_the_ui() -> None:
    ips, used, errors = expand_targets(["8.8.8.0/29", "192.168.50.0/30"], 100, False, private_only=True)
    assert used == ["192.168.50.0/30"] and ips == ["192.168.50.1", "192.168.50.2"]
    assert any("public range" in e for e in errors)
    ips, used, _ = expand_targets(["8.8.8.0/30"], 100, False)
    assert used == ["8.8.8.0/30"]
