"""Login, logout, current user, password change, step-up confirmation, TOTP and the sign-in options."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit
from ..app_settings import set_setting
from ..config import Settings
from ..deps import (
    REMEMBER_IDLE_SETTING,
    REMEMBER_SETTING,
    STEP_UP_SETTING,
    DbDep,
    SessionUserDep,
    SettingsDep,
    SuperAdminStepUpDep,
    UserDep,
    remember_allowed,
    remember_idle_days,
    step_up_expires,
    step_up_minutes_setting,
)
from ..errors import ApiError
from ..models import User
from ..permissions import effective_permissions, effective_scope
from ..schemas import (
    ChangePasswordIn,
    LoginIn,
    LoginOut,
    StepUpIn,
    StepUpOut,
    StepUpStateOut,
    TotpCodeIn,
    TotpDisableIn,
    TotpSetupOut,
    UserOut,
)
from ..security import (
    COOKIE_NAME,
    DEVICE_COOKIE,
    DEVICE_COOKIE_PATH,
    DEVICE_DAYS,
    DUMMY_HASH,
    STEP_UP_COOKIE,
    STEP_UP_COOKIE_PATH,
    LoginLimiter,
    TotpReplayGuard,
    hash_password,
    is_remembered,
    make_device_token,
    make_session_token,
    make_step_up_token,
    new_totp_secret,
    read_device_nonce,
    read_session_token,
    totp_counter,
    totp_uri,
    verify_password,
)
from ..timeutil import utcnow
from ..totp_secrets import UNREADABLE_MESSAGE as TOTP_UNREADABLE_MESSAGE
from ..totp_secrets import TotpSecretUnreadableError
from ..totp_secrets import is_encrypted as totp_is_encrypted
from ..totp_secrets import seal as seal_totp
from ..totp_secrets import unseal as unseal_totp

router = APIRouter(prefix="/auth", tags=["auth"])


def user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        username=user.username,
        full_name=user.full_name,
        designation=user.designation,
        role=user.role,  # type: ignore[arg-type]
        is_active=user.is_active,
        totp_enabled=user.totp_enabled,
        must_change_password=bool(user.must_change_password),
        permissions=effective_permissions(user),  # type: ignore[arg-type]
        scope=effective_scope(user),  # type: ignore[arg-type]
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


def _limiter(request: Request) -> LoginLimiter:
    return request.app.state.login_limiter  # type: ignore[no-any-return]


def _totp_guard(request: Request) -> TotpReplayGuard:
    return request.app.state.totp_guard  # type: ignore[no-any-return]


def _locked_error(wait: int) -> ApiError:
    return ApiError(
        429,
        "too_many_attempts",
        f"Too many failed attempts. Try again in {wait} seconds.",
        {"Retry-After": str(wait)},
    )


def _login_bucket(request: Request, username: str) -> str:
    """Which failure counter a password attempt for `username` uses: the browser's own one when it has a valid
    known-browser cookie for that username (security.py, "device cookie"), else the shared one of its IP.
    Behind VirtualBox NAT every browser has the same IP, so without this anyone on the LAN could keep a
    super admin locked out by sending wrong passwords."""
    settings: Settings = request.app.state.settings
    nonce = read_device_nonce(settings, request.cookies.get(DEVICE_COOKIE), username)
    return f"device:{nonce}" if nonce else audit.client_ip(request)


def _set_device_cookie(response: Response, request: Request, settings: Settings, user: User) -> None:
    # Keeps the browser's nonce when it already had a cookie for this user (one counter per browser).
    nonce = read_device_nonce(settings, request.cookies.get(DEVICE_COOKIE), user.username)
    response.set_cookie(
        DEVICE_COOKIE,
        make_device_token(settings, user.username, nonce),
        max_age=DEVICE_DAYS * 86400,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path=DEVICE_COOKIE_PATH,
    )


def check_own_password(request: Request, db: Session, user: User, password: str, action: str) -> bool:
    """Step-up check of the acting user's own password (change-password, 2FA off, reset-password).

    Shares the login lockout: wrong passwords here count as failed logins for this username and browser
    (or IP), so a stolen session can't be used to guess the password. Raises 429 while locked.
    """
    limiter = _limiter(request)
    bucket = _login_bucket(request, user.username)
    wait = limiter.locked_for(user.username, bucket)
    if wait:
        audit.record(db, request, user, f"{action}_locked", "user", user.id)
        raise _locked_error(wait)
    if verify_password(user.password_hash, password):
        return True
    limiter.failure(user.username, bucket)
    return False


def _totp_plain(request: Request, stored: str) -> str:
    """The plain TOTP secret of a stored value. Fails closed (409) when it can't be decrypted (key changed)."""
    try:
        return unseal_totp(request.app.state.secret_box, stored)
    except TotpSecretUnreadableError:
        raise ApiError(409, "totp_unreadable", TOTP_UNREADABLE_MESSAGE) from None


