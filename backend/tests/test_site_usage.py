"""Data used per site from the firewalls' traffic and web filter logs (app/site_usage.py): host name -> site,
FortiGate + Sophos parsing (tests/fixtures/*-usage.log), the incremental reader (offsets, restarts, partial and
overlong lines, budget, replaced files), device matching, compaction, and the /sites API with scope."""

from __future__ import annotations

import os
import shutil
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import branch_id, db_url_for, login, make_settings, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import site_usage as su
from app.data_usage import ist_today
from app.db import Base, make_engine, make_sessionmaker
from app.main import create_app
from app.models import Branch, Device, Firewall, Room, SiteUsage, SyslogCursor
from app.providers.demo import DemoProvider

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 9, 28, 6, 30, tzinfo=UTC)  # 12:00 IST
TODAY = date(2026, 9, 28)


# ---- Site names ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "site"),
    [
        ("rr3---sn-abc123.streamvideo.example", "streamvideo.example"),
        ("WWW.News.Example.", "news.example"),
        ("http://www.example.com/path?q=1", "example.com"),
        ("https://user@cdn.example.org:8443/x", "example.org"),
        ("a.b.example.co.in", "example.co.in"),
        ("www.example.co.uk", "example.co.uk"),
        ("co.in", "co.in"),
        ("intranet", "intranet"),
        ("203.0.113.5", "203.0.113.5"),
        ("[2001:db8::1]:443", "2001:db8::1"),
        ("", None),
        (None, None),
        ("bad host!", None),
        ("x" * 300 + ".example", None),
    ],
)
def test_site_from_host(raw: str | None, site: str | None) -> None:
    assert su.site_from_host(raw) == site


# ---- Parsing --------------------------------------------------------------------------------------------------


def _lines(name: str) -> list[str]:
    return (FIXTURES / name).read_text(encoding="utf-8").splitlines()


def test_parse_fortigate_lines() -> None:
    lines = _lines("fortigate-usage.log")
    ev = su.parse_line(lines[0])
    assert ev is not None and ev.kind == "traffic" and ev.fw == "FGT-HO"
    assert (ev.src, ev.dst, ev.tx, ev.rx, ev.ends, ev.conn) == (
        "192.168.5.101",
        "203.0.113.25",
        48213,
        51234567,
        True,
        "1001",
    )
    assert ev.app == "YouTube" and ev.category == "Video/Audio" and ev.host == "rr3---sn-abc123.streamvideo.example"
    web = su.parse_line(lines[1])
    assert web is not None and web.kind == "web" and web.category == "News and Media" and web.host == "www.news.example"
    interim = su.parse_line(lines[3])
    assert interim is not None and not interim.ends and not interim.cumulative and interim.rx == 4_000_000
    assert su.parse_line(lines[6]) is None  # deny
    assert su.parse_line(lines[7]) is None  # start
    assert su.parse_line(lines[11]) is None  # local traffic
    assert su.parse_line(lines[12]) is None  # event log
    assert su.parse_line(lines[13]) is None  # no receive time
    assert su.parse_line(lines[14]) is None  # IPS (a threat, not usage)
    no_delta = su.parse_line(lines[15])
    assert no_delta is not None and no_delta.cumulative and not no_delta.ends
    blocked = su.parse_line(lines[18])
    assert blocked is not None and blocked.kind == "web" and (blocked.tx, blocked.rx, blocked.ends) == (0, 0, False)


def test_parse_sophos_lines() -> None:
    lines = _lines("sophos-usage.log")
    assert su.parse_line(lines[0]) is None  # con_event Start: no bytes yet
    web = su.parse_line(lines[1])
    assert web is not None and web.kind == "web" and web.conn == "5001" and web.category == "Streaming Media"
    stop = su.parse_line(lines[2])
    assert stop is not None and (stop.tx, stop.rx, stop.ends, stop.cumulative) == (19591, 2856085, True, True)
    teams = su.parse_line(lines[3])
    assert teams is not None and teams.app == "Microsoft Teams" and teams.category == "Collaboration"
    assert su.parse_line(lines[4]) is None  # Denied
    legacy = su.parse_line(lines[6])
    assert legacy is not None and (legacy.tx, legacy.rx, legacy.cumulative, legacy.conn) == (1200, 64000, False, None)
    assert legacy.app is None  # application="" in the old format
    assert su.parse_line(lines[9]) is None and su.parse_line(lines[10]) is None  # IDP, application filter


