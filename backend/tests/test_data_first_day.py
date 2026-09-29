"""Data used on a new PC: "7 days" / "30 days" must not look like a full week or month when the device has data only
since a few days (audit 2026-09-28: DESKTOP-1SN61KF, approved on 28 Sep, showed the same number three times)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from conftest import login, make_settings
from fastapi.testclient import TestClient

from app import data_usage as du
from app.data_usage import DailyRow, totals_by_device
from app.main import create_app
from app.models import DeviceDataUsage
from app.providers.demo import DemoProvider


class StoredRowsProvider(DemoProvider):
    """Demo live data, but data usage read from the database (any provider not named "demo")."""

    name = "stored-test"


def _row(device_id: int, back: int, rx: int = 1_000) -> DailyRow:
    return DailyRow(device_id, du.ist_today() - timedelta(days=back), "Ethernet", "10.0.0.5", None, None, rx, 10)


def test_totals_know_their_first_day() -> None:
    today = du.ist_today()
    t = totals_by_device([_row(1, 0), _row(1, 1), _row(2, 0), _row(2, 12), _row(2, 45)], today)
    assert t[1]["7d"].first_day == t[1]["30d"].first_day == today - timedelta(days=1)
    assert t[2]["7d"].first_day == today and t[2]["30d"].first_day == today - timedelta(days=12)  # 45 days: outside


def test_new_pc_says_since_when(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    app.state.provider = StoredRowsProvider()
    today = du.ist_today()
    with TestClient(app, base_url="http://testserver") as c:
        assert login(c).status_code == 200
        items = {d["hostname"]: d for d in c.get("/api/devices?limit=500").json()["items"]}
        new_pc, old_pc = items["HO-R1-PC01"], items["HO-R1-PC02"]
        with app.state.sessionmaker() as db:
            # The new PC: data only today (installed today). The old one: 40 days of history.
            db.add(DeviceDataUsage(device_id=new_pc["id"], day=today, interface="Ethernet", rx_bytes=5, tx_bytes=1))
            for back in range(0, 41):
                db.add(
                    DeviceDataUsage(
                        device_id=old_pc["id"],
                        day=today - timedelta(days=back),
                        interface="Ethernet",
                        rx_bytes=5,
                        tx_bytes=1,
                    )
                )
            db.commit()

        j = c.get(f"/api/devices/{new_pc['id']}/data-usage?range=7d").json()
        assert j["first_day"] == today.isoformat()
        assert j["today"] == j["last_7d"] == j["last_30d"]  # the same bytes: the history is one day long
        old = c.get(f"/api/devices/{old_pc['id']}/data-usage").json()
        assert old["first_day"] == (today - timedelta(days=40)).isoformat()  # older than the range: a full 30 days

        rows = {d["hostname"]: d for d in c.get("/api/devices?limit=500").json()["items"]}
        assert rows["HO-R1-PC01"]["data_first_day"] == today.isoformat()
        # The list only looks at the last 30 days: its first day with data there.
        assert rows["HO-R1-PC02"]["data_first_day"] == (today - timedelta(days=29)).isoformat()
        assert rows["HO-R1-PC03"]["data_first_day"] is None  # no data at all
        none = c.get(f"/api/devices/{rows['HO-R1-PC03']['id']}/data-usage").json()
        assert none["source"] == "none" and none["first_day"] is None


def test_demo_first_day(admin: TestClient) -> None:
    pc = admin.get("/api/devices?q=HO-R1-PC01").json()["items"][0]
    j = admin.get(f"/api/devices/{pc['id']}/data-usage").json()
    assert j["first_day"] == j["days"][0]["day"] and pc["data_first_day"] == j["first_day"]