def _reseal_totp(request: Request, user: User) -> None:
    """A legacy plain secret that just verified is stored encrypted from now on (the caller commits)."""
    if user.totp_secret and not totp_is_encrypted(user.totp_secret):
        user.totp_secret = seal_totp(request.app.state.secret_box, user.totp_secret)


def check_own_totp(request: Request, db: Session, user: User, code: str, action: str) -> str | None:
    """Step-up check with a 2FA code instead of the password (super admins with 2FA on). None when accepted,
    else the reason (invalid_totp, totp_reused). Same lockout as check_own_password; a code works only once."""
    limiter = _limiter(request)
    bucket = _login_bucket(request, user.username)
    wait = limiter.locked_for(user.username, bucket)
    if wait:
        audit.record(db, request, user, f"{action}_locked", "user", user.id)
        raise _locked_error(wait)
    plain = _totp_plain(request, user.totp_secret) if user.totp_secret else None
    step = totp_counter(plain, code) if plain else None
    if step is not None and _totp_guard(request).accept(user.id, step):
        _reseal_totp(request, user)
        db.commit()
        return None
    limiter.failure(user.username, bucket)
    return "invalid_totp" if step is None else "totp_reused"


def _delete_step_up_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        STEP_UP_COOKIE, path=STEP_UP_COOKIE_PATH, httponly=True, secure=settings.cookie_secure, samesite="strict"
    )


def _set_session_cookie(response: Response, settings: Settings, user: User, remember: bool = False) -> None:
    """The session cookie. Without "Remember me" it has no Max-Age, so it ends when the browser closes (the token
    still expires after session_hours); with it, it lasts remember_days in the cookie and in the token."""
    response.set_cookie(
        COOKIE_NAME,
        make_session_token(settings, user.id, user.session_version, remember),
        max_age=settings.remember_days * 86400 if remember else None,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, request: Request, response: Response, db: DbDep, settings: SettingsDep) -> LoginOut:
    limiter = _limiter(request)
    bucket = _login_bucket(request, body.username)
    wait = limiter.locked_for(body.username, bucket)
    if wait:
        detail = {"username": body.username, "known_browser": bucket.startswith("device:")}
        audit.record(db, request, None, "auth.login_locked", detail=detail, username=body.username)
        raise ApiError(
            429,
            "too_many_attempts",
            f"Too many failed logins. Try again in {wait} seconds.",
            {"Retry-After": str(wait)},
        )

    user = db.scalar(select(User).where(func.lower(User.username) == body.username.strip().lower()))
    ok = verify_password(user.password_hash if user else DUMMY_HASH, body.password)
    if not user or not ok or not user.is_active:
        limiter.failure(body.username, bucket)
        audit.record(
            db,
            request,
            None,
            "auth.login_failed",
            detail={"username": body.username, "reason": "invalid_credentials"},
            username=body.username,
        )
        raise ApiError(401, "invalid_credentials", "Wrong username or password")

    if user.totp_enabled and user.totp_secret:
        if not body.totp_code:
            raise ApiError(401, "totp_required", "Enter the 6-digit code from your authenticator app")
        step = totp_counter(_totp_plain(request, user.totp_secret), body.totp_code)
        # A code is accepted once: a replayed (e.g. shoulder-surfed) code is refused like a wrong one.
        if step is None or not _totp_guard(request).accept(user.id, step):
            limiter.failure(body.username, bucket)
            reason = "invalid_totp" if step is None else "totp_reused"
            audit.record(db, request, user, "auth.login_failed", "user", user.id, {"reason": reason})
            raise ApiError(401, "invalid_totp", "The 2FA code is wrong or expired")
        _reseal_totp(request, user)  # committed below

    limiter.success(body.username, bucket)
    user.last_login_at = utcnow()
    remember = body.remember and remember_allowed(db)  # ignored while a super admin has the option off
    audit.record(db, request, user, "auth.login", "user", user.id, {"remember": remember}, commit=False)
    db.commit()
    _set_session_cookie(response, settings, user, remember)
    _set_device_cookie(response, request, settings, user)  # kept on logout: it is not a session
    return LoginOut(user=user_out(user))


