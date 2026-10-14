"""Phase 2 control API: power (restart, shut down, sleep, wake, cancel a pending restart), "never switch off", and
power schedules. The rules live in app/power.py; every action becomes a control job (app/jobs.py)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import audit, power, wake
from .. import device_categories as dc
from .. import market_hours as mhours
from ..app_settings import get_setting
from ..control import (
    MAX_BULK_DEVICES,
    BulkControl,
    ControlTarget,
    record_control,
    require_bulk_control,
    require_device_control,
)
from ..deps import DbDep, ProviderDep, ScopeDep, UserDep, check_step_up
from ..errors import ApiError, forbidden, not_found
from ..jobs import create_job
from ..models import Branch, ControlJob, Device, Event, PowerSchedule, Room, User
from ..permissions import has_permission
from ..providers.base import Provider
from ..remote import mesh_link
from ..scope import Scope, outside_scope
from ..timeutil import Ts, utcnow
from ..wake import WakeReadinessOut

router = APIRouter(tags=["power"])

PowerAction = Literal["restart", "shutdown", "sleep", "wake", "cancel"]
ScheduleAction = Literal["shutdown", "restart"]
DayKey = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
TargetKind = Literal["all", "branches", "rooms", "devices"]
JOB_STATES = ("queued", "waiting", "running", "ok", "failed", "refused", "skipped", "cancelled", "expired")
VIEW_ONLY = "You can view this server because it serves your branch, but you can't control it"

PowerTarget = Annotated[ControlTarget, Depends(require_device_control("power.control"))]
PowerBulk = Annotated[BulkControl, Depends(require_bulk_control("power.control"))]
# "Fix wake settings" changes the PC's settings: devices.manage (and power.control, checked in the endpoint).
FixWakeTarget = Annotated[ControlTarget, Depends(require_device_control("devices.manage", "power.fix_wake"))]


# ---- models ------------------------------------------------------------------------------------------------------


class PowerIn(BaseModel):
    action: PowerAction
    warn_minutes: int | None = Field(default=None, ge=0, le=power.MAX_WARN_MINUTES)
    force: bool = False
    # Sleep only: put PCs to sleep that Orbit may not be able to wake again (wake readiness not "yes"). Without it they
    # are refused with the reason (a force doesn't cover it: someone must press the power button afterwards).
    confirm_no_wake: bool = False


class FixWakeIn(BaseModel):
    fast_startup_off: bool = False
    hibernate_after_off: bool = False
    # The network card restarts a few seconds after the change (a short network drop): the caller confirms it.
    confirm_network_drop: bool = False
    # Someone is signed in (RDP users on a server or shared PC included): their session drops while the card restarts.
    # The caller ticks it (the sentence is PowerInfoOut.fix_wake_users); without it the server refuses.
    confirm_users: bool = False


class BulkPowerIn(PowerIn):
    device_ids: list[int]


class ProtectIn(BaseModel):
    on: bool


class ProtectOut(BaseModel):
    device_id: int
    power_protect: bool


class TradingPcOut(BaseModel):
    device_id: int
    trading_pc: bool


class JobTargetOut(BaseModel):
    id: int
    device_id: int
    hostname: str
    branch_name: str | None
    room_name: str | None
    status: str
    reason: str | None
    output: str | None
    exit_code: int | None
    attempts: int
    started_at: Ts | None
    finished_at: Ts | None


class PowerJobOut(BaseModel):
    """The contract's Job (docs/api-contract.md "Jobs") plus its targets."""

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
    counts: dict[str, int]
    targets: list[JobTargetOut]


