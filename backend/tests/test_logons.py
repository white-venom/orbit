from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import branch_id, db_url_for, make_settings, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select

from app.db import make_engine, make_sessionmaker, run_migrations
from app.live import LiveState, refresh
from app.logons import logon_type_label, logons_out, password_check_ids, store_logons
from app.main import create_app
from app.models import Device, LogonEvent
from app.providers.base import LiveLogon
from app.providers.demo import DemoProvider
from app.providers.zabbix import KEY_LOGONS, ZabbixProvider, map_logons

ITEM_KEYS = {
    "id",
    "at",
    "event",
    "username",
    "domain",
    "logon_type",
    "logon_type_label",
    "source_ip",
    "source_host",
    "source_device_id",
    "reconnect",
    "repeat_count",
    "first_at",
    "password_check",
    "in_rdp_session",
    "device_id",
    "hostname",
    "user_name",
    "branch_name",
    "room_name",
}


def test_logons_shape_and_order(admin: TestClient) -> None:
    r = admin.get("/api/logons?limit=200")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total"] > 1000  # 14 days of demo history
    items = data["items"]
    assert len(items) == 200
    assert set(items[0]) == ITEM_KEYS
    ats = [i["at"] for i in items]
    assert ats == sorted(ats, reverse=True)
    for i in items:
        assert i["event"] in {"logon", "logoff", "failed", "lock", "unlock"}
        assert i["at"].endswith("Z")
        assert i["hostname"]
        if i["in_rdp_session"] is not None:
            # A wrong password typed inside a Remote Desktop session (lock screen or admin prompt), not the console.
            assert i["event"] == "failed" and i["logon_type_label"] == "Password prompt"
        elif i["logon_type"] is not None:
            assert i["logon_type_label"] == logon_type_label(i["logon_type"])


def test_logons_filters(admin: TestClient) -> None:
    failed = admin.get("/api/logons?event=failed&limit=500").json()
    assert failed["total"] > 0
    assert all(i["event"] == "failed" for i in failed["items"])

    rdp = admin.get("/api/logons?event=logon&limit=500").json()["items"]
    remote = [i for i in rdp if i["logon_type"] == 10]
    assert remote and all(i["logon_type_label"] == "Remote Desktop" and i["source_ip"] for i in remote)
    assert any(i["source_host"] and i["source_host"].startswith("BR") for i in remote)

    pc = admin.get("/api/devices?q=HO-R1-PC01").json()["items"][0]
    one = admin.get(f"/api/logons?device_id={pc['id']}&limit=500").json()
    assert one["total"] > 0 and all(i["device_id"] == pc["id"] for i in one["items"])
    user = one["items"][0]["username"]
    by_user = admin.get(f"/api/logons?username={user.upper()}&limit=500").json()
    assert by_user["total"] > 0 and all(user in i["username"] for i in by_user["items"])

    now = datetime.now(UTC)
    since = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    until = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    window = admin.get("/api/logons", params={"from": since, "to": until, "limit": 500}).json()
    assert all(since <= i["at"] <= until for i in window["items"])
    everything = admin.get("/api/logons?limit=1").json()["total"]
    assert window["total"] < everything

    page2 = admin.get("/api/logons?limit=5&offset=5").json()["items"]
    page1 = admin.get("/api/logons?limit=10").json()["items"]
    assert [i["id"] for i in page2] == [i["id"] for i in page1[5:]]

    assert admin.get("/api/logons?event=bogus").status_code == 422
    assert admin.get("/api/logons?limit=501").status_code == 422


