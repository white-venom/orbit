"""Password hashing, session tokens, step-up grants, TOTP, secret encryption and login rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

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


def session_lifetime(settings: Settings, remember: bool) -> timedelta:
    """How long a session token is valid: remember_days with "Remember me on this computer", else session_hours."""
    return timedelta(days=settings.remember_days) if remember else timedelta(hours=settings.session_hours)


def make_session_token(settings: Settings, user_id: int, session_version: int, remember: bool = False) -> str:
    now = utcnow()
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "sv": session_version,
        "iat": int(now.timestamp()),
        "exp": int((now + session_lifetime(settings, remember)).timestamp()),
        # Random per sign-in: two sign-ins in the same second get different cookies, so a step-up grant
        # (bound to the session cookie) never carries over to another browser.
        "jti": secrets.token_hex(8),
    }
    if remember:
        # "Remember me on this computer": a persistent cookie. A cookie issued again for this session (after a
        # password change) keeps the kind, and turning the option off ends such sessions (deps.session_user).
        payload["rem"] = True
        # Last use: a remembered sign-in also ends after auth.remember_idle_days without a request (deps.py).
        payload["lu"] = payload["iat"]
    return jwt.encode(payload, settings.secret_key, algorithm=JWT_ALG)


def is_remembered(payload: dict[str, Any] | None) -> bool:
    """True for the claims of a session signed in with "Remember me on this computer"."""
    return bool(payload and payload.get("rem") is True)


def last_used(payload: dict[str, Any]) -> int:
    """When a remembered session was last used (its `lu` claim; the sign-in time for older tokens)."""
    for key in ("lu", "iat"):
        value = payload.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return 0


def touch_session_token(settings: Settings, payload: dict[str, Any], now: datetime | None = None) -> str:
    """The same session (same sign-in id, start and end) with its last use set to now. The end never moves, so a
    remembered sign-in still lasts remember_days at most."""
    now = now or utcnow()
    return jwt.encode({**payload, "lu": int(now.timestamp())}, settings.secret_key, algorithm=JWT_ALG)


def read_session_token(settings: Settings, token: str) -> dict[str, Any] | None:
    try:
        return jwt.decode(
            token, settings.secret_key, algorithms=[JWT_ALG], options={"require": ["exp", "iat", "sub", "sv"]}
        )
    except jwt.PyJWTError:
        return None


# ---- Single-purpose signed tokens (e.g. the 1-hour agent installer link) ----


class TokenExpiredError(Exception):
    """A purpose token that was valid but is past its expiry."""


def _purpose_key(settings: Settings, purpose: str) -> bytes:
    # Its own key per purpose (derived from the secret key): a purpose token can never pass as a session
    # token or as a token of another purpose, and the other way round.
    return hashlib.sha256(f"orbit-purpose:{purpose}:{settings.secret_key}".encode()).digest()


def make_purpose_token(
    settings: Settings, purpose: str, claims: dict[str, Any], ttl: timedelta, now: datetime | None = None
) -> str:
    now = now or utcnow()
    payload = {**claims, "aud": f"orbit:{purpose}", "iat": int(now.timestamp()), "exp": int((now + ttl).timestamp())}
    return jwt.encode(payload, _purpose_key(settings, purpose), algorithm=JWT_ALG)


def read_purpose_token(settings: Settings, purpose: str, token: str, required: list[str]) -> dict[str, Any] | None:
    """The claims of a valid token for `purpose`; None when it is broken, tampered or for something else.
    Raises TokenExpiredError when the signature is right but the token has expired."""
    try:
        return jwt.decode(
            token,
            _purpose_key(settings, purpose),
            algorithms=[JWT_ALG],
            audience=f"orbit:{purpose}",
            options={"require": ["exp", "iat", "aud", *required]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenExpiredError from exc
    except jwt.PyJWTError:
        return None


# ---- Known-browser ("device") cookie ------------------------------------------
# Behind VirtualBox NAT every browser reaches Orbit from the same IP, so a lockout keyed on username + IP would
# let anyone on the LAN lock a super admin out for good (5 wrong passwords every 5 minutes). A browser that
# logged in successfully before gets a signed, long-lived cookie for that username; its login attempts are
# counted on their own key, so failures from other devices don't block it (OWASP "device cookies"). The cookie
# is not a session: it can't log anyone in, it only chooses which failure counter applies.

DEVICE_COOKIE = "orbit_device"
# "/api", not "/api/auth": the step-up password checks (e.g. /api/users/{id}/reset-password) use it too.
DEVICE_COOKIE_PATH = "/api"
DEVICE_PURPOSE = "trusted-device"
DEVICE_DAYS = 180
_NONCE_RE = re.compile(r"[0-9a-f]{32}")


def make_device_token(settings: Settings, username: str, nonce: str | None = None) -> str:
    claims = {"usr": username.strip().lower(), "nonce": nonce or secrets.token_hex(16)}
    return make_purpose_token(settings, DEVICE_PURPOSE, claims, timedelta(days=DEVICE_DAYS))


def read_device_nonce(settings: Settings, token: str | None, username: str) -> str | None:
    """The browser's nonce when `token` is a valid known-browser cookie for `username`, else None."""
    if not token:
        return None
    try:
        claims = read_purpose_token(settings, DEVICE_PURPOSE, token, ["usr", "nonce"])
    except TokenExpiredError:
        return None
    if not claims or claims.get("usr") != username.strip().lower():
        return None
    nonce = claims.get("nonce")
    return nonce if isinstance(nonce, str) and _NONCE_RE.fullmatch(nonce) else None


