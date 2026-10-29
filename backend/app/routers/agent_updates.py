"""Agent auto-update: the agent-facing check/report/download routes and the super admin page API.

Agent routes (/api/agent/*) have no user session. A PC identifies itself with its device_key and the random
update identity its installer created (Authorization: Orbit-Agent <secret>), trusted on first use (or set by
Orbit Setup's enroll, app/setup.py). They never return anything secret: packages are public but signed, and PCs
verify the signature themselves.
- GET /agent/latest: the session helpers' read-only question "is a version waiting for this device?" (no identity,
  no database write); the helper then starts the SYSTEM updater task at once.
- Linux agents with the updater send platform=linux and get Linux rollouts only; their packages are served at
  /agent/files/linux/<version>/<name>.

Releases (super admins, app/agent_releases.py):
- GET  /agent-updates/releases            every known version: update package, installer zip, signed or not
- POST /agent-updates/releases/preflight  {size_bytes} "confirm it's you" and size / disk checks before an upload
- POST /agent-updates/releases            the bundle as application/octet-stream (streamed to disk, at most 300 MB);
                                          with "Always use the newest", new installs are first kept on the version
                                          they get now, so an upload alone never changes the PCs (request 142)
- GET  /agent-updates/releases/{v}/roll-out   what "Roll out to all PCs" would do (PCs, trading PCs, pilots)
- POST /agent-updates/releases/{v}/roll-out   new installs get v, automatic updates on ("confirm it's you")
- POST /agent-updates/installer-version   {version | null}: the installer new installs get (null = the newest)

Automatic updates (super admins, app/agent_auto.py; also in GET /agent-updates as "automatic"):
- GET  /agent-updates/auto                      settings, each platform's version, stage, next step and why
- PUT  /agent-updates/auto                      the settings ("confirm it's you" unless it only turns things off)
- POST /agent-updates/auto/{platform}/pause     pause the running automatic update
- POST /agent-updates/auto/{platform}/resume    go on (accepts the failures seen so far; "confirm it's you")
- POST /agent-updates/auto/{platform}/advance   "Next stage now" (skips the soak time; "confirm it's you")
Trading PCs get no offer while the market is open (reason market_hours), for every rollout.
"""

from __future__ import annotations

import hmac
import logging
import os
import re
import secrets
from collections.abc import Callable
from datetime import timedelta
from typing import Annotated, Any, BinaryIO, Literal

from fastapi import APIRouter, BackgroundTasks, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from starlette.requests import ClientDisconnect

from .. import agent_auto, audit, device_identity, entrance, mesh_repair, remote_link, self_heal
from .. import agent_installer as ai
from .. import agent_releases as ar
from .. import agent_updates as au
from .. import setup as orbit_setup
from .. import update_hold as uhold
from ..app_settings import get_setting, set_setting
from ..audit import client_ip
from ..deps import DbDep, SettingsDep, SuperAdminDep, SuperAdminStepUpDep, check_step_up
from ..errors import ApiError, not_found
from ..models import AgentRollout, AgentUpdateStatus, AgentVersion, AuditLog, Branch, Device, Event, Room, User
from ..pc_user import pc_user_name
from ..timeutil import Ts, iso, parse_ts, utcnow

log = logging.getLogger("orbit.agent_updates")

agent_router = APIRouter(prefix="/agent", tags=["agent"])
router = APIRouter(prefix="/agent-updates", tags=["agent-updates"])

_SECRET_RE = re.compile(r"^[A-Fa-f0-9]{32,128}$")

IDENTITY_IN_USE = (
    "This PC's Orbit identity already belongs to another PC, so this PC looks like a copy of it (a copied disk image). "
    "Orbit agent 0.3.0 or newer makes a new identity by itself within 15 minutes; older agents need the newest Orbit "
    "installer run once on this PC."
)


def _limiter(request: Request) -> au.RateLimiter:
    # Requests from the outside entrance count in their own buckets (app/entrance.py).
    return entrance.limiter(request, request.app.state.agent_limiter)  # type: ignore[no-any-return]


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


REBIND_WINDOW = timedelta(hours=3)


def _rebind_after_repair(db: Any, device: Device, row: AgentUpdateStatus, digest: str) -> bool:
    """O145 (PRIYANSHU-IT, 24-29 Oct 2026): Repair PC Helper reinstalls the PC, and the installer may make a new update
    identity (a "copied PC" check); the server kept the old one and refused every update check after that. A new
    identity is taken once when this PC fetched the installer through a repair Orbit made in the last REBIND_WINDOW
    (its one-time download, audited as agent.repair_helper_download), no identity was taken since that download, and no
    other device uses it. Audited as agent_update.identity_rebound."""
    since = utcnow() - REBIND_WINDOW
    download = db.scalar(
        select(AuditLog.at)
        .where(
            AuditLog.action == "agent.repair_helper_download",
            AuditLog.target_type == "device",
            AuditLog.target_id == device.id,
            AuditLog.at >= since,
        )
        .order_by(AuditLog.at.desc())
        .limit(1)
    )
    if download is None:
        return False
    taken = db.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.action == "agent_update.identity_rebound",
            AuditLog.target_type == "device",
            AuditLog.target_id == device.id,
            AuditLog.at >= download,
        )
        .limit(1)
    )
    if taken is not None:
        return False
    if device_identity.identity_owner(db, digest, device.device_key, device.id) is not None:
        return False
    row.secret_hash = digest
    row.identity_mismatch_at = None
    db.add(
        AuditLog(
            user_id=None,
            username="Orbit (repair)",
            action="agent_update.identity_rebound",
            target_type="device",
            target_id=device.id,
            detail={"hostname": device.hostname, "repair_download_at": iso(download)},
            ip="",
        )
    )
    log.info("agent update identity of %s renewed after Orbit's repair at %s", device.hostname, iso(download))
    return True


def _status_row(db: DbDep, request: Request, device: Device, secret: str, *, claim: bool = True) -> AgentUpdateStatus:
    """Trust on first use: the first identity seen for a device is kept; another one is refused (403) until a
    super admin resets it on the Agent updates page (e.g. after an uninstall and reinstall). Orbit Setup's enroll
    also sets it (app/setup.py). claim=False (the tray's /agent/details): never take a new identity, the device
    must already have this one (403 agent_identity_unknown while it has none). An identity another device (with
    another key) already has is never claimed: 409 identity_in_use and one "Possible copied PC" warning."""
    digest = orbit_setup.identity_hash(secret)
    row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device.id))
    if (row is None or row.secret_hash is None) and not claim:
        raise ApiError(
            403,
            "agent_identity_unknown",
            "Orbit has no identity for this PC yet. Wait about 15 minutes after the installation (until its "
            "updater has checked in), then try again.",
        )
    if row is None or row.secret_hash is None:
        # Lab bug L10: a copied disk image carries the original PC's update identity. It is never taken over by a
        # device with another key (409; the agent 0.3.0+ makes a new identity by itself and checks in again).
        other = device_identity.identity_owner(db, digest, device.device_key, device.id)
        if other is not None:
            since = row.last_check_at if row is not None else None
            if row is not None:
                row.identity_mismatch_at = utcnow()
            device_identity.note_copied_pc(
                db, device.id, device_identity.identity_in_use_title(device.hostname, other), since=since
            )
            db.commit()
            log.warning(
                "agent update identity of %s is already used by %s (copied PC?) from %s",
                device.hostname,
                other.hostname,
                client_ip(request),
            )
            raise ApiError(409, "identity_in_use", IDENTITY_IN_USE)
    if row is None:
        row = AgentUpdateStatus(device_id=device.id, secret_hash=digest, checks=0)
        db.add(row)
    elif row.secret_hash is None:
        row.secret_hash = digest
    elif not hmac.compare_digest(row.secret_hash, digest) and _rebind_after_repair(db, device, row, digest):
        pass  # O145: Orbit just repaired this PC and its installer made a new identity: taken once, audited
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


