"""Instant updates (docs/live-updates.md): the bus and database hook (app/live_events.py), the dashboard's event
stream GET /api/live/stream and the PCs' POST /api/agent/push (app/routers/live.py)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import timedelta
from typing import Any

import pytest
from conftest import room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import live_events as le
from app.bootstrap import DEV_ADMIN_USER
from app.models import AgentUpdateStatus, Alert, Device, DeviceEvent, RdpSession, User
from app.routers import live as live_routes
from app.setup import identity_hash
from app.timeutil import utcnow

SECRET = "cd" * 32
AUTH = {"Authorization": f"Orbit-Agent {SECRET}"}


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _agent_pc(c: TestClient, secret: str = SECRET) -> tuple[int, str]:
    """An approved agent PC with an update identity (as its updater would have): (id, device_key)."""
    with _db(c) as db:
        d = db.scalars(
            select(Device)
            .where(Device.state == "approved", Device.discovered_by == "agent", Device.type == "pc")
            .order_by(Device.id)
        ).first()
        assert d is not None
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        if row is None:
            row = AgentUpdateStatus(device_id=d.id, checks=0)
            db.add(row)
        row.secret_hash = identity_hash(secret)
        db.commit()
        return d.id, d.device_key


def _usb(kind: str, key: str, minutes_ago: float = 1, cls: str = "storage") -> dict[str, Any]:
    at = (utcnow() - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    detail = {
        "class": cls,
        "name": "SanDisk Cruzer Blade",
        "vid": "0781",
        "pid": "5567",
        "serial": key,
        "size_bytes": 32e9,
    }
    return {"kind": kind, "at": at, "title": "agent title", "detail": detail, "key": f"usb:connected:0781:{key}"}


class Collect:
    """Records what the bus publishes (a fake stream on its own event loop thread)."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.sub = asyncio.run_coroutine_threadsafe(self._subscribe(), self.loop).result(5)

    async def _subscribe(self) -> le.Subscriber:
        return le.bus.subscribe(-1)

    def messages(self) -> list[dict[str, Any]]:
        async def drain() -> list[dict[str, Any]]:
            out = []
            while not self.sub.queue.empty():
                out.append(self.sub.queue.get_nowait()[1])
            return out

        time.sleep(0.05)  # call_soon_threadsafe puts have run by then
        return asyncio.run_coroutine_threadsafe(drain(), self.loop).result(5)

    def close(self) -> None:
        le.bus.unsubscribe(self.sub)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


@pytest.fixture
def collect() -> Any:
    c = Collect()
    yield c
    c.close()


# ---- the bus -------------------------------------------------------------------------------------------------------


def test_bus_delivers_to_every_stream_and_flags_a_full_queue(collect: Collect, monkeypatch: pytest.MonkeyPatch) -> None:
    seq = le.bus.publish({"t": "alerts"})
    assert collect.messages() == [{"t": "alerts"}]
    assert le.bus.seq == seq
    with pytest.raises(ValueError):
        le.bus.publish({"t": "nonsense"})
    for _ in range(le.QUEUE_SIZE + 5):
        le.bus.publish({"t": "placement"})
    time.sleep(0.05)
    assert collect.sub.overflow is True  # the stream sends one "resync" instead of the lost messages


def test_a_closed_loop_drops_its_stream() -> None:
    c = Collect()
    c.loop.call_soon_threadsafe(c.loop.stop)
    c.thread.join(5)
    c.loop.close()
    before = le.bus.count()
    le.bus.publish({"t": "alerts"})
    assert le.bus.count() == before - 1


def test_merge_per_device_and_bulk() -> None:
    class Fake:
        def __init__(self) -> None:
            self.info: dict[str, Any] = {}

    db = Fake()
    le.note(db, {"t": "device", "id": 7, "what": ["status"]})  # type: ignore[arg-type]
    le.note(db, {"t": "device", "id": 7, "what": ["events"]})  # type: ignore[arg-type]
    le.note(db, {"t": "alerts"})  # type: ignore[arg-type]
    le.note(db, {"t": "alerts"})  # type: ignore[arg-type]
    assert le.merged(db.info[le.INFO_KEY]) == [{"t": "device", "id": 7, "what": ["events", "status"]}, {"t": "alerts"}]
    pending = {("device", i): {"t": "device", "id": i, "what": {"status"}} for i in range(le.BULK_DEVICES + 1)}
    assert le.merged(pending) == [{"t": "devices"}]