# ---- Step-up confirmation ("confirm it's you") ---------------------------------
# Sensitive actions (a super admin changing the other one, pushing agent updates, and every Phase 2 control
# action) need a fresh confirmation: the user's password, or a 2FA code for a super admin who has 2FA on.
# A success sets a short-lived cookie holding a purpose token bound to the user, their session_version and the
# exact session cookie it was given for. It dies with logout, a password change, another login in this
# browser, or after the chosen time (app setting auth.step_up_minutes: 5, 15, 30 or 60; default 30).

STEP_UP_COOKIE = "orbit_stepup"
STEP_UP_COOKIE_PATH = "/api"
STEP_UP_PURPOSE = "step-up"
STEP_UP_CHOICES = (5, 15, 30, 60)
STEP_UP_DEFAULT_MINUTES = 30
STEP_UP_MAX_MINUTES = 60


def step_up_minutes(value: object) -> int:
    """The minutes a "Confirm it's you" lasts: `value` when it is one of STEP_UP_CHOICES, else the default (30)."""
    if isinstance(value, int) and not isinstance(value, bool) and value in STEP_UP_CHOICES:
        return value
    return STEP_UP_DEFAULT_MINUTES


def session_fingerprint(session_token: str, settings: Settings | None = None) -> str:
    """A short hash that binds a step-up grant to one session: its random sign-in id (`jti`, signed inside the
    token, kept when a remembered session's cookie is renewed with a new last-use time), else the whole cookie."""
    if settings is not None:
        payload = read_session_token(settings, session_token)
        jti = payload.get("jti") if payload else None
        if isinstance(jti, str) and jti:
            return hashlib.sha256(f"jti:{jti}".encode()).hexdigest()[:32]
    return hashlib.sha256(session_token.encode()).hexdigest()[:32]


def make_step_up_token(
    settings: Settings,
    user_id: int,
    session_version: int,
    session_token: str,
    now: datetime | None = None,
    minutes: int = STEP_UP_DEFAULT_MINUTES,
) -> tuple[str, datetime]:
    now = now or utcnow()
    claims = {"sub": str(user_id), "sv": session_version, "sid": session_fingerprint(session_token, settings)}
    ttl = timedelta(minutes=min(step_up_minutes(minutes), STEP_UP_MAX_MINUTES))
    return make_purpose_token(settings, STEP_UP_PURPOSE, claims, ttl, now), now + ttl


def read_step_up(
    settings: Settings, token: str | None, user_id: int, session_version: int, session_token: str | None
) -> datetime | None:
    """When the grant expires, if `token` is a valid step-up grant for this user and this session; else None."""
    if not token or not session_token:
        return None
    try:
        claims = read_purpose_token(settings, STEP_UP_PURPOSE, token, ["sub", "sv", "sid"])
    except TokenExpiredError:
        return None
    if not claims or claims.get("sub") != str(user_id) or claims.get("sv") != session_version:
        return None
    # A grant never lasts longer than the cap, whatever it says (its time is fixed when it is issued).
    try:
        if int(claims["exp"]) - int(claims["iat"]) > STEP_UP_MAX_MINUTES * 60:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    if not hmac.compare_digest(str(claims.get("sid", "")), session_fingerprint(session_token, settings)):
        return None
    return datetime.fromtimestamp(int(claims["exp"]), UTC)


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
    """Encrypts with the first key; reads with any of them (older keys after a key change)."""

    def __init__(self, key: bytes | list[bytes]) -> None:
        keys = [key] if isinstance(key, bytes) else list(key)
        self._primary = Fernet(keys[0])
        self._fernet = MultiFernet([Fernet(k) for k in keys])

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, token: str) -> str | None:
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken:
            return None

    def needs_rekey(self, token: str) -> bool:
        """True when only an older key reads this value."""
        try:
            self._primary.decrypt(token.encode())
            return False
        except InvalidToken:
            return self.decrypt(token) is not None

    def rekey(self, token: str) -> str:
        """The same value, encrypted with the first key."""
        return self._fernet.rotate(token.encode()).decode()

    def encrypt_json(self, value: Any) -> str:
        return self.encrypt(json.dumps(value))

    def decrypt_json(self, token: str) -> Any:
        raw = self.decrypt(token)
        return json.loads(raw) if raw is not None else None


# ---- Login rate limiting ----------------------------------------------------


class LoginLimiter:
    """In-memory lockout: 5 failures for the same username + bucket lock it for 5 minutes.

    The bucket is the client IP, or "device:<nonce>" for a known browser (see the device cookie above)."""

    # Above this many tracked keys, keys without a recent failure or a running lock are dropped, so a flood
    # of random usernames can't grow the memory without end.
    MAX_KEYS = 10_000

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
            if len(self._failures) > self.MAX_KEYS:
                self._prune(now)

    def _prune(self, now: float) -> None:
        # Caller holds the lock.
        for k in [k for k, until in self._locked_until.items() if until <= now]:
            del self._locked_until[k]
        for k in [k for k, ts in self._failures.items() if not any(now - t < self.lock_seconds for t in ts)]:
            if k not in self._locked_until:
                del self._failures[k]

    def success(self, username: str, ip: str) -> None:
        key = self._key(username, ip)
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)