def test_logons_scope_and_permission(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    c = staff_client(admin, "br1logons", ["devices.view"], {"all": False, "branch_ids": [br1], "room_ids": []})
    items = c.get("/api/logons?limit=500").json()["items"]
    # Branch 1 devices, plus the head office RDP servers that serve Branch 1 (read-only).
    served = {d["id"] for d in c.get("/api/devices?type=rdp_server").json()["items"]}
    assert items and all(i["branch_name"] == "Branch 1" or i["device_id"] in served for i in items)
    # HO device history is hidden (filtered out, not an error).
    ho = admin.get("/api/devices?q=HO-R1-PC01").json()["items"][0]
    assert c.get(f"/api/logons?device_id={ho['id']}").json() == {"items": [], "total": 0}

    nope = staff_client(admin, "nologons", ["rdp.view"], {"all": True, "branch_ids": [], "room_ids": []})
    r = nope.get("/api/logons")
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


def test_device_detail_last_logons(admin: TestClient) -> None:
    pc = admin.get("/api/devices?q=HO-R2-PC03").json()["items"][0]
    d = admin.get(f"/api/devices/{pc['id']}").json()
    last = d["last_logons"]
    assert 0 < len(last) <= 10
    assert all(i["device_id"] == pc["id"] for i in last)
    assert [i["at"] for i in last] == sorted((i["at"] for i in last), reverse=True)


def _event(at: datetime, **kw: Any) -> LiveLogon:
    base: dict[str, Any] = {"event": "logon", "username": "neha.ho", "logon_type": 2, "logon_id": "0x1234"}
    base.update(kw)
    return LiveLogon(at=at, **base)


def test_store_logons_dedup(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    with TestClient(app), make_sessionmaker(app.state.engine)() as db:
        device = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC01"))
        assert device is not None
        at = datetime(2030, 1, 1, 4, 0, tzinfo=UTC)
        batch = [
            _event(at),
            _event(at),  # same event twice in one batch
            _event(at, event="failed", logon_id=""),
            _event(at + timedelta(hours=8), event="logoff", logon_type=None),
        ]
        assert store_logons(db, device.id, batch) == 3
        db.commit()
        # The next pull overlaps the previous one: nothing is stored twice.
        assert store_logons(db, device.id, [_event(at), _event(at, event="failed", logon_id="")]) == 0
        # The second of an admin's two linked logon sessions (same second, same user and type): stored once.
        assert store_logons(db, device.id, [_event(at, logon_id="0x9999")]) == 0
        assert store_logons(db, device.id, [_event(at, logon_type=10, logon_id="0x9999")]) == 1  # another logon type
        db.commit()
        n = db.scalar(select(func.count()).select_from(LogonEvent).where(LogonEvent.at >= at))
        assert n == 4


def _lab_case(
    db: Any, device_id: int, bg_id: str, console_id: str, check_id: str, console_first: bool, off_id: str | None = None
) -> LogonEvent:
    """Lab L11: a background sign-in (15:59:48 to 16:00:45) overlaps a console sign-in that starts at 16:00:28; later a
    quick password check. Returns the check logon. `console_first`: the console logon is stored first."""
    day = datetime(2031, 3, 1, 15, 59, 48, tzinfo=UTC)

    def ev(s: int, event: str, logon_id: str) -> LogonEvent:
        return LogonEvent(
            device_id=device_id,
            at=day + timedelta(seconds=s),
            event=event,
            username="Administrator",
            logon_type=2,
            logon_id=logon_id,
        )

    rows = [ev(0, "logon", bg_id), ev(40, "logon", console_id), ev(57, "logoff", bg_id if off_id is None else off_id)]
    if console_first:
        rows = [rows[1], rows[0], rows[2]]
    check = ev(312, "logon", check_id)
    db.add_all([*rows, check, ev(313, "logoff", check_id)])
    db.commit()
    return check


@pytest.mark.parametrize("console_first", [False, True])
def test_logoff_ends_only_its_own_logon_session(tmp_path: Path, console_first: bool) -> None:
    app = create_app(make_settings(tmp_path))
    with TestClient(app), make_sessionmaker(app.state.engine)() as db:
        devices = db.scalars(select(Device).where(Device.hostname.in_(("HO-R1-PC01", "HO-R1-PC02")))).all()
        with_ids, no_ids = devices[0], devices[1]
        # With logon ids: the background logoff does not end the console session, so the check is a password check.
        c1 = _lab_case(db, with_ids.id, "0x1d66a3", "0x1d6a00", "0x1d7000", console_first)
        assert password_check_ids(db, [c1]) == {c1.id}
        shown = [r for r in logons_out(db, [c1]) if r.id == c1.id]
        assert shown[0].password_check is True
        # Without logon ids: the old user + time rule says the console session ended, so it looks like a sign-in.
        c2 = _lab_case(db, no_ids.id, "", "", "", console_first)
        assert password_check_ids(db, [c2]) == set()
        # Only the background logoff's id is unknown: it falls back to the time rule too.
        third = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC03"))
        assert third is not None
        c3 = _lab_case(db, third.id, "0x1d66a3", "0x1d6a00", "0x1d7001", console_first, off_id="")
        assert password_check_ids(db, [c3]) == set()


class LogonProvider(DemoProvider):
    def __init__(self) -> None:
        super().__init__()
        self.device_id: int | None = None

    def logon_events(self, devices: list[Device]) -> dict[int, list[LiveLogon]]:
        assert self.device_id is not None
        at = datetime(2030, 2, 1, 4, 0, tzinfo=UTC)
        return {self.device_id: [_event(at), _event(at + timedelta(minutes=5), event="lock", logon_type=None)]}


def test_refresh_pulls_logons_without_duplicates(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    with TestClient(app), make_sessionmaker(app.state.engine)() as db:
        provider = LogonProvider()
        provider.device_id = db.scalar(select(Device.id).where(Device.hostname == "HO-R1-PC02"))
        state = LiveState(0)
        before = db.scalar(select(func.count()).select_from(LogonEvent)) or 0
        assert refresh(db, provider, state, force=True)
        assert refresh(db, provider, state, force=True)
        after = db.scalar(select(func.count()).select_from(LogonEvent)) or 0
        assert after == before + 2


def test_migration_creates_logon_events(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "fresh.db")
    run_migrations(url)
    insp = inspect(make_engine(url))
    assert "logon_events" in insp.get_table_names()
    cols = {c["name"] for c in insp.get_columns("logon_events")}
    assert {
        "device_id",
        "at",
        "event",
        "username",
        "domain",
        "logon_type",
        "source_ip",
        "source_host",
        "logon_id",
    } <= cols
    uniques = insp.get_unique_constraints("logon_events")
    assert any(u["column_names"] == ["device_id", "at", "event", "username", "logon_id"] for u in uniques)


def test_map_logons() -> None:
    value = json.dumps(
        [
            {
                "at": "2026-09-25T03:40:12Z",
                "event": "logon",
                "user": "Pankaj",
                "domain": "WIN-OBU4J742GQC",
                "logon_type": 10,
                "source_ip": "10.10.1.100",
                "source_host": "BR1-R1-PC01",
                "logon_id": "0x3e1a2",
            },
            {"at": "2026-09-25T03:41:00Z", "event": "lock", "user": "Pankaj", "logon_type": None, "logon_id": None},
            {"at": "bad", "event": "logon", "user": "x"},
            {"at": "2026-09-25T03:41:00Z", "event": "reboot", "user": "x"},
            {"at": "2026-09-25T03:41:00Z", "event": "logon", "user": ""},
            "junk",
        ]
    )
    out = map_logons(value)
    assert [e.event for e in out] == ["logon", "lock"]
    assert out[0].source_host == "BR1-R1-PC01" and out[0].logon_type == 10 and out[0].logon_id == "0x3e1a2"
    assert out[1].logon_id == "" and out[1].domain is None
    assert map_logons("[]") == [] and map_logons("not json") == [] and map_logons(None) == []


class FakeZabbix:
    def __init__(self) -> None:
        self.history_calls: list[tuple[list[str], int]] = []

    def item_get(self, **_: Any) -> list[dict[str, Any]]:
        now = int(time.time())
        return [
            {
                "itemid": "900",
                "hostid": "10",
                "key_": KEY_LOGONS,
                "lastvalue": "[]",
                "lastclock": str(now),
                "value_type": "4",
            },
            {
                "itemid": "901",
                "hostid": "11",
                "key_": KEY_LOGONS,
                "lastvalue": "[]",
                "lastclock": "1",
                "value_type": "4",
            },
        ]

    def history_get(self, itemids: list[str], value_type: int, time_from: int, time_till: int) -> list[dict[str, Any]]:
        self.history_calls.append((itemids, value_type))
        value = [{"at": "2026-09-25T03:40:12Z", "event": "logon", "user": "pankaj", "logon_type": 2, "logon_id": "0x1"}]
        return [{"itemid": "900", "clock": str(time_till), "value": json.dumps(value)}]


def test_zabbix_provider_logon_events() -> None:
    fake = FakeZabbix()
    provider = ZabbixProvider(fake, cache_seconds=0)  # type: ignore[arg-type]
    devices = [Device(id=1, hostname="A", zabbix_host_id="10"), Device(id=2, hostname="B", zabbix_host_id="11")]
    out = provider.logon_events(devices)
    assert list(out) == [1] and out[1][0].username == "pankaj"
    # Only the item with a new value is read, as text history.
    assert fake.history_calls == [(["900"], 4)]
    # Throttled: a second call right away does not hit Zabbix.
    assert provider.logon_events(devices) == {}
    assert len(fake.history_calls) == 1