@router.post("/logout", status_code=204)
def logout(request: Request, db: DbDep, user: SessionUserDep, settings: SettingsDep) -> Response:
    user.session_version += 1  # invalidates this user's session cookies
    audit.record(db, request, user, "auth.logout", "user", user.id, commit=False)
    db.commit()
    resp = Response(status_code=204)
    resp.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=settings.cookie_secure, samesite="strict")
    _delete_step_up_cookie(resp, settings)  # already useless (bound to the ended session); tidy up
    return resp


@router.get("/me", response_model=UserOut)
def me(user: SessionUserDep) -> UserOut:
    return user_out(user)


def has_totp(user: User) -> bool:
    return bool(user.totp_enabled and user.totp_secret)


def _step_up_methods(user: User) -> list[str]:
    # With 2-step verification on, "Confirm it's you" needs the code: a stolen session plus a shoulder-surfed
    # password is not enough for control actions (security review C16).
    return ["totp"] if has_totp(user) else ["password"]


@router.get("/step-up", response_model=StepUpStateOut)
def step_up_state(request: Request, db: DbDep, user: UserDep) -> StepUpStateOut:
    """Whether this browser has a valid step-up grant (the UI can say "confirmed for 4 more minutes")."""
    expires = step_up_expires(request, user)
    return StepUpStateOut(
        active=expires is not None,
        expires_at=expires,
        methods=_step_up_methods(user),  # type: ignore[arg-type]
        minutes=step_up_minutes_setting(db),
    )


@router.post("/step-up", response_model=StepUpOut)
def step_up(
    body: StepUpIn, request: Request, response: Response, db: DbDep, user: UserDep, settings: SettingsDep
) -> StepUpOut:
    """Confirm it's you before a sensitive action (security.py, "Step-up"). Wrong passwords and codes count
    towards the login lockout (429 while locked). Success: a grant for this session only, for the time chosen in
    Settings > Sign-in."""
    if (body.password is None) == (body.totp_code is None):
        raise ApiError(422, "validation_error", "Send either your password or a 2FA code")
    if body.password is not None and "password" not in _step_up_methods(user):
        audit.record(
            db, request, user, "auth.step_up_denied", "user", user.id, {"method": "password", "reason": "totp_required"}
        )
        raise ApiError(
            400, "totp_required", "2-step verification is on for your account. Enter the 6-digit code from the app."
        )
    if body.totp_code is not None:
        if "totp" not in _step_up_methods(user):
            raise ApiError(
                400, "totp_not_enabled", "2-step verification is not on for your account. Use your password."
            )
        method = "totp"
        reason = check_own_totp(request, db, user, body.totp_code, "auth.step_up")
    else:
        method = "password"
        ok = check_own_password(request, db, user, body.password or "", "auth.step_up")
        reason = None if ok else "wrong_password"
    if reason is not None:
        audit.record(db, request, user, "auth.step_up_denied", "user", user.id, {"method": method, "reason": reason})
        if method == "totp":
            raise ApiError(400, "invalid_totp", "The 2FA code is wrong or expired")
        raise ApiError(400, "wrong_password", "Your password is wrong")
    session_token = request.cookies.get(COOKIE_NAME) or ""
    minutes = step_up_minutes_setting(db)
    token, expires = make_step_up_token(settings, user.id, user.session_version, session_token, minutes=minutes)
    response.set_cookie(
        STEP_UP_COOKIE,
        token,
        max_age=minutes * 60,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path=STEP_UP_COOKIE_PATH,
    )
    audit.record(db, request, user, "auth.step_up", "user", user.id, {"method": method})
    return StepUpOut(expires_at=expires)


