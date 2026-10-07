"""Instant updates for the dashboard: the in-process message bus and the database hook that feeds it
(docs/live-updates.md; the stream itself is routers/live.py, GET /api/live/stream).

Messages are tiny invalidations, never data. The browser refetches what it shows (TanStack Query keys,
frontend/src/lib/live.ts); the normal REST endpoints and their permission checks stay the only way to read data:

    {"t": "device", "id": 538, "what": ["events", "status"]}   one device changed
    {"t": "devices"}                                          many devices changed in one commit
    {"t": "alerts"} | {"t": "placement"} | {"t": "sessions"}
    {"t": "resync"}                                           messages were lost (slow tab, reconnect): refetch all

"what" for a device: status (online/offline, approved, room, type, name), events (USB and other PC events), sessions
(RDP sessions on it), logons (login history), idle (last used).

The bus is in-process: one asyncio queue per open stream, and publish() is thread-safe and callable from sync code
(the request threads and the background loops). The backend runs as ONE uvicorn worker (backend/Dockerfile); its
background loops, rate limiters and caches are in-process too, so PostgreSQL LISTEN/NOTIFY is not needed. A second
worker would need it, because each worker would only see its own commits.

Where messages come from: install() hooks every SQLAlchemy session. After a flush it notes the changes the dashboard
shows (new device events and logons, device status fields, RDP session start / end / state, alert status, placement
status), and after the commit it publishes them, merged per device. A rollback drops them. So every write path (the
live loop, the Zabbix sync, the PC data loop, the alerts and placement checks, a user's click, an agent push) sends
its message without code of its own, and only after the data is really in the database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

log = logging.getLogger("orbit.live_events")

QUEUE_SIZE = 200  # messages waiting per open stream; more and the stream gets one "resync" instead
BULK_DEVICES = 50  # more device messages than this in one commit: one {"t": "devices"}
INFO_KEY = "orbit_live_pending"

# Columns whose change the dashboard shows at once. Columns that change on every refresh (last_seen_at, idle seconds,
# process lists, alert counters) are left out on purpose: the pages' normal polling covers them.
DEVICE_FIELDS = ("state", "last_online_state", "room_id", "type", "alias", "hostname", "primary_ip")
SESSION_FIELDS = ("state", "ended_at", "username", "client_name", "client_device_id")
ALERT_FIELDS = ("status", "severity", "muted_until", "acked_at")
PLACEMENT_FIELDS = ("status",)
MESSAGE_TYPES = ("device", "devices", "alerts", "placement", "sessions", "resync")


class Subscriber:
    """One open stream. Messages are put on its queue from any thread through its event loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop, user_id: int) -> None:
        self.loop = loop
        self.user_id = user_id
        self.queue: asyncio.Queue[tuple[int, dict[str, Any]]] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.overflow = False  # messages were dropped: the stream sends one "resync"

    def _put(self, seq: int, msg: dict[str, Any]) -> None:
        if self.overflow:
            return
        try:
            self.queue.put_nowait((seq, msg))
        except asyncio.QueueFull:
            self.overflow = True

    def offer(self, seq: int, msg: dict[str, Any]) -> bool:
        try:
            self.loop.call_soon_threadsafe(self._put, seq, msg)
            return True
        except RuntimeError:  # its event loop is closed
            return False


class Bus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: set[Subscriber] = set()
        self._seq = 0

    @property
    def seq(self) -> int:
        """The id of the last message (0 after a start). A stream that reconnects with another id missed something."""
        return self._seq

    def subscribe(self, user_id: int) -> Subscriber:
        """Call from the stream's own event loop."""
        sub = Subscriber(asyncio.get_running_loop(), user_id)
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            self._subs.discard(sub)

    def count(self, user_id: int | None = None) -> int:
        with self._lock:
            return sum(1 for s in self._subs if user_id is None or s.user_id == user_id)

    def publish(self, msg: dict[str, Any]) -> int:
        """Send one message to every open stream (each stream filters it for its user). Thread-safe, never blocks,
        never raises. Returns the message id."""
        if msg.get("t") not in MESSAGE_TYPES:
            raise ValueError(f"unknown live message type: {msg.get('t')!r}")
        with self._lock:
            self._seq += 1
            seq = self._seq
            subs = list(self._subs)
        dead = [s for s in subs if not s.offer(seq, msg)]
        if dead:
            with self._lock:
                for s in dead:
                    self._subs.discard(s)
        return seq


bus = Bus()


def publish(msg: dict[str, Any]) -> None:
    """Publish now (callers that wrote nothing to the database, e.g. an agent's "sessions changed" poke)."""
    try:
        bus.publish(msg)
    except Exception:  # never break the caller
        log.exception("live message not sent")


