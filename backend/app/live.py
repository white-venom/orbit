"""Periodic live refresh: copies RDP sessions into the DB (live + history), tracks online/offline
and line state changes, and raises events. It runs lazily from requests, at most every N seconds."""

from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .exchange_lines import exchange_events, is_exchange
from .logons import sync_logons
from .models import Device, Event, Line, RdpSession, Room
from .providers.base import DeviceLive, Provider
from .rdp_clients import ClientResolver, fleet_live, is_rdp_only, merge_into_agents, note_session
from .timeutil import utcnow

log = logging.getLogger("orbit.live")

ROOM_SWITCH_MIN_DEVICES = 3
ROOM_EVENT_TYPES = ("pc", "shared_pc", "rdp_client")


class LiveState:
    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.last = 0.0
        self.lock = threading.Lock()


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
                    at=now,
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


def sync_sessions(db: Session, provider: Provider, device_live: dict[int, DeviceLive]) -> None:
    now = utcnow()
    merge_into_agents(db, now)  # an agent installed on an RDP-only PC takes over its record
    servers = list(db.scalars(select(Device).where(Device.type == "rdp_server", Device.state == "approved")).all())
    if not servers:
        return
    live = provider.sessions(servers)
    # An IP used by several client names in this refresh is NAT or reuse: never match by it.
    names_by_ip: dict[str, set[str]] = {}
    for sessions in live.values():
        for s in sessions:
            if s.client_ip and s.client_name:
                names_by_ip.setdefault(s.client_ip.strip(), set()).add(s.client_name.strip().upper())
    shared_ips = {ip for ip, names in names_by_ip.items() if len(names) > 1}
    resolver = ClientResolver(db, now, shared_ips)
    for server in servers:
        open_rows = list(
            db.scalars(select(RdpSession).where(RdpSession.server_id == server.id, RdpSession.ended_at.is_(None))).all()
        )
        by_key = {(r.session_id, int(r.logon_at.timestamp())): r for r in open_rows}
        if server.id not in live:
            # No data: end open sessions only when the server is known to be offline.
            if device_live.get(server.id, DeviceLive()).online == "offline":
                for r in open_rows:
                    r.ended_at = now
            continue
        seen: set[tuple[int, int]] = set()
        for s in live[server.id]:
            key = (s.session_id, int(s.logon_at.timestamp()))
            seen.add(key)
            row = by_key.get(key)
            if row is None:
                row = RdpSession(server_id=server.id, session_id=s.session_id, logon_at=s.logon_at)
                db.add(row)
                by_key[key] = row
            row.username = s.username
            row.state = s.state
            row.client_name = s.client_name
            row.client_ip = s.client_ip
            client = resolver.resolve(s.client_name, s.client_ip, server)
            row.client_device_id = client.id if client is not None else None
            if client is not None:
                note_session(client, s.state, s.client_ip, server, now)
            row.idle_seconds = s.idle_seconds
            row.processes = [
                {"name": p.name, "title": p.title, "cpu_pct": p.cpu_pct, "mem_mb": p.mem_mb} for p in s.processes
            ]
            row.updated_at = now
        for key, row in by_key.items():
            if key not in seen and row.ended_at is None:
                row.ended_at = now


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