class MeshRepairOfferOut(BaseModel):
    id: str
    version: str  # the signed installer release the MeshCentral agent comes from
    release_url: str
    release_signature_url: str
    package_url: str  # .../meshagent.exe (the release names it) or .../installer.zip (older releases)
    package: Literal["exe", "zip"]
    replace_unknown: bool = False  # the admin chose "Replace anyway" (no readable .msh on the PC)


class UpdateCheckOut(BaseModel):
    update: bool
    # no_rollout, paused, up_to_date, newer_installed, rollback_not_signed, package_missing, unknown_device,
    # market_hours (a trading PC waits for the market to close; agent_updates.market_holds)
    reason: str | None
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
    # "Repair remote control" (app/mesh_repair.py): reinstall the MeshCentral agent from the signed release at these
    # addresses; only to updaters that declared caps=mesh_repair. Older updaters ignore this field.
    mesh_repair: MeshRepairOfferOut | None = None
    # Request 123 (app/self_heal.py): services the PC restarts by itself now, e.g. ["remote"] = Orbit Remote (Mesh
    # Agent) when it has not been connected to MeshCentral for 15+ minutes. Only to updaters that declared
    # caps=self_heal; at most once an hour. Older updaters ignore this field.
    heal: list[str] = Field(default_factory=list)


Platform = Literal["windows", "linux"]


def _offer_for(
    db: DbDep, settings: SettingsDep, device: Device, version: str, platform: str | None
) -> tuple[AgentRollout | None, au.Offer]:
    """The governing rollout and the offer for this device (no DB writes). A trading PC gets no offer while the market
    is open (reason market_hours): it updates at its first check after the close."""
    plat = au.check_platform(device, platform)
    if plat is None:
        return None, au.Offer(False, "wrong_platform")
    now = utcnow()
    rollout = au.governing_rollout(au.load_rollouts(db), device, plat)
    offer = au.decide_offer(rollout, version, now, au.package_dirs(settings))
    # ---- T1b: trading PCs update only outside market hours (every rollout, manual or automatic) ----
    # Request 146: not for a PC an admin chose "Update to latest" for (au.hold_overridden): that one runs now.
    if offer.update and au.market_hold(db, device, now) and not au.hold_overridden(db, device, now):
        offer = au.Offer(False, "market_hours", offer.version)
    # An admin (or the restart script's side-step) holds this PC's updates until a date or its next restart.
    if offer.update and uhold.get(db, device, now) is not None:
        offer = au.Offer(False, "held", offer.version)
    # ---- end T1b ----
    return rollout, offer


@agent_router.get("/update-check", response_model=UpdateCheckOut)
def update_check(
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    device_key: Annotated[str, Query(min_length=1, max_length=128)],
    version: Annotated[str, Query(min_length=5, max_length=32)],
    platform: Platform | None = None,  # the Linux updater sends "linux"; Windows updaters send nothing
    caps: Annotated[str | None, Query(max_length=128, pattern=r"^[a-z0-9_,]*$")] = None,  # T7: e.g. "mesh_repair"
    mesh_node: Annotated[str | None, Query(max_length=128, pattern=r"^node//[A-Za-z0-9@$]{40,100}$")] = None,
    # O75 #4: the "Hostname=" of the PC's Zabbix agent config (an updater that sends it; older ones don't).
    zbx_host: Annotated[str | None, Query(max_length=128, pattern=r"^[A-Za-z0-9._-]+$")] = None,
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
    row.zbx_host = zbx_host or None  # cleared when an updater stops sending it
    rollout, offer = _offer_for(db, settings, device, version, platform)
    if offer.update:
        row.target_version = offer.version
    stale = au.zabbix_stale(device, now)
    # T7: what the updater can do and the MeshCentral node it vouches for (app/mesh_repair.py check_in).
    caps_set = set() if platform == au.LINUX else remote_link.parse_caps(caps)
    repair = mesh_repair.check_in(db, device, row, caps_set, mesh_node, settings, now)
    # Request 123: a restart of a stuck service, unless a reinstall ("Repair remote control") is on its way anyway.
    heal = None if repair else self_heal.heal_for(db, device, caps_set, now, settings)
    db.commit()
    out = UpdateCheckOut(
        update=offer.update,
        reason=offer.reason,
        version=offer.version,
        kind=offer.kind,  # type: ignore[arg-type]
        zabbix_stale=stale,
        mesh_repair=MeshRepairOfferOut(**repair) if repair else None,
        heal=list(heal["parts"]) if heal else [],
    )
    if offer.update and rollout is not None:
        for k, v in au.file_urls(rollout.version, offer.kind == "rollback").items():
            setattr(out, k, v)
    return out


class LatestOut(BaseModel):
    """The read-only answer for the session helpers: is a version waiting for this device? No download addresses,
    nothing secret; the updater (SYSTEM) still checks in with its identity and verifies everything itself."""

    update: bool
    reason: str | None
    version: str | None
    kind: Literal["upgrade", "rollback"] | None
    check_after_seconds: int = au.CHECK_AFTER_SECONDS


@agent_router.get("/latest", response_model=LatestOut)
def latest(
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    device_key: Annotated[str, Query(min_length=1, max_length=128)],
    version: Annotated[str, Query(min_length=5, max_length=32)],
    platform: Platform | None = None,
) -> LatestOut:
    """GET /api/agent/latest: the same offer /update-check would make, without an identity and without any database
    write (no last check, no status row, no "possible copied PC"). The Windows session helper asks it every 15 minutes
    and starts the "Orbit Agent Update" task when a version is waiting, instead of waiting for the next run."""
    # Its own global bucket (not the shared "global" agent one), so flooding /latest with random keys cannot make
    # /update-check or /report answer 429.
    lim = _limiter(request)
    wait = lim.hit("latest:global", *au.LATEST_GLOBAL_LIMIT) or lim.hit(f"latest:{device_key}", *au.LATEST_LIMIT)
    if wait:
        raise ApiError(429, "too_many_requests", "Too many update requests; try later", {"Retry-After": str(wait)})
    if au.parse_version(version) is None:
        raise ApiError(422, "validation_error", "version must look like 1.2.3")
    device = au.find_device(db, device_key)
    if device is not None:
        _rollout, offer = _offer_for(db, settings, device, version, platform)
        if offer.update:
            return LatestOut(update=True, reason=None, version=offer.version, kind=offer.kind)  # type: ignore[arg-type]
    # No offer, and an unknown device key, answer exactly the same: nobody can probe which keys exist.
    return LatestOut(update=False, reason=None, version=None, kind=None)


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


# ---- "Repair remote control" (app/mesh_repair.py): the signed release files and the PC's result -------------------


def _repair_device(request: Request, db: DbDep, device_key: str, bucket: str, limit: tuple[int, float]) -> Device:
    """The device whose own updater identity sent this request. The device's own rate bucket is counted only after
    that check (before it, only the shared global cap), so nobody can use up a PC's repair budget with its key."""
    secret = _agent_secret(request)
    lim = _limiter(request)
    wait = lim.hit("global", *au.GLOBAL_LIMIT)
    if wait:
        raise ApiError(429, "too_many_requests", "Too many update requests; try later", {"Retry-After": str(wait)})
    device = au.find_device(db, device_key)
    if device is None:
        raise ApiError(404, "unknown_device", "Unknown device")
    _status_row(db, request, device, secret, claim=False)
    wait = lim.hit(f"{bucket}:{device_key}", *limit)
    if wait:
        db.commit()
        raise ApiError(429, "too_many_requests", "Too many repair requests; try later", {"Retry-After": str(wait)})
    return device


@agent_router.get("/mesh-repair/files/{version}/{name}")
def mesh_repair_file(
    version: str,
    name: str,
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    device_key: Annotated[str, Query(min_length=1, max_length=128)],
) -> Response:
    """One file of the signed release a repair uses: release.json, release.sig, and the MeshCentral agent alone
    (meshagent.exe, when the release names it) or the installer zip (older releases). Only for the device's own
    updater (its identity) while that device has an open repair for exactly this version: the zip holds the Zabbix
    key and the MeshCentral group, and never goes to anyone else."""
    if name not in mesh_repair.FILE_TYPES or au.parse_version(version) is None:
        raise not_found("File")
    device = _repair_device(request, db, device_key, "repair-file", mesh_repair.FILE_LIMIT)
    rec = mesh_repair.open_request(db, device.id)
    if rec is None or rec.get("version") != version:
        db.commit()
        raise ApiError(404, "no_repair", "No open remote-control repair for this PC")
    found = mesh_repair.repair_file(settings, rec, name)
    db.commit()
    if isinstance(found, bytes):
        return Response(content=found, media_type=mesh_repair.FILE_TYPES[name])
    if found is None or not os.path.isfile(found):
        raise ApiError(404, "not_found", "This file of the repair's release is not on the Orbit server")
    return FileResponse(found, media_type=mesh_repair.FILE_TYPES[name], filename=f"orbit-repair-{version}-{name}")


class MeshRepairReportIn(BaseModel):
    device_key: str = Field(min_length=1, max_length=128)
    id: str = Field(pattern=r"^[0-9a-f]{16}$")
    status: Literal["done", "failed", "refused"]
    detail: str | None = Field(default=None, max_length=2000)
    node_id: str | None = Field(default=None, max_length=128)  # the MeshCentral agent's id after the repair


_NODE_RE = re.compile(r"^node//[A-Za-z0-9@$]{40,100}$")


@agent_router.post("/mesh-repair", status_code=204)
def mesh_repair_report(body: MeshRepairReportIn, request: Request, db: DbDep) -> Response:
    """The PC's result of a repair: done (the MeshCentral agent was reinstalled), failed, or refused (e.g. its
    MeshCentral agent belongs to another server). Accepted only while that request is open. The new node id is
    vouched for by the PC's identity (linked once MeshCentral lists it). One audit entry and one event per result."""
    device = _repair_device(request, db, body.device_key, "repair-report", mesh_repair.REPORT_LIMIT)
    node = body.node_id if body.node_id and _NODE_RE.match(body.node_id) else None
    now = utcnow()
    if not mesh_repair.report(db, device, body.id, body.status, body.detail, node, now):
        db.commit()
        raise ApiError(404, "no_repair", "No open remote-control repair with this id for this PC")
    if node and body.status == "done":
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device.id))
        if row is not None:
            row.mesh_node_id, row.mesh_node_at = node, now
    detail = (body.detail or "").strip()[:200]
    titles = {
        "done": ("info", f"Remote control repaired on {device.hostname}: its MeshCentral agent was reinstalled"),
        "failed": ("warning", f"Remote control repair failed on {device.hostname}: {detail or 'see update.log'}"),
        "refused": ("warning", f"Remote control repair refused by {device.hostname}: {detail or 'see update.log'}"),
    }
    severity, title = titles[body.status]
    db.add(Event(severity=severity, kind="mesh_repair", title=title[:255], device_id=device.id))
    audit.record(
        db,
        request,
        None,
        "remote.repair_result",
        "device",
        device.id,
        {"hostname": device.hostname, "request_id": body.id, "result": body.status, "detail": detail or None},
        username=f"PC {device.hostname}"[:64],
        commit=False,
    )
    db.commit()
    return Response(status_code=204)


