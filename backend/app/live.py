"""Periodic live refresh: copies RDP sessions into the DB (live + history), tracks online/offline
and line state changes, and raises events. It runs lazily from requests, at most every N seconds, and in
zabbix mode also in the background (`live_loop`), so changes are recorded when nobody has the dashboard open."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta

from fastapi import Request
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import alerts
from .exchange_lines import exchange_events, is_exchange
from .linux import is_linux
from .logons import sync_logons
from .models import Device, Event, Line, RdpSession, Room
from .providers.base import DeviceLive, LiveSession, Provider
from .rdp_clients import (
    ClientResolver,
    client_ips,
    drop_pending_notes,
    fleet_live,
    is_rdp_only,
    merge_into_agents,
    note_session,
)
from .timeutil import as_utc, utcnow
from .views import HOSTING_TYPES
from .views import SESSION_HOST_TYPES as ALWAYS_HOST_TYPES

log = logging.getLogger("orbit.live")

ROOM_SWITCH_MIN_DEVICES = 3
ROOM_EVENT_TYPES = ("pc", "shared_pc", "rdp_client")
STATE_EVENT_KINDS = ("device_offline", "device_online")
LOOP_MIN_WAIT = 5.0  # seconds between two background refreshes at the least


class LiveState:
    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.last = 0.0
        self.lock = threading.Lock()  # one refresh at a time: requests and the background loop share it


def ensure_fresh(request: Request, db: Session, force: bool = False) -> None:
    state: LiveState = request.app.state.live_state
    provider: Provider = request.app.state.provider
    refresh(db, provider, state, force=force)


def refresh(db: Session, provider: Provider, state: LiveState, force: bool = False) -> bool:
    if not force and time.monotonic() - state.last < state.interval:
        return False
    if not state.lock.acquire(blocking=force):
        return False
    try:
        if not force and time.monotonic() - state.last < state.interval:
            return False
        live = update_devices(db, provider)
        sync_sessions(db, provider, live)
        sync_logons(db, provider)
        update_lines(db, provider)
        db.commit()
        state.last = time.monotonic()
        return True
    except Exception:  # a broken provider must not break the API
        db.rollback()
        log.exception("live refresh failed")
        state.last = time.monotonic()
        return False
    finally:
        state.lock.release()


async def live_loop(factory: Callable[[], Session], provider: Provider, state: LiveState, stop: asyncio.Event) -> None:
    """zabbix mode: the live refresh every `state.interval` seconds, also when nobody has the dashboard open (the
    lazy refresh from requests stays). Each run has its own DB session, and `refresh` holds the state lock, so a run
    never overlaps one started by a request: whichever comes second skips. Never raises; returns once `stop` is set
    (after the run in progress, so shutdown never cuts a refresh off half-way)."""

    def run_once() -> None:
        with factory() as db:
            refresh(db, provider, state)
            alerts.maybe_sync(db, provider)  # the Alerts tab: at most once a minute, never raises
            from . import placement  # (late import: placement reads the switch and discovery modules)

            placement.maybe_run(db, provider)  # PCs in the wrong room / role: at most every 5 minutes, never raises

    while not stop.is_set():
        try:
            await asyncio.to_thread(run_once)
            # Due one interval after the last run, whoever ran it (a request may have refreshed meanwhile).
            wait = max(LOOP_MIN_WAIT, state.last + state.interval - time.monotonic())
        except Exception:  # e.g. the database is down: try again after a full interval
            log.exception("background live refresh crashed")
            wait = max(LOOP_MIN_WAIT, float(state.interval))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=wait)


def offline_since(db: Session, d: Device, lv: DeviceLive, now: datetime) -> datetime:
    """When a device that is offline now last sent data: the time of its "is offline" event, so the event says when
    it really went silent even if Orbit noticed later (e.g. Orbit itself was down). Never before the device's
    previous online/offline event (the Events list keeps them in order) and never in the future."""
    times = [as_utc(t) for t in (lv.last_seen_at, d.last_seen_at) if t is not None]
    if not times:
        return now
    since = min(max(times), now)
    prev = db.scalar(select(func.max(Event.at)).where(Event.device_id == d.id, Event.kind.in_(STATE_EVENT_KINDS)))
    if prev is not None and as_utc(prev) > since:
        since = min(as_utc(prev), now)
    return since


def update_devices(db: Session, provider: Provider) -> dict[int, DeviceLive]:
    now = utcnow()
    devices = list(db.scalars(select(Device).where(Device.state != "retired")).all())
    live = fleet_live(db, provider, devices)
    rooms_before: dict[int, list[str | None]] = {}
    rooms_after: dict[int, list[str]] = {}
    for d in devices:
        lv = live.get(d.id, DeviceLive())
        if lv.online == "online":
            d.last_seen_at = lv.last_seen_at or now
        elif (
            is_rdp_only(d)
            and lv.last_seen_at is not None
            and (d.last_seen_at is None or as_utc(lv.last_seen_at) > as_utc(d.last_seen_at))
        ):
            # An agentless PC's newer logon from its address (rdp_clients.logon_seen_at); never moves backwards.
            d.last_seen_at = lv.last_seen_at
        prev = d.last_online_state
        if (
            d.state == "approved"
            and prev in ("online", "offline")
            and lv.online in ("online", "offline")
            and prev != lv.online
        ):
            went_off = lv.online == "offline"
            db.add(
                Event(
                    # Offline: when its data stopped (see offline_since); back online: now.
                    at=offline_since(db, d, lv, now) if went_off else now,
                    severity="warning" if went_off else "info",
                    kind="device_offline" if went_off else "device_online",
                    title=f"{d.hostname} is {'offline' if went_off else 'back online'}",
                    device_id=d.id,
                    room_id=d.room_id,
                )
            )
        # Agentless RDP clients are never "offline" (we can't know), so they don't count for the room check.
        if d.state == "approved" and d.room_id and d.type in ROOM_EVENT_TYPES and not is_rdp_only(d):
            rooms_before.setdefault(d.room_id, []).append(prev)
            rooms_after.setdefault(d.room_id, []).append(lv.online)
        d.last_online_state = lv.online
    for room_id, after in rooms_after.items():
        before = rooms_before.get(room_id, [])
        if len(after) < ROOM_SWITCH_MIN_DEVICES or any(s != "offline" for s in after):
            continue
        if before and all(s == "offline" for s in before):
            continue  # already reported
        recent = db.scalar(
            select(Event.id).where(
                Event.kind == "room_switch_suspect", Event.room_id == room_id, Event.at > now - timedelta(hours=1)
            )
        )
        if recent:
            continue
        room = db.get(Room, room_id)
        label = f"{room.branch.code}-{room.code} {room.name}" if room else f"room {room_id}"
        db.add(
            Event(
                at=now,
                severity="critical",
                kind="room_switch_suspect",
                title=f"All {len(after)} PCs in {label} are offline. Room switch down?",
                room_id=room_id,
            )
        )
    return live


def _session_key(session_id: int, logon_at: datetime) -> tuple[int, int]:
    return (session_id, int(logon_at.timestamp()))


def session_hosts(
    devices: list[Device], live: dict[int, list[LiveSession]], open_rows: dict[int, list[RdpSession]]
) -> list[tuple[Device, list[LiveSession] | None]]:
    """The RDP hosts of this refresh with the sessions to record (None = no fresh data for it).

    Rack RDP servers and shared PCs record every session (a console session too). A PC or server records the
    sessions opened from another machine (they carry a client name) plus the ones it already records that are
    disconnected (Windows drops the client name on disconnect). An active or idle session without a client name is
    someone at the console, not a hosted session; the PC is a host only while it has such sessions.

    Linux devices never are: their remote sessions are SSH (orbit.users' client is the SSH source), not Remote
    Desktop, so they must not become RDP sessions or RDP client devices. Their open rows (if any) end."""
    out: list[tuple[Device, list[LiveSession] | None]] = []
    for d in devices:
        if d.state != "approved" or is_rdp_only(d) or d.type not in ALWAYS_HOST_TYPES + HOSTING_TYPES:
            continue
        if is_linux(d):
            continue
        rows = open_rows.get(d.id, [])
        if d.id not in live:
            if d.type in ALWAYS_HOST_TYPES or rows:
                out.append((d, None))
            continue
        sessions = live[d.id]
        if d.type not in ALWAYS_HOST_TYPES:
            known = {_session_key(r.session_id, r.logon_at) for r in rows}
            sessions = [
                s
                for s in sessions
                if (s.client_name or "").strip()
                or (_session_key(s.session_id, s.logon_at) in known and s.state == "disconnected")
            ]
            if not sessions:  # no hosted session left: not a host (its open rows end in sync_sessions)
                continue
        out.append((d, sessions))
    return out


def sync_sessions(db: Session, provider: Provider, device_live: dict[int, DeviceLive]) -> None:
    """Copies the live sessions of every RDP host into RdpSession rows (live + history).

    Hosts are rack RDP servers, shared PCs, and PCs / servers while someone from another machine works on them
    (see session_hosts). The sessions of a machine that is no longer a host (type changed, retired) end now."""
    now = utcnow()
    merge_into_agents(db, now)  # an agent installed on an RDP-only PC takes over its record
    # Older rows that point at their own server (a bug before the guard) lose that link.
    db.execute(
        update(RdpSession).where(RdpSession.client_device_id == RdpSession.server_id).values(client_device_id=None)
    )
    drop_pending_notes(db)  # a placed RDP-only PC no longer shows "Seen as an RDP client" as its notes
    # The same device list as update_devices, so the provider's item cache of this refresh is reused.
    devices = list(db.scalars(select(Device).where(Device.state != "retired")).all())
    open_by_server: dict[int, list[RdpSession]] = {}
    for r in db.scalars(select(RdpSession).where(RdpSession.ended_at.is_(None))).all():
        open_by_server.setdefault(r.server_id, []).append(r)
    maybe_hosts = [
        d
        for d in devices
        if d.state == "approved"
        and not is_rdp_only(d)
        and d.type in ALWAYS_HOST_TYPES + HOSTING_TYPES
        and not is_linux(d)
    ]
    live = provider.sessions(devices) if maybe_hosts else {}
    hosts = session_hosts(maybe_hosts, live, open_by_server)
    host_ids = {d.id for d, _ in hosts}
    for server_id, rows in open_by_server.items():
        if server_id not in host_ids:
            for r in rows:
                r.ended_at = now
    if not hosts:
        return
    current: list[tuple[Device, LiveSession, RdpSession]] = []
    for server, host_sessions in hosts:
        open_rows = open_by_server.get(server.id, [])
        by_key = {_session_key(r.session_id, r.logon_at): r for r in open_rows}
        if host_sessions is None:
            # No data: end open sessions only when the server is known to be offline.
            if device_live.get(server.id, DeviceLive()).online == "offline":
                for r in open_rows:
                    r.ended_at = now
            continue
        seen: set[tuple[int, int]] = set()
        for s in host_sessions:
            key = _session_key(s.session_id, s.logon_at)
            seen.add(key)
            row = by_key.get(key)
            if row is None:
                row = RdpSession(server_id=server.id, session_id=s.session_id, logon_at=s.logon_at)
                db.add(row)
                by_key[key] = row
            row.username = s.username
            row.state = s.state
            row.client_name = s.client_name
            row.client_ip = s.client_ip  # what the client reported (the API shows the preferred one next to it)
            row.idle_seconds = s.idle_seconds
            row.connect_at = s.connect_at
            row.disconnect_at = s.disconnect_at
            row.last_input_at = s.last_input_at
            row.processes = [
                {"name": p.name, "title": p.title, "cpu_pct": p.cpu_pct, "mem_mb": p.mem_mb} for p in s.processes
            ]
            row.updated_at = now
            current.append((server, s, row))
        for key, row in by_key.items():
            if key not in seen and row.ended_at is None:
                row.ended_at = now
    # The address each client really connects from (the user's own logons on that server, when safe).
    db.flush()
    ips = client_ips(db, [row for _, _, row in current], now)
    # An IP used by several client names in this refresh is NAT or reuse: never match by it.
    names_by_ip: dict[str, set[str]] = {}
    for (_, s, _), cip in zip(current, ips, strict=True):
        if cip.ip and s.client_name:
            names_by_ip.setdefault(cip.ip, set()).add(s.client_name.strip().upper())
    shared_ips = {ip for ip, names in names_by_ip.items() if len(names) > 1}
    resolver = ClientResolver(db, now, shared_ips)
    for (server, s, row), cip in zip(current, ips, strict=True):
        client = resolver.resolve(s.client_name, cip.ip, server)
        # Never the session's own server (a client name or address equal to the host's own).
        row.client_device_id = client.id if client is not None and client.id != server.id else None
        if row.client_device_id is not None and client is not None:
            note_session(client, s.state, cip.ip, server, now)


def update_lines(db: Session, provider: Provider) -> None:
    now = utcnow()
    lines = list(db.scalars(select(Line)).all())
    if not lines:
        return
    live = provider.line_live(lines)
    exchange = [ln for ln in lines if is_exchange(ln)]
    prev_states = {ln.id: ln.last_state for ln in exchange}
    new_states = {ln.id: live[ln.id].state if ln.id in live else "unknown" for ln in exchange}
    # Exchange lines: market-hours severity and pair events ("NSE running on backup"), see exchange_lines.py.
    for ev in exchange_events(exchange, prev_states, new_states, now):
        db.add(ev)
    for ln in lines:
        state = live[ln.id].state if ln.id in live else "unknown"
        prev = ln.last_state
        if prev != state:
            if (
                not is_exchange(ln)
                and prev is not None
                and state in ("up", "down")
                and prev in ("up", "down", "degraded")
            ):
                down = state == "down"
                if down or prev == "down":
                    db.add(
                        Event(
                            at=now,
                            severity="critical" if down else "info",
                            kind="line_down" if down else "line_up",
                            title=f"{ln.name} is {'down' if down else 'up again'}",
                            line_id=ln.id,
                        )
                    )
            ln.last_state = state
            ln.last_change_at = now if prev is not None else (ln.last_change_at or now)