class PowerInfoOut(BaseModel):
    device_id: int
    hostname: str
    power_protect: bool
    # Its device category is protected during market hours (e.g. "Trading"): the market-hours rule applies on any
    # network. An address on a trading network counts too, but is not shown here.
    trading_pc: bool
    category: str | None = None  # the device category's name (null = none)
    warn_minutes: int  # the default warning (setting power.warn_minutes)
    market_hours_guard: bool
    linked: bool  # the device's Orbit agent reported its MeshCentral node id
    link_reason: str | None = None  # not linked: why ("agent older than 0.2.1: update it" …); wake still works
    online: bool | None  # MeshCentral's view; None = unknown
    users: int | None  # logged-in sessions now; None = no fresh data
    remote_users: int
    refusals: dict[str, str | None]  # restart / shutdown / sleep -> why the guard rules refuse it now
    skips: dict[str, str | None]  # every action -> why there is nothing to do ("The PC is off", "Already on")
    can_force: bool
    as_of: Ts
    # Can Orbit wake it again after a Sleep (app/wake.py); null = not a PC / server with the agent.
    wake: WakeReadinessOut | None = None
    can_fix_wake: bool = False  # the user may run "Fix wake settings" (devices.manage)
    fix_wake_refusal: str | None = None  # why "Fix wake settings" is refused now (a trading PC in market hours)
    # "N people are signed in; their session will drop for a few seconds": needs a tick in the dialog (null = nobody)
    fix_wake_users: str | None = None


class NamedRef(BaseModel):
    id: int
    name: str


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    action: ScheduleAction = "shutdown"
    time_ist: str
    days: list[DayKey] = Field(min_length=1)
    target: TargetKind
    target_ids: list[int] = Field(default_factory=list, max_length=MAX_BULK_DEVICES)
    exclude_device_ids: list[int] = Field(default_factory=list, max_length=MAX_BULK_DEVICES)
    warn_minutes: int = Field(default=5, ge=0, le=power.MAX_WARN_MINUTES)
    skip_if_user_active: bool = True
    enabled: bool = True


class SchedulePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    action: ScheduleAction | None = None
    time_ist: str | None = None
    days: list[DayKey] | None = Field(default=None, min_length=1)
    target: TargetKind | None = None
    target_ids: list[int] | None = Field(default=None, max_length=MAX_BULK_DEVICES)
    exclude_device_ids: list[int] | None = Field(default=None, max_length=MAX_BULK_DEVICES)
    warn_minutes: int | None = Field(default=None, ge=0, le=power.MAX_WARN_MINUTES)
    skip_if_user_active: bool | None = None
    enabled: bool | None = None


class ScheduleOut(BaseModel):
    id: int
    name: str
    action: ScheduleAction
    time_ist: str
    days: list[str]
    target: TargetKind
    target_ids: list[int]
    targets: list[NamedRef]
    exclude_device_ids: list[int]
    excludes: list[NamedRef]
    warn_minutes: int
    skip_if_user_active: bool
    enabled: bool
    created_by: str
    created_at: Ts
    updated_at: Ts
    last_run_at: Ts | None
    last_job_id: int | None
    next_run_at: Ts | None


class ScheduleList(BaseModel):
    items: list[ScheduleOut]
    total: int
    warn_minutes_default: int


class PreviewDevice(BaseModel):
    id: int
    hostname: str
    type: str
    branch_name: str | None
    room_name: str | None
    reason: str | None = None


class SchedulePreviewOut(BaseModel):
    schedule_id: int
    action: ScheduleAction
    included: list[PreviewDevice]  # would be switched now
    refused: list[PreviewDevice]  # the guard rules refuse them (reason)
    skipped: list[PreviewDevice]  # off, no remote-control link, someone logged in (reason)
    left_out: list[PreviewDevice]  # excluded, or marked never switch off (reason)
    as_of: Ts


# ---- helpers -----------------------------------------------------------------------------------------------------


def _invalid(message: str) -> ApiError:
    return ApiError(422, "validation_error", message)


def _place(d: Device) -> tuple[str | None, str | None]:
    room = d.room
    return (room.branch.name if room is not None else None), (room.name if room is not None else None)


def job_out(job: ControlJob) -> PowerJobOut:
    counts = dict.fromkeys(JOB_STATES, 0)
    targets: list[JobTargetOut] = []
    for t in job.targets:
        counts[t.status] = counts.get(t.status, 0) + 1
        branch, room = _place(t.device)
        targets.append(
            JobTargetOut(
                id=t.id,
                device_id=t.device_id,
                hostname=t.device.hostname,
                branch_name=branch,
                room_name=room,
                status=t.status,
                reason=t.reason,
                output=t.output,
                exit_code=t.exit_code,
                attempts=t.attempts,
                started_at=t.started_at,
                finished_at=t.finished_at,
            )
        )
    counts["total"] = len(targets)
    return PowerJobOut(
        id=job.id,
        kind=job.kind,
        title=job.title,
        status=job.status,
        forced=job.forced,
        created_by=job.created_by,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        expires_at=job.expires_at,
        schedule_id=job.schedule_id,
        params=dict(job.params or {}),
        counts=counts,
        targets=targets,
    )


