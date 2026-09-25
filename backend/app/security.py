"""Password hashing, session tokens, TOTP, secret encryption and login rate limiting."""

from __future__ import annotations

import hmac
import json
import threading
import time
from datetime import timedelta
from typing import Any

import jwt
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from .config import Settings
from .timeutil import utcnow

COOKIE_NAME = "orbit_session"
JWT_ALG = "HS256"

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# A fixed hash used to spend the same time on unknown usernames (timing safety).
DUMMY_HASH = _hasher.hash("orbit-dummy-password")


def make_session_token(settings: Settings, user_id: int, session_version: int) -> str:
    now = utcnow()
    payload = {
        "sub": str(user_id),
        "sv": session_version,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=settings.session_hours)).timestamp()),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=JWT_ALG)


def read_session_token(settings: Settings, token: str) -> dict[str, Any] | None:
    try:
        return jwt.decode(
            token, settings.secret_key, algorithms=[JWT_ALG], options={"require": ["exp", "iat", "sub", "sv"]}
        )
    except jwt.PyJWTError:
        return None


# ---- TOTP -----------------------------------------------------------------


def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_uri(secret: str, username: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name="Orbit")


def totp_counter(secret: str, code: str) -> int | None:
    """The TOTP time step the code belongs to (current step +/- 1), or None if it is wrong."""
    code = (code or "").strip().replace(" ", "")
    if not code.isdigit() or len(code) != 6:
        return None
    totp = pyotp.TOTP(secret)
    base = totp.timecode(utcnow())
    for step in (base - 1, base, base + 1):
        if hmac.compare_digest(totp.generate_otp(step), code):
            return step
    return None


def verify_totp(secret: str, code: str) -> bool:
    return totp_counter(secret, code) is not None


class TotpReplayGuard:
    """Remembers the last accepted TOTP step per user, so a code can't be used twice (in-memory)."""

    def __init__(self) -> None:
        self._last: dict[int, int] = {}
        self._lock = threading.Lock()

    def accept(self, user_id: int, step: int) -> bool:
        with self._lock:
            if step <= self._last.get(user_id, -1):
                return False
            self._last[user_id] = step
            return True


# ---- Secret encryption ------------------------------------------------------


class SecretBox:
    def __init__(self, key: bytes) -> None:
        self._fernet = Fernet(key)

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, token: str) -> str | None:
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken:
            return None

    def encrypt_json(self, value: Any) -> str:
        return self.encrypt(json.dumps(value))

    def decrypt_json(self, token: str) -> Any:
        raw = self.decrypt(token)
        return json.loads(raw) if raw is not None else None


# ---- Login rate limiting ----------------------------------------------------


class LoginLimiter:
    """In-memory lockout: 5 failures for the same username+IP locks it for 5 minutes."""

    def __init__(self, max_failures: int = 5, lock_seconds: int = 300) -> None:
        self.max_failures = max_failures
        self.lock_seconds = lock_seconds
        self._failures: dict[tuple[str, str], list[float]] = {}
        self._locked_until: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _key(username: str, ip: str) -> tuple[str, str]:
        return (username.strip().lower(), ip)

    def locked_for(self, username: str, ip: str) -> int:
        """Seconds left on the lock, 0 if not locked."""
        key = self._key(username, ip)
        with self._lock:
            until = self._locked_until.get(key, 0.0)
            left = until - time.monotonic()
            if left <= 0:
                self._locked_until.pop(key, None)
                return 0
            return int(left) + 1

    def failure(self, username: str, ip: str) -> None:
        key = self._key(username, ip)
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._failures.get(key, []) if now - t < self.lock_seconds]
            recent.append(now)
            if len(recent) >= self.max_failures:
                self._locked_until[key] = now + self.lock_seconds
                recent = []
            self._failures[key] = recent

    def success(self, username: str, ip: str) -> None:
        key = self._key(username, ip)
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)
