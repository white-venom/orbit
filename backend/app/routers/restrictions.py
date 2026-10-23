"""Phase 3 API: restrictions (app/restrictions.py; docs/api-contract.md "Restrictions"; docs/policy-contract.md).

Agent (no user session; the update identity like the update check, never claimed here):
- GET  /agent/policy?device_key=                          the PC's policy (contract §2):
                                                          {"policy": "<json>", "sig": ...}
- GET  /agent/policy-key[?format=json]                    the public key that verifies `sig` (public route)

Dashboard. Reading needs one of restrictions.view / .assign / .unlock and shows the devices in the user's view:
- GET    /restrictions/summary                             catalog, pause, change window, unlock limit, market now
- GET    /restrictions/profiles                            profiles (+ who uses them)
- POST   /restrictions/profiles                            super admin + step-up
- PATCH  /restrictions/profiles/{id}                       super admin + step-up
- DELETE /restrictions/profiles/{id}                       super admin + step-up (not while assigned)
- GET    /restrictions/assignments                         branch -> room tree with each one's effective profile
- POST   /restrictions/assignments                         restrictions.assign + manage scope + step-up
                                                           (default and RDP hosts: super admins)
- GET    /restrictions/compliance?state&branch_id&room_id&profile_id&setting
- GET    /restrictions/devices/{id}                        one device: required vs actual, unlocks, history
- GET    /restrictions/exceptions?device_id=
- POST   /restrictions/devices/{id}/exceptions             restrictions.assign + control guard rails + step-up
- DELETE /restrictions/devices/{id}/exceptions/{setting}   same
- GET    /restrictions/unlocks?status=active|history&device_id=
- POST   /restrictions/devices/{id}/unlocks                restrictions.unlock + control guard rails + step-up + reason
- POST   /restrictions/devices/{id}/unlocks/{unlock_id}/end
- GET    /restrictions/blocked?device_id&setting&days
- GET    /restrictions/enforce?profile_id=                   PCs switched to enforce (or every PC of one profile)
- PUT    /restrictions/devices/{id}/enforce                 "Enforce the blocks on this PC" on (super admin + step-up)
- DELETE /restrictions/devices/{id}/enforce                 off: report only again (super admin + step-up)
- POST   /restrictions/apply                               "Apply now": job policy.apply (restrictions.assign)
- POST   /restrictions/pause                               emergency pause on / off (super admin + step-up)
- PATCH  /restrictions/settings                            change window, unlock limit (super admin + step-up)
Every write is audited.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from .. import audit, policy_signing
from .. import messages as messages_core
from .. import restriction_requests as rq
from .. import restrictions as rx
from ..agent_limits import count_failures
from ..agent_updates import find_device
from ..app_settings import set_setting
from ..config import Settings
from ..control import BulkControl, ControlTarget, record_control, require_bulk_control, require_device_control
from ..deps import DbDep, ScopeDep, SettingsDep, SuperAdminStepUpDep, UserDep, check_step_up
from ..errors import ApiError, forbidden, not_found
from ..jobs import create_job
from ..models import (
    Branch,
    Device,
    Event,
    MeshNode,
    RestrictionAssignment,
    RestrictionBlocked,
    RestrictionDeviceStatus,
    RestrictionEnforce,
    RestrictionException,
    RestrictionProfile,
    RestrictionStateChange,
    RestrictionUnlock,
    Room,
    User,
)
from ..pc_user import pc_user_name
from ..permissions import has_permission
from ..restrictions_schemas import (
    AgentPolicyOut,
    AgentSignedPolicyOut,
    ApplyIn,
    AssignmentIn,
    AssignmentsOut,
    BlockedList,
    BlockedOut,
    BranchNodeOut,
    ComplianceItemOut,
    ComplianceOut,
    ComplianceSettingOut,
    DeviceAssignmentOut,
    DeviceRestrictionsOut,
    DeviceSettingOut,
    EffectiveOut,
    EnforceIn,
    EnforceList,
    EnforceOut,
    ExceptionIn,
    ExceptionOut,
    HistoryOut,
    MarketOut,
    PauseIn,
    PauseOut,
    PauseResultOut,
    ProfileIn,
    ProfileList,
    ProfileOut,
    ProfilePatch,
    RightsOut,
    RoomNodeOut,
    SettingsIn,
    SummaryOut,
    UnlockIn,
    UnlockList,
    UnlockOut,
    WindowModel,
)
from ..scope import Scope
from ..software import CONTROL_CHARS
from ..text_rules import strip_invisible
from ..timeutil import as_utc, utcnow
from ..views import device_query
from .agent_updates import _agent_secret, _limit, _status_row
from .jobs import JobOut, job_out

router = APIRouter(tags=["restrictions"])
agent_router = APIRouter(prefix="/agent", tags=["agent"])

READ_RIGHTS = ("restrictions.view", "restrictions.assign", "restrictions.unlock")
POLICY_LIMIT = (12, 600.0)  # per device key: 12 policy fetches in 10 minutes (startup, sign-ins, every 15 min)
ASSIGN = "restrictions.assign"
UNLOCK = "restrictions.unlock"


def require_read(user: UserDep) -> User:
    if not any(has_permission(user, r) for r in READ_RIGHTS):
        raise forbidden("Missing permission: restrictions.view")
    return user


ReadDep = Annotated[User, Depends(require_read)]
ExceptionTarget = Annotated[ControlTarget, Depends(require_device_control(ASSIGN, "restrictions.exception"))]
UnlockTarget = Annotated[ControlTarget, Depends(require_device_control(UNLOCK, "restrictions.unlock"))]
ApplyDep = Annotated[BulkControl, Depends(require_bulk_control(ASSIGN, rx.APPLY_KIND))]


def _where(d: Device) -> tuple[int | None, str | None, int | None, str | None]:
    room = d.room
    if room is None:
        return None, None, None, None
    return room.branch_id, room.branch.name, room.id, room.name


def _agent_devices(scope: Scope) -> Any:
    q = device_query().where(
        Device.state == "approved", Device.discovered_by == "agent", Device.type.in_(rx.AGENT_TYPES)
    )
    filt = scope.device_filter()
    return q.where(filt) if filt is not None else q


def _visible_device(db: Session, scope: Scope, device_id: int) -> Device:
    d = db.get(Device, device_id)
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    return d


def _clean_text(text: str, what: str, min_len: int = 3) -> str:
    # Invisible characters (Unicode format characters, zero-width and bidirectional marks) are removed (C21.8).
    spaced = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    if CONTROL_CHARS.search(spaced):
        raise ApiError(422, "validation_error", f"{what}: plain text only")
    t = " ".join(strip_invisible(spaced).split())
    if len(t) < min_len:
        raise ApiError(422, "validation_error", f"{what}: write at least {min_len} characters")
    return t


def _settings_or_422(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    try:
        return rx.clean_settings(raw)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc


# ---------------------------------------------------------------------------------------------- the agent


def _signed(settings: Settings, policy: dict[str, Any]) -> dict[str, str]:
    """{"policy": "<JSON text>", "sig": "...", "key_id": "..."}: the same fields as before, now signed (contract §2)."""
    body = AgentPolicyOut(**policy).model_dump(exclude_none=True)
    return policy_signing.sign_policy(settings.policy_key_dir, body)


@agent_router.get("/policy-key")
def agent_policy_key(
    settings: SettingsDep, fmt: Annotated[Literal["pem", "json"], Query(alias="format")] = "pem"
) -> Response:
    """The public key that verifies the policy signature. Public (it is a public key): the installer fetches it over
    the pinned connection and stores it as C:\\ProgramData\\Orbit\\policy-pubkey.txt (format=json) or the package
    ships it."""
    if fmt == "json":
        return Response(json.dumps(policy_signing.public_json(settings.policy_key_dir)), media_type="application/json")
    return Response(policy_signing.public_pem(settings.policy_key_dir), media_type="text/plain; charset=utf-8")


@agent_router.get("/policy", response_model=AgentSignedPolicyOut)
def agent_policy(
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    device_key: Annotated[str, Query(min_length=1, max_length=128)],
) -> dict[str, str]:
    """The PC's restriction policy (docs/policy-contract.md §2), with the update identity the device already has
    (401 / 403 / 404 / 429 like the update check). Approved Windows devices with the Orbit agent get their policy; a
    device Orbit knows but that gets none (retired, back in Pending, a Linux host) gets an all-off policy, because the
    agent keeps its cached policy on any error answer. Only an unknown key is 404."""
    secret = _agent_secret(request)
    # The limits count only after the identity is verified (C21.7); a failed check goes to its own small bucket.
    with count_failures(request, f"policy:{device_key}"):
        d = find_device(db, device_key) or db.scalar(select(Device).where(Device.device_key == device_key))
        if d is None or d.discovered_by != "agent":
            raise ApiError(404, "unknown_device", "Orbit has no device with this key")
        _status_row(db, request, d, secret, claim=False)
    _limit(request, f"policy:{device_key}", POLICY_LIMIT)
    now = utcnow()
    if not rx.applies_to(d):
        rq.clear_token(db, d)  # no policy, no "Ask IT for USB access" (app/restriction_requests.py)
        db.commit()
        return _signed(settings, rx.all_off_policy(now))
    ctx = rx.PolicyContext.load(db, now, [d.id])
    policy = rx.device_policy(ctx, d)
    rx.note_fetch(db, d, policy["policy_version"], now)
    # The tray's token for "Ask IT for USB access": fresh with every answer, not part of policy_version (contract §5).
    policy["request_token"] = rq.issue_token(db, d, now)
    db.commit()
    return _signed(settings, policy)


STATUS_LIMIT = (12, 600.0)  # per device key: 12 immediate status reports in 10 minutes
STATUS_MAX_BYTES = 128 * 1024


@agent_router.post("/policy-status")
async def agent_policy_status(
    request: Request,
    db: DbDep,
    device_key: Annotated[str, Query(min_length=1, max_length=128)],
) -> dict[str, Any]:
    """The PC's restriction status right after its policy run changed something (an unlock, a pause, a new policy):
    the same JSON the orbit.policy item reports (contract §3), so the dashboard does not wait for the next Zabbix
    round. Same identity as GET /api/agent/policy. The regular report keeps coming; this one only comes first."""
    secret = _agent_secret(request)
    with count_failures(request, f"policy-status:{device_key}"):
        d = find_device(db, device_key) or db.scalar(select(Device).where(Device.device_key == device_key))
        if d is None or d.discovered_by != "agent":
            raise ApiError(404, "unknown_device", "Orbit has no device with this key")
        _status_row(db, request, d, secret, claim=False)
    _limit(request, f"policy-status:{device_key}", STATUS_LIMIT)
    raw = await request.body()
    if len(raw) > STATUS_MAX_BYTES:
        raise ApiError(413, "too_large", "The status report is too large")
    report = rx.parse_report(raw.decode("utf-8", "replace"))
    if report is None:
        raise ApiError(422, "validation_error", "Not an orbit.policy report")
    now = utcnow()
    res = rx.apply_report(db, d, report, now, now)
    db.commit()
    return {"ok": True, "changes": res.changes}


# ---------------------------------------------------------------------------------------------- summary + settings


def _pause_out(db: Session) -> PauseOut:
    p = rx.pause_state(db)
    return PauseOut(on=p["on"], by=p.get("by"), at=p.get("at"), reason=p.get("reason"))


def _rights(user: User) -> RightsOut:
    return RightsOut(
        view=has_permission(user, "restrictions.view"),
        assign=has_permission(user, ASSIGN),
        unlock=has_permission(user, UNLOCK),
        edit_profiles=user.role == "super_admin",
    )


@router.get("/restrictions/summary", response_model=SummaryOut)
def summary(db: DbDep, user: ReadDep) -> SummaryOut:
    now = utcnow()
    window = rx.window_setting(db)
    market = rx.market_open_now(db, now)
    return SummaryOut(
        as_of=now,
        paused=_pause_out(db),
        window=WindowModel(**window),
        in_window=rx.in_window(window, now),
        unlock_max_minutes=rx.unlock_max_minutes(db),
        never_block=rx.never_block_sites(db),
        market=MarketOut(
            open=market is not None, segments=market[0] if market else [], until=market[1] if market else None
        ),
        catalog=rx.catalog(),  # type: ignore[arg-type]
        rights=_rights(user),
    )


@router.patch("/restrictions/settings", response_model=SummaryOut)
def update_settings(body: SettingsIn, request: Request, db: DbDep, admin: SuperAdminStepUpDep) -> SummaryOut:
    changes: dict[str, Any] = {}
    if body.window is not None:
        try:
            window = rx.check_window(body.window.model_dump())
        except ValueError as exc:
            raise ApiError(422, "validation_error", str(exc)) from exc
        before = rx.window_setting(db)
        if window != before:
            set_setting(db, rx.WINDOW_KEY, window, admin)
            changes["window"] = {"from": before, "to": window}
    if body.unlock_max_minutes is not None:
        before_max = rx.unlock_max_minutes(db)
        if body.unlock_max_minutes != before_max:
            set_setting(db, rx.UNLOCK_MAX_KEY, body.unlock_max_minutes, admin)
            changes["unlock_max_minutes"] = {"from": before_max, "to": body.unlock_max_minutes}
    if body.never_block is not None:
        try:
            sites = rx.clean_sites(body.never_block, "Never-block sites")
        except ValueError as exc:
            raise ApiError(422, "validation_error", str(exc)) from exc
        if len(sites) > rx.MAX_NEVER_BLOCK:
            raise ApiError(422, "validation_error", f"Never-block sites: at most {rx.MAX_NEVER_BLOCK}")
        before_sites = rx.never_block_sites(db)
        if sites != before_sites:
            set_setting(db, rx.NEVER_BLOCK_KEY, sites, admin)
            changes["never_block"] = {"from": before_sites, "to": sites}
    if changes:
        audit.record(db, request, admin, "restrictions.settings", None, None, changes, commit=False)
    db.commit()
    return summary(db, admin)


def _online_linked(db: Session) -> list[Device]:
    devices = list(
        db.scalars(
            select(Device).where(
                Device.state == "approved",
                Device.discovered_by == "agent",
                Device.type.in_(rx.AGENT_TYPES),
                Device.mesh_node_id.is_not(None),
            )
        )
    )
    online = {n.node_id for n in db.scalars(select(MeshNode).where(MeshNode.online.is_(True)))}
    return sorted((d for d in devices if d.mesh_node_id in online), key=lambda d: d.hostname.lower())


@router.post("/restrictions/pause", response_model=PauseResultOut)
def set_pause(body: PauseIn, request: Request, db: DbDep, admin: SuperAdminStepUpDep) -> PauseResultOut:
    """Emergency pause: every PC gets an empty policy and restores its before-values (online PCs at once through a
    job, the others at their next check within 15 minutes). Off: the profiles apply again at the next check."""
    before = rx.pause_state(db)
    reason = _clean_text(body.reason, "reason") if body.on else " ".join(body.reason.split())[:500]
    job_id: int | None = None
    devices: list[Device] = []
    if before["on"] != body.on:
        now = utcnow()
        value = {
            "on": body.on,
            "by": admin.full_name or admin.username,
            "at": now.isoformat(),
            "reason": reason or None,
        }
        set_setting(db, rx.PAUSE_KEY, value, admin)
        if body.on:
            devices = _online_linked(db)
            if devices:
                job = create_job(
                    db,
                    kind=rx.APPLY_KIND,
                    title=rx.apply_title(devices, pause=True),
                    devices=devices,
                    user=admin,
                    params={"pause": True},
                    expires_in=rx.APPLY_EXPIRES,
                    commit=False,
                )
                job_id = job.id
        action = "restrictions.pause" if body.on else "restrictions.resume"
        audit.record(
            db,
            request,
            admin,
            action,
            None,
            None,
            {"reason": reason or None, "job_id": job_id, "devices": len(devices)},
            commit=False,
        )
        db.commit()
    return PauseResultOut(paused=_pause_out(db), job_id=job_id, devices=len(devices))


# ---------------------------------------------------------------------------------------------- profiles


def _labels(db: Session, scope: Scope) -> dict[tuple[str, int], str]:
    out: dict[tuple[str, int], str] = {
        ("default", 0): "Everyone (default)",
        ("rdp_hosts", 0): "RDP servers and shared PCs",
    }
    for b in db.scalars(select(Branch)):
        if scope.sees_branch(b.id):
            out[("branch", b.id)] = f"Branch: {b.name}"
    for r in db.scalars(select(Room).options(joinedload(Room.branch))):
        if scope.sees_room(r.id, r.branch_id):
            out[("room", r.id)] = f"Room: {r.branch.name} → {r.name}"
    return out


def _profiles_out(db: Session, scope: Scope, profiles: list[RestrictionProfile]) -> list[ProfileOut]:
    labels = _labels(db, scope)
    used: dict[int, list[str]] = {}
    for a in db.scalars(select(RestrictionAssignment).order_by(RestrictionAssignment.id)):
        if a.target == "device":
            d = db.get(Device, a.target_id)
            label = f"PC: {d.hostname}" if d is not None and scope.sees_device(d) else None
        else:
            label = labels.get((a.target, a.target_id))
        if label:
            used.setdefault(a.profile_id, []).append(label)
    assignments = rx.Assignments.load(db)
    devices = list(db.scalars(_agent_devices(scope)).unique())
    per: dict[int, int] = {}
    for d in devices:
        pid, _ = assignments.for_device(d)
        if pid is not None:
            per[pid] = per.get(pid, 0) + 1
    out = []
    for p in profiles:
        raw = p.settings if isinstance(p.settings, dict) else {}
        settings = {}
        for key in rx.SETTING_KEYS:
            given = rx.profile_entry(raw, key)
            e = rx.stored_entry(key, given) if given is not None else {"mode": "off", "value": rx.BY_KEY[key].values[0]}
            settings[key] = {
                "mode": e["mode"],
                "value": e["value"],
                "ssids": e.get("ssids", []),
                "sites": e.get("sites", []),
                "items": e.get("items"),
                "custom": e.get("custom", []),
            }
        out.append(
            ProfileOut(
                id=p.id,
                name=p.name,
                description=p.description,
                settings=settings,  # type: ignore[arg-type]
                version=p.version,
                created_by=p.created_by,
                created_at=p.created_at,
                updated_by=p.updated_by,
                updated_at=p.updated_at,
                used_by=used.get(p.id, []),
                devices=per.get(p.id, 0),
            )
        )
    return out


@router.get("/restrictions/profiles", response_model=ProfileList)
def list_profiles(db: DbDep, scope: ScopeDep, _: ReadDep) -> ProfileList:
    profiles = list(db.scalars(select(RestrictionProfile).order_by(RestrictionProfile.name)))
    return ProfileList(items=_profiles_out(db, scope, profiles), catalog=rx.catalog())  # type: ignore[arg-type]


def _name_free(db: Session, name: str, own_id: int | None = None) -> None:
    other = db.scalar(select(RestrictionProfile).where(func.lower(RestrictionProfile.name) == name.lower()))
    if other is not None and other.id != own_id:
        raise ApiError(409, "name_taken", f'A profile called "{other.name}" already exists')


def _diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for key in rx.SETTING_KEYS:
        b, a = before.get(key) or {}, after.get(key) or {}
        if b != a:
            out[key] = {"from": b or None, "to": a}
    return out


@router.post("/restrictions/profiles", response_model=ProfileOut, status_code=201)
def create_profile(
    body: ProfileIn, request: Request, db: DbDep, scope: ScopeDep, admin: SuperAdminStepUpDep
) -> ProfileOut:
    name = _clean_text(body.name, "name", 2)
    _name_free(db, name)
    settings = _settings_or_422({k: v.model_dump() for k, v in body.settings.items()})
    now = utcnow()
    p = RestrictionProfile(
        name=name,
        description=" ".join(body.description.split()),
        settings=settings,
        version=1,
        created_by=admin.username,
        created_at=now,
        updated_by=admin.username,
        updated_at=now,
    )
    db.add(p)
    db.flush()
    audit.record(
        db,
        request,
        admin,
        "restrictions.profile_create",
        "restriction_profile",
        p.id,
        {"name": name, "settings": settings},
    )
    return _profiles_out(db, scope, [p])[0]


def _get_profile(db: Session, profile_id: int) -> RestrictionProfile:
    p = db.get(RestrictionProfile, profile_id)
    if p is None:
        raise not_found("Profile")
    return p


@router.patch("/restrictions/profiles/{profile_id}", response_model=ProfileOut)
def update_profile(
    profile_id: int, body: ProfilePatch, request: Request, db: DbDep, scope: ScopeDep, admin: SuperAdminStepUpDep
) -> ProfileOut:
    p = _get_profile(db, profile_id)
    detail: dict[str, Any] = {"name": p.name}
    if body.name is not None:
        name = _clean_text(body.name, "name", 2)
        if name != p.name:
            _name_free(db, name, p.id)
            detail["renamed"] = {"from": p.name, "to": name}
            p.name = name
    if body.description is not None:
        description = " ".join(body.description.split())
        if description != p.description:
            detail["description"] = {"from": p.description, "to": description}
            p.description = description
    if body.settings is not None:
        before = p.settings if isinstance(p.settings, dict) else {}
        merged = {**before, **{k: v.model_dump() for k, v in body.settings.items()}}
        settings = _settings_or_422(merged)
        diff = _diff(before, settings)
        if diff:
            detail["settings"] = diff
            p.settings = settings
    if len(detail) > 1:
        p.version += 1
        p.updated_by = admin.username
        p.updated_at = utcnow()
        audit.record(
            db, request, admin, "restrictions.profile_update", "restriction_profile", p.id, detail, commit=False
        )
    db.commit()
    return _profiles_out(db, scope, [p])[0]


@router.delete("/restrictions/profiles/{profile_id}", status_code=204)
def delete_profile(profile_id: int, request: Request, db: DbDep, admin: SuperAdminStepUpDep) -> Response:
    p = _get_profile(db, profile_id)
    uses = db.scalar(select(func.count(RestrictionAssignment.id)).where(RestrictionAssignment.profile_id == p.id)) or 0
    if uses:
        raise ApiError(
            409,
            "profile_in_use",
            f'"{p.name}" is assigned in {uses} {"place" if uses == 1 else "places"}: pick another profile there first',
        )
    db.delete(p)
    audit.record(db, request, admin, "restrictions.profile_delete", "restriction_profile", profile_id, {"name": p.name})
    return Response(status_code=204)


# ---------------------------------------------------------------------------------------------- assignments


def _effective(pid: int | None, source: str, names: dict[int, str]) -> EffectiveOut:
    return EffectiveOut(profile_id=pid, profile_name=names.get(pid) if pid is not None else None, source=source)


@router.get("/restrictions/assignments", response_model=AssignmentsOut)
def assignments(db: DbDep, scope: ScopeDep, user: ReadDep) -> AssignmentsOut:
    a = rx.Assignments.load(db)
    names = {p.id: p.name for p in db.scalars(select(RestrictionProfile))}
    can = has_permission(user, ASSIGN)
    devices = list(db.scalars(_agent_devices(scope)).unique())
    per_room: dict[int, int] = {}
    for d in devices:
        if d.room_id is not None:
            per_room[d.room_id] = per_room.get(d.room_id, 0) + 1
    branches = []
    for b in db.scalars(select(Branch).order_by(Branch.name)):
        if not scope.sees_branch(b.id):
            continue
        rooms = []
        for r in db.scalars(select(Room).where(Room.branch_id == b.id).order_by(Room.name)):
            if not scope.sees_room(r.id, b.id):
                continue
            pid, src = a.for_room(r.id, b.id)
            rooms.append(
                RoomNodeOut(
                    id=r.id,
                    name=r.name,
                    code=r.code,
                    profile_id=a.rooms.get(r.id),
                    effective=_effective(pid, src, names),
                    devices=per_room.get(r.id, 0),
                    can_assign=can and scope.sees_room(r.id, b.id),
                )
            )
        pid, src = a.for_branch(b.id)
        branches.append(
            BranchNodeOut(
                id=b.id,
                name=b.name,
                code=b.code,
                profile_id=a.branches.get(b.id),
                effective=_effective(pid, src, names),
                can_assign=can and scope.owns_branch(b.id),
                rooms=rooms,
            )
        )
    dev_rows = []
    by_id = {d.id: d for d in devices}
    for device_id, pid in a.devices.items():
        dev = by_id.get(device_id)
        if dev is None:
            continue
        _, bname, _, rname = _where(dev)
        dev_rows.append(
            DeviceAssignmentOut(
                device_id=dev.id,
                hostname=dev.hostname,
                user_name=pc_user_name(dev.assigned_user),
                type=dev.type,
                branch_name=bname,
                room_name=rname,
                profile_id=pid,
                profile_name=names.get(pid),
                can_assign=can and scope.manages_device(dev),
            )
        )
    dev_rows.sort(key=lambda x: x.hostname.lower())
    return AssignmentsOut(
        default=_effective(a.default, "default", names),
        rdp_hosts=_effective(a.rdp_hosts, "rdp_hosts", names),
        can_assign_base=user.role == "super_admin",
        branches=branches,
        devices=dev_rows,
        profiles=[{"id": i, "name": n} for i, n in sorted(names.items(), key=lambda x: x[1].lower())],
    )


def _target_label(db: Session, target: str, target_id: int) -> str:
    if target == "default":
        return "Everyone (default)"
    if target == "rdp_hosts":
        return "RDP servers and shared PCs"
    if target == "branch":
        b = db.get(Branch, target_id)
        return f"Branch: {b.name}" if b else f"Branch #{target_id}"
    if target == "room":
        r = db.get(Room, target_id)
        return f"Room: {r.branch.name} → {r.name}" if r else f"Room #{target_id}"
    d = db.get(Device, target_id)
    return f"PC: {d.hostname}" if d else f"Device #{target_id}"


RDP_HOST_MSG = "Only a super admin can change the restrictions of an RDP server or a shared PC"


def _may_loosen(user: User) -> bool:
    """Making a device or room looser than it is now needs the unlock right (or a super admin), not only assign."""
    return user.role == "super_admin" or has_permission(user, UNLOCK)


def _loosen_message(keys: list[str]) -> str:
    names = ", ".join(rx.BY_KEY[k].label for k in keys[:5] if k in rx.BY_KEY)
    return (
        f"This would make {names} looser (less is blocked) than it is now. That needs the "
        f"{UNLOCK} right, like an unlock: ask a super admin or someone who can unlock"
    )


def _assignment_loosens(db: Session, target: str, tid: int, new_pid: int | None) -> list[str]:
    """Settings that giving `new_pid` (None: clearing) at this branch / room / device makes looser for some device."""
    q = device_query().where(
        Device.state == "approved", Device.discovered_by == "agent", Device.type.in_(rx.AGENT_TYPES)
    )
    if target == "device":
        q = q.where(Device.id == tid)
    elif target == "room":
        q = q.where(Device.room_id == tid)
    else:
        q = q.where(Device.room_id.in_(select(Room.id).where(Room.branch_id == tid)))
    devices = [d for d in db.scalars(q).unique() if rx.applies_to(d)]
    if not devices:
        return []
    ctx = rx.PolicyContext.load(db, utcnow(), [d.id for d in devices])
    before = {d.id: ctx.effective(d).settings for d in devices}
    store = {"branch": ctx.assignments.branches, "room": ctx.assignments.rooms, "device": ctx.assignments.devices}[
        target
    ]
    if new_pid is None:
        store.pop(tid, None)
    else:
        store[tid] = new_pid
    found: list[str] = []
    for d in devices:
        for k in rx.loosened(before[d.id], ctx.effective(d).settings):
            if k not in found:
                found.append(k)
    return found


@router.post("/restrictions/assignments", response_model=AssignmentsOut)
def set_assignment(body: AssignmentIn, request: Request, db: DbDep, scope: ScopeDep, user: UserDep) -> AssignmentsOut:
    target, tid = body.target, int(body.target_id or 0)
    if target in ("default", "rdp_hosts"):
        if user.role != "super_admin":
            raise forbidden("Only a super admin can change the profile for everyone or for RDP servers")
        if target == "default" and body.profile_id is None:
            raise ApiError(422, "validation_error", "Everyone needs a profile: pick one")
        tid = 0
    else:
        if not has_permission(user, ASSIGN):
            raise forbidden(f"Missing permission: {ASSIGN}")
        if not tid:
            raise ApiError(422, "validation_error", f"target_id: pick a {target}")
        if target == "branch":
            b = db.get(Branch, tid)
            if b is None or not scope.sees_branch(tid):
                raise not_found("Branch")
            if not scope.owns_branch(tid):
                raise forbidden("You can manage only some rooms of this branch: set the profile on those rooms")
        elif target == "room":
            r = db.get(Room, tid)
            if r is None or not scope.sees_room(tid, r.branch_id):
                raise not_found("Room")
        else:
            require_device_control(ASSIGN, "restrictions.assign")(tid, request, db, user, scope)
            d = db.get(Device, tid)
            if d is not None and d.type in rx.RDP_HOST_TYPES and user.role != "super_admin":
                raise forbidden(RDP_HOST_MSG)
            if d is None or not rx.applies_to(d):
                raise ApiError(
                    409, "not_applicable", "Restrictions apply only to approved PCs and servers with the Orbit agent"
                )
    if body.profile_id is not None:
        _get_profile(db, body.profile_id)
    if target in ("branch", "room", "device") and not _may_loosen(user):
        keys = _assignment_loosens(db, target, tid, body.profile_id)
        if keys:
            audit.record(
                db,
                request,
                user,
                "restrictions.assign_refused",
                "device" if target == "device" else target,
                tid or None,
                {"target": target, "label": _target_label(db, target, tid), "looser": keys},
            )
            raise forbidden(_loosen_message(keys))
    check_step_up(request, user)
    row = db.scalar(
        select(RestrictionAssignment).where(
            RestrictionAssignment.target == target, RestrictionAssignment.target_id == tid
        )
    )
    before = row.profile_id if row is not None else None
    if before != body.profile_id:
        names = {p.id: p.name for p in db.scalars(select(RestrictionProfile))}
        if body.profile_id is None and row is not None:
            db.delete(row)
        elif row is None:
            db.add(
                RestrictionAssignment(
                    target=target,
                    target_id=tid,
                    profile_id=body.profile_id,
                    updated_by=user.username,
                    updated_at=utcnow(),
                )
            )
        else:
            row.profile_id = body.profile_id  # type: ignore[assignment]
            row.updated_by = user.username
            row.updated_at = utcnow()
        audit.record(
            db,
            request,
            user,
            "restrictions.assign",
            "device" if target == "device" else target,
            tid or None,
            {
                "target": target,
                "label": _target_label(db, target, tid),
                "from": names.get(before) if before is not None else None,
                "to": names.get(body.profile_id) if body.profile_id is not None else None,
            },
            commit=False,
        )
        db.commit()
    return assignments(db, scope, user)


# ---------------------------------------------------------------------------------------------- compliance


ComplianceState = Literal[
    "silent",
    "drift",
    "error",
    "pending",
    "not_supported",
    "not_reported",
    "paused",
    "report_only",
    "compliant",
    "off",
    "ok",
    "conflict",
    "restart_pending",
    "waiting_window",
    "unlocked",
]


@router.get("/restrictions/compliance", response_model=ComplianceOut)
def compliance(
    db: DbDep,
    scope: ScopeDep,
    _: ReadDep,
    state: ComplianceState | None = None,
    branch_id: int | None = None,
    room_id: int | None = None,
    profile_id: int | None = None,
    setting: Annotated[str | None, Query(max_length=32)] = None,
) -> ComplianceOut:
    """One row per approved device with the Orbit agent in the user's view. `state` is the device's overall state,
    or with `setting` that setting's state ("not_reported" when the PC sent nothing)."""
    if setting is not None and setting not in rx.BY_KEY:
        raise ApiError(422, "validation_error", "setting: unknown setting")
    now = utcnow()
    q = _agent_devices(scope)
    if room_id is not None:
        q = q.where(Device.room_id == room_id)
    if branch_id is not None:
        q = q.where(Device.room_id.in_(select(Room.id).where(Room.branch_id == branch_id)))
    devices = sorted(db.scalars(q).unique(), key=lambda d: d.hostname.lower())
    items = rx.compliance_for(db, devices, now)
    totals = rx.counts(items)
    out = []
    for c in items:
        if profile_id is not None and c.effective.profile_id != profile_id:
            continue
        if setting is not None:
            s = c.effective.settings.get(setting)
            if s is None or s["mode"] == "off":
                continue
            if state is not None:
                got = c.states[setting].state if setting in c.states else "not_reported"
                if got != state:
                    continue
        elif state is not None and c.overall != state:
            continue
        d = c.device
        bid, bname, rid, rname = _where(d)
        out.append(
            ComplianceItemOut(
                device_id=d.id,
                hostname=d.hostname,
                alias=d.alias,
                user_name=pc_user_name(d.assigned_user),
                type=d.type,
                branch_id=bid,
                branch_name=bname,
                room_id=rid,
                room_name=rname,
                profile_id=c.effective.profile_id,
                profile=c.effective.profile_name or None,
                profile_source=c.effective.source,
                state=c.overall,  # type: ignore[arg-type]
                settings={
                    k: ComplianceSettingOut(
                        mode=s.mode, required=s.required, actual=s.actual, state=s.state, detail=s.detail
                    )
                    for k, s in c.states.items()
                    if k in c.effective.settings  # the agent lists all 15; RDP-only ones matter on RDP hosts only
                },
                checked_at=c.status.checked_at if c.status is not None and c.reported else None,
                policy_current=c.policy_current,
                agent_version=(c.status.agent_version if c.status is not None else None) or d.agent_version,
                unlocks=len(c.unlocks),
                trading=c.trading,
                can_manage=scope.manages_device(d),
                silent_since=c.silent_since,
            )
        )
    return ComplianceOut(as_of=now, items=out, totals=totals)


