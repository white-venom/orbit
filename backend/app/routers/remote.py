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
from ..linux import is_linux
from ..mesh import Consent, MeshApi, MeshError, MeshUnavailableError, MeshUnknownNodeError
from ..mesh.sync import SYNC_STATE
from ..models import AgentUpdateStatus, Device, User
from ..permissions import has_permission
from ..providers.base import LiveUser, LiveUsers
from ..remote import (
    CONSENT_TIMEOUT_SECONDS,
    CONSENT_TYPES,
    MAX_MINUTES,
    MAX_SESSION_ID,
    MIN_MINUTES,
    NO_PROMPT_TEXT,
    NO_PROMPT_TYPES,
    TESTED_MESH_VERSIONS,
    Target,
    at_least_notify,
    check_session,
    consent_for,
    consent_setting,
    desktop_stream,
    files_consent,
    files_setting,
    guest_name,
    mesh_link,
    multi_user,
    normalise_consent,
    session_detail,
    session_minutes,
    session_url,
    session_view_status,
    shadow_command,
    shadow_host,
    started_by,
    tagged_guest_name,
    target_label,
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
SESSION_NOTE = "chosen in the browser: MeshCentral doesn't bind a link to a session"


class RemoteIn(BaseModel):
    kinds: list[Kind] = Field(min_length=1, max_length=3)
    view_only: bool = False
    # The desktop of one signed-in user's Windows session (a Remote Desktop user on a server or shared PC) instead of
    # the console: its id and the user the page showed in it. Desktop alone; checked against live data (app/remote.py).
    session_id: int | None = Field(default=None, ge=0, le=MAX_SESSION_ID)
    session_user: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _check(self) -> RemoteIn:
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("Each of desktop, terminal and files at most once")
        if self.view_only and self.kinds != ["desktop"]:
            raise ValueError("View only applies to the desktop alone")
        if self.session_id is not None and self.kinds != ["desktop"]:
            raise ValueError("A user's session applies to the desktop alone")
        if self.session_id is not None and not self.session_user:
            raise ValueError("Say whose session it is (session_user)")
        return self


class RemoteTargetOut(BaseModel):
    """The signed-in session a desktop link asks for (null = the console)."""

    session_id: int
    username: str
    client_name: str | None
    state: str
    station: str | None = None


class RemoteSessionOut(BaseModel):
    url: str  # the guest link: open it now, never stored by Orbit
    expires_at: Ts  # the link and any session through it end then
    share_id: str | None  # to end it early (DELETE)
    consent: Consent  # what the person at the device sees
    kinds: list[Kind]
    view_only: bool
    minutes: int
    session: RemoteTargetOut | None = None  # the session asked for (null = the console)
    joined: str | None = None  # a desktop someone already views here, which this link joins ("pankaj's session (3)")
    multi_user: bool = False  # several people work on this machine: the desktop always tells (at least notify)


class ShadowIn(BaseModel):
    session_id: int = Field(ge=0, le=MAX_SESSION_ID)
    session_user: str = Field(min_length=1, max_length=128)
    control: bool = False  # /control: remote.control only
    no_consent_prompt: bool = False  # /noConsentPrompt: remote.control, and users' sessions set to "No notice"


class ShadowOut(BaseModel):
    """`mstsc /v:<host> /shadow:<id> [/control] [/noConsentPrompt]`, built here, and what this user may add to it."""

    command: str
    host: str
    session_id: int
    username: str
    client_name: str | None
    control: bool
    no_consent_prompt: bool
    control_allowed: bool
    no_prompt_allowed: bool


class SessionViewOut(BaseModel):
    """Can the desktop ask for one user's session (Remote -> Screen)? Else the reason, and the console only."""

    ready: bool
    version: str | None  # MeshCentral's, when read
    tested_versions: list[str]
    reason: str | None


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


def _live(request: Request, d: Device) -> LiveUsers | None:
    """The machine's signed-in users now (orbit.users), None without fresh data."""
    return request.app.state.provider.users([d]).get(d.id)  # type: ignore[no-any-return]


def _noun(d: Device) -> str:
    return "server" if d.type in ("server", "rdp_server") else "PC"


def _chosen_session(
    db: Any,
    request: Request,
    user: User,
    d: Device,
    lu: LiveUsers | None,
    session_id: int,
    session_user: str,
    action: str,
    detail: dict[str, Any],
) -> LiveUser:
    """The session `session_id` of `session_user`, connected, in live data at most 2 minutes old; refusals audited."""
    if is_linux(d):
        record_control(db, request, user, action, d, "refused", "windows_only", detail=detail)
        raise ApiError(409, "windows_only", f"{d.hostname} runs Linux: it has no Windows sessions to choose")
    found, code, message = check_session(lu, session_id, session_user, _noun(d))
    if found is None:
        record_control(db, request, user, action, d, "refused", code, detail=detail)
        raise ApiError(409, code or "session_changed", message or "The session list has changed")
    return found


def _mesh_failed(db: Any, request: Request, user: User, d: Device, exc: MeshError, detail: dict[str, Any]) -> ApiError:
    if isinstance(exc, MeshUnknownNodeError):
        # "Invalid node id": the device's own reason and fix (app/remote_link.py), never MeshCentral's words.
        record_control(db, request, user, "remote.session", d, "failed", "unknown_node", detail=detail)
        return ApiError(502, "mesh_error", unknown_node_message(db, d))
    record_control(db, request, user, "remote.session", d, "failed", str(exc)[:200], detail=detail)
    if isinstance(exc, MeshUnavailableError):
        return ApiError(503, "mesh_unavailable", str(exc))
    return ApiError(502, "mesh_error", str(exc))


@router.post("/devices/{device_id}/remote", response_model=RemoteSessionOut)
def start_session(
    device_id: int, body: RemoteIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> RemoteSessionOut:
    kinds = sorted(set(body.kinds))
    view_only_desktop = body.view_only and kinds == ["desktop"]
    target = _guard(device_id, view_only_desktop, "remote.session", request, db, user, scope)
    d = target.device
    normalise_consent(db, request)
    detail: dict[str, Any] = {"kinds": kinds, "view_only": body.view_only}
    if body.session_id is not None:
        detail["session_requested"] = {"id": body.session_id, "user": body.session_user}
    link = mesh_link(db, d)
    if not link.linked or not d.mesh_node_id:
        record_control(db, request, user, "remote.session", d, "refused", "no_mesh_link", detail=detail)
        raise ApiError(409, "no_mesh_link", link.reason or "This device has no remote-control link")
    if link.online is False:
        record_control(db, request, user, "remote.session", d, "refused", "offline", detail=detail)
        raise ApiError(409, "device_offline", link.reason or "The device is off")
    noun = _noun(d)
    lu = _live(request, d) if "desktop" in kinds else None
    # Several people work on this machine (RDP server, shared PC, or Remote Desktop users signed in now).
    multi = "desktop" in kinds and multi_user(d, lu)
    chosen: LiveUser | None = None
    if body.session_id is not None:
        chosen = _chosen_session(
            db, request, user, d, lu, body.session_id, body.session_user or "", "remote.session", detail
        )
        detail["session_requested"] = session_detail(chosen)
        view = session_view_status(_mesh(request), request.app.state.settings.mesh_url)
        if not view.ready:
            detail["meshcentral_version"] = view.version
            record_control(db, request, user, "remote.session", d, "refused", "session_view_unavailable", detail=detail)
            raise ApiError(
                409,
                "session_view_unavailable",
                f"{view.reason}. Use Shadow this session or Screenshot meanwhile.",
            )
    wanted: Target = chosen.session_id if chosen is not None else "console"
    joined: str | None = None
    if multi:
        detail["session_note"] = SESSION_NOTE
        if chosen is None:
            detail["session_requested"] = "console"
        # MeshCentral keeps one desktop stream per device: a new link joins whatever screen it shows.
        try:
            stream = desktop_stream(_mesh(request), d.mesh_node_id)
        except MeshError as exc:
            raise _mesh_failed(db, request, user, d, exc, detail) from exc
        if stream is not None:
            label = target_label(stream.target, lu)
            detail["running_desktop"] = {
                "shows": stream.target if stream.target is not None else "unknown",
                "viewers": stream.viewers,
            }
            if stream.target != wanted:
                record_control(db, request, user, "remote.session", d, "refused", "desktop_in_use", detail=detail)
                way_out = (
                    f"Pick {label}, or try again when they have closed it."
                    if stream.target is not None
                    else "Try again when they have closed it."
                )
                raise ApiError(
                    409,
                    "desktop_in_use",
                    f"Someone is already viewing {label} on this {noun}: a new desktop link would join that screen. "
                    f"{way_out}",
                )
            joined = label
            detail["joins"] = label
    # "prompt" becomes "notify" where the PC's user agreed at install (Phase 2b) and on a server's console; a chosen
    # session uses the "Remote Desktop users' sessions" setting. On a multi-user machine the desktop always tells
    # (at least "notify"): MeshCentral doesn't bind a link to a session, so a user can never be watched silently.
    consent = consent_for(db, d, session=chosen is not None)
    if multi and at_least_notify(consent) != consent:
        consent = at_least_notify(consent)
        detail["consent_raised"] = "multi-user machine: a desktop link always tells"
    if "files" in kinds:
        # Request 99: a link with Files follows Settings -> Remote "File access" too (one consent per MeshCentral link).
        consent, rule = files_consent(db, d, user, consent)
        detail |= rule
    minutes = session_minutes(db)
    detail |= {"consent": consent, "minutes": minutes}
    try:
        share = _mesh(request).share_link(
            d.mesh_node_id,
            kinds=set(kinds),  # type: ignore[arg-type]
            view_only=body.view_only,
            consent=consent,
            minutes=minutes,
            # What the link asks for, in the name the person sees and the agent reports back (desktop_stream).
            guest_name=tagged_guest_name(user, wanted) if multi else guest_name(user),
        )
    except MeshError as exc:
        raise _mesh_failed(db, request, user, d, exc, detail) from exc
    # The link itself is never stored or logged: only who opened what, until when, and the id to end it.
    detail |= {"expires_at": iso(share.expires_at), "share_id": share.share_id}
    record_control(db, request, user, "remote.session", d, "ok", detail=detail)
    return RemoteSessionOut(
        # What the link asks for, for Orbit's add-on (it checks it again when the desktop opens): multi-user only.
        url=session_url(share.url, wanted) if multi else share.url,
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
                station=chosen.station,
            )
            if chosen is not None
            else None
        ),
        joined=joined,
        multi_user=multi,
    )


