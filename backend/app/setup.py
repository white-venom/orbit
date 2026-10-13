"""Orbit Setup (Phase 2b): install codes, the details and the one-time consent a PC sends when Orbit Setup
installs it, and how they reach the device.

The flow:
1. IT makes an **install code** on the dashboard (routers/install_codes.py). Only its SHA-256 is stored; the code
   is shown once. It is valid until `expires_at` and for `max_uses` PCs, and offers the rooms its creator can
   manage (narrowed to the code's branch or room).
2. `Orbit Setup.exe` (no secrets inside) sends the code to /api/setup/info (branch / room lists, the consent text),
   downloads the installer package with it (/api/setup/package: it carries the Zabbix PSK and the MeshCentral
   agent), installs, then sends the PC's details with /api/setup/enroll → an **Enrollment** keyed by the PC's
   device_key, with the consent (who agreed, when, which text version). With the install code switch off
   (require_code, below) Setup does all of this without a code: every room is offered.
3. **The PC proves who it is** (security review B1/B2): Setup runs as admin after the install and sends the PC's
   update identity (update-id.txt, admin-only, made by Install-Orbit.ps1) like the updater does. A device Orbit
   knows must have that identity (AgentUpdateStatus.secret_hash), or gets it now when it has none (the install code
   vouches for that first claim). An enrollment for a PC Orbit hasn't seen yet keeps the identity's hash, is never
   replaced by a request with another identity, and reaches the device only when the identity matches (or claims
   it). /agent/details (the tray's "Change details") never claims an identity.
4. The enrollment reaches the device once: at once when Orbit already knows the PC, else when the Zabbix sync first
   sees its agent (providers/zabbix.py sync_hosts), or at the latest on approval. `Enrollment.device_id` = the
   device it was applied to; a newer enrollment (Setup again, or "Change details" on the PC) clears it, so an
   admin's later edit on the dashboard is never overwritten by an old enrollment.
5. A pending device keeps the requested room as a suggestion (`suggested_room_id`, preselected on Pending); nothing
   is approved automatically. An approved device never moves from the PC: a room chosen there is a request IT
   carries out on the dashboard.

Rate limits are in memory and never per IP (every PC reaches Orbit from the VirtualBox NAT address); installer
downloads per code are counted in the database.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import false, func, or_, select, update
from sqlalchemy.orm import Session, joinedload, object_session

from . import access_history
from . import device_categories as dc
from .agent_installer import _sha256 as _file_sha256
from .agent_updates import RateLimiter, find_device, parse_version, sanitize_key
from .app_settings import get_setting, set_setting
from .device_identity import identity_in_use_title, identity_owner, note_copied_pc
from .models import (
    AgentUpdateStatus,
    AppSetting,
    Branch,
    Device,
    DeviceCategory,
    Enrollment,
    Event,
    InstallCode,
    Room,
    User,
)
from .permissions import has_permission
from .scope import Scope
from .timeutil import as_utc, utcnow

log = logging.getLogger("orbit.setup")

# ---------------------------------------------------------------------------------------------- install codes

# Crockford base 32: no I, L, O or U, so nothing looks like something else. 8 characters = 40 bits.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 8
_CODE_SEPARATORS = re.compile(r"[\s\-_.]+")
_LOOKALIKES = str.maketrans({"O": "0", "I": "1", "L": "1"})

MIN_HOURS, MAX_HOURS, DEFAULT_HOURS = 1, 720, 24
MIN_USES, MAX_USES, DEFAULT_USES = 1, 500, 10
# An install code now unlocks the installer package (Zabbix PSK, MeshCentral agent): codes made by staff are shorter
# and smaller (security review B6). Super admins keep MAX_HOURS / MAX_USES.
STAFF_MAX_HOURS, STAFF_MAX_USES = 168, 50

CODE_STATES = ("active", "expired", "used_up", "revoked")
# Making codes and downloading the installer: its own right on the Staff page (approving and editing devices stays
# devices.manage). A code works only while its creator still has it.
INSTALL_RIGHT = "devices.install"


def new_code() -> str:
    """A fresh code, normalized (8 characters, no dashes)."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def normalize_code(raw: str | None) -> str | None:
    """'k7p-4qx-m2' → 'K7P4QXM2'. Case, spaces and dashes don't matter; O reads as 0, I and L as 1. None = not a
    code at all."""
    if not raw:
        return None
    value = _CODE_SEPARATORS.sub("", raw).upper().translate(_LOOKALIKES)
    if len(value) != CODE_LENGTH or any(c not in CODE_ALPHABET for c in value):
        return None
    return value


def format_code(normalized: str) -> str:
    return f"{normalized[:3]}-{normalized[3:6]}-{normalized[6:]}"


