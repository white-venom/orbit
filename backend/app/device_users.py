"""Logged-in users of a device and what each one uses (orbit.users, see docs/zabbix-items.md).

Feeds DeviceDetail.users / users_totals and the per-user bars of GET /rdp/servers. The client PC of a
remote session is matched like RDP sessions: on an RDP host through the open RdpSession row (which the
live refresh already resolved), else by host name (also the first 15 characters, a NetBIOS name).
Network use per user is not measured (Windows has no reliable per-user byte counter): `connections`
counts the user's established TCP connections as an activity hint.

Session helper version (agent 0.3.0): each session says which agent version its session helper runs. A helper older
than the device's agent (or none) still writes the old way until the user signs out, so the Users tab shows a short
note for that session (`helper_note`). Older agents don't send the field: nothing is said for them.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from .agent_updates import agent_version_for, parse_version
from .models import Device, LogonEvent, RdpSession, Room
from .providers.base import LiveUser, LiveUsers, Provider
from .rdp_clients import NETBIOS_LEN, is_rdp_only
from .schemas import DeviceUserOut, ScreenOut, UserAppOut, UserLoadOut, UsersTotalsOut
from .timeutil import as_utc, parse_ts, utcnow

# Device types that run Windows with the Orbit agent (and so can report logged-in users).
USER_DEVICE_TYPES = ("pc", "server", "rdp_server", "shared_pc", "rdp_client")
LOCK_LOOKBACK = timedelta(days=7)  # a lock older than this (without an unlock seen) is not shown
LOCK_UNKNOWN_LOGON = timedelta(days=1)  # ... and older than this when the session's logon time is not known

HELPER_NOTE = "Old session helper: work hours for this user may be missing until they sign out once"
# A new session's helper writes its first file within a minute: no note before that.
HELPER_GRACE = timedelta(minutes=3)


def helper_note(u: LiveUser, agent_version: str | None, now: datetime | None = None) -> str | None:
    """HELPER_NOTE when the session's helper is older than the device's agent, or missing (agent 0.3.0+)."""
    if not u.helper_reported:
        return None  # an agent older than 0.3.0 doesn't say
    if u.helper_version is None:
        fresh = u.logon_at is not None and (now or utcnow()) - as_utc(u.logon_at) < HELPER_GRACE
        return None if fresh else HELPER_NOTE
    have, want = parse_version(u.helper_version), parse_version(agent_version)
    return HELPER_NOTE if have is not None and want is not None and have < want else None


def has_users(d: Device) -> bool:
    return d.type in USER_DEVICE_TYPES and not is_rdp_only(d)


def mem_pct(mem_mb: float | None, total_mb: float | None) -> float | None:
    if mem_mb is None or not total_mb:
        return None
    return round(min(100.0, mem_mb / total_mb * 100), 1)


def busiest_first(users: list[LiveUser]) -> list[LiveUser]:
    return sorted(users, key=lambda u: (-(u.cpu_pct or 0.0), -(u.mem_mb or 0.0), u.session_id))


def _client_devices(db: Session, d: Device, lu: LiveUsers) -> dict[int, Device]:
    """session_id -> the client PC's device, where one is known."""
    out: dict[int, Device] = {}
    # On an RDP host (RDP server, shared PC, a PC with remote sessions) the live refresh already resolved each
    # session's client PC, so the Users tab and the RDP views name the same PC.
    rows = db.scalars(
        select(RdpSession)
        .options(joinedload(RdpSession.client_device).joinedload(Device.room).joinedload(Room.branch))
        .where(RdpSession.server_id == d.id, RdpSession.ended_at.is_(None))
    ).all()
    for r in rows:
        if r.client_device is not None and r.client_device.state != "retired":
            out[r.session_id] = r.client_device
    wanted = {
        u.client_name.strip().upper(): u.session_id
        for u in lu.users
        if u.session_id not in out and u.client_name and u.client_name.strip()
    }
    if not wanted:
        return out
    keys = list(wanted)
    candidates = db.scalars(
        select(Device)
        .options(joinedload(Device.room).joinedload(Room.branch))
        .where(
            Device.state != "retired",
            func.upper(Device.hostname).in_(keys) | func.upper(func.substr(Device.hostname, 1, NETBIOS_LEN)).in_(keys),
        )
    ).all()
    by_name: dict[str, Device] = {}
    # Agent/manual devices win over RDP-only records with the same name (as in rdp_clients.ClientResolver).
    for c in sorted(candidates, key=lambda x: (is_rdp_only(x), x.id)):
        up = c.hostname.strip().upper()
        by_name.setdefault(up, c)
        by_name.setdefault(up[:NETBIOS_LEN], c)
    for name, sid in wanted.items():
        found = by_name.get(name)
        if found is not None and found.id != d.id:
            out[sid] = found
    return out


