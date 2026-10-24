"""Ping tab of the device page: POST /devices/{id}/ping starts a job, GET /ping/jobs/{id}?after=<seq> polls it,
POST /ping/jobs/{id}/stop ends it (app/ping.py has the rules and limits).

From the Orbit server: devices.view and the device must be in the user's scope. From the PC: remote.control, the same
checks as the other PC actions (approved, in scope, "Confirm it's you", remote control online). Every start is
audited as ping.start (who, PC, source, kind, addresses, options)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from .. import ping as pg
from ..control import record_control, require_device_control
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import ApiError, forbidden, not_found
from ..linux import is_linux
from ..models import Device
from ..permissions import has_permission
from ..remote import mesh_link

router = APIRouter(tags=["ping"])
ACTION = "ping.start"


class PingIn(BaseModel):
    source: str = "server"  # server | pc
    kind: str = "ping"  # ping | port | trace
    device_ips: list[str] = []  # the PC's own addresses
    extra: str | None = None  # typed addresses or names, separated by space or comma
    port: int | None = None
    count: int | None = 4  # null = non-stop
    interval: float = 1.0
    timeout: float = 2.0
    size: int = 32


def manager(request: Request) -> pg.PingManager:
    m = getattr(request.app.state, "ping_jobs", None)
    if m is None:
        m = request.app.state.ping_jobs = pg.PingManager()
    return m  # type: ignore[no-any-return]


@router.post("/devices/{device_id}/ping")
def start_ping(
    device_id: int, body: PingIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> dict[str, Any]:
    from_pc = body.source == "pc"
    if from_pc:
        d = require_device_control("remote.control", ACTION)(device_id, request, db, user, scope).device
    else:
        if not has_permission(user, "devices.view"):
            record_control(
                db, request, user, ACTION, None, "refused", "missing_permission:devices.view", device_id=device_id
            )
            raise forbidden("Missing permission: devices.view")
        d = db.get(Device, device_id)
        if d is None or not scope.sees_device(d):
            record_control(db, request, user, ACTION, None, "refused", "not_found", device_id=device_id)
            raise not_found("Device")

    def refuse(status: int, code: str, message: str) -> ApiError:
        record_control(db, request, user, ACTION, d, "refused", code)
        return ApiError(status, code, message)

    own = {str(i.get("ip")) for i in (d.ips or []) if isinstance(i, dict) and i.get("ip")}
    picked = list(dict.fromkeys(body.device_ips))
    if any(ip not in own for ip in picked):
        raise refuse(422, "validation_error", "Those addresses do not belong to this PC")
    super_admin = user.role == "super_admin"
    typed = pg.split_typed(body.extra)
    try:
        targets = list(dict.fromkeys(picked + [pg.check_target(t, own, super_admin) for t in typed]))
        opts = pg.check_options(
            body.source, body.kind, targets, body.port, body.count, body.interval, body.timeout, body.size
        )
    except ApiError as exc:
        record_control(db, request, user, ACTION, d, "refused", "validation_error", detail={"reason_text": exc.detail})
        raise
    node_id = None
    if from_pc:
        if is_linux(d):
            raise refuse(409, "not_windows", "Ping from this PC is for Windows PCs")
        link = mesh_link(db, d)
        if not link.linked or not d.mesh_node_id:
            raise refuse(409, "no_mesh_link", link.reason or "This device has no remote-control link")
        if link.online is False:
            raise refuse(409, "device_offline", "The PC is off or its remote control isn't connected")
        node_id = d.mesh_node_id
    try:
        job = manager(request).start(
            user.id, user.username, d.id, opts, request.app.state.mesh if from_pc else None, node_id
        )
    except ApiError as exc:
        record_control(db, request, user, ACTION, d, "refused", exc.code)
        raise
    record_control(
        db,
        request,
        user,
        ACTION,
        d,
        "ok",
        detail={
            "source": opts.source,
            "kind": opts.kind,
            "targets": opts.targets,
            "port": opts.port,
            "count": opts.count if opts.count is not None else "non-stop",
            "interval": opts.interval,
            "timeout": opts.timeout,
            "size": opts.size,
        },
    )
    return job.view()


def _job(request: Request, user: Any, job_id: str) -> pg.Job:
    job = manager(request).get(job_id)
    if job is None or (job.user_id != user.id and user.role != "super_admin"):
        raise not_found("Ping")
    return job


@router.get("/ping/jobs/{job_id}")
def poll_ping(job_id: str, request: Request, user: UserDep, after: int = 0) -> dict[str, Any]:
    return _job(request, user, job_id).view(after)


@router.post("/ping/jobs/{job_id}/stop")
def stop_ping(job_id: str, request: Request, user: UserDep) -> dict[str, Any]:
    job = _job(request, user, job_id)
    job.stop.set()
    return job.view(10**9)