def hash_code(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def code_hint(normalized: str) -> str:
    return normalized[-2:]


NO_CODE_ACTOR = "Orbit Setup (no code)"


def setup_actor(code: InstallCode | None) -> str:
    """The name audit entries of Orbit Setup carry (there is no signed-in user). None: Setup went without a code
    (the install code switch is off)."""
    return f"Orbit Setup (code …{code.hint})" if code is not None else NO_CODE_ACTOR


def code_state(code: InstallCode, now: datetime | None = None) -> str:
    now = now or utcnow()
    if code.revoked:
        return "revoked"
    if as_utc(code.expires_at) <= now:
        return "expired"
    if code.uses >= code.max_uses:
        return "used_up"
    return "active"


def code_limits(user: User) -> tuple[int, int]:
    """(longest validity in hours, most PCs) for a new code made by this user."""
    return (MAX_HOURS, MAX_USES) if user.role == "super_admin" else (STAFF_MAX_HOURS, STAFF_MAX_USES)


def code_creator(db: Session, code: InstallCode) -> User | None:
    """The user who made the code, while they may still install Orbit on PCs (active, devices.install)."""
    user = db.scalar(select(User).where(User.username == code.created_by))
    if user is None or not user.is_active or not has_permission(user, INSTALL_RIGHT):
        return None
    return user


CODE_NOT_ACTIVE = "Only a working code can be shown again. This one has expired, was cancelled or is used up."
CODE_NOT_STORED = "Made before codes could be shown again: make a new code."
CODE_UNREADABLE = "This code can't be shown again (Orbit's encryption key has changed): make a new code."


def check_revealable(code: InstallCode) -> None:
    """SetupError (409) unless "Show code" can work: a working code that was stored encrypted (made since 0018)."""
    if code_state(code) != "active":
        raise SetupError(409, "code_not_active", CODE_NOT_ACTIVE)
    if not code.code_secret:
        raise SetupError(409, "code_not_stored", CODE_NOT_STORED)


def reveal_code(code: InstallCode, decrypt: Callable[[str], str | None]) -> str:
    """The code itself ("K7P-4QX-M2") for "Show code". Raises SetupError (409) when it can't be shown.
    decrypt = the app's SecretBox.decrypt."""
    check_revealable(code)
    normalized = decrypt(code.code_secret or "")
    if normalized is None or not hmac.compare_digest(hash_code(normalized), code.code_hash):
        raise SetupError(409, "code_unreadable", CODE_UNREADABLE)
    return format_code(normalized)


def pcs_per_code(db: Session) -> dict[int, int]:
    """Install code id → the PCs whose enrollment came from it (the "PCs" column on Admin > Install codes)."""
    rows = db.execute(
        select(Enrollment.install_code_id, func.count(Enrollment.id))
        .where(Enrollment.install_code_id.is_not(None))
        .group_by(Enrollment.install_code_id)
    ).tuples()
    return {code_id: n for code_id, n in rows if code_id is not None}


def joined_pcs(db: Session, code_id: int) -> list[tuple[Enrollment, Device | None, Room | None]]:
    """The PCs that joined with a code, newest first: (enrollment, the device Orbit has for it now or None while it
    waits for its agent, the room asked for)."""
    out: list[tuple[Enrollment, Device | None, Room | None]] = []
    rows = db.scalars(
        select(Enrollment)
        .where(Enrollment.install_code_id == code_id)
        .order_by(Enrollment.created_at.desc(), Enrollment.id.desc())
    ).all()
    for e in rows:
        d = find_device(db, e.device_key)
        if d is None and e.device_id is not None:
            d = db.get(Device, e.device_id)  # retired since
        if d is None:
            d = db.scalar(select(Device).where(Device.device_key == e.device_key).order_by(Device.id.desc()).limit(1))
        room = db.get(Room, e.room_id) if e.room_id is not None else None
        out.append((e, d, room))
    return out


def joined_state(d: Device | None) -> str:
    """waiting (Orbit hasn't seen its agent yet) | pending | approved | retired."""
    if d is None:
        return "waiting"
    return d.state if d.state in ("pending", "approved") else "retired"


def code_visible(code: InstallCode, user: User, scope: Scope, room: Room | None) -> bool:
    """Codes on the Install codes page: the user's own, and those for a room (or a whole branch) they manage."""
    if scope.all or code.created_by == user.username:
        return True
    if room is not None:
        return scope.sees_room(room.id, room.branch_id)
    if code.branch_id is not None:
        return scope.owns_branch(code.branch_id)
    return False


# ---------------------------------------------------------------------------------------------- branch / room lists

RoomGroups = list[tuple[Branch, list[Room]]]


def _room_groups(db: Session, keep: Callable[[Room], bool]) -> RoomGroups:
    groups: dict[int, tuple[Branch, list[Room]]] = {}
    for r in db.scalars(select(Room).options(joinedload(Room.branch))).all():
        if keep(r):
            groups.setdefault(r.branch_id, (r.branch, []))[1].append(r)
    out = sorted(groups.values(), key=lambda g: (not g[0].is_head_office, g[0].name.lower(), g[0].id))
    for _, rooms in out:
        rooms.sort(key=lambda r: (r.code.lower(), r.name.lower(), r.id))
    return out


def offered_rooms(db: Session, code: InstallCode, creator: User) -> RoomGroups:
    """The rooms a code offers: what its creator can manage now, narrowed to the code's branch or room."""
    scope = Scope.for_user(db, creator)

    def keep(r: Room) -> bool:
        if code.room_id is not None and r.id != code.room_id:
            return False
        if code.branch_id is not None and r.branch_id != code.branch_id:
            return False
        return scope.sees_room(r.id, r.branch_id)

    return _room_groups(db, keep)


def all_rooms(db: Session) -> RoomGroups:
    """Every branch with rooms (the PC's own "Change details": only a Windows administrator there gets this far)."""
    return _room_groups(db, lambda _r: True)


def branches_out(groups: RoomGroups) -> list[dict[str, Any]]:
    return [
        {
            "id": b.id,
            "name": b.name,
            "code": b.code,
            "rooms": [{"id": r.id, "name": r.name, "code": r.code} for r in rooms],
        }
        for b, rooms in groups
    ]


def find_offered_room(groups: RoomGroups, branch_id: int | None, room_id: int | None) -> Room | None:
    for b, rooms in groups:
        if branch_id is not None and b.id != branch_id:
            continue
        for r in rooms:
            if r.id == room_id:
                return r
    return None


def defaults_for(code: InstallCode, groups: RoomGroups) -> dict[str, int | None]:
    """The branch / room the installer preselects: the code's own, else the only one offered."""
    branch_id, room_id = code.branch_id, code.room_id
    if branch_id is None and len(groups) == 1:
        branch_id = groups[0][0].id
    if room_id is None:
        rooms = [r for b, rs in groups if branch_id is None or b.id == branch_id for r in rs]
        if len(rooms) == 1:
            room_id, branch_id = rooms[0].id, rooms[0].branch_id
    return {"branch_id": branch_id, "room_id": room_id}


def room_label(room: Room | None) -> str | None:
    return f"{room.branch.name} → {room.name}" if room is not None else None


# ---------------------------------------------------------------------------------------------- code checks


class SetupError(Exception):
    """A refusal for Orbit Setup or the PC: HTTP status, code and a plain-English message."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


CODE_UNKNOWN = "This install code is not right. Check it, or ask IT for a new code."
CODE_EXPIRED = "This install code has expired. Ask IT for a new code."
CODE_USED_UP = "This install code has been used on as many PCs as it allows. Ask IT for a new code."
CODE_REVOKED = "IT cancelled this install code. Ask IT for a new code."
CODE_CREATOR_GONE = (
    "This install code no longer works: the person who made it can't add PCs any more. Ask IT for a new code."
)


def unknown_code() -> SetupError:
    return SetupError(403, "code_unknown", CODE_UNKNOWN)


def find_code(db: Session, normalized: str) -> InstallCode | None:
    return db.scalar(select(InstallCode).where(InstallCode.code_hash == hash_code(normalized)))


def check_code(db: Session, code: InstallCode, now: datetime, *, rerun: bool = False) -> User:
    """Raises SetupError unless the code may be used now. Returns its creator (whose scope decides the rooms).
    rerun: this PC already enrolled with this code and proved it with its identity (enrolled_before), so a used-up
    code still takes its details again. Never for the setup information or the installer package (B6)."""
    if code.revoked:
        raise SetupError(403, "code_revoked", CODE_REVOKED)
    creator = code_creator(db, code)
    if creator is None:
        raise SetupError(403, "code_revoked", CODE_CREATOR_GONE)
    if as_utc(code.expires_at) <= now:
        raise SetupError(403, "code_expired", CODE_EXPIRED)
    if code.uses >= code.max_uses and not rerun:
        raise SetupError(403, "code_used_up", CODE_USED_UP)
    return creator


def enrolled_before(db: Session, code: InstallCode, device_key: str, identity: str) -> bool:
    """The PC with this key and identity (hash) already enrolled with this code: its enrollment came from this code
    and was sent with this identity (an older one without: the device Orbit knows for it has this identity)."""
    e = find_enrollment(db, device_key)
    if e is None or e.install_code_id != code.id:
        return False
    if e.identity_hash is not None:
        return same_identity(e.identity_hash, identity)
    d = find_device(db, device_key)
    row = update_status(db, d.id) if d is not None else None
    return row is not None and same_identity(row.secret_hash, identity)


# ---------------------------------------------------------------------------------------------- consent

CONSENT_VERSION = "2026-10-12"  # 2026-10-12: the copy-paste report
CONSENT_TITLE = "Before Orbit is installed on this PC"
CONSENT_SECTIONS: list[tuple[str, list[str]]] = [
    (
        "What IT can do on this PC",
        [
            "Connect to this PC to help you. You see a notice when someone connects, and a bar at the top of the "
            "screen while they are connected.",
            "Take a picture of the screen when it is needed.",
            "Restart or shut down this PC. You get a warning first, so you can save your work.",
            "Install and update software, including Windows updates.",
            "Send you messages that pop up on the screen.",
        ],
    ),
    (
        "What Orbit collects",
        [
            "The hardware and the software installed on this PC.",
            "Who signs in and out, and when.",
            "Work hours: when the PC is in use and when it is idle (from keyboard and mouse activity, not what you "
            "type).",
            "How long each app is in use.",
            "USB devices plugged in, crashes and printers.",
            "Copy-paste: when something is copied, from which app, what kind (text, files, a picture) and how big, "
            "and the names and sizes of files copied to USB drives. Not the copied text itself, unless IT turns on "
            "a short preview (the first 100 characters) for this PC.",
            "Network use: how much data this PC sends and receives.",
        ],
    ),
    (
        "What Orbit never does",
        [
            "It never records what you type.",
            "It never reads your chats, email or files.",
            "It never records your screen all day.",
        ],
    ),
]
CONSENT_AGREE = "I have read this, and I agree."


def consent_text() -> dict[str, Any]:
    return {
        "version": CONSENT_VERSION,
        "title": CONSENT_TITLE,
        "sections": [{"title": title, "items": list(items)} for title, items in CONSENT_SECTIONS],
        "text": [item for _, items in CONSENT_SECTIONS for item in items],
        "agree": CONSENT_AGREE,
    }


def consent_of(d: Device) -> dict[str, Any] | None:
    """{at, by, version} when the PC's user agreed at install, else None."""
    if d.consent_at is None:
        return None
    return {"at": d.consent_at, "by": d.consent_by, "version": d.consent_version}


# ---------------------------------------------------------------------------------------------- details

# Longest value per field (the database columns; notes is Text, capped here).
LIMITS: dict[str, int] = {
    "alias": 64,
    "assigned_user": 120,
    "department": 80,
    "asset_tag": 64,
    "notes": 2000,
    "consent_name": 120,
}
DETAIL_FIELDS = ("alias", "assigned_user", "department", "asset_tag", "notes")
FIELD_LABELS = {
    "alias": "Name",
    "assigned_user": "User",
    "department": "Department",
    "asset_tag": "Asset tag",
    "notes": "Notes",
}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_MULTILINE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(value: str | None, field: str, *, multiline: bool = False) -> str | None:
    """Trimmed text, None when empty. Control characters (other than line breaks and tabs in notes) are refused."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if (_CONTROL_MULTILINE if multiline else _CONTROL).search(text):
        raise SetupError(422, "validation_error", f"{field}: remove the special characters")
    if len(text) > LIMITS.get(field, 2000):
        raise SetupError(422, "validation_error", f"{field}: at most {LIMITS.get(field, 2000)} characters")
    return text


# ---------------------------------------------------------------------------------------------- the PC's identity
# A device_key is no secret (staff see it, some are guessable). What proves a PC is its update identity: 64 random hex
# digits in C:\ProgramData\Orbit\update-id.txt (admin-only), sent as "Authorization: Orbit-Agent <id>" by the updater,
# by Orbit Setup's enroll and by "Change details". Orbit keeps only its SHA-256 (AgentUpdateStatus.secret_hash).

IDENTITY_MISMATCH = (
    "This PC's Orbit identity does not match the one Orbit already has for it (was Orbit reinstalled?). A super admin "
    "can reset it on the dashboard (Admin > Agent updates); then run Orbit Setup again."
)
IDENTITY_EVENT = "setup_identity_mismatch"


def identity_hash(secret: str) -> str:
    """SHA-256 (hex) of a PC's update identity, as AgentUpdateStatus.secret_hash keeps it."""
    return hashlib.sha256(secret.encode()).hexdigest()


def same_identity(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and hmac.compare_digest(a, b)


def update_status(db: Session, device_id: int) -> AgentUpdateStatus | None:
    return db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device_id))


