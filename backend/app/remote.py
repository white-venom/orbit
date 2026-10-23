"""Remote access (req 7, 16): guest links to one device through MeshCentral (desktop, terminal, files), with the
consent mode per device type (app_settings "remote.consent"), and the device page's MeshCentral link status.

A remote session is a MeshCentral guest link ("device sharing") for that one device, made by Orbit's MeshCentral
account and valid remote.session_minutes: staff never get a MeshCentral account. MeshCentral ends the session when
the link expires or is removed ("End now"). The link is returned only to the person who asked; Orbit neither stores
nor logs it (the audit entry has the share id, never the link).

View only: MeshCentral (1.2.6, 1.3.0) enforces it on the server only when its desktop multiplexer is on (settings
desktopMultiplex, infra/meshcentral/config.json); without it only the guest page hides the input.

One user's session (servers and shared PCs with Remote Desktop users): MeshCentral's desktop shows the console unless
the viewer asks for a Windows session id ("tsid"). MeshCentral's agent supports that (agents/meshcore.js: the "options"
control message before the desktop starts; its consent prompt, notice and bar then show in that session), but its guest
page has no session list. So Orbit adds tsid=<id> to the link and Orbit's add-on for that page
(infra/meshcentral/web/public/scripts/custom.js) passes it on. MeshCentral does NOT bind a link to a session: the
viewer's browser picks it (an edited link can ask for another one). So Orbit:
- gives every desktop link to a multi-user machine at least "notify" (a user can never be watched silently), and audits
  the session as requested in the browser, not as proven;
- checks the session against the latest live user list (same id and user, connected, data at most 2 minutes old);
- offers a session only when MeshCentral runs the tested version and serves the add-on (session_view_status).
Desktop multiplexer (settings.desktopMultiplex, needed for server-side view only): MeshCentral keeps ONE desktop stream
per device (meshdesktopmultiplex.js: one per node id, the first viewer's options and consent; and the agent itself runs
one desktop per device), so a later viewer joins whatever screen the first one opened. Orbit tags each desktop link's
guest name with what it asked for ("(session 3)" / "(console)"); the agent reports the viewers of a running stream
(node sessions.kvm), so desktop_stream() can tell which screen a new link would join, and the router refuses a link
that would land on another one.
"""

from __future__ import annotations

import base64
import binascii
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit
from .agent_updates import agent_version_for, parse_version
from .app_settings import DEFAULTS, get_setting, set_setting
from .linux import is_linux
from .mesh import Consent, FakeMesh, MeshApi
from .models import AuditLog, Device, MeshNode, User
from .providers.base import LiveUser, LiveUsers
from .schemas import MeshLinkOut
from .timeutil import as_utc, utcnow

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
# MeshCentral's version (infra/meshcentral/config.json redirects: orbit-version = ~showversion).
MESH_VERSION_PATH = "/orbit-version"
# MeshCentral versions the add-on was checked against (its guest page's connectDesktop(e, contype, tsid, consent)).
# 1.3.0 serves the same guest page, scripts, websocket API and database code as 1.2.6 (only the agent binaries moved
# to download-on-first-start, docs/setup/meshcentral-upgrade-1.3.0.md); 1.2.6 stays listed for the way back.
TESTED_MESH_VERSIONS = ("1.2.6", "1.3.0")
MAX_SESSION_ID = 65535
# A chosen session must be in live data at most this old (orbit.users comes every minute).
LIVE_SESSION_MAX_AGE = timedelta(minutes=2)
# Machines several people may use at once: every desktop link gets at least "notify" there. Every Windows server takes
# Remote Desktop sessions (one may start while a link is open), and a notice on an unattended console does no harm.
MULTI_USER_TYPES = ("rdp_server", "shared_pc", "server")
CONSENT_RANK: dict[str, int] = {"none": 0, "notify": 1, "prompt": 2}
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


def normalise_consent(db: Session, request: Request) -> dict[str, Any]:
    """Once: an "Ask first" saved for servers or RDP servers before they lost it is rewritten as "Notice and bar", with
    one audit entry (remote.settings, user "Orbit"), so the change an admin made is not undone without a record.
    consent_setting() already reads it as "notify" meanwhile. Returns what changed ({} = nothing)."""
    stored = get_setting(db, "remote.consent")
    if not isinstance(stored, dict):
        return {}
    changes = {t: {"from": "prompt", "to": "notify"} for t in NO_PROMPT_TYPES if stored.get(t) == "prompt"}
    if not changes:
        return {}
    set_setting(db, "remote.consent", {**stored, **{t: "notify" for t in changes}}, None)
    audit.record(
        db,
        request,
        None,
        "remote.settings",
        detail={"consent": changes, "automatic": NO_PROMPT_TEXT},
        username="Orbit",
        commit=True,
    )
    return changes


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


