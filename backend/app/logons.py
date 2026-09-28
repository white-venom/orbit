"""Login history (req 24): labels, response builder and de-duplicating storage of logon events.

What the list shows (the stored rows stay as the agent sent them):
- One row per (device, second, event, user, logon type). An administrator's Windows logon comes as two linked
  logon sessions (filtered + elevated token), so its logon / logoff arrive twice in the same second.
- An RDP reconnect: Windows checks the password with a new Remote Desktop logon (4624 type 10) and ends that
  logon session again right away (4634 type 10) when the user goes back into the existing session. The logon is
  shown once, flagged `reconnect`, and the matching logoff is left out.
- Source: Windows often puts the target machine's own name in WorkstationName, so a source host equal to the
  device itself is dropped; a source IP (or name) that belongs to a known device is shown as that device.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy import Integer, and_, cast, exists, func, not_, select
from sqlalchemy.orm import Session, aliased, joinedload

from .models import Device, LogonEvent, Room
from .providers.base import LiveLogon, Provider
from .schemas import LogonEventOut

LOGON_EVENTS = ("logon", "logoff", "failed", "lock", "unlock")
# Windows logon types kept by the agent (4624 LogonType), in plain English.
LOGON_TYPE_LABELS: dict[int, str] = {2: "Console", 7: "Unlock", 10: "Remote Desktop", 11: "Cached"}
REMOTE_DESKTOP = 10
# The check logon of an RDP reconnect ends within this many seconds.
RECONNECT_SECONDS = 2
NETBIOS_LEN = 15


def logon_type_label(logon_type: int | None) -> str | None:
    if logon_type is None:
        return None
    return LOGON_TYPE_LABELS.get(logon_type, f"Type {logon_type}")


def logon_query() -> Any:
    return select(LogonEvent).options(joinedload(LogonEvent.device).joinedload(Device.room).joinedload(Room.branch))


def _epoch(db: Session, col: Any) -> Any:
    """Seconds since 1970 of a UTC datetime column (SQLite and PostgreSQL)."""
    if db.get_bind().dialect.name == "sqlite":
        return cast(func.strftime("%s", col), Integer)
    return func.extract("epoch", col)


def visible_conditions(db: Session, conds: Sequence[Any]) -> list[Any]:
    """Extra WHERE conditions for a login list filtered by `conds`: one row per duplicate group and no check logoff
    of an RDP reconnect. Paging and totals stay correct because this runs in the database."""
    first = (
        select(func.min(LogonEvent.id))
        .where(*conds)
        .group_by(LogonEvent.device_id, LogonEvent.at, LogonEvent.event, LogonEvent.username, LogonEvent.logon_type)
        .correlate(None)
    )
    check = aliased(LogonEvent)
    gap = _epoch(db, LogonEvent.at) - _epoch(db, check.at)
    check_logon = exists().where(
        check.device_id == LogonEvent.device_id,
        check.username == LogonEvent.username,
        check.event == "logon",
        check.logon_type == REMOTE_DESKTOP,
        gap >= 0,
        gap <= RECONNECT_SECONDS,
    )
    reconnect_logoff = and_(LogonEvent.event == "logoff", LogonEvent.logon_type == REMOTE_DESKTOP, check_logon)
    return [LogonEvent.id.in_(first), not_(reconnect_logoff)]


def reconnect_ids(db: Session, rows: Sequence[LogonEvent]) -> set[int]:
    """Ids of the Remote Desktop logons in `rows` that were a reconnect (their logon session ended within 2 s)."""
    cand = [r for r in rows if r.event == "logon" and r.logon_type == REMOTE_DESKTOP]
    if not cand:
        return set()
    lo = min(r.at for r in cand)
    hi = max(r.at for r in cand)
    offs = db.execute(
        select(LogonEvent.device_id, LogonEvent.username, LogonEvent.at).where(
            LogonEvent.event == "logoff",
            LogonEvent.logon_type == REMOTE_DESKTOP,
            LogonEvent.device_id.in_({r.device_id for r in cand}),
            LogonEvent.at >= lo,
            LogonEvent.at <= hi + timedelta(seconds=RECONNECT_SECONDS),
        )
    ).all()
    ends: dict[tuple[int, str], list[Any]] = {}
    for dev, user, at in offs:
        ends.setdefault((dev, user), []).append(at)
    out: set[int] = set()
    for r in cand:
        for at in ends.get((r.device_id, r.username), []):
            if 0 <= (at - r.at).total_seconds() <= RECONNECT_SECONDS:
                out.add(r.id)
                break
    return out


def _same_host(a: str | None, b: str | None) -> bool:
    """Host names equal, also when one is the 15-character NetBIOS form of the other."""
    if not a or not b:
        return False
    x, y = a.strip().upper(), b.strip().upper()
    return x == y or (x[:NETBIOS_LEN] == y[:NETBIOS_LEN] and NETBIOS_LEN in (len(x), len(y)))


class SourceIndex:
    """Known devices by IP and host name, for the "Source" of logon events (one lookup per list)."""

    def __init__(self, db: Session, rows: Sequence[LogonEvent]) -> None:
        ips = {r.source_ip for r in rows if r.source_ip}
        names = {r.source_host.strip().upper() for r in rows if r.source_host}
        self.by_ip: dict[str, Device] = {}
        self.by_name: dict[str, Device] = {}
        if ips:
            per_ip: dict[str, list[Device]] = {}
            for d in db.scalars(select(Device).where(Device.primary_ip.in_(ips), Device.state != "retired")).all():
                per_ip.setdefault(str(d.primary_ip), []).append(d)
            for ip, found in per_ip.items():
                # An agent PC wins over an RDP-only record of the same IP; several agent PCs on one IP: not resolved.
                real = [d for d in found if d.discovered_by != "rdp"] or found
                if len(real) == 1:
                    self.by_ip[ip] = real[0]
        if names:
            keys = names | {n[:NETBIOS_LEN] for n in names}
            found = db.scalars(
                select(Device)
                .where(Device.state != "retired", func.upper(Device.hostname).in_(keys))
                .order_by(Device.id)
            ).all()
            for d in found:
                up = d.hostname.strip().upper()
                self.by_name.setdefault(up, d)
                self.by_name.setdefault(up[:NETBIOS_LEN], d)

    def resolve(self, row: LogonEvent) -> tuple[str | None, int | None]:
        """(source host to show, the source device's id) for one event."""
        own = row.device.hostname if row.device is not None else None
        host = row.source_host if row.source_host and not _same_host(row.source_host, own) else None
        if host:
            d = self.by_name.get(host.strip().upper())
            return host, d.id if d is not None and d.id != row.device_id else None
        d = self.by_ip.get(row.source_ip) if row.source_ip else None
        if d is not None and d.id != row.device_id:
            return d.hostname, d.id
        return None, None


def logon_out(row: LogonEvent, sources: SourceIndex | None = None, reconnect: bool = False) -> LogonEventOut:
    device = row.device
    room = device.room if device else None
    if sources is not None:
        source_host, source_device_id = sources.resolve(row)
    else:
        own = device.hostname if device else None
        source_host = row.source_host if not _same_host(row.source_host, own) else None
        source_device_id = None
    return LogonEventOut(
        id=row.id,
        at=row.at,
        event=row.event,  # type: ignore[arg-type]
        username=row.username,
        domain=row.domain,
        logon_type=row.logon_type,
        logon_type_label=logon_type_label(row.logon_type),
        source_ip=row.source_ip,
        source_host=source_host,
        source_device_id=source_device_id,
        reconnect=reconnect,
        device_id=row.device_id,
        hostname=device.hostname if device else "",
        branch_name=room.branch.name if room else None,
        room_name=room.name if room else None,
    )


def logons_out(db: Session, rows: Sequence[LogonEvent]) -> list[LogonEventOut]:
    """Rows as the API shows them: sources resolved, RDP reconnects flagged."""
    sources = SourceIndex(db, rows)
    again = reconnect_ids(db, rows)
    return [logon_out(r, sources, r.id in again) for r in rows]


def _key(at: Any, event: str, username: str, logon_type: int | None) -> tuple[int, str, str, int]:
    return (int(at.timestamp()), event, username, -1 if logon_type is None else logon_type)


def store_logons(db: Session, device_id: int, events: Iterable[LiveLogon]) -> int:
    """Insert events that are not stored yet. De-dup key: (device, second, event, username, logon type), so the two
    linked logon sessions of an administrator's logon are stored once."""
    batch: dict[tuple[int, str, str, int], LiveLogon] = {}
    for e in events:
        if e.event not in LOGON_EVENTS or not e.username:
            continue
        e.username = e.username[:128]
        e.logon_id = (e.logon_id or "")[:32]
        batch.setdefault(_key(e.at, e.event, e.username, e.logon_type), e)
    if not batch:
        return 0
    ats = [e.at for e in batch.values()]
    existing = {
        _key(at, ev, user, lt)
        for at, ev, user, lt in db.execute(
            select(LogonEvent.at, LogonEvent.event, LogonEvent.username, LogonEvent.logon_type).where(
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