def device_identity(db: Session, d: Device) -> str | None:
    """The identity hash Orbit trusts for this device (None: none yet)."""
    row = update_status(db, d.id)
    return row.secret_hash if row is not None else None


def claim_identity(db: Session, d: Device, digest: str) -> AgentUpdateStatus:
    """The device had no identity: from now on it is this one (the updater must then send the same)."""
    row = update_status(db, d.id)
    if row is None:
        row = AgentUpdateStatus(device_id=d.id, secret_hash=digest, checks=0, last_ip="")
        db.add(row)
    else:
        row.secret_hash = digest
    return row


def enrollable(d: Device | None) -> bool:
    """A device an enrollment may reach: a PC or server with the Orbit agent, waiting or approved."""
    return d is not None and d.state in ("pending", "approved") and d.discovered_by == "agent"


class IdentityMismatchError(SetupError):
    """Enroll refused: the PC's identity is not the one Orbit has for the device (or for its earlier enrollment)."""

    def __init__(self, device: Device | None, enrollment: Enrollment | None) -> None:
        super().__init__(403, "agent_identity_mismatch", IDENTITY_MISMATCH)
        self.device_id = device.id if device is not None else None
        self.enrollment_id = enrollment.id if enrollment is not None else None


IDENTITY_IN_USE = (
    "This PC's Orbit identity already belongs to another PC, so this PC looks like a copy of it (a copied disk image). "
    "Wait about 15 minutes (Orbit 0.3.0 or newer makes a new identity by itself), or run the newest Orbit installer "
    "once, then run Orbit Setup again."
)


class IdentityInUseError(SetupError):
    """Enroll refused: the PC's identity already belongs to another device with another key (a copied PC, L10)."""

    def __init__(self, device: Device | None, other: Device) -> None:
        super().__init__(409, "identity_in_use", IDENTITY_IN_USE)
        self.device_id = device.id if device is not None else None
        self.other_id = other.id
        self.other_name = other.alias or other.hostname


def _trusted(e: Enrollment, known: str | None) -> bool:
    """An enrollment may speak for the device: sent before identities existed, or the device has no identity yet (it
    gets the enrollment's), or the same one."""
    return e.identity_hash is None or known is None or same_identity(known, e.identity_hash)


def _identity_refused(db: Session, d: Device) -> None:
    """One warning per device: an enrollment came from another identity, so its details and room are not used."""
    if db.scalar(select(Event.id).where(Event.kind == IDENTITY_EVENT, Event.device_id == d.id).limit(1)) is not None:
        return
    log.warning("Orbit Setup details for %s not applied: identity mismatch", d.hostname)
    db.add(
        Event(
            severity="warning",
            kind=IDENTITY_EVENT,
            title=(
                f"Orbit Setup details for {d.alias or d.hostname} were not used: they were sent from another "
                "installation (identity mismatch)"
            )[:255],
            device_id=d.id,
        )
    )