def _package_file(db: DbDep, settings: SettingsDep, platform: str, version: str, name: str) -> FileResponse:
    if au.parse_version(version) is None:
        raise not_found("File")
    v = au.find_version(db, version, platform)
    allowed = {"manifest.json", "manifest.sig", "rollback.json", "rollback.sig"}
    if v is None or (name not in allowed and name != v.package_file):
        raise not_found("File")
    path = au.find_file(au.package_dirs(settings), version, name, platform)
    if path is None:
        raise not_found("File")
    media = (
        "application/zip"
        if name.endswith(".zip")
        else "application/gzip"
        if name.endswith(".tar.gz")
        else "application/octet-stream"
    )
    return FileResponse(path, media_type=media, filename=name)


@agent_router.get("/files/{version}/{name}")
def agent_file(version: str, name: str, db: DbDep, settings: SettingsDep) -> FileResponse:
    """Package files of registered versions only (host-published folder first, then uploaded releases). Public on
    the LAN: every file is signed or hashed."""
    return _package_file(db, settings, au.WINDOWS, version, name)


@agent_router.get("/files/linux/{version}/{name}")
def agent_linux_file(version: str, name: str, db: DbDep, settings: SettingsDep) -> FileResponse:
    """The Linux agent's package files (<packages dir>/linux/<version>/), the same rules as above. Update packages
    never hold the Zabbix key or the MeshCentral group settings."""
    return _package_file(db, settings, au.LINUX, version, name)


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
    platform: Platform = "windows"  # linux: the Linux agent's own version line (Linux devices only)


class AgentRolloutOut(BaseModel):
    id: int
    version: str
    platform: Platform = "windows"  # the version's platform: the rollout covers only devices of that platform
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
    devices_pending: int = 0  # of devices_governed: PCs still waiting in Pending (they are updated too)
    # active | paused | finished (every device it decides for runs its version) | superseded (newer rollouts decide
    # for all the devices it covers). Finished and superseded rollouts have nothing to pause.
    state: Literal["active", "paused", "finished", "superseded"] = "active"
    # Made by Automatic updates (app/agent_auto.py): paused, resumed and widened there, not row by row.
    automatic: bool = False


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
    user_name: str | None = None  # the person at the PC (request 103)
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
    # A waiting trading PC while the market is open: why it doesn't update yet (agent_updates.market_holds).
    hold: str | None = None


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


class LinuxAgentDeviceOut(BaseModel):
    """A device with the Orbit Linux agent: its own version line (0.1.x), never compared with the Windows releases
    and never in a Windows rollout. It is updated by running a newer Linux installer on it (it upgrades in place)."""

    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103)
    type: str
    branch_name: str | None
    room_name: str | None
    current_version: str | None  # the Linux agent's version (orbit.inventory agent_version)
    # True when the newest Linux installer on the server is newer than this device's agent (null: not known).
    newer_installer: bool | None = None
    last_seen_at: Ts | None = None
    # Linux agents with the updater (agent/linux/updater) check in like Windows PCs and take Linux rollouts: the same
    # states as AgentDeviceOut ("not_checking_in" for agents without the updater).
    state: AgentDeviceState = "not_checking_in"
    target_version: str | None = None
    error: str | None = None
    rollout_id: int | None = None
    last_check_at: Ts | None = None
    last_report_at: Ts | None = None
    hold: str | None = None


# ---- Automatic updates (app/agent_auto.py) ------------------------------------------------------------------------


