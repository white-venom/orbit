"""FastAPI dependencies: settings, provider, current user, permissions, scope."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from .config import Settings
from .db import get_db
from .errors import ApiError, forbidden
from .models import User
from .permissions import has_permission
from .providers.base import Provider
from .scope import Scope
from .security import COOKIE_NAME, read_session_token

DbDep = Annotated[Session, Depends(get_db)]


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


def get_scope(db: DbDep, user: UserDep) -> Scope:
    return Scope.for_user(db, user)


ScopeDep = Annotated[Scope, Depends(get_scope)]