# ---------------------------------------------------------------------------------------------- enrollments

ADMIN_SOURCE = "admin"  # Enrollment.source: the requested room was chosen by IT on the Pending page
ENROLLMENT_SOURCES = ("setup", "pc", ADMIN_SOURCE)
# A requested room that puts a waiting PC in branch staff's scope (requested_rooms verified_only): one chosen in Orbit
# Setup with an install code, or chosen by IT since (with the code and the PC's identity still on the request).
VERIFIED_SOURCES = ("setup", ADMIN_SOURCE)


def find_enrollment(db: Session, device_key: str | None) -> Enrollment | None:
    """The enrollment for a device key: the same key, or the same after removing characters outside
    [A-Za-z0-9._:-] (the installer's HostMetadata spelling, like agent_updates.find_device)."""
    if not device_key:
        return None
    e = db.scalar(select(Enrollment).where(Enrollment.device_key == device_key))
    if e is not None:
        return e
    wanted = sanitize_key(device_key)
    if not wanted:
        return None
    for cand in db.scalars(select(Enrollment).order_by(Enrollment.updated_at.desc())):
        if sanitize_key(cand.device_key) == wanted:
            return cand
    return None


def enrollment_for(db: Session, d: Device) -> Enrollment | None:
    e = db.scalar(select(Enrollment).where(Enrollment.device_id == d.id).order_by(Enrollment.updated_at.desc()))
    return e or find_enrollment(db, d.device_key)


def enrollments_for(db: Session, devices: Iterable[Device]) -> dict[int, Enrollment]:
    """enrollment_for for many devices in a few queries: device id → its enrollment (the newest applied to it, else
    the one with its key, else the one with its key spelled without some characters). Devices without one are left
    out."""
    devices = list(devices)
    if not devices:
        return {}
    ids = [d.id for d in devices]
    keys = [d.device_key for d in devices if d.device_key]
    rows = db.scalars(
        select(Enrollment)
        .where(or_(Enrollment.device_id.in_(ids), Enrollment.device_key.in_(keys)))
        .order_by(Enrollment.updated_at, Enrollment.id)
    ).all()
    by_id: dict[int, Enrollment] = {}
    by_key: dict[str, Enrollment] = {}
    for e in rows:  # oldest first, so the newest wins
        if e.device_id is not None:
            by_id[e.device_id] = e
        by_key[e.device_key] = e
    out: dict[int, Enrollment] = {}
    missing: dict[str, int] = {}
    for d in devices:
        e = by_id.get(d.id) or by_key.get(d.device_key)
        if e is not None:
            out[d.id] = e
        elif d.device_key and sanitize_key(d.device_key):
            missing.setdefault(sanitize_key(d.device_key), d.id)
    if missing:
        for cand in db.scalars(select(Enrollment).order_by(Enrollment.updated_at.desc())):
            did = missing.pop(sanitize_key(cand.device_key), None)
            if did is not None:
                out[did] = cand
            if not missing:
                break
    return out


def _apply(e: Enrollment, d: Device, *, only_empty: bool) -> list[str]:
    """Copy an enrollment onto a device. only_empty: an approved device keeps every detail it already has.
    Marks the enrollment applied (device_id), so it is never copied again."""
    changed: list[str] = []
    for field in DETAIL_FIELDS:
        value = getattr(e, field) or None
        if value is None or (only_empty and getattr(d, field)):
            continue
        if getattr(d, field) != value:
            setattr(d, field, value)
            changed.append(field)
    if e.consent_at is not None and (d.consent_at is None or as_utc(d.consent_at) < as_utc(e.consent_at)):
        d.consent_at, d.consent_by, d.consent_version = e.consent_at, e.consent_by, e.consent_version
        changed.append("consent")
    if _apply_category(e, d, only_empty=only_empty):
        changed.append("category")
    e.device_id = d.id
    return changed


def _apply_category(e: Enrollment, d: Device, *, only_empty: bool) -> bool:
    """The category chosen in Orbit Setup (none chosen: the device keeps its own). only_empty: an approved device gets
    it only while it has none, so Setup never takes "protected during market hours" away."""
    if e.category_id is None or e.category_id == d.category_id:
        return False
    if only_empty and d.category_id is not None:
        return False
    s = object_session(d)
    cat = s.get(DeviceCategory, e.category_id) if s is not None else None
    if cat is None:
        return False
    d.category = cat
    d.category_id = cat.id
    return True


def apply_enrollment(e: Enrollment, d: Device | None) -> tuple[str, list[str]]:
    """Apply an enrollment that just changed to the device Orbit knows for it: a pending device gets everything, an
    approved one the consent and the details it has none of. Returns (state, changed fields)."""
    if d is None or d.state not in ("pending", "approved"):
        e.device_id = None
        return "waiting", []
    return d.state, _apply(e, d, only_empty=d.state == "approved")


def apply_pending(db: Session, d: Device) -> list[str]:
    """The Zabbix sync's and the approval's hook: a pending device gets its enrollment once. Returns the changed
    fields ([] when there is none, or it was applied before: a later admin edit stays). An enrollment sent with an
    identity reaches the device only when the device has that identity, or none yet (then it gets this one); from
    another identity it is never used (one warning event). An approved device (the sync calls this when its real
    key arrives after an early approval, lab bug L9) gets only the consent and the details it has none of, like
    apply_enrollment; its room never changes."""
    if d.state not in ("pending", "approved") or d.discovered_by != "agent":
        return []
    e = enrollment_for(db, d)
    if e is None or e.device_id == d.id:
        return []
    if e.identity_hash is not None:
        known = device_identity(db, d)
        if known is None:
            other = identity_owner(db, e.identity_hash, d.device_key, d.id)
            if other is not None:
                # Sent from a copy of another PC (its identity): never claimed, never applied (L10).
                note_copied_pc(db, d.id, identity_in_use_title(d.hostname, other))
                return []
            claim_identity(db, d, e.identity_hash)
        elif not same_identity(known, e.identity_hash):
            _identity_refused(db, d)
            return []
    return _apply(e, d, only_empty=d.state == "approved")


def requested_room(db: Session, d: Device) -> Room | None:
    """The room a pending device's enrollment asks for (None when there is none, it no longer exists, or the
    enrollment came from another identity)."""
    e = enrollment_for(db, d)
    if e is None or e.room_id is None or not _trusted(e, device_identity(db, d)):
        return None
    return db.get(Room, e.room_id)


def _note(e: Enrollment, room: Room) -> str:
    # The Pending page tells these notes apart from an RDP record's room by their start (lib/setup.ts isRequestedRoom).
    where = f"{room.branch.name} → {room.name}"
    if e.source == "pc":
        return f"Chosen on the PC: {where}"
    if e.source == ADMIN_SOURCE:
        return f"Chosen by IT: {where}"
    return f"Requested in Orbit Setup: {where}"