# ---- the database hook ---------------------------------------------------------------------------------------------


def test_commits_publish_what_changed_and_rollbacks_nothing(admin: TestClient, collect: Collect) -> None:
    did, _ = _agent_pc(admin)
    collect.messages()
    with _db(admin) as db:
        db.add(DeviceEvent(device_id=did, at=utcnow(), kind="bsod", title="Blue screen", detail={}, key="t-1"))
        db.flush()
        db.rollback()
    assert collect.messages() == []  # rolled back: nothing happened

    with _db(admin) as db:
        db.add(DeviceEvent(device_id=did, at=utcnow(), kind="bsod", title="Blue screen", detail={}, key="t-2"))
        db.commit()
    assert {"t": "device", "id": did, "what": ["events"]} in collect.messages()

    with _db(admin) as db:
        d = db.get(Device, did)
        d.last_seen_at = utcnow()  # changes on every refresh: no message
        d.last_online_state = d.last_online_state  # the same value: no message
        db.commit()
    assert collect.messages() == []

    with _db(admin) as db:
        d = db.get(Device, did)
        d.last_online_state = "offline" if d.last_online_state != "offline" else "online"
        db.commit()
    assert collect.messages() == [{"t": "device", "id": did, "what": ["status"]}]


def test_rdp_sessions_publish_on_start_and_state_not_on_idle(admin: TestClient, collect: Collect) -> None:
    did, _ = _agent_pc(admin)
    with _db(admin) as db:
        s = RdpSession(server_id=did, session_id=99, username="ravi", state="active", logon_at=utcnow())
        db.add(s)
        db.commit()
        sid = s.id
    got = collect.messages()
    assert {"t": "sessions"} in got and {"t": "device", "id": did, "what": ["sessions"]} in got
    with _db(admin) as db:
        s = db.get(RdpSession, sid)
        s.idle_seconds = 120
        s.processes = [{"name": "x"}]
        db.commit()
    assert collect.messages() == []
    with _db(admin) as db:
        db.get(RdpSession, sid).state = "disconnected"
        db.commit()
    assert {"t": "sessions"} in collect.messages()


def test_many_devices_in_one_commit_send_one_message(admin: TestClient, collect: Collect) -> None:
    with _db(admin) as db:
        devices = db.scalars(select(Device).where(Device.state != "retired")).all()
        assert len(devices) > le.BULK_DEVICES
        for d in devices:
            d.alias = (d.alias or "") + "x"
        db.commit()
    assert collect.messages() == [{"t": "devices"}]


# ---- POST /api/agent/push -------------------------------------------------------------------------------------------


