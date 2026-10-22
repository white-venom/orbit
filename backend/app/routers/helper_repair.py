"""Repair PC Helper on one Windows PC (request 142, app/helper_repair.py).

- POST /devices/{id}/agent/repair-helper   devices.manage + remote.control + "confirm it's you"; audited as
                                           agent.repair_helper; makes the control job (one open repair per PC).
- GET  /agent/repair-installer?token=      the installer zip for the PC's SYSTEM script (one-time, 15-minute token).
Trading PCs are refused in market hours (the reply says when it may run).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse

from .. import agent_installer as ai
from .. import audit
from .. import helper_repair as hr
from ..control import record_control, require_device_control
from ..deps import DbDep, ScopeDep, SettingsDep, UserDep
from ..errors import ApiError, forbidden
from ..permissions import has_permission
from ..security import TokenExpiredError
from ..timeutil import utcnow
from .jobs import JobOut, job_out

router = APIRouter(tags=["agent-updates"])
agent_router = APIRouter(tags=["agent-updates"])
GLOBAL_DOWNLOAD_LIMIT = (120, 600.0)  # every repair download together (never per IP: NAT)
LIMIT = (2, 600.0)  # per PC: two repairs in 10 minutes


@router.post("/devices/{device_id}/agent/repair-helper", response_model=JobOut, status_code=201)
def repair_helper(device_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> JobOut:
    if not has_permission(user, "devices.manage"):
        record_control(
            db, request, user, hr.ACTION, None, "refused", "missing_permission:devices.manage", device_id=device_id
        )
        raise forbidden("Missing permission: devices.manage")
    d = require_device_control("remote.control", hr.ACTION)(device_id, request, db, user, scope).device
    try:
        installer = hr.check(db, request.app.state.settings, d, utcnow())
    except hr.RepairRefusedError as exc:
        record_control(db, request, user, hr.ACTION, d, "refused", exc.code)
        raise ApiError(exc.status, exc.code, exc.detail) from exc
    if hr.open_repair(db, d.id) is not None:
        record_control(db, request, user, hr.ACTION, d, "refused", "repair_running")
        raise ApiError(409, "repair_running", "A repair of PC Helper is already running on this PC")
    if request.app.state.agent_limiter.hit(f"repair-helper:{d.id}", *LIMIT):
        record_control(db, request, user, hr.ACTION, d, "refused", "too_many_requests")
        raise ApiError(429, "too_many_requests", "Repaired twice in the last 10 minutes: look at the PC first")
    job = hr.make_job(db, d, installer, user, why="by hand")
    record_control(
        db,
        request,
        user,
        hr.ACTION,
        d,
        "ok",
        detail={"job_id": job.id, "installer_version": installer.version},
        commit=False,
    )
    db.commit()
    return job_out(db, job, scope)


@agent_router.get("/agent/repair-installer")
def repair_installer_download(
    request: Request, db: DbDep, settings: SettingsDep, token: Annotated[str, Query(max_length=4096)]
) -> FileResponse:
    """The installer zip for a "Repair PC Helper" script. Authorised only by its one-time, 15-minute token."""
    try:
        claims = hr.read_token(settings, token)
    except TokenExpiredError as exc:
        raise ApiError(403, "token_expired", "This repair link has expired. Start Repair PC Helper again.") from exc
    if claims is None:
        raise ApiError(403, "invalid_token", "This repair link is not valid.")
    limiter = request.app.state.agent_limiter
    if limiter.hit("repair-installer:global", *GLOBAL_DOWNLOAD_LIMIT):
        raise ApiError(429, "too_many_requests", "Too many installer downloads; try again shortly")
    if limiter.hit(f"repair-installer:{claims['jti']}", *hr.DOWNLOAD_ONCE):
        raise ApiError(403, "token_used", "This repair link has already been used.")
    f = ai.by_version(ai.installer_dirs(settings), str(claims["ver"]))
    if f is None:
        raise ApiError(404, "no_installer", "That installer version is no longer on the Orbit server.")
    audit.record(
        db,
        request,
        None,
        "agent.repair_helper_download",
        "device",
        int(claims["dev"]) if isinstance(claims.get("dev"), int) else None,
        {"version": f.version, "job_id": claims.get("job")},
        username="agent:repair-helper",
    )
    return FileResponse(f.path, media_type="application/zip", filename=f.filename)