@router.post("/change-password", status_code=204)
def change_password(
    body: ChangePasswordIn, request: Request, db: DbDep, user: SessionUserDep, settings: SettingsDep
) -> Response:
    if not check_own_password(request, db, user, body.current_password, "auth.change_password"):
        audit.record(db, request, user, "auth.change_password_denied", "user", user.id, {"reason": "wrong_password"})
        raise ApiError(400, "wrong_password", "Current password is wrong")
    if body.new_password == body.current_password:
        raise ApiError(400, "same_password", "The new password must be different from the current one")
    was_temporary = bool(user.must_change_password)
    # The fresh cookie keeps this session's kind (remembered or ends with the browser).
    remember = is_remembered(read_session_token(settings, request.cookies.get(COOKIE_NAME) or ""))
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    user.session_version += 1
    audit.record(
        db, request, user, "auth.change_password", "user", user.id, {"was_temporary": was_temporary}, commit=False
    )
    db.commit()
    # Keep this browser logged in with a fresh cookie; other sessions are logged out.
    resp = Response(status_code=204)
    _set_session_cookie(resp, settings, user, remember)
    _delete_step_up_cookie(resp, settings)  # bound to the old session: confirm again after a password change
    return resp


@router.post("/totp/setup", response_model=TotpSetupOut)
def totp_setup(request: Request, db: DbDep, user: UserDep) -> TotpSetupOut:
    if user.role != "super_admin":
        # 2-step verification is an optional extra for super admins only (decided 2026-09-25).
        raise ApiError(403, "forbidden", "2-step verification is only available for super admins")
    if user.totp_enabled:
        # Replacing the secret would let a stolen session move 2FA to another phone without the password.
        raise ApiError(409, "totp_already_enabled", "2-step verification is already on. Turn it off first.")
    secret = new_totp_secret()
    user.totp_pending_secret = seal_totp(request.app.state.secret_box, secret)
    audit.record(db, request, user, "auth.totp_setup", "user", user.id, commit=False)
    db.commit()
    return TotpSetupOut(secret=secret, otpauth_uri=totp_uri(secret, user.username))


@router.post("/totp/enable", status_code=204)
def totp_enable(body: TotpCodeIn, request: Request, db: DbDep, user: UserDep) -> Response:
    if user.role != "super_admin":
        raise ApiError(403, "forbidden", "2-step verification is only available for super admins")
    if not user.totp_pending_secret:
        raise ApiError(400, "totp_not_setup", "Start 2FA setup first")
    pending = _totp_plain(request, user.totp_pending_secret)
    if totp_counter(pending, body.code) is None:
        raise ApiError(400, "invalid_totp", "The 2FA code is wrong or expired")
    user.totp_secret = seal_totp(request.app.state.secret_box, pending)
    user.totp_pending_secret = None
    user.totp_enabled = True
    audit.record(db, request, user, "auth.totp_enable", "user", user.id, commit=False)
    db.commit()
    return Response(status_code=204)


