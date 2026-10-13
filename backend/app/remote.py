"""Remote access (req 7, 16): guest links to one device through MeshCentral (desktop, terminal, files), with the
consent mode per device type (app_settings "remote.consent"), and the device page's MeshCentral link status.

A remote session is a MeshCentral guest link ("device sharing") for that one device, made by Orbit's MeshCentral
account and valid remote.session_minutes: staff never get a MeshCentral account. MeshCentral ends the session when
the link expires or is removed ("End now"). The link is returned only to the person who asked; Orbit neither stores
nor logs it (the audit entry has the share id, never the link).

View only: MeshCentral 1.2.6 enforces it on the server only when its desktop multiplexer is on (settings
desktopMultiplex, infra/meshcentral/config.json); without it only the guest page hides the input.

One user's session (servers and shared PCs with Remote Desktop users): MeshCentral's desktop shows the console unless
the viewer asks for a Windows session id ("tsid"). MeshCentral's agent supports that (agents/meshcore.js: the "options"
control message before the desktop starts; its consent prompt, notice and bar then show in that session), but its guest
page has no session list. So Orbit adds tsid=<id> to the link and Orbit's add-on for that page
(infra/meshcentral/web/public/scripts/custom.js) passes it on. A session is offered only while Orbit sees it open and
not disconnected (a disconnected session has no screen), and only when MeshCentral serves the add-on
(session_picker_ready). With the desktop multiplexer, MeshCentral keeps one desktop stream per device: whoever opens
the desktop first picks the session, later viewers join that stream until everyone has left.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .agent_updates import agent_version_for, parse_version
from .app_settings import DEFAULTS, get_setting
from .linux import is_linux
from .mesh import Consent, FakeMesh, MeshApi
from .models import AuditLog, Device, MeshNode, RdpSession, User
from .schemas import MeshLinkOut

CONSENT_VALUES: tuple[Consent, ...] = ("none", "notify", "prompt")
# Device types with their own consent setting; everything else uses "default". "rdp_session" is not a device type:
# it is the desktop of one signed-in user's session on a server or shared PC (that user sees the notice / prompt).
CONSENT_TYPES = ("pc", "rdp_client", "shared_pc", "server", "rdp_server", "rdp_session", "default")
# Nobody sits at a server's console: an Allow prompt there would wait until it times out, so these never prompt
# ("prompt" stored before acts as "notify"; the settings refuse it).
NO_PROMPT_TYPES = ("server", "rdp_server")
NO_PROMPT_TEXT = (
    "Servers and RDP servers can't use Ask first: nobody sits at their console, so the session would wait until the "
    "prompt times out"
)
# The marker in Orbit's add-on for MeshCentral's guest page (infra/meshcentral/web/public/scripts/custom.js).
SESSION_PICKER_MARK = "orbit-session-picker"
SESSION_PICKER_PATH = "/scripts/custom.js"
MAX_SESSION_ID = 65535
MIN_MINUTES, MAX_MINUTES = 5, 480
# The first Orbit agent that reports its MeshCentral node id (orbit.inventory mesh_node_id).
MESH_ID_AGENT = (0, 2, 1)
# Devices remote control never applies to (no Orbit agent: Windows or Linux).
NO_REMOTE_TYPES = ("switch", "printer", "firewall", "other", "unknown")


def consent_setting(db: Session) -> dict[str, Consent]:
    """The consent mode per device type, with every key present (unknown or broken values fall back to defaults)."""
    default: dict[str, Any] = DEFAULTS["remote.consent"]
    stored = get_setting(db, "remote.consent")
    stored = stored if isinstance(stored, dict) else {}
    out: dict[str, Consent] = {}
    for key in CONSENT_TYPES:
        value = stored.get(key, default.get(key, "notify"))
        value = value if value in CONSENT_VALUES else default.get(key, "notify")
        out[key] = "notify" if value == "prompt" and key in NO_PROMPT_TYPES else value
    return out


def consent_for(db: Session, device: Device | str, *, session: bool = False) -> Consent:
    """The consent mode for a remote session to this device (or device type). A device whose user agreed to remote
    help once, at install (Orbit Setup, Device.consent_at), never gets "prompt": it gets "notify" (the notice and the
    bar stay; nobody has to click Allow). `session`: the desktop of one signed-in user's session (rdp_session); the
    agreement at install was the PC's own user's, not every Remote Desktop user's, so it doesn't count there."""
    modes = consent_setting(db)
    if session:
        return modes["rdp_session"]
    device_type = device if isinstance(device, str) else device.type
    mode = modes.get(device_type, modes["default"])
    if mode == "prompt" and not isinstance(device, str) and device.consent_at is not None:
        return "notify"
    return mode


def session_minutes(db: Session) -> int:
    value = get_setting(db, "remote.session_minutes")
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        minutes = int(DEFAULTS["remote.session_minutes"])
    return max(MIN_MINUTES, min(MAX_MINUTES, minutes))


def guest_name(user: User) -> str:
    """The name the person at the PC sees in MeshCentral's notice and bar."""
    who = (user.full_name or "").strip() or user.username
    return f"Orbit: {who}"[:128]


def _noun(d: Device) -> str:
    return "server" if d.type in ("server", "rdp_server") else "PC"