def requested_rooms(
    db: Session, devices: Iterable[Device], *, verified_only: bool = False
) -> dict[int, tuple[int, str]]:
    """Pending agent devices with an enrollment: device id → (the requested room, the Pending page's note).
    Enrollments from another identity are left out. verified_only (scope.asked_ids: who may approve the PC): only
    rooms chosen in Orbit Setup with an install code, by the identity the device has, or chosen since by IT on the
    Pending page for such a request (admin_update_request: only a room in that user's scope; the PC stays with the
    staff who chose it). Not a room chosen on the PC, where every room is offered, and not an enrollment from before
    identities were sent."""
    pending = [d for d in devices if d.state == "pending" and d.discovered_by == "agent"]
    if not pending:
        return {}
    ids = [d.id for d in pending]
    keys = [d.device_key for d in pending]
    rows = db.scalars(
        select(Enrollment)
        .where(or_(Enrollment.device_id.in_(ids), Enrollment.device_key.in_(keys)))
        .order_by(Enrollment.updated_at)
    ).all()
    if not rows:
        return {}
    by_id = {e.device_id: e for e in rows if e.device_id is not None}
    by_key = {e.device_key: e for e in rows}
    known: dict[int, str | None] = dict(
        db.execute(
            select(AgentUpdateStatus.device_id, AgentUpdateStatus.secret_hash).where(
                AgentUpdateStatus.device_id.in_(ids)
            )
        )
        .tuples()
        .all()
    )
    room_ids = {e.room_id for e in rows if e.room_id is not None}
    rooms = (
        {r.id: r for r in db.scalars(select(Room).options(joinedload(Room.branch)).where(Room.id.in_(room_ids)))}
        if room_ids
        else {}
    )
    out: dict[int, tuple[int, str]] = {}
    for d in pending:
        e = by_key.get(d.device_key) or by_id.get(d.id)
        room = rooms.get(e.room_id) if e is not None and e.room_id is not None else None
        if e is None or room is None:
            continue
        if verified_only:
            # Without a code (the switch is off) every room is offered, so the room asked for proves nothing.
            if (
                e.source not in VERIFIED_SOURCES
                or e.install_code_id is None
                or not same_identity(known.get(d.id), e.identity_hash)
            ):
                continue
        elif not _trusted(e, known.get(d.id)):
            continue
        out[d.id] = (room.id, _note(e, room))
    return out


def enrollment_info(db: Session, d: Device) -> dict[str, Any] | None:
    """DeviceDetail.enrollment: what Orbit Setup (or the PC's "Change details") last sent."""
    e = enrollment_for(db, d)
    if e is None:
        return None
    room = db.get(Room, e.room_id) if e.room_id is not None else None
    branch = room.branch if room is not None else (db.get(Branch, e.branch_id) if e.branch_id is not None else None)
    return {
        "source": e.source if e.source in ENROLLMENT_SOURCES else "setup",
        "created_at": e.created_at,
        "updated_at": e.updated_at,
        "branch_name": branch.name if branch is not None else None,
        "room_name": room.name if room is not None else None,
    }


# ---------------------------------------------------------------------------------------------- Pending: IT's view
# T6: everything the PC's user typed (Orbit Setup or the tray's "Change details") shows on the Pending row, and IT may
# change it there before approving (the same right as approving: devices.manage on a device it manages).


def pending_requests(db: Session, devices: Iterable[Device]) -> dict[int, dict[str, Any]]:
    """Pending devices with an enrollment from their own identity: device id → what it asked for (PendingRequestOut):
    where it came from, when, the Windows name and notes it sent and the room it asked for. The other details (name,
    user, department, asset tag, category, consent) are the device's own fields, which the enrollment filled in."""
    pending = [d for d in devices if d.state == "pending" and d.discovered_by == "agent"]
    if not pending:
        return {}
    known: dict[int, str | None] = dict(
        db.execute(
            select(AgentUpdateStatus.device_id, AgentUpdateStatus.secret_hash).where(
                AgentUpdateStatus.device_id.in_([d.id for d in pending])
            )
        )
        .tuples()
        .all()
    )
    out: dict[int, dict[str, Any]] = {}
    enrollments = enrollments_for(db, pending)
    for d in pending:
        e = enrollments.get(d.id)
        if e is None or not _trusted(e, known.get(d.id)):
            continue
        room = db.get(Room, e.room_id) if e.room_id is not None else None
        branch = room.branch if room is not None else (db.get(Branch, e.branch_id) if e.branch_id is not None else None)
        out[d.id] = {
            "source": e.source if e.source in ENROLLMENT_SOURCES else "setup",
            "sent_at": e.updated_at,
            "hostname": e.hostname or None,
            "notes": e.notes,
            "branch_id": branch.id if branch is not None else None,
            "branch_name": branch.name if branch is not None else None,
            "room_id": room.id if room is not None else None,
            "room_name": room.name if room is not None else None,
        }
    return out


def admin_update_request(
    db: Session,
    d: Device,
    details: dict[str, str | None],
    room: Room | None,
    actor: str,
    category: DeviceCategory | None = None,
    category_set: bool = False,
) -> dict[str, dict[str, Any]]:
    """IT changes a waiting PC's request on the Pending page (the caller checked the rights, the room's scope and the
    values). `details`: only the fields to change (alias, assigned_user, department, asset_tag, notes; None clears).
    `room`: the room it goes to on "Approve to the requested room" (None keeps it). The device gets the values at once,
    and so does its enrollment, which is marked applied: neither the sync nor the approval copies the PC's older values
    over IT's. A room chosen here is IT's (source "admin", "Chosen by IT: ..."), never "Requested in Orbit Setup". The
    caller lets a user choose only a room in their scope; branch staff who change the room of a PC that came with an
    install code keep it (requested_rooms verified_only), and the PC moves to the scope of the chosen room. Returns
    {field: {from, to}} for the audit entry. The caller commits."""
    # What the PC sent and the sync hasn't copied yet goes onto the device first, so IT edits what the PC sent.
    apply_pending(db, d)
    changes: dict[str, dict[str, Any]] = {}
    for field, new in details.items():
        if field not in DETAIL_FIELDS:
            continue
        old = getattr(d, field)
        if (old or None) != new:
            changes[field] = {"from": old, "to": new}
            setattr(d, field, new)
    if category_set:
        moved = dc.set_category(db, d, category, actor)
        if moved is not None:
            changes["category"] = moved
    known = device_identity(db, d)
    e = enrollment_for(db, d)
    if e is not None and not _trusted(e, known):
        # Sent from another installation: nothing of it counts (like the PC's own "Change details").
        e.install_code_id, e.branch_id, e.room_id = None, None, None
        e.consent_at = e.consent_by = e.consent_version = None
        e.identity_hash = known
        e.source = ADMIN_SOURCE
    before = db.get(Room, e.room_id) if e is not None and e.room_id is not None else None
    if room is not None and (before is None or before.id != room.id):
        changes["requested_room"] = {"from": room_label(before), "to": room_label(room)}
        if e is None:
            # A PC without Orbit Setup: the room needs a home. "Requested" stays when Orbit first saw the PC.
            e = Enrollment(
                device_key=d.device_key,
                hostname=d.hostname,
                identity_hash=known,
                source=ADMIN_SOURCE,
                created_at=d.created_at,
                updated_at=d.created_at,
            )
            db.add(e)
        e.branch_id, e.room_id = room.branch_id, room.id
        e.source = ADMIN_SOURCE
    if e is not None:
        for field in DETAIL_FIELDS:
            setattr(e, field, getattr(d, field) or ("" if field == "alias" else None))
        e.category_id = d.category_id
        e.device_id = d.id  # applied: the device has these values already
    return changes


