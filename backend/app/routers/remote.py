"""Phase 2 control API: remote sessions through MeshCentral (req 7, 16), the MeshCentral link status and the remote
settings. See docs/api-contract.md "MeshCentral link and remote sessions"."""

from __future__ import annotations

import re
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from .. import audit
from ..app_settings import set_setting
from ..control import ControlTarget, record_control, require_device_control
from ..deps import DbDep, ScopeDep, SuperAdminDep, SuperAdminStepUpDep, UserDep
from ..errors import ApiError
from ..linux import is_linux
from ..mesh import Consent, MeshApi, MeshError, MeshUnavailableError
from ..mesh.sync import SYNC_STATE
from ..models import Device, RdpSession, User
from ..permissions import has_permission
from ..remote import (
    CONSENT_TYPES,
    MAX_MINUTES,
    MAX_SESSION_ID,
    MIN_MINUTES,
    NO_PROMPT_TEXT,
    NO_PROMPT_TYPES,
    consent_for,
    consent_setting,
    guest_name,
    mesh_link,
    open_session,
    session_detail,
    session_minutes,
    session_picker_ready,
    session_url,
    shadow_host,
    started_by,
)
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
    # The desktop of one signed-in user's Windows session (a Remote Desktop user on a server or shared PC) instead of
    # the console. Desktop alone; the session must be open and not disconnected (app/remote.py).
    session_id: int | None = Field(default=None, ge=0, le=MAX_SESSION_ID)

    @model_validator(mode="after")
    def _check(self) -> RemoteIn:
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("Each of desktop, terminal and files at most once")
        if self.view_only and self.kinds != ["desktop"]:
            raise ValueError("View only applies to the desktop alone")
        if self.session_id is not None and self.kinds != ["desktop"]:
            raise ValueError("A user's session applies to the desktop alone")
        return self


class RemoteTargetOut(BaseModel):
    """The signed-in session a desktop link opens (null = the console)."""

    session_id: int
    username: str
    client_name: str | None
    state: str


class RemoteSessionOut(BaseModel):
    url: str  # the guest link: open it now, never stored by Orbit
    expires_at: Ts  # the link and any session through it end then
    share_id: str | None  # to end it early (DELETE)
    consent: Consent  # what the person at the device sees
    kinds: list[Kind]
    view_only: bool
    minutes: int
    session: RemoteTargetOut | None = None


class ShadowIn(BaseModel):
    session_id: int = Field(ge=0, le=MAX_SESSION_ID)


class ShadowOut(BaseModel):
    """What the dashboard needs to build `mstsc /v:<host> /shadow:<id> [/control] [/noConsentPrompt]`."""

    host: str
    session_id: int
    username: str
    client_name: str | None
    control_allowed: bool  # the user has remote.control (else view only: no /control)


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


def _chosen_session(
    db: Any, request: Request, user: User, d: Device, session_id: int, action: str, detail: dict[str, Any]
) -> RdpSession:
    """The open, connected session `session_id` on this Windows machine; refusals are audited."""
    if is_linux(d):
        record_control(db, request, user, action, d, "refused", "windows_only", detail=detail)
        raise ApiError(409, "windows_only", f"{d.hostname} runs Linux: it has no Windows sessions to choose")
    row = open_session(db, d, session_id)
    if row is None:
        record_control(db, request, user, action, d, "refused", "session_gone", detail=detail)
        raise ApiError(409, "session_gone", "That session has ended. Reload the page for the current sessions.")
    if row.state == "disconnected":
        record_control(db, request, user, action, d, "refused", "session_disconnected", detail=detail)
        raise ApiError(
            409,
            "session_disconnected",
            f"{row.username}'s session is disconnected: it has no screen until they connect again",
        )
    return row


