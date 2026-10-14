"""FastAPI dependencies: settings, provider, current user, permissions, step-up, scope."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session
from starlette.responses import Response as _CookieJar

from .app_settings import DEFAULTS, get_setting
from .config import Settings
from .db import get_db
from .errors import ApiError, forbidden
from .middleware import SET_COOKIE_STATE
from .models import User
from .permissions import has_permission
from .providers.base import Provider
from .scope import Scope
from .security import (
    COOKIE_NAME,
    STEP_UP_COOKIE,
    is_remembered,
    last_used,
    read_session_token,
    read_step_up,
    step_up_minutes,
    touch_session_token,
)
from .timeutil import utcnow

DbDep = Annotated[Session, Depends(get_db)]

# app_settings key: offer "Remember me on this computer" on the sign-in page (Settings > Sign-in, super admins).
REMEMBER_SETTING = "auth.allow_remember"
# app_settings key: a remembered sign-in ends after this many days without a request (1-30).
REMEMBER_IDLE_SETTING = "auth.remember_idle_days"
# app_settings key: minutes one "Confirm it's you" lasts (5, 15, 30 or 60).
STEP_UP_SETTING = "auth.step_up_minutes"
# A remembered session's cookie gets a new last-use time at most once per hour (not on every request).
REMEMBER_TOUCH_SECONDS = 3600


def remember_allowed(db: Session) -> bool:
    return bool(get_setting(db, REMEMBER_SETTING))


def remember_idle_days(db: Session) -> int:
    """Days without use after which a remembered sign-in ends (auth.remember_idle_days, 1-30)."""
    try:
        days = int(get_setting(db, REMEMBER_IDLE_SETTING))
    except (TypeError, ValueError):
        days = int(DEFAULTS[REMEMBER_IDLE_SETTING])
    return min(max(days, 1), 30)


def step_up_minutes_setting(db: Session) -> int:
    """Minutes one "Confirm it's you" lasts (auth.step_up_minutes: 5, 15, 30 or 60; anything else is 30)."""
    return step_up_minutes(get_setting(db, STEP_UP_SETTING))


def _renewed_session_cookie(settings: Settings, token: str, max_age: int) -> bytes:
    """The Set-Cookie header of a renewed remembered session (same attributes as routers/auth.py sets at login)."""
    jar = _CookieJar()
    jar.set_cookie(
        COOKIE_NAME, token, max_age=max_age, httponly=True, secure=settings.cookie_secure, samesite="strict", path="/"
    )
    return next(v for k, v in jar.raw_headers if k == b"set-cookie")


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings  # type: ignore[no-any-return]


def get_provider(request: Request) -> Provider:
    return request.app.state.provider  # type: ignore[no-any-return]


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
ProviderDep = Annotated[Provider, Depends(get_provider)]


def _not_authenticated() -> ApiError:
    return ApiError(401, "not_authenticated", "Please log in")


def session_user(request: Request, db: DbDep, settings: SettingsDep) -> User:
    """The logged-in user, even one who still has to replace a temporary password.
    Only /auth/me, /auth/logout and /auth/change-password use this directly."""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise _not_authenticated()
    payload = read_session_token(settings, token)
    if not payload:
        raise _not_authenticated()
    try:
        user_id = int(payload.get("sub", ""))
    except ValueError as exc:
        raise _not_authenticated() from exc
    user = db.get(User, user_id)
    if user is None or not user.is_active or payload.get("sv") != user.session_version:
        raise _not_authenticated()
    if is_remembered(payload):
        if not remember_allowed(db):
            # A super admin turned "Remember me" off (e.g. Orbit is opened on shared PCs): remembered sign-ins end too.
            raise _not_authenticated()
        # Idle timeout: a remembered sign-in left on a shared PC ends after auth.remember_idle_days without use,
        # well before the remember_days maximum (security review C17).
        now = int(utcnow().timestamp())
        idle = now - last_used(payload)
        if idle > remember_idle_days(db) * 86400:
            raise _not_authenticated()
        if idle >= REMEMBER_TOUCH_SECONDS:
            # New last-use time, same sign-in id and end (the cookie never outlives the token). The API middleware
            # adds this header unless the response sets the session cookie itself (login, logout, password change).
            exp = int(payload.get("exp", now))
            cookie = _renewed_session_cookie(settings, touch_session_token(settings, payload), max(exp - now, 1))
            setattr(request.state, SET_COOKIE_STATE, cookie)
    return user


SessionUserDep = Annotated[User, Depends(session_user)]


def current_user(user: SessionUserDep) -> User:
    if user.must_change_password:
        raise ApiError(403, "password_change_required", "Set a new password before using Orbit")
    return user


UserDep = Annotated[User, Depends(current_user)]


def require_permission(permission: str) -> Callable[[User], User]:
    def _check(user: UserDep) -> User:
        if not has_permission(user, permission):
            raise forbidden(f"Missing permission: {permission}")
        return user

    return _check


def require_super_admin(user: UserDep) -> User:
    if user.role != "super_admin":
        raise forbidden("Only a super admin can do this")
    return user


SuperAdminDep = Annotated[User, Depends(require_super_admin)]


# ---- Step-up ("confirm it's you", see security.py) ----------------------------------------------------


def step_up_expires(request: Request, user: User) -> datetime | None:
    """When this browser's step-up grant for `user` ends; None when there is no valid grant for this session."""
    settings: Settings = request.app.state.settings
    return read_step_up(
        settings,
        request.cookies.get(STEP_UP_COOKIE),
        user.id,
        user.session_version,
        request.cookies.get(COOKIE_NAME),
    )


def step_up_required() -> ApiError:
    return ApiError(403, "step_up_required", "Confirm it's you: enter your password")


def check_step_up(request: Request, user: User) -> None:
    """403 step_up_required unless the user confirmed it is them in this session within the chosen time (30 min).
    For handlers that need it only in some cases (e.g. a change to a super admin account)."""
    if step_up_expires(request, user) is None:
        raise step_up_required()


def require_step_up(request: Request, user: UserDep) -> User:
    check_step_up(request, user)
    return user


StepUpDep = Annotated[User, Depends(require_step_up)]


def require_super_admin_step_up(request: Request, user: SuperAdminDep) -> User:
    """A super admin who confirmed it's them. Staff get 403 forbidden first, never the step-up prompt."""
    check_step_up(request, user)
    return user


SuperAdminStepUpDep = Annotated[User, Depends(require_super_admin_step_up)]


def get_scope(db: DbDep, user: UserDep) -> Scope:
    return Scope.for_user(db, user)


ScopeDep = Annotated[Scope, Depends(get_scope)]