def _unlock_out(u: RestrictionUnlock, d: Device, now: datetime, can_end: bool, job_id: int | None = None) -> UnlockOut:
    _, bname, _, rname = _where(d)
    active = u.ended_at is None and as_utc(u.until) > now
    return UnlockOut(
        id=u.id,
        device_id=d.id,
        hostname=d.hostname,
        user_name=pc_user_name(d.assigned_user),
        branch_name=bname,
        room_name=rname,
        setting=u.setting,
        setting_label=rx.BY_KEY[u.setting].label if u.setting in rx.BY_KEY else u.setting,
        starts_at=u.starts_at,
        until=u.until,
        reason=u.reason,
        created_by=u.created_by,
        created_at=u.created_at,
        ended_at=u.ended_at,
        ended_by=u.ended_by,
        active=active,
        can_end=can_end and active,
        job_id=job_id,
    )


def _program_fields(key: str, raw: dict[str, Any]) -> dict[str, Any]:
    """items / custom of a remote_tools / cloud_drives entry for the API (checked like a stored entry)."""
    if key not in rx.PROGRAM_SETTINGS:
        return {}
    e = rx.stored_entry(key, raw)
    return {"items": e.get("items"), "custom": e.get("custom", [])}


def _exception_out(e: RestrictionException, d: Device, can_change: bool) -> ExceptionOut:
    _, bname, _, rname = _where(d)
    return ExceptionOut(
        id=e.id,
        device_id=d.id,
        hostname=d.hostname,
        branch_name=bname,
        room_name=rname,
        setting=e.setting,
        setting_label=rx.BY_KEY[e.setting].label if e.setting in rx.BY_KEY else e.setting,
        mode=e.mode,  # type: ignore[arg-type]
        value=e.value,
        value_label=rx.value_label(e.setting, e.value),
        ssids=list(e.ssids or []),
        sites=list(e.sites or []),
        **_program_fields(e.setting, rx.exception_entry(e)),
        note=e.note,
        created_by=e.created_by,
        created_at=e.created_at,
        until=e.until,
        active=as_utc(e.until) > utcnow(),
        can_change=can_change,
    )