def user_out(
    u: LiveUser,
    total_mb: float | None,
    client: Device | None,
    note: str | None = None,
    locked_at: datetime | None = None,
) -> DeviceUserOut:
    room = client.room if client is not None else None
    return DeviceUserOut(
        session_id=u.session_id,
        username=u.username,
        domain=u.domain,
        state=u.state,  # type: ignore[arg-type]
        logon_at=u.logon_at,
        connect_at=u.connect_at,
        disconnect_at=u.disconnect_at,
        last_input_at=u.last_input_at,
        idle_seconds=u.idle_seconds,
        locked_at=locked_at,
        client_name=u.client_name,
        client_ip=u.client_ip,
        client_device_id=client.id if client is not None else None,
        client_branch_name=room.branch.name if room is not None else None,
        client_room_name=room.name if room is not None else None,
        cpu_pct=u.cpu_pct,
        mem_mb=u.mem_mb,
        mem_pct=mem_pct(u.mem_mb, total_mb),
        process_count=u.process_count,
        disk_read_bps=u.disk_read_bps,
        disk_write_bps=u.disk_write_bps,
        gpu_pct=u.gpu_pct,
        connections=u.connections,
        top_apps=[UserAppOut(name=a.name, count=a.count, cpu_pct=a.cpu_pct, mem_mb=a.mem_mb) for a in u.top_apps],
        helper_version=u.helper_version,
        helper_note=note,
        screens=[ScreenOut(w=s.w, h=s.h, primary=s.primary) for s in u.screens] if u.screens else None,
        station=u.station,
    )


def totals_out(lu: LiveUsers) -> UsersTotalsOut:
    return UsersTotalsOut(
        cpu_count=lu.cpu_count,
        mem_total_mb=lu.mem_total_mb,
        gpu_available=lu.gpu_available,
        collected_at=lu.collected_at,
        cpu_window_s=lu.cpu_window_s,
    )


def _when(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return as_utc(value)
    return parse_ts(value) if isinstance(value, str) else None


def lock_times(db: Session, device_id: int, users: list[LiveUser], now: datetime) -> dict[int, datetime]:
    """Session id -> since when its screen is locked: the newest lock with no unlock after it, and not from before the
    session's logon (Windows 4800 / 4801, through orbit.logons and Orbit Live). Events that carry their Windows session
    (agents from this release on) count only for that session, so two sessions of one user are told apart; older events
    count for the user's sessions, and only within a day when the logon time is not known. A disconnected session is
    never shown as locked (it says "Disconnected")."""
    names = {u.username.lower() for u in users if u.username}
    if not names:
        return {}
    who = func.lower(LogonEvent.username)
    rows = db.execute(
        select(who, LogonEvent.session_id, LogonEvent.event, func.max(LogonEvent.at))
        .where(
            LogonEvent.device_id == device_id,
            LogonEvent.event.in_(("lock", "unlock")),
            LogonEvent.at >= now - LOCK_LOOKBACK,
            who.in_(names),
        )
        .group_by(who, LogonEvent.session_id, LogonEvent.event)
    ).tuples()
    newest: dict[tuple[str, int | None], dict[str, datetime]] = {}
    for name, session_id, event, at in rows:
        when = _when(at)
        if when is not None:
            newest.setdefault((str(name), session_id), {})[str(event)] = when
    out: dict[int, datetime] = {}
    for u in users:
        name = u.username.lower()
        seen = newest.get((name, u.session_id))
        if seen is None:
            if any(k[0] == name and k[1] is not None for k in newest):
                continue  # this user's locks name their sessions, and none is this one
            seen = newest.get((name, None), {})
            if u.logon_at is None:  # no logon time to compare with: only a recent lock counts
                seen = {k: v for k, v in seen.items() if v >= now - LOCK_UNKNOWN_LOGON}
        lock, unlock = seen.get("lock"), seen.get("unlock")
        if lock is None or u.state == "disconnected" or (unlock is not None and unlock >= lock):
            continue
        if u.logon_at is not None and lock < as_utc(u.logon_at):
            continue  # a lock of an earlier session
        out[u.session_id] = lock
    return out


def users_info(db: Session, provider: Provider, d: Device) -> tuple[list[DeviceUserOut], UsersTotalsOut | None]:
    """(users busiest first, machine totals). ([], None) when there is no fresh data or no agent."""
    if not has_users(d) or d.state == "retired":
        return [], None
    lu = provider.users([d]).get(d.id)
    if lu is None:
        return [], None
    clients = _client_devices(db, d, lu)
    agent = agent_version_for(db, d) if any(u.helper_reported for u in lu.users) else None
    now = utcnow()
    locks = lock_times(db, d.id, lu.users, now)
    users = [
        user_out(u, lu.mem_total_mb, clients.get(u.session_id), helper_note(u, agent, now), locks.get(u.session_id))
        for u in busiest_first(lu.users)
    ]
    return users, totals_out(lu)


def server_loads(provider: Provider, servers: list[Device]) -> dict[int, tuple[list[UserLoadOut], float | None]]:
    """RDP server id -> (per-user CPU/RAM slices busiest first, total RAM MB). Servers without data are left out."""
    out: dict[int, tuple[list[UserLoadOut], float | None]] = {}
    for sid, lu in provider.users(servers).items():
        loads = [
            UserLoadOut(
                session_id=u.session_id,
                username=u.username,
                state=u.state,  # type: ignore[arg-type]
                cpu_pct=u.cpu_pct,
                mem_mb=u.mem_mb,
                mem_pct=mem_pct(u.mem_mb, lu.mem_total_mb),
            )
            for u in busiest_first(lu.users)
        ]
        out[sid] = (loads, lu.mem_total_mb)
    return out