def test_bad_values_are_zero_not_errors() -> None:
    line = (
        '2026-09-28T11:00:00+05:30 devname="F" devid="X" type="traffic" subtype="forward" srcip=192.168.5.1 '
        "dstip=203.0.113.1 action=close sentbyte=-5 rcvdbyte=99999999999999999999 sessionid=1"
    )
    ev = su.parse_line(line)
    assert ev is not None and ev.tx == 0 and ev.rx == 0


# ---- Reader + aggregation -------------------------------------------------------------------------------------


def _site_row(
    day: date, device_id: int, src: str, site: str, rx: int, tx: int = 0, sessions: int = 1, category: str | None = None
) -> SiteUsage:
    return SiteUsage(
        day=day,
        device_id=device_id,
        src_ip=src,
        site=site,
        rx_bytes=rx,
        tx_bytes=tx,
        sessions=sessions,
        category=category,
    )


def _db(tmp_path: Path) -> Any:
    engine = make_engine(db_url_for(tmp_path, "su.db"))
    Base.metadata.create_all(engine)
    return make_sessionmaker(engine)()


def _fleet(db: Any) -> dict[str, Device]:
    ho = Branch(name="Head Office", code="HO", is_head_office=True)
    br2 = Branch(name="Branch 2", code="BR2")
    db.add_all([ho, br2])
    db.flush()
    r1, r2 = Room(branch_id=ho.id, name="Dealing", code="R1"), Room(branch_id=br2.id, name="Front", code="R1")
    db.add_all([r1, r2])
    db.add_all(
        [
            Firewall(name="FGT-HO", brand="fortigate", mgmt_ip="192.168.5.1", branch_id=ho.id),
            Firewall(name="SFW-BR2", brand="sophos", mgmt_ip="10.10.2.1", branch_id=br2.id),
        ]
    )
    db.flush()

    def dev(host: str, ip: str, room: Room, by: str = "agent") -> Device:
        return Device(
            device_key=host,
            serial=host,
            hostname=host,
            type="pc",
            state="approved",
            room_id=room.id,
            primary_ip=ip,
            discovered_by=by,
            ips=[{"interface": "Ethernet", "ip": ip}],
        )

    out = {
        "a": dev("HO-R1-PC01", "192.168.5.101", r1),
        "b": dev("HO-R1-PC02", "192.168.5.102", r1),
        "t": dev("HO-R1-TRD01", "192.168.72.101", r1),
        # The same private IP in two branches: the reporting firewall's branch wins.
        "br2": dev("BR2-R1-PC01", "10.10.2.15", r2),
        "ho_dup": dev("HO-R1-OLD", "10.10.2.15", r1, by="scan"),
    }
    db.add_all(out.values())
    db.commit()
    return out


def _syslog_dir(tmp_path: Path) -> Path:
    d = tmp_path / "orbit-syslog"
    (d / "usage").mkdir(parents=True)
    # New config: usage lines in usage/usage-*.log; older config: everything in fw-*.log. Both are read.
    shutil.copy(FIXTURES / "fortigate-usage.log", d / "usage" / f"usage-{TODAY}.log")
    shutil.copy(FIXTURES / "sophos-usage.log", d / f"fw-{TODAY}.log")
    return d


def _table(db: Any) -> dict[tuple[str, str, str], SiteUsage]:
    return {(str(r.day), r.src_ip, r.site): r for r in db.scalars(select(SiteUsage)).all()}


