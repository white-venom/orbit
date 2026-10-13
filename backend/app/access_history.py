"""A device's lifetime access history (T2, migration 0027): every request to join Orbit, every decision on it and every
change Orbit makes by itself, kept for good (models.DeviceAccessHistory).

Written at:
- Orbit Setup's enroll (routers/setup.py): `requested` the first time a PC asks, `rejoined` when it asked before (Setup
  run again, a reinstall, a PC that was retired or deleted for good), `setup_rerun` when the PC is already approved,
  with the install code's name, the agent and Setup versions and the address the request came from;
- the Zabbix sync (providers/zabbix.py): `requested` when a new agent device shows up without an Orbit Setup request
  (the installer zip, an older Setup), `rejoined` when a retired device's agent reports again;
- the dashboard (routers/devices.py): `approved` (one, several, or the server's placement rule), `rejected` (a
  waiting device retired, or a scan-found device ignored), `retired`, `restored` (an ignored device back on Pending),
  `purged` ("Delete for good") and `added` (a device added by hand), with the user's name;
- Orbit by itself (actor AUTO_ACTOR, the reason in the note): an RDP-connected PC record found, brought back, approved
  by the placement rule or merged into the PC's agent device (rdp_clients.py); a device found by the network scan,
  found again, or retired when it is gone or now belongs to a known device (discovery.py).

Rows are never changed or deleted. "Delete for good" and the discovery clean-up clear their device_id (the device row
goes) and keep the hostname and device_key. A device's history is the rows with its id, plus rows whose device was
deleted (device_id null) with one of its stable keys (its own, and the one its Orbit Setup request was sent with), so a
PC that joins again later shows its whole past. Keys that another device can get later are never matched that way:
SCAN-<ip|mac> (scan finds), RDP-<name> (RDP-connected PC records) and the ZABBIX-<host> placeholder.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from .models import Device, DeviceAccessHistory, InstallCode
from .timeutil import utcnow

EVENTS = (
    "requested",
    "rejoined",
    "setup_rerun",
    "found",
    "approved",
    "rejected",
    "retired",
    "restored",
    "purged",
    "added",
)
REQUEST_EVENTS = ("requested", "rejoined")

SETUP_ACTOR = "Orbit Setup"
AGENT_ACTOR = "Orbit agent"
AUTO_ACTOR = "Orbit (automatic)"  # a change Orbit made by itself; the dashboard says "Automatic"

# Keys another device can get later (an address, a client name, a host name placeholder).
UNSTABLE_KEY_PREFIXES = ("SCAN-", "RDP-", "ZABBIX-")

# "1.2.3" (also "1.2" and "1.2.3.4"); anything else a PC sends is not kept.
_VERSION_RE = re.compile(r"^\d{1,4}(?:\.\d{1,6}){1,3}$")
# Orbit Setup's User-Agent: "OrbitSetup/0.4.0" (Windows) or "OrbitLinuxSetup/0.1.0" (Linux).
_SETUP_UA_RE = re.compile(r"\bOrbit(?:Linux)?Setup/(\d{1,4}(?:\.\d{1,6}){1,3})\b")


def clean_version(value: str | None) -> str | None:
    """A version as a PC sent it, when it looks like one ("0.3.2"); else None."""
    text = (value or "").strip()
    return text if _VERSION_RE.match(text) else None


def setup_version_from(user_agent: str | None) -> str | None:
    """Orbit Setup's version from its User-Agent header, when it names one."""
    m = _SETUP_UA_RE.search(user_agent or "")
    return m.group(1) if m else None


def code_label(code: InstallCode | None) -> str | None:
    """The install code's name for the history (never the code itself). "" (no name given) is kept as "Unnamed code"."""
    if code is None:
        return None
    return (code.label or "").strip()[:120] or "Unnamed code"


def stable_key(key: str | None) -> bool:
    """A device key that stays with one device for good (not SCAN-, RDP- or the ZABBIX- placeholder)."""
    return bool(key) and not str(key).upper().startswith(UNSTABLE_KEY_PREFIXES)


def record(
    db: Session,
    event: str,
    *,
    device: Device | None = None,
    device_key: str | None = None,
    hostname: str | None = None,
    code: InstallCode | None = None,
    agent_version: str | None = None,
    setup_version: str | None = None,
    source_ip: str | None = None,
    actor: str | None = None,
    note: str | None = None,
    at: datetime | None = None,
) -> DeviceAccessHistory:
    """Add one history row (the caller commits). device_key / hostname default to the device's. A device that is not
    flushed yet (no id) is flushed first, so the row carries its id."""
    if event not in EVENTS:
        raise ValueError(f"unknown access history event: {event}")
    if device is not None and device.id is None:
        from sqlalchemy.orm import object_session

        s = object_session(device)
        if s is not None:
            s.flush()
    row = DeviceAccessHistory(
        at=at or utcnow(),
        device_id=device.id if device is not None else None,
        device_key=(
            (device_key if device_key is not None else (device.device_key if device is not None else "")) or ""
        )[:128],
        hostname=((hostname if hostname is not None else (device.hostname if device is not None else "")) or "")[:128],
        event=event,
        install_code_id=code.id if code is not None else None,
        install_code_label=code_label(code),
        agent_version=clean_version(agent_version),
        setup_version=clean_version(setup_version),
        source_ip=(source_ip or None) and source_ip[:64],
        actor=(actor or None) and actor[:120],
        note=(note or None) and note[:255],
        backfilled=False,
    )
    db.add(row)
    return row


