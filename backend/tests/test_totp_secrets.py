"""2-step secrets are stored encrypted: enrol, verify, legacy plain values, a changed key, and migration 0019."""

from __future__ import annotations

import time
from pathlib import Path

import pyotp
from alembic.config import Config
from conftest import db_url_for, login, new_client
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from alembic import command
from app.bootstrap import DEV_ADMIN_USER
from app.db import BACKEND_DIR, make_engine
from app.models import User
from app.security import SecretBox
from app.totp_secrets import UNREADABLE_MESSAGE, encrypt_plain_secrets, is_encrypted


def _admin_row(c: TestClient) -> User:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        user = db.scalar(select(User).where(User.username == DEV_ADMIN_USER))
        assert user is not None
        db.expunge(user)
        return user


def _set(c: TestClient, **values: object) -> None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        user = db.scalar(select(User).where(User.username == DEV_ADMIN_USER))
        for k, v in values.items():
            setattr(user, k, v)
        db.commit()


def _enrol(admin: TestClient) -> tuple[str, pyotp.TOTP]:
    secret = admin.post("/api/auth/totp/setup").json()["secret"]
    pending = _admin_row(admin).totp_pending_secret
    assert pending and pending != secret and is_encrypted(pending)
    totp = pyotp.TOTP(secret)
    assert admin.post("/api/auth/totp/enable", json={"code": totp.now()}).status_code == 204
    return secret, totp


def test_enrol_stores_encrypted_and_verify_works(admin: TestClient) -> None:
    secret, totp = _enrol(admin)
    row = _admin_row(admin)
    assert row.totp_secret and row.totp_secret != secret and secret not in row.totp_secret
    assert is_encrypted(row.totp_secret) and row.totp_pending_secret is None
    assert admin.post("/api/auth/step-up", json={"totp_code": totp.now()}).status_code == 200
    other = new_client(admin)
    r = login(other, totp_code=totp.at(time.time() + 30))  # the next step: the current one was just used
    assert r.status_code == 200, r.text


def test_a_plain_legacy_value_is_accepted_once_and_re_encrypted(admin: TestClient) -> None:
    secret = pyotp.random_base32()
    _set(admin, totp_secret=secret, totp_enabled=True)
    r = admin.post("/api/auth/step-up", json={"totp_code": pyotp.TOTP(secret).now()})
    assert r.status_code == 200, r.text
    stored = _admin_row(admin).totp_secret
    assert stored and stored != secret and is_encrypted(stored)
    box: SecretBox = admin.app.state.secret_box  # type: ignore[attr-defined]
    assert box.decrypt(stored) == secret


def test_startup_step_encrypts_remaining_plain_values_once(admin: TestClient) -> None:
    secret, pending = pyotp.random_base32(), pyotp.random_base32()
    _set(admin, totp_secret=secret, totp_enabled=True, totp_pending_secret=pending)
    box: SecretBox = admin.app.state.secret_box  # type: ignore[attr-defined]
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert encrypt_plain_secrets(db, box) == 2
        assert encrypt_plain_secrets(db, box) == 0
    row = _admin_row(admin)
    assert row.totp_secret and box.decrypt(row.totp_secret) == secret
    assert row.totp_pending_secret and box.decrypt(row.totp_pending_secret) == pending


def test_a_changed_key_fails_closed_with_a_clear_message(admin: TestClient) -> None:
    _, totp = _enrol(admin)
    admin.app.state.secret_box = SecretBox(Fernet.generate_key())  # type: ignore[attr-defined]
    r = admin.post("/api/auth/step-up", json={"totp_code": totp.now()})
    assert r.status_code == 409 and r.json()["code"] == "totp_unreadable"
    assert UNREADABLE_MESSAGE in r.text
    other = new_client(admin)
    r = login(other, totp_code=totp.now())
    assert r.status_code == 409 and r.json()["code"] == "totp_unreadable"
    assert "session" not in {c.lower() for c in r.cookies}


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def _lengths(url: str) -> tuple[int | None, int | None]:
    engine = make_engine(url)
    try:
        cols = {c["name"]: c["type"] for c in inspect(engine).get_columns("users")}
        return cols["totp_secret"].length, cols["totp_pending_secret"].length
    finally:
        engine.dispose()


def test_migration_0019_widens_and_narrows_the_columns(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m19t.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0018")
    assert _lengths(url) == (64, 64)
    command.upgrade(cfg, "0019")
    assert _lengths(url) == (512, 512)
    command.downgrade(cfg, "0018")
    assert _lengths(url) == (64, 64)
    command.upgrade(cfg, "head")
    assert _lengths(url) == (512, 512)
