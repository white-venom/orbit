"""Login, logout, current user, password change and TOTP."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from sqlalchemy import func, select

from .. import audit
from ..deps import DbDep, SettingsDep, UserDep
from ..errors import ApiError
from ..models import User
from ..permissions import effective_permissions, effective_scope
from ..schemas import ChangePasswordIn, LoginIn, LoginOut, PasswordIn, TotpCodeIn, TotpSetupOut, UserOut
from ..security import (
    COOKIE_NAME,
    DUMMY_HASH,
    hash_password,
    make_session_token,
    new_totp_secret,
    totp_uri,
    verify_password,
    verify_totp,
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
        permissions=effective_permissions(user),  # type: ignore[arg-type]
        scope=effective_scope(user),  # type: ignore[arg-type]
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


@router.post("/login", response_model=LoginOut)
def login(body: LoginIn, request: Request, response: Response, db: DbDep, settings: SettingsDep) -> LoginOut:
    limiter = request.app.state.login_limiter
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
        if not verify_totp(user.totp_secret, body.totp_code):
            limiter.failure(body.username, ip)
            audit.record(db, request, user, "auth.login_failed", "user", user.id, {"reason": "invalid_totp"})
            raise ApiError(401, "invalid_totp", "The 2FA code is wrong or expired")

    limiter.success(body.username, ip)
    user.last_login_at = utcnow()
    audit.record(db, request, user, "auth.login", "user", user.id, commit=False)
    db.commit()
    token = make_session_token(settings, user.id, user.session_version)
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=settings.session_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )
    return LoginOut(user=user_out(user))


@router.post("/logout", status_code=204)
def logout(request: Request, db: DbDep, user: UserDep, settings: SettingsDep) -> Response:
    user.session_version += 1  # invalidates this user's session cookies
    audit.record(db, request, user, "auth.logout", "user", user.id, commit=False)
    db.commit()
    resp = Response(status_code=204)
    resp.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=settings.cookie_secure, samesite="strict")
    return resp


@router.get("/me", response_model=UserOut)
def me(user: UserDep) -> UserOut:
    return user_out(user)


@router.post("/change-password", status_code=204)
def change_password(
    body: ChangePasswordIn, request: Request, db: DbDep, user: UserDep, settings: SettingsDep
) -> Response:
    if not verify_password(user.password_hash, body.current_password):
        raise ApiError(400, "wrong_password", "Current password is wrong")
    user.password_hash = hash_password(body.new_password)
    user.session_version += 1
    audit.record(db, request, user, "auth.change_password", "user", user.id, commit=False)
    db.commit()
    # Keep this browser logged in with a fresh cookie; other sessions are logged out.
    resp = Response(status_code=204)
    resp.set_cookie(
        COOKIE_NAME,
        make_session_token(settings, user.id, user.session_version),
        max_age=settings.session_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )
    return resp


@router.post("/totp/setup", response_model=TotpSetupOut)
def totp_setup(request: Request, db: DbDep, user: UserDep) -> TotpSetupOut:
    secret = new_totp_secret()
    user.totp_pending_secret = secret
    audit.record(db, request, user, "auth.totp_setup", "user", user.id, commit=False)
    db.commit()
    return TotpSetupOut(secret=secret, otpauth_uri=totp_uri(secret, user.username))


@router.post("/totp/enable", status_code=204)
def totp_enable(body: TotpCodeIn, request: Request, db: DbDep, user: UserDep) -> Response:
    if not user.totp_pending_secret:
        raise ApiError(400, "totp_not_setup", "Start 2FA setup first")
    if not verify_totp(user.totp_pending_secret, body.code):
        raise ApiError(400, "invalid_totp", "The 2FA code is wrong or expired")
    user.totp_secret = user.totp_pending_secret
    user.totp_pending_secret = None
    user.totp_enabled = True
    audit.record(db, request, user, "auth.totp_enable", "user", user.id, commit=False)
    db.commit()
    return Response(status_code=204)


@router.post("/totp/disable", status_code=204)
def totp_disable(body: PasswordIn, request: Request, db: DbDep, user: UserDep) -> Response:
    if not verify_password(user.password_hash, body.password):
        raise ApiError(400, "wrong_password", "Password is wrong")
    user.totp_enabled = False
    user.totp_secret = None
    user.totp_pending_secret = None
    audit.record(db, request, user, "auth.totp_disable", "user", user.id, commit=False)
    db.commit()
    return Response(status_code=204)