@dataclass
class EnrollResult:
    enrollment: Enrollment
    device: Device | None
    state: str  # waiting | pending | approved
    counted: bool
    changed: list[str]


def enroll(
    db: Session,
    code: InstallCode | None,
    *,
    device_key: str,
    identity: str,
    hostname: str,
    room: Room,
    details: dict[str, str | None],
    consent_name: str,
    now: datetime,
    category: DeviceCategory | None = None,
) -> EnrollResult:
    """Record what Orbit Setup sent (the caller checked the code, the room and the fields). identity = the SHA-256 of
    the PC's update identity (identity_hash). A device Orbit knows must have this identity, or gets it now when it has
    none yet (the install code vouches for that first claim); for a PC Orbit hasn't seen yet, an enrollment sent with
    another identity is never replaced. Raises IdentityMismatchError before anything changes (no use counted), and
    IdentityInUseError when the identity already belongs to another device with another key (a copied PC, L10).
    Counts one use of the code in one UPDATE, unless this PC already enrolled with it. Flushes; the caller commits (a
    concurrent first enroll of the same PC raises IntegrityError here: roll back and call again).
    code None: the install code switch is off and Setup sent no valid code. Nothing is counted; a first claim of a
    pending device's identity is trust on first use, like the updater's first check; an approved device must already
    have this identity (403 agent_identity_unknown while it has none)."""
    e = find_enrollment(db, device_key)
    found = find_device(db, device_key)
    target = found if enrollable(found) else None
    known = device_identity(db, target) if target is not None else (e.identity_hash if e is not None else None)
    if known is not None and not same_identity(known, identity):
        raise IdentityMismatchError(target, e)
    if code is None and target is not None and target.state == "approved" and known is None:
        # Nothing vouches for a first claim on a PC IT already approved: its updater claims the identity first.
        raise SetupError(403, "agent_identity_unknown", NO_CODE_IDENTITY_UNKNOWN)
    if target is None or known is None:
        other = identity_owner(db, identity, device_key, target.id if target is not None else None)
        if other is not None:
            raise IdentityInUseError(target, other)
    counted = code is not None and (e is None or e.install_code_id != code.id)
    if code is not None and counted:
        res = db.execute(
            update(InstallCode)
            .where(
                InstallCode.id == code.id,
                InstallCode.uses < InstallCode.max_uses,
                InstallCode.revoked == false(),
            )
            .values(uses=InstallCode.uses + 1, last_used_at=now)
            .execution_options(synchronize_session=False)
        )
        if getattr(res, "rowcount", 0) != 1:
            raise SetupError(403, "code_used_up", CODE_USED_UP)
    elif code is not None:
        code.last_used_at = now
    if e is None:
        e = Enrollment(device_key=device_key, created_at=now)
        db.add(e)
    e.install_code_id = code.id if code is not None else None
    e.hostname = hostname
    e.branch_id, e.room_id = room.branch_id, room.id
    for field in DETAIL_FIELDS:
        setattr(e, field, details.get(field) or ("" if field == "alias" else None))
    e.category_id = category.id if category is not None else None  # none chosen: the device keeps its own
    e.consent_at, e.consent_by, e.consent_version = now, consent_name, CONSENT_VERSION
    e.source = "setup"
    e.identity_hash = identity
    e.updated_at = now
    e.device_id = None  # a new enrollment: applied again (below, or by the sync / approval)
    if target is not None and known is None:
        claim_identity(db, target, identity)
    db.flush()
    state, changed = apply_enrollment(e, target)
    db.flush()
    if code is not None:
        db.refresh(code)
    return EnrollResult(e, target if state != "waiting" else None, state, counted, changed)


# ---------------------------------------------------------------------------------------------- the PC's own edit

PC_ACTOR = "Changed on the PC"


ROOM_REQUEST_EVENT = "room_change_requested"


def room_request(db: Session, d: Device) -> Room | None:
    """An approved device: the room a local admin asked for on the PC that IT has not moved it to (yet)."""
    if d.state != "approved":
        return None
    e = enrollment_for(db, d)
    if e is None or e.source != "pc" or e.room_id is None or e.room_id == d.room_id:
        return None
    return db.get(Room, e.room_id)


def pc_details(db: Session, d: Device) -> dict[str, Any]:
    """GET /agent/details: the PC's details (pending: the requested room; approved: its room, plus a room change asked
    on the PC that IT has not made yet), and every branch with rooms."""
    branch_id, room_id = (d.room.branch_id, d.room_id) if d.room is not None else (None, None)
    asked = room_request(db, d)
    if d.state == "pending":
        room = requested_room(db, d)
        branch_id, room_id = (room.branch_id, room.id) if room is not None else (None, None)
    return {
        "device_id": d.id,
        "hostname": d.hostname,
        "state": d.state,
        "alias": d.alias,
        "assigned_user": d.assigned_user,
        "department": d.department,
        "asset_tag": d.asset_tag,
        "notes": d.notes,
        "branch_id": branch_id,
        "room_id": room_id,
        "requested_branch_id": asked.branch_id if asked is not None else None,
        "requested_room_id": asked.id if asked is not None else None,
        "branches": branches_out(all_rooms(db)),
        "consent": consent_of(d),
        "limits": dict(LIMITS),
        "category_id": d.category_id,
        "categories": dc.setup_list(db),
    }