def test_push_stores_usb_events_at_once_deduplicated(admin: TestClient, collect: Collect) -> None:
    did, key = _agent_pc(admin)
    body = {
        "device_key": key,
        "kinds": ["usb"],
        "at": "2026-10-07T09:00:00Z",
        "usb": {"events": [_usb("usb_connected", "SER1"), {**_usb("usb_connected", "SER2"), "kind": "bsod"}]},
    }
    collect.messages()
    r = admin.post("/api/agent/push", json=body, headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json() == {"stored": 1, "update_waiting": False}  # only USB kinds come in through a push
    with _db(admin) as db:
        mine = ("usb:connected:0781:SER1", "usb:connected:0781:SER2")
        rows = db.scalars(select(DeviceEvent).where(DeviceEvent.device_id == did, DeviceEvent.key.in_(mine))).all()
        assert [(e.kind, e.key) for e in rows] == [("usb_connected", mine[0])]
        assert rows[0].title.startswith("Pen drive SanDisk Cruzer Blade")  # the dashboard's own wording
        # The alert is there at once (not at the live loop's next minute).
        alert = db.scalars(select(Alert).where(Alert.rule == "usb.storage", Alert.device_id == did)).first()
        assert alert is not None
        assert db.get(Device, did).last_seen_at is not None
    got = collect.messages()
    assert {"t": "device", "id": did, "what": ["events"]} in got and {"t": "alerts"} in got
    # The same event again (the Zabbix item reports it a minute later, or a retry): stored once.
    r = admin.post("/api/agent/push", json=body, headers=AUTH)
    assert r.json() == {"stored": 0, "update_waiting": False}


def test_push_sessions_and_idle_tell_the_dashboards(admin: TestClient, collect: Collect) -> None:
    did, key = _agent_pc(admin)
    r = admin.post("/api/agent/push", json={"device_key": key, "kinds": ["sessions", "idle"]}, headers=AUTH)
    assert r.status_code == 200 and r.json() == {"stored": 0, "update_waiting": False}
    got = collect.messages()
    assert {"t": "device", "id": did, "what": ["sessions"]} in got
    assert {"t": "device", "id": did, "what": ["idle"]} in got
    assert {"t": "sessions"} in got


def test_push_needs_the_pcs_own_identity(admin: TestClient) -> None:
    _, key = _agent_pc(admin)
    body = {"device_key": key, "kinds": ["idle"]}
    assert admin.post("/api/agent/push", json=body).status_code == 401
    wrong = {"Authorization": "Orbit-Agent " + "ef" * 32}
    r = admin.post("/api/agent/push", json=body, headers=wrong)
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_mismatch"
    r = admin.post("/api/agent/push", json={**body, "device_key": "NO-SUCH-PC"}, headers=AUTH)
    assert r.status_code == 404
    # A PC without an identity yet is never given one here (only the updater claims it).
    with _db(admin) as db:
        other = db.scalars(
            select(Device).where(Device.discovered_by == "agent", Device.device_key != key).order_by(Device.id)
        ).first()
        db.execute(AgentUpdateStatus.__table__.delete().where(AgentUpdateStatus.device_id == other.id))
        db.commit()
        other_key = other.device_key
    r = admin.post("/api/agent/push", json={**body, "device_key": other_key}, headers=AUTH)
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_unknown"


def test_push_accepts_only_the_listed_kinds_and_small_bodies(admin: TestClient) -> None:
    _, key = _agent_pc(admin)
    r = admin.post("/api/agent/push", json={"device_key": key, "kinds": ["shell"]}, headers=AUTH)
    assert r.status_code == 422
    r = admin.post("/api/agent/push", json={"device_key": key, "kinds": []}, headers=AUTH)
    assert r.status_code == 422
    big = {"device_key": key, "kinds": ["usb"], "usb": {"events": [], "pad": "x" * (live_routes.PUSH_MAX_BYTES + 10)}}
    r = admin.post("/api/agent/push", json=big, headers=AUTH)
    assert r.status_code == 413
    r = admin.post("/api/agent/push", content=b"not json", headers={**AUTH, "Content-Type": "application/json"})
    assert r.status_code == 422


def test_push_is_rate_limited_per_pc(admin: TestClient) -> None:
    _, key = _agent_pc(admin)
    body = {"device_key": key, "kinds": ["idle"]}
    codes = [
        admin.post("/api/agent/push", json=body, headers=AUTH).status_code for _ in range(live_routes.PUSH_LIMIT[0])
    ]
    assert codes == [200] * live_routes.PUSH_LIMIT[0]
    r = admin.post("/api/agent/push", json=body, headers=AUTH)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0


# ---- GET /api/live/stream ------------------------------------------------------------------------------------------


def _frames(text: str) -> list[dict[str, Any]]:
    out = []
    for block in text.split("\n\n"):
        data = [ln[6:] for ln in block.split("\n") if ln.startswith("data: ")]
        if data:
            out.append(json.loads("\n".join(data)))
    return out


def _stream(c: TestClient, msgs: list[dict[str, Any]], url: str = "/api/live/stream", streams_before: int = 0) -> Any:
    """Opens the stream (it ends after MAX_STREAM_SECONDS in these tests) and publishes `msgs` once it is open."""

    def send() -> None:
        until = time.monotonic() + 5
        while le.bus.count() <= streams_before and time.monotonic() < until:
            time.sleep(0.01)
        for m in msgs:
            le.bus.publish(m)

    t = threading.Thread(target=send, daemon=True)
    t.start()
    r = c.get(url)
    t.join(5)
    return r


@pytest.fixture
def short_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_routes, "MAX_STREAM_SECONDS", 0.8)
    monkeypatch.setattr(live_routes, "HEARTBEAT_SECONDS", 0.2)


def test_stream_needs_a_signed_in_user(client: TestClient) -> None:
    assert client.get("/api/live/stream").status_code == 401


def test_stream_sends_hello_messages_and_heartbeats(admin: TestClient, short_streams: None) -> None:
    did, _ = _agent_pc(admin)
    r = _stream(admin, [{"t": "device", "id": did, "what": ["events"]}, {"t": "alerts"}])
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "no-transform" in r.headers["cache-control"]
    assert r.text.startswith("retry: ")
    assert ": hb" in r.text
    frames = _frames(r.text)
    assert frames[0] == {"t": "hello"}
    assert {"t": "device", "id": did, "what": ["events"]} in frames and {"t": "alerts"} in frames
    assert le.bus.count() == 0  # the stream let go of its queue