def _blocked_out(b: RestrictionBlocked, d: Device) -> BlockedOut:
    _, bname, _, rname = _where(d)
    return BlockedOut(
        id=b.id,
        device_id=d.id,
        hostname=d.hostname,
        user_name=pc_user_name(d.assigned_user),
        branch_name=bname,
        room_name=rname,
        at=b.at,
        setting=b.setting,
        setting_label=rx.BY_KEY[b.setting].label if b.setting in rx.BY_KEY else b.setting,
        what=b.what,
        would=b.would,
    )


@router.get("/restrictions/devices/{device_id}", response_model=DeviceRestrictionsOut)
def device_restrictions(device_id: int, db: DbDep, scope: ScopeDep, user: ReadDep) -> DeviceRestrictionsOut:
    d = _visible_device(db, scope, device_id)
    now = utcnow()
    manage = scope.manages_device(d)
    can_assign = has_permission(user, ASSIGN) and manage and rx.applies_to(d)
    can_unlock = has_permission(user, UNLOCK) and manage and rx.applies_to(d)
    reason = None
    if not rx.applies_to(d):
        reason = (
            "Restrictions apply to approved devices only"
            if d.state != "approved"
            else "Restrictions need the Orbit agent on this device"
        )
    ctx = rx.PolicyContext.load(db, now, [d.id])
    eff = ctx.effective(d) if rx.applies_to(d) else rx.Effective(None, "", "none", {})
    items = rx.compliance_for(db, [d], now)
    c = items[0] if items else None
    st = db.scalar(select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id == d.id))
    policy = rx.device_policy(ctx, d) if rx.applies_to(d) else None
    active_unlocks = {u.setting: u for u in ctx.unlocks.get(d.id, [])}
    settings = []
    for key, s in eff.settings.items():
        row = c.states.get(key) if c is not None else None
        u = active_unlocks.get(key)
        settings.append(
            DeviceSettingOut(
                key=key,
                label=rx.BY_KEY[key].label,
                mode=s["mode"],
                value=s["value"],
                ssids=list(s.get("ssids") or []),
                sites=list(s.get("sites") or []),
                items=s.get("items"),
                custom=list(s.get("custom") or []),
                source=s["source"],
                source_label=rx.SOURCE_LABELS.get(s["source"], s["source"]),
                note=s.get("note"),
                exception_id=s.get("exception_id"),
                exception_until=s.get("exception_until"),
                exception_by=s.get("exception_by"),
                required=row.required if row is not None else None,
                actual=row.actual if row is not None else None,
                state=(row.state if row is not None else ("off" if s["mode"] == "off" else "not_reported")),  # type: ignore[arg-type]
                detail=row.detail if row is not None else None,
                checked_at=row.checked_at if row is not None else None,
                unlock_id=u.id if u is not None else None,
                unlocked_until=u.until if u is not None else None,
            )
        )
    unlock_history = db.scalars(
        select(RestrictionUnlock)
        .where(RestrictionUnlock.device_id == d.id)
        .order_by(RestrictionUnlock.created_at.desc(), RestrictionUnlock.id.desc())
        .limit(40)
    ).all()
    history = db.scalars(
        select(RestrictionStateChange)
        .where(RestrictionStateChange.device_id == d.id)
        .order_by(RestrictionStateChange.at.desc(), RestrictionStateChange.id.desc())
        .limit(50)
    ).all()
    blocked = db.scalars(
        select(RestrictionBlocked)
        .where(RestrictionBlocked.device_id == d.id)
        .order_by(RestrictionBlocked.at.desc(), RestrictionBlocked.id.desc())
        .limit(20)
    ).all()
    exceptions = db.scalars(select(RestrictionException).where(RestrictionException.device_id == d.id)).all()
    reported = bool(c and c.reported)
    for out, s in zip(settings, eff.settings.values(), strict=True):
        out.held = bool(s.get("held"))
    return DeviceRestrictionsOut(
        enforce=_enforce_out(ctx, d, ctx.enforce.get(d.id)) if rx.applies_to(d) else None,
        can_enforce=user.role == "super_admin" and rx.applies_to(d),
        device_id=d.id,
        hostname=d.hostname,
        applies=rx.applies_to(d),
        reason=reason,
        profile_id=eff.profile_id,
        profile=eff.profile_name or None,
        profile_source=eff.source,
        profile_source_label=rx.SOURCE_LABELS.get(eff.source, eff.source),
        state=(c.overall if c is not None else "off"),  # type: ignore[arg-type]
        reported=reported,
        agent_version=(st.agent_version if st is not None else None) or d.agent_version,
        edition=st.edition if st is not None else None,
        checked_at=st.checked_at if st is not None and reported else None,
        last_fetch_at=st.last_fetch_at if st is not None else None,
        policy_version=policy["policy_version"] if policy else "",
        applied_version=(st.policy_version or None) if st is not None else None,
        policy_current=bool(c and c.policy_current),
        paused=bool(ctx.paused.get("on")),
        trading=ctx.trading(d),
        stricter_allowed=bool(policy and policy["stricter_allowed"]),
        settings=settings,
        unlocks=[
            _unlock_out(u, d, now, can_unlock) for u in unlock_history if u.ended_at is None and as_utc(u.until) > now
        ],
        unlock_history=[
            _unlock_out(u, d, now, False) for u in unlock_history if not (u.ended_at is None and as_utc(u.until) > now)
        ][:20],
        exceptions=[_exception_out(e, d, can_assign) for e in exceptions],
        history=[
            HistoryOut(
                at=h.at,
                setting=h.setting,
                setting_label=rx.BY_KEY[h.setting].label if h.setting in rx.BY_KEY else h.setting,
                from_state=h.from_state,
                to_state=h.to_state,
                required=h.required,
                actual=h.actual,
                detail=h.detail,
            )
            for h in history
        ],
        blocked=[_blocked_out(b, d) for b in blocked],
        usb_devices=list(st.usb_devices or []) if st is not None and reported else [],
        errors=list(st.errors or []) if st is not None and reported else [],
        unlock_max_minutes=rx.unlock_max_minutes(db),
        can_assign=can_assign,
        can_unlock=can_unlock,
        silent_since=c.silent_since if c is not None else None,
        silent_detail=rx.silent_detail(c, now) if c is not None else None,
    )