@router.post("/devices/{device_id}/remote/shadow", response_model=ShadowOut)
def shadow_session(
    device_id: int, body: ShadowIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> ShadowOut:
    """The Windows way into one user's Remote Desktop session (mstsc /shadow), for when MeshCentral can't show it.
    Orbit builds the command; Windows checks the account and the server's shadowing policy. /control needs
    remote.control; /noConsentPrompt needs remote.control and the users' sessions setting on "No notice" (Windows
    shadowing has no notice-only mode: without the prompt the user is told nothing). Audited as remote.shadow with the
    flags handed out."""
    target = _guard(device_id, True, "remote.shadow", request, db, user, scope)
    d = target.device
    full = has_permission(user, "remote.control")
    no_prompt_allowed = full and consent_setting(db)["rdp_session"] == "none"
    detail: dict[str, Any] = {
        "session_requested": {"id": body.session_id, "user": body.session_user},
        "control": body.control,
        "no_consent_prompt": body.no_consent_prompt,
    }
    if (body.control or body.no_consent_prompt) and not full:
        record_control(
            db, request, user, "remote.shadow", d, "refused", "missing_permission:remote.control", detail=detail
        )
        raise forbidden("Missing permission: remote.control")
    if body.no_consent_prompt and not no_prompt_allowed:
        record_control(db, request, user, "remote.shadow", d, "refused", "consent_not_none", detail=detail)
        raise ApiError(
            403,
            "consent_not_none",
            "Orbit hands out /noConsentPrompt only when Remote Desktop users' sessions are set to No notice: Windows "
            "shadowing has no notice-only mode, so the user would be told nothing",
        )
    found = _chosen_session(
        db, request, user, d, _live(request, d), body.session_id, body.session_user, "remote.shadow", detail
    )
    detail["session_requested"] = session_detail(found)
    host = shadow_host(d)
    command = shadow_command(host, found.session_id, control=body.control, no_prompt=body.no_consent_prompt)
    record_control(db, request, user, "remote.shadow", d, "ok", detail=detail)
    return ShadowOut(
        command=command,
        host=host,
        session_id=found.session_id,
        username=found.username,
        client_name=found.client_name,
        control=body.control,
        no_consent_prompt=body.no_consent_prompt,
        control_allowed=full,
        no_prompt_allowed=no_prompt_allowed,
    )


@router.get("/remote/session-view", response_model=SessionViewOut)
def get_session_view(request: Request, user: UserDep) -> SessionViewOut:
    """For the Remote menu: may the desktop ask for one user's session here (tested MeshCentral version and Orbit's
    add-on present)? Anyone with a remote right."""
    if not (has_permission(user, "remote.control") or has_permission(user, "remote.view")):
        raise forbidden("Missing permission: remote.view")
    view = session_view_status(_mesh(request), request.app.state.settings.mesh_url)
    return SessionViewOut(
        ready=view.ready, version=view.version, tested_versions=list(TESTED_MESH_VERSIONS), reason=view.reason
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


class FilesAccess(BaseModel):
    """File access with permission (request 99): who must ask the person at the PC before its files open, and how."""

    ask: Literal["nobody", "staff", "everyone"]
    mode: Literal["prompt", "notify"]  # prompt: Allow / Deny (denied after the timeout); notify: a notice and the bar
    copy_notice: bool  # a message on the PC when IT copies a file off it (PCs and RDP-connected PCs)


class FilesAccessIn(BaseModel):
    ask: Literal["nobody", "staff", "everyone"] | None = None
    mode: Literal["prompt", "notify"] | None = None
    copy_notice: bool | None = None


class RemoteSettingsOut(BaseModel):
    # How the person at the device is told, per device type ("default" = every other type).
    consent: dict[str, Consent]
    session_minutes: int
    min_minutes: int = MIN_MINUTES
    max_minutes: int = MAX_MINUTES
    files: FilesAccess
    consent_timeout_seconds: int = CONSENT_TIMEOUT_SECONDS  # an Allow prompt nobody answers is denied then


class RemoteSettingsIn(BaseModel):
    consent: dict[str, Consent] | None = None  # only the types to change
    session_minutes: int | None = Field(default=None, ge=MIN_MINUTES, le=MAX_MINUTES)
    files: FilesAccessIn | None = None  # only the fields to change

    @model_validator(mode="after")
    def _check(self) -> RemoteSettingsIn:
        unknown = sorted(set(self.consent or {}) - set(CONSENT_TYPES))
        if unknown:
            raise ValueError(f"Unknown device type: {', '.join(unknown)}")
        if any((self.consent or {}).get(t) == "prompt" for t in NO_PROMPT_TYPES):
            raise ValueError(NO_PROMPT_TEXT)
        return self


def _settings_out(db: Any) -> RemoteSettingsOut:
    return RemoteSettingsOut(
        consent=consent_setting(db), session_minutes=session_minutes(db), files=FilesAccess(**files_setting(db))
    )


@router.get("/remote/settings", response_model=RemoteSettingsOut)
def get_remote_settings(request: Request, db: DbDep, _: SuperAdminDep) -> RemoteSettingsOut:
    normalise_consent(db, request)  # once: a saved "Ask first" for servers becomes "notify", audited
    return _settings_out(db)


@router.patch("/remote/settings", response_model=RemoteSettingsOut)
def update_remote_settings(
    body: RemoteSettingsIn, request: Request, db: DbDep, user: SuperAdminStepUpDep
) -> RemoteSettingsOut:
    normalise_consent(db, request)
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
    if body.files is not None:
        old = before.files.model_dump()
        new = {**old, **body.files.model_dump(exclude_none=True)}
        if new != old:
            set_setting(db, "remote.files", new, user)
            changes["files"] = {k: {"from": old[k], "to": v} for k, v in new.items() if old[k] != v}
    if changes:
        audit.record(db, request, user, "remote.settings", detail=changes, commit=False)
    db.commit()
    return _settings_out(db)