class AutoSettingsOut(BaseModel):
    enabled: bool
    pilot_device_ids: list[int]  # [] = the devices in rooms named "Lab" or "Test", else 5 online non-trading PCs
    soak_hours: int
    min_successes: int
    max_failures: int
    market_hours_guard: bool  # trading PCs update only outside market hours (every rollout)


class AutoStageOut(BaseModel):
    key: Literal["pilot", "quarter", "all"]
    label: str
    state: Literal["done", "current", "next", "skipped"]
    devices: int | None = None  # the current stage: devices it decides for
    updated: int | None = None  # ... that run the version


class AutoHistoryOut(BaseModel):
    at: Ts
    text: str


class AutoNeedsLookOut(BaseModel):
    hostname: str
    reason: str


class AutoRunOut(BaseModel):
    id: int
    version: str
    stage: Literal["pilot", "quarter", "all"]
    status: Literal["running", "paused", "done", "stopped", "replaced"]
    started_at: Ts
    stage_started_at: Ts
    finished_at: Ts | None
    paused_at: Ts | None
    paused_by: str | None
    pause_reason: str | None
    why: str  # in words: what the run waits for, or why it paused
    next_step_at: Ts | None  # when the soak time of the current stage ends
    stages: list[AutoStageOut]
    devices: int  # every device the run decides for
    updated: int  # ... that run its version
    pending: int = 0  # ... of `devices`, PCs still waiting in Pending (they get the update too)
    failed: list[str]  # hostnames that failed on it (not accepted)
    accepted_failures: int
    history: list[AutoHistoryOut]  # newest first, at most 10
    # Request 142: failures the PC itself caused (cut-off install, antivirus / permission, full disk); they never
    # pause the run.
    needs_look: list[AutoNeedsLookOut] = Field(default_factory=list)
    pilot_summary: str | None = None  # pilot stage only: updated / off (skipped) / needs a look


class AutoPlatformOut(BaseModel):
    platform: Platform
    target_version: str | None  # the version the automatic run rolls out
    target_why: str  # how it was picked, or why there is none
    pilots: list[str]  # the pilot devices a new run starts with (hostnames)
    pilot_source: Literal["picked", "lab", "auto", "none"]
    run: AutoRunOut | None


class AutoUpdatesOut(BaseModel):
    as_of: Ts
    settings: AutoSettingsOut
    platforms: list[AutoPlatformOut]


