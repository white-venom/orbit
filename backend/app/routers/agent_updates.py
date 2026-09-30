"""Agent auto-update: the agent-facing check/report/download routes and the super admin page API.

Agent routes (/api/agent/*) have no user session. A PC identifies itself with its device_key and the random
update identity its installer created (Authorization: Orbit-Agent <secret>), trusted on first use. They
never return anything secret: packages are public but signed, and PCs verify the signature themselves.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import agent_updates as au
from .. import audit
from ..audit import client_ip
from ..deps import DbDep, SettingsDep, SuperAdminDep, SuperAdminStepUpDep, check_step_up
from ..errors import ApiError, not_found
from ..models import AgentRollout, AgentUpdateStatus, AgentVersion, Branch, Device, Room
from ..timeutil import Ts, utcnow

log = logging.getLogger("orbit.agent_updates")

agent_router = APIRouter(prefix="/agent", tags=["agent"])
router = APIRouter(prefix="/agent-updates", tags=["agent-updates"])

_SECRET_RE = re.compile(r"^[A-Fa-f0-9]{32,128}$")


def _limiter(request: Request) -> au.RateLimiter:
    return request.app.state.agent_limiter  # type: ignore[no-any-return]


def _limit(request: Request, key: str, limit: tuple[int, float]) -> None:
    lim = _limiter(request)
    wait = lim.hit("global", *au.GLOBAL_LIMIT) or lim.hit(key, *limit)
    if wait:
        raise ApiError(429, "too_many_requests", "Too many update requests; try later", {"Retry-After": str(wait)})


def _agent_secret(request: Request) -> str:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    value = value.strip()
    if scheme.lower() != "orbit-agent" or not _SECRET_RE.match(value):
        raise ApiError(401, "agent_auth_required", "Send the agent's update identity (Authorization: Orbit-Agent <id>)")
    return value.lower()


def _status_row(db: DbDep, request: Request, device: Device, secret: str) -> AgentUpdateStatus:
    """Trust on first use: the first identity seen for a device is kept; another one is refused (403) until a
    super admin resets it on the Agent updates page (e.g. after an uninstall and reinstall)."""
    digest = hashlib.sha256(secret.encode()).hexdigest()
    row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device.id))
    if row is None:
        row = AgentUpdateStatus(device_id=device.id, secret_hash=digest, checks=0)
        db.add(row)
    elif row.secret_hash is None:
        row.secret_hash = digest
    elif not hmac.compare_digest(row.secret_hash, digest):
        row.identity_mismatch_at = utcnow()
        db.commit()
        log.warning("agent update identity mismatch for %s from %s", device.hostname, client_ip(request))
        raise ApiError(
            403,
            "agent_identity_mismatch",
            "This PC's update identity does not match. A super admin can reset it on the Agent updates page.",
        )
    row.last_ip = client_ip(request)[:64]
    return row


# ---------------------------------------------------------------------------------------------- agent API


class UpdateCheckOut(BaseModel):
    update: bool
    reason: (
        str | None
    )  # no_rollout, paused, up_to_date, newer_installed, rollback_not_signed, package_missing, unknown_device
    version: str | None
    kind: Literal["upgrade", "rollback"] | None
    manifest_url: str | None = None
    signature_url: str | None = None
    package_url: str | None = None
    rollback_url: str | None = None
    rollback_signature_url: str | None = None
    check_after_seconds: int = au.CHECK_AFTER_SECONDS
    # Agent watchdog: true when this PC's Zabbix data is stale while the updater can reach Orbit. The updater then
    # restarts the Zabbix Agent 2 service (at most once an hour). Older updaters ignore this field.
    zabbix_stale: bool = False


@agent_router.get("/update-check", response_model=UpdateCheckOut)
def update_check(
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    device_key: Annotated[str, Query(min_length=1, max_length=128)],
    version: Annotated[str, Query(min_length=5, max_length=32)],
) -> UpdateCheckOut:
    secret = _agent_secret(request)
    _limit(request, f"check:{device_key}", au.CHECK_LIMIT)
    if au.parse_version(version) is None:
        raise ApiError(422, "validation_error", "version must look like 1.2.3")
    device = au.find_device(db, device_key)
    if device is None:
        # No DB write for unknown keys: nothing to flood. Zabbix sync adds the PC within minutes.
        return UpdateCheckOut(update=False, reason="unknown_device", version=None, kind=None)
    row = _status_row(db, request, device, secret)
    now = utcnow()
    row.reported_version = version
    row.last_check_at = now
    row.checks = (row.checks or 0) + 1
    rollout = au.governing_rollout(au.load_rollouts(db), device)
    offer = au.decide_offer(rollout, version, now, settings.agent_packages_dir)
    if offer.update:
        row.target_version = offer.version
    stale = au.zabbix_stale(device, now)
    db.commit()
    out = UpdateCheckOut(
        update=offer.update,
        reason=offer.reason,
        version=offer.version,
        kind=offer.kind,  # type: ignore[arg-type]
        zabbix_stale=stale,
    )
    if offer.update and rollout is not None:
        for k, v in au.file_urls(rollout.version, offer.kind == "rollback").items():
            setattr(out, k, v)
    return out


class AgentReportIn(BaseModel):
    device_key: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=5, max_length=32)  # installed now (after the attempt)
    target_version: str | None = Field(default=None, max_length=32)
    status: Literal["started", "updated", "failed", "rejected"]
    error: str | None = Field(default=None, max_length=4000)


@agent_router.post("/report", status_code=204)
def agent_report(body: AgentReportIn, request: Request, db: DbDep) -> Response:
    secret = _agent_secret(request)
    _limit(request, f"report:{body.device_key}", au.REPORT_LIMIT)
    if au.parse_version(body.version) is None or (
        body.target_version and au.parse_version(body.target_version) is None
    ):
        raise ApiError(422, "validation_error", "version must look like 1.2.3")
    device = au.find_device(db, body.device_key)
    if device is None:
        raise ApiError(404, "unknown_device", "Unknown device")
    row = _status_row(db, request, device, secret)
    now = utcnow()
    row.status = body.status
    row.error = (body.error or "").strip()[:500] or None
    row.target_version = body.target_version
    row.reported_version = body.version
    row.last_report_at = now
    if body.status == "updated":
        device.agent_version = body.version
    if body.status == "rejected":
        log.warning("agent update REJECTED on %s (%s): %s", device.hostname, body.target_version, row.error)
    db.commit()
    return Response(status_code=204)


@agent_router.get("/files/{version}/{name}")
def agent_file(version: str, name: str, db: DbDep, settings: SettingsDep) -> FileResponse:
    """Package files of registered versions only. Public on the LAN: every file is signed or hashed."""
    if au.parse_version(version) is None:
        raise not_found("File")
    v = db.scalar(select(AgentVersion).where(AgentVersion.version == version))
    allowed = {"manifest.json", "manifest.sig", "rollback.json", "rollback.sig"}
    if v is None or (name not in allowed and name != v.package_file):
        raise not_found("File")
    root = au.version_folder(settings.agent_packages_dir, version).resolve()
    path = (root / name).resolve()
    if path.parent != root or not path.is_file():
        raise not_found("File")
    media = "application/zip" if name.endswith(".zip") else "application/octet-stream"
    return FileResponse(path, media_type=media, filename=name)


# ---------------------------------------------------------------------------------------------- admin API


class AgentVersionOut(BaseModel):
    id: int
    version: str
    built_at: Ts | None
    published_at: Ts
    published_by: str
    notes: str
    file_count: int
    package_size: int
    package_sha256: str
    key_id: str
    min_installer_version: str
    source_commit: str | None
    demo: bool
    files_present: bool
    rollback_available: bool
    rollback_expires_at: Ts | None
    devices_on: int


class AgentRolloutOut(BaseModel):
    id: int
    version: str
    kind: Literal["update", "rollback"]
    target: Literal["devices", "branches", "rooms", "all"]
    target_ids: list[int]
    target_labels: list[str]
    percent: int
    paused: bool
    created_at: Ts
    created_by: str
    updated_at: Ts
    devices_governed: int  # devices this rollout decides for now (newer rollouts win)
    devices_updated: int
    devices_failed: int


AgentDeviceState = Literal[
    "identity_mismatch",
    "rejected",
    "failed",
    "updating",
    "pending",
    "paused",
    "updated",
    "no_rollout",
    "not_checking_in",
]


class AgentDeviceOut(BaseModel):
    device_id: int
    hostname: str
    type: str
    branch_id: int | None
    branch_name: str | None
    room_id: int | None
    room_name: str | None
    current_version: str | None
    target_version: str | None
    state: AgentDeviceState
    error: str | None
    rollout_id: int | None
    last_check_at: Ts | None
    last_report_at: Ts | None


class AgentUpdatesTotals(BaseModel):
    devices: int
    updated: int
    pending: int  # pending + updating + paused
    failed: int  # failed + rejected + identity_mismatch
    not_checking_in: int
    no_rollout: int
    # Devices left out of the list: no Orbit agent version was ever reported and no updater ever checked in
    # (e.g. a Linux host from Zabbix that was approved by mistake). They have no Orbit agent to update.
    no_agent_version: int = 0


class AgentUpdatesOut(BaseModel):
    as_of: Ts
    latest_version: str | None
    versions: list[AgentVersionOut]
    rollouts: list[AgentRolloutOut]
    devices: list[AgentDeviceOut]
    totals: AgentUpdatesTotals


def _names(db: DbDep) -> dict[str, dict[int, str]]:
    branches = {b.id: b.name for b in db.scalars(select(Branch))}
    rooms = {r.id: f"{branches.get(r.branch_id, '?')} → {r.name}" for r in db.scalars(select(Room))}
    devices = {d.id: d.hostname for d in db.scalars(select(Device))}
    return {"branches": branches, "rooms": rooms, "devices": devices}


@router.get("", response_model=AgentUpdatesOut)
def agent_updates_page(db: DbDep, settings: SettingsDep, _: SuperAdminDep) -> AgentUpdatesOut:
    return build_page(db, settings)


def build_page(db: DbDep, settings: SettingsDep) -> AgentUpdatesOut:
    now = utcnow()
    versions = list(db.scalars(select(AgentVersion)))
    versions.sort(key=lambda v: au.parse_version(v.version) or (0, 0, 0), reverse=True)
    rollouts = au.load_rollouts(db)
    status = {s.device_id: s for s in db.scalars(select(AgentUpdateStatus))}
    names = _names(db)

    rows: list[AgentDeviceOut] = []
    per_rollout: dict[int, list[str]] = {}
    on_version: dict[str, int] = {}
    no_agent_version = 0
    for d in au.agent_devices(db):
        s = status.get(d.id)
        current = (s.reported_version if s else None) or d.agent_version
        if s is None and not current:
            no_agent_version += 1  # nothing to update: it never reported an Orbit agent
            continue
        r = au.governing_rollout(rollouts, d)
        state, target = au.device_state(s, r, current)
        if current:
            on_version[current] = on_version.get(current, 0) + 1
        if r is not None:
            per_rollout.setdefault(r.id, []).append(state)
        rows.append(
            AgentDeviceOut(
                device_id=d.id,
                hostname=d.hostname,
                type=d.type,
                branch_id=d.room.branch_id if d.room else None,
                branch_name=names["branches"].get(d.room.branch_id) if d.room else None,
                room_id=d.room_id,
                room_name=d.room.name if d.room else None,
                current_version=current,
                target_version=target,
                state=state,  # type: ignore[arg-type]
                error=s.error if s and state in ("failed", "rejected") else None,
                rollout_id=r.id if r else None,
                last_check_at=s.last_check_at if s else None,
                last_report_at=s.last_report_at if s else None,
            )
        )
    rows.sort(key=lambda x: (au.DEVICE_STATES.index(x.state), x.hostname.lower()))

    def count(*states: str) -> int:
        return sum(1 for x in rows if x.state in states)

    return AgentUpdatesOut(
        as_of=now,
        latest_version=versions[0].version if versions else None,
        versions=[
            AgentVersionOut(
                id=v.id,
                version=v.version,
                built_at=v.built_at,
                published_at=v.published_at,
                published_by=v.published_by,
                notes=v.notes,
                file_count=v.file_count,
                package_size=v.package_size,
                package_sha256=v.package_sha256,
                key_id=v.key_id,
                min_installer_version=v.min_installer_version,
                source_commit=v.source_commit,
                demo=v.demo,
                files_present=au.files_present(settings.agent_packages_dir, v),
                rollback_available=au.rollback_valid(v, now),
                rollback_expires_at=v.rollback_expires_at,
                devices_on=on_version.get(v.version, 0),
            )
            for v in versions
        ],
        rollouts=[
            AgentRolloutOut(
                id=r.id,
                version=r.version.version,
                kind=r.kind,  # type: ignore[arg-type]
                target=r.target,  # type: ignore[arg-type]
                target_ids=list(r.target_ids or []),
                target_labels=au.target_labels(r, names),
                percent=r.percent,
                paused=r.paused,
                created_at=r.created_at,
                created_by=r.created_by,
                updated_at=r.updated_at,
                devices_governed=len(per_rollout.get(r.id, [])),
                devices_updated=sum(1 for s in per_rollout.get(r.id, []) if s == "updated"),
                devices_failed=sum(1 for s in per_rollout.get(r.id, []) if s in ("failed", "rejected")),
            )
            for r in rollouts
        ],
        devices=rows,
        totals=AgentUpdatesTotals(
            devices=len(rows),
            updated=count("updated"),
            pending=count("pending", "updating", "paused"),
            failed=count("failed", "rejected", "identity_mismatch"),
            not_checking_in=count("not_checking_in"),
            no_rollout=count("no_rollout"),
            no_agent_version=no_agent_version,
        ),
    )


class RolloutIn(BaseModel):
    version: str = Field(min_length=5, max_length=32)
    kind: Literal["update", "rollback"] = "update"
    target: Literal["devices", "branches", "rooms", "all"]
    target_ids: list[int] = Field(default_factory=list, max_length=2000)
    percent: int = Field(default=100, ge=1, le=100)


def _check_target_ids(db: DbDep, target: str, ids: list[int]) -> list[int]:
    if target == "all":
        return []
    ids = sorted(set(ids))
    if not ids:
        raise ApiError(422, "validation_error", "Pick at least one device, branch or room")
    if target == "devices":
        found = {d.id for d in au.agent_devices(db) if d.id in ids}
    elif target == "branches":
        found = set(db.scalars(select(Branch.id).where(Branch.id.in_(ids))))
    else:
        found = set(db.scalars(select(Room.id).where(Room.id.in_(ids))))
    if missing := [i for i in ids if i not in found]:
        what = "devices with the Orbit agent" if target == "devices" else target
        raise ApiError(422, "validation_error", f"Unknown {what}: {missing[:20]}")
    return ids


def _get_rollout(db: DbDep, rollout_id: int) -> AgentRollout:
    r = db.get(AgentRollout, rollout_id)
    if r is None:
        raise not_found("Rollout")
    return r


def _rollout_detail(r: AgentRollout) -> dict[str, object]:
    return {
        "version": r.version.version,
        "kind": r.kind,
        "target": r.target,
        "target_ids": list(r.target_ids or []),
        "percent": r.percent,
        "paused": r.paused,
    }


# Everything that sends code to PCs (a new rollout or rollback, resuming one, widening its share, trusting a new
# update identity) needs a fresh step-up confirmation (deps.py). Pausing and narrowing never do.


@router.post("/rollouts", response_model=AgentRolloutOut, status_code=201)
def create_rollout(
    body: RolloutIn, request: Request, db: DbDep, settings: SettingsDep, admin: SuperAdminStepUpDep
) -> AgentRolloutOut:
    v = db.scalar(select(AgentVersion).where(AgentVersion.version == body.version))
    if v is None:
        raise not_found("Version")
    if body.kind == "rollback" and not au.rollback_valid(v):
        raise ApiError(
            409,
            "rollback_not_signed",
            f"Version {v.version} has no valid signed rollback. On the host PC run "
            f"Publish-OrbitAgentUpdate.ps1 -RollbackTo {v.version} first.",
        )
    ids = _check_target_ids(db, body.target, body.target_ids)
    now = utcnow()
    r = AgentRollout(
        version_id=v.id,
        kind=body.kind,
        target=body.target,
        target_ids=ids,
        percent=100 if body.target == "devices" else body.percent,
        created_at=now,
        updated_at=now,
        created_by=admin.username,
    )
    db.add(r)
    db.flush()
    r.version = v
    action = "agent_update.rollback" if body.kind == "rollback" else "agent_update.rollout"
    audit.record(db, request, admin, action, "agent_rollout", r.id, _rollout_detail(r))
    return _rollout_out(db, settings, r.id)


def _rollout_out(db: DbDep, settings: SettingsDep, rollout_id: int) -> AgentRolloutOut:
    page = build_page(db, settings)
    for r in page.rollouts:
        if r.id == rollout_id:
            return r
    raise not_found("Rollout")


def _set_paused(
    db: DbDep, settings: SettingsDep, request: Request, admin: SuperAdminDep, rollout_id: int, paused: bool
) -> AgentRolloutOut:
    r = _get_rollout(db, rollout_id)
    if r.paused != paused:
        r.paused = paused
        r.updated_at = utcnow()
        action = "agent_update.pause" if paused else "agent_update.resume"
        audit.record(db, request, admin, action, "agent_rollout", r.id, _rollout_detail(r))
    return _rollout_out(db, settings, r.id)


@router.post("/rollouts/{rollout_id}/pause", response_model=AgentRolloutOut)
def pause_rollout(
    rollout_id: int, request: Request, db: DbDep, settings: SettingsDep, admin: SuperAdminDep
) -> AgentRolloutOut:
    return _set_paused(db, settings, request, admin, rollout_id, True)


@router.post("/rollouts/{rollout_id}/resume", response_model=AgentRolloutOut)
def resume_rollout(
    rollout_id: int, request: Request, db: DbDep, settings: SettingsDep, admin: SuperAdminStepUpDep
) -> AgentRolloutOut:
    return _set_paused(db, settings, request, admin, rollout_id, False)


class RolloutPatchIn(BaseModel):
    percent: int = Field(ge=1, le=100)


@router.patch("/rollouts/{rollout_id}", response_model=AgentRolloutOut)
def update_rollout(
    rollout_id: int, body: RolloutPatchIn, request: Request, db: DbDep, settings: SettingsDep, admin: SuperAdminDep
) -> AgentRolloutOut:
    r = _get_rollout(db, rollout_id)
    if r.target == "devices":
        raise ApiError(422, "validation_error", "A rollout to picked devices always covers all of them")
    if body.percent > r.percent:
        check_step_up(request, admin)  # widening sends the version to more PCs
    if r.percent != body.percent:
        before = r.percent
        r.percent = body.percent
        r.updated_at = utcnow()
        audit.record(
            db,
            request,
            admin,
            "agent_update.percent",
            "agent_rollout",
            r.id,
            {**_rollout_detail(r), "from_percent": before},
        )
    return _rollout_out(db, settings, r.id)


@router.post("/devices/{device_id}/reset-identity", status_code=204)
def reset_identity(device_id: int, request: Request, db: DbDep, admin: SuperAdminStepUpDep) -> Response:
    row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device_id))
    device = db.get(Device, device_id)
    if row is None or device is None:
        raise not_found("Device update status")
    row.secret_hash = None
    row.identity_mismatch_at = None
    audit.record(db, request, admin, "agent_update.reset_identity", "device", device_id, {"hostname": device.hostname})
    return Response(status_code=204)