def frame(seq: int, msg: dict[str, Any]) -> str:
    """One Server-Sent Events frame."""
    return f"id: {seq}\ndata: {json.dumps(msg, separators=(',', ':'), sort_keys=True)}\n\n"


# ---- the database hook ---------------------------------------------------------------------------------------------


def note(db: Session, msg: dict[str, Any]) -> None:
    """Remember a message for this session's next commit (merged per device; dropped on rollback)."""
    pending: dict[tuple[str, int | None], dict[str, Any]] = db.info.setdefault(INFO_KEY, {})
    t = str(msg["t"])
    if t == "device":
        did = int(msg["id"])
        cur = pending.get(("device", did))
        if cur is None:
            pending[("device", did)] = {"t": "device", "id": did, "what": set(msg.get("what") or ())}
        else:
            cur["what"].update(msg.get("what") or ())
    else:
        pending[(t, None)] = {"t": t}


def merged(pending: dict[tuple[str, int | None], dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages of one commit: one per device (or one "devices" for a bulk change), then the others."""
    devices = sorted((m for k, m in pending.items() if k[0] == "device"), key=lambda m: m["id"])
    out: list[dict[str, Any]] = []
    if len(devices) > BULK_DEVICES:
        out.append({"t": "devices"})
    else:
        out.extend({"t": "device", "id": m["id"], "what": sorted(m["what"])} for m in devices)
    out.extend({"t": t} for t in sorted({k[0] for k in pending if k[0] != "device"}))
    return out


def _changed(obj: Any, fields: tuple[str, ...]) -> bool:
    attrs = inspect(obj).attrs
    for f in fields:
        try:
            if attrs[f].history.has_changes():
                return True
        except KeyError:
            continue
    return False


def _classify(db: Session, obj: Any, whole: bool) -> None:
    """whole: a new or deleted row (every field counts)."""
    from .models import Alert, Device, DeviceEvent, DevicePlacement, LogonEvent, RdpSession

    if isinstance(obj, Device):
        if obj.id is not None and (whole or _changed(obj, DEVICE_FIELDS)):
            note(db, {"t": "device", "id": obj.id, "what": ["status"]})
    elif isinstance(obj, (DeviceEvent, LogonEvent)):
        if whole and obj.device_id is not None:
            what = "events" if isinstance(obj, DeviceEvent) else "logons"
            note(db, {"t": "device", "id": obj.device_id, "what": [what]})
    elif isinstance(obj, RdpSession):
        if whole or _changed(obj, SESSION_FIELDS):
            note(db, {"t": "sessions"})
            if obj.server_id is not None:
                note(db, {"t": "device", "id": obj.server_id, "what": ["sessions"]})
    elif isinstance(obj, Alert):
        if whole or _changed(obj, ALERT_FIELDS):
            note(db, {"t": "alerts"})
    elif isinstance(obj, DevicePlacement) and (whole or _changed(obj, PLACEMENT_FIELDS)):
        note(db, {"t": "placement"})


def _after_flush(db: Session, _ctx: Any) -> None:
    # The session still shows the flushed rows as new / dirty / deleted, with their attribute history.
    try:
        for obj in db.new:
            _classify(db, obj, True)
        for obj in db.dirty:
            _classify(db, obj, False)
        for obj in db.deleted:
            _classify(db, obj, True)
    except Exception:  # a note must never break a write
        log.exception("live update notes failed")


def _after_commit(db: Session) -> None:
    pending = db.info.pop(INFO_KEY, None)
    if not pending:
        return
    try:
        for msg in merged(pending):
            bus.publish(msg)
    except Exception:
        log.exception("live messages not sent")


def _after_rollback(db: Session) -> None:
    db.info.pop(INFO_KEY, None)


def _after_begin(db: Session, transaction: Any, _conn: Any) -> None:
    # A new database transaction: notes left from one that ended without a commit (a session closed without
    # committing rolls back without the rollback event) are stale.
    if transaction.parent is None and not transaction.nested:
        db.info.pop(INFO_KEY, None)


_installed = False
_install_lock = threading.Lock()


def install() -> None:
    """Hook every SQLAlchemy session once (create_app calls it)."""
    global _installed
    with _install_lock:
        if _installed:
            return
        event.listen(Session, "after_flush", _after_flush)
        event.listen(Session, "after_commit", _after_commit)
        event.listen(Session, "after_rollback", _after_rollback)
        event.listen(Session, "after_begin", _after_begin)
        _installed = True