def _start(
    db: Session,
    request: Request,
    user: User,
    devices: list[Device],
    body: PowerIn,
    provider: Provider,
) -> ControlJob:
    """Guard rules, then the job, then one audit entry per device (committed)."""
    act = f"power.{body.action}"
    if body.force and user.role != "super_admin":
        for d in devices:
            record_control(db, request, user, act, d, "refused", "force_not_allowed", commit=False)
        db.commit()
        raise forbidden(power.FORCE_DENIED)
    check = power.PowerCheck(db, devices, provider=provider)
    would = power.power_refusals(db, devices, body.action, forced=False, user=user, check=check)
    refused = {} if body.force else dict(would)
    skipped = {d.id: s for d in devices if d.id not in refused and (s := check.state_skip(d, body.action))}
    switching = body.action in ("restart", "shutdown")
    warn = (body.warn_minutes if body.warn_minutes is not None else power.default_warn_minutes(db)) if switching else 0
    params: dict[str, Any] = {"action": body.action}
    if switching:
        params["warn_minutes"] = warn
    # Sleep: a PC Orbit may not be able to wake again needs the extra confirm (someone must press its power button).
    no_wake: dict[int, wake.WakeReadinessOut] = {}
    plans: dict[int, dict[str, Any]] = {}
    if body.action in ("sleep", "wake"):
        peers = wake.PeerIndex(db)
        todo = [d for d in devices if d.id not in refused and d.id not in skipped]
        if body.action == "wake":
            plans = power.plan_wake(todo, check, peers)  # senders planned once per network, not per PC
        else:
            for d in todo:
                if (r := wake.readiness(d, peers)) is not None and r.state != "yes":
                    no_wake[d.id] = r
        if body.action == "sleep" and not body.confirm_no_wake:
            refused.update({i: wake.sleep_refusal(r) for i, r in no_wake.items()})
    if plans:
        params["wake"] = {str(i): p for i, p in plans.items()}
    forced = bool(body.force and would)
    job = create_job(
        db,
        kind=f"power.{body.action}",
        title=power.job_title(body.action, devices, warn),
        devices=devices,
        user=user,
        params=params,
        forced=forced,
        expires_in=power.ACTION_EXPIRES,
        refused=refused,
        skipped=skipped,
        commit=False,
    )
    for d in devices:
        detail: dict[str, Any] = {"job_id": job.id}
        if switching:
            detail["warn_minutes"] = warn
        if d.id in refused:
            record_control(db, request, user, act, d, "refused", refused[d.id], detail, commit=False)
            continue
        if forced and d.id in would:
            detail.update({"forced": True, "overrode": would[d.id]})
        if d.id in skipped:
            detail["skipped"] = skipped[d.id]
        if d.id in no_wake:  # put to sleep although Orbit may not wake it again: the user confirmed it
            detail["confirmed_no_wake"] = no_wake[d.id].reason
        if d.id in plans:
            detail["wake_senders"] = plans[d.id].get("via") or [s["hostname"] for s in plans[d.id]["senders"]]
            detail["network"] = plans[d.id]["network"]
        record_control(db, request, user, act, d, "ok", None, detail, commit=False)
    db.commit()
    return job


def _power_device(db: Session, request: Request, user: User, scope: Scope, device_id: int, act: str | None) -> Device:
    """The device for a power read or setting (no step-up): power.control, visible, approved, managed. `act`:
    the audit action for refusals (writes), None for reads."""

    def refuse(reason: str, error: ApiError, d: Device | None) -> ApiError:
        if act is not None:
            record_control(db, request, user, act, d, "refused", reason, device_id=device_id)
        return error

    if not has_permission(user, "power.control"):
        raise refuse("missing_permission:power.control", forbidden("Missing permission: power.control"), None)
    d = db.get(Device, device_id)
    if d is None or not scope.sees_device(d):
        raise refuse("not_found", not_found("Device"), None)
    if d.state != "approved":
        raise refuse("not_approved", ApiError(409, "device_not_approved", "Only approved devices can be controlled"), d)
    if not scope.manages_device(d):
        raise refuse("view_only", forbidden(VIEW_ONLY), d)
    return d