def _expected(devs: dict[str, Device]) -> dict[tuple[str, str, str], tuple[int, int, int, int]]:
    """(day, src, site) -> (device_id, rx, tx, sessions)."""
    a, b, t, br2 = devs["a"].id, devs["b"].id, devs["t"].id, devs["br2"].id
    d, y = str(TODAY), str(TODAY - timedelta(days=1))
    return {
        # FortiGate FGT-HO
        (d, "192.168.5.101", "streamvideo.example"): (a, 51_234_567, 48_213, 1),
        (d, "192.168.5.101", "news.example"): (a, 734_562, 5_321, 1),  # named by the web filter log (sessionid)
        (d, "192.168.5.102", "vendor.example"): (b, 9_500_000, 16_000, 1),  # interim deltas + close delta
        (y, "192.168.5.150", "192.0.2.10"): (0, 300_000, 2_000, 1),  # unknown source, arrived 23:59:30 IST
        (d, "192.168.5.101", su.INTERNAL): (a, 12_000_000, 900_000, 1),
        (d, "192.168.5.102", "example.org"): (b, 3_000_000, 1_500, 1),  # interim without deltas: no double count
        (d, "192.168.5.102", "chat.example"): (b, 150_000, 25_000, 1),
        # Sophos SFW-HO (traffic logs: web filter bytes are not added)
        (d, "192.168.5.102", "streamvideo.example"): (b, 2_856_085, 19_591, 1),  # named by con_id
        (d, "192.168.5.101", "198.51.100.7"): (a, 610_000, 420_000, 1),
        (d, "192.168.5.101", "example.com"): (a, 64_000, 1_200, 1),  # legacy format, named by source+destination
        (d, "192.168.5.101", "download.example"): (a, 1_500_000, 3_000, 1),  # Interim then Stop of con 5003
        (d, "192.168.72.101", su.INTERNAL): (t, 25_000_000, 800_000, 1),
        # Sophos SFW-BR2 sends web filter logs only: those bytes count.
        (d, "10.10.2.15", "example.org"): (br2, 80_000, 2_000, 1),
    }


def _check(db: Any, devs: dict[str, Device], factor: int = 1) -> None:
    got = _table(db)
    want = _expected(devs)
    assert set(got) == set(want)
    for key, (dev_id, rx, tx, sessions) in want.items():
        row = got[key]
        assert (row.device_id, row.rx_bytes, row.tx_bytes, row.sessions) == (
            dev_id,
            rx * factor,
            tx * factor,
            sessions * factor,
        ), key


def test_reader_counts_both_brands_once(tmp_path: Path) -> None:
    db = _db(tmp_path)
    devs = _fleet(db)
    reader = su.SiteUsageReader(str(_syslog_dir(tmp_path)))
    res = reader.run(db, NOW)
    assert res.files == 2 and res.errors == 1 and res.too_long == 0
    _check(db, devs)
    rows = _table(db)
    news = rows[(str(TODAY), "192.168.5.101", "news.example")]
    assert news.category == "News and Media" and news.firewall == "FGT-HO"
    yt = rows[(str(TODAY), "192.168.5.101", "streamvideo.example")]
    assert yt.app == "YouTube" and yt.category == "Video/Audio"
    assert rows[(str(TODAY), "192.168.5.101", "198.51.100.7")].app == "Microsoft Teams"
    assert {c.path for c in db.scalars(select(SyslogCursor))} == {f"usage/usage-{TODAY}.log", f"fw-{TODAY}.log"}

    # A second run reads nothing new: the offsets are stored with the counts.
    again = reader.run(db, NOW)
    assert again.lines == 0 and again.rows == 0
    _check(db, devs)

    # A restarted backend (new reader, empty lookup tables) continues from the stored offsets.
    assert su.SiteUsageReader(reader.directory).run(db, NOW).lines == 0
    db.close()


def test_reader_appends_partial_and_overlong_lines(tmp_path: Path) -> None:
    db = _db(tmp_path)
    devs = _fleet(db)
    d = _syslog_dir(tmp_path)
    path = d / "usage" / f"usage-{TODAY}.log"
    reader = su.SiteUsageReader(str(d))
    reader.run(db, NOW)

    fgt = _lines("fortigate-usage.log")[0]  # 51 234 567 bytes down to streamvideo.example
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(fgt.replace("sessionid=1001", "sessionid=2001") + "\n")
        fh.write("2026-09-28T11:30:00+05:30 " + 'url="' + "x" * 9000 + '"\n')  # overlong: skipped whole
        fh.write(fgt.replace("sessionid=1001", "sessionid=2002")[:120])  # still being written
    res = reader.run(db, NOW)
    assert res.lines == 1 and res.too_long == 1
    key = (str(TODAY), "192.168.5.101", "streamvideo.example")
    assert _table(db)[key].rx_bytes == 2 * 51_234_567

    with open(path, "a", encoding="utf-8", newline="\n") as fh:  # the rest of the half-written line arrives
        fh.write(fgt.replace("sessionid=1001", "sessionid=2002")[120:] + "\n")
    assert reader.run(db, NOW).lines == 1
    assert _table(db)[key].rx_bytes == 3 * 51_234_567
    assert devs["a"].id == _table(db)[key].device_id
    db.close()


