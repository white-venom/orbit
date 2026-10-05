"""Remote access (req 7, 16): guest links to one device through MeshCentral (desktop, terminal, files), with the
consent mode per device type (app_settings "remote.consent"), and the device page's MeshCentral link status.

A remote session is a MeshCentral guest link ("device sharing") for that one device, made by Orbit's MeshCentral
account and valid remote.session_minutes: staff never get a MeshCentral account. MeshCentral ends the session when
the link expires or is removed ("End now"). The link is returned only to the person who asked; Orbit neither stores
nor logs it (the audit entry has the share id, never the link).

View only: MeshCentral 1.2.6 enforces it on the server only when its desktop multiplexer is on (settings
desktopMultiplex, infra/meshcentral/config.json); without it only the guest page hides the input.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .agent_updates import agent_version_for, parse_version
from .app_settings import DEFAULTS, get_setting
from .linux import is_linux
from .mesh import Consent
from .models import AuditLog, Device, MeshNode, User
from .schemas import MeshLinkOut

CONSENT_VALUES: tuple[Consent, ...] = ("none", "notify", "prompt")
# Device types with their own consent setting; everything else uses "default".
CONSENT_TYPES = ("pc", "rdp_client", "shared_pc", "server", "rdp_server", "default")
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
        out[key] = value if value in CONSENT_VALUES else default.get(key, "notify")
    return out


def consent_for(db: Session, device: Device | str) -> Consent:
    """The consent mode for a remote session to this device (or device type). A device whose user agreed to remote
    help once, at install (Orbit Setup, Device.consent_at), never gets "prompt": it gets "notify" (the notice and the
    bar stay; nobody has to click Allow)."""
    modes = consent_setting(db)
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