def pc_update(
    db: Session,
    d: Device,
    details: dict[str, str | None],
    room: Room | None,
    now: datetime,
    category: DeviceCategory | None = None,
    category_set: bool = False,
) -> dict[str, dict[str, Any]]:
    """POST /agent/details: a Windows administrator on the PC changed its details (the caller checked the PC's
    identity). The four optional details are replaced; `room` None keeps the room. Pending: the request changes.
    Approved: the device never moves from the PC (B1): another room becomes a request (kept on the enrollment, shown
    on the device page, one info event); the PC's own room withdraws a request. category_set: the tray sent a category
    (newer trays; `category` None = no category): it is the device's at once, like the other details (the caller
    refuses one that would take "protected during market hours" away from an approved device: dc.pc_locked). Returns
    {field: {from, to}} for the audit entry. The caller commits."""
    changes: dict[str, dict[str, Any]] = {}
    for field in DETAIL_FIELDS:
        new = details.get(field)
        old = getattr(d, field)
        if (old or None) != new:
            changes[field] = {"from": old, "to": new}
            setattr(d, field, new)
    if category_set:
        moved = dc.set_category(db, d, category, dc.PC_ACTOR)
        if moved is not None:
            changes["category"] = moved
    known = device_identity(db, d)
    e = enrollment_for(db, d)
    if e is None:
        e = Enrollment(device_key=d.device_key, hostname=d.hostname, created_at=now, source="pc")
        db.add(e)
    elif not _trusted(e, known):
        # Sent from another installation: nothing of it counts (its room, code and consent); this PC starts anew.
        e.install_code_id, e.branch_id, e.room_id, e.source = None, None, None, "pc"
        e.consent_at = e.consent_by = e.consent_version = None
    e.identity_hash = known
    for field in DETAIL_FIELDS:
        setattr(e, field, getattr(d, field) or ("" if field == "alias" else None))
    e.category_id = d.category_id
    if d.state == "pending":
        old_room = db.get(Room, e.room_id) if e.room_id is not None else None
        if room is not None and (old_room is None or old_room.id != room.id):
            changes["requested_room"] = {"from": room_label(old_room), "to": room_label(room)}
            e.branch_id, e.room_id = room.branch_id, room.id
            e.source = "pc"  # the room is now chosen on the PC (every room is offered there)
    else:
        before = room_request(db, d)
        if room is not None and d.room_id != room.id:
            e.branch_id, e.room_id = room.branch_id, room.id
            if before is None or before.id != room.id:
                changes["requested_room"] = {"from": room_label(before), "to": room_label(room)}
                name = d.alias or d.hostname
                db.add(
                    Event(
                        severity="info",
                        kind=ROOM_REQUEST_EVENT,
                        title=(
                            f"Room change requested on the PC: {name} from {room_label(d.room) or 'no room'} "
                            f"to {room_label(room)}. Move it on the dashboard to approve."
                        )[:255],
                        device_id=d.id,
                        room_id=d.room_id,
                    )
                )
        elif room is not None:
            if before is not None:
                changes["requested_room"] = {"from": room_label(before), "to": None}
            e.branch_id, e.room_id = room.branch_id, room.id
        e.source = "pc"
    e.hostname = d.hostname
    e.updated_at = now
    e.device_id = d.id  # the device has these values already
    return changes


# ---------------------------------------------------------------------------------------------- settings

