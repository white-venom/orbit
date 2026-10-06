"""Guard rails for Phase 2 control actions (remote desktop, screenshots, power, scripts, software installs).

Every control endpoint uses one of the two dependencies below. A request passes only when:
1. the user has the right (permissions.py, e.g. "power.control");
2. the device exists and the user can see it (else 404, like every other device route);
3. the device is approved (pending and retired devices are never controlled);
4. the device is in the user's *manage* scope (scope.py): a server the user sees only because it serves one of
   their branches is refused;
   a Windows-only action (screenshot, message, Windows updates, software install) is refused for a Linux device
   (409 "windows_only", app/linux.py);
5. the user confirmed it's them within the last 5 minutes (step-up, deps.py). This is checked last, so nobody
   is asked for a password for something that is refused anyway.

`record_control` writes one audit entry per device and action with the target (id + name) and the result:
ok, failed, or refused with a reason. Refusals of steps 1-4 are audited by the dependencies themselves; a
missing step-up is not (the browser asks for the password and sends the request again).

Usage:

    Target = Annotated[ControlTarget, Depends(require_device_control("power.control", "power.restart"))]

    @router.post("/devices/{device_id}/restart")
    def restart(target: Target, ...):
        ...
        record_control(db, request, target.user, "power.restart", target.device, "ok")

    Bulk = Annotated[BulkControl, Depends(require_bulk_control("scripts.run", "scripts.run"))]

    @router.post("/scripts/run")
    def run(body: RunIn, bulk: Bulk, ...):
        devices = bulk.check(body.device_ids)   # refuses the whole request if any device is not allowed
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit
from . import linux as linux_os
from .deps import DbDep, ScopeDep, UserDep, check_step_up
from .errors import ApiError, forbidden, not_found
from .models import Device, User
from .permissions import has_permission
from .scope import Scope

ControlResult = Literal["ok", "failed", "refused"]
MAX_BULK_DEVICES = 2000


def record_control(
    db: Session,
    request: Request,
    user: User,
    action: str,
    device: Device | None,
    result: ControlResult,
    reason: str | None = None,
    detail: dict[str, Any] | None = None,
    device_id: int | None = None,
    commit: bool = True,
) -> None:
    """One audit entry for one device and one control action. `device` None (an id the user can't see):
    pass `device_id`; the name is left out so nothing leaks through the audit log."""
    target_id = device.id if device is not None else device_id
    entry: dict[str, Any] = {
        "target": {"id": target_id, "name": device.hostname if device is not None else None},
        "result": result,
    }
    if reason:
        entry["reason"] = reason
    if detail:
        entry.update(detail)
    audit.record(db, request, user, action, "device", target_id, entry, commit=commit)


@dataclass(frozen=True)
class ControlTarget:
    user: User
    device: Device
    scope: Scope


def _refusal(device: Device | None, scope: Scope, action: str | None = None) -> tuple[str, ApiError] | None:
    """Why this device can't be controlled (reason code + the error to send), or None when it can. A Windows-only
    action (screenshot, message, Windows updates, software install; app/linux.py) is refused for a Linux device."""
    if device is None or not scope.sees_device(device):
        return "not_found", not_found("Device")
    if device.state != "approved":
        return "not_approved", ApiError(409, "device_not_approved", "Only approved devices can be controlled")
    if not scope.manages_device(device):
        return "view_only", forbidden(
            "You can view this server because it serves your branch, but you can't control it"
        )
    windows_only = linux_os.windows_only_reason(action)
    if windows_only and linux_os.is_linux(device):
        return "windows_only", ApiError(409, "windows_only", f"{device.hostname} runs Linux. {windows_only}")
    return None


def _check_permission(db: Session, request: Request, user: User, permission: str, action: str, ids: list[int]) -> None:
    if has_permission(user, permission):
        return
    for i in ids or [None]:  # type: ignore[list-item]
        record_control(db, request, user, action, None, "refused", f"missing_permission:{permission}", device_id=i)
    raise forbidden(f"Missing permission: {permission}")


def require_device_control(permission: str, action: str | None = None) -> Callable[..., ControlTarget]:
    """Dependency for a control action on the device in the path (`{device_id}`). `action` is the audit
    action of refusals (default: the permission key)."""
    act = action or permission

    def _check(device_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> ControlTarget:
        _check_permission(db, request, user, permission, act, [device_id])
        device = db.get(Device, device_id)
        refused = _refusal(device, scope, act)
        if refused is not None or device is None:
            reason, error = refused or ("not_found", not_found("Device"))
            visible = device if reason != "not_found" else None
            record_control(db, request, user, act, visible, "refused", reason, device_id=device_id)
            raise error
        check_step_up(request, user)
        return ControlTarget(user=user, device=device, scope=scope)

    return _check


def _names(devices: list[Device], limit: int = 10) -> str:
    names = sorted(d.hostname for d in devices)
    more = len(names) - limit
    return ", ".join(names[:limit]) + (f" and {more} more" if more > 0 else "")


@dataclass
class BulkControl:
    """What require_bulk_control gives the endpoint: call check(ids) with the ids from the request body."""

    db: Session
    request: Request
    user: User
    scope: Scope
    permission: str
    action: str

    def check(self, device_ids: list[int]) -> list[Device]:
        """The devices, in the order asked. Refuses the whole request when any device isn't allowed and names
        them: 404 for ids the user can't see, 409 for devices not approved, 403 outside the manage scope, 409
        "windows_only" for Linux devices in a Windows-only action. Every refused device gets its own audit entry. The
        step-up is checked last."""
        ids = list(dict.fromkeys(device_ids))
        if not ids:
            raise ApiError(422, "validation_error", "Pick at least one device")
        if len(ids) > MAX_BULK_DEVICES:
            raise ApiError(422, "validation_error", f"At most {MAX_BULK_DEVICES} devices at a time")
        found = {d.id: d for d in self.db.scalars(select(Device).where(Device.id.in_(ids)))}
        refused: dict[str, list[tuple[int, Device | None]]] = {}
        for i in ids:
            d = found.get(i)
            why = _refusal(d, self.scope, self.action)
            if why is not None:
                refused.setdefault(why[0], []).append((i, d if why[0] != "not_found" else None))
        if refused:
            for reason, items in refused.items():
                for i, d in items:
                    record_control(
                        self.db, self.request, self.user, self.action, d, "refused", reason, device_id=i, commit=False
                    )
            self.db.commit()
            if "not_found" in refused:
                missing = [i for i, _ in refused["not_found"]]
                raise ApiError(404, "not_found", f"Devices not found: {', '.join(map(str, missing[:20]))}")
            if "not_approved" in refused:
                names = _names([d for _, d in refused["not_approved"] if d is not None])
                raise ApiError(
                    409, "device_not_approved", f"Only approved devices can be controlled. Not approved: {names}"
                )
            if "view_only" not in refused:  # only Linux devices left for a Windows-only action
                names = _names([d for _, d in refused["windows_only"] if d is not None])
                raise ApiError(
                    409, "windows_only", f"Linux devices: {names}. {linux_os.windows_only_reason(self.action)}"
                )
            names = _names([d for _, d in refused["view_only"] if d is not None])
            raise forbidden(f"These devices are outside the branches and rooms you can manage: {names}")
        check_step_up(self.request, self.user)
        return [found[i] for i in ids]


def require_bulk_control(permission: str, action: str | None = None) -> Callable[..., BulkControl]:
    """Dependency for a control action on many devices; the endpoint calls `.check(ids)` with the body's ids.
    The permission is checked here already (403 before anything else)."""
    act = action or permission

    def _bulk(request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> BulkControl:
        _check_permission(db, request, user, permission, act, [])
        return BulkControl(db=db, request=request, user=user, scope=scope, permission=permission, action=act)

    return _bulk
