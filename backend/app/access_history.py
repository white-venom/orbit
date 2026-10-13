"""A device's lifetime access history (T2, migration 0027): every request to join Orbit and every admin decision on
it, kept for good (models.DeviceAccessHistory).

Written at:
- Orbit Setup's enroll (routers/setup.py): `requested` the first time a PC asks, `rejoined` when it asked before (Setup
  run again, a reinstall, a PC that was retired or deleted for good), with the install code's name, the agent and
  Setup versions and the address the request came from;
- the Zabbix sync (providers/zabbix.py): `requested` when a new agent device shows up without an Orbit Setup request
  (the installer zip, an older Setup), `rejoined` when a retired device's agent reports again;
- the dashboard (routers/devices.py): `approved` (one, several, or the server's placement rule), `rejected` (a
  waiting device retired, or a scan-found device ignored), `retired`, `restored` (an ignored device back on Pending),
  `purged` ("Delete for good") and `added` (a device added by hand), with the user's name.

Rows are never changed or deleted. "Delete for good" clears their device_id (device_purge.py) and keeps the
hostname and device_key, so a PC that joins again later shows its whole past: a device's history is found by its id
and by its device keys (its own, and the one its Orbit Setup request was sent with).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models import Device, DeviceAccessHistory, InstallCode
from .timeutil import utcnow

EVENTS = ("requested", "rejoined", "approved", "rejected", "retired", "restored", "purged", "added")
REQUEST_EVENTS = ("requested", "rejoined")

SETUP_ACTOR = "Orbit Setup"
AGENT_ACTOR = "Orbit agent"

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
    """Add one history row (the caller commits). device_key / hostname default to the device's."""
    if event not in EVENTS:
        raise ValueError(f"unknown access history event: {event}")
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


def record_many(db: Session, event: str, devices: Iterable[Device], **kw: Any) -> None:
    for d in devices:
        record(db, event, device=d, **kw)


def has_rows(db: Session, device_id: int) -> bool:
    return (
        db.scalar(select(DeviceAccessHistory.id).where(DeviceAccessHistory.device_id == device_id).limit(1)) is not None
    )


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
    """The device's own key and the key its Orbit Setup request was sent with (the installer may spell it without
    some characters, app/setup.py find_enrollment)."""
    from .setup import enrollment_for

    keys = {d.device_key}
    e = enrollment_for(db, d)
    if e is not None and e.device_key:
        keys.add(e.device_key)
    return {k for k in keys if k}


def for_device(db: Session, d: Device, limit: int = 500) -> list[DeviceAccessHistory]:
    """The device's history, newest first: rows with its id, and rows with its device keys (from before a purge, or a
    request sent while Orbit did not know the PC yet)."""
    keys = _keys_for(db, d)
    cond = or_(DeviceAccessHistory.device_id == d.id, DeviceAccessHistory.device_key.in_(keys))
    return list(
        db.scalars(
            select(DeviceAccessHistory)
            .where(cond)
            .order_by(DeviceAccessHistory.at.desc(), DeviceAccessHistory.id.desc())
            .limit(limit)
        ).all()
    )


def latest_requests(db: Session, devices: list[Device]) -> dict[int, DeviceAccessHistory]:
    """Device id → its newest request (requested / rejoined), by id or device key. Devices without one are left out."""
    if not devices:
        return {}
    from .agent_updates import sanitize_key

    ids = {d.id for d in devices}
    by_key = {d.device_key: d.id for d in devices if d.device_key}
    # The installer may spell a key without some characters (app/setup.py find_enrollment): match that spelling too.
    by_clean = {sanitize_key(k): did for k, did in by_key.items() if sanitize_key(k)}
    rows = db.scalars(
        select(DeviceAccessHistory)
        .where(
            DeviceAccessHistory.event.in_(REQUEST_EVENTS),
            or_(
                DeviceAccessHistory.device_id.in_(ids),
                DeviceAccessHistory.device_id.is_(None),  # sent before Orbit knew the PC (or from before a purge)
            ),
        )
        .order_by(DeviceAccessHistory.at, DeviceAccessHistory.id)
    ).all()
    out: dict[int, DeviceAccessHistory] = {}
    for r in rows:  # oldest first, so the newest wins
        if r.device_id in ids:
            did: int | None = r.device_id
        else:
            did = by_key.get(r.device_key) or by_clean.get(sanitize_key(r.device_key))
        if did is not None:
            out[did] = r
    return out
