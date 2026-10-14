"""Login history (req 24): labels, response builder and de-duplicating storage of logon events.

What the list shows (the stored rows stay as the agent sent them):
- One row per (device, second, event, user, logon type). An administrator's Windows logon comes as two linked
  logon sessions (filtered + elevated token), so its logon / logoff arrive twice in the same second.
- An RDP reconnect: Windows checks the password with a new Remote Desktop logon (4624 type 10) and ends that
  logon session again right away (4634 type 10) when the user goes back into the existing session. The logon is
  shown once, flagged `reconnect`, and the matching logoff is left out. Reconnects of the same user on the same
  machine less than 60 s apart are one row (the last one, with `repeat_count` and `first_at`).
- A password check: an interactive logon (type 2 / 11) that ends within 2 s while the same user already has a
  session on that machine is Windows checking a password (UAC, an app asking for it), not a sign-in. It is shown
  as one quiet row (`password_check`), its logoff is left out, and it never counts as a logon (`event=logon`).
- A failed unlock: a failed console-type logon (type 2) without a source, while the same user has a Remote Desktop
  session on that machine, is almost certainly a wrong password on that session's lock screen. It carries the
  session's client PC (`in_rdp_session`) instead of looking like someone at the machine itself.
- Source: Windows often puts the target machine's own name in WorkstationName, so a source host equal to the
  device itself is dropped; a source IP (or name) that belongs to a known device is shown as that device.
- Linux SSH logons are stored as type 100 (linux.SSH_LOGON_TYPE, "Remote (SSH)"), so none of the Remote Desktop
  rules above (type 10) applies to them: a quick `ssh host command` is not a reconnect.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Integer, and_, cast, exists, func, literal_column, not_, or_, select
from sqlalchemy.orm import Session, aliased, joinedload

from .linux import SSH_LOGON_LABEL, SSH_LOGON_TYPE
from .models import Device, LogonEvent, RdpSession, Room
from .pc_user import pc_user_name
from .providers.base import LiveLogon, Provider
from .rdp_clients import client_ips, usable_client_ip
from .schemas import LogonEventOut, LogonSessionOut
from .timeutil import as_utc, utcnow

LOGON_EVENTS = ("logon", "logoff", "failed", "lock", "unlock")
# Windows logon types kept by the agent (4624 LogonType), in plain English, plus Orbit's code for Linux SSH logons.
LOGON_TYPE_LABELS: dict[int, str] = {
    2: "Console",
    7: "Unlock",
    10: "Remote Desktop",
    11: "Cached",
    SSH_LOGON_TYPE: SSH_LOGON_LABEL,
}
CONSOLE = 2
REMOTE_DESKTOP = 10
INTERACTIVE_TYPES = (2, 11)  # typed at the machine (or a prompt on it); 11 = with cached domain credentials
SESSION_TYPES = (2, 10, 11)  # logons that start a session
# The check logon of an RDP reconnect (or of a password check) ends within this many seconds.
RECONNECT_SECONDS = 2
# Reconnects of the same user closer together than this are one row in the list.
MERGE_SECONDS = 60
MERGE_LOOKBACK = timedelta(hours=24)  # how far back a row's run of reconnects is counted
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


def _gap(db: Session, later: Any, earlier: Any) -> Any:
    """Seconds from `earlier`.at to `later`.at (two LogonEvent aliases)."""
    return _epoch(db, later.at) - _epoch(db, earlier.at)


def _within(db: Session, later: Any, earlier: Any, seconds: int, strict: bool = False) -> list[Any]:
    """SQL: `later`.at is 0 to `seconds` seconds after `earlier`.at (more than 0 when strict). PostgreSQL gets the same
    test as a plain range on `at`, so the (device_id, at, …) index finds the one or two rows at once instead of reading
    every event of that user on that machine; SQLite compares epoch seconds."""
    if db.get_bind().dialect.name == "postgresql":
        span = literal_column(f"interval '{int(seconds)} seconds'")
        start = later.at > earlier.at if strict else later.at >= earlier.at
        # The end bound twice, once per side: either alias can be the inner one the index is searched for.
        return [start, later.at <= earlier.at + span, earlier.at >= later.at - span]
    gap = _gap(db, later, earlier)
    return [gap > 0 if strict else gap >= 0, gap <= seconds]


def _type(row: Any) -> Any:
    """logon_type with NULL as -1, so NOT (…) around a comparison never turns NULL and hides a row by accident."""
    return func.coalesce(row.logon_type, -1)


def _same_user(a: Any, b: Any) -> list[Any]:
    return [a.device_id == b.device_id, a.username == b.username]


def _exists(alias: Any, *conds: Any) -> Any:
    """EXISTS (a row of `alias` where …), correlated to every enclosing query: SQLAlchemy only correlates one level
    up by itself, and these checks nest up to three deep."""
    return exists().where(*conds).correlate_except(alias)


def _quick_logoff(db: Session, logon: Any, interactive: bool) -> Any:
    """SQL: a logoff of the same user on the same machine 0-2 s after `logon` (Remote Desktop, or interactive)."""
    off = aliased(LogonEvent)
    kind = _type(off).in_((-1, *INTERACTIVE_TYPES)) if interactive else _type(off) == REMOTE_DESKTOP
    return _exists(
        off, *_same_user(off, logon), off.event == "logoff", kind, *_within(db, off, logon, RECONNECT_SECONDS)
    )


def reconnect_expr(db: Session, row: Any = LogonEvent) -> Any:
    """SQL: `row` is the check logon of an RDP reconnect (a type-10 logon whose type-10 logoff follows within 2 s)."""
    return and_(row.event == "logon", _type(row) == REMOTE_DESKTOP, _quick_logoff(db, row, interactive=False))


def _had_session(db: Session, row: Any) -> Any:
    """SQL: the user already had a session on that machine before `row`: an earlier logon that starts a session with
    no real logoff after it (logoffs within 2 s of a logon only end a reconnect or password check).

    Only the latest such logon needs checking: a real logoff after it is also after every older one. So the database
    looks at one earlier logon instead of the user's whole history on that machine (a year is hundreds of them)."""
    prior, off, check = aliased(LogonEvent), aliased(LogonEvent), aliased(LogonEvent)
    latest = (
        select(func.max(prior.at))
        .where(*_same_user(prior, row), prior.event == "logon", _type(prior).in_(SESSION_TYPES), prior.at < row.at)
        .correlate_except(prior)
        .scalar_subquery()
    )
    # The logon id of that latest logon ("" when unknown): a logoff with another, known logon id belongs to another
    # logon session (e.g. a background sign-in of the same user) and does not end it.
    last = aliased(LogonEvent)
    latest_id = (
        select(last.logon_id)
        .where(*_same_user(last, row), last.event == "logon", _type(last).in_(SESSION_TYPES), last.at == latest)
        .order_by(last.id.desc())
        .limit(1)
        .correlate_except(last)
        .scalar_subquery()
    )
    same_session = or_(
        func.coalesce(off.logon_id, "") == "", func.coalesce(latest_id, "") == "", off.logon_id == latest_id
    )
    check_logoff = _exists(
        check, *_same_user(check, row), check.event == "logon", *_within(db, off, check, RECONNECT_SECONDS)
    )
    ended = _exists(
        off,
        *_same_user(off, row),
        off.event == "logoff",
        off.at > latest,
        off.at < row.at,
        same_session,
        not_(check_logoff),
    )
    return and_(latest.is_not(None), not_(ended))


