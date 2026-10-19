"""ORBIT_ENCRYPTION_KEY (#48 S1): the key of stored secrets, separate from ORBIT_SECRET_KEY. Older values (encrypted
with the key derived from ORBIT_SECRET_KEY) stay readable and are locked with the new key at start-up."""

from __future__ import annotations

import base64
import hashlib

import pyotp
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.bootstrap import DEV_ADMIN_USER
from app.config import Settings
from app.models import User
from app.secret_rekey import SECRET_COLUMNS, rekey_secrets
from app.security import SecretBox

SECRET = "a-sign-in-key-for-the-tests-0123456789abcdef"


def _old_key(secret_key: str) -> bytes:
    # The key every version before #48 used: derived from ORBIT_SECRET_KEY.
    return base64.urlsafe_b64encode(hashlib.sha256(("orbit-fernet:" + secret_key).encode()).digest())


def test_without_an_encryption_key_the_old_derived_key_is_kept() -> None:
    s = Settings(secret_key=SECRET, encryption_key="")
    assert s.fernet_keys == [_old_key(SECRET)] and s.fernet_key == _old_key(SECRET)


def test_a_fernet_key_is_used_as_is_and_the_old_key_still_reads() -> None:
    own = Fernet.generate_key().decode()
    s = Settings(secret_key=SECRET, encryption_key=own)
    assert s.fernet_keys == [own.encode(), _old_key(SECRET)]


def test_any_long_random_text_gives_a_key_of_its_own() -> None:
    # bootstrap.sh's __GENERATE__ is hex (openssl rand -hex 24), not a Fernet key.
    s = Settings(secret_key=SECRET, encryption_key="9f" * 24)
    key = s.fernet_key
    Fernet(key)  # a valid key
    assert key not in (_old_key(SECRET), ("9f" * 24).encode()) and len(s.fernet_keys) == 2
    assert Settings(secret_key="another-sign-in-key-0123456789abcdef", encryption_key="9f" * 24).fernet_key == key


def test_box_reads_old_values_and_rekeys_them() -> None:
    old = SecretBox(_old_key(SECRET))
    token = old.encrypt("fw-token")
    new = SecretBox([Fernet.generate_key(), _old_key(SECRET)])
    assert new.decrypt(token) == "fw-token" and new.needs_rekey(token)
    again = new.rekey(token)
    assert not new.needs_rekey(again) and new.decrypt(again) == "fw-token"
    assert old.decrypt(again) is None  # the old key no longer opens it
    assert not new.needs_rekey(new.encrypt("x"))  # written with the new key: nothing to do
    assert not SecretBox([Fernet.generate_key()]).needs_rekey(token)  # unreadable: left alone


def test_every_secret_column_exists() -> None:
    for model, cols in SECRET_COLUMNS:
        for col in cols:
            assert hasattr(model, col), f"{model.__name__}.{col}"


def test_startup_step_locks_old_secrets_with_the_new_key(admin: TestClient) -> None:
    old_key, new_key = _old_key(SECRET), Fernet.generate_key()
    old_box = SecretBox(old_key)
    secret, pending = pyotp.random_base32(), pyotp.random_base32()
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        user = db.scalar(select(User).where(User.username == DEV_ADMIN_USER))
        assert user is not None
        user.totp_secret, user.totp_pending_secret = old_box.encrypt(secret), old_box.encrypt(pending)
        user.totp_enabled = True
        db.commit()
    box = SecretBox([new_key, old_key])  # what the app builds once ORBIT_ENCRYPTION_KEY is set
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert rekey_secrets(db, box) == 2
        assert rekey_secrets(db, box) == 0  # idempotent
    # Only the new key is needed now: 2-step still works without the old one.
    admin.app.state.secret_box = SecretBox(new_key)  # type: ignore[attr-defined]
    r = admin.post("/api/auth/step-up", json={"totp_code": pyotp.TOTP(secret).now()})
    assert r.status_code == 200, r.text
