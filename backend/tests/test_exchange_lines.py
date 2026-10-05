"""Trading lines (kind "exchange"): model + migrations, line/group state, market hours, events, API,
line checker targets and Zabbix host setup."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic.config import Config
from conftest import branch_id, db_url_for, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from alembic import command
from app import exchange_lines as exl
from app import market_hours as mh
from app import windows_updates as wu
from app.db import BACKEND_DIR, make_engine, make_sessionmaker
from app.exchange_lines import ProbeResult
from app.live import LiveState, refresh
from app.models import Device, Event, Line
from app.providers.base import LineLive
from app.providers.demo import DemoProvider
from app.providers.zabbix import (
    ZabbixClient,
    ZabbixError,
    ZabbixProvider,
    ensure_line_host,
    index_probe_items,
    map_exchange_probes,
    remove_line_host,
    set_checker_targets,
    uptime_30d,
    uptime_today,
)

# 2026-09-28 is a Monday. 05:30 UTC = 11:00 IST.
MON_11_IST = datetime(2026, 9, 28, 5, 30, tzinfo=UTC)
MON_22_IST = datetime(2026, 9, 28, 16, 30, tzinfo=UTC)
SAT_11_IST = datetime(2026, 9, 26, 5, 30, tzinfo=UTC)
CHECKER = "HO-SR-APP01"  # the demo's line checker


# ---- Migrations ----------------------------------------------------------------------------------


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def _insert(engine: Any, sql: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(sql))


def _json(value: Any) -> Any:
    # A raw SELECT gives JSON as text on SQLite, but already decoded on PostgreSQL.
    return json.loads(value) if isinstance(value, str | bytes) else value


def test_migrations_0008_0011_up_and_down(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m8.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0007")
    engine = make_engine(url)
    try:
        _insert(
            engine,
            "INSERT INTO lines (name, kind, isp, static_ips, created_at) "
            "VALUES ('Old', 'leased', 'Jio', '[]', '2026-09-01 00:00:00')",
        )
        command.upgrade(cfg, "0008")
        with engine.connect() as conn:
            row = conn.execute(text("SELECT kind, probe_ips, exchange FROM lines WHERE name = 'Old'")).one()
        assert row[0] == "internet" and _json(row[1]) == [] and row[2] is None
        _insert(
            engine,
            "INSERT INTO lines (name, kind, isp, static_ips, exchange, created_at) "
            "VALUES ('X', 'exchange', 'Tata', '[]', 'MCX', '2026-09-01 00:00:00')",
        )
        # 0011: the single exchange becomes the segment list; the agent method is the default.
        command.upgrade(cfg, "0011")
        with engine.connect() as conn:
            row = conn.execute(text("SELECT segments, check_method, member FROM lines WHERE name = 'X'")).one()
            old = conn.execute(text("SELECT segments, check_method FROM lines WHERE name = 'Old'")).one()
        assert _json(row[0]) == ["MCX"] and row[1] == "agent" and row[2] is None
        assert _json(old[0]) == [] and old[1] is None
        command.downgrade(cfg, "0007")
        with engine.connect() as conn:
            kinds = {r[0] for r in conn.execute(text("SELECT kind FROM lines"))}
        assert kinds == {"leased"}
        command.upgrade(cfg, "head")
    finally:
        engine.dispose()


def test_one_alembic_head() -> None:
    from alembic.script import ScriptDirectory

    heads = ScriptDirectory.from_config(_cfg("sqlite://")).get_heads()
    assert len(heads) == 1, heads


# ---- Market hours --------------------------------------------------------------------------------


def test_market_hours_defaults_and_mcx_evening() -> None:
    nse, mcx = mh.default_for("NSE"), mh.default_for(["MCX"])
    assert (nse.start, nse.end, nse.days) == ("09:00", "15:30", [0, 1, 2, 3, 4])
    assert (mcx.start, mcx.end) == ("09:00", "23:30")
    # A line carrying several segments is in market hours when any of them trades.
    both = mh.default_for(["NSE", "BSE", "MCX"])
    assert (both.start, both.end) == ("09:00", "23:30")
    assert (mh.default_for(["BSE", "NCDEX"]).end, mh.default_for([]).end) == ("17:00", "15:30")
    assert mh.is_open(nse, MON_11_IST) and mh.is_open(mcx, MON_11_IST)
    # 22:00 IST: NSE closed, MCX evening session open.
    assert not mh.is_open(nse, MON_22_IST) and mh.is_open(mcx, MON_22_IST) and mh.is_open(both, MON_22_IST)
    # 23:30 IST sharp: MCX closed. 08:59 IST: nothing open. Saturday: closed.
    assert not mh.is_open(mcx, datetime(2026, 9, 28, 18, 0, tzinfo=UTC))
    assert not mh.is_open(mcx, datetime(2026, 9, 28, 3, 29, tzinfo=UTC))
    assert not mh.is_open(nse, SAT_11_IST) and not mh.is_open(mcx, SAT_11_IST)


def test_mcx_closes_at_23_55_in_the_us_winter() -> None:
    mcx = mh.default_for("MCX")
    assert (mcx.end, mcx.winter_end) == ("23:30", "23:55")
    assert mh.default_for("NSE").winter_end is None and mh.default_for(["NSE", "MCX"]).winter_end == "23:55"

    def ist(*a: int) -> datetime:
        return datetime(*a, tzinfo=mh.IST)

    # US summer time ends Sunday 1 Nov 2026 and starts again Sunday 14 Mar 2027.
    assert not mh.is_open(mcx, ist(2026, 10, 30, 23, 40))  # Friday, summer: closed at 23:30
    assert mh.is_open(mcx, ist(2026, 11, 2, 23, 40)) and not mh.is_open(mcx, ist(2026, 11, 2, 23, 55))
    assert mh.is_open(mcx, ist(2027, 3, 12, 23, 40)) and not mh.is_open(mcx, ist(2027, 3, 15, 23, 40))
    assert (mh.close_on(mcx, date(2026, 11, 2)), mh.close_on(mcx, date(2026, 10, 5))) == ("23:55", "23:30")
    # The power and Windows-update rules name today's close.
    assert wu.open_now([("NSE", mh.default_for("NSE")), ("MCX", mcx)], ist(2026, 11, 2, 23, 40)) == (["MCX"], "23:55")
    # Own hours that keep the default close keep the shift; other own hours don't. Saving the default is "not set".
    sat = mh.effective(["MCX"], {"start": "09:00", "end": "23:30", "days": [0, 1, 2, 3, 4, 5]})
    assert sat.winter_end == "23:55" and sat.days == [0, 1, 2, 3, 4, 5]
    assert mh.effective(["MCX"], {"start": "10:00", "end": "22:00", "days": [0]}).winter_end is None
    assert mh.validate({"start": "09:00", "end": "23:30", "days": [0, 1, 2, 3, 4]}) == mcx
    # Job snapshots keep it (as_dict -> validate).
    assert mh.validate(mcx.as_dict()).winter_end == "23:55"
    with pytest.raises(ValueError, match="HH:MM"):
        mh.validate({**mcx.as_dict(), "winter_end": "late"})


def test_market_hours_validation_and_windows() -> None:
    with pytest.raises(ValueError, match="HH:MM"):
        mh.validate({"start": "9", "end": "15:30", "days": [0]})
    with pytest.raises(ValueError, match="after the start"):
        mh.validate({"start": "15:30", "end": "09:00", "days": [0]})
    with pytest.raises(ValueError, match="at least one day"):
        mh.validate({"start": "09:00", "end": "15:30", "days": []})
    assert mh.effective(["MCX"], {"start": "bad"}) == mh.default_for("MCX")  # broken saved value -> default
    # One full week: 5 sessions; Saturday/Sunday skipped. Clipped at both ends.
    wins = mh.windows(mh.default_for("NSE"), MON_11_IST - timedelta(days=2), MON_11_IST + timedelta(days=5))
    assert len(wins) == 5
    assert wins[0] == (datetime(2026, 9, 28, 3, 30, tzinfo=UTC), datetime(2026, 9, 28, 10, 0, tzinfo=UTC))
    clipped = mh.windows(mh.default_for("NSE"), MON_11_IST, MON_11_IST + timedelta(days=1))
    assert clipped[0] == (MON_11_IST, datetime(2026, 9, 28, 10, 0, tzinfo=UTC))  # 11:00 -> 15:30 IST
    assert mh.today_window(mh.default_for("NSE"), MON_11_IST) == (datetime(2026, 9, 28, 3, 30, tzinfo=UTC), MON_11_IST)
    assert mh.today_window(mh.default_for("NSE"), SAT_11_IST) is None


def test_uptime_counts_only_market_hours() -> None:
    win = (datetime(2026, 9, 28, 3, 30, tzinfo=UTC), datetime(2026, 9, 28, 10, 0, tzinfo=UTC))
    samples = [
        (win[0] - timedelta(hours=1), 0.0),  # before the open: ignored
        (win[0] + timedelta(minutes=1), 1.0),
        (win[0] + timedelta(minutes=2), 1.0),
        (win[0] + timedelta(minutes=3), 0.0),
        (win[0] + timedelta(minutes=4), 1.0),
        (win[1] + timedelta(minutes=5), 0.0),  # after the close: ignored
    ]
    assert mh.uptime_from_samples(samples, [win]) == 75.0
    assert mh.uptime_from_samples([], [win]) is None
    # Hourly buckets: 15:00-16:00 IST counts only its first half hour.
    last_hour = datetime(2026, 9, 28, 9, 30, tzinfo=UTC)
    assert mh.uptime_from_buckets([(last_hour, 3600, 0.0), (last_hour - timedelta(hours=1), 3600, 1.0)], [win]) == 66.67


# ---- Line and group state ---------------------------------------------------------------------------


def _line(i: int, member: str = "Member A", isp: str = "Tata", role: str | None = None, **kw: Any) -> Line:
    kw.setdefault("segments", ["NSE"])
    return Line(id=i, name=f"{member} {isp}", kind="exchange", isp=isp, member=member, pair_role=role, **kw)


def test_line_state_from_probe_ips() -> None:
    ok = ProbeResult("10.0.0.1", ok=True, latency_ms=4.0, loss_pct=0.0)
    ok2 = ProbeResult("10.0.0.2", ok=True, latency_ms=6.0, loss_pct=0.0)
    dead = ProbeResult("10.0.0.3", ok=False, loss_pct=100.0)
    assert exl.line_state([ok, ok2], 50) == ("up", 5.0, 0.0)
    assert exl.line_state([ok, dead], 50)[0] == "degraded"  # one gateway IP fails
    assert exl.line_state([dead], 50) == ("down", None, 100.0)
    assert exl.line_state([ProbeResult("10.0.0.4")], 50) == ("unknown", None, None)
    assert exl.line_state([], 50)[0] == "unknown"
    lossy = ProbeResult("10.0.0.5", ok=True, latency_ms=4.0, loss_pct=3.0)
    assert exl.line_state([lossy], 50)[0] == "degraded"  # loss > 2 %
    slow = ProbeResult("10.0.0.6", ok=True, latency_ms=60.0, loss_pct=0.0)
    assert exl.line_state([slow], 50)[0] == "degraded" and exl.line_state([slow], 80)[0] == "up"


def test_group_state_titles_and_single_line() -> None:
    tata, airtel = _line(1, role="primary"), _line(2, isp="Airtel", role="backup")
    pair = [airtel, tata]
    g = "Member A"
    assert exl.pair_state(g, pair, {1: "up", 2: "up"}) == ("ok", "Member A: all 2 lines up")
    assert exl.pair_state(g, pair, {1: "down", 2: "up"}) == ("backup", "Member A running on backup (Airtel)")
    state, title = exl.pair_state(g, pair, {1: "up", 2: "down"})
    assert state == "backup" and title == "Member A backup line down (Airtel), running on Tata"
    assert exl.pair_state(g, pair, {1: "down", 2: "down"}) == ("lost", "Member A connectivity lost")
    assert exl.pair_state(g, pair, {1: "up", 2: "degraded"})[0] == "degraded"
    assert exl.pair_state(g, pair, {})[0] == "unknown"
    assert exl.pair_state(g, pair, {1: "down"})[0] == "unknown"  # the other line has no data
    assert exl.pair_label(g, pair) == "Member A — primary Tata, backup Airtel"
    # A group with a single line (e.g. a BSE colo line).
    colo = _line(3, member="BSE colo", segments=["BSE"])
    assert exl.pair_label("BSE colo", [colo]) == "BSE colo — Tata (single line, no backup)"
    assert exl.pair_state("BSE colo", [colo], {3: "down"}) == ("lost", "BSE colo connectivity lost")
    # Groups: by member; without a member by segments; a custom group wins. Pairs first, then single lines.
    mcx = _line(4, member="", segments=["MCX", "NSE"])
    assert exl.group_key(mcx) == "NSE+MCX" and exl.segments(mcx) == ["NSE", "MCX"]
    assert exl.group_key(_line(5, pair_group="NSE-FO")) == "NSE-FO"
    statuses = exl.pair_statuses([mcx, colo, tata, airtel], {1: "up", 2: "up", 3: "down", 4: "up"}, MON_22_IST)
    assert [(p.group, p.state, p.market_open, p.segments) for p in statuses] == [
        ("Member A", "ok", False, ["NSE"]),
        ("BSE colo", "lost", False, ["BSE"]),
        ("NSE+MCX", "ok", True, ["NSE", "MCX"]),  # MCX evening session
    ]
    assert statuses[0].member == "Member A" and statuses[2].member is None


def test_exchange_events_follow_market_hours() -> None:
    tata, airtel = _line(1, role="primary"), _line(2, isp="Airtel", role="backup")
    lines = [tata, airtel]
    up = {1: "up", 2: "up"}
    # First refresh after start: no events.
    assert exl.exchange_events(lines, {1: None, 2: None}, {1: "down", 2: "up"}, MON_11_IST) == []
    ev = exl.exchange_events(lines, up, {1: "down", 2: "up"}, MON_11_IST)
    assert [(e.severity, e.kind, e.title, e.line_id) for e in ev] == [
        ("warning", "exchange_on_backup", "Member A running on backup (Airtel)", 1)
    ]
    ev = exl.exchange_events(lines, {1: "down", 2: "up"}, {1: "down", 2: "down"}, MON_11_IST)
    assert [(e.severity, e.kind, e.title) for e in ev] == [("critical", "exchange_lost", "Member A connectivity lost")]
    # Outside market hours (22:00 IST for an NSE-only member) the same changes are info.
    ev = exl.exchange_events(lines, up, {1: "down", 2: "down"}, MON_22_IST)
    assert [(e.severity, e.kind) for e in ev] == [("info", "exchange_lost")]
    ev = exl.exchange_events(lines, {1: "down", 2: "down"}, up, MON_11_IST)
    assert [(e.severity, e.kind, e.title) for e in ev] == [
        ("info", "exchange_restored", "Member A connectivity restored")
    ]
    # A member that also carries MCX is still in market hours at 22:00.
    evening = [
        _line(1, role="primary", segments=["NSE", "MCX"]),
        _line(2, isp="Airtel", role="backup", segments=["NSE", "MCX"]),
    ]
    ev = exl.exchange_events(evening, up, {1: "down", 2: "down"}, MON_22_IST)
    assert [(e.severity, e.kind) for e in ev] == [("critical", "exchange_lost")]
    # Degraded only: no event. A single-line group reports its own line.
    assert exl.exchange_events(lines, up, {1: "degraded", 2: "up"}, MON_11_IST) == []
    colo = _line(5, member="BSE colo", segments=["BSE"])
    ev = exl.exchange_events([colo], {5: "up"}, {5: "down"}, MON_11_IST)
    assert [(e.severity, e.kind, e.title) for e in ev] == [("critical", "line_down", "BSE colo Tata is down")]
    ev = exl.exchange_events([colo], {5: "down"}, {5: "up"}, MON_22_IST)
    assert [(e.severity, e.kind) for e in ev] == [("info", "line_up")]


def test_checker_targets_collects_every_line_of_a_device() -> None:
    a = _line(1, probe_ips=["192.0.2.1", "192.0.2.2"], check_method="agent", check_device_id=7)
    b = _line(2, probe_ips=["192.0.2.2", "192.0.2.3"], check_device_id=7)  # method not set = agent
    c = _line(3, probe_ips=["192.0.2.9"], check_method="server", check_device_id=7)
    d = _line(4, probe_ips=["192.0.2.8"], check_method="agent", check_device_id=8)
    assert exl.checker_targets([a, b, c, d], 7) == ["192.0.2.1", "192.0.2.2", "192.0.2.3"]
    assert exl.checker_targets([a, b, c, d], 9) == []


# ---- API --------------------------------------------------------------------------------------------


def _device_id(admin: TestClient, hostname: str) -> int:
    items = admin.get("/api/devices", params={"q": hostname}).json()["items"]
    return int(next(d["id"] for d in items if d["hostname"] == hostname))


def _xline(admin: TestClient, **kw: Any) -> Any:
    body = {
        "name": "Member C Tata",
        "kind": "exchange",
        "member": "Member C",
        "segments": ["MCX", "NSE"],
        "isp": "Tata",
        "branch_id": branch_id(admin, "HO"),
        "probe_ips": ["192.0.2.10", "192.0.2.10", " 192.0.2.11 "],
        "check_device_id": _device_id(admin, CHECKER),
        **kw,
    }
    return admin.post("/api/lines", json=body)


def test_api_demo_trading_lines_and_groups(admin: TestClient) -> None:
    body = admin.get("/api/lines").json()
    xs = [x for x in body["items"] if x["kind"] == "exchange"]
    assert [x["name"] for x in xs] == [
        "Member A Tata",
        "Member A Airtel",
        "Member B Tata",
        "Member B Airtel",
        "BSE colo Tata",
    ]
    for x in xs:
        assert x["probe_ips"] and len(x["probe_checks"]) == len(x["probe_ips"])
        assert x["static_ips"] == [] and x["static_ip_checks"] == []
        assert x["latency_threshold_ms"] == 50 and x["market_hours"]["days"] == [0, 1, 2, 3, 4]
        assert isinstance(x["market_open"], bool) and x["market_uptime_30d_pct"] > 99
        assert x["check_method"] == "agent" and x["check_device_name"] == CHECKER
        top = 10.5 if "MCX" in x["segments"] else 8.5
        assert all(1.5 <= c["latency_ms"] <= top for c in x["probe_checks"]), x
    by = {x["name"]: x for x in xs}
    assert by["Member A Airtel"]["state"] == "degraded" and by["Member A Airtel"]["loss_pct"] > 2
    assert all(by[n]["state"] == "up" for n in by if n != "Member A Airtel")
    assert by["Member A Tata"]["segments"] == ["NSE", "BSE", "MCX"]
    assert by["Member A Tata"]["market_hours"] == {
        "start": "09:00",
        "end": "23:30",
        "days": [0, 1, 2, 3, 4],
        "winter_end": "23:55",
    }
    assert by["Member B Tata"]["market_hours"]["end"] == "15:30"
    pairs = {p["group"]: p for p in body["pairs"]}
    assert [p["group"] for p in body["pairs"]] == ["Member A", "Member B", "BSE colo"]
    assert pairs["Member B"]["label"] == "Member B — primary Tata, backup Airtel" and pairs["Member B"]["state"] == "ok"
    assert pairs["Member A"]["state"] == "degraded" and pairs["Member A"]["segments"] == ["NSE", "BSE", "MCX"]
    assert pairs["BSE colo"]["label"] == "BSE colo — Tata (single line, no backup)"
    assert pairs["BSE colo"]["line_ids"] == [by["BSE colo Tata"]["id"]]
    m = admin.get(f"/api/lines/{by['Member B Tata']['id']}/metrics?metric=loss&range=1h").json()
    assert m["unit"] == "%" and len(m["points"]) == 60


def test_api_create_edit_validate_and_audit(admin: TestClient) -> None:
    r = _xline(admin)
    assert r.status_code == 201, r.text
    ln = r.json()
    assert ln["kind"] == "exchange" and ln["probe_ips"] == ["192.0.2.10", "192.0.2.11"]
    assert ln["segments"] == ["NSE", "MCX"] and ln["member"] == "Member C" and ln["pair_group"] == "Member C"
    assert ln["market_hours"] == {"start": "09:00", "end": "23:30", "days": [0, 1, 2, 3, 4], "winter_end": "23:55"}
    assert ln["market_hours_custom"] is False and ln["check_method"] == "agent" and ln["check_device_name"] == CHECKER
    audit = admin.get("/api/audit?action=line.create").json()["items"][0]
    assert audit["target_id"] == ln["id"] and audit["detail"]["probe_ips"] == ["192.0.2.10", "192.0.2.11"]

    # Custom hours are kept; the segments' default is stored as "not set".
    hours = {"start": "10:00", "end": "17:00", "days": [0, 1, 2, 3, 4, 5]}
    r = admin.patch(
        f"/api/lines/{ln['id']}", json={"market_hours": hours, "latency_threshold_ms": 20, "pair_role": "primary"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["market_hours"] == {**hours, "winter_end": None} and r.json()["market_hours_custom"] is True
    assert r.json()["latency_threshold_ms"] == 20 and r.json()["pair_role"] == "primary"
    default = {"start": "09:00", "end": "23:30", "days": [0, 1, 2, 3, 4]}
    assert admin.patch(f"/api/lines/{ln['id']}", json={"market_hours": default}).json()["market_hours_custom"] is False
    # Dropping MCX moves the default hours to NSE's.
    r = admin.patch(f"/api/lines/{ln['id']}", json={"segments": ["NSE"]})
    assert r.json()["segments"] == ["NSE"] and r.json()["market_hours"]["end"] == "15:30"
    # The server method needs no checker device.
    r = admin.patch(f"/api/lines/{ln['id']}", json={"check_method": "server", "check_device_id": 1})
    assert r.json()["check_method"] == "server" and r.json()["check_device_id"] is None
    assert admin.get("/api/audit?action=line.update").json()["items"][0]["target_id"] == ln["id"]

    switch = _device_id(admin, "HO-SR-SW01")
    bad = [
        {"segments": []},  # a trading line carries at least one segment
        {"segments": ["LSE"]},
        {"probe_ips": ["2001:db8::1"]},  # IPv4 only
        {"probe_ips": ["192.0.2"]},
        {"probe_ips": ["127.0.0.1"]},
        {"probe_ips": [f"192.0.2.{i}" for i in range(1, 10)]},  # more than 8
        {"market_hours": {"start": "16:00", "end": "10:00", "days": [0]}},
        {"market_hours": {"start": "09:00", "end": "15:30", "days": [9]}},
        {"latency_threshold_ms": 0},
        {"pair_role": "spare"},
        {"check_method": "fax"},
        {"check_device_id": switch},  # a switch can't run the collector
    ]
    for patch in bad:
        r = _xline(admin, **patch)
        assert r.status_code == 422, (patch, r.text)
    assert _xline(admin, check_device_id=999999).status_code == 404

    # Changing the kind away from exchange drops the trading settings.
    r = admin.patch(f"/api/lines/{ln['id']}", json={"kind": "internet"})
    assert r.status_code == 200
    body = r.json()
    assert (
        body["segments"] == [] and body["member"] is None and body["probe_ips"] == [] and body["market_hours"] is None
    )
    # "leased" (the name before migration 0008) still works and means an internet line.
    r = admin.post("/api/lines", json={"name": "Old style", "kind": "leased"})
    assert r.status_code == 201 and r.json()["kind"] == "internet"
    for x in (ln["id"], r.json()["id"]):
        assert admin.delete(f"/api/lines/{x}").status_code == 204


def test_api_needs_devices_manage(admin: TestClient) -> None:
    viewer = staff_client(admin, "lineviewer", ["lines.view"], {"all": True, "branch_ids": [], "room_ids": []})
    assert viewer.get("/api/lines").status_code == 200
    r = viewer.post(
        "/api/lines", json={"name": "X", "kind": "exchange", "segments": ["NSE"], "probe_ips": ["192.0.2.1"]}
    )
    assert r.status_code == 403


def test_live_refresh_raises_group_events(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    class Down(DemoProvider):
        def __init__(self) -> None:
            super().__init__()
            self.down: set[str] = set()

        def line_live(self, lines: list[Line]) -> dict[int, LineLive]:
            out = super().line_live(lines)
            for ln in lines:
                if ln.name in self.down:
                    out[ln.id] = LineLive(state="down", probe_checks=[ProbeResult(ip, ok=False) for ip in ln.probe_ips])
            return out

    monkeypatch.setattr("app.live.utcnow", lambda: MON_11_IST)
    provider = Down()
    factory = make_sessionmaker(admin.app.state.engine)  # type: ignore[attr-defined]
    state = LiveState(0)
    with factory() as db:
        assert refresh(db, provider, state, force=True)
        provider.down = {"Member B Tata"}
        refresh(db, provider, state, force=True)
        provider.down = {"Member B Tata", "Member B Airtel"}
        refresh(db, provider, state, force=True)
        provider.down = set()
        refresh(db, provider, state, force=True)
        rows = db.scalars(select(Event).where(Event.kind.like("exchange_%")).order_by(Event.id)).all()
        got = [(e.severity, e.kind, e.title) for e in rows if e.at == MON_11_IST]
    assert got == [
        ("warning", "exchange_on_backup", "Member B running on backup (Airtel)"),
        ("critical", "exchange_lost", "Member B connectivity lost"),
        ("info", "exchange_restored", "Member B connectivity restored"),
    ]
    ov = admin.get("/api/overview").json()
    assert ov["lines"]["exchange"]["total"] == 5


# ---- Zabbix (mocked API) ----------------------------------------------------------------------------


def _transport(handlers: dict[str, Any], calls: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        fn = handlers.get(body["method"])
        if fn is None:
            err = {"code": -32602, "message": "Invalid params.", "data": body["method"]}
            return httpx.Response(200, json={"jsonrpc": "2.0", "error": err, "id": body["id"]})
        return httpx.Response(200, json={"jsonrpc": "2.0", "result": fn(body["params"]), "id": body["id"]})

    return httpx.MockTransport(handler)


def _handlers(
    existing_items: list[dict[str, Any]] | None = None, hosts: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "host.get": lambda p: hosts or [],
        "hostgroup.get": lambda p: [],
        "hostgroup.create": lambda p: {"groupids": ["88"]},
        "host.create": lambda p: {"hostids": ["30001"]},
        "host.update": lambda p: {"hostids": [p["hostid"]]},
        "host.massadd": lambda p: {"hostids": [h["hostid"] for h in p["hosts"]]},
        "template.get": lambda p: [{"templateid": "10500", "host": "Orbit Line Checker"}],
        "usermacro.create": lambda p: {"hostmacroids": ["900"]},
        "usermacro.update": lambda p: {"hostmacroids": [p["hostmacroid"]]},
        "hostinterface.get": lambda p: [{"interfaceid": "7", "ip": "192.0.2.1", "main": "1", "type": "1"}],
        "hostinterface.update": lambda p: {"interfaceids": [p["interfaceid"]]},
        "item.get": lambda p: existing_items or [],
        "item.create": lambda p: {"itemids": [str(i) for i in range(len(p))]},
        "item.delete": lambda p: {"itemids": p},
        "host.delete": lambda p: {"hostids": p},
        "trigger.get": lambda p: [],
        "history.get": lambda p: [],
        "trend.get": lambda p: [],
    }


def test_ensure_line_host_creates_host_and_ping_items() -> None:
    calls: list[dict[str, Any]] = []
    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(), calls))
    line = _line(12, probe_ips=["192.0.2.1", "192.0.2.2"], segments=["NSE", "BSE"])
    assert ensure_line_host(client, line, "Orbit/Lines") == "30001"
    methods = [c["method"] for c in calls]
    assert methods == [
        "host.get",
        "hostgroup.get",
        "hostgroup.create",
        "host.create",
        "hostinterface.get",
        "item.get",
        "item.create",
    ]
    create = calls[3]["params"]
    assert create["host"] == "orbit-line-12" and create["name"] == "Line Member A Tata"
    assert create["groups"] == [{"groupid": "88"}]
    assert {"tag": "orbit", "value": "line"} in create["tags"] and {"tag": "segments", "value": "NSE,BSE"} in create[
        "tags"
    ]
    items = calls[-1]["params"]
    keys = sorted(i["key_"] for i in items)
    assert keys == sorted(
        f"{k}[{ip},5,200,,1000{m}]"
        for ip in ("192.0.2.1", "192.0.2.2")
        for k, m in (("icmpping", ""), ("icmppingsec", ",avg"), ("icmppingsec", ",max"), ("icmppingloss", ""))
    )
    assert all(
        i["type"] == 3 and i["delay"] == "30s" and i["hostid"] == "30001" and i["interfaceid"] == "7" for i in items
    )


def test_ensure_line_host_updates_items_and_remove() -> None:
    calls: list[dict[str, Any]] = []
    old = [
        {"itemid": "1", "key_": "icmpping[192.0.2.1,5,200,,1000]"},
        {"itemid": "2", "key_": "icmpping[192.0.2.99,5,200,,1000]"},
    ]
    client = ZabbixClient(
        "http://z", "T", transport=_transport(_handlers(old, hosts=[{"hostid": "555", "host": "orbit-line-12"}]), calls)
    )
    line = _line(12, probe_ips=["192.0.2.1"], zabbix_host_id="555")
    assert ensure_line_host(client, line) == "555"
    methods = [c["method"] for c in calls]
    assert "host.create" not in methods and "host.update" in methods
    created = next(c for c in calls if c["method"] == "item.create")["params"]
    assert len(created) == 3  # the existing icmpping item is kept
    assert next(c for c in calls if c["method"] == "item.delete")["params"] == ["2"]
    with pytest.raises(ZabbixError):
        ensure_line_host(client, _line(13, probe_ips=[]))

    # Removal only deletes Orbit's own host.
    calls.clear()
    tagged = [{"hostid": "555", "host": "orbit-line-12", "tags": [{"tag": "orbit", "value": "line"}]}]
    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(hosts=tagged), calls))
    assert remove_line_host(client, line) is True and calls[-1]["method"] == "host.delete"
    manual = [{"hostid": "555", "host": "Trading router", "tags": []}]
    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(hosts=manual), []))
    assert remove_line_host(client, line) is False


def test_set_checker_targets_links_template_and_macro() -> None:
    calls: list[dict[str, Any]] = []
    bare = [{"hostid": "77", "parentTemplates": [{"templateid": "1", "host": "Orbit Windows"}], "macros": []}]
    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(hosts=bare), calls))
    set_checker_targets(client, "77", ["192.0.2.1", "192.0.2.2"])
    assert [c["method"] for c in calls] == ["host.get", "template.get", "host.massadd", "usermacro.create"]
    assert calls[2]["params"] == {"hosts": [{"hostid": "77"}], "templates": [{"templateid": "10500"}]}
    assert calls[3]["params"] == {"hostid": "77", "macro": "{$ORBIT.LINE.TARGETS}", "value": "192.0.2.1,192.0.2.2"}

    # Already linked: only the macro changes, and only when its value differs.
    linked = [
        {
            "hostid": "77",
            "parentTemplates": [{"templateid": "10500", "host": "Orbit Line Checker"}],
            "macros": [{"hostmacroid": "900", "macro": "{$ORBIT.LINE.TARGETS}", "value": "192.0.2.1"}],
        }
    ]
    calls.clear()
    client = ZabbixClient("http://z", "T", transport=_transport(_handlers(hosts=linked), calls))
    set_checker_targets(client, "77", [])
    assert [c["method"] for c in calls] == ["host.get", "usermacro.update"] and calls[1]["params"]["value"] == ""
    calls.clear()
    set_checker_targets(client, "77", ["192.0.2.1"])
    assert [c["method"] for c in calls] == ["host.get"]

    # The template must be imported first.
    no_tpl = _handlers(hosts=bare)
    no_tpl["template.get"] = lambda p: []
    client = ZabbixClient("http://z", "T", transport=_transport(no_tpl, []))
    with pytest.raises(ZabbixError, match="Orbit Line Checker"):
        set_checker_targets(client, "77", ["192.0.2.1"])


def test_add_trading_line_in_zabbix_mode(admin: TestClient) -> None:
    factory = make_sessionmaker(admin.app.state.engine)  # type: ignore[attr-defined]
    with factory() as db:
        checker = db.scalar(select(Device).where(Device.hostname == CHECKER))
        assert checker is not None
        checker.zabbix_host_id = "77"
        db.commit()
    calls: list[dict[str, Any]] = []
    hosts = [{"hostid": "77", "parentTemplates": [], "macros": []}]
    handlers = _handlers()
    # Only the checker's host exists: lookups by id find it, lookups by name ("orbit-line-<id>") don't.
    handlers["host.get"] = lambda p: hosts if p.get("hostids") == ["77"] else []
    client = ZabbixClient("http://z", "T", transport=_transport(handlers, calls))
    admin.app.state.provider = ZabbixProvider(client, cache_seconds=0)  # type: ignore[attr-defined]

    # Agent method (the default): the checker gets the template and the targets of all its lines.
    r = _xline(admin)
    assert r.status_code == 201, r.text
    macro = next(c for c in calls if c["method"] == "usermacro.create")["params"]
    assert macro["hostid"] == "77" and macro["value"].split(",")[-2:] == ["192.0.2.10", "192.0.2.11"]
    assert "172.19.10.1" in macro["value"]  # the demo lines on the same checker are kept
    assert not any(c["method"] == "host.create" for c in calls)
    assert r.json()["state"] == "unknown" and [c["ok"] for c in r.json()["probe_checks"]] == [None, None]

    # Server method: the line gets its own host with simple checks.
    calls.clear()
    r = admin.patch(f"/api/lines/{r.json()['id']}", json={"check_method": "server"})
    assert r.status_code == 200, r.text
    assert any(c["method"] == "host.create" and c["params"]["host"] == f"orbit-line-{r.json()['id']}" for c in calls)

    # Zabbix refuses: 502 and nothing is saved.
    broken = dict(handlers)
    broken.pop("usermacro.create")
    admin.app.state.provider = ZabbixProvider(
        ZabbixClient("http://z", "T", transport=_transport(broken, [])), cache_seconds=0
    )  # type: ignore[attr-defined]
    before = len(admin.get("/api/lines").json()["items"])
    r = _xline(admin, name="Member C Airtel")
    assert r.status_code == 502 and r.json()["code"] == "zabbix_error"
    assert len(admin.get("/api/lines").json()["items"]) == before


def _item(itemid: str, key: str, value: Any, clock: datetime, vt: int = 0, hostid: str = "1") -> dict[str, Any]:
    return {
        "itemid": itemid,
        "hostid": hostid,
        "key_": key,
        "lastvalue": str(value),
        "lastclock": str(int(clock.timestamp())),
        "value_type": str(vt),
    }


def test_map_exchange_probes_server_agent_and_stale() -> None:
    now = MON_11_IST
    server = index_probe_items(
        [
            _item("1", "icmpping[192.0.2.1,5,200,,1000]", 1, now, 3),
            _item("2", "icmppingsec[192.0.2.1,5,200,,1000,avg]", 0.0042, now),
            _item("3", "icmppingsec[192.0.2.1,5,200,,1000,max]", 0.0071, now),
            _item("4", "icmppingloss[192.0.2.1,5,200,,1000]", 0, now),
            _item("5", "icmpping[192.0.2.3,5,200,,1000]", 1, now - timedelta(minutes=10), 3),  # stale
        ],
        "server",
    )
    agent = index_probe_items(
        [
            _item("11", "orbit.linecheck.ok[192.0.2.2]", 1, now, 3),
            _item("12", "orbit.linecheck.ms[192.0.2.2]", 6.5, now),
            _item("13", "orbit.linecheck.loss[192.0.2.2]", 20, now),
            _item("14", "orbit.linecheck.ok[192.0.2.3]", 0, now, 3),
            _item("15", "orbit.linecheck.ok[192.0.2.1]", 0, now, 3),
        ],
        "agent",
    )
    line = _line(1, probe_ips=["192.0.2.1", "192.0.2.2", "192.0.2.3", "192.0.2.4"], check_method="server")
    probes, ok_items = map_exchange_probes(line, server, agent, now)
    by = {p.ip: p for p in probes}
    assert (by["192.0.2.1"].ok, by["192.0.2.1"].latency_ms, by["192.0.2.1"].max_ms, by["192.0.2.1"].source) == (
        True,
        4.2,
        7.1,
        "server",
    )
    assert (by["192.0.2.2"].latency_ms, by["192.0.2.2"].loss_pct, by["192.0.2.2"].source) == (6.5, 20.0, "agent")
    # The server's item is stale, so the agent's answer is used: down.
    assert (by["192.0.2.3"].ok, by["192.0.2.3"].source, by["192.0.2.3"].loss_pct) == (False, "agent", 100.0)
    assert by["192.0.2.4"].ok is None
    assert [i["itemid"] for i in ok_items] == ["1", "11", "14"]
    assert exl.line_state(probes, 50)[0] == "degraded"
    # Agent method: the checker PC's answer comes first.
    probes, _ = map_exchange_probes(line, server, agent, now, agent_first=True)
    assert {p.ip: p.source for p in probes}["192.0.2.1"] == "agent"


def test_market_uptime_from_zabbix_history_and_trends() -> None:
    win = mh.today_window(mh.default_for("NSE"), MON_11_IST)
    assert win is not None
    t0 = int(win[0].timestamp())
    rows = [
        {"itemid": "1", "clock": str(t0 + 5), "value": "0"},
        {"itemid": "2", "clock": str(t0 + 7), "value": "1"},  # same 30 s slot: the other IP answered -> up
        {"itemid": "1", "clock": str(t0 + 35), "value": "0"},
        {"itemid": "2", "clock": str(t0 + 36), "value": "0"},
        {"itemid": "1", "clock": str(t0 + 65), "value": "1"},
        {"itemid": "1", "clock": str(t0 + 95), "value": "1"},
    ]
    assert uptime_today(rows, win) == 75.0
    assert uptime_today(rows, None) is None
    wins = mh.windows(mh.default_for("NSE"), win[0], win[0] + timedelta(hours=1))
    trends = [
        {"itemid": "1", "clock": str(t0), "value_avg": "0.5"},
        {"itemid": "2", "clock": str(t0), "value_avg": "0.9"},  # the best IP of the hour counts
    ]
    assert uptime_30d(trends, wins) == 90.0