def password_check_expr(db: Session, row: Any = LogonEvent) -> Any:
    """SQL: `row` is a password check: an interactive logon that ended within 2 s while the same user already had a
    session on that machine (UAC or an app asking for the password). Nobody signed in."""
    return and_(
        row.event == "logon",
        _type(row).in_(INTERACTIVE_TYPES),
        _quick_logoff(db, row, interactive=True),
        _had_session(db, row),
    )


def visible_conditions(db: Session, until: datetime | None = None) -> list[Any]:
    """Extra WHERE conditions for a login list: one row per duplicate group, no check logoff of an RDP reconnect or a
    password check, and one row per run of reconnects (`until` = the list's `to` filter, so the row kept is inside
    it). Paging and totals stay correct because this runs in the database.

    A duplicate group shows its first row (the lowest id). The list's own filters may only use the group's columns
    (device, time, event, user, logon type), so they keep or drop a whole group: then "no earlier duplicate" is the
    same as "the first row of the group among the listed ones", and a newest-first page can stop after its rows."""
    row = LogonEvent
    dup = aliased(LogonEvent)
    earlier_duplicate = _exists(
        dup,
        dup.device_id == row.device_id,
        dup.at == row.at,
        dup.event == row.event,
        dup.username == row.username,
        _type(dup) == _type(row),
        dup.id < row.id,
    )
    rdp = aliased(LogonEvent)
    reconnect_logoff = and_(
        row.event == "logoff",
        _type(row) == REMOTE_DESKTOP,
        _exists(
            rdp,
            *_same_user(rdp, row),
            rdp.event == "logon",
            _type(rdp) == REMOTE_DESKTOP,
            *_within(db, row, rdp, RECONNECT_SECONDS),
        ),
    )
    chk = aliased(LogonEvent)
    check_logoff = and_(
        row.event == "logoff",
        _type(row).in_((-1, *INTERACTIVE_TYPES)),
        _exists(
            chk,
            *_same_user(chk, row),
            chk.event == "logon",
            _type(chk).in_(INTERACTIVE_TYPES),
            *_within(db, row, chk, RECONNECT_SECONDS),
            _had_session(db, chk),
        ),
    )
    later = aliased(LogonEvent)
    later_conds = [
        *_same_user(later, row),
        later.event == "logon",
        _type(later) == REMOTE_DESKTOP,
        *_within(db, later, row, MERGE_SECONDS, strict=True),
        _quick_logoff(db, later, interactive=False),
    ]
    if until is not None:
        later_conds.append(later.at <= until)
    merged_reconnect = and_(reconnect_expr(db, row), _exists(later, *later_conds))
    return [not_(earlier_duplicate), not_(reconnect_logoff), not_(check_logoff), not_(merged_reconnect)]