@router.post("/devices/{device_id}/remote", response_model=RemoteSessionOut)
def start_session(
    device_id: int, body: RemoteIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> RemoteSessionOut:
    kinds = sorted(set(body.kinds))
    view_only_desktop = body.view_only and kinds == ["desktop"]
    target = _guard(device_id, view_only_desktop, "remote.session", request, db, user, scope)
    d = target.device
    detail: dict[str, Any] = {"kinds": kinds, "view_only": body.view_only}
    if body.session_id is not None:
        detail["session"] = {"id": body.session_id}
    link = mesh_link(db, d)
    if not link.linked or not d.mesh_node_id:
        record_control(db, request, user, "remote.session", d, "refused", "no_mesh_link", detail=detail)
        raise ApiError(409, "no_mesh_link", link.reason or "This device has no remote-control link")
    if link.online is False:
        record_control(db, request, user, "remote.session", d, "refused", "offline", detail=detail)
        raise ApiError(409, "device_offline", link.reason or "The device is off")
    chosen: RdpSession | None = None
    if body.session_id is not None:
        chosen = _chosen_session(db, request, user, d, body.session_id, "remote.session", detail)
        detail["session"] = session_detail(chosen)
        if not session_picker_ready(_mesh(request), request.app.state.settings.mesh_url):
            record_control(db, request, user, "remote.session", d, "refused", "session_view_unavailable", detail=detail)
            raise ApiError(
                409,
                "session_view_unavailable",
                "MeshCentral can't open one user's session yet: Orbit's add-on for its guest page is missing (it comes "
                "with the next Orbit update). Use Shadow this session or Screenshot meanwhile.",
            )
    # "prompt" becomes "notify" where the PC's user agreed at install (Phase 2b) and on a server's console; a chosen
    # session uses the "Remote Desktop users' sessions" setting, shown to that user in their own session.
    consent = consent_for(db, d, session=chosen is not None)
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
    except MeshError as exc:
        record_control(db, request, user, "remote.session", d, "failed", str(exc)[:200], detail=detail)
        raise ApiError(502, "mesh_error", str(exc)) from exc
    # The link itself is never stored or logged: only who opened what, until when, and the id to end it.
    detail |= {"expires_at": iso(share.expires_at), "share_id": share.share_id}
    record_control(db, request, user, "remote.session", d, "ok", detail=detail)
    return RemoteSessionOut(
        url=session_url(share.url, chosen.session_id) if chosen is not None else share.url,
        expires_at=share.expires_at,
        share_id=share.share_id,
        consent=consent,
        kinds=kinds,  # type: ignore[arg-type]
        view_only=body.view_only,
        minutes=minutes,
        session=(
            RemoteTargetOut(
                session_id=chosen.session_id,
                username=chosen.username,
                client_name=chosen.client_name,
                state=chosen.state,
            )
            if chosen is not None
            else None
        ),
    )


@router.post("/devices/{device_id}/remote/shadow", response_model=ShadowOut)
def shadow_session(
    device_id: int, body: ShadowIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> ShadowOut:
    """The Windows way into one user's Remote Desktop session (mstsc /shadow), for when MeshCentral can't show it.
    Orbit only gives the parts of the command; Windows checks the account and the server's shadowing policy. Same
    rights as the desktop (remote.view: view only), audited as remote.shadow."""
    target = _guard(device_id, True, "remote.shadow", request, db, user, scope)
    d = target.device
    control = has_permission(user, "remote.control")
    detail: dict[str, Any] = {"session": {"id": body.session_id}, "control_allowed": control}
    row = _chosen_session(db, request, user, d, body.session_id, "remote.shadow", detail)
    detail["session"] = session_detail(row)
    host = shadow_host(d)
    record_control(db, request, user, "remote.shadow", d, "ok", detail=detail)
    return ShadowOut(
        host=host,
        session_id=row.session_id,
        username=row.username,
        client_name=row.client_name,
        control_allowed=control,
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
    except MeshError as exc:
        record_control(db, request, user, "remote.session_end", d, "failed", str(exc)[:200], detail=detail)
        raise ApiError(502, "mesh_error", str(exc)) from exc
    record_control(db, request, user, "remote.session_end", d, "ok", detail=detail)
    return Response(status_code=204)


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
        if any((self.consent or {}).get(t) == "prompt" for t in NO_PROMPT_TYPES):
            raise ValueError(NO_PROMPT_TEXT)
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
