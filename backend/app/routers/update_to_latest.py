"""Update to latest on the device page (request 146, app/update_to_latest.py).

- GET  /devices/{id}/agent/update-to-latest   what the button shows: the versions, the way, the market-hours note
- POST /devices/{id}/agent/update-to-latest   {confirm: "update"}: warns the PC's users, then updates it
                                              now; devices.manage + remote.control + "confirm
                                              it's you"; audited as agent.update_to_latest
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from .. import agent_updates as au
from .. import helper_repair as hr
from .. import update_to_latest as utl
from ..control import record_control, require_device_control
from ..deps import DbDep, ScopeDep, SettingsDep, UserDep
from ..errors import ApiError, forbidden, not_found
from ..linux import is_linux
from ..mesh import MeshError
from ..models import Device
from ..permissions import has_permission
from ..timeutil import utcnow
from .update_now import SCRIPT as CHECK_SCRIPT
from .update_now import parse_result

router = APIRouter(tags=["agent-updates"])
Way = Literal["update_now", "repair"]


class UpdatePlanOut(BaseModel):
    outdated: bool  # the PC runs an older PC Helper than the one new installs get (the button shows)
    can_update: bool
    blocker: str | None
    current_version: str | None
    target_version: str | None
    path: Way | None
    market_hours: bool  # a trading PC while the market is open: the update runs now anyway
    market_hours_note: str | None
    held: str | None = None  # updates are on hold for this PC: the admin must confirm
    warning_text: str


class UpdateIn(BaseModel):
    confirm: str = Field(default="", max_length=32)
    confirm_hold: bool = False  # the PC's updates are on hold: update it anyway


class UpdateOut(BaseModel):
    started: bool
    path: Way
    message: str  # plain words for the admin
    job_id: int | None  # the repair job, when the repair way was used
    from_version: str | None
    to_version: str
    market_hours_overridden: bool
    warning_sent: bool
    warning_note: str


@router.get("/devices/{device_id}/agent/update-to-latest", response_model=UpdatePlanOut)
def update_plan(device_id: int, db: DbDep, settings: SettingsDep, user: UserDep, scope: ScopeDep) -> UpdatePlanOut:
    if not (has_permission(user, "devices.manage") and has_permission(user, "remote.control")):
        raise forbidden("Missing permission: devices.manage and remote.control")
    d = db.get(Device, device_id)
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    out = UpdatePlanOut(
        outdated=False,
        can_update=False,
        blocker=None,
        current_version=utl.current_version(db, d),
        target_version=None,
        path=None,
        market_hours=False,
        market_hours_note=None,
        warning_text=utl.WARNING_TEXT,
    )
    if is_linux(d) or d.state != "approved":
        return out  # no button
    installer = hr.pick_installer(db, settings, out.current_version)
    if installer is not None:
        out.target_version = installer.version
        out.outdated = out.current_version is None or au.compare_versions(out.current_version, installer.version) < 0
    if not out.outdated:
        return out
    if not scope.manages_device(d):
        out.blocker = "You can view this PC but not control it"
        return out
    try:
        p = utl.plan(db, settings, d, utcnow())
    except utl.UpdateRefusedError as exc:
        out.blocker = exc.detail
        return out
    if p.path == "repair":
        try:
            utl.check_repair(db, d, utcnow())
        except utl.UpdateRefusedError as exc:
            out.blocker = exc.detail
            out.target_version, out.path = p.target, p.path
            return out
    out.can_update, out.target_version, out.path = True, p.target, p.path  # type: ignore[assignment]
    out.market_hours, out.market_hours_note = p.hold is not None, p.hold
    out.held = p.update_hold
    return out


@router.post("/devices/{device_id}/agent/update-to-latest", response_model=UpdateOut)
def update_to_latest(
    device_id: int, body: UpdateIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> UpdateOut:
    if not has_permission(user, "devices.manage"):
        record_control(
            db, request, user, utl.ACTION, None, "refused", "missing_permission:devices.manage", device_id=device_id
        )
        raise forbidden("Missing permission: devices.manage")
    d = require_device_control("remote.control", utl.ACTION)(device_id, request, db, user, scope).device
    settings = request.app.state.settings
    now = utcnow()

    def refuse(status: int, code: str, message: str) -> ApiError:
        record_control(db, request, user, utl.ACTION, d, "refused", code)
        return ApiError(status, code, message)

    if body.confirm.strip().lower() != utl.CONFIRM_WORD:
        raise refuse(422, "confirm_word", f"Type {utl.CONFIRM_WORD} to confirm")
    try:
        p = utl.plan(db, settings, d, now)
        if p.path == "repair":
            utl.check_repair(db, d, now)
    except utl.UpdateRefusedError as exc:
        raise refuse(exc.status, exc.code, exc.detail) from exc
    if p.update_hold and not body.confirm_hold:
        raise refuse(409, "update_held", f"Updates are on hold for this PC ({p.update_hold}). Confirm to update it anyway.")
    if request.app.state.agent_limiter.hit(f"update-to-latest:{d.id}", *utl.LIMIT):
        raise refuse(429, "too_many_requests", "Updated a moment ago: give the PC five minutes")
    overridden = p.hold is not None  # the only place the market-hours hold is skipped
    mesh = request.app.state.mesh
    warned, warn_note = utl.warn_users(mesh, d, user)
    path: Way = p.path  # type: ignore[assignment]
    detail: dict[str, object] = {
        "from_version": p.current,
        "to_version": p.target,
        "path": path,
        "market_hours_overridden": overridden,
        "warning_sent": warned,
        "warning_note": warn_note,
    }
    if overridden:
        detail["note"] = "market hours overridden: " + (p.hold or "")
    job_id: int | None = None
    said = ""
    if path == "update_now":
        rollout_id = utl.start_update_now(db, d, p, user, now)
        try:
            result = mesh.run_command(d.mesh_node_id, CHECK_SCRIPT, shell="powershell", timeout_seconds=45)
            ok, code, output = parse_result(result)
        except MeshError as exc:
            ok, code, output = False, "", str(exc)
        if not ok:
            utl.undo_update_now(db, d, rollout_id, now)
            detail["update_now_failed"] = (output or code or "no answer")[:200]
            path = "repair"
            detail["path"] = path
            try:
                utl.check_repair(db, d, now)
            except utl.UpdateRefusedError as exc:
                record_control(db, request, user, utl.ACTION, d, "failed", exc.code, detail=detail)
                raise ApiError(exc.status, exc.code, exc.detail) from exc
        else:
            said = "The PC's updater was told to update now"
            detail["rollout_id"] = rollout_id
    if path == "repair":
        job = hr.make_job(db, d, p.installer, user, why="update to latest")
        db.flush()
        job_id = int(job.id)
        detail["job_id"] = job_id
        said = "Repair PC Helper started; it installs the latest PC Helper (2 to 6 minutes)"
        db.commit()
    record_control(db, request, user, utl.ACTION, d, "ok", detail=detail)
    return UpdateOut(
        started=True,
        path=path,
        message=f"{said}. {warn_note}.",
        job_id=job_id,
        from_version=p.current,
        to_version=p.target,
        market_hours_overridden=overridden,
        warning_sent=warned,
        warning_note=warn_note,
    )
