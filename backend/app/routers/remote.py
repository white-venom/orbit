"""Phase 2 control API: remote sessions through MeshCentral (req 7, 16), the MeshCentral link status and the remote
settings. See docs/api-contract.md "MeshCentral link and remote sessions"."""

from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from .. import audit
from .. import mesh_repair as mr
from ..agent_updates import agent_version_for
from ..app_settings import set_setting
from ..control import ControlTarget, record_control, require_device_control
from ..deps import DbDep, ScopeDep, SuperAdminDep, SuperAdminStepUpDep, UserDep
from ..errors import ApiError, forbidden
from ..mesh import Consent, MeshApi, MeshError, MeshUnavailableError, MeshUnknownNodeError
from ..mesh.sync import SYNC_STATE
from ..models import AgentUpdateStatus, Device, User
from ..permissions import has_permission
from ..remote import (
    CONSENT_TYPES,
    MAX_MINUTES,
    MIN_MINUTES,
    consent_for,
    consent_setting,
    guest_name,
    mesh_link,
    session_minutes,
    started_by,
)
from ..remote_link import link_state, unknown_node_message
from ..schemas import RemoteLinkOut
from ..scope import Scope
from ..timeutil import Ts, iso
from .files import router as files_router

router = APIRouter(tags=["remote"])
# Remote -> Files: Orbit's own file explorer (routers/files.py) is served with the remote routes.
router.include_router(files_router)

Kind = Literal["desktop", "terminal", "files"]
# MeshCentral's share ids ("publicid"): random base64-like text.
SHARE_ID_RE = re.compile(r"[A-Za-z0-9+/@$=_-]{4,64}")


class RemoteIn(BaseModel):
    kinds: list[Kind] = Field(min_length=1, max_length=3)
    view_only: bool = False

    @model_validator(mode="after")
    def _check(self) -> RemoteIn:
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("Each of desktop, terminal and files at most once")
        if self.view_only and self.kinds != ["desktop"]:
            raise ValueError("View only applies to the desktop alone")
        return self


class RemoteSessionOut(BaseModel):
    url: str  # the guest link: open it now, never stored by Orbit
    expires_at: Ts  # the link and any session through it end then
    share_id: str | None  # to end it early (DELETE)
    consent: Consent  # what the person at the device sees
    kinds: list[Kind]
    view_only: bool
    minutes: int


def _guard(
    device_id: int, view_only_desktop: bool, action: str, request: Request, db: Any, user: User, scope: Scope
) -> ControlTarget:
    """remote.control allows everything; remote.view only a view-only desktop (enforced here, not in the UI).
    Then the shared guard rails: device visible, approved, in the manage scope, step-up."""
    if view_only_desktop and not has_permission(user, "remote.control"):
        permission = "remote.view"
    else:
        permission = "remote.control"
    return require_device_control(permission, action)(device_id, request, db, user, scope)


def _mesh(request: Request) -> MeshApi:
    return request.app.state.mesh  # type: ignore[no-any-return]


