"""Data used per device and network card (app/data_usage.py): the trend/history maths, the Zabbix job with a fake
client, the migration, the device list fields + sort, the per-device endpoint, top users, demo numbers, scope."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from conftest import branch_id, db_url_for, login, make_settings, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from alembic import command
from app import data_usage as du
from app.db import BACKEND_DIR, make_engine
from app.main import create_app
from app.models import Branch, Device, DeviceDataUsage, Network, Room
from app.providers.demo import DemoProvider

# 2026-09-28 12:50 IST (a Monday).
NOW = datetime(2026, 9, 28, 7, 20, tzinfo=UTC)
TODAY = date(2026, 9, 28)
YESTERDAY = date(2026, 9, 27)


# ---- Maths ---------------------------------------------------------------------------------------------------


def test_ist_day_window() -> None:
    start, end = du.day_window(TODAY)
    assert start == datetime(2026, 9, 27, 18, 30, tzinfo=UTC) and end == datetime(2026, 9, 28, 18, 30, tzinfo=UTC)
    assert du.ist_day(datetime(2026, 9, 27, 18, 29, tzinfo=UTC)) == YESTERDAY
    assert du.ist_day(datetime(2026, 9, 27, 18, 30, tzinfo=UTC)) == TODAY


def test_trend_bytes_splits_the_hour_across_ist_midnight_and_uses_num() -> None:
    start, end = (x.timestamp() for x in du.day_window(TODAY))
    h18 = datetime(2026, 9, 27, 18, 0, tzinfo=UTC).timestamp()
    rows = [
        {"clock": str(int(h18)), "num": "60", "value_avg": "8000000"},  # 8 Mbps = 1 MB/s, half inside the day
        {"clock": str(int(h18 + 3600)), "num": "30", "value_avg": "8000000"},  # agent sent values for 30 min only
        {"clock": str(int(h18 + 7200)), "num": "0", "value_avg": "8000000"},  # no values: ignored
    ]
    b, had, last_end = du.trend_bytes(rows, start, end, 60)
    assert had and last_end == h18 + 7200
    assert b == pytest.approx(1800 * 1e6 + 1800 * 1e6)


def test_history_bytes_caps_gaps() -> None:
    t0 = datetime(2026, 9, 28, 7, 0, tzinfo=UTC).timestamp()
    rows = [{"clock": str(int(t0 + 60 * i)), "value": "8000"} for i in range(0, 6)]  # 1000 B/s
    rows.append({"clock": str(int(t0 + 3600)), "value": "8000"})  # after a 55 min gap: only 3 min counted
    b, had = du.history_bytes(rows, t0, t0 + 7200, 60)
    assert had and b == pytest.approx(5 * 60 * 1000 + 180 * 1000)
    # Only the part inside the window counts.
    b2, _ = du.history_bytes(rows, t0 + 120, t0 + 240, 60)
    assert b2 == pytest.approx(120 * 1000)


def test_parse_delay_and_items() -> None:
    assert du.parse_delay("1m") == 60 and du.parse_delay("30s") == 30 and du.parse_delay("{$X}") == 60
    items = du.index_if_items(
        [
            {
                "itemid": "1",
                "hostid": "10",
                "key_": 'net.if.in["{AB-12}"]',
                "name": "Interface Ethernet: bits received",
                "delay": "1m",
                "value_type": "3",
                "tags": [{"tag": "interface", "value": "Realtek PCIe GbE Family Controller"}],
            },
            {"itemid": "2", "hostid": "10", "key_": 'net.if.out["{AB-12}"]', "name": "Interface Ethernet: bits sent"},
            {"itemid": "3", "hostid": "10", "key_": "net.if.in[ifHCInOctets.3]", "name": "x"},  # SNMP: skipped
            {"itemid": "4", "hostid": "10", "key_": "net.if.discovery", "name": "x"},
        ]
    )
    assert [(i.itemid, i.direction, i.label) for i in items] == [
        ("1", "in", "Realtek PCIe GbE Family Controller"),
        ("2", "out", "Ethernet"),
    ]


def test_match_card_by_name_or_description() -> None:
    cards = [
        {"interface": "Ethernet", "description": "Realtek PCIe GbE Family Controller", "ip": "192.168.5.10"},
        {"interface": "Ethernet 2", "description": "Intel I219-V", "ip": "192.168.72.10"},
    ]
    assert du.match_card("ethernet 2", cards)["ip"] == "192.168.72.10"  # type: ignore[index]
    assert du.match_card("Realtek PCIe GbE Family Controller", cards)["interface"] == "Ethernet"  # type: ignore[index]
    assert du.match_card("Wi-Fi", cards) is None


# ---- The Zabbix job ---------------------------------------------------------------------------------------------


class FakeZabbix:
    def __init__(self, items: list[dict[str, Any]], trends: list[dict[str, Any]], history: list[dict[str, Any]]):
        self.items, self.trends, self.history = items, trends, history
        self.calls: list[str] = []

    def call(self, method: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        self.calls.append(method)
        assert method == "item.get" and params["selectTags"]
        return [it for it in self.items if it["hostid"] in params["hostids"]]

    def trend_get(self, itemids: list[str], time_from: int, time_till: int) -> list[dict[str, Any]]:
        self.calls.append("trend.get")
        return [r for r in self.trends if r["itemid"] in itemids and time_from <= int(r["clock"]) <= time_till]

    def history_get(self, itemids: list[str], vt: int, time_from: int, time_till: int) -> list[dict[str, Any]]:
        self.calls.append("history.get")
        return [r for r in self.history if r["itemid"] in itemids and time_from <= int(r["clock"]) <= time_till]


def _session(tmp_path: Path) -> Any:
    from app.db import Base, make_sessionmaker

    engine = make_engine(db_url_for(tmp_path, "du.db"))
    Base.metadata.create_all(engine)
    return make_sessionmaker(engine)()


def _fixture_fleet(db: Any) -> tuple[Device, Device]:
    b = Branch(name="Head Office", code="HO", is_head_office=True)
    db.add(b)
    db.flush()
    r = Room(branch_id=b.id, name="Dealing", code="R1")
    db.add(r)
    db.add(Network(cidr="192.168.5.0/24", name="Office", purpose="office"))
    db.add(Network(cidr="192.168.72.0/24", name="Trading", purpose="trading"))
    db.flush()
    a = Device(
        device_key="A",
        serial="A",
        hostname="HO-R1-PC01",
        type="pc",
        state="approved",
        room_id=r.id,
        zabbix_host_id="10",
        primary_ip="192.168.5.10",
        ips=[
            {"interface": "Ethernet", "description": "Realtek PCIe GbE Family Controller", "ip": "192.168.5.10"},
        ],
    )
    t = Device(
        device_key="T",
        serial="T",
        hostname="HO-R1-TRD01",
        type="pc",
        state="approved",
        room_id=r.id,
        zabbix_host_id="20",
        primary_ip="192.168.72.10",
        ips=[{"interface": "Ethernet 2", "ip": "192.168.72.10"}],
    )
    db.add_all([a, t])
    db.flush()
    return a, t


def _items() -> list[dict[str, Any]]:
    def it(itemid: str, host: str, key: str, label: str) -> dict[str, Any]:
        return {
            "itemid": itemid,
            "hostid": host,
            "key_": key,
            "name": f"Interface {label}: bits",
            "delay": "1m",
            "value_type": "3",
            "tags": [{"tag": "interface", "value": label}],
        }

    return [
        it("101", "10", 'net.if.in["{G1}"]', "Realtek PCIe GbE Family Controller"),
        it("102", "10", 'net.if.out["{G1}"]', "Realtek PCIe GbE Family Controller"),
        it("201", "20", 'net.if.in["{G2}"]', "Ethernet 2"),
        it("202", "20", 'net.if.out["{G2}"]', "Ethernet 2"),
        it("999", "10", "net.if.in[ifHCInOctets.3]", "port 3"),  # SNMP style: ignored
    ]


def _trends_and_history() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    trends, history = [], []
    first = datetime(2026, 9, 26, 18, 0, tzinfo=UTC)
    rates = {"101": 8e6, "102": 8e5, "201": 16e6, "202": 1.6e5}  # bits per second
    hour = first
    while hour < datetime(2026, 9, 28, 7, 0, tzinfo=UTC):  # trends up to the hour that ended at 07:00 UTC
        for i, v in rates.items():
            trends.append({"itemid": i, "clock": str(int(hour.timestamp())), "num": "60", "value_avg": str(v)})
        hour += timedelta(hours=1)
    t0 = datetime(2026, 9, 28, 7, 0, tzinfo=UTC)
    for m in range(0, 21):  # 07:00 .. 07:20 UTC, one value a minute
        for i, v in rates.items():
            history.append({"itemid": i, "clock": str(int((t0 + timedelta(minutes=m)).timestamp())), "value": str(v)})
    return trends, history


def test_run_zabbix_usage_today_yesterday_backfill_and_idempotent(tmp_path: Path) -> None:
    db = _session(tmp_path)
    a, t = _fixture_fleet(db)
    # A already has rows (normal 2-day run); T is new (30-day back-fill, but trends exist for 2 days only).
    db.add(DeviceDataUsage(device_id=a.id, day=date(2026, 9, 1), interface="Ethernet", rx_bytes=1, tx_bytes=1))
    db.commit()
    trends, history = _trends_and_history()
    client = FakeZabbix(_items(), trends, history)

    res = du.run_zabbix_usage(db, client, NOW)
    assert res.devices == 2 and res.items == 4 and res.backfilled == 1

    def row(dev: Device, day: date) -> DeviceDataUsage:
        return db.scalars(
            select(DeviceDataUsage).where(DeviceDataUsage.device_id == dev.id, DeviceDataUsage.day == day)
        ).one()

    # Today so far = 18:30 UTC .. 07:20 UTC = 46 200 s; 8 Mbps = 1 MB/s received, a tenth of it sent.
    ra = row(a, TODAY)
    assert ra.interface == "Ethernet" and ra.ip == "192.168.5.10" and ra.cidr == "192.168.5.0/24"
    assert ra.purpose == "office"
    assert ra.rx_bytes == pytest.approx(46_200 * 1_000_000, rel=1e-6)
    assert ra.tx_bytes == pytest.approx(46_200 * 100_000, rel=1e-6)
    assert row(a, YESTERDAY).rx_bytes == pytest.approx(86_400 * 1_000_000, rel=1e-6)
    rt = row(t, TODAY)
    assert rt.interface == "Ethernet 2" and rt.purpose == "trading"
    assert rt.rx_bytes == pytest.approx(46_200 * 2_000_000, rel=1e-6)
    # The back-fill found no trends before 26 Sep: no rows (no data is not zero).
    assert {r.day for r in db.scalars(select(DeviceDataUsage).where(DeviceDataUsage.device_id == t.id))} == {
        date(2026, 9, 26),
        YESTERDAY,
        TODAY,
    }
    assert row(t, date(2026, 9, 26)).rx_bytes == pytest.approx(1800 * 2_000_000, rel=1e-6)  # 18:30-19:00 UTC

    # A second run replaces the values: no double counting, no duplicate rows.
    count = len(db.scalars(select(DeviceDataUsage)).all())
    du.run_zabbix_usage(db, client, NOW)
    db.expire_all()
    assert len(db.scalars(select(DeviceDataUsage)).all()) == count
    assert row(a, TODAY).rx_bytes == pytest.approx(46_200 * 1_000_000, rel=1e-6)
    db.close()


def test_run_zabbix_usage_without_devices_or_items(tmp_path: Path) -> None:
    db = _session(tmp_path)
    client = FakeZabbix([], [], [])
    assert du.run_zabbix_usage(db, client, NOW).devices == 0 and client.calls == []
    _fixture_fleet(db)
    db.commit()
    res = du.run_zabbix_usage(db, client, NOW)
    assert res.devices == 2 and res.items == 0 and res.rows_written == 0
    db.close()


def test_prune_keeps_400_days(tmp_path: Path) -> None:
    db = _session(tmp_path)
    a, _ = _fixture_fleet(db)
    db.add(DeviceDataUsage(device_id=a.id, day=TODAY - timedelta(days=401), interface="x", rx_bytes=1, tx_bytes=1))
    db.add(DeviceDataUsage(device_id=a.id, day=TODAY - timedelta(days=10), interface="x", rx_bytes=1, tx_bytes=1))
    db.commit()
    assert du.prune(db, NOW) == 1
    assert len(db.scalars(select(DeviceDataUsage)).all()) == 1
    db.close()


# ---- Migration ---------------------------------------------------------------------------------------------------


def _cfg(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    cfg.attributes["configure_logger"] = False
    return cfg


def test_migration_0012_up_and_down(tmp_path: Path) -> None:
    url = db_url_for(tmp_path, "m12.db")
    cfg = _cfg(url)
    command.upgrade(cfg, "0011")
    engine = make_engine(url)
    try:
        new = {"device_data_usage", "site_usage", "syslog_cursors"}
        assert not new & set(inspect(engine).get_table_names())
        command.upgrade(cfg, "0012")
        assert new <= set(inspect(engine).get_table_names())
        uqs = {u["name"] for u in inspect(engine).get_unique_constraints("site_usage")}
        assert "uq_site_usage_day" in uqs
        command.downgrade(cfg, "0011")
        assert not new & set(inspect(engine).get_table_names())
        command.upgrade(cfg, "head")
    finally:
        engine.dispose()


def test_one_alembic_head() -> None:
    from alembic.script import ScriptDirectory

    assert len(ScriptDirectory.from_config(_cfg("sqlite://")).get_heads()) == 1


# ---- API (demo numbers) ---------------------------------------------------------------------------------------


def _by_host(c: TestClient, **q: Any) -> dict[str, dict[str, Any]]:
    params = "&".join(f"{k}={v}" for k, v in q.items())
    return {d["hostname"]: d for d in c.get(f"/api/devices?limit=500&{params}").json()["items"]}


def test_demo_list_fields_and_sort(admin: TestClient) -> None:
    rows = _by_host(admin)
    pc = rows["HO-R1-PC01"]
    assert pc["data_today"]["rx_bytes"] > 0 and pc["data_7d"]["rx_bytes"] >= pc["data_today"]["rx_bytes"]
    assert pc["data_30d"]["rx_bytes"] >= pc["data_7d"]["rx_bytes"]
    # Agentless (RDP-only) PCs, switches and printers have no counters: null, never 0.
    assert all(d["data_today"] is None for d in rows.values() if d["discovered_by"] != "agent")
    assert all(d["data_today"] is None for d in rows.values() if d["type"] in ("switch", "printer"))

    ranked = admin.get("/api/devices?limit=500&sort=data_today").json()["items"]
    totals = [(d["data_today"]["rx_bytes"] + d["data_today"]["tx_bytes"]) if d["data_today"] else -1 for d in ranked]
    assert totals == sorted(totals, reverse=True) and totals[0] > 0
    assert admin.get("/api/devices?sort=data_30d&limit=3").json()["total"] == len(rows)
    assert admin.get("/api/devices?sort=bogus").status_code == 422


def test_demo_device_detail_cards_and_purposes(admin: TestClient) -> None:
    rows = _by_host(admin)
    shared = rows["HO-R1-SPC01"]  # office LAN + trading LAN
    r = admin.get(f"/api/devices/{shared['id']}/data-usage?range=7d")
    assert r.status_code == 200
    j = r.json()
    assert j["source"] == "demo" and j["range"] == "7d" and len(j["days"]) == 7
    assert j["days"][-1]["day"] == du.ist_today().isoformat()
    assert {c["interface"]: c["purpose"] for c in j["cards"]} == {"Ethernet": "office", "Ethernet 2": "trading"}
    assert {p["purpose"] for p in j["purposes"]} == {"office", "trading"}
    assert j["today"] == shared["data_today"] and j["last_30d"] == shared["data_30d"]
    week = sum(d["rx_bytes"] for d in j["days"])
    assert week == j["last_7d"]["rx_bytes"] == sum(c["total"]["rx_bytes"] for c in j["cards"])
    assert len(admin.get(f"/api/devices/{shared['id']}/data-usage").json()["days"]) == 30

    # No counters: an explicit "none".
    agentless = next(d for d in rows.values() if d["discovered_by"] == "rdp")
    j = admin.get(f"/api/devices/{agentless['id']}/data-usage").json()
    assert j["source"] == "none" and j["today"] is None and j["days"] == [] and j["cards"] == []
    assert admin.get("/api/devices/999999/data-usage").status_code == 404
    assert admin.get(f"/api/devices/{shared['id']}/data-usage?range=1y").status_code == 422


def test_demo_top_users(admin: TestClient) -> None:
    j = admin.get("/api/usage/top").json()
    assert j["range"] == "today" and j["source"] == "demo" and len(j["items"]) == 5
    assert all(i["type"] in ("pc", "shared_pc", "rdp_client") for i in j["items"])
    sums = [i["rx_bytes"] + i["tx_bytes"] for i in j["items"]]
    assert sums == sorted(sums, reverse=True)
    assert all(sum(p["rx_bytes"] for p in i["purposes"]) == i["rx_bytes"] for i in j["items"])
    everything = admin.get("/api/usage/top?kind=all&range=7d&limit=50").json()["items"]
    assert any(i["type"] == "rdp_server" for i in everything)


def test_scope_on_data_usage(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    c = staff_client(admin, "br1usage", ["devices.view"], {"all": False, "branch_ids": [br1], "room_ids": []})
    ho_pc = admin.get("/api/devices?q=HO-R1-PC01").json()["items"][0]
    assert c.get(f"/api/devices/{ho_pc['id']}/data-usage").status_code == 404
    visible = {d["id"] for d in c.get("/api/devices?limit=500").json()["items"]}
    top = c.get("/api/usage/top?kind=all&limit=50").json()["items"]
    assert top and {i["device_id"] for i in top} <= visible
    nobody = staff_client(admin, "noview", [], {"all": True, "branch_ids": [], "room_ids": []})
    assert nobody.get("/api/usage/top").status_code == 403


# ---- API (stored rows, like zabbix mode) ---------------------------------------------------------------------------


class StoredRowsProvider(DemoProvider):
    """Demo live data, but data usage read from the database (any provider not named "demo")."""

    name = "stored-test"


def test_stored_rows_list_detail_and_none(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    app.state.provider = StoredRowsProvider()
    with TestClient(app, base_url="http://testserver") as c:
        assert login(c).status_code == 200
        rows = _by_host(c)
        assert all(d["data_today"] is None for d in rows.values())  # nothing stored yet
        pc1, pc2 = rows["HO-R1-PC01"], rows["HO-R1-PC02"]
        assert c.get(f"/api/devices/{pc1['id']}/data-usage").json()["source"] == "none"
        today = du.ist_today()
        with app.state.sessionmaker() as db:
            for back in range(0, 10):
                day = today - timedelta(days=back)
                db.add(
                    DeviceDataUsage(
                        device_id=pc1["id"],
                        day=day,
                        interface="Ethernet",
                        ip="192.168.5.21",
                        cidr="192.168.5.0/24",
                        purpose="office",
                        rx_bytes=1000,
                        tx_bytes=100,
                    )
                )
            db.add(DeviceDataUsage(device_id=pc2["id"], day=today, interface="Ethernet", rx_bytes=5000, tx_bytes=0))
            db.commit()
        rows = _by_host(c)
        assert rows["HO-R1-PC01"]["data_today"] == {"rx_bytes": 1000, "tx_bytes": 100}
        assert rows["HO-R1-PC01"]["data_7d"] == {"rx_bytes": 7000, "tx_bytes": 700}
        assert rows["HO-R1-PC01"]["data_30d"] == {"rx_bytes": 10000, "tx_bytes": 1000}
        first = c.get("/api/devices?limit=2&sort=data_today").json()["items"]
        assert [d["hostname"] for d in first] == ["HO-R1-PC02", "HO-R1-PC01"]
        j = c.get(f"/api/devices/{pc1['id']}/data-usage?range=30d").json()
        assert j["source"] == "agent" and j["updated_at"] is not None
        assert sum(1 for d in j["days"] if d["rx_bytes"] is None) == 20  # days with no row are null, not 0
        assert j["cards"][0]["network_name"] is not None and j["purposes"] == [
            {"purpose": "office", "rx_bytes": 10000, "tx_bytes": 1000}
        ]
        top = c.get("/api/usage/top").json()
        assert top["source"] == "agent" and [i["hostname"] for i in top["items"]] == ["HO-R1-PC02", "HO-R1-PC01"]
