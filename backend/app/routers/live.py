"""Instant updates (docs/live-updates.md, app/live_events.py).

- GET  /live/stream     Server-Sent Events for the signed-in dashboard (session cookie, like every dashboard route).
                        Tiny invalidations only ({"t": "device", "id": 538, "what": ["events"]}, {"t": "alerts"}, ...),
                        filtered per user: device messages only for devices in the user's scope (and devices.view or
                        rdp.view), "alerts" with alerts.view, "placement" with placement.view, "sessions" with rdp.view.
                        A comment line every 20 s keeps proxies from closing it. `?last=<id>` (or the Last-Event-ID
                        header of an automatic reconnect): when messages were sent since that id, the stream starts
                        with {"t": "resync"} (the browser refetches everything once). The sign-in is checked again
                        every minute (signed out, password changed, account off: the stream ends) and every stream ends
                        after 30 minutes (the browser reconnects). At most 8 streams per user and 300 in all (429).
- GET  /agent/live-settings?device_key=   The Linux agent's live service: what its copy recorder may record
                        ({"clipboard_log": off | metadata | preview}, the device's restriction setting). The update
                        identity like the push; its own small rate limits.
- POST /agent/push      Further kinds (the same identity and limits): "logons" (the PC's lock / unlock at once, the
                        orbit.logons shape, app/agent_push_data.py), "clipboard" (Linux copy records, the shape of
                        orbit.clipboard) and "details" (alone: the PC's orbit.inventory + orbit.ips right after its
                        install, so a new PC is on Pending with its details at once, app/agent_details.py; answers
                        "details": created | updated | known | waiting).
- POST /agent/push      A PC's "something changed" poke from the Orbit Live task (agent/updater/OrbitLive.ps1):
                        {device_key, kinds: ["usb" | "sessions" | "idle"], at, usb?: {events: [...]}}. The update
                        identity like the policy fetch ("Authorization: Orbit-Agent <id>", never claimed here, failed
                        checks counted apart). At most 64 KB; 20 pushes per PC per minute and 600 in all (their own
                        buckets, never the updater's). USB events (the orbit.usb JSON) are stored at once (deduplicated
                        by key, like the Zabbix item that reports them again a minute later) and turned into alerts at
                        once; "sessions" / "idle" only tell open dashboards to refresh (their data still comes through
                        Zabbix). Answers {"stored": <new USB events>, "update_waiting": <a version waits for this PC>}
                        (T1b "check now": Orbit Live then starts the update task at once).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from .. import agent_details, agent_push_data, alerts, entrance
from .. import live_events as le
from ..agent_limits import count_failures
from ..agent_updates import agent_version_for, find_device, parse_version
from ..deps import current_user, session_user
from ..errors import ApiError
from ..models import Device
from ..pc_data import parse_events, store_events
from ..permissions import has_permission
from ..scope import Scope
from ..timeutil import as_utc, utcnow
from ..usb_events import USB_KINDS
from .agent_updates import _agent_secret, _offer_for, _status_row

log = logging.getLogger("orbit.live")
router = APIRouter(tags=["live"])
agent_router = APIRouter(prefix="/agent", tags=["agent"])

HEARTBEAT_SECONDS = 20.0
RECHECK_SECONDS = 60.0
MAX_STREAM_SECONDS = 1800.0
MAX_STREAMS_PER_USER = 8
MAX_STREAMS = 300
VISIBLE_CACHE_SECONDS = 60.0
RETRY_MS = 5000  # the browser's own reconnect wait after a dropped connection

DEVICE_RIGHTS = ("devices.view", "rdp.view")
TYPE_RIGHTS = {"alerts": ("alerts.view",), "placement": ("placement.view",), "sessions": ("rdp.view",)}

PUSH_MAX_BYTES = 64 * 1024
PUSH_LIMIT = (20, 60.0)  # per device key
PUSH_GLOBAL_LIMIT = (600, 60.0)  # all pushes together
MAX_PUSH_USB_EVENTS = 50


# ---------------------------------------------------------------------------------------------- the stream


@dataclass(frozen=True)
class Viewer:
    user_id: int
    rights: frozenset[str]
    scope: Scope


def _viewer(request: Request) -> Viewer:
    """The signed-in user of this request, checked like every dashboard route (raises ApiError 401 / 403). Uses its
    own short database session: an open stream never holds a database connection."""
    with request.app.state.sessionmaker() as db:
        user = current_user(session_user(request, db, request.app.state.settings))
        rights = {p for p in (*DEVICE_RIGHTS, "alerts.view", "placement.view") if has_permission(user, p)}
        return Viewer(user.id, frozenset(rights), Scope.for_user(db, user))


def _visible(app: FastAPI, scope: Scope, ids: list[int]) -> set[int]:
    with app.state.sessionmaker() as db:
        rows = db.scalars(select(Device).options(joinedload(Device.room)).where(Device.id.in_(ids))).all()
        return {d.id for d in rows if scope.sees_device(d)}


class _Filter:
    """Which messages one stream's user may get (device visibility cached for a minute)."""

    def __init__(self, app: FastAPI, viewer: Viewer) -> None:
        self.app = app
        self.viewer = viewer
        self.cache: dict[int, tuple[bool, float]] = {}

    def reset(self, viewer: Viewer) -> None:
        self.viewer = viewer
        self.cache.clear()

    async def prefetch(self, msgs: list[dict[str, Any]]) -> None:
        """Checks every not-yet-cached device of a batch with ONE query (not one per message and stream)."""
        if self.viewer.scope.all or not any(r in self.viewer.rights for r in DEVICE_RIGHTS):
            return
        now = time.monotonic()
        todo: list[int] = []
        for m in msgs:
            if m.get("t") == "device":
                did = int(m["id"])
                hit = self.cache.get(did)
                if (hit is None or hit[1] < now) and did not in todo:
                    todo.append(did)
        if not todo:
            return
        seen = await run_in_threadpool(_visible, self.app, self.viewer.scope, todo)
        if len(self.cache) > 5000:
            self.cache.clear()
        until = time.monotonic() + VISIBLE_CACHE_SECONDS
        for did in todo:
            self.cache[did] = (did in seen, until)

    async def allowed(self, msg: dict[str, Any]) -> bool:
        t = msg.get("t")
        rights = self.viewer.rights
        if t == "resync":
            return True
        if t in TYPE_RIGHTS:
            return any(r in rights for r in TYPE_RIGHTS[t])
        if not any(r in rights for r in DEVICE_RIGHTS):
            return False
        if t == "devices":
            return True
        if t != "device":
            return False
        did = int(msg["id"])
        if self.viewer.scope.all:
            return True
        now = time.monotonic()
        hit = self.cache.get(did)
        if hit is None or hit[1] < now:
            seen = await run_in_threadpool(_visible, self.app, self.viewer.scope, [did])
            hit = (did in seen, now + VISIBLE_CACHE_SECONDS)
            if len(self.cache) > 5000:
                self.cache.clear()
            self.cache[did] = hit
        return hit[0]