class AgentUpdatesOut(BaseModel):
    as_of: Ts
    latest_version: str | None
    versions: list[AgentVersionOut]
    rollouts: list[AgentRolloutOut]
    devices: list[AgentDeviceOut]
    totals: AgentUpdatesTotals
    # Linux devices, listed apart (see LinuxAgentDeviceOut) with the newest Linux installer on the server.
    linux_devices: list[LinuxAgentDeviceOut] = Field(default_factory=list)
    linux_installer_version: str | None = None
    latest_linux_version: str | None = None  # the newest published Linux agent version (versions with platform linux)
    automatic: AutoUpdatesOut | None = None  # Automatic updates: settings, stage, next step and why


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
    pending_per_rollout: dict[int, int] = {}  # rollout id -> governed PCs still in Pending (not in the device list)
    matched: dict[int, int] = {}  # rollout id -> listed devices it covers (newer rollouts may decide for them)
    on_version: dict[tuple[str, str], int] = {}  # (platform, version) -> devices running it
    no_agent_version = 0
    market_holds = au.market_holds(db, now)  # trading PCs wait for the market to close
    update_holds = uhold.holds(db, now)  # PCs an admin (or the side-step) holds

    def holds(d: Device) -> str | None:
        return market_holds(d) or update_holds(d)

    def place(
        d: Device, s: AgentUpdateStatus | None, current: str | None
    ) -> tuple[AgentRollout | None, str, str | None]:
        """Rollout bookkeeping shared by Windows and Linux devices: (governing rollout, state, target)."""
        for x in rollouts:
            if au.rollout_matches(x, d):
                matched[x.id] = matched.get(x.id, 0) + 1
        r = au.governing_rollout(rollouts, d)
        state, target = au.device_state(s, r, current)
        if current:
            key = (au.device_platform(d), current)
            on_version[key] = on_version.get(key, 0) + 1
        if r is not None:
            per_rollout.setdefault(r.id, []).append(state)
            if d.state == "pending":
                pending_per_rollout[r.id] = pending_per_rollout.get(r.id, 0) + 1
        return r, state, target

    for d in au.agent_devices(db):
        s = status.get(d.id)
        current = au.agent_version_of(d, s.reported_version if s else None)
        if s is None and not current:
            no_agent_version += 1  # nothing to update: it never reported an Orbit agent
            continue
        r, state, target = place(d, s, current)
        rows.append(
            AgentDeviceOut(
                device_id=d.id,
                hostname=d.hostname,
                user_name=pc_user_name(d.assigned_user),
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
                hold=holds(d) if state == "pending" else None,
            )
        )
    rows.sort(key=lambda x: (au.DEVICE_STATES.index(x.state), x.hostname.lower()))

    def count(*states: str) -> int:
        return sum(1 for x in rows if x.state in states)

    linux_rows, linux_newest = _linux_rows(db, settings, names["branches"], status, place, holds)
    windows_versions = [v for v in versions if (v.platform or au.WINDOWS) == au.WINDOWS]
    linux_versions = [v for v in versions if v.platform == au.LINUX]
    return AgentUpdatesOut(
        as_of=now,
        latest_version=windows_versions[0].version if windows_versions else None,
        latest_linux_version=linux_versions[0].version if linux_versions else None,
        versions=[
            AgentVersionOut(
                id=v.id,
                version=v.version,
                platform=(v.platform or au.WINDOWS),  # type: ignore[arg-type]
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
                files_present=au.files_present(au.package_dirs(settings), v),
                rollback_available=au.rollback_valid(v, now),
                rollback_expires_at=v.rollback_expires_at,
                devices_on=on_version.get((v.platform or au.WINDOWS, v.version), 0),
            )
            for v in versions
        ],
        rollouts=[
            AgentRolloutOut(
                id=r.id,
                version=r.version.version,
                platform=(r.version.platform or au.WINDOWS),  # type: ignore[arg-type]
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
                devices_pending=pending_per_rollout.get(r.id, 0),
                devices_failed=sum(1 for s in per_rollout.get(r.id, []) if s in ("failed", "rejected")),
                state=au.rollout_state(  # type: ignore[arg-type]
                    r.paused,
                    matched.get(r.id, 0),
                    len(per_rollout.get(r.id, [])),
                    sum(1 for s in per_rollout.get(r.id, []) if s == "updated"),
                ),
                automatic=r.auto_run_id is not None,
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
        linux_devices=linux_rows,
        linux_installer_version=linux_newest,
        automatic=build_auto(db, settings),
    )


def build_auto(db: DbDep, settings: SettingsDep) -> AutoUpdatesOut:
    now = utcnow()
    cfg, platforms = agent_auto.view(db, settings, now)
    out: list[AutoPlatformOut] = []
    for p in platforms:
        run = None
        if p.run is not None:
            r = p.run
            run = AutoRunOut(
                id=r.id,
                version=r.version,
                stage=r.stage,  # type: ignore[arg-type]
                status=r.status,  # type: ignore[arg-type]
                started_at=r.started_at,
                stage_started_at=r.stage_started_at,
                finished_at=r.finished_at,
                paused_at=r.paused_at,
                paused_by=r.paused_by,
                pause_reason=r.pause_reason,
                why=r.why,
                next_step_at=r.next_step_at,
                stages=[AutoStageOut(**vars(s)) for s in r.stages],
                devices=r.devices,
                updated=r.updated,
                pending=r.pending,
                pilot_summary=r.pilot_summary,
                failed=r.failed,
                accepted_failures=r.accepted_failures,
                needs_look=[AutoNeedsLookOut(**x) for x in r.needs_look],
                history=[
                    AutoHistoryOut(at=at, text=str(h.get("text") or ""))
                    for h in r.history
                    if (at := parse_ts(str(h.get("at") or ""))) is not None
                ],
            )
        out.append(
            AutoPlatformOut(
                platform=p.platform,  # type: ignore[arg-type]
                target_version=p.target_version,
                target_why=p.target_why,
                pilots=p.pilots,
                pilot_source=p.pilot_source,  # type: ignore[arg-type]
                run=run,
            )
        )
    return AutoUpdatesOut(
        as_of=now,
        settings=AutoSettingsOut(**cfg.as_dict(), market_hours_guard=bool(get_setting(db, au.MARKET_HOURS_SETTING))),
        platforms=out,
    )


def _linux_rows(
    db: DbDep,
    settings: SettingsDep,
    branches: dict[int, str],
    status: dict[int, AgentUpdateStatus] | None = None,
    place: Callable[[Device, AgentUpdateStatus | None, str | None], tuple[AgentRollout | None, str, str | None]]
    | None = None,
    holds: Callable[[Device], str | None] | None = None,
) -> tuple[list[LinuxAgentDeviceOut], str | None]:
    """The Linux agent devices (apart from the Windows ones) and the newest Linux installer on the server. With
    `place`, each device also gets its rollout state (Linux agents with the updater check in like Windows PCs)."""
    try:
        newest_file = ai.latest_linux(ai.installer_dirs(settings))
    except OSError:
        newest_file = None
    newest = newest_file.version if newest_file is not None else None
    out: list[LinuxAgentDeviceOut] = []
    for d in au.linux_agent_devices(db):
        s = (status or {}).get(d.id)
        current = au.agent_version_of(d, s.reported_version if s else None)
        newer = None
        if newest and au.parse_version(current) is not None:
            newer = au.compare_versions(newest, current or "") > 0
        row = LinuxAgentDeviceOut(
            device_id=d.id,
            hostname=d.hostname,
            user_name=pc_user_name(d.assigned_user),
            type=d.type,
            branch_name=branches.get(d.room.branch_id) if d.room else None,
            room_name=d.room.name if d.room else None,
            current_version=current,
            newer_installer=newer,
            last_seen_at=d.last_seen_at,
        )
        if place is not None:
            r, state, target = place(d, s, current)
            row.state = state  # type: ignore[assignment]
            row.target_version = target
            row.error = s.error if s and state in ("failed", "rejected") else None
            row.rollout_id = r.id if r else None
            row.last_check_at = s.last_check_at if s else None
            row.last_report_at = s.last_report_at if s else None
            row.hold = holds(d) if holds is not None and state == "pending" else None
        out.append(row)
    return out, newest


class RolloutIn(BaseModel):
    version: str = Field(min_length=5, max_length=32)
    # windows | linux; left out: the version's own platform (Windows when both platforms have this number)
    platform: Platform | None = None
    kind: Literal["update", "rollback"] = "update"
    target: Literal["devices", "branches", "rooms", "all"]
    target_ids: list[int] = Field(default_factory=list, max_length=2000)
    percent: int = Field(default=100, ge=1, le=100)


def _check_target_ids(db: DbDep, target: str, ids: list[int], platform: str = au.WINDOWS) -> list[int]:
    if target == "all":
        return []
    ids = sorted(set(ids))
    if not ids:
        raise ApiError(422, "validation_error", "Pick at least one device, branch or room")
    if target == "devices":
        # Picked devices must run the version's platform: a Linux version goes to Linux devices only, and the other
        # way round.
        found = {d.id for d in au.platform_devices(db, platform) if d.id in ids}
    elif target == "branches":
        found = set(db.scalars(select(Branch.id).where(Branch.id.in_(ids))))
    else:
        found = set(db.scalars(select(Room.id).where(Room.id.in_(ids))))
    if missing := [i for i in ids if i not in found]:
        what = target
        if target == "devices":
            what = (
                "Linux devices with the Orbit agent (a Linux version goes to Linux devices only)"
                if platform == au.LINUX
                else "Windows devices with the Orbit agent (Linux devices take Linux versions)"
            )
        raise ApiError(422, "validation_error", f"Unknown {what}: {missing[:20]}")
    return ids


def _rollout_version(db: DbDep, version: str, platform: str | None) -> AgentVersion:
    """The published version a rollout names: of the given platform, else Windows, else the only one with that
    number (a Linux version on an older dashboard page that sends no platform)."""
    if platform:
        v = au.find_version(db, version, platform)
    else:
        v = au.find_version(db, version, au.WINDOWS) or au.find_version(db, version, au.LINUX)
    if v is None:
        raise not_found("Version")
    return v


def _get_rollout(db: DbDep, rollout_id: int) -> AgentRollout:
    r = db.get(AgentRollout, rollout_id)
    if r is None:
        raise not_found("Rollout")
    return r


def _manual_rollout(db: DbDep, rollout_id: int) -> AgentRollout:
    """A rollout a super admin made. The automatic runs' rollouts change only through Automatic updates (its pause,
    resume and stages), so the run and its rows never disagree."""
    r = _get_rollout(db, rollout_id)
    if r.auto_run_id is not None:
        raise ApiError(
            409,
            "automatic_rollout",
            "This rollout belongs to Automatic updates: pause, resume or move it on there (Agent updates, top of the "
            "page).",
        )
    return r


def _rollout_detail(r: AgentRollout) -> dict[str, object]:
    return {
        "version": r.version.version,
        "platform": r.version.platform or au.WINDOWS,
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
    body: RolloutIn,
    request: Request,
    background: BackgroundTasks,
    db: DbDep,
    settings: SettingsDep,
    admin: SuperAdminStepUpDep,
) -> AgentRolloutOut:
    v = _rollout_version(db, body.version, body.platform)
    if body.kind == "rollback" and not au.rollback_valid(v):
        raise ApiError(
            409,
            "rollback_not_signed",
            f"Version {v.version} has no valid signed rollback. On the host PC run "
            f"Publish-OrbitAgentUpdate.ps1 -RollbackTo {v.version} first.",
        )
    ids = _check_target_ids(db, body.target, body.target_ids, v.platform or au.WINDOWS)
    if (
        body.kind == "rollback"
        and body.target == "devices"
        and (v.platform or au.WINDOWS) == au.WINDOWS
        and au.compare_versions(v.version, au.SERVICE_RENAME_AGENT) < 0
    ):
        # Audit F9: an installer older than the service rename can't upgrade a PC whose agent runs as OrbitMonitor.
        reported = au.reported_versions(db, ids)
        renamed = sorted(
            d.hostname
            for d in au.platform_devices(db, au.WINDOWS)
            if d.id in ids
            and (cur := au.agent_version_of(d, reported.get(d.id))) is not None
            and au.compare_versions(cur, au.SERVICE_RENAME_AGENT) >= 0
        )
        if renamed:
            raise ApiError(
                409,
                "rollback_below_rename",
                f"Version {v.version} is older than {au.SERVICE_RENAME_AGENT}, which renamed the Orbit service "
                f"(OrbitMonitor). A rollback that old would fail on {', '.join(renamed[:5])}"
                f"{' and more' if len(renamed) > 5 else ''}. Roll back to {au.SERVICE_RENAME_AGENT} or newer, or "
                "reinstall those PCs by hand.",
            )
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
    # Request 116: online PCs it covers check now (through MeshCentral), after the answer is sent.
    from .update_now import push_rollout, rollout_targets

    background.add_task(push_rollout, request.app, r.id, rollout_targets(db, r), admin.username)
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
    r = _manual_rollout(db, rollout_id)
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
    r = _manual_rollout(db, rollout_id)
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


# ---------------------------------------------------------------------------------------------- automatic updates
# Turning automatic updates on, and every change that lets code reach PCs sooner or more widely, needs "confirm it's
# you"; turning it off, pausing and switching the market-hours rule on never do. Everything is in the audit log.


class AutoSettingsIn(BaseModel):
    enabled: bool
    pilot_device_ids: list[int] = Field(default_factory=list, max_length=agent_auto.MAX_PILOTS)
    soak_hours: int = Field(ge=agent_auto.SOAK_HOURS[0], le=agent_auto.SOAK_HOURS[1])
    min_successes: int = Field(ge=agent_auto.MIN_SUCCESSES[0], le=agent_auto.MIN_SUCCESSES[1])
    max_failures: int = Field(ge=agent_auto.MAX_FAILURES[0], le=agent_auto.MAX_FAILURES[1])
    market_hours_guard: bool = True


def _auto_error(exc: agent_auto.AutoError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail)


@router.get("/auto", response_model=AutoUpdatesOut)
def auto_page(db: DbDep, settings: SettingsDep, _: SuperAdminDep) -> AutoUpdatesOut:
    return build_auto(db, settings)


@router.put("/auto", response_model=AutoUpdatesOut)
def save_auto(
    body: AutoSettingsIn, request: Request, db: DbDep, settings: SettingsDep, admin: SuperAdminDep
) -> AutoUpdatesOut:
    before = agent_auto.load_config(db)
    guard_before = bool(get_setting(db, au.MARKET_HOURS_SETTING))
    ids = sorted(set(body.pilot_device_ids))
    if ids:
        known = {d.id for d in au.agent_devices(db)} | {d.id for d in au.linux_agent_devices(db)}
        if missing := [i for i in ids if i not in known]:
            raise ApiError(
                422, "validation_error", f"Pilot devices must be devices with the Orbit agent: {missing[:20]}"
            )
    after = agent_auto.AutoConfig(
        enabled=body.enabled,
        pilot_device_ids=tuple(ids),
        soak_hours=body.soak_hours,
        min_successes=body.min_successes,
        max_failures=body.max_failures,
    )
    old = {**before.as_dict(), "market_hours_guard": guard_before}
    new = {**after.as_dict(), "market_hours_guard": body.market_hours_guard}
    changed = {k: {"from": old[k], "to": new[k]} for k in new if old[k] != new[k]}
    if not changed:
        return build_auto(db, settings)
    safer_only = all(
        (k == "enabled" and v["to"] is False) or (k == "market_hours_guard" and v["to"] is True)
        for k, v in changed.items()
    )
    if not safer_only:
        check_step_up(request, admin)
    agent_auto.save_config(db, after, admin)
    if "market_hours_guard" in changed:
        set_setting(db, au.MARKET_HOURS_SETTING, body.market_hours_guard, admin)
    agent_auto.settings_changed(db, settings, before, after, admin)
    audit.record(db, request, admin, "agent_update.auto_settings", None, None, changed)
    return build_auto(db, settings)


@router.post("/auto/{platform}/pause", response_model=AutoUpdatesOut)
def pause_auto(platform: Platform, db: DbDep, settings: SettingsDep, admin: SuperAdminDep) -> AutoUpdatesOut:
    try:
        agent_auto.pause_run(db, platform, admin)
    except agent_auto.AutoError as exc:
        raise _auto_error(exc) from exc
    db.commit()
    return build_auto(db, settings)


@router.post("/auto/{platform}/resume", response_model=AutoUpdatesOut)
def resume_auto(platform: Platform, db: DbDep, settings: SettingsDep, admin: SuperAdminStepUpDep) -> AutoUpdatesOut:
    try:
        agent_auto.resume_run(db, settings, platform, admin)
    except agent_auto.AutoError as exc:
        raise _auto_error(exc) from exc
    db.commit()
    return build_auto(db, settings)


@router.post("/auto/{platform}/advance", response_model=AutoUpdatesOut)
def advance_auto(platform: Platform, db: DbDep, settings: SettingsDep, admin: SuperAdminStepUpDep) -> AutoUpdatesOut:
    """ "Next stage now": the manual override of the soak time and the success count."""
    try:
        agent_auto.advance_run(db, platform, admin)
    except agent_auto.AutoError as exc:
        raise _auto_error(exc) from exc
    db.commit()
    return build_auto(db, settings)


# ---------------------------------------------------------------------------------------------- releases

WRITE_CHUNK = 1024 * 1024  # bytes gathered before each write to disk (in a worker thread)


class ReleaseInstallerOut(BaseModel):
    filename: str
    size_bytes: int
    sha256: str
    built_at: Ts  # the zip's file time
    source: Literal["host", "uploaded"]
    # A release.json signed with a key Orbit trusts names exactly this zip: Orbit Setup accepts it. False: Setup
    # refuses it (an old-style upload without a release); the dashboard's manual download still works.
    signed: bool


class AgentReleaseOut(BaseModel):
    version: str
    source: Literal["host", "uploaded"]  # published over SSH on the host PC, or uploaded here as a release bundle
    published_at: Ts | None  # when the update package was registered
    published_by: str | None
    built_at: Ts | None  # release.json created_at, else the package's build time
    built_by: str | None  # the Windows user on the host PC who built and signed the release
    notes: str
    key_id: str | None
    demo: bool
    update_registered: bool  # a published version that can be rolled out
    update_present: bool  # its package files are on the server
    installer: ReleaseInstallerOut | None
    used_for_new_installs: bool
    devices_on: int
    rollouts: int
    # linux: a Linux agent release (Orbit-Release-Linux-<v>.zip, the installer is Orbit-Agent-Linux-<v>.tar.gz). New
    # Linux devices always get the newest Linux installer ("Use for new installs" is for Windows releases only).
    platform: Platform = "windows"


class AgentReleasesOut(BaseModel):
    as_of: Ts
    installer_version: str | None  # the super admin's choice for new installs; null = always the newest
    installer_in_use: str | None  # what new installs get now
    warning: str | None  # the chosen version's zip is gone (new installs get the newest), or it is not signed
    trusted_key_ids: list[str]
    max_upload_bytes: int
    releases: list[AgentReleaseOut]


class ReleaseUploadOut(BaseModel):
    version: str
    result: Literal["uploaded", "already_uploaded"]
    message: str
    registered: bool  # a new published version (roll it out under Published versions)
    update: Literal["added", "same"]
    installer: Literal["added", "same"]
    key_id: str
    installer_sha256: str
    # Request 142: an upload changes nothing on the PCs by itself. kept_version: new installs (and so automatic
    # updates) were kept on this version, which they got before the upload ("Always use the newest" would otherwise
    # have switched them to the upload at once). can_roll_out: offer "Roll out to all PCs" for this upload.
    kept_version: str | None = None
    new_installs_version: str | None = None
    can_roll_out: bool = False


class RollOutPreviewOut(BaseModel):
    version: str
    pcs: int  # Windows PCs with Orbit that don't run this version yet
    trading_pcs: int  # ... of them trading PCs (they update after the market close)
    pilots: int  # pilot devices the run starts with (0 = it starts at 25 %)
    pilot_source: Literal["picked", "lab", "auto", "none"]
    automatic_on: bool  # automatic updates are on (else Roll out turns them on)
    max_failures: int
    soak_hours: int
    new_installs_version: str | None
    ready: bool
    why_not: str | None


class RollOutOut(BaseModel):
    version: str
    message: str


class ReleasePreflightIn(BaseModel):
    size_bytes: int = Field(ge=0)
    filename: str = Field(default="", max_length=255)


class ReleasePreflightOut(BaseModel):
    ok: bool
    max_bytes: int


class InstallerVersionIn(BaseModel):
    version: str | None = Field(default=None, max_length=32)  # null or "" = always the newest


def _devices_on(db: DbDep, platform: str = au.WINDOWS) -> dict[str, int]:
    reported = au.reported_versions(db)
    counts: dict[str, int] = {}
    for d in au.platform_devices(db, platform):
        current = au.agent_version_of(d, reported.get(d.id))
        if current:
            counts[current] = counts.get(current, 0) + 1
    return counts


def build_releases(db: DbDep, settings: SettingsDep) -> AgentReleasesOut:
    keys = ar.trusted_keys(settings)
    files = ai.list_installers(ai.installer_dirs(settings))
    choice = ai.choose(files, ai.installer_setting(db))
    try:
        linux_files = [ar.linux_release_files(f) for f in ai.list_linux_installers(ai.installer_dirs(settings))]
    except OSError:
        linux_files = []
    all_versions = list(db.scalars(select(AgentVersion)))
    rollouts = {
        (plat or au.WINDOWS, ver): int(n)
        for plat, ver, n in db.execute(
            select(AgentVersion.platform, AgentVersion.version, func.count(AgentRollout.id))
            .join(AgentRollout, AgentRollout.version_id == AgentVersion.id)
            .group_by(AgentVersion.platform, AgentVersion.version)
        ).all()
    }
    dirs = au.package_dirs(settings)
    out: list[AgentReleaseOut] = []
    # Windows releases first (as before), then the Linux agent's own line.
    for platform, plat_files in ((au.WINDOWS, files), (au.LINUX, linux_files)):
        rows = {v.version: v for v in all_versions if (v.platform or au.WINDOWS) == platform}
        by_file = {f.version: f for f in plat_files}
        on_version = _devices_on(db, platform)
        newest_linux = linux_files[0].version if linux_files else None
        for ver in sorted(set(rows) | set(by_file), key=lambda x: au.parse_version(x) or (0, 0, 0), reverse=True):
            v, f = rows.get(ver), by_file.get(ver)
            doc = (ar.release_doc(f) if f is not None else None) or ar.stored_release(settings, ver, platform)
            uploaded = ar.uploaded_package(settings, ver, platform) or (f is not None and f.source == ai.UPLOADED)
            if platform == au.LINUX:
                used = ver == newest_linux  # new Linux devices always get the newest Linux installer
            else:
                used = choice.file is not None and choice.file.version == ver
            out.append(
                AgentReleaseOut(
                    version=ver,
                    platform=platform,  # type: ignore[arg-type]
                    source="uploaded" if uploaded else "host",
                    published_at=v.published_at if v else None,
                    published_by=v.published_by if v else None,
                    built_at=(doc.created_at if doc else None) or (v.built_at if v else None),
                    built_by=doc.created_by if doc and doc.created_by else None,
                    notes=(v.notes if v else "") or (doc.notes if doc else ""),
                    key_id=(v.key_id if v else None) or (doc.key_id if doc else None),
                    demo=bool(v and v.demo),
                    update_registered=v is not None,
                    update_present=v is not None and not v.demo and au.files_present(dirs, v),
                    installer=(
                        ReleaseInstallerOut(
                            filename=f.filename,
                            size_bytes=f.size_bytes,
                            sha256=f.sha256,
                            built_at=f.built_at,
                            source="uploaded" if f.source == ai.UPLOADED else "host",
                            signed=ar.signed_by_trusted(f, keys),
                        )
                        if f is not None
                        else None
                    ),
                    used_for_new_installs=used,
                    devices_on=on_version.get(ver, 0),
                    rollouts=rollouts.get((platform, ver), 0),
                )
            )
    warning = choice.warning
    if warning is None and choice.file is not None and not ar.signed_by_trusted(choice.file, keys):
        warning = (
            f"The installer {choice.file.version} that new installs get has no signed release, so Orbit Setup refuses "
            "it. Upload a release, or choose a signed version. The manual zip download still works."
        )
    return AgentReleasesOut(
        as_of=utcnow(),
        installer_version=choice.setting or None,
        installer_in_use=choice.file.version if choice.file else None,
        warning=warning,
        trusted_key_ids=[k.key_id for k in keys],
        max_upload_bytes=ar.MAX_BUNDLE_BYTES,
        releases=out,
    )


@router.get("/releases", response_model=AgentReleasesOut)
def releases_page(db: DbDep, settings: SettingsDep, _: SuperAdminDep) -> AgentReleasesOut:
    return build_releases(db, settings)


def _too_large() -> ApiError:
    return ApiError(
        413, "too_large", f"The file is too large: a release bundle is at most {ar.MAX_BUNDLE_BYTES // 2**20} MB"
    )


def _no_space() -> ApiError:
    return ApiError(507, "not_enough_space", "Not enough free disk space on the Orbit server for this release")


@router.post("/releases/preflight", response_model=ReleasePreflightOut)
def release_preflight(body: ReleasePreflightIn, settings: SettingsDep, _: SuperAdminStepUpDep) -> ReleasePreflightOut:
    """Asks "confirm it's you" (and checks the size) before the browser sends the big file, so it is sent once."""
    if body.size_bytes == 0:
        raise ApiError(422, "validation_error", "The file is empty")
    if body.size_bytes > ar.MAX_BUNDLE_BYTES:
        raise _too_large()
    if not ar.free_space_ok(settings, body.size_bytes):
        raise _no_space()
    return ReleasePreflightOut(ok=True, max_bytes=ar.MAX_BUNDLE_BYTES)


def _write(f: BinaryIO, data: bytes) -> None:
    f.write(data)


async def receive_bundle(request: Request, settings: SettingsDep, tmp: os.PathLike[str] | str) -> int:
    """Streams a release bundle (application/octet-stream, at most MAX_BUNDLE_BYTES) into the new file `tmp`; returns
    its size. Also used by the Orbit Signer's upload (routers/signing.py). The caller deletes `tmp`."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit():
        if int(declared) > ar.MAX_BUNDLE_BYTES:
            raise _too_large()
        if not ar.free_space_ok(settings, int(declared)):
            raise _no_space()
    size = 0
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        buf = bytearray()
        try:
            async for chunk in request.stream():
                if not chunk:
                    continue
                size += len(chunk)
                if size > ar.MAX_BUNDLE_BYTES:
                    raise _too_large()
                buf += chunk
                if len(buf) >= WRITE_CHUNK:
                    await run_in_threadpool(_write, f, bytes(buf))
                    buf.clear()
        except ClientDisconnect as exc:
            raise ApiError(400, "upload_cancelled", "The upload was cancelled") from exc
        if buf:
            await run_in_threadpool(_write, f, bytes(buf))
    if size == 0:
        raise ApiError(422, "validation_error", "The file is empty")
    return size


def upload_message(result: ar.ImportResult) -> str:
    if result.created:
        return f"Release {result.version} uploaded and checked." + (
            " Roll it out under Published versions (test PCs first)." if result.registered else ""
        )
    return f"Release {result.version} was already uploaded. Nothing changed."


def upload_audit(result: ar.ImportResult, size: int) -> dict[str, object]:
    return {
        "version": result.version,
        "result": "uploaded" if result.created else "already_uploaded",
        "registered": result.registered,
        "update": result.update,
        "installer": result.installer,
        "installer_sha256": result.doc.installer_sha256,
        "manifest_sha256": result.doc.manifest_sha256,
        "key_id": result.key_id,
        "built_by": result.doc.created_by,
        "size_bytes": size,
    }


@router.post("/releases", response_model=ReleaseUploadOut, status_code=201)
async def upload_release(
    request: Request, response: Response, db: DbDep, settings: SettingsDep, admin: SuperAdminStepUpDep
) -> ReleaseUploadOut:
    """A signed release bundle (Orbit-Release-<version>.zip) as application/octet-stream. Nothing is signed here:
    the bundle is checked with the update key(s) the backend trusts, then stored and registered (201), or found
    identical to what is already there (200, "already uploaded")."""
    wait = _limiter(request).hit(f"release-upload:{admin.id}", *ar.UPLOADS_PER_USER)
    if wait:
        raise ApiError(429, "too_many_requests", "Too many release uploads; try later", {"Retry-After": str(wait)})
    root = ar.ensure_dirs(settings)
    tmp = root / f".upload-{secrets.token_hex(12)}.part"
    kept: str | None = None
    try:
        size = await receive_bundle(request, settings, tmp)
        # Request 142: with "Always use the newest", the upload itself would become the version new installs get
        # and the automatic update target the moment its files land. Keep new installs on the version they get now
        # (committed first, so the minute loop never sees the upload as the newest); the admin then chooses.
        kept = keep_new_installs(db, settings, admin)
        try:
            result = await run_in_threadpool(ar.import_release, db, settings, tmp, admin.username)
        except ar.ReleaseError as exc:
            db.rollback()
            if kept:
                undo_keep(db, admin)
            audit.record(
                db,
                request,
                admin,
                "agent_update.release_refused",
                None,
                None,
                {"code": exc.code, "reason": exc.detail[:500], "size_bytes": size},
            )
            raise ApiError(exc.status, exc.code, exc.detail) from exc
    finally:
        tmp.unlink(missing_ok=True)

    created = result.created
    windows = (result.row.platform or au.WINDOWS) == au.WINDOWS
    if kept and not (windows and au.compare_versions(result.version, kept) > 0):
        undo_keep(db, admin)  # a Linux or an older (or the same) release would not have changed new installs
        kept = None
    detail = upload_audit(result, size)
    if kept:
        detail["new_installs_kept"] = kept
    audit.record(db, request, admin, "agent_update.release_upload", "agent_version", result.row.id, detail)
    if not created:
        response.status_code = 200
    in_use = ai.chosen(db, settings).file
    can = False
    if windows:
        pv = agent_auto.rollout_preview(db, settings, result.version)
        can = pv.ready and (in_use is None or in_use.version != result.version)
    message = upload_message(result)
    if kept:
        message = (
            f"Release {result.version} uploaded and checked. Nothing changes on the PCs yet: new installs and "
            f"automatic updates stay on {kept} until you choose Roll out to all PCs."
        )
    return ReleaseUploadOut(
        version=result.version,
        result="uploaded" if created else "already_uploaded",
        message=message,
        registered=result.registered,
        update=result.update,  # type: ignore[arg-type]
        installer=result.installer,  # type: ignore[arg-type]
        key_id=result.key_id,
        installer_sha256=result.doc.installer_sha256,
        kept_version=kept,
        new_installs_version=in_use.version if in_use else None,
        can_roll_out=can,
    )


def keep_new_installs(db: DbDep, settings: SettingsDep, admin: User | None) -> str | None:
    """With "Always use the newest" set, pin new installs to the version they get now (committed at once). Returns that
    version, or None when nothing was pinned (a version is chosen already, or no installer zip exists yet)."""
    if ai.installer_setting(db):
        return None
    try:
        current = ai.latest(ai.installer_dirs(settings))
    except OSError:
        current = None
    if current is None:
        return None
    set_setting(db, ai.INSTALLER_VERSION_KEY, current.version, admin)
    db.commit()
    return current.version


def undo_keep(db: DbDep, admin: User | None) -> None:
    set_setting(db, ai.INSTALLER_VERSION_KEY, "", admin)
    db.commit()


@router.get("/releases/{version}/roll-out", response_model=RollOutPreviewOut)
def roll_out_preview(version: str, db: DbDep, settings: SettingsDep, _: SuperAdminDep) -> RollOutPreviewOut:
    """What "Roll out to all PCs" would do for this Windows release (the confirm dialog's numbers)."""
    if au.parse_version(version) is None:
        raise ApiError(422, "validation_error", "version must look like 1.2.3")
    pv = agent_auto.rollout_preview(db, settings, version)
    return RollOutPreviewOut(**pv.__dict__)


@router.post("/releases/{version}/roll-out", response_model=RollOutOut)
def roll_out_release(
    version: str, request: Request, db: DbDep, settings: SettingsDep, admin: SuperAdminStepUpDep
) -> RollOutOut:
    """ "Roll out to all PCs" after an upload (request 142): new installs get this version and automatic updates
    (turned on when off) take it pilot -> 25 % -> all; trading PCs wait for the market close; the run pauses itself on
    a refused package or too many failures. Super admin + "confirm it's you"; audited."""
    if au.parse_version(version) is None:
        raise ApiError(422, "validation_error", "version must look like 1.2.3")
    before_version = ai.installer_setting(db) or None
    before_auto = agent_auto.load_config(db).enabled
    try:
        pv = agent_auto.roll_out(db, settings, version, admin)
    except agent_auto.AutoError as exc:
        raise _auto_error(exc) from exc
    audit.record(
        db,
        request,
        admin,
        "agent_update.roll_out",
        None,
        None,
        {
            "version": version,
            "new_installs_from": before_version,
            "automatic_turned_on": not before_auto,
            "pcs": pv.pcs,
            "trading_pcs": pv.trading_pcs,
            "pilots": pv.pilots,
        },
    )
    first = f"{pv.pilots} pilot device(s) first" if pv.pilots else "25 % of the PCs first"
    on = "" if before_auto else " Automatic updates were turned on."
    return RollOutOut(
        version=version,
        message=f"{version} is rolling out to {pv.pcs} PC(s): {first}, then the rest.{on}",
    )


@router.post("/installer-version", response_model=AgentReleasesOut)
def set_installer_version(
    body: InstallerVersionIn, request: Request, db: DbDep, settings: SettingsDep, admin: SuperAdminStepUpDep
) -> AgentReleasesOut:
    """Which installer version "Install agent", new 1-hour links and Orbit Setup offer. null / "" = the newest."""
    value = (body.version or "").strip()
    if value:
        if au.parse_version(value) is None:
            raise ApiError(422, "validation_error", "version must look like 1.2.3")
        if ai.by_version(ai.installer_dirs(settings), value) is None:
            raise ApiError(404, "no_installer", f"There is no installer zip {value} on the Orbit server.")
    before = ai.installer_setting(db)
    if before != value:
        set_setting(db, ai.INSTALLER_VERSION_KEY, value, admin)
        audit.record(
            db,
            request,
            admin,
            "agent_update.installer_version",
            None,
            None,
            {"from": before or None, "to": value or None},
        )
    return build_releases(db, settings)
