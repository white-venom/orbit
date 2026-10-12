"""The live refresh also runs in the background (zabbix mode), and the offline event says when the data stopped.

Real case (audit 2026-09-28): the shared PC's agent went silent on 26 Sep 21:42 UTC, but "WIN-OBU4J742GQC is
offline" was only written on 28 Sep 06:33 UTC, when someone opened the dashboard (nothing ran in between)."""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import db_url_for, make_settings
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import live, main
from app.db import Base, make_engine, make_sessionmaker
from app.live import LiveState, live_loop, refresh
from app.models import Device, Event
from app.providers.base import DeviceLive, LiveSession
from app.providers.demo import DemoProvider
from app.timeutil import utcnow


class StubProvider(DemoProvider):
    """Live state per host name; counts refreshes; can hold a refresh open until `release` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.live: dict[str, DeviceLive] = {}
        self.calls = 0
        self.hold = False
        self.entered = threading.Event()
        self.release = threading.Event()

    def device_live(self, devices: list[Device]) -> dict[int, DeviceLive]:
        self.calls += 1
        self.entered.set()
        if self.hold:
            assert self.release.wait(10)
        return {d.id: self.live.get(d.hostname, DeviceLive()) for d in devices}

    def sessions(self, servers: list[Device]) -> dict[int, list[LiveSession]]:
        return {}


def _factory(tmp_path: Path, name: str = "live.db") -> Any:
    engine = make_engine(db_url_for(tmp_path, name))
    Base.metadata.create_all(engine)
    return make_sessionmaker(engine)


def _pc(db: Session, name: str = "WIN-OBU4J742GQC", **kw: Any) -> Device:
    d = Device(device_key=name, serial=name, hostname=name, type="shared_pc", state="approved", **kw)
    db.add(d)
    db.commit()
    return d


# ---- The offline event's time ----------------------------------------------------------------------------------


def test_offline_event_is_dated_when_the_data_stopped(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    provider = StubProvider()
    state = LiveState(0)
    now = utcnow()
    silent = now - timedelta(hours=34)  # the agent's last agent.ping (Zabbix keeps its time)
    with factory() as db:
        _pc(db, last_seen_at=silent - timedelta(minutes=1), last_online_state="online")
        provider.live["WIN-OBU4J742GQC"] = DeviceLive(online="offline", last_seen_at=silent)
        assert refresh(db, provider, state, force=True)
        off = db.scalars(select(Event).where(Event.kind == "device_offline")).one()
        assert off.title == "WIN-OBU4J742GQC is offline" and off.severity == "warning"
        assert off.at == silent  # not when Orbit happened to look

        # Back online: now.
        provider.live["WIN-OBU4J742GQC"] = DeviceLive(online="online", last_seen_at=utcnow())
        assert refresh(db, provider, state, force=True)
        back = db.scalars(select(Event).where(Event.kind == "device_online")).one()
        assert back.at >= now and back.at > off.at


def test_offline_event_never_before_the_previous_state_event(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    provider = StubProvider()
    state = LiveState(0)
    now = utcnow()
    with factory() as db:
        pc = _pc(db, last_seen_at=now - timedelta(minutes=10), last_online_state="online")
        # "Back online" was written after the agent's last ping (the check runs every 30 s).
        db.add(Event(at=now - timedelta(minutes=5), severity="info", kind="device_online", title="x", device_id=pc.id))
        db.commit()
        provider.live[pc.hostname] = DeviceLive(online="offline", last_seen_at=now - timedelta(minutes=9))
        refresh(db, provider, state, force=True)
        off = db.scalars(select(Event).where(Event.kind == "device_offline")).one()
        assert off.at == now - timedelta(minutes=5)  # kept after "back online" so the list reads in order

        # No data time at all: now.
        pc2 = _pc(db, name="PC-NO-DATA", last_online_state="online")
        provider.live[pc2.hostname] = DeviceLive(online="offline")
        refresh(db, provider, state, force=True)
        off2 = db.scalars(select(Event).where(Event.kind == "device_offline", Event.device_id == pc2.id)).one()
        assert off2.at >= now


# ---- One refresh at a time ------------------------------------------------------------------------------------


def test_request_and_background_refresh_never_overlap(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    provider = StubProvider()
    provider.hold = True
    state = LiveState(0)
    results: list[bool] = []

    def background() -> None:
        with factory() as db:
            results.append(refresh(db, provider, state))

    worker = threading.Thread(target=background)
    worker.start()
    assert provider.entered.wait(10)  # the background run holds the lock now
    with factory() as db:
        started = time.monotonic()
        assert refresh(db, provider, state) is False  # a request doesn't wait and doesn't run a second refresh
        assert time.monotonic() - started < 1
    assert provider.calls == 1
    provider.release.set()
    worker.join(10)
    assert results == [True] and provider.calls == 1

    # Right after a run, the next one within the interval is skipped (a request just refreshed).
    state.interval = 3600
    with factory() as db:
        assert refresh(db, provider, state) is False
    assert provider.calls == 1


# ---- The background loop ----------------------------------------------------------------------------------------


def test_loop_runs_until_stopped_and_survives_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "LOOP_MIN_WAIT", 0.01)
    factory = _factory(tmp_path)
    provider = StubProvider()
    state = LiveState(0)
    broken = {"left": 1}

    def flaky_factory() -> Session:
        if broken["left"]:
            broken["left"] -= 1
            raise RuntimeError("database is down")  # logged by the loop, then retried
        return factory()  # type: ignore[no-any-return]

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(live_loop(flaky_factory, provider, state, stop))
        for _ in range(500):
            if provider.calls >= 2:
                break
            await asyncio.sleep(0.01)
        assert provider.calls >= 2  # it keeps refreshing on its own
        stop.set()
        await asyncio.wait_for(task, timeout=5)  # and returns promptly once asked to stop
        calls = provider.calls
        await asyncio.sleep(0.05)
        assert provider.calls == calls

    asyncio.run(scenario())
    assert broken["left"] == 0


def test_loop_waits_for_a_running_refresh_before_it_stops(tmp_path: Path) -> None:
    factory = _factory(tmp_path)
    provider = StubProvider()
    provider.hold = True
    state = LiveState(30)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(live_loop(factory, provider, state, stop))
        while not provider.entered.is_set():
            await asyncio.sleep(0.01)
        stop.set()
        await asyncio.sleep(0.05)
        assert not task.done()  # the refresh in progress is not cut off
        provider.release.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert provider.calls == 1 and state.last > 0


def test_app_runs_the_loop_in_zabbix_mode_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Any, ...]] = []

    async def fake_loop(factory: Any, provider: Any, state: Any, stop: asyncio.Event) -> None:
        seen.append((factory, provider, state))
        await stop.wait()
        seen.append(("stopped",))

    async def idle(*_: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(main, "live_loop", fake_loop)
    monkeypatch.setattr(main, "_zabbix_sync_loop", idle)
    monkeypatch.setattr(main, "usage_loop", idle)
    settings = make_settings(tmp_path, data_source="zabbix", zabbix_url="http://127.0.0.1:9/api_jsonrpc.php")
    app = main.create_app(settings)
    with TestClient(app):
        for _ in range(100):
            if seen:
                break
            time.sleep(0.01)
        assert seen and seen[0] == (app.state.sessionmaker, app.state.provider, app.state.live_state)
    assert seen[-1] == ("stopped",)  # shutdown stopped it cleanly

    seen.clear()
    (tmp_path / "demo").mkdir()
    with TestClient(main.create_app(make_settings(tmp_path / "demo", auto_seed=False))):
        pass
    assert seen == []  # demo mode: requests refresh lazily, no background loop


def test_zabbix_sync_runs_every_60_seconds_and_never_overlaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """New PCs reach Pending within a minute (user, 12 Oct: 60 s instead of 300 s). A run that takes longer than the
    interval never overlaps the next one: the wait starts only when a run has ended."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    from app.config import Settings
    from app.providers import zabbix as zbx

    assert Settings.model_fields["zabbix_sync_seconds"].default == 60
    settings = make_settings(tmp_path)
    assert settings.zabbix_sync_seconds == 60

    steps: list[str] = []
    running = 0
    peak = 0

    def slow_sync(db: Any, client: Any) -> zbx.SyncResult:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        steps.append("start")
        time.sleep(0.05)  # a slow run
        steps.append("end")
        running -= 1
        return zbx.SyncResult()

    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        steps.append("wait")
        if len(waits) >= 3:
            raise asyncio.CancelledError

    provider = object.__new__(zbx.ZabbixProvider)
    provider.client = None  # type: ignore[assignment]
    app = SimpleNamespace(state=SimpleNamespace(provider=provider, settings=settings, sessionmaker=nullcontext))
    monkeypatch.setattr(zbx, "sync_hosts", slow_sync)
    monkeypatch.setattr(main.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main._zabbix_sync_loop(app))  # type: ignore[arg-type]
    assert waits == [60, 60, 60]
    assert steps == ["start", "end", "wait"] * 3 and peak == 1