FILES_ASK = ("nobody", "staff", "everyone")
FILES_MODES: tuple[Consent, ...] = ("prompt", "notify")
# MeshCentral's consentMessages.consentTimeout (infra/meshcentral/config.json): an Allow prompt nobody answers is
# denied after this long. The file explorer waits a little longer (app/mesh/files.py CONSENT_TIMEOUT).
CONSENT_TIMEOUT_SECONDS = 60
# Copy notices (msg.exe) only where one person sits at the PC: on a server or shared PC every signed-in Remote Desktop
# user would get the box. There the notice and the bar of the file session itself tell.
COPY_NOTICE_TYPES = ("pc", "rdp_client")


def files_setting(db: Session) -> dict[str, Any]:
    """Settings -> Remote "File access" with every key present (broken values fall back to the defaults)."""
    default: dict[str, Any] = DEFAULTS["remote.files"]
    stored = get_setting(db, "remote.files")
    stored = stored if isinstance(stored, dict) else {}
    ask = stored.get("ask", default["ask"])
    mode = stored.get("mode", default["mode"])
    return {
        "ask": ask if ask in FILES_ASK else default["ask"],
        "mode": mode if mode in FILES_MODES else default["mode"],
        "copy_notice": bool(stored.get("copy_notice", default["copy_notice"])),
    }


def must_ask_for_files(setting: dict[str, Any], user: User) -> bool:
    """True when this user has to ask the person at the PC before opening its files ("staff": everyone but the super
    admins; "everyone": super admins too)."""
    if setting["ask"] == "everyone":
        return True
    return setting["ask"] == "staff" and user.role != "super_admin"


def files_consent(db: Session, d: Device, user: User, base: Consent) -> tuple[Consent, dict[str, Any]]:
    """The consent for a session that opens the device's files (Orbit's file explorer, or a MeshCentral link with
    Files): `base` (the device type's mode, as for any session) raised to the File access rule when this user must ask.
    Never lowered. "Ask" is a real Allow / Deny prompt even on a PC whose user agreed to remote help at install: that
    agreement was for help, the switch asks for files. Servers and RDP servers get only the notice (nobody sits at
    their console). Returns (consent, audit detail)."""
    setting = files_setting(db)
    detail: dict[str, Any] = {"files_rule": {"ask": setting["ask"], "mode": setting["mode"]}}
    if not must_ask_for_files(setting, user):
        detail["files_rule"]["applies"] = False
        return base, detail
    wanted: Consent = setting["mode"]
    if wanted == "prompt" and d.type in NO_PROMPT_TYPES:
        wanted = "notify"
        detail["files_rule"]["server_notice_only"] = True
    consent = wanted if CONSENT_RANK[wanted] > CONSENT_RANK[base] else base
    detail["files_rule"]["applies"] = True
    if consent != base:
        detail["consent_raised_from"] = base
    return consent, detail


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


# O78 (request 142): right after Orbit starts (a deploy), every PC showed "MeshCentral agent isn't connected" for a
# minute or two, until the backend had read MeshCentral's list again. For SETTLE_FOR after start-up, and while no
# MeshCentral sync has finished since then, a PC whose remote control was connected within RECENT_CONNECT shows
# "checking remote control…" instead (still not usable: online stays False). main.py calls mark_started() when the
# control loops start; None = not started (tests).
STARTED_AT: datetime | None = None
SETTLE_FOR = timedelta(minutes=10)
NO_SYNC_FOR = timedelta(hours=1)  # after this long without any sync since start-up, "not connected" is said plainly
RECENT_CONNECT = timedelta(days=1)
CHECKING = "Checking remote control… Orbit started a few minutes ago and is still reading MeshCentral's list"


def mark_started(now: datetime | None = None) -> None:
    global STARTED_AT
    STARTED_AT = now or utcnow()