def _ids_where(db: Session, rows: Sequence[LogonEvent], expr: Any) -> set[int]:
    ids = [r.id for r in rows if r.id is not None]
    if not ids:
        return set()
    return set(db.scalars(select(LogonEvent.id).where(LogonEvent.id.in_(ids), expr)).all())


def reconnect_ids(db: Session, rows: Sequence[LogonEvent]) -> set[int]:
    """Ids of the Remote Desktop logons in `rows` that were a reconnect (their logon session ended within 2 s)."""
    cand = [r for r in rows if r.event == "logon" and r.logon_type == REMOTE_DESKTOP]
    return _ids_where(db, cand, reconnect_expr(db))


def password_check_ids(db: Session, rows: Sequence[LogonEvent]) -> set[int]:
    """Ids of the interactive logons in `rows` that were only a password check (see password_check_expr)."""
    cand = [r for r in rows if r.event == "logon" and r.logon_type in INTERACTIVE_TYPES]
    return _ids_where(db, cand, password_check_expr(db))


def reconnect_runs(db: Session, rows: Sequence[LogonEvent], ids: set[int]) -> dict[int, tuple[int, datetime]]:
    """For the reconnect rows `ids` (each the last of its run, see visible_conditions): the number of reconnects in
    the run (each less than 60 s after the one before) and the first one's time. Counted up to 24 h back."""
    cand = [r for r in rows if r.id in ids]
    if not cand:
        return {}
    lo = min(as_utc(r.at) for r in cand) - MERGE_LOOKBACK
    hi = max(as_utc(r.at) for r in cand) + timedelta(seconds=RECONNECT_SECONDS)
    logons: dict[tuple[int, str], set[datetime]] = {}
    logoffs: dict[tuple[int, str], list[datetime]] = {}
    for dev, user, at, event in db.execute(
        select(LogonEvent.device_id, LogonEvent.username, LogonEvent.at, LogonEvent.event).where(
            LogonEvent.device_id.in_({r.device_id for r in cand}),
            LogonEvent.username.in_({r.username for r in cand}),
            LogonEvent.logon_type == REMOTE_DESKTOP,
            LogonEvent.event.in_(("logon", "logoff")),
            LogonEvent.at >= lo,
            LogonEvent.at <= hi,
        )
    ).tuples():
        if event == "logon":
            logons.setdefault((dev, user), set()).add(as_utc(at))
        else:
            logoffs.setdefault((dev, user), []).append(as_utc(at))
    out: dict[int, tuple[int, datetime]] = {}
    for r in cand:
        key = (r.device_id, r.username)
        ends = logoffs.get(key, [])
        runs = sorted(
            (t for t in logons.get(key, set()) if any(0 <= (e - t).total_seconds() <= RECONNECT_SECONDS for e in ends)),
            reverse=True,
        )
        at = as_utc(r.at)
        count, first = 1, at
        for t in runs:
            if t >= first:
                continue
            if (first - t).total_seconds() > MERGE_SECONDS:
                break
            count, first = count + 1, t
        if count > 1:
            out[r.id] = (count, first)
    return out


def _has_source(row: LogonEvent) -> bool:
    """The event names another machine: a usable source IP, or a source host that is not the device itself."""
    if usable_client_ip(row.source_ip):
        return True
    own = row.device.hostname if row.device is not None else None
    return bool(row.source_host) and not _same_host(row.source_host, own)