def _last_id(request: Request, last: str | None) -> int | None:
    raw = last if last is not None else request.headers.get("last-event-id")
    try:
        return int(raw) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None


async def _events(request: Request, viewer: Viewer, last_id: int | None) -> AsyncIterator[str]:
    loop = asyncio.get_running_loop()
    sub = le.bus.subscribe(viewer.user_id)
    flt = _Filter(request.app, viewer)
    started = loop.time()
    next_check = started + RECHECK_SECONDS
    try:
        yield f"retry: {RETRY_MS}\n\n"
        seq = le.bus.seq
        yield le.frame(seq, {"t": "resync"} if last_id is not None and last_id != seq else {"t": "hello"})
        while True:
            now = loop.time()
            if now - started >= MAX_STREAM_SECONDS:
                return
            if now >= next_check:
                try:
                    flt.reset(await run_in_threadpool(_viewer, request))
                except ApiError:
                    return  # signed out, password changed or account switched off
                next_check = now + RECHECK_SECONDS
            wait = max(0.05, min(HEARTBEAT_SECONDS, next_check - now, started + MAX_STREAM_SECONDS - now))
            try:
                item = await asyncio.wait_for(sub.queue.get(), timeout=wait)
            except TimeoutError:
                yield ": hb\n\n"
                continue
            batch = [item]
            while len(batch) < 100:
                try:
                    batch.append(sub.queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            if sub.overflow:
                # This tab fell behind: drop what is queued, refetch everything once.
                while not sub.queue.empty():
                    sub.queue.get_nowait()
                sub.overflow = False
                yield le.frame(le.bus.seq, {"t": "resync"})
                continue
            await flt.prefetch([m for _s, m in batch])
            for s, msg in batch:
                if await flt.allowed(msg):
                    yield le.frame(s, msg)
                else:
                    # A message this user may not see still moves the tab's last event id forward (a no-op
                    # message, nothing about the hidden one), so a reconnect does not look like missed messages.
                    yield le.frame(s, {"t": "seen"})
    finally:
        le.bus.unsubscribe(sub)


@router.get("/live/stream")
async def live_stream(request: Request, last: str | None = None) -> StreamingResponse:
    viewer = await run_in_threadpool(_viewer, request)
    if le.bus.count() >= MAX_STREAMS or le.bus.count(viewer.user_id) >= MAX_STREAMS_PER_USER:
        raise ApiError(
            429, "too_many_streams", "Too many open Orbit tabs; this one refreshes on its own", {"Retry-After": "60"}
        )
    return StreamingResponse(
        _events(request, viewer, _last_id(request, last)),
        media_type="text/event-stream",
        headers={
            # no-transform: the proxy's compression leaves the stream alone (Caddy's encode honours it).
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------------------------- the agent's push


PushKind = Literal["usb", "sessions", "idle", "logons", "clipboard", "details"]


class AgentPushIn(BaseModel):
    device_key: str = Field(min_length=1, max_length=128)
    kinds: list[PushKind] = Field(min_length=1, max_length=6)
    at: str | None = Field(default=None, max_length=40)  # when the PC saw the change (logged only)
    usb: dict[str, Any] | list[Any] | None = None  # the orbit.usb JSON ({"events": [...]}) for "usb"
    logons: list[Any] | None = Field(default=None, max_length=100)  # "logons": lock / unlock, the orbit.logons shape
    clipboard: dict[str, Any] | None = None  # "clipboard": {"records": [...]}, the orbit.clipboard shape (Linux)
    details: dict[str, Any] | None = None  # "details": {"inventory": orbit.inventory, "ips": orbit.ips}


class AgentPushOut(BaseModel):
    # "details" pushes only: created | updated | known | waiting (app/agent_details.py).
    details: str | None = None
    stored: int
    # T1b "check now": a version is waiting for this PC (the same offer /agent/update-check would make for the version
    # it last reported). Orbit Live then starts the "Orbit Agent Update" task at once. Older agents ignore it.
    update_waiting: bool = False


async def _read_body(request: Request) -> bytes:
    too_big = ApiError(413, "too_large", f"A push may be at most {PUSH_MAX_BYTES // 1024} KB")
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > PUSH_MAX_BYTES:
                raise too_big
        except ValueError:
            raise ApiError(400, "bad_request", "Bad Content-Length") from None
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > PUSH_MAX_BYTES:
            raise too_big
    return bytes(buf)


def _store_push(request: Request, body: AgentPushIn) -> AgentPushOut:
    secret = _agent_secret(request)
    if "details" in body.kinds:
        # The PC's details right after its install (app/agent_details.py): a push of its own, with its own checks.
        if body.kinds != ["details"] or body.details is None:
            raise ApiError(422, "validation_error", "A details push is {device_key, kinds: [details], details}")
        return AgentPushOut(stored=0, details=agent_details.push(request, body.device_key, body.details, secret))
    with request.app.state.sessionmaker() as db:
        # The limits count only after the identity is verified (C21.7); failures go to their own small bucket.
        with count_failures(request, f"push:{body.device_key}"):
            d = find_device(db, body.device_key)
            if d is None or d.discovered_by != "agent":
                raise ApiError(404, "unknown_device", "Orbit has no device with this key")
            _status_row(db, request, d, secret, claim=False)
        lim = entrance.limiter(request, request.app.state.agent_limiter)
        wait = lim.hit("push:global", *PUSH_GLOBAL_LIMIT) or lim.hit(f"push:{d.device_key}", *PUSH_LIMIT)
        if wait:
            db.rollback()
            raise ApiError(429, "too_many_requests", "Too many pushes; try later", {"Retry-After": str(wait)})
        device_id = d.id
        # Lock / unlock events and Linux copy records (app/agent_push_data.py), each committed on its own first.
        agent_push_data.store(db, d, list(body.kinds), body.logons, body.clipboard)
        events: list[dict[str, Any]] = []
        if "usb" in body.kinds and body.usb is not None:
            events = [e for e in parse_events(body.usb) if e["kind"] in USB_KINDS][:MAX_PUSH_USB_EVENTS]
        stored = 0
        for attempt in (1, 2):
            now = utcnow()
            try:
                stored = store_events(db, device_id, events, now)
                if d.last_seen_at is None or as_utc(d.last_seen_at) < now:
                    d.last_seen_at = now  # the PC is clearly on (the live loop keeps its online state)
                db.commit()  # new USB rows send {"t": "device", "what": ["events"]} (app/live_events.py)
                break
            except IntegrityError:
                # The Zabbix item's copy of the same event was stored a moment earlier: read again, skip it.
                db.rollback()
                if attempt == 2:
                    raise
                d = db.get(Device, device_id)
                assert d is not None
        waiting = _update_waiting(request, db, d)
    for kind in body.kinds:
        if kind in ("sessions", "idle"):
            le.publish({"t": "device", "id": device_id, "what": [kind]})
    if "sessions" in body.kinds:
        le.publish({"t": "sessions"})
    return AgentPushOut(stored=stored, update_waiting=waiting)


# ---- T1b "check now" (automatic agent updates) -------------------------------------------------------------------
def _update_waiting(request: Request, db: Any, d: Device) -> bool:
    """True when a rollout offers this PC another version now (market hours included). Read-only; never fails a push."""
    try:
        current = agent_version_for(db, d)
        if current is None or parse_version(current) is None:
            return False
        _rollout, offer = _offer_for(db, request.app.state.settings, d, current, None)
        return bool(offer.update)
    except Exception:
        log.exception("push: the update check for %s failed", d.hostname)
        return False


def _alerts_now(app: FastAPI) -> None:
    """New USB events -> alerts at once (not at the next minute's sync). Skipped while another sync runs."""
    with contextlib.suppress(Exception), app.state.sessionmaker() as db:
        alerts.sync_device_events_now(db)


@agent_router.post("/push", response_model=AgentPushOut, response_model_exclude_none=True)
async def agent_push(request: Request, background: BackgroundTasks) -> AgentPushOut:
    raw = await _read_body(request)
    try:
        body = AgentPushIn.model_validate_json(raw)
    except ValidationError:
        raise ApiError(
            422,
            "validation_error",
            "A push is {device_key, kinds: [usb|sessions|idle|logons|clipboard] or [details], at, usb, logons, "
            "clipboard, details}",
        ) from None
    out = await run_in_threadpool(_store_push, request, body)
    if out.stored:
        background.add_task(_alerts_now, request.app)
    return out


# ---------------------------------------------------------------------------------------------- Linux agent settings

LIVE_SETTINGS_LIMIT = (10, 600.0)  # per device key (the live service asks every 10 minutes and at its start)
LIVE_SETTINGS_GLOBAL_LIMIT = (300, 60.0)


class LiveSettingsOut(BaseModel):
    # What the PC's copy recorder records (restrictions' clipboard_log: the enforced value, else "metadata").
    clipboard_log: Literal["off", "metadata", "preview"]


def _live_settings(request: Request, device_key: str) -> LiveSettingsOut:
    from ..clipboard import clipboard_levels

    secret = _agent_secret(request)
    with request.app.state.sessionmaker() as db:
        with count_failures(request, f"settings:{device_key}"):
            d = find_device(db, device_key)
            if d is None or d.discovered_by != "agent":
                raise ApiError(404, "unknown_device", "Orbit has no device with this key")
            _status_row(db, request, d, secret, claim=False)
        lim = entrance.limiter(request, request.app.state.agent_limiter)
        wait = lim.hit("settings:global", *LIVE_SETTINGS_GLOBAL_LIMIT) or lim.hit(
            f"settings:{d.device_key}", *LIVE_SETTINGS_LIMIT
        )
        if wait:
            db.rollback()
            raise ApiError(429, "too_many_requests", "Too many requests; try later", {"Retry-After": str(wait)})
        level = clipboard_levels(db, [d], utcnow()).get(d.id) or "metadata"
        db.commit()  # the identity check's last IP
    return LiveSettingsOut(clipboard_log=level)  # type: ignore[arg-type]


@agent_router.get("/live-settings", response_model=LiveSettingsOut)
async def agent_live_settings(
    request: Request, device_key: Annotated[str, Query(min_length=1, max_length=128)]
) -> LiveSettingsOut:
    return await run_in_threadpool(_live_settings, request, device_key)