def settling(db: Session, node: MeshNode | None, now: datetime | None = None) -> bool:
    """True while an offline-looking node may only not be read again yet since Orbit started (O78)."""
    if STARTED_AT is None or node is None or node.online:
        return False
    now = now or utcnow()
    since = now - STARTED_AT
    if since >= NO_SYNC_FOR:
        return False
    if since >= SETTLE_FOR:
        from sqlalchemy import func

        last_sync = db.scalar(select(func.max(MeshNode.updated_at)))
        if last_sync is not None and as_utc(last_sync) >= STARTED_AT:
            return False
    last = node.last_connect_at
    return last is not None and now - as_utc(last) <= RECENT_CONNECT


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
        checking = settling(db, node)
        return MeshLinkOut(
            linked=True,
            node_seen=True,
            online=False,
            checking=checking,
            reason=CHECKING if checking else f"The {noun} is off, or its MeshCentral agent isn't connected",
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

# What a desktop link asks for: a Windows session id, or the console (no tsid).
Target = int | Literal["console"]


def is_console(u: LiveUser) -> bool:
    """The machine's own screen: the "Console" station. Without a station (older data), Windows' first interactive
    session (1) when it has no Remote Desktop client. Sessions without a client name are still users otherwise."""
    station = (u.station or "").strip().lower()
    if station:
        return station == "console"
    return u.session_id == 1 and not u.client_name


def multi_user(d: Device, lu: LiveUsers | None) -> bool:
    """RDP servers and shared PCs always; any other Windows machine while someone besides the console user has a
    connected session (a Remote Desktop user). A disconnected session has no screen to watch."""
    if is_linux(d):
        return False
    if d.type in MULTI_USER_TYPES:
        return True
    return lu is not None and any(not is_console(u) and u.state != "disconnected" for u in lu.users)


def at_least_notify(mode: Consent) -> Consent:
    """A desktop link to a multi-user machine always tells: never silent (an edited link can ask for any session)."""
    return "notify" if CONSENT_RANK[mode] < CONSENT_RANK["notify"] else mode


def check_session(
    lu: LiveUsers | None, session_id: int, username: str, noun: str, now: datetime | None = None
) -> tuple[LiveUser | None, str | None, str | None]:
    """(the live session, None, None) when `session_id` is signed in now as `username` and connected, in data at most
    LIVE_SESSION_MAX_AGE old; else (None, error code, message)."""
    if lu is None or lu.collected_at is None or (now or utcnow()) - as_utc(lu.collected_at) > LIVE_SESSION_MAX_AGE:
        return (
            None,
            "session_changed",
            f"Orbit has no list of this {noun}'s sessions from the last 2 minutes: reload the page and pick again.",
        )
    found = next((u for u in lu.users if u.session_id == session_id), None)
    if found is None or found.username.strip().casefold() != username.strip().casefold():
        return None, "session_changed", "The session list has changed: reload the page and pick the session again."
    if found.state == "disconnected":
        return (
            None,
            "session_disconnected",
            f"{found.username}'s session is disconnected: it has no screen until they connect again.",
        )
    return found, None, None


def session_detail(u: LiveUser) -> dict[str, Any]:
    """What the audit log keeps about a requested session. MeshCentral doesn't bind a link to a session: the browser
    asks for it, so this is what was requested, not proof of what was seen."""
    return {
        "id": u.session_id,
        "user": u.username,
        "client": u.client_name,
        "station": u.station,
        "state": u.state,
        "chosen_in": "browser",
    }


def target_label(target: Target | None, lu: LiveUsers | None) -> str:
    """What a screen is called in messages: the console, pankaj's session (3), session 3, or an unknown screen."""
    if target is None:
        return "a screen Orbit can't name (opened outside Orbit)"
    if target == "console":
        return "the console"
    user = next((u for u in (lu.users if lu is not None else []) if u.session_id == target), None)
    return f"{user.username}'s session ({target})" if user is not None else f"session {target}"


def tagged_guest_name(user: User, target: Target) -> str:
    """The guest name with what the link asks for ("Orbit: Asha (session 3)"), shown to the person at the screen and
    reported back by the agent for a running desktop (desktop_stream)."""
    tag = "(console)" if target == "console" else f"(session {int(target)})"
    return f"{guest_name(user)[:110]} {tag}"


_TAG_RE = re.compile(r"\((console|session (\d{1,5}))\)\s*$")


def _viewer_target(key: str) -> Target | None:
    """What a desktop viewer key asked for (from Orbit's guest name tag), None when it can't tell."""
    _, sep, encoded = key.partition("/guest:")
    if not sep:
        return None  # a MeshCentral user (not an Orbit link)
    try:
        name = base64.b64decode(encoded, validate=True).decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        return None
    m = _TAG_RE.search(name)
    if m is None:
        return None
    return "console" if m.group(1) == "console" else int(m.group(2))


@dataclass
class DesktopStream:
    """A desktop stream running on the device now: what it shows (None = can't tell) and how many viewers."""

    target: Target | None
    viewers: int


def desktop_stream(mesh: MeshApi, node_id: str) -> DesktopStream | None:
    """The desktop stream MeshCentral runs on this device now, else None. MeshCentral keeps one per device; a new
    desktop link joins it whatever session it asked for."""
    node = next((n for n in mesh.list_nodes() if n.node_id == node_id), None)
    viewers = {k: v for k, v in (node.desktop_viewers if node is not None else {}).items() if v > 0}
    if not viewers:
        return None
    targets = {_viewer_target(k) for k in viewers}
    return DesktopStream(target=targets.pop() if len(targets) == 1 else None, viewers=sum(viewers.values()))


def session_url(url: str, target: Target) -> str:
    """The guest link with what it asks for, read by Orbit's add-on for MeshCentral's guest page: tsid=<id> for a
    Windows session, orbit=console for the console of a multi-user machine (so the add-on can check, when the desktop
    opens, that the running desktop shows that screen). The link's own query is left as MeshCentral wrote it."""
    param = "orbit=console" if target == "console" else f"tsid={int(target)}"
    base, _, fragment = url.partition("#")
    joined = f"{base}{'&' if '?' in base else '?'}{param}"
    return f"{joined}#{fragment}" if fragment else joined


def shadow_host(d: Device) -> str:
    """The address `mstsc /v:` uses for this machine (as "Open RDP" does): its RDP address, else its IP, else its
    name. One line only, so nothing else can ride along into the command."""
    for value in (d.rdp_address, d.primary_ip, d.hostname):
        text = (value or "").split("\n")[0].split("\r")[0].strip()
        if text:
            return text
    return ""


def shadow_command(host: str, session_id: int, *, control: bool, no_prompt: bool) -> str:
    """`mstsc /v:<host> /shadow:<id> [/control] [/noConsentPrompt]`; anything but a host name, an IP address or a
    port is dropped from the host."""
    safe = re.sub(r"[^\w.:\[\]-]", "", host)
    parts = ["mstsc", f"/v:{safe}", f"/shadow:{int(session_id)}"]
    if control:
        parts.append("/control")
    if no_prompt:
        parts.append("/noConsentPrompt")
    return " ".join(parts)


@dataclass(frozen=True)
class SessionViewStatus:
    """Can a desktop link ask for one user's session now? `version`: MeshCentral's, when read."""

    ready: bool
    version: str | None = None
    reason: str | None = None


_VIEW_LOCK = threading.Lock()
_VIEW_CACHE: dict[str, tuple[float, SessionViewStatus]] = {}
VIEW_OK_SECONDS = 600.0  # ready: check again after 10 minutes
VIEW_MISSING_SECONDS = 30.0  # not yet: check again soon (e.g. right after a deploy)
_VERSION_RE = re.compile(r"MeshCentral v(\d+(?:\.\d+){1,3})")
ADDON_MISSING = (
    "Orbit's add-on for MeshCentral's guest page isn't installed yet (it comes with the next Orbit update), so the "
    "desktop shows the console only"
)


def _check_view(base: str) -> SessionViewStatus:
    try:
        addon = httpx.get(base + SESSION_PICKER_PATH, timeout=3.0, follow_redirects=False)
        if addon.status_code != 200 or SESSION_PICKER_MARK not in addon.text:
            return SessionViewStatus(False, None, ADDON_MISSING)
        answer = httpx.get(base + MESH_VERSION_PATH, timeout=3.0, follow_redirects=False)
    except httpx.HTTPError:
        return SessionViewStatus(False, None, "Orbit can't reach MeshCentral to check its version")
    m = _VERSION_RE.search(answer.text) if answer.status_code == 200 else None
    if m is None:
        return SessionViewStatus(
            False, None, "Orbit can't read MeshCentral's version (it comes with the next Orbit update)"
        )
    version = m.group(1)
    if version not in TESTED_MESH_VERSIONS:
        return SessionViewStatus(
            False,
            version,
            f"MeshCentral {version} isn't the version Orbit tested choosing a user's session with "
            f"({', '.join(TESTED_MESH_VERSIONS)}), so the desktop shows the console only",
        )
    return SessionViewStatus(True, version, None)


def session_view_status(mesh: MeshApi, mesh_url: str) -> SessionViewStatus:
    """Whether MeshCentral runs a tested version and serves Orbit's add-on, so a link can ask for a chosen session.
    The fake MeshCentral (demo mode, tests) always can. Short cached HTTP checks inside the Docker network."""
    if isinstance(mesh, FakeMesh):
        return SessionViewStatus(True, None, None)
    base = (mesh_url or "").rstrip("/")
    if not base:
        return SessionViewStatus(False, None, "Orbit has no MeshCentral address")
    now = time.monotonic()
    with _VIEW_LOCK:
        cached = _VIEW_CACHE.get(base)
        if cached is not None and now - cached[0] < (VIEW_OK_SECONDS if cached[1].ready else VIEW_MISSING_SECONDS):
            return cached[1]
    status = _check_view(base)
    with _VIEW_LOCK:
        _VIEW_CACHE[base] = (now, status)
    return status
