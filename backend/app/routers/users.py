"""Staff user management (super admin only) and the permission catalog."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from sqlalchemy import func, select

from .. import audit
from ..deps import DbDep, SuperAdminDep, check_step_up
from ..errors import ApiError, not_found
from ..models import Branch, Event, Room, User
from ..permissions import CATALOG, MAX_SUPER_ADMINS, normalize_permissions
from ..schemas import PermissionOut, ResetPasswordIn, ScopeModel, UserCreateIn, UserList, UserOut, UserPatchIn
from ..security import hash_password
from .auth import check_own_password, has_totp, user_out

router = APIRouter(tags=["users"])


def _active_super_admins(db: DbDep, exclude_id: int | None = None) -> int:
    q = select(func.count()).select_from(User).where(User.role == "super_admin", User.is_active.is_(True))
    if exclude_id is not None:
        q = q.where(User.id != exclude_id)
    return int(db.scalar(q) or 0)


def _limit_error() -> ApiError:
    return ApiError(409, "super_admin_limit", f"Only {MAX_SUPER_ADMINS} active super admins are allowed")


def _check_scope(db: DbDep, scope: ScopeModel) -> dict[str, object]:
    if scope.branch_ids:
        found = set(db.scalars(select(Branch.id).where(Branch.id.in_(scope.branch_ids))).all())
        if missing := set(scope.branch_ids) - found:
            raise ApiError(422, "validation_error", f"Unknown branch ids: {sorted(missing)}")
    if scope.room_ids:
        found = set(db.scalars(select(Room.id).where(Room.id.in_(scope.room_ids))).all())
        if missing := set(scope.room_ids) - found:
            raise ApiError(422, "validation_error", f"Unknown room ids: {sorted(missing)}")
    return {"all": scope.all, "branch_ids": sorted(set(scope.branch_ids)), "room_ids": sorted(set(scope.room_ids))}


# ---- Changes to super admin accounts (security review D2) ----------------------------------------------
# One super admin changing the other (or making someone a super admin) must confirm it's them (step-up) and
# raises a warning event, so the other super admin sees it on the Overview.


def _admin_event(db: DbDep, admin: User, title: str) -> None:
    db.add(Event(severity="warning", kind="admin_account_changed", title=f"Super admin {admin.username} {title}"[:255]))


def _stored_scope(user: User) -> dict[str, object]:
    """The stored scope in _check_scope's shape (a super admin's stored scope matters once they are demoted)."""
    s = user.scope or {}
    return {
        "all": bool(s.get("all", False)),
        "branch_ids": sorted({int(x) for x in s.get("branch_ids", [])}),
        "room_ids": sorted({int(x) for x in s.get("room_ids", [])}),
    }


def _what_changed(user: User, new: dict[str, Any]) -> list[str]:
    """Plain words for the fields that really change (new = normalised values of the PATCH body)."""
    parts: list[str] = []
    if "role" in new and new["role"] != user.role:
        parts.append("made super admin" if new["role"] == "super_admin" else "demoted to staff")
    if "is_active" in new and new["is_active"] != user.is_active:
        parts.append("reactivated" if new["is_active"] else "deactivated")
    if "full_name" in new and new["full_name"] != user.full_name:
        parts.append("name")
    if "designation" in new and new["designation"] != user.designation:
        parts.append("designation")
    if "permissions" in new and new["permissions"] != normalize_permissions(user.permissions):
        parts.append("rights")
    if "scope" in new and new["scope"] != _stored_scope(user):
        parts.append("access")
    return parts


@router.get("/permissions", response_model=list[PermissionOut])
def permission_catalog(_: SuperAdminDep) -> list[PermissionOut]:
    return [PermissionOut(**p) for p in CATALOG]


@router.get("/users", response_model=UserList)
def list_users(db: DbDep, _: SuperAdminDep) -> UserList:
    users = db.scalars(select(User).order_by(User.id)).all()
    return UserList(items=[user_out(u) for u in users], total=len(users))


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(body: UserCreateIn, request: Request, db: DbDep, admin: SuperAdminDep) -> UserOut:
    if db.scalar(select(User.id).where(func.lower(User.username) == body.username.lower())):
        raise ApiError(409, "username_taken", "This username already exists")
    if body.role == "super_admin" and _active_super_admins(db) >= MAX_SUPER_ADMINS:
        raise _limit_error()
    scope = _check_scope(db, body.scope)
    if body.role == "super_admin":
        check_step_up(request, admin)
    user = User(
        username=body.username,
        full_name=body.full_name,
        designation=body.designation,
        role=body.role,
        password_hash=hash_password(body.password),
        permissions=normalize_permissions(body.permissions),
        scope=scope,
        is_active=True,
        must_change_password=True,  # the admin chose it; the user replaces it at first login
    )
    db.add(user)
    db.flush()
    if user.role == "super_admin":
        _admin_event(db, admin, f"created the super admin account {user.username}")
    audit.record(
        db,
        request,
        admin,
        "user.create",
        "user",
        user.id,
        {"username": user.username, "role": user.role, "permissions": user.permissions, "scope": user.scope},
        commit=False,
    )
    db.commit()
    return user_out(user)


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(user_id: int, body: UserPatchIn, request: Request, db: DbDep, admin: SuperAdminDep) -> UserOut:
    user = db.get(User, user_id)
    if user is None:
        raise not_found("User")
    changes = body.model_dump(exclude_unset=True)
    self_block = changes.get("is_active") is False or ("role" in changes and changes["role"] != user.role)
    if user.id == admin.id and self_block:
        raise ApiError(409, "cannot_modify_self", "You can't deactivate or demote yourself")
    new_role = changes.get("role") or user.role
    new_active = changes["is_active"] if changes.get("is_active") is not None else user.is_active
    becomes_active_sa = new_role == "super_admin" and new_active
    was_active_sa = user.role == "super_admin" and user.is_active
    if becomes_active_sa and not was_active_sa and _active_super_admins(db, exclude_id=user.id) >= MAX_SUPER_ADMINS:
        raise _limit_error()
    new: dict[str, Any] = {k: v for k, v in changes.items() if v is not None and k not in ("permissions", "scope")}
    if changes.get("permissions") is not None:
        new["permissions"] = normalize_permissions(changes["permissions"])
    if body.scope is not None:
        new["scope"] = _check_scope(db, body.scope)
    # Another super admin's account (or one that becomes super admin): confirm it's you, and tell everyone.
    changed = _what_changed(user, new)
    touches_super_admin = user.role == "super_admin" or new_role == "super_admin"
    if touches_super_admin and user.id != admin.id and changed:
        check_step_up(request, admin)
        _admin_event(db, admin, f"changed {user.username}: {', '.join(changed)}")
    if "full_name" in new:
        user.full_name = new["full_name"]
    if "designation" in new:
        user.designation = new["designation"]
    if "role" in new:
        user.role = new["role"]
    if "permissions" in new:
        user.permissions = new["permissions"]
    if "scope" in new:
        user.scope = new["scope"]
    if "is_active" in new:
        user.is_active = new["is_active"]
        if not user.is_active:
            user.session_version += 1
    audit.record(
        db,
        request,
        admin,
        "user.update",
        "user",
        user.id,
        {"changes": body.model_dump(exclude_unset=True, mode="json")},
        commit=False,
    )
    db.commit()
    return user_out(user)


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_password(user_id: int, body: ResetPasswordIn, request: Request, db: DbDep, admin: SuperAdminDep) -> Response:
    user = db.get(User, user_id)
    if user is None:
        raise not_found("User")
    if user.id == admin.id:
        # Your own password is changed in Settings, which asks for the current password.
        raise ApiError(409, "cannot_modify_self", "Use Settings > Change password to change your own password")
    if has_totp(admin):
        # With 2FA on, the password alone is not enough: "Confirm it's you" with a code first (security review C16).
        check_step_up(request, admin)
    # Step-up check: the admin must re-enter their own password (shares the login lockout).
    if not check_own_password(request, db, admin, body.admin_password, "user.reset_password"):
        audit.record(db, request, admin, "user.reset_password_denied", "user", user.id, {"reason": "wrong_password"})
        raise ApiError(400, "wrong_password", "Your password is wrong")
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = True  # the admin knows it, so it is only temporary
    user.session_version += 1  # logs the user out everywhere
    if user.role == "super_admin":
        _admin_event(db, admin, f"reset the password of the super admin {user.username}")
    audit.record(db, request, admin, "user.reset_password", "user", user.id, commit=False)
    db.commit()
    return Response(status_code=204)