# ---------------------------------------------------------------------------------------------- enforce per PC
# Report only by default (user, 23 Oct 2026): a profile's Enforce settings enforce only on the PCs switched on here.


def _enforce_out(ctx: rx.PolicyContext, d: Device, row: RestrictionEnforce | None) -> EnforceOut:
    eff = ctx.effective(d)
    return EnforceOut(
        device_id=d.id,
        hostname=d.hostname,
        on=rx.enforce_active(row, ctx.now),
        profile_id=eff.profile_id,
        profile=eff.profile_name or None,
        held=[k for k, s in eff.settings.items() if s.get("held") or s["mode"] == "enforce"],
        reason=row.reason if row is not None else None,
        until=row.until if row is not None else None,
        set_by=row.set_by if row is not None else None,
        set_at=row.set_at if row is not None else None,
    )


@router.get("/restrictions/enforce", response_model=EnforceList)
def list_enforce(db: DbDep, scope: ScopeDep, user: ReadDep, profile_id: int | None = None) -> EnforceList:
    """With profile_id: every PC that gets this profile, switched on or not. Without: the PCs switched on."""
    devices = [d for d in db.scalars(_agent_devices(scope)).unique() if rx.applies_to(d)]
    ctx = rx.PolicyContext.load(db, utcnow(), [d.id for d in devices])
    items = []
    for d in devices:
        row = ctx.enforce.get(d.id)
        if profile_id is not None:
            if ctx.assignments.for_device(d)[0] != profile_id:
                continue
        elif row is None:
            continue
        items.append(_enforce_out(ctx, d, row))
    items.sort(key=lambda e: (not e.on, e.hostname.lower()))
    return EnforceList(items=items)