def failed_unlocks(db: Session, rows: Sequence[LogonEvent], now: datetime | None = None) -> dict[int, LogonSessionOut]:
    """Failed console-type logons (type 2, no source) of a user who had a Remote Desktop session with a client PC on
    that machine at that time: event id -> that session's client PC (all null when two PCs had such sessions)."""
    cand = [r for r in rows if r.event == "failed" and r.logon_type == CONSOLE and not _has_source(r)]
    if not cand:
        return {}
    now = now or utcnow()
    lo = min(as_utc(r.at) for r in cand)
    hi = max(as_utc(r.at) for r in cand)
    sessions = db.scalars(
        select(RdpSession).where(
            RdpSession.server_id.in_({r.device_id for r in cand}),
            func.lower(RdpSession.username).in_({r.username.lower() for r in cand}),
            RdpSession.client_name.is_not(None),
            RdpSession.client_name != "",
            RdpSession.logon_at <= hi,
            or_(RdpSession.ended_at.is_(None), RdpSession.ended_at >= lo),
        )
    ).all()
    if not sessions:
        return {}
    hits: dict[int, list[RdpSession]] = {}
    for r in cand:
        at = as_utc(r.at)
        found = [
            s
            for s in sessions
            if s.server_id == r.device_id
            and s.username.lower() == r.username.lower()
            and as_utc(s.logon_at) <= at <= (as_utc(s.ended_at) if s.ended_at is not None else now)
        ]
        if found:
            hits[r.id] = found
    one = {rid: max(ss, key=lambda s: as_utc(s.logon_at)) for rid, ss in hits.items()}
    picked = list({id(s): s for s in one.values()}.values())
    ips = {id(s): c.ip for s, c in zip(picked, client_ips(db, picked, now), strict=True)}
    out: dict[int, LogonSessionOut] = {}
    for rid, ss in hits.items():
        if len({(s.client_name or "").strip().upper() for s in ss}) > 1:
            out[rid] = LogonSessionOut()  # in a Remote Desktop session, but two PCs could have been it
            continue
        s = one[rid]
        out[rid] = LogonSessionOut(
            client_name=s.client_name, client_ip=ips.get(id(s)), client_device_id=s.client_device_id
        )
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


@dataclass
class RowFacts:
    """What the list adds to one stored event (see the module docstring)."""

    reconnect: bool = False
    repeat_count: int = 1
    first_at: datetime | None = None
    password_check: bool = False
    in_rdp_session: LogonSessionOut | None = None


def logon_out(row: LogonEvent, sources: SourceIndex | None = None, facts: RowFacts | None = None) -> LogonEventOut:
    device = row.device
    room = device.room if device else None
    facts = facts or RowFacts()
    if sources is not None:
        source_host, source_device_id = sources.resolve(row)
    else:
        own = device.hostname if device else None
        source_host = row.source_host if not _same_host(row.source_host, own) else None
        source_device_id = None
    label = logon_type_label(row.logon_type)
    if facts.in_rdp_session is not None:
        # A password typed inside the user's Remote Desktop session (its lock screen, or an admin / UAC prompt when a
        # successful logon follows), not at the machine's own console.
        label = "Password prompt"
    return LogonEventOut(
        id=row.id,
        at=row.at,
        event=row.event,  # type: ignore[arg-type]
        username=row.username,
        domain=row.domain,
        logon_type=row.logon_type,
        logon_type_label=label,
        source_ip=row.source_ip,
        source_host=source_host,
        source_device_id=source_device_id,
        reconnect=facts.reconnect,
        repeat_count=facts.repeat_count,
        first_at=facts.first_at,
        password_check=facts.password_check,
        in_rdp_session=facts.in_rdp_session,
        device_id=row.device_id,
        hostname=device.hostname if device else "",
        user_name=pc_user_name(device.assigned_user) if device else None,
        branch_name=room.branch.name if room else None,
        room_name=room.name if room else None,
    )


def logons_out(db: Session, rows: Sequence[LogonEvent]) -> list[LogonEventOut]:
    """Rows as the API shows them: sources resolved, RDP reconnects (and their runs), password checks and failed
    unlocks in a Remote Desktop session flagged."""
    sources = SourceIndex(db, rows)
    again = reconnect_ids(db, rows)
    runs = reconnect_runs(db, rows, again)
    checks = password_check_ids(db, rows)
    unlocks = failed_unlocks(db, rows)
    out = []
    for r in rows:
        count, first = runs.get(r.id, (1, None))
        facts = RowFacts(
            reconnect=r.id in again,
            repeat_count=count,
            first_at=first,
            password_check=r.id in checks,
            in_rdp_session=unlocks.get(r.id),
        )
        out.append(logon_out(r, sources, facts))
    return out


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
                session_id=e.session_id,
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