def test_stream_says_resync_when_the_browser_missed_messages(admin: TestClient, short_streams: None) -> None:
    le.bus.publish({"t": "alerts"})
    r = _stream(admin, [], url=f"/api/live/stream?last={le.bus.seq - 1}")
    assert _frames(r.text)[0] == {"t": "resync"}
    r = _stream(admin, [], url=f"/api/live/stream?last={le.bus.seq}")
    assert _frames(r.text)[0] == {"t": "hello"}


def test_stream_filters_by_rights_and_scope(admin: TestClient, short_streams: None) -> None:
    mine = room_id(admin, "BR1", "R2")
    staff = staff_client(admin, "liveviewer", ["devices.view"], {"all": False, "branch_ids": [], "room_ids": [mine]})
    with _db(admin) as db:
        inside = db.scalars(select(Device).where(Device.room_id == mine)).first()
        outside = db.scalars(
            select(Device).where(Device.room_id.is_not(None), Device.room_id != mine, Device.type == "pc")
        ).first()
        assert inside is not None and outside is not None
        inside_id, outside_id = inside.id, outside.id
    msgs = [
        {"t": "device", "id": inside_id, "what": ["status"]},
        {"t": "device", "id": outside_id, "what": ["status"]},
        {"t": "alerts"},  # no alerts.view
        {"t": "sessions"},  # no rdp.view
        {"t": "devices"},
    ]
    frames = _frames(_stream(staff, msgs).text)
    assert {"t": "device", "id": inside_id, "what": ["status"]} in frames
    assert all(f.get("id") != outside_id for f in frames)
    assert {"t": "alerts"} not in frames and {"t": "sessions"} not in frames
    assert {"t": "devices"} in frames
    # Hidden messages still move the last event id on (a no-op "seen" frame), so a reconnect is not a "resync".
    assert frames.count({"t": "seen"}) == 3


def test_scoped_batch_checks_devices_with_one_query(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    mine = room_id(admin, "BR1", "R2")
    staff = staff_client(admin, "liveviewer2", ["devices.view"], {"all": False, "branch_ids": [], "room_ids": [mine]})
    with _db(admin) as db:
        ids = [d.id for d in db.scalars(select(Device).limit(5))]
        user = db.scalars(select(User).where(User.username == "liveviewer2")).one()
        viewer = live_routes.Viewer(user.id, frozenset({"devices.view"}), live_routes.Scope.for_user(db, user))
    calls: list[list[int]] = []
    real = live_routes._visible

    def spy(app: Any, scope: Any, dids: list[int]) -> set[int]:
        calls.append(list(dids))
        return real(app, scope, dids)

    monkeypatch.setattr(live_routes, "_visible", spy)
    flt = live_routes._Filter(staff.app, viewer)
    msgs = [{"t": "device", "id": i, "what": ["status"]} for i in ids]

    async def run() -> None:
        await flt.prefetch(msgs)
        for m in msgs:
            await flt.allowed(m)
        await flt.prefetch(msgs)  # cached now

    asyncio.run(run())
    assert len(calls) == 1 and sorted(calls[0]) == sorted(ids)


def test_stream_limit_per_user(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_routes, "MAX_STREAMS_PER_USER", 0)
    r = admin.get("/api/live/stream")
    assert r.status_code == 429 and r.json()["code"] == "too_many_streams"


def test_stream_ends_when_the_user_signs_out(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_routes, "MAX_STREAM_SECONDS", 10.0)
    monkeypatch.setattr(live_routes, "HEARTBEAT_SECONDS", 0.1)
    monkeypatch.setattr(live_routes, "RECHECK_SECONDS", 0.3)

    def sign_out() -> None:
        until = time.monotonic() + 5
        while le.bus.count() == 0 and time.monotonic() < until:
            time.sleep(0.01)
        with _db(admin) as db:
            u = db.scalars(select(User).where(User.username == DEV_ADMIN_USER)).one()
            u.session_version = (u.session_version or 0) + 1  # what logout / a password change does
            db.commit()

    t = threading.Thread(target=sign_out, daemon=True)
    t.start()
    started = time.monotonic()
    r = admin.get("/api/live/stream")
    t.join(5)
    assert r.status_code == 200
    assert time.monotonic() - started < 5  # ended at the next check, not after 10 s