def _enforce_device(db: Session, device_id: int) -> Device:
    d = db.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    if not rx.applies_to(d):
        raise ApiError(409, "not_applicable", "Restrictions apply only to PCs and servers with the Orbit agent")
    return d


def _enforce_detail(row: RestrictionEnforce | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {"reason": row.reason, "until": row.until.isoformat() if row.until else None, "by": row.set_by}


@router.put("/restrictions/devices/{device_id}/enforce", response_model=EnforceOut)
def set_enforce(device_id: int, body: EnforceIn, request: Request, db: DbDep, admin: SuperAdminStepUpDep) -> EnforceOut:
    """Switch on "Enforce the blocks on this PC" (super admin + step-up, audited): its Enforce settings enforce."""
    d = _enforce_device(db, device_id)
    reason = _clean_text(body.reason, "reason")
    now = utcnow()
    until = as_utc(body.until).replace(microsecond=0) if body.until is not None else None
    if until is not None and (until < now + timedelta(minutes=5) or until > now + timedelta(days=366)):
        raise ApiError(422, "validation_error", "until: a date from 5 minutes to one year ahead, or none")
    row = db.scalar(select(RestrictionEnforce).where(RestrictionEnforce.device_id == d.id))
    before = _enforce_detail(row)
    if row is None:
        row = RestrictionEnforce(device_id=d.id)
        db.add(row)
    row.reason, row.until, row.set_by, row.set_at = reason, until, admin.username, now
    db.flush()
    ctx = rx.PolicyContext.load(db, now, [d.id])
    out = _enforce_out(ctx, d, row)
    record_control(
        db,
        request,
        admin,
        "restrictions.enforce_on",
        d,
        "ok",
        detail={"from": before, "to": _enforce_detail(row), "settings": out.held},
        commit=False,
    )
    db.commit()
    return out


@router.delete("/restrictions/devices/{device_id}/enforce", response_model=EnforceOut)
def end_enforce(device_id: int, request: Request, db: DbDep, admin: SuperAdminStepUpDep) -> EnforceOut:
    """Switch it off: the PC reports only again (super admin + step-up, audited)."""
    d = _enforce_device(db, device_id)
    row = db.scalar(select(RestrictionEnforce).where(RestrictionEnforce.device_id == d.id))
    before = _enforce_detail(row)
    if row is not None:
        db.delete(row)
        db.flush()
    ctx = rx.PolicyContext.load(db, utcnow(), [d.id])
    out = _enforce_out(ctx, d, None)
    record_control(db, request, admin, "restrictions.enforce_off", d, "ok", detail={"from": before}, commit=False)
    db.commit()
    return out


# ---------------------------------------------------------------------------------------------- exceptions


@router.get("/restrictions/exceptions", response_model=list[ExceptionOut])
def list_exceptions(db: DbDep, scope: ScopeDep, user: ReadDep, device_id: int | None = None) -> list[ExceptionOut]:
    q = select(RestrictionException).order_by(RestrictionException.created_at.desc())
    if device_id is not None:
        q = q.where(RestrictionException.device_id == device_id)
    out = []
    can = has_permission(user, ASSIGN)
    for e in db.scalars(q):
        d = db.get(Device, e.device_id)
        if d is None or not scope.sees_device(d):
            continue
        out.append(_exception_out(e, d, can and scope.manages_device(d)))
    return out


@router.post("/restrictions/devices/{device_id}/exceptions", response_model=ExceptionOut, status_code=201)
def set_exception(
    device_id: int, body: ExceptionIn, request: Request, db: DbDep, target: ExceptionTarget
) -> ExceptionOut:
    d = target.device
    if not rx.applies_to(d):
        raise ApiError(409, "not_applicable", "Restrictions apply only to PCs and servers with the Orbit agent")
    if body.setting not in rx.BY_KEY or not rx.setting_applies(body.setting, d):
        raise ApiError(422, "validation_error", "setting: not a setting of this device")
    try:
        entry = rx.clean_entry(body.setting, body.model_dump())
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    note = _clean_text(body.note, "note")
    now = utcnow()
    if body.always:
        until = rx.ALWAYS
    elif body.until is None:
        raise ApiError(422, "validation_error", "until: say when the exception ends, or choose Always")
    else:
        until = as_utc(body.until).replace(microsecond=0)
    if not body.always and (
        until < now + timedelta(minutes=rx.EXCEPTION_MIN_MINUTES)
        or until > now + timedelta(days=rx.EXCEPTION_MAX_DAYS, minutes=1)
    ):
        raise ApiError(
            422,
            "validation_error",
            f"until: an exception ends in {rx.EXCEPTION_MIN_MINUTES} minutes to {rx.EXCEPTION_MAX_DAYS} days; "
            "then the profile applies again",
        )
    user = target.user
    if d.type in rx.RDP_HOST_TYPES and user.role != "super_admin":
        record_control(db, request, user, "restrictions.exception", d, "refused", "rdp_host_super_admin")
        raise forbidden(RDP_HOST_MSG)
    ctx = rx.PolicyContext.load(db, now, [d.id])
    current = ctx.effective(d).settings.get(body.setting)
    if current is not None and rx.is_looser(body.setting, current, entry) and not _may_loosen(user):
        record_control(db, request, user, "restrictions.exception", d, "refused", f"needs:{UNLOCK}")
        raise forbidden(_loosen_message([body.setting]))
    e = db.scalar(
        select(RestrictionException).where(
            RestrictionException.device_id == d.id, RestrictionException.setting == body.setting
        )
    )
    before = (
        {"mode": e.mode, "value": e.value, "note": e.note, "until": rx.until_text(e.until)} if e is not None else None
    )
    if e is None:
        e = RestrictionException(device_id=d.id, setting=body.setting, created_at=now)
        db.add(e)
    e.mode, e.value, e.ssids, e.note = entry["mode"], entry["value"], entry.get("ssids", []), note
    e.sites = entry.get("sites", [])
    e.programs = rx.exception_programs(entry) if body.setting in rx.PROGRAM_SETTINGS else None
    e.until = until
    e.created_by = target.user.username
    e.created_at = now
    e.updated_at = now
    db.flush()
    record_control(
        db,
        request,
        target.user,
        "restrictions.exception",
        d,
        "ok",
        detail={"setting": body.setting, "from": before, "to": {**entry, "note": note, "until": rx.until_text(until)}},
        commit=False,
    )
    db.commit()
    return _exception_out(e, d, True)


@router.delete("/restrictions/devices/{device_id}/exceptions/{setting}", status_code=204)
def delete_exception(device_id: int, setting: str, request: Request, db: DbDep, target: ExceptionTarget) -> Response:
    e = db.scalar(
        select(RestrictionException).where(
            RestrictionException.device_id == target.device.id, RestrictionException.setting == setting
        )
    )
    if e is None:
        raise not_found("Exception")
    d, user = target.device, target.user
    if d.type in rx.RDP_HOST_TYPES and user.role != "super_admin":
        record_control(db, request, user, "restrictions.exception_delete", d, "refused", "rdp_host_super_admin")
        raise forbidden(RDP_HOST_MSG)
    now = utcnow()
    if as_utc(e.until) > now and not _may_loosen(user):  # an ended one changes nothing
        ctx = rx.PolicyContext.load(db, now, [d.id])
        eff, without = ctx.effective(d).settings, ctx.effective(d, skip_exception=setting).settings
        if rx.loosened(eff, without):
            record_control(db, request, user, "restrictions.exception_delete", d, "refused", f"needs:{UNLOCK}")
            raise forbidden(_loosen_message([setting]))
    before = {"mode": e.mode, "value": e.value, "note": e.note, "until": rx.until_text(e.until)}
    db.delete(e)
    record_control(
        db,
        request,
        target.user,
        "restrictions.exception_delete",
        target.device,
        "ok",
        detail={"setting": setting, "from": before},
        commit=False,
    )
    db.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------------------------------------- unlocks


@router.get("/restrictions/unlocks", response_model=UnlockList)
def list_unlocks(
    db: DbDep,
    scope: ScopeDep,
    user: ReadDep,
    status: Literal["active", "history"] = "active",
    device_id: int | None = None,
) -> UnlockList:
    now = utcnow()
    # The scope filter is part of the query, so the limit counts only rows the user may see (C21.14).
    q = select(RestrictionUnlock, Device).join(Device, Device.id == RestrictionUnlock.device_id)
    filt = scope.device_filter()
    if filt is not None:
        q = q.where(filt)
    if device_id is not None:
        q = q.where(RestrictionUnlock.device_id == device_id)
    if status == "active":
        q = q.where(RestrictionUnlock.ended_at.is_(None), RestrictionUnlock.until > now).order_by(
            RestrictionUnlock.until
        )
    else:
        q = q.where(~(RestrictionUnlock.ended_at.is_(None) & (RestrictionUnlock.until > now))).order_by(
            RestrictionUnlock.created_at.desc(), RestrictionUnlock.id.desc()
        )
    can = has_permission(user, UNLOCK)
    out = [
        _unlock_out(u, d, now, can and scope.manages_device(d))
        for u, d in db.execute(q.options(joinedload(Device.room).joinedload(Room.branch)).limit(500)).unique().all()
    ]
    return UnlockList(items=out, as_of=now)


def _apply_job(db: Session, user: User, d: Device, why: str) -> int | None:
    """Takes a change to one PC at once (unlock / end early) when it has a remote-control link."""
    if not d.mesh_node_id:
        return None
    job = create_job(
        db,
        kind=rx.APPLY_KIND,
        title=f"{why} on {d.hostname}",
        devices=[d],
        user=user,
        params={"reason": why},
        expires_in=rx.APPLY_EXPIRES,
        commit=False,
    )
    return job.id


@router.post("/restrictions/devices/{device_id}/unlocks", response_model=UnlockOut, status_code=201)
def create_unlock(device_id: int, body: UnlockIn, request: Request, db: DbDep, target: UnlockTarget) -> UnlockOut:
    d, user = target.device, target.user
    now = utcnow()
    if not rx.applies_to(d):
        raise ApiError(409, "not_applicable", "Restrictions apply only to PCs and servers with the Orbit agent")
    if body.setting not in rx.BY_KEY:
        raise ApiError(422, "validation_error", "setting: unknown setting")
    label = rx.BY_KEY[body.setting].label
    if body.setting in rx.RECORD_ONLY:
        raise ApiError(409, "nothing_to_unlock", f"{label} blocks nothing, so there is nothing to unlock")
    ctx = rx.PolicyContext.load(db, now, [d.id])
    s = ctx.effective(d).settings.get(body.setting)
    if s is None or s["mode"] != "enforce":
        what = "reported only (nothing is blocked)" if s is not None and s["mode"] == "report" else "not restricted"
        raise ApiError(409, "nothing_to_unlock", f"{label} is {what} on this PC, so there is nothing to unlock")
    reason = _clean_text(body.reason, "reason")
    if body.always:
        minutes = 0
    elif body.until is not None:
        minutes = int((as_utc(body.until) - now).total_seconds() // 60)
    elif body.minutes is not None:
        minutes = body.minutes
    else:
        raise ApiError(422, "validation_error", "minutes: say for how long")
    limit = rx.unlock_max_minutes(db)
    if not body.always and (minutes < rx.UNLOCK_MIN_MINUTES or minutes > limit):
        raise ApiError(
            422,
            "validation_error",
            f"An unlock lasts {rx.UNLOCK_MIN_MINUTES} minutes to {limit // 60}h{limit % 60:02d}",
        )
    until = rx.ALWAYS if body.always else now + timedelta(minutes=minutes)
    replaced = None
    for old in ctx.unlocks.get(d.id, []):
        if old.setting == body.setting:
            old.ended_at, old.ended_by = now, user.username
            replaced = old.id
    u = RestrictionUnlock(
        device_id=d.id,
        setting=body.setting,
        starts_at=now,
        until=until,
        reason=reason,
        created_by=user.username,
        created_at=now,
    )
    db.add(u)
    db.flush()
    job_id = _apply_job(db, user, d, f"Unlock {label}")
    until_ist = "always (until ended)" if body.always else "until " + until.astimezone(rx.mhours.IST).strftime("%H:%M")
    db.add(
        Event(
            at=now,
            severity="info",
            kind="restriction_unlocked",
            title=f"{label} unlocked on {rx.device_label(d)} {until_ist} by {user.username}: {reason}"[:255],
            device_id=d.id,
        )
    )
    record_control(
        db,
        request,
        user,
        "restrictions.unlock",
        d,
        "ok",
        detail={
            "setting": body.setting,
            "minutes": None if body.always else minutes,
            "until": rx.until_text(until),
            "reason": reason,
            "unlock_id": u.id,
            "replaced": replaced,
            "job_id": job_id,
        },
        commit=False,
    )
    db.commit()
    return _unlock_out(u, d, now, True, job_id)


@router.post("/restrictions/devices/{device_id}/unlocks/{unlock_id}/end", response_model=UnlockOut)
def end_unlock(device_id: int, unlock_id: int, request: Request, db: DbDep, target: UnlockTarget) -> UnlockOut:
    d, user = target.device, target.user
    now = utcnow()
    u = db.get(RestrictionUnlock, unlock_id)
    if u is None or u.device_id != d.id:
        raise not_found("Unlock")
    if u.ended_at is not None or as_utc(u.until) <= now:
        raise ApiError(409, "unlock_ended", "This unlock has already ended")
    u.ended_at, u.ended_by = now, user.username
    label = rx.BY_KEY[u.setting].label if u.setting in rx.BY_KEY else u.setting
    job_id = _apply_job(db, user, d, f"End the {label} unlock")
    record_control(
        db,
        request,
        user,
        "restrictions.unlock_end",
        d,
        "ok",
        detail={"setting": u.setting, "unlock_id": u.id, "job_id": job_id},
        commit=False,
    )
    db.commit()
    return _unlock_out(u, d, now, True, job_id)


# ---------------------------------------------------------------------------------------------- blocked activity


@router.get("/restrictions/blocked", response_model=BlockedList)
def blocked_activity(
    db: DbDep,
    scope: ScopeDep,
    _: ReadDep,
    device_id: int | None = None,
    setting: Annotated[str | None, Query(max_length=32)] = None,
    days: Annotated[int, Query(ge=1, le=400)] = 30,
) -> BlockedList:
    now = utcnow()
    q = (
        select(RestrictionBlocked, Device)
        .join(Device, Device.id == RestrictionBlocked.device_id)
        .options(joinedload(Device.room).joinedload(Room.branch))
        .where(RestrictionBlocked.at >= now - timedelta(days=days))
    )
    filt = scope.device_filter()
    if filt is not None:
        q = q.where(filt)
    if device_id is not None:
        q = q.where(RestrictionBlocked.device_id == device_id)
    if setting:
        q = q.where(RestrictionBlocked.setting == setting)
    rows = db.execute(q.order_by(RestrictionBlocked.at.desc(), RestrictionBlocked.id.desc()).limit(500)).unique().all()
    return BlockedList(items=[_blocked_out(b, d) for b, d in rows], as_of=now)


# ---------------------------------------------------------------------------------------------- apply now


@router.post("/restrictions/apply", response_model=JobOut, status_code=201)
def apply_now(body: ApplyIn, request: Request, db: DbDep, bulk: ApplyDep, scope: ScopeDep) -> JobOut:
    """Starts the policy task on the chosen PCs now (MeshCentral, as SYSTEM). PCs that are off apply at their next
    start; the agent itself keeps stricter changes on Trading PCs for the change window."""
    ids = messages_core.resolve_targets(db, scope, body.device_ids, body.branch_ids, body.room_ids)
    devices = bulk.check(ids)
    # A Linux host (no restriction engine) is skipped, not failed.
    skipped = {d.id: rx.NOT_APPLICABLE for d in devices if not rx.applies_to(d)}
    job = create_job(
        db,
        kind=rx.APPLY_KIND,
        title=rx.apply_title(devices),
        devices=devices,
        user=bulk.user,
        params={"branch_ids": list(dict.fromkeys(body.branch_ids)), "room_ids": list(dict.fromkeys(body.room_ids))},
        expires_in=rx.APPLY_EXPIRES,
        skipped=skipped,
        commit=False,
    )
    for d in devices:
        why = skipped.get(d.id)
        detail = {"job_id": job.id, **({"skipped": why} if why else {})}
        record_control(db, request, bulk.user, rx.APPLY_KIND, d, "ok", detail=detail, commit=False)
    db.commit()
    return job_out(db, job, scope)
