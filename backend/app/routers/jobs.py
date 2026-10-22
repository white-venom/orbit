"""Phase 2 control API: jobs (every control action, whatever its kind) and the device list for the pickers.

- GET  /jobs                              jobs the user may see, newest first
- GET  /jobs/{id}                         one job with its devices and their results
- GET  /jobs/{id}/targets/{target_id}     one device's full output
- POST /jobs/{id}/cancel                  cancel what hasn't started (the creator or a super admin)
- POST /jobs/{id}/retry                   a new job for the devices that failed or expired
- GET  /control/devices?right=            approved devices the user may control (device picker)

Who sees a job: the right of its kind (power.* -> power.control, script.run -> scripts.run, software.install ->
software.install, screenshot -> remote.screenshot, message -> messages.send, windows.update -> updates.install; super
admins see every kind) and at least one of its devices in view. Counts, names and targets include only the devices
the user sees.

Retry: a kind opts in with Handler.extra["retry"] = True, or a check function (db, job, devices, user, *, provider)
that raises an ApiError to refuse the whole retry and returns {device_id: reason} for devices its guard rules
refuse. Handler.extra["expires_in"] keeps the kind's own expiry. Kinds without "retry" answer 409
retry_not_supported (start them again from their own page).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session, joinedload

from .. import audit
from .. import jobs as jobs_core
from .. import linux as linux_os
from .. import messages as messages_core
from .. import scripts as scripts_core
from .. import software as software_core
from .. import windows_updates as updates_core
from ..control import record_control, require_bulk_control
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import ApiError, forbidden, not_found
from ..models import ControlJob, ControlJobTarget, Device, MeshNode, Room, User
from ..pc_user import pc_user_name
from ..permissions import has_permission
from ..scope import Scope
from ..timeutil import Ts, utcnow
from ..views import device_query

router = APIRouter(tags=["jobs"])

KIND_RIGHTS = {
    "script.run": "scripts.run",
    "software.install": "software.install",
    "screenshot": "remote.screenshot",
    messages_core.KIND: "messages.send",
    updates_core.KIND: "updates.install",
    "policy.apply": "restrictions.assign",  # Phase 3 "Apply now" (app/restrictions.py)
    "agent.push_install": "devices.install",  # "Install Orbit by IP" (app/push_install.py)
    "agent.repair_helper": "devices.manage",  # "Repair PC Helper" (app/helper_repair.py, request 142)
}
JOB_RIGHTS = (
    "power.control",
    "scripts.run",
    "software.install",
    "remote.screenshot",
    "messages.send",
    "updates.install",
    "restrictions.assign",
    "devices.install",
)
OUTPUT_PREVIEW = 4000  # characters of output per device in the job page; the rest via /targets/{id}
CONTROL_TYPES = ("pc", "server", "rdp_server", "shared_pc", "rdp_client")  # devices with an Orbit agent
# power.schedule: the power schedule dialog counts the devices of each room / branch it can switch.
ControlRight = Literal[
    "power.control",
    "power.schedule",
    "scripts.run",
    "software.install",
    "remote.screenshot",
    "messages.send",
    "updates.install",
]
AUDIT_DETAIL: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    scripts_core.KIND: scripts_core.audit_detail,
    software_core.KIND: software_core.audit_detail,
    messages_core.KIND: messages_core.audit_detail,
    updates_core.KIND: updates_core.audit_detail,
}


class JobCounts(BaseModel):
    queued: int = 0
    waiting: int = 0
    running: int = 0
    ok: int = 0
    failed: int = 0
    refused: int = 0
    skipped: int = 0
    cancelled: int = 0
    expired: int = 0
    total: int = 0


class JobOut(BaseModel):
    id: int
    kind: str
    title: str
    status: str
    forced: bool
    created_by: str
    created_at: Ts
    started_at: Ts | None
    finished_at: Ts | None
    expires_at: Ts | None
    schedule_id: int | None
    params: dict[str, Any]
    counts: JobCounts
    devices_label: str  # "A, B, C and 4 more" (the devices the user sees)


class JobTargetOut(BaseModel):
    id: int
    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103)
    device_type: str
    branch_name: str | None
    room_name: str | None
    status: str
    reason: str | None
    output: str | None
    output_clipped: bool  # the job page gets the first OUTPUT_PREVIEW characters
    exit_code: int | None
    attempts: int
    started_at: Ts | None
    finished_at: Ts | None


class JobDetailOut(JobOut):
    targets: list[JobTargetOut]
    can_cancel: bool
    can_retry: bool


class JobList(BaseModel):
    items: list[JobOut]
    total: int
    as_of: Ts


class RetryIn(BaseModel):
    which: Literal["failed", "expired"]


class ControlDeviceOut(BaseModel):
    id: int
    hostname: str
    type: str
    branch_id: int | None
    branch_name: str | None
    room_id: int | None
    room_name: str | None
    linked: bool  # its Orbit agent reported a MeshCentral node id; without it nothing can run there
    online: bool | None  # MeshCentral agent connected now (None: no link)
    # The PC itself by the monitoring (Zabbix): True on, False off, None unknown. With online False it tells
    # "the remote-control link is offline" (PC on) from "the PC is off".
    pc_online: bool | None = None
    power_protect: bool
    os_family: Literal["windows", "linux"] | None = None  # scripts: bash for Linux, PowerShell / cmd for Windows
    user_name: str | None = None  # the person set in the PC's details (app/pc_user.py); null = none set


class ControlDeviceList(BaseModel):
    items: list[ControlDeviceOut]
    total: int
    as_of: Ts


# ---- rights and visibility ---------------------------------------------------------------------------------------


def kind_right(kind: str) -> str | None:
    """The right a user needs to see and run jobs of this kind (None: super admins only)."""
    if kind.startswith("power."):
        return "power.control"
    return KIND_RIGHTS.get(kind)


def may_see_kind(user: User, kind: str) -> bool:
    if user.role == "super_admin":
        return True
    right = kind_right(kind)
    return right is not None and has_permission(user, right)


def _kind_filter(user: User) -> ColumnElement[bool] | None:
    if user.role == "super_admin":
        return None
    conds: list[ColumnElement[bool]] = []
    if has_permission(user, "power.control"):
        conds.append(ControlJob.kind.like("power.%"))
    others = [k for k, r in KIND_RIGHTS.items() if has_permission(user, r)]
    if others:
        conds.append(ControlJob.kind.in_(others))
    if not conds:
        raise forbidden(f"Missing permission: one of {', '.join(JOB_RIGHTS)}")
    return or_(*conds)


def _visible_targets(scope: Scope) -> Any:
    """Targets whose device the user sees (joined to Device)."""
    q = select(ControlJobTarget).join(Device, Device.id == ControlJobTarget.device_id)
    filt = scope.device_filter()
    return q.where(filt) if filt is not None else q


def _visible_job(db: Session, user: User, scope: Scope, job_id: int) -> ControlJob:
    job = db.get(ControlJob, job_id)
    if job is None or not may_see_kind(user, job.kind):
        raise not_found("Job")
    if not scope.all:
        seen = db.scalar(
            _visible_targets(scope).with_only_columns(ControlJobTarget.id).where(ControlJobTarget.job_id == job.id)
        )
        if seen is None:
            raise not_found("Job")
    return job


def _is_open(job: ControlJob) -> bool:
    return job.status in ("queued", "running")


# ---- output ------------------------------------------------------------------------------------------------------


def _label(names: list[str], total: int) -> str:
    more = total - len(names)
    return ", ".join(names) + (f" and {more} more" if more > 0 else "")


def _list_params(params: dict[str, Any]) -> dict[str, Any]:
    """The job list leaves out bulky values (a script's body); the job page has them all."""
    return {k: v for k, v in (params or {}).items() if k != "body"}


def jobs_out(db: Session, jobs: list[ControlJob], scope: Scope, full_params: bool = False) -> list[JobOut]:
    """Jobs with counts and a device label, both over the devices this user sees."""
    if not jobs:
        return []
    ids = [j.id for j in jobs]
    filt = scope.device_filter()
    q = (
        select(ControlJobTarget.job_id, ControlJobTarget.status, func.count())
        .join(Device, Device.id == ControlJobTarget.device_id)
        .where(ControlJobTarget.job_id.in_(ids))
        .group_by(ControlJobTarget.job_id, ControlJobTarget.status)
    )
    if filt is not None:
        q = q.where(filt)
    counts: dict[int, dict[str, int]] = {}
    for job_id, status, n in db.execute(q):
        c = counts.setdefault(job_id, {})
        c[status] = c.get(status, 0) + int(n)
    out: list[JobOut] = []
    for j in jobs:
        c = counts.get(j.id, {})
        total = sum(c.values())
        nq = (
            select(Device.hostname)
            .join(ControlJobTarget, ControlJobTarget.device_id == Device.id)
            .where(ControlJobTarget.job_id == j.id)
            .order_by(ControlJobTarget.id)
            .limit(3)
        )
        if filt is not None:
            nq = nq.where(filt)
        names = list(db.scalars(nq))
        out.append(
            JobOut(
                id=j.id,
                kind=j.kind,
                title=j.title,
                status=j.status,
                forced=j.forced,
                created_by=j.created_by,
                created_at=j.created_at,
                started_at=j.started_at,
                finished_at=j.finished_at,
                expires_at=j.expires_at,
                schedule_id=j.schedule_id,
                params=dict(j.params or {}) if full_params else _list_params(j.params),
                counts=JobCounts(**{k: v for k, v in c.items() if k in JobCounts.model_fields}, total=total),
                devices_label=_label(names, total),
            )
        )
    return out


def job_out(db: Session, job: ControlJob, scope: Scope) -> JobOut:
    """One job as the list shows it (for the endpoints that create jobs)."""
    return jobs_out(db, [job], scope)[0]


def _target_out(t: ControlJobTarget, full: bool = False) -> JobTargetOut:
    d = t.device
    output = t.output
    clipped = False
    if output is not None and not full and len(output) > OUTPUT_PREVIEW:
        output, clipped = output[:OUTPUT_PREVIEW], True
    room = d.room
    return JobTargetOut(
        id=t.id,
        device_id=d.id,
        hostname=d.hostname,
        user_name=pc_user_name(d.assigned_user),
        device_type=d.type,
        branch_name=room.branch.name if room is not None else None,
        room_name=room.name if room is not None else None,
        status=t.status,
        reason=t.reason,
        output=output,
        output_clipped=clipped,
        exit_code=t.exit_code,
        attempts=t.attempts,
        started_at=t.started_at,
        finished_at=t.finished_at,
    )


def _targets(db: Session, job: ControlJob, scope: Scope) -> list[ControlJobTarget]:
    q = (
        _visible_targets(scope)
        .where(ControlJobTarget.job_id == job.id)
        .options(joinedload(ControlJobTarget.device).joinedload(Device.room).joinedload(Room.branch))
        .order_by(ControlJobTarget.id)
    )
    return list(db.scalars(q).unique())


def _retry_hook(kind: str) -> Any:
    handler = jobs_core.HANDLERS.get(kind)
    return handler.extra.get("retry") if handler is not None else None


def _can_cancel(user: User, job: ControlJob) -> bool:
    return (
        _is_open(job)
        and any(t.status in ("queued", "waiting") for t in job.targets)
        and (user.role == "super_admin" or (job.created_by_id is not None and job.created_by_id == user.id))
    )


def job_detail(db: Session, user: User, scope: Scope, job: ControlJob) -> JobDetailOut:
    """One job with the devices this user sees and their results (GET /jobs/{id}); for any kind."""
    base = jobs_out(db, [job], scope, full_params=True)[0]
    return JobDetailOut(
        **base.model_dump(),
        targets=[_target_out(t) for t in _targets(db, job, scope)],
        can_cancel=_can_cancel(user, job),
        can_retry=bool(_retry_hook(job.kind)),
    )


# ---- endpoints ---------------------------------------------------------------------------------------------------


@router.get("/jobs", response_model=JobList)
def list_jobs(
    db: DbDep,
    user: UserDep,
    scope: ScopeDep,
    kind: Annotated[str | None, Query(max_length=32)] = None,
    status: Literal["queued", "running", "done", "cancelled", "open"] | None = None,
    device_id: int | None = None,
    created_by: Literal["me"] | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobList:
    conds: list[ColumnElement[bool]] = []
    kf = _kind_filter(user)
    if kf is not None:
        conds.append(kf)
    if not scope.all:
        conds.append(ControlJob.id.in_(_visible_targets(scope).with_only_columns(ControlJobTarget.job_id)))
    if kind:
        # "script.run" = that kind; "power" = every power.* kind.
        conds.append(
            ControlJob.kind == kind if "." in kind else or_(ControlJob.kind == kind, ControlJob.kind.like(f"{kind}.%"))
        )
    if status == "open":
        conds.append(ControlJob.status.in_(("queued", "running")))
    elif status:
        conds.append(ControlJob.status == status)
    if device_id is not None:
        conds.append(ControlJob.id.in_(select(ControlJobTarget.job_id).where(ControlJobTarget.device_id == device_id)))
    if created_by == "me":
        conds.append(ControlJob.created_by_id == user.id)
    total = db.scalar(select(func.count()).select_from(ControlJob).where(*conds)) or 0
    rows = list(
        db.scalars(
            select(ControlJob)
            .where(*conds)
            .order_by(ControlJob.created_at.desc(), ControlJob.id.desc())
            .offset(offset)
            .limit(limit)
        )
    )
    return JobList(items=jobs_out(db, rows, scope), total=total, as_of=utcnow())


@router.get("/jobs/{job_id}", response_model=JobDetailOut)
def get_job(job_id: int, db: DbDep, user: UserDep, scope: ScopeDep) -> JobDetailOut:
    return job_detail(db, user, scope, _visible_job(db, user, scope, job_id))


@router.get("/jobs/{job_id}/targets/{target_id}", response_model=JobTargetOut)
def get_job_target(job_id: int, target_id: int, db: DbDep, user: UserDep, scope: ScopeDep) -> JobTargetOut:
    job = _visible_job(db, user, scope, job_id)
    t = db.get(ControlJobTarget, target_id)
    if t is None or t.job_id != job.id or not scope.sees_device(t.device):
        raise not_found("Device of this job")
    return _target_out(t, full=True)


@router.post("/jobs/{job_id}/cancel", response_model=JobDetailOut)
def cancel_job(job_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> JobDetailOut:
    job = _visible_job(db, user, scope, job_id)
    if not _is_open(job) or not any(t.status in ("queued", "waiting") for t in job.targets):
        raise ApiError(409, "job_finished", "Nothing left to cancel: every device of this job has started or finished")
    if user.role != "super_admin" and job.created_by_id != user.id:
        raise forbidden("Only the person who started this job or a super admin can cancel it")
    outside = sorted(
        t.device.hostname
        for t in job.targets
        if t.status in ("queued", "waiting") and not scope.manages_device(t.device)
    )
    if outside:
        raise forbidden(f"These devices are outside the branches and rooms you can manage: {', '.join(outside[:10])}")
    n = jobs_core.cancel_job(db, job)
    audit.record(
        db,
        request,
        user,
        "job.cancel",
        "control_job",
        job.id,
        {"kind": job.kind, "title": job.title, "cancelled": n},
        commit=False,
    )
    db.commit()
    db.refresh(job)
    return job_detail(db, user, scope, job)


def _retry_title(title: str) -> str:
    base = title[len("Retry: ") :] if title.startswith("Retry: ") else title
    return f"Retry: {base}"


@router.post("/jobs/{job_id}/retry", response_model=JobOut, status_code=201)
def retry_job(job_id: int, body: RetryIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> JobOut:
    job = _visible_job(db, user, scope, job_id)
    hook = _retry_hook(job.kind)
    if not hook:
        raise ApiError(
            409, "retry_not_supported", "This kind of job can't be retried here: start it again from its own page"
        )
    wanted = [t for t in _targets(db, job, scope) if t.status == body.which]
    if not wanted:
        raise ApiError(409, "nothing_to_retry", f"No {body.which} devices in this job")
    ids = [t.device_id for t in wanted]
    # Same guard rails as a new action: the right (audited when missing), the kind's own checks, the devices
    # (approved, in the manage scope) and last the step-up.
    bulk = require_bulk_control(kind_right(job.kind) or job.kind, job.kind)(request, db, user, scope)
    refused: dict[int, str] = {}
    if callable(hook):
        provider = request.app.state.provider  # live data (who is logged in) for the kind's guard rules
        refused = dict(hook(db, job, [t.device for t in wanted], user, provider=provider) or {})
    devices = bulk.check(ids)
    params = {**(job.params or {}), "retry_of": job.id}
    handler = jobs_core.HANDLERS.get(job.kind)
    # A kind can make fresh params for the retry (power.wake: who sends the wake-up is chosen again).
    fresh = handler.extra.get("retry_params") if handler else None
    if callable(fresh):
        params.update(fresh(db, job, devices))
    new = jobs_core.create_job(
        db,
        kind=job.kind,
        title=_retry_title(job.title),
        devices=devices,
        user=user,
        params=params,
        forced=job.forced and user.role == "super_admin",
        refused=refused,
        # A kind can keep its own expiry (power: 30 minutes, so a PC that is off now never switches later).
        expires_in=handler.extra.get("expires_in", jobs_core.DEFAULT_EXPIRES) if handler else jobs_core.DEFAULT_EXPIRES,
        commit=False,
    )
    detail = {**AUDIT_DETAIL.get(job.kind, lambda _p: {})(params), "job_id": new.id, "retry_of": job.id}
    for d in devices:
        why = refused.get(d.id)
        record_control(db, request, user, job.kind, d, "refused" if why else "ok", why, detail=detail, commit=False)
    db.commit()
    return job_out(db, new, scope)


@router.get("/control/devices", response_model=ControlDeviceList)
def control_devices(right: ControlRight, db: DbDep, user: UserDep, scope: ScopeDep) -> ControlDeviceList:
    """Approved devices with the Orbit agent that the user manages, for the "Run on…" / "Install on…" pickers.
    Agentless rows (found in RDP sessions, by the network scan or added by hand) can never get a link, so they are
    left out, and so are Linux devices for the Windows-only rights (screenshots, messages, Windows updates, software
    installs; app/linux.py)."""
    if not has_permission(user, right):
        raise forbidden(f"Missing permission: {right}")
    q = device_query().where(
        Device.state == "approved", Device.type.in_(CONTROL_TYPES), Device.discovered_by == "agent"
    )
    mf = scope.manage_filter()
    if mf is not None:
        q = q.where(mf)
    devices = list(db.scalars(q.order_by(Device.hostname)).unique())
    if linux_os.windows_only_reason(right):
        devices = [d for d in devices if not linux_os.is_linux(d)]
    nodes = [d.mesh_node_id for d in devices if d.mesh_node_id]
    online: dict[str, bool] = {}
    if nodes:
        online = {n.node_id: n.online for n in db.scalars(select(MeshNode).where(MeshNode.node_id.in_(nodes)))}
    items = [
        ControlDeviceOut(
            id=d.id,
            hostname=d.hostname,
            type=d.type,
            branch_id=d.room.branch_id if d.room is not None else None,
            branch_name=d.room.branch.name if d.room is not None else None,
            room_id=d.room_id,
            room_name=d.room.name if d.room is not None else None,
            linked=bool(d.mesh_node_id),
            online=online.get(d.mesh_node_id, False) if d.mesh_node_id else None,
            pc_online={"online": True, "offline": False}.get(d.last_online_state or ""),
            power_protect=bool(d.power_protect),
            os_family=linux_os.family_of(d),
            user_name=pc_user_name(d.assigned_user),
        )
        for d in devices
    ]
    return ControlDeviceList(items=items, total=len(items), as_of=utcnow())
