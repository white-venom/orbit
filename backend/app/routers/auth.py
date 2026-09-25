"""Login, logout, current user, password change and TOTP."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit
from ..config import Settings
from ..deps import DbDep, SessionUserDep, SettingsDep, UserDep
from ..errors import ApiError
from ..models import User
from ..permissions import effective_permissions, effective_scope
from ..schemas import ChangePasswordIn, LoginIn, LoginOut, PasswordIn, TotpCodeIn, TotpSetupOut, UserOut
from ..security import (
    COOKIE_NAME,
    DUMMY_HASH,
    LoginLimiter,
    TotpReplayGuard,
    hash_password,
    make_session_token,
    new_totp_secret,
    totp_counter,
    totp_uri,
    verify_password,
)
from ..timeutil import utcnow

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


def check_own_password(request: Request, db: Session, user: User, password: str, action: str) -> bool:
    """Step-up check of the acting user's own password (change-password, 2FA off, reset-password).

    Shares the login lockout: wrong passwords here count as failed logins for this username and IP,
    so a stolen session can't be used to guess the password. Raises 429 while locked.
    """
    limiter = _limiter(request)
    ip = audit.client_ip(request)
    wait = limiter.locked_for(user.username, ip)
    if wait:
        audit.record(db, request, user, f"{action}_locked", "user", user.id)
        raise _locked_error(wait)
    if verify_password(user.password_hash, password):
        return True
    limiter.failure(user.username, ip)
    return False


def _set_session_cookie(response: Response, settings: Settings, user: User) -> None:
    response.set_cookie(
        COOKIE_NAME,
        make_session_token(settings, user.id, user.session_version),
        max_age=settings.session_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, request: Request, response: Response, db: DbDep, settings: SettingsDep) -> LoginOut:
    limiter = _limiter(request)
    ip = audit.client_ip(request)
    wait = limiter.locked_for(body.username, ip)
    if wait:
        audit.record(db, request, None, "auth.login_locked", detail={"username": body.username}, username=body.username)
        raise ApiError(
            429,
            "too_many_attempts",
            f"Too many failed logins. Try again in {wait} seconds.",
            {"Retry-After": str(wait)},
        )

    user = db.scalar(select(User).where(func.lower(User.username) == body.username.strip().lower()))
    ok = verify_password(user.password_hash if user else DUMMY_HASH, body.password)
    if not user or not ok or not user.is_active:
        limiter.failure(body.username, ip)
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
        step = totp_counter(user.totp_secret, body.totp_code)
        # A code is accepted once: a replayed (e.g. shoulder-surfed) code is refused like a wrong one.
        if step is None or not _totp_guard(request).accept(user.id, step):
            limiter.failure(body.username, ip)
            reason = "invalid_totp" if step is None else "totp_reused"
            audit.record(db, request, user, "auth.login_failed", "user", user.id, {"reason": reason})
            raise ApiError(401, "invalid_totp", "The 2FA code is wrong or expired")

    limiter.success(body.username, ip)
    user.last_login_at = utcnow()
    audit.record(db, request, user, "auth.login", "user", user.id, commit=False)
    db.commit()
    _set_session_cookie(response, settings, user)
    return LoginOut(user=user_out(user))


@router.post("/logout", status_code=204)
def logout(request: Request, db: DbDep, user: SessionUserDep, settings: SettingsDep) -> Response:
    user.session_version += 1  # invalidates this user's session cookies
    audit.record(db, request, user, "auth.logout", "user", user.id, commit=False)
    db.commit()
    resp = Response(status_code=204)
    resp.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=settings.cookie_secure, samesite="strict")
    return resp


@router.get("/me", response_model=UserOut)
def me(user: SessionUserDep) -> UserOut:
    return user_out(user)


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
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    user.session_version += 1
    audit.record(
        db, request, user, "auth.change_password", "user", user.id, {"was_temporary": was_temporary}, commit=False
    )
    db.commit()
    # Keep this browser logged in with a fresh cookie; other sessions are logged out.
    resp = Response(status_code=204)
    _set_session_cookie(resp, settings, user)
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
    user.totp_pending_secret = secret
    audit.record(db, request, user, "auth.totp_setup", "user", user.id, commit=False)
    db.commit()
    return TotpSetupOut(secret=secret, otpauth_uri=totp_uri(secret, user.username))


@router.post("/totp/enable", status_code=204)
def totp_enable(body: TotpCodeIn, request: Request, db: DbDep, user: UserDep) -> Response:
    if user.role != "super_admin":
        raise ApiError(403, "forbidden", "2-step verification is only available for super admins")
    if not user.totp_pending_secret:
        raise ApiError(400, "totp_not_setup", "Start 2FA setup first")
    if totp_counter(user.totp_pending_secret, body.code) is None:
        raise ApiError(400, "invalid_totp", "The 2FA code is wrong or expired")
    user.totp_secret = user.totp_pending_secret
    user.totp_pending_secret = None
    user.totp_enabled = True
    audit.record(db, request, user, "auth.totp_enable", "user", user.id, commit=False)
    db.commit()
    return Response(status_code=204)


@router.post("/totp/disable", status_code=204)
def totp_disable(body: PasswordIn, request: Request, db: DbDep, user: UserDep) -> Response:
    if not check_own_password(request, db, user, body.password, "auth.totp_disable"):
        audit.record(db, request, user, "auth.totp_disable_denied", "user", user.id, {"reason": "wrong_password"})
        raise ApiError(400, "wrong_password", "Password is wrong")
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_pending_secret = None
    audit.record(db, request, user, "auth.totp_disable", "user", user.id, commit=False)
    db.commit()
    return Response(status_code=204)