def mesh_link(db: Session, d: Device) -> MeshLinkOut:
    """Can a remote session to this device start now, and if not, why (device page, remote button)."""
    noun = _noun(d)
    if not d.mesh_node_id:
        if d.type in NO_REMOTE_TYPES:
            reason = "Remote control works only for PCs and servers with the Orbit agent (Windows or Linux)"
        elif d.discovered_by != "agent":
            reason = f"No Orbit agent on this {noun}: remote control needs the Orbit agent (with MeshCentral)"
        else:
            version = parse_version(agent_version_for(db, d))
            # The Linux agent reports its MeshCentral id from its first version (app/linux.py).
            if not is_linux(d) and (version is None or version < MESH_ID_AGENT):
                reason = f"This {noun}'s Orbit agent is older than 0.2.1: update it to link remote control"
            else:
                reason = (
                    f"The Orbit agent hasn't reported a MeshCentral id yet: is the MeshCentral agent installed on "
                    f"this {noun}?"
                )
        return MeshLinkOut(linked=False, node_seen=False, online=None, reason=reason)
    node = db.scalar(select(MeshNode).where(MeshNode.node_id == d.mesh_node_id))
    if node is None:
        return MeshLinkOut(linked=True, node_seen=False, online=None, reason=f"MeshCentral hasn't seen this {noun} yet")
    if not node.online:
        return MeshLinkOut(
            linked=True,
            node_seen=True,
            online=False,
            reason=f"The {noun} is off, or its MeshCentral agent isn't connected",
        )
    return MeshLinkOut(linked=True, node_seen=True, online=True, reason=None)


def started_by(db: Session, user: User, device_id: int, share_id: str) -> bool:
    """True when this user started the remote session `share_id` on this device (from the audit log, which is the
    only place Orbit keeps session ids)."""
    rows = db.scalars(
        select(AuditLog)
        .where(
            AuditLog.action == "remote.session",
            AuditLog.target_type == "device",
            AuditLog.target_id == device_id,
            AuditLog.user_id == user.id,
        )
        .order_by(AuditLog.id.desc())
        .limit(200)
    )
    return any((r.detail or {}).get("share_id") == share_id and (r.detail or {}).get("result") == "ok" for r in rows)


# ---- one user's session on a server or shared PC ------------------------------------------------------------------


def open_session(db: Session, d: Device, session_id: int) -> RdpSession | None:
    """The signed-in session `session_id` on this machine as Orbit last saw it (open RdpSession row), else None.
    Rack RDP servers and shared PCs record every session (the console user's too); other hosts their remote ones."""
    return db.scalar(
        select(RdpSession)
        .where(RdpSession.server_id == d.id, RdpSession.session_id == session_id, RdpSession.ended_at.is_(None))
        .order_by(RdpSession.logon_at.desc())
        .limit(1)
    )


def session_detail(row: RdpSession) -> dict[str, Any]:
    """What the audit log keeps about the chosen session."""
    return {"id": row.session_id, "user": row.username, "client": row.client_name, "state": row.state}


def session_url(url: str, session_id: int) -> str:
    """The guest link that opens this Windows session (read by Orbit's add-on for MeshCentral's guest page). The
    link's own query is left as MeshCentral wrote it."""
    base, _, fragment = url.partition("#")
    joined = f"{base}{'&' if '?' in base else '?'}tsid={int(session_id)}"
    return f"{joined}#{fragment}" if fragment else joined


def shadow_host(d: Device) -> str:
    """The address `mstsc /v:` uses for this machine (as "Open RDP" does): its RDP address, else its IP, else its
    name. One line only, so nothing else can ride along into the command."""
    for value in (d.rdp_address, d.primary_ip, d.hostname):
        text = (value or "").split("\n")[0].split("\r")[0].strip()
        if text:
            return text
    return ""


_PICKER_LOCK = threading.Lock()
_PICKER_CACHE: dict[str, tuple[float, bool]] = {}
PICKER_OK_SECONDS = 600.0  # MeshCentral serves the add-on: check again after 10 minutes
PICKER_MISSING_SECONDS = 30.0  # not yet: check again soon (e.g. right after a deploy)


def session_picker_ready(mesh: MeshApi, mesh_url: str) -> bool:
    """True when MeshCentral serves Orbit's add-on for its guest page, so a link can open a chosen session. The fake
    MeshCentral (demo mode, tests) always can. A short cached HTTP check of MeshCentral inside the Docker network."""
    if isinstance(mesh, FakeMesh):
        return True
    base = (mesh_url or "").rstrip("/")
    if not base:
        return False
    now = time.monotonic()
    with _PICKER_LOCK:
        cached = _PICKER_CACHE.get(base)
        if cached is not None and now - cached[0] < (PICKER_OK_SECONDS if cached[1] else PICKER_MISSING_SECONDS):
            return cached[1]
    try:
        r = httpx.get(base + SESSION_PICKER_PATH, timeout=3.0, follow_redirects=False)
        ready = r.status_code == 200 and SESSION_PICKER_MARK in r.text
    except httpx.HTTPError:
        ready = False
    with _PICKER_LOCK:
        _PICKER_CACHE[base] = (now, ready)
    return ready