@router.post("/devices/{device_id}/remote", response_model=RemoteSessionOut)
def start_session(
    device_id: int, body: RemoteIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> RemoteSessionOut:
    kinds = sorted(set(body.kinds))
    view_only_desktop = body.view_only and kinds == ["desktop"]
    target = _guard(device_id, view_only_desktop, "remote.session", request, db, user, scope)
    d = target.device
    detail: dict[str, Any] = {"kinds": kinds, "view_only": body.view_only}
    link = mesh_link(db, d)
    if not link.linked or not d.mesh_node_id:
        record_control(db, request, user, "remote.session", d, "refused", "no_mesh_link", detail=detail)
        raise ApiError(409, "no_mesh_link", link.reason or "This device has no remote-control link")
    if link.online is False:
        record_control(db, request, user, "remote.session", d, "refused", "offline", detail=detail)
        raise ApiError(409, "device_offline", link.reason or "The device is off")
    consent = consent_for(db, d)  # "prompt" becomes "notify" where the PC's user agreed at install (Phase 2b)
    minutes = session_minutes(db)
    detail |= {"consent": consent, "minutes": minutes}
    try:
        share = _mesh(request).share_link(
            d.mesh_node_id,
            kinds=set(kinds),  # type: ignore[arg-type]
            view_only=body.view_only,
            consent=consent,
            minutes=minutes,
            guest_name=guest_name(user),
        )
    except MeshUnavailableError as exc:
        record_control(db, request, user, "remote.session", d, "failed", str(exc)[:200], detail=detail)
        raise ApiError(503, "mesh_unavailable", str(exc)) from exc
    except MeshUnknownNodeError as exc:
        # "Invalid node id": the device's own reason and fix (app/remote_link.py), never MeshCentral's words.
        record_control(db, request, user, "remote.session", d, "failed", "unknown_node", detail=detail)
        raise ApiError(502, "mesh_error", unknown_node_message(db, d)) from exc
    except MeshError as exc:
        record_control(db, request, user, "remote.session", d, "failed", str(exc)[:200], detail=detail)
        raise ApiError(502, "mesh_error", str(exc)) from exc
    # The link itself is never stored or logged: only who opened what, until when, and the id to end it.
    detail |= {"expires_at": iso(share.expires_at), "share_id": share.share_id}
    record_control(db, request, user, "remote.session", d, "ok", detail=detail)
    return RemoteSessionOut(
        url=share.url,
        expires_at=share.expires_at,
        share_id=share.share_id,
        consent=consent,
        kinds=kinds,  # type: ignore[arg-type]
        view_only=body.view_only,
        minutes=minutes,
    )


@router.delete("/devices/{device_id}/remote/{share_id}", status_code=204)
def end_session(device_id: int, share_id: str, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> Response:
    """Ends a remote session early (MeshCentral removes the link and closes sessions that use it). Staff can end
    only sessions they started; super admins any."""
    if not SHARE_ID_RE.fullmatch(share_id):
        raise ApiError(422, "validation_error", "Not a remote session id")
    view_only = not has_permission(user, "remote.control")
    target = _guard(device_id, view_only, "remote.session_end", request, db, user, scope)
    d = target.device
    detail = {"share_id": share_id}
    if user.role != "super_admin" and not started_by(db, user, d.id, share_id):
        record_control(db, request, user, "remote.session_end", d, "refused", "not_your_session", detail=detail)
        raise ApiError(404, "not_found", "Remote session not found (you can end only sessions you started)")
    if not d.mesh_node_id:
        record_control(db, request, user, "remote.session_end", d, "refused", "no_mesh_link", detail=detail)
        raise ApiError(409, "no_mesh_link", "This device has no remote-control link")
    try:
        _mesh(request).remove_share(d.mesh_node_id, share_id)
    except MeshUnavailableError as exc:
        record_control(db, request, user, "remote.session_end", d, "failed", str(exc)[:200], detail=detail)
        raise ApiError(503, "mesh_unavailable", str(exc)) from exc
    except MeshUnknownNodeError as exc:
        record_control(db, request, user, "remote.session_end", d, "failed", "unknown_node", detail=detail)
        raise ApiError(502, "mesh_error", unknown_node_message(db, d)) from exc
    except MeshError as exc:
        record_control(db, request, user, "remote.session_end", d, "failed", str(exc)[:200], detail=detail)
        raise ApiError(502, "mesh_error", str(exc)) from exc
    record_control(db, request, user, "remote.session_end", d, "ok", detail=detail)
    return Response(status_code=204)


# ---- the remote-control link and its repair (T7) --------------------------------------------------------------------


class RepairIn(BaseModel):
    # "Replace anyway": replace a MeshCentral agent Orbit can't identify (no readable .msh). It may be another remote
    # tool's agent; only when remote_link.can_replace_unknown, and audited as such.
    replace_unknown: bool = False


@router.post("/devices/{device_id}/remote-link/repair", response_model=RemoteLinkOut)
def repair_remote_link(
    device_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep, body: RepairIn | None = None
) -> RemoteLinkOut:
    """Repair remote control: the PC's own Orbit updater reinstalls its MeshCentral agent from a signed agent release
    at its next check-in (app/mesh_repair.py; a Trading PC after the market closes). Needs devices.manage and
    remote.control, "confirm it's you"; audited; at most one open request per device (a new one after 30 minutes) and
    10 per user an hour."""
    action = "remote.repair"
    replace_unknown = bool(body and body.replace_unknown)
    if not has_permission(user, "devices.manage"):
        record_control(
            db, request, user, action, None, "refused", "missing_permission:devices.manage", device_id=device_id
        )
        raise forbidden("Missing permission: devices.manage")
    d = require_device_control("remote.control", action)(device_id, request, db, user, scope).device

    def refuse(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> ApiError:
        record_control(db, request, user, action, d, "refused", code, detail={"replace_unknown": replace_unknown})
        return ApiError(status, code, message, headers)

    wait = request.app.state.agent_limiter.hit(f"mesh-repair:user:{user.id}", *mr.USER_LIMIT)
    if wait:
        raise refuse(429, "too_many_requests", "Too many repair requests; try again later", {"Retry-After": str(wait)})
    link = link_state(db, d)
    if not (link.can_repair or (replace_unknown and link.can_replace_unknown)):
        if not link.broken:
            raise refuse(409, "nothing_to_repair", "Remote control isn't broken on this device: nothing to repair")
        raise refuse(409, "cannot_repair", link.repair_blocker or "This device's remote control can't be repaired")
    left = mr.too_soon(db, d.id)
    if left:
        raise refuse(
            409,
            "repair_pending",
            "A repair is already waiting for this PC (its updater checks in every 15 minutes). "
            f"Ask again in {max(1, left // 60)} min if nothing happens.",
        )
    status = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
    if status is None or status.secret_hash is None or status.last_check_at is None:
        raise refuse(
            409,
            "no_update_channel",
            "This PC's Orbit updater has never checked in, so it can't get the repair. On the PC, look at "
            "C:\\ProgramData\\Orbit\\update.log, or run the Orbit installer again with -ForceMesh.",
        )
    agent = agent_version_for(db, d)
    installer = mr.pick_installer(db, request.app.state.settings, agent)
    if installer is None:
        raise refuse(
            409,
            "no_signed_installer",
            f"No signed agent release as new as this PC's agent ({agent or 'unknown'}) is on the Orbit server: "
            "upload one in Admin > Agent updates first (the repair takes the MeshCentral agent from it).",
        )
    rec = mr.request(db, d, user.username, installer, replace_unknown=replace_unknown)
    detail = {
        "request_id": rec["id"],
        "installer_version": installer.version,
        "state": link.state,
        "replace_unknown": replace_unknown,
    }
    record_control(db, request, user, action, d, "ok", detail=detail, commit=False)
    db.commit()
    return link_state(db, d, with_repair=True)


# ---- MeshCentral link status (super admin) -----------------------------------------------------------------------


class MeshStatusOut(BaseModel):
    configured: bool  # the login token key is set (always true in demo mode)
    reachable: bool  # Orbit logged in to MeshCentral just now
    message: str
    nodes: int  # devices in Orbit's MeshCentral device group(s)
    online: int
    checked_at: Ts | None
    user: str | None  # the MeshCentral account Orbit acts as
    groups: str | None  # the device group(s) Orbit uses
    demo: bool
    last_sync_at: Ts | None  # the last good sync of this server process (device list -> online state)
    last_sync_error: str | None
    devices_linked: int  # approved devices whose Orbit agent reported a MeshCentral node id


@router.get("/mesh/status", response_model=MeshStatusOut)
def mesh_status(request: Request, db: DbDep, _: SuperAdminDep) -> MeshStatusOut:
    st = _mesh(request).status()
    linked = db.scalar(
        select(func.count()).select_from(Device).where(Device.state == "approved", Device.mesh_node_id.is_not(None))
    )
    return MeshStatusOut(
        configured=st.configured,
        reachable=st.reachable,
        message=st.message,
        nodes=st.nodes,
        online=st.online,
        checked_at=st.checked_at,
        user=st.extra.get("user"),
        groups=st.extra.get("groups_found") or st.extra.get("groups"),
        demo=request.app.state.settings.data_source == "demo",
        last_sync_at=SYNC_STATE.last_ok_at,
        last_sync_error=SYNC_STATE.last_error,
        devices_linked=int(linked or 0),
    )


# ---- remote settings (super admin) -------------------------------------------------------------------------------


class RemoteSettingsOut(BaseModel):
    # How the person at the device is told, per device type ("default" = every other type).
    consent: dict[str, Consent]
    session_minutes: int
    min_minutes: int = MIN_MINUTES
    max_minutes: int = MAX_MINUTES


class RemoteSettingsIn(BaseModel):
    consent: dict[str, Consent] | None = None  # only the types to change
    session_minutes: int | None = Field(default=None, ge=MIN_MINUTES, le=MAX_MINUTES)

    @model_validator(mode="after")
    def _check(self) -> RemoteSettingsIn:
        unknown = sorted(set(self.consent or {}) - set(CONSENT_TYPES))
        if unknown:
            raise ValueError(f"Unknown device type: {', '.join(unknown)}")
        return self


def _settings_out(db: Any) -> RemoteSettingsOut:
    return RemoteSettingsOut(consent=consent_setting(db), session_minutes=session_minutes(db))


@router.get("/remote/settings", response_model=RemoteSettingsOut)
def get_remote_settings(db: DbDep, _: SuperAdminDep) -> RemoteSettingsOut:
    return _settings_out(db)


@router.patch("/remote/settings", response_model=RemoteSettingsOut)
def update_remote_settings(
    body: RemoteSettingsIn, request: Request, db: DbDep, user: SuperAdminStepUpDep
) -> RemoteSettingsOut:
    before = _settings_out(db)
    changes: dict[str, Any] = {}
    if body.consent:
        merged = {**before.consent, **body.consent}
        if merged != before.consent:
            set_setting(db, "remote.consent", merged, user)
            changes["consent"] = {
                k: {"from": before.consent[k], "to": v} for k, v in body.consent.items() if before.consent[k] != v
            }
    if body.session_minutes is not None and body.session_minutes != before.session_minutes:
        set_setting(db, "remote.session_minutes", body.session_minutes, user)
        changes["session_minutes"] = {"from": before.session_minutes, "to": body.session_minutes}
    if changes:
        audit.record(db, request, user, "remote.settings", detail=changes, commit=False)
    db.commit()
    return _settings_out(db)