def record_auto(db: Session, event: str, device: Device, note: str, **kw: Any) -> DeviceAccessHistory:
    """A change Orbit made by itself (AUTO_ACTOR), with its reason."""
    return record(db, event, device=device, actor=AUTO_ACTOR, note=note, **kw)


def has_request(db: Session, device_id: int) -> bool:
    """The device has a request row (requested / rejoined) of its own."""
    q = select(DeviceAccessHistory.id).where(
        DeviceAccessHistory.device_id == device_id, DeviceAccessHistory.event.in_(REQUEST_EVENTS)
    )
    return db.scalar(q.limit(1)) is not None


def asked_before(db: Session, device_key: str | None) -> bool:
    """An Orbit Setup request now is a "rejoined" one: this PC sent one before (an enrollment, or an Orbit Setup row
    in its history), or it was retired, turned down or deleted for good since it first joined."""
    from .setup import find_enrollment

    if not device_key:
        return False
    if find_enrollment(db, device_key) is not None:
        return True
    if db.scalar(select(Device.id).where(Device.device_key == device_key, Device.state == "retired").limit(1)):
        return True
    earlier = select(DeviceAccessHistory.id).where(
        DeviceAccessHistory.device_key == device_key,
        or_(
            DeviceAccessHistory.event.in_(("retired", "rejected", "purged")),
            DeviceAccessHistory.actor == SETUP_ACTOR,
        ),
    )
    return db.scalar(earlier.limit(1)) is not None


def _keys_for(db: Session, d: Device) -> set[str]:
    """The device's stable keys: its own and the one its Orbit Setup request was sent with (the installer may spell it
    without some characters, app/setup.py find_enrollment)."""
    from .setup import enrollment_for

    keys = {d.device_key}
    e = enrollment_for(db, d)
    if e is not None and e.device_key:
        keys.add(e.device_key)
    return {k for k in keys if stable_key(k)}


def _condition(db: Session, d: Device) -> Any:
    """Rows of the device: its id, or no id any more (its device was deleted) with one of its stable keys."""
    keys = _keys_for(db, d)
    own = DeviceAccessHistory.device_id == d.id
    if not keys:
        return own
    return or_(own, and_(DeviceAccessHistory.device_id.is_(None), DeviceAccessHistory.device_key.in_(keys)))


def for_device(db: Session, d: Device, limit: int = 500) -> tuple[list[DeviceAccessHistory], int]:
    """The device's history, newest first (at most `limit` rows), and how many rows it has in all."""
    cond = _condition(db, d)
    rows = list(
        db.scalars(
            select(DeviceAccessHistory)
            .where(cond)
            .order_by(DeviceAccessHistory.at.desc(), DeviceAccessHistory.id.desc())
            .limit(limit)
        ).all()
    )
    total = db.scalar(select(func.count()).select_from(DeviceAccessHistory).where(cond)) or 0
    return rows, int(total)


def latest_requests(db: Session, devices: list[Device]) -> dict[int, DeviceAccessHistory]:
    """Device id → its newest request (requested / rejoined): rows with its id, or without an id (sent before Orbit
    knew the PC, or from before a delete) with one of its stable keys. Devices without one are left out. One query
    for the history, whatever its size."""
    if not devices:
        return {}
    from .setup import enrollments_for

    ids = {d.id for d in devices}
    owner: dict[str, int] = {d.device_key: d.id for d in devices if stable_key(d.device_key)}
    # The key the PC's Orbit Setup request was sent with (the installer may spell it without some characters).
    for did, e in enrollments_for(db, [d for d in devices if d.discovered_by == "agent"]).items():
        if stable_key(e.device_key):
            owner.setdefault(e.device_key, did)
    cond = DeviceAccessHistory.device_id.in_(ids)
    if owner:
        cond = or_(cond, and_(DeviceAccessHistory.device_id.is_(None), DeviceAccessHistory.device_key.in_(list(owner))))
    rows = db.scalars(
        select(DeviceAccessHistory)
        .where(DeviceAccessHistory.event.in_(REQUEST_EVENTS), cond)
        .order_by(DeviceAccessHistory.at, DeviceAccessHistory.id)
    ).all()
    out: dict[int, DeviceAccessHistory] = {}
    for r in rows:  # oldest first, so the newest wins
        did = r.device_id if r.device_id in ids else owner.get(r.device_key)
        if did is not None:
            out[did] = r
    return out


def forget_devices(db: Session, device_ids: Iterable[int]) -> int:
    """Before device rows are deleted (purge, discovery clean-up): their history stays, without the device id."""
    from sqlalchemy import update

    ids = list(device_ids)
    if not ids:
        return 0
    res = db.execute(
        update(DeviceAccessHistory)
        .where(DeviceAccessHistory.device_id.in_(ids))
        .values(device_id=None)
        .execution_options(synchronize_session=False)
    )
    return int(getattr(res, "rowcount", 0) or 0)