PUBLIC_URL_KEY = "setup.public_url"
MAX_PUBLIC_URL = 200
_PUBLIC_URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(:\d{1,5})?(/[^\s#?]*)?$")


def public_url(db: Session) -> str | None:
    """The public download page (e.g. https://orbit-setup.vercel.app), set by a super admin; None when unset."""
    row = db.get(AppSetting, PUBLIC_URL_KEY)
    value = row.value if row is not None else None
    return value if isinstance(value, str) and value else None


def clean_public_url(value: str | None) -> str | None:
    text = (value or "").strip().rstrip("/")
    if not text:
        return None
    if len(text) > MAX_PUBLIC_URL or not _PUBLIC_URL_RE.match(text):
        raise SetupError(
            422, "validation_error", "public_url: an https:// address, e.g. https://orbit-setup.vercel.app"
        )
    return text


def set_public_url(db: Session, value: str | None, user: User) -> None:
    row = db.get(AppSetting, PUBLIC_URL_KEY)
    if row is None:
        row = AppSetting(key=PUBLIC_URL_KEY)
        db.add(row)
    row.value = value
    row.updated_by = user.username
    row.updated_at = utcnow()
    db.flush()


# The install code switch (Admin > Install codes, super admins after "Confirm it's you"). On (the default): Orbit Setup
# needs a valid code for the setup information, the installer package and enroll. Off: Setup goes without one: every
# branch and room is offered, the PC lands on Pending with its details, and nothing works on it until an admin approves
# it. A valid code still works when off (it preselects its branch / room and counts its use); a missing, unknown,
# expired or used-up one is ignored, so Orbit Setup 0.2.x (it always sends what was typed) keeps working.
REQUIRE_CODE_KEY = "setup.require_code"
CODE_OFF_EVENT = "setup_code_off"
CODE_REQUIRED = "This Orbit server asks for an install code. Type the code IT gave you, or ask IT for one."
NO_CODE_IDENTITY_UNKNOWN = (
    "This PC is already approved on the Orbit dashboard, and Orbit can't check yet that these details come from it. "
    "Wait about 15 minutes (until Orbit on this PC has checked in), then run Orbit Setup again."
)
OPEN_PACKAGES = (60, 600.0)  # installer package downloads without a code (the switch is off), all PCs together


def require_code(db: Session) -> bool:
    """Orbit Setup asks for an install code (the default)."""
    return get_setting(db, REQUIRE_CODE_KEY) is not False


def set_require_code(db: Session, value: bool, user: User, now: datetime) -> None:
    """Turn the switch on or off (the caller checked the user, audits and commits). Off raises one warning event."""
    set_setting(db, REQUIRE_CODE_KEY, value, user)
    if value:
        return
    db.add(
        Event(
            at=now,
            severity="warning",
            kind=CODE_OFF_EVENT,
            title=(
                f"Orbit Setup no longer asks for an install code (turned off by {user.username}). Anyone on the office "
                "network can add a PC to Pending; nothing works on it until an admin approves it."
            )[:255],
        )
    )
    db.flush()


# ---------------------------------------------------------------------------------------------- Orbit Setup.exe

SETUP_EXE_NAME = "Orbit Setup.exe"
SETUP_EXE_RE = re.compile(r"^Orbit[- ]Setup(?:[- ](\d{1,4}\.\d{1,4}\.\d{1,6}))?\.exe$", re.IGNORECASE)
MAX_SETUP_EXE_BYTES = 100 * 1024 * 1024
SETUP_EXE_MISSING = (
    "Orbit Setup is not on this Orbit server yet. Ask IT: the operator puts Orbit-Setup.exe next to the installer zip."
)


@dataclass(frozen=True)
class SetupExe:
    path: Path
    version: str | None
    size_bytes: int
    sha256: str
    built_at: datetime


def latest_setup_exe(folder: str | Path) -> SetupExe | None:
    """The newest Orbit-Setup*.exe in the installer folder: the highest version in the name, then the newest file."""
    try:
        entries = list(Path(folder).iterdir())
    except OSError:
        return None
    found: list[tuple[tuple[tuple[int, int, int], float], SetupExe]] = []
    for p in entries:
        m = SETUP_EXE_RE.match(p.name)
        if m is None:
            continue
        try:
            if not p.is_file():
                continue
            st = p.stat()
            if st.st_size <= 0 or st.st_size > MAX_SETUP_EXE_BYTES:
                continue
            version = m.group(1)
            info = SetupExe(
                path=p,
                version=version,
                size_bytes=st.st_size,
                sha256=_file_sha256(p, st.st_size, st.st_mtime_ns),
                built_at=datetime.fromtimestamp(st.st_mtime, UTC).replace(microsecond=0),
            )
        except OSError:
            continue
        found.append((((parse_version(version) or (0, 0, 0)), st.st_mtime), info))
    if not found:
        return None
    found.sort(key=lambda x: x[0], reverse=True)
    return found[0][1]


# ---------------------------------------------------------------------------------------------- rate limits


class SetupLimiter(RateLimiter):
    """RateLimiter plus a look without counting (while the wrong-code budget is used up, wrong codes wait)."""

    def blocked(self, key: str, limit: int, window_seconds: float) -> int:
        now = time.monotonic()
        with self._lock:
            q = self._hits.get(key)
            if not q:
                return 0
            while q and now - q[0] >= window_seconds:
                q.popleft()
            if len(q) >= limit:
                return max(1, int(window_seconds - (now - q[0])) + 1)
            return 0


WRONG_GLOBAL = (30, 600.0)  # wrong codes from all PCs together; then wrong codes wait (valid ones still work)
WRONG_SAME = (5, 600.0)  # the same wrong code again (a PC retrying a typo doesn't use up the global budget)
PER_CODE = (300, 600.0)  # calls with one valid code (info, package, enroll)
ALL_CALLS = (600, 60.0)  # every Orbit Setup call: with 40-bit codes, guessing one takes centuries at this rate
PACKAGE_PER_USE = 3  # package downloads per code: max_uses times this, over the code's life (InstallCode.downloads)
EXE_DOWNLOADS = (120, 600.0)  # Orbit Setup.exe downloads in total
PC_DETAILS = (20, 600.0)  # the tray's GET / POST /agent/details per device key

GUESSING_EVENT = "setup_code_guessing"
GUESSING_EVENT_EVERY = timedelta(hours=1)


def note_code_guessing(db: Session, now: datetime) -> bool:
    """The wrong-code budget was just used up: one warning event for the Overview, at most once an hour. Commits
    (the request that triggers it fails). True when an event was added."""
    since = now - GUESSING_EVENT_EVERY
    if db.scalar(select(Event.id).where(Event.kind == GUESSING_EVENT, Event.at >= since).limit(1)) is not None:
        return False
    minutes = int(WRONG_GLOBAL[1] // 60)
    db.add(
        Event(
            at=now,
            severity="warning",
            kind=GUESSING_EVENT,
            title=(
                f"Orbit Setup: {WRONG_GLOBAL[0]} wrong install codes in {minutes} minutes. Someone may be guessing "
                "codes; wrong codes now wait, valid codes still work."
            ),
        )
    )
    db.commit()
    return True


def count_download(db: Session, code: InstallCode) -> bool:
    """One more installer download with this code, in one UPDATE, unless it already had max_uses x PACKAGE_PER_USE
    (counted in the database, so a restart or deploy doesn't reset it). The caller commits."""
    res = db.execute(
        update(InstallCode)
        .where(InstallCode.id == code.id, InstallCode.downloads < InstallCode.max_uses * PACKAGE_PER_USE)
        .values(downloads=InstallCode.downloads + 1)
        .execution_options(synchronize_session=False)
    )
    return getattr(res, "rowcount", 0) == 1


_limiter_lock = threading.Lock()


def limiter_for(state: Any) -> SetupLimiter:
    """The app's Orbit Setup limiter (made on first use)."""
    lim = getattr(state, "setup_limiter", None)
    if lim is None:
        with _limiter_lock:
            lim = getattr(state, "setup_limiter", None)
            if lim is None:
                lim = SetupLimiter()
                state.setup_limiter = lim
    return lim  # type: ignore[no-any-return]


# ---------------------------------------------------------------------------------------------- room / branch deletes


def forget_rooms(db: Session, room_ids: Iterable[int], branch_id: int | None = None) -> None:
    """Before rooms (or a branch) are deleted: codes and enrollments stop pointing at them (foreign keys)."""
    ids = list(room_ids)
    if ids:
        db.execute(update(InstallCode).where(InstallCode.room_id.in_(ids)).values(room_id=None))
        db.execute(update(Enrollment).where(Enrollment.room_id.in_(ids)).values(room_id=None))
    if branch_id is not None:
        db.execute(update(InstallCode).where(InstallCode.branch_id == branch_id).values(branch_id=None))
        db.execute(update(Enrollment).where(Enrollment.branch_id == branch_id).values(branch_id=None))


# ---------------------------------------------------------------------------------------------- demo data

DEMO_CODE = "DEM0RB1T"  # demo mode only: "DEM-0RB-1T" works with the demo data


def seed_demo(db: Session, now: datetime | None = None) -> None:
    """Demo mode: an install code, a pending PC that came through Orbit Setup (details, consent, requested room) and
    a few approved PCs whose users agreed at install. Runs once (no install codes yet); no random draws."""
    if db.scalar(select(InstallCode.id).limit(1)) is not None:
        return
    now = now or utcnow()
    admin = db.scalar(select(User.username).where(User.role == "super_admin").order_by(User.id)) or "admin"
    rooms = {(r.branch.code, r.code): r for r in db.scalars(select(Room).options(joinedload(Room.branch))).all()}
    head = rooms.get(("HO", "R2"))
    code = InstallCode(
        code_hash=hash_code(DEMO_CODE),
        hint=code_hint(DEMO_CODE),
        label="New PCs in Head Office",
        branch_id=head.branch_id if head is not None else None,
        max_uses=20,
        uses=0,
        expires_at=now + timedelta(days=7),
        created_by=admin,
        created_at=now - timedelta(hours=3),
    )
    db.add(code)
    db.flush()
    people = [
        # hostname, room, alias, user, department, asset tag, pending
        ("DESKTOP-7GH2K1Q", ("HO", "R2"), "Sales desk 26", "Neha Verma", "Sales", "HO-AST-0426", True),
        ("HO-R2-PC03", ("HO", "R2"), "Sales desk 3", "Rahul Mehta", "Sales", "HO-AST-0203", False),
        ("HO-R3-PC05", ("HO", "R3"), "IT bench", "Sujeet Kumar", "IT", "HO-AST-0305", False),
        ("BR1-R1-PC02", ("BR1", "R1"), "Billing counter 2", "Anita Rao", "Billing", "BR1-AST-0102", False),
    ]
    for hostname, room_key, alias, person, dept, tag, pending in people:
        d = db.scalar(select(Device).where(Device.hostname == hostname, Device.state != "retired"))
        room = rooms.get(room_key)
        if d is None or room is None or (d.state == "pending") != pending:
            continue
        at = now - timedelta(hours=2) if pending else now - timedelta(days=12)
        e = Enrollment(
            device_key=d.device_key,
            install_code_id=code.id if pending else None,
            hostname=d.hostname,
            alias=alias,
            branch_id=room.branch_id,
            room_id=room.id,
            assigned_user=person,
            department=dept,
            asset_tag=tag,
            consent_at=at,
            consent_by=person,
            consent_version=CONSENT_VERSION,
            source="setup",
            created_at=at,
            updated_at=at,
        )
        db.add(e)
        db.flush()
        _apply(e, d, only_empty=False)
        # The access history (app/access_history.py): the request, and the approval of the approved PCs.
        access_history.record(
            db,
            "requested",
            device=d,
            code=code if pending else None,
            agent_version=d.agent_version or "0.2.6",
            setup_version="0.2.6",
            actor=access_history.SETUP_ACTOR,
            note=room_label(room),
            at=at,
        )
        if not pending:
            access_history.record(
                db, "approved", device=d, actor=admin, note=room_label(room), at=at + timedelta(minutes=25)
            )
        if pending:
            code.uses += 1
            code.last_used_at = at
    db.flush()