def test_reader_budget_and_replaced_file(tmp_path: Path) -> None:
    db = _db(tmp_path)
    devs = _fleet(db)
    d = _syslog_dir(tmp_path)
    reader = su.SiteUsageReader(str(d), max_bytes=2000)  # a few lines per run
    runs = 0
    while True:
        runs += 1
        if reader.run(db, NOW).lines == 0 or runs > 100:
            break
    assert runs > 5
    _check(db, devs)

    # The file is replaced (rotation / a new day's file at the same name): read again from the start.
    p = d / f"fw-{TODAY}.log"
    content = p.read_bytes()
    p.unlink()
    p.write_bytes(content[: content.index(b"\n") + 1])  # smaller than the stored offset
    res = su.SiteUsageReader(str(d)).run(db, NOW)
    assert res.lines == 1
    db.close()


def test_reader_ignores_old_files_and_missing_dir(tmp_path: Path) -> None:
    db = _db(tmp_path)
    _fleet(db)
    assert su.SiteUsageReader(str(tmp_path / "missing")).run(db, NOW).files == 0
    d = tmp_path / "logs"
    d.mkdir()
    shutil.copy(FIXTURES / "fortigate-usage.log", d / "fw-2026-09-01.log")  # too old
    (d / "notes.txt").write_text("x")
    reader = su.SiteUsageReader(str(d))
    assert reader.files(TODAY) == [] and reader.run(db, NOW).lines == 0
    db.close()


def test_max_keys_goes_to_other() -> None:
    agg = su.SiteAggregator(max_keys=2)
    at = datetime(2026, 9, 28, 6, 0, tzinfo=UTC)
    for i in range(5):
        ev = su.LogEvent(
            "traffic", "F", at, "192.168.5.9", f"203.0.113.{i}", None, None, None, 1, 10, True, None, False
        )
        agg.add(ev)
    out = agg.finish()
    sites = {k[3]: v.rx for k, v in out.items()}
    assert len(sites) == 3 and sites[su.OTHER] == 30


def test_compaction_keeps_the_biggest_sites(tmp_path: Path) -> None:
    db = _db(tmp_path)
    day = TODAY - timedelta(days=1)
    for i in range(8):
        db.add(_site_row(day, 1, "192.168.5.9", f"s{i}.example", 100 * (i + 1)))
    db.commit()
    assert su.compact(db, day, keep=4) == 5
    db.commit()
    rows = {r.site: r.rx_bytes for r in db.scalars(select(SiteUsage))}
    assert rows == {"s7.example": 800, "s6.example": 700, "s5.example": 600, su.OTHER: 100 + 200 + 300 + 400 + 500}
    db.add(_site_row(TODAY - timedelta(days=200), 1, "x", "old", 1, 1))
    db.commit()
    su.maintain(db, NOW)
    assert "old" not in {r.site for r in db.scalars(select(SiteUsage))}
    db.close()


# ---- API --------------------------------------------------------------------------------------------------------


class StoredRowsProvider(DemoProvider):
    name = "stored-test"