# ---- power actions -----------------------------------------------------------------------------------------------


@router.get("/devices/{device_id}/power", response_model=PowerInfoOut)
def device_power_info(
    device_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep, provider: ProviderDep
) -> PowerInfoOut:
    """What the Power menu needs: "never switch off", the default warning, and what the guard rules say now."""
    d = _power_device(db, request, user, scope, device_id, None)
    check = power.PowerCheck(db, [d], provider=provider)
    p = check.presence.get(d.id, power.Presence())
    return PowerInfoOut(
        device_id=d.id,
        hostname=d.hostname,
        power_protect=d.power_protect,
        trading_pc=d.trading_pc,
        category=d.category.name if d.category is not None else None,
        warn_minutes=power.default_warn_minutes(db),
        market_hours_guard=bool(get_setting(db, "power.market_hours_guard")),
        linked=bool(d.mesh_node_id),
        link_reason=None if d.mesh_node_id else mesh_link(db, d).reason,
        online=check.online(d),
        users=p.count,
        remote_users=p.remote,
        refusals={a: check.refusal(d, a) for a in sorted(power.GUARDED)},
        skips={a: check.state_skip(d, a) for a in power.ACTIONS},
        can_force=user.role == "super_admin",
        as_of=check.now,
        wake=wake.readiness(d, wake.PeerIndex(db)),
        can_fix_wake=has_permission(user, "devices.manage"),
        fix_wake_refusal=power.fix_wake_refusal(d, check),
        fix_wake_users=power.fix_wake_users(d, p),
    )


@router.post("/devices/{device_id}/power", response_model=PowerJobOut, status_code=201)
def device_power(body: PowerIn, target: PowerTarget, request: Request, db: DbDep, provider: ProviderDep) -> PowerJobOut:
    job = _start(db, request, target.user, [target.device], body, provider)
    return job_out(job)


@router.post("/power/run", response_model=PowerJobOut, status_code=201)
def bulk_power(body: BulkPowerIn, bulk: PowerBulk, request: Request, db: DbDep, provider: ProviderDep) -> PowerJobOut:
    devices = bulk.check(body.device_ids)
    job = _start(db, request, bulk.user, devices, body, provider)
    return job_out(job)


@router.post("/devices/{device_id}/wake-fix", response_model=PowerJobOut, status_code=201)
def fix_wake(body: FixWakeIn, target: FixWakeTarget, request: Request, db: DbDep, provider: ProviderDep) -> PowerJobOut:
    """ "Fix wake settings": turns on the wired card's Wake on Magic Packet (and its shutdown wake-on-LAN setting) and
    "Allow this device to wake the computer", optionally Fast Startup off and "Hibernate after" never, as one SYSTEM
    script (app/wake.py). The card restarts a few seconds later (a short network drop): the caller confirms that, and
    trading PCs are refused in market hours. Audited like every control action."""
    user, d = target.user, target.device
    act = "power.fix_wake"

    def refuse(reason: str, error: ApiError) -> ApiError:
        record_control(db, request, user, act, d, "refused", reason)
        return error

    if not has_permission(user, "power.control"):
        raise refuse("missing_permission:power.control", forbidden("Missing permission: power.control"))
    data = wake.wake_data(d)
    mac = wake.norm_mac(((data or {}).get("nic") or {}).get("mac"))
    if data is not None and data.get("link") == "wifi":
        raise refuse(
            "on_wifi",
            ApiError(409, "on_wifi", "This PC is on Wi-Fi: connect a network cable first (Wi-Fi can't wake a PC)"),
        )
    if data is None or mac is None:
        raise refuse("no_wake_data", ApiError(409, "no_wake_data", wake.NO_DATA))
    if not body.confirm_network_drop:
        raise ApiError(
            422,
            "validation_error",
            "confirm_network_drop: confirm that the PC's network drops for a few seconds while its card restarts",
        )
    check = power.PowerCheck(db, [d], provider=provider)
    why = power.fix_wake_refusal(d, check)
    if why:
        raise refuse(why, ApiError(409, "market_hours", why))
    users = power.fix_wake_users(d, check.presence.get(d.id, power.Presence()))
    if users and not body.confirm_users:
        raise refuse(users, ApiError(409, "users_signed_in", f"{users}. Tick the box to go on"))
    params: dict[str, Any] = {
        "action": "fix_wake",
        "mac": mac,
        "fast_startup_off": body.fast_startup_off,
        "hibernate_after_off": body.hibernate_after_off,
    }
    job = create_job(
        db,
        kind=act,
        title=f"Fix wake settings on {d.hostname}",
        devices=[d],
        user=user,
        params=params,
        expires_in=power.ACTION_EXPIRES,
        commit=False,
    )
    detail = {
        "job_id": job.id,
        "fast_startup_off": body.fast_startup_off,
        "hibernate_after_off": body.hibernate_after_off,
    }
    if users:
        detail["confirmed_users"] = users
    record_control(db, request, user, act, d, "ok", None, detail, commit=False)
    db.commit()
    return job_out(job)