@router.post("/totp/disable", status_code=204)
def totp_disable(body: TotpDisableIn, request: Request, db: DbDep, user: UserDep) -> Response:
    # Both the password and a current code (security review C16): a stolen session plus the password alone can't
    # remove 2FA. Wrong ones count towards the sign-in lockout; a code works once.
    if not check_own_password(request, db, user, body.password, "auth.totp_disable"):
        audit.record(db, request, user, "auth.totp_disable_denied", "user", user.id, {"reason": "wrong_password"})
        raise ApiError(400, "wrong_password", "Password is wrong")
    if has_totp(user):
        reason = check_own_totp(request, db, user, body.code, "auth.totp_disable")
        if reason is not None:
            audit.record(db, request, user, "auth.totp_disable_denied", "user", user.id, {"reason": reason})
            raise ApiError(400, "invalid_totp", "The 2FA code is wrong or expired")
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_pending_secret = None
    audit.record(db, request, user, "auth.totp_disable", "user", user.id, commit=False)
    db.commit()
    return Response(status_code=204)


# ---- Sign-in options (the sign-in page reads them without a session; super admins change them) ----------------


class AuthOptionsOut(BaseModel):
    # Show "Remember me on this computer" on the sign-in page.
    allow_remember: bool
    # How long a remembered sign-in lasts (ORBIT_REMEMBER_DAYS).
    remember_days: int
    # How long any other sign-in lasts at most (ORBIT_SESSION_HOURS); it also ends when the browser closes.
    session_hours: int
    # A remembered sign-in also ends after this many days without use (auth.remember_idle_days).
    remember_idle_days: int
    # How long one "Confirm it's you" lasts, in minutes (5, 15, 30 or 60; auth.step_up_minutes).
    step_up_minutes: int


class AuthOptionsIn(BaseModel):
    allow_remember: bool | None = None
    remember_idle_days: int | None = Field(default=None, ge=1, le=30)
    step_up_minutes: Literal[5, 15, 30, 60] | None = None


def _options_out(db: Session, settings: Settings) -> AuthOptionsOut:
    return AuthOptionsOut(
        allow_remember=remember_allowed(db),
        remember_days=settings.remember_days,
        session_hours=settings.session_hours,
        remember_idle_days=remember_idle_days(db),
        step_up_minutes=step_up_minutes_setting(db),
    )


@router.get("/options", response_model=AuthOptionsOut)
def auth_options(db: DbDep, settings: SettingsDep) -> AuthOptionsOut:
    """What the sign-in page offers. No session needed (the page shows it before anyone signs in)."""
    return _options_out(db, settings)


@router.patch("/options", response_model=AuthOptionsOut)
def update_auth_options(
    body: AuthOptionsIn, request: Request, db: DbDep, settings: SettingsDep, user: SuperAdminStepUpDep
) -> AuthOptionsOut:
    """Turn "Remember me on this computer" on or off (super admins, after "Confirm it's you"). Off also ends the
    sign-ins already remembered (deps.session_user), so a shared PC or RDP server doesn't stay signed in.
    remember_idle_days: a remembered sign-in also ends after that many days without use."""
    detail: dict[str, dict[str, object]] = {}
    before = remember_allowed(db)
    if body.allow_remember is not None and body.allow_remember != before:
        set_setting(db, REMEMBER_SETTING, body.allow_remember, user)
        detail["allow_remember"] = {"from": before, "to": body.allow_remember}
    idle_before = remember_idle_days(db)
    if body.remember_idle_days is not None and body.remember_idle_days != idle_before:
        set_setting(db, REMEMBER_IDLE_SETTING, body.remember_idle_days, user)
        detail["remember_idle_days"] = {"from": idle_before, "to": body.remember_idle_days}
    minutes_before = step_up_minutes_setting(db)
    if body.step_up_minutes is not None and body.step_up_minutes != minutes_before:
        set_setting(db, STEP_UP_SETTING, body.step_up_minutes, user)
        detail["step_up_minutes"] = {"from": minutes_before, "to": body.step_up_minutes}
    if detail:
        audit.record(db, request, user, "auth.options", detail=detail, commit=False)
    db.commit()
    return _options_out(db, settings)