def test_sites_api_none_then_firewall_with_scope(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    app.state.provider = StoredRowsProvider()
    with TestClient(app, base_url="http://testserver") as c:
        assert login(c).status_code == 200
        hosts = {d["hostname"]: d for d in c.get("/api/devices?limit=500").json()["items"]}
        ho, br1 = hosts["HO-R1-PC01"], hosts["BR1-R1-PC01"]
        j = c.get(f"/api/devices/{ho['id']}/sites").json()
        assert j["source"] == "none" and j["items"] == [] and j["total"]["rx_bytes"] == 0
        assert c.get("/api/sites").json()["source"] == "none"

        today = ist_today()
        with app.state.sessionmaker() as db:
            for dev_id, ip, site, rx in [
                (ho["id"], "192.168.5.21", "streamvideo.example", 9000),
                (ho["id"], "192.168.5.21", "news.example", 1000),
                (br1["id"], "10.10.1.11", "streamvideo.example", 4000),
                (0, "192.168.5.250", "streamvideo.example", 500),
            ]:
                cat = "Streaming Media" if "stream" in site else None
                db.add(_site_row(today, dev_id, ip, site, rx, rx // 10, sessions=2, category=cat))
            db.add(_site_row(today - timedelta(days=3), ho["id"], "192.168.5.21", "old.example", 5))
            db.commit()

        j = c.get(f"/api/devices/{ho['id']}/sites").json()
        assert j["source"] == "firewall" and j["last_log_at"]
        assert [(s["site"], s["rx_bytes"], s["share_pct"]) for s in j["items"]] == [
            ("streamvideo.example", 9000, 90.0),
            ("news.example", 1000, 10.0),
        ]
        assert j["total"] == {"rx_bytes": 10000, "tx_bytes": 1000, "sessions": 4}
        week = c.get(f"/api/devices/{ho['id']}/sites?range=7d").json()
        assert [s["site"] for s in week["items"]][-1] == "old.example"

        fleet = c.get("/api/sites").json()
        top = fleet["items"][0]
        assert top["site"] == "streamvideo.example" and top["devices"] == 3 and top["rx_bytes"] == 13500
        assert [x["hostname"] for x in top["top_devices"]] == ["HO-R1-PC01", "BR1-R1-PC01", None]
        assert top["top_devices"][2]["ip"] == "192.168.5.250"
        assert fleet["top_devices"][0]["hostname"] == "HO-R1-PC01" and fleet["top_devices"][0]["branch_name"]

        # Branch staff: only their devices, never unknown sources or other branches.
        s = staff_client(
            c, "br1sites", ["devices.view"], {"all": False, "branch_ids": [branch_id(c, "BR1")], "room_ids": []}
        )
        mine = s.get("/api/sites").json()
        assert [(x["site"], x["rx_bytes"], x["devices"]) for x in mine["items"]] == [("streamvideo.example", 4000, 1)]
        assert [x["hostname"] for x in mine["top_devices"]] == ["BR1-R1-PC01"]
        assert s.get(f"/api/devices/{ho['id']}/sites").status_code == 404
        assert c.get("/api/sites?range=1y").status_code == 422


def test_sites_api_demo(admin: TestClient) -> None:
    hosts = {d["hostname"]: d for d in admin.get("/api/devices?limit=500").json()["items"]}
    j = admin.get(f"/api/devices/{hosts['HO-R1-PC01']['id']}/sites?range=7d").json()
    assert j["source"] == "demo" and j["items"] and j["items"][0]["share_pct"] > 0
    assert round(sum(s["share_pct"] for s in j["items"])) in (99, 100, 101)
    trading = admin.get(f"/api/devices/{hosts['HO-R1-TRD01']['id']}/sites").json()
    assert trading["source"] == "demo" and trading["items"] == []  # the trading LAN has no internet
    fleet = admin.get("/api/sites?range=today&limit=5").json()
    assert len(fleet["items"]) == 5 and fleet["more"] > 0 and fleet["top_devices"]
    assert any(d["device_id"] is None for s in fleet["items"] for d in s["top_devices"]) or any(
        d["device_id"] is None for d in fleet["top_devices"]
    )


def test_fixture_files_use_only_documentation_addresses() -> None:
    """Sample logs must never contain real public addresses or domains (RFC 5737 / RFC 2606 only)."""
    import re

    for name in ("fortigate-usage.log", "sophos-usage.log"):
        text = (FIXTURES / name).read_text(encoding="utf-8")
        for ip in re.findall(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", text):
            assert ip.startswith(("192.168.", "10.10.", "203.0.113.", "198.51.100.", "192.0.2.")), (name, ip)
        for host in re.findall(r'(?:hostname|domain)="?([a-z0-9.-]+)', text):
            assert host.endswith((".example", ".example.com", ".example.org", "example.com", "example.org")), host
    assert os.path.getsize(FIXTURES / "fortigate-usage.log") < 64_000