def _clearing_rule(request: Request, db: Session, user: User, d: Device, act: str, label: str, effect: str) -> None:
    """Clearing a protection ("never switch off", "Trading PC") lowers the power rules for that device: it needs
    "Confirm it's you" and leaves a warning event, so it can't happen quietly (security review B10)."""
    try:
        check_step_up(request, user)
    except ApiError:
        record_control(db, request, user, act, d, "refused", "step_up_required", {"on": False})
        raise
    who = (user.full_name or "").strip() or user.username
    db.add(
        Event(
            severity="warning",
            kind="power_rule_cleared",
            title=f'{d.alias or d.hostname}: "{label}" cleared by {who}; {effect}'[:255],
            device_id=d.id,
            room_id=d.room_id,
        )
    )


@router.post("/devices/{device_id}/power-protect", response_model=ProtectOut)
def set_power_protect(
    device_id: int, body: ProtectIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> ProtectOut:
    d = _power_device(db, request, user, scope, device_id, "power.protect")
    before = d.power_protect
    if before and not body.on:
        _clearing_rule(request, db, user, d, "power.protect", "Never switch off", "it can be switched off again")
    d.power_protect = body.on
    record_control(db, request, user, "power.protect", d, "ok", None, {"on": body.on, "was": before}, commit=False)
    db.commit()
    return ProtectOut(device_id=d.id, power_protect=d.power_protect)


@router.post("/devices/{device_id}/trading-pc", response_model=TradingPcOut)
def set_trading_pc(
    device_id: int, body: ProtectIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> TradingPcOut:
    """Mark a dealer PC as a trading PC: restart, shutdown and sleep are refused in market hours on any network.
    The device category is the only source (app/device_categories.py): on moves the device to the built-in "Trading"
    (a device already in a protected category stays there); off leaves it without a category (when its category is
    protected), after "Confirm it's you"."""
    d = _power_device(db, request, user, scope, device_id, "power.trading_pc")
    before = d.trading_pc
    if before and not body.on:
        _clearing_rule(
            request, db, user, d, "power.trading_pc", "Trading PC", "it can be restarted in market hours again"
        )
    moved = dc.mark_trading(d, body.on, db)
    detail: dict[str, Any] = {"on": body.on, "was": before}
    if moved is not None:
        detail["category"] = moved
    record_control(db, request, user, "power.trading_pc", d, "ok", None, detail, commit=False)
    db.commit()
    return TradingPcOut(device_id=d.id, trading_pc=d.trading_pc)


# ---- schedules ---------------------------------------------------------------------------------------------------


def _clean_time(value: str) -> str:
    try:
        t = mhours.parse_hhmm(value.strip())
    except ValueError as exc:
        raise _invalid("time_ist: use a 24-hour HH:MM time, e.g. 21:00") from exc
    return f"{t.hour:02d}:{t.minute:02d}"


def _clean_days(days: list[str]) -> list[str]:
    return [k for k in power.DAY_KEYS if k in set(days)]


def _check_targets(db: Session, scope: Scope, target: str, ids: list[int]) -> list[int]:
    """The target ids, checked: they exist, the user sees them, and they are fully in the user's manage scope."""
    ids = list(dict.fromkeys(int(i) for i in ids))
    if target == "all":
        if not scope.all:
            raise forbidden("Only users who can see all branches can schedule every device")
        return []
    if not ids:
        raise _invalid("target_ids: pick at least one branch, room or device")
    if target == "branches":
        branches = {b.id: b for b in db.scalars(select(Branch).where(Branch.id.in_(ids)))}
        for i in ids:
            if i not in branches or not scope.sees_branch(i):
                raise not_found("Branch")
            if not scope.owns_branch(i):
                raise outside_scope()
    elif target == "rooms":
        rooms = {r.id: r for r in db.scalars(select(Room).where(Room.id.in_(ids)))}
        for i in ids:
            r = rooms.get(i)
            if r is None or not scope.sees_room(r.id, r.branch_id):
                raise not_found("Room")
    else:
        devices = {d.id: d for d in db.scalars(select(Device).where(Device.id.in_(ids)))}
        for i in ids:
            d = devices.get(i)
            if d is None or d.state == "retired" or not scope.sees_device(d):
                raise not_found("Device")
            if not scope.manages_device(d):
                raise forbidden(VIEW_ONLY)
            if d.state != "approved" or d.type not in power.POWER_TYPES or d.discovered_by != "agent":
                raise _invalid(
                    f"{d.hostname} can't be switched off by Orbit: only approved PCs and servers with the agent"
                )
    return ids


def _check_excludes(db: Session, scope: Scope, ids: list[int]) -> list[int]:
    ids = list(dict.fromkeys(int(i) for i in ids))
    devices = {d.id: d for d in db.scalars(select(Device).where(Device.id.in_(ids)))} if ids else {}
    for i in ids:
        d = devices.get(i)
        if d is None or not scope.sees_device(d):
            raise not_found("Device")
        if not scope.manages_device(d):
            raise forbidden(VIEW_ONLY)
    return ids


def _in_scope(db: Session, scope: Scope, s: PowerSchedule) -> bool:
    """Staff see (and change) a schedule only when all its targets are in their manage scope."""
    if scope.all:
        return True
    ids = {int(i) for i in (s.target_ids or [])}
    if s.target == "all" or not ids:
        return False
    if s.target == "branches":
        return all(scope.owns_branch(i) for i in ids)
    if s.target == "rooms":
        rooms = db.scalars(select(Room).where(Room.id.in_(ids))).all()
        return len(rooms) == len(ids) and all(scope.sees_room(r.id, r.branch_id) for r in rooms)
    devices = db.scalars(select(Device).where(Device.id.in_(ids))).all()
    return len(devices) == len(ids) and all(scope.manages_device(d) for d in devices)


def _visible_schedule(db: Session, scope: Scope, schedule_id: int) -> PowerSchedule:
    s = db.get(PowerSchedule, schedule_id)
    if s is None or not _in_scope(db, scope, s):
        raise not_found("Schedule")
    return s


def _names(db: Session, target: str, ids: list[int]) -> list[NamedRef]:
    if not ids:
        return []
    names: dict[int, str] = {}
    if target == "branches":
        names = {b.id: b.name for b in db.scalars(select(Branch).where(Branch.id.in_(ids)))}
    elif target == "rooms":
        names = {r.id: f"{r.branch.name} / {r.name}" for r in db.scalars(select(Room).where(Room.id.in_(ids)))}
    elif target == "devices":
        names = {d.id: d.hostname for d in db.scalars(select(Device).where(Device.id.in_(ids)))}
    return [NamedRef(id=i, name=names.get(i, f"#{i} (removed)")) for i in ids]


def schedule_out(db: Session, s: PowerSchedule, now: datetime | None = None) -> ScheduleOut:
    now = now or utcnow()
    last_job = db.scalar(
        select(ControlJob.id).where(ControlJob.schedule_id == s.id).order_by(ControlJob.id.desc()).limit(1)
    )
    targets = [int(i) for i in (s.target_ids or [])]
    excludes = [int(i) for i in (s.exclude_device_ids or [])]
    return ScheduleOut(
        id=s.id,
        name=s.name,
        action=s.action,  # type: ignore[arg-type]
        time_ist=s.time_ist,
        days=list(s.days or []),
        target=s.target,  # type: ignore[arg-type]
        target_ids=targets,
        targets=_names(db, s.target, targets),
        exclude_device_ids=excludes,
        excludes=_names(db, "devices", excludes),
        warn_minutes=s.warn_minutes,
        skip_if_user_active=s.skip_if_user_active,
        enabled=s.enabled,
        created_by=s.created_by,
        created_at=s.created_at,
        updated_at=s.updated_at,
        last_run_at=s.last_run_at,
        last_job_id=last_job,
        next_run_at=power.next_run(s, now),
    )


def require_power_user(user: UserDep) -> User:
    """Power schedules have their own switch on the Staff page (power.schedule); power.control is for switching
    PCs by hand."""
    if not has_permission(user, "power.schedule"):
        raise forbidden("Missing permission: power.schedule")
    return user


PowerUser = Annotated[User, Depends(require_power_user)]


def require_power_step_up(request: Request, user: PowerUser) -> User:
    check_step_up(request, user)
    return user


PowerStepUpUser = Annotated[User, Depends(require_power_step_up)]


@router.get("/power/schedules", response_model=ScheduleList)
def list_schedules(db: DbDep, scope: ScopeDep, _: PowerUser) -> ScheduleList:
    now = utcnow()
    rows = db.scalars(select(PowerSchedule).order_by(PowerSchedule.time_ist, PowerSchedule.name)).all()
    items = [schedule_out(db, s, now) for s in rows if _in_scope(db, scope, s)]
    return ScheduleList(items=items, total=len(items), warn_minutes_default=power.default_warn_minutes(db))


@router.post("/power/schedules", response_model=ScheduleOut, status_code=201)
def create_schedule(
    body: ScheduleIn, request: Request, db: DbDep, scope: ScopeDep, user: PowerStepUpUser
) -> ScheduleOut:
    name = body.name.strip()
    if not name:
        raise _invalid("name: give the schedule a name")
    now = utcnow()
    s = PowerSchedule(
        name=name,
        action=body.action,
        time_ist=_clean_time(body.time_ist),
        days=_clean_days(list(body.days)),
        target=body.target,
        target_ids=_check_targets(db, scope, body.target, body.target_ids),
        exclude_device_ids=_check_excludes(db, scope, body.exclude_device_ids),
        warn_minutes=body.warn_minutes,
        skip_if_user_active=body.skip_if_user_active,
        enabled=body.enabled,
        created_by=user.username,
        created_at=now,
        updated_at=now,
    )
    db.add(s)
    db.flush()
    audit.record(db, request, user, "power.schedule_create", "power_schedule", s.id, _audit_detail(s), commit=False)
    db.commit()
    return schedule_out(db, s, now)


def _audit_detail(s: PowerSchedule) -> dict[str, Any]:
    return {
        "name": s.name,
        "action": s.action,
        "time_ist": s.time_ist,
        "days": list(s.days or []),
        "target": s.target,
        "target_ids": list(s.target_ids or []),
        "exclude_device_ids": list(s.exclude_device_ids or []),
        "warn_minutes": s.warn_minutes,
        "skip_if_user_active": s.skip_if_user_active,
        "enabled": s.enabled,
    }


@router.patch("/power/schedules/{schedule_id}", response_model=ScheduleOut)
def update_schedule(
    schedule_id: int, body: SchedulePatch, request: Request, db: DbDep, scope: ScopeDep, user: PowerStepUpUser
) -> ScheduleOut:
    s = _visible_schedule(db, scope, schedule_id)
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if "name" in changes:
        changes["name"] = changes["name"].strip()
        if not changes["name"]:
            raise _invalid("name: give the schedule a name")
    if "time_ist" in changes:
        changes["time_ist"] = _clean_time(changes["time_ist"])
    if "days" in changes:
        changes["days"] = _clean_days(changes["days"])
    if "target" in changes or "target_ids" in changes:
        target = changes.get("target", s.target)
        ids = changes.get("target_ids", [] if "target" in changes and target != s.target else s.target_ids or [])
        changes["target"] = target
        changes["target_ids"] = _check_targets(db, scope, target, ids)
    if "exclude_device_ids" in changes:
        changes["exclude_device_ids"] = _check_excludes(db, scope, changes["exclude_device_ids"])
    before = _audit_detail(s)
    for k, v in changes.items():
        setattr(s, k, v)
    s.updated_at = utcnow()
    after = _audit_detail(s)
    diff = {k: {"from": before[k], "to": after[k]} for k in after if before[k] != after[k]}
    audit.record(
        db, request, user, "power.schedule_update", "power_schedule", s.id, {"name": s.name, **diff}, commit=False
    )
    db.commit()
    return schedule_out(db, s)


@router.delete("/power/schedules/{schedule_id}", status_code=204)
def delete_schedule(schedule_id: int, request: Request, db: DbDep, scope: ScopeDep, user: PowerStepUpUser) -> Response:
    s = _visible_schedule(db, scope, schedule_id)
    # Its jobs stay (history); they keep "Schedule: <name>" as their creator.
    db.execute(update(ControlJob).where(ControlJob.schedule_id == s.id).values(schedule_id=None))
    audit.record(db, request, user, "power.schedule_delete", "power_schedule", s.id, _audit_detail(s), commit=False)
    db.delete(s)
    db.commit()
    return Response(status_code=204)


def _preview_rows(items: list[tuple[Device, str | None]]) -> list[PreviewDevice]:
    out: list[PreviewDevice] = []
    for d, reason in items:
        branch, room = _place(d)
        out.append(
            PreviewDevice(id=d.id, hostname=d.hostname, type=d.type, branch_name=branch, room_name=room, reason=reason)
        )
    return out


@router.get("/power/schedules/{schedule_id}/preview", response_model=SchedulePreviewOut)
def preview_schedule(
    schedule_id: int, db: DbDep, scope: ScopeDep, provider: ProviderDep, _: PowerUser
) -> SchedulePreviewOut:
    s = _visible_schedule(db, scope, schedule_id)
    plan = power.plan_schedule(db, s, provider)
    return SchedulePreviewOut(
        schedule_id=s.id,
        action=s.action,  # type: ignore[arg-type]
        included=_preview_rows([(d, None) for d in plan.switched]),
        refused=_preview_rows([(d, plan.refused[d.id]) for d in plan.devices if d.id in plan.refused]),
        skipped=_preview_rows([(d, plan.skipped[d.id]) for d in plan.devices if d.id in plan.skipped]),
        left_out=_preview_rows([(d, r) for d, r in plan.left_out]),
        as_of=plan.as_of,
    )


@router.post("/power/schedules/{schedule_id}/run-now", response_model=PowerJobOut, status_code=201)
def run_schedule_now(
    schedule_id: int, request: Request, db: DbDep, scope: ScopeDep, provider: ProviderDep, user: PowerStepUpUser
) -> PowerJobOut:
    """Runs the schedule once now, with its own rules (never forced). The day's scheduled run still happens."""
    s = _visible_schedule(db, scope, schedule_id)
    plan = power.plan_schedule(db, s, provider)
    job = power.start_schedule(db, s, plan, user=user, manual=True)
    act = f"power.{s.action}"
    for d in plan.devices:
        detail: dict[str, Any] = {"job_id": job.id, "schedule_id": s.id, "warn_minutes": s.warn_minutes}
        if d.id in plan.refused:
            record_control(db, request, user, act, d, "refused", plan.refused[d.id], detail, commit=False)
            continue
        if d.id in plan.skipped:
            detail["skipped"] = plan.skipped[d.id]
        record_control(db, request, user, act, d, "ok", None, detail, commit=False)
    audit.record(
        db,
        request,
        user,
        "power.schedule_run_now",
        "power_schedule",
        s.id,
        {"name": s.name, "job_id": job.id, "devices": len(plan.devices), "switched": len(plan.switched)},
        commit=False,
    )
    db.commit()
    return job_out(job)
