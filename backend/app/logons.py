"""Login history (req 24): labels, response builder and de-duplicating storage of logon events."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .models import Device, LogonEvent, Room
from .providers.base import LiveLogon, Provider
from .schemas import LogonEventOut

LOGON_EVENTS = ("logon", "logoff", "failed", "lock", "unlock")
# Windows logon types kept by the agent (4624 LogonType), in plain English.
LOGON_TYPE_LABELS: dict[int, str] = {2: "Console", 7: "Unlock", 10: "Remote Desktop", 11: "Cached"}


def logon_type_label(logon_type: int | None) -> str | None:
    if logon_type is None:
        return None
    return LOGON_TYPE_LABELS.get(logon_type, f"Type {logon_type}")


def logon_query() -> Any:
    return select(LogonEvent).options(joinedload(LogonEvent.device).joinedload(Device.room).joinedload(Room.branch))


def logon_out(row: LogonEvent) -> LogonEventOut:
    device = row.device
    room = device.room if device else None
    return LogonEventOut(
        id=row.id,
        at=row.at,
        event=row.event,  # type: ignore[arg-type]
        username=row.username,
        domain=row.domain,
        logon_type=row.logon_type,
        logon_type_label=logon_type_label(row.logon_type),
        source_ip=row.source_ip,
        source_host=row.source_host,
        device_id=row.device_id,
        hostname=device.hostname if device else "",
        branch_name=room.branch.name if room else None,
        room_name=room.name if room else None,
    )


def _key(at: Any, event: str, username: str, logon_id: str) -> tuple[int, str, str, str]:
    return (int(at.timestamp()), event, username, logon_id)


def store_logons(db: Session, device_id: int, events: Iterable[LiveLogon]) -> int:
    """Insert events that are not stored yet. De-dup key: (device, at, event, username, logon_id)."""
    batch: dict[tuple[int, str, str, str], LiveLogon] = {}
    for e in events:
        if e.event not in LOGON_EVENTS or not e.username:
            continue
        e.username = e.username[:128]
        e.logon_id = (e.logon_id or "")[:32]
        batch.setdefault(_key(e.at, e.event, e.username, e.logon_id), e)
    if not batch:
        return 0
    ats = [e.at for e in batch.values()]
    existing = {
        _key(at, ev, user, lid)
        for at, ev, user, lid in db.execute(
            select(LogonEvent.at, LogonEvent.event, LogonEvent.username, LogonEvent.logon_id).where(
                LogonEvent.device_id == device_id, LogonEvent.at >= min(ats), LogonEvent.at <= max(ats)
            )
        ).tuples()
    }
    added = 0
    for key, e in batch.items():
        if key in existing:
            continue
        db.add(
            LogonEvent(
                device_id=device_id,
                at=e.at,
                event=e.event,
                username=e.username,
                domain=(e.domain or None) and e.domain[:128],
                logon_type=e.logon_type,
                source_ip=(e.source_ip or None) and e.source_ip[:64],
                source_host=(e.source_host or None) and e.source_host[:128],
                logon_id=e.logon_id,
            )
        )
        added += 1
    return added


def sync_logons(db: Session, provider: Provider) -> int:
    """Pull new logon events from the provider into the DB (called from the live refresh)."""
    # Same device set as the live refresh, so the provider's item cache is shared.
    devices = list(db.scalars(select(Device).where(Device.state != "retired")).all())
    if not devices:
        return 0
    added = 0
    for device_id, events in provider.logon_events(devices).items():
        added += store_logons(db, device_id, events)
    if added:
        db.flush()
    return added
