"""Queries reworked for the office's size (tests/load/scale_seed.py: about 200 devices, 30 days of history). Each one
must give the same answer as the simple per-row version it replaced:

- the device list's data totals, added up per device in the database (data_usage.db_period_totals);
- the fleet sites page, added up per source and site in the database (site_usage.db_site_rows by_day=False);
- the login list's duplicate rule ("no earlier duplicate"), which lets a newest-first page stop after its rows.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from conftest import db_url_for
from sqlalchemy import func, select

from app import data_usage as du
from app import site_usage as su
from app.db import Base, make_engine, make_sessionmaker
from app.logons import visible_conditions
from app.models import Branch, Device, DeviceDataUsage, LogonEvent, Room, SiteUsage

NOW = datetime(2026, 9, 30, 9, 0, tzinfo=UTC)  # 14:30 IST
TODAY = du.ist_today(NOW)


def _db(tmp_path: Path) -> Any:
    engine = make_engine(db_url_for(tmp_path, "scale.db"))
    Base.metadata.create_all(engine)
    return make_sessionmaker(engine)()


def _devices(db: Any, n: int) -> list[Device]:
    b = Branch(name="Head Office", code="HO", is_head_office=True)
    db.add(b)
    db.flush()
    r = Room(branch_id=b.id, name="Dealing", code="R1")
    db.add(r)
    db.flush()
    out = [
        Device(
            device_key=f"K{i}",
            serial=f"K{i}",
            hostname=f"HO-R1-PC{i:02d}",
            type="pc",
            state="approved",
            room_id=r.id,
            discovered_by="agent",
            primary_ip=f"192.168.5.{10 + i}",
        )
        for i in range(n)
    ]
    db.add_all(out)
    db.flush()
    return out


def test_period_totals_match_the_daily_rows(tmp_path: Path) -> None:
    db = _db(tmp_path)
    a, b, c = _devices(db, 3)
    rows = []
    # a: two cards, today, inside 7 days, at the edges (6 and 29 days), outside (30, 45 days) and a future day.
    for back in (-1, 0, 1, 5, 6, 7, 29, 30, 45):
        for n, card in enumerate(("Ethernet", "Ethernet 2")):
            rows.append((a, TODAY - timedelta(days=back), card, 1000 * (back + 2) + n, 10 * (back + 2) + n))
    # b: only older rows (no "today", no "7d"); c: nothing.
    for back in (8, 20):
        rows.append((b, TODAY - timedelta(days=back), "Ethernet", 5000 + back, 50 + back))
    for d, day, card, rx, tx in rows:
        db.add(DeviceDataUsage(device_id=d.id, day=day, interface=card, rx_bytes=rx, tx_bytes=tx))
    db.commit()

    got = du.device_totals(db, False, [a, b, c], NOW)
    want = du.totals_by_device(du.db_rows(db, [a.id, b.id, c.id], TODAY - timedelta(days=40), TODAY), TODAY)

    def plain(t: dict[int, dict[str, du.Totals]]) -> dict[int, dict[str, tuple[int, int, date | None]]]:
        return {
            dev: {p: (v.rx, v.tx, v.first_day) for p, v in periods.items()} for dev, periods in t.items() if periods
        }

    assert plain(got) == plain(want)
    assert set(got[a.id]) == {"today", "7d", "30d"} and set(got[b.id]) == {"30d"} and c.id not in got
    assert got[a.id]["today"].rx == 2000 + 2001
    assert got[a.id]["7d"].first_day == TODAY - timedelta(days=6)
    assert got[a.id]["30d"].first_day == TODAY - timedelta(days=29)
    assert got[b.id]["30d"].rx == 5008 + 5020


def test_fleet_site_rows_by_source_match_the_daily_rows(tmp_path: Path) -> None:
    db = _db(tmp_path)
    a, b = _devices(db, 2)
    for back in range(0, 9):
        day = TODAY - timedelta(days=back)
        for d, ip in ((a, "192.168.5.10"), (b, "192.168.5.11"), (None, "192.168.5.200")):
            for k, site in enumerate(("google.com", "nseindia.com", "googlevideo.com")):
                if (back + k) % 4 == 3:
                    continue  # not every site every day
                db.add(
                    SiteUsage(
                        day=day,
                        device_id=d.id if d else 0,
                        src_ip=ip,
                        site=site,
                        app="YouTube" if site == "googlevideo.com" and back % 2 else None,
                        category="Video" if site == "googlevideo.com" else "Web",
                        rx_bytes=1_000_000 * (back + 1) + k,
                        tx_bytes=1000 * (back + 1) + k,
                        sessions=back + k + 1,
                    )
                )
    db.commit()
    first = TODAY - timedelta(days=6)
    for ids, unknown in (([a.id, b.id], False), ([a.id], True)):
        devices = [d for d in (a, b) if d.id in ids]
        per_day = su.site_rows(db, False, devices, first, TODAY, include_unknown=unknown, now=NOW)
        summed = su.site_rows(db, False, devices, first, TODAY, include_unknown=unknown, now=NOW, by_day=False)
        assert len(summed) < len(per_day)
        assert su.top_sites(summed, 10) == su.top_sites(per_day, 10)


def test_login_duplicates_show_the_first_row_of_each_group(tmp_path: Path) -> None:
    db = _db(tmp_path)
    (pc,) = _devices(db, 1)
    at = datetime(2026, 9, 29, 4, 0, tzinfo=UTC)

    def ev(when: datetime, event: str, lid: str, user: str = "neha") -> LogonEvent:
        return LogonEvent(device_id=pc.id, at=when, event=event, username=user, logon_type=2, logon_id=lid)

    # An administrator's console logon: two linked logon sessions in the same second (stored twice), then a lock.
    first, second = ev(at, "logon", "0x1"), ev(at, "logon", "0x2")
    db.add_all([first, second, ev(at + timedelta(hours=4), "lock", "0x1"), ev(at, "logon", "0x3", user="amit")])
    db.commit()
    shown = set(db.scalars(select(LogonEvent.id).where(*visible_conditions(db))))
    assert first.id in shown and second.id not in shown and len(shown) == 3
    # A filter on the group's columns keeps or drops whole groups, so the first row stays the one shown.
    logons = [LogonEvent.event == "logon", LogonEvent.username == "neha"]
    assert set(db.scalars(select(LogonEvent.id).where(*logons, *visible_conditions(db)))) == {first.id}
    total = db.scalar(select(func.count(LogonEvent.id)).where(*visible_conditions(db)))
    assert total == 3
