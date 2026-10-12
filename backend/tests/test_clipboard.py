"""The copy-paste report (app/clipboard.py, routers/clipboard.py, docs/clipboard-report.md): parsing the agent's
orbit.clipboard value, the ingest (dedupe, previews only where the policy says preview), the report and its filters,
the detail (a preview view is audited), rights and scope, the Excel file, retention, and the clipboard_log setting."""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

from conftest import branch_id, staff_client
from control_helpers import audit_rows, dev_id, step_up
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import delete, func, select
from test_pc_data import NOW, FakeZabbix, _item, _two_devices

from app import clipboard, retention
from app import restrictions as rx
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.models import ClipboardEvent, Device, RestrictionException, RestrictionState

SHA = "a" * 64
DAY1 = date(2026, 9, 28)
DAY2 = date(2026, 9, 29)
RANGE = {"from": DAY1.isoformat(), "to": DAY2.isoformat()}


def utc(day: date, hh: int, mm: int) -> datetime:
    """An IST wall-clock time as UTC (IST = UTC+05:30)."""
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=UTC) - timedelta(hours=5, minutes=30)


def _rec(kind: str = "text", at: str = "2026-09-30T08:00:00.120Z", **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"at": at, "user": "ravi", "domain": "PC01", "session_id": 2, "kind": kind, "app": "excel"}
    base["title"] = "Book1 - Excel"
    if kind == "text":
        base.update({"len": 42, "sha256": SHA})
    return {**base, **over}


# ---- parsing --------------------------------------------------------------------------------------------------------


def test_parse_checks_and_clips_every_kind() -> None:
    files = [{"n": f"f{i}.pdf", "s": 1000 + i} for i in range(60)]
    value = json.dumps(
        {
            "v": 1,
            "records": [
                _rec("text", preview="Hello\r\n\tworld" + "x" * 200),
                _rec("files", app="explorer", files=files, count=60, bytes=99_000),
                _rec("image", app="snippingtool", w=1920, h=1080),
                _rec("other", fmt="Rich Text Format"),
                _rec("excluded", app="keepass"),
                _rec("throttled", app=None, limit=300),
                _rec("usb", app=None, drive="E: (KINGSTON)", files=[{"n": "a.xlsx", "s": 5}], bytes=5),
                _rec("paste"),  # unknown kind
                _rec("text", at="yesterday"),  # bad time
                _rec("text", user=""),  # no user
                "junk",
            ],
        }
    )
    got = clipboard.parse_value(value)
    assert [r["kind"] for r in got] == ["text", "files", "image", "other", "excluded", "throttled", "usb"]
    text, fl, img, other, excl, thr, usb = got
    assert text["length"] == 42 and text["sha256"] == SHA and text["username"] == "ravi" and text["session_id"] == 2
    assert text["preview"].startswith("Hello worldxxx")  # control characters become one space
    assert len(text["preview"]) == clipboard.PREVIEW_MAX and "\n" not in text["preview"]
    assert len(fl["files"]) == clipboard.MAX_FILES and fl["files_count"] == 60 and fl["files_bytes"] == 99_000
    assert fl["preview"] is None and fl["sha256"] is None and fl["length"] is None
    assert img["image_wh"] == "1920x1080" and other["format_name"] == "Rich Text Format"
    assert excl["app"] == "keepass" and excl["length"] is None and thr["app"] is None
    assert usb["drive"] == "E: (KINGSTON)" and usb["files_count"] == 1  # count from the list when missing
    assert len({r["key"] for r in got}) == 7
    # A bad SHA-256 is dropped, the record stays; nothing but a list of records is read.
    assert clipboard.parse_value(json.dumps({"records": [_rec(sha256="xyz")]}))[0]["sha256"] is None
    assert clipboard.parse_value("not json") == [] and clipboard.parse_value(json.dumps({"v": 1})) == []
    # The same record twice has the same key (a value read again is stored once).
    assert clipboard.parse_record(_rec())["key"] == clipboard.parse_record(_rec())["key"]


# ---- ingest ---------------------------------------------------------------------------------------------------------


def test_ingest_stores_once_and_keeps_previews_only_where_the_policy_says_preview(admin: TestClient) -> None:
    d1, d2 = _two_devices(admin)
    zbx = FakeZabbix()
    t0 = int(NOW.timestamp())
    one = _rec(preview="secret-ish text")
    two = _rec("files", at="2026-09-30T08:01:00Z", app="explorer", files=[{"n": "a.pdf", "s": 10}], count=1, bytes=10)
    zbx.items = [_item("h1", "orbit.clipboard", {"v": 1, "records": []}, t0), _item("h2", "orbit.clipboard", {}, t0)]
    zbx.history = [
        {"itemid": "h1-orbit.clipboard", "clock": str(t0 - 120), "value": json.dumps({"v": 1, "records": [one, two]})},
        {"itemid": "h1-orbit.clipboard", "clock": str(t0 - 60), "value": json.dumps({"v": 1, "records": [two]})},
        {"itemid": "h2-orbit.clipboard", "clock": str(t0 - 60), "value": "garbage"},
    ]
    state = clipboard.ClipState()
    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        r = clipboard.run_zabbix_clipboard(db, zbx, state, NOW)
        assert (r.values, r.added) == (3, 2)
        assert clipboard.run_zabbix_clipboard(db, zbx, state, NOW + timedelta(minutes=1)).added == 0
        rows = db.scalars(select(ClipboardEvent).where(ClipboardEvent.device_id == d1)).all()
        assert sorted(x.kind for x in rows) == ["files", "text"]
        assert all(x.preview is None for x in rows)  # the default (metadata): no preview kept
        # The device's clipboard_log is enforced as "preview": a new preview is kept.
        db.add(
            RestrictionException(
                device_id=d1,
                setting="clipboard_log",
                mode="enforce",
                value="preview",
                ssids=[],
                note="test",
                until=NOW + timedelta(days=1),
                created_by="admin",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        db.commit()
        three = _rec(at="2026-09-30T08:02:00Z", preview="kept now", sha256="b" * 64)
        zbx.history.append(
            {"itemid": "h1-orbit.clipboard", "clock": str(t0 + 30), "value": json.dumps({"records": [three]})}
        )
        assert clipboard.run_zabbix_clipboard(db, zbx, state, NOW + timedelta(minutes=2)).added == 1
        kept = db.scalar(select(ClipboardEvent).where(ClipboardEvent.sha256 == "b" * 64))
        assert kept is not None and kept.preview == "kept now" and kept.session_id == 2
        assert db.scalar(select(func.count()).where(ClipboardEvent.device_id == d2)) == 0


def test_parse_clamps_every_number_to_its_column_and_skips_bad_records() -> None:
    """Audit #26: a user may append any line to their own clip file. A count of 3e9 in the INTEGER column files_count
    made PostgreSQL refuse the insert ("integer out of range") and roll back the whole run for every PC."""
    top = clipboard.INT32_MAX
    files = [{"n": "a.iso", "s": 1e20}]
    got = clipboard.parse_value(
        json.dumps(
            {
                "records": [
                    _rec("files", files=files, count=3e9, bytes=10**30),
                    _rec("usb", app=None, drive="E:", files=files, count=3000000000, bytes=-5),
                    _rec("text", len=1e300, session_id=9_999_999_999),
                    _rec("image", w=3e9, h=-1),
                    _rec("text", at="0001-01-01T00:00:00+05:00"),  # can't be turned into UTC: that record only goes
                    _rec("text", user="ravi\ud800", title="Book\udfff"),  # lone surrogates (valid JSON)
                    _rec("text", len=float("inf")),
                ]
            }
        )
    )
    fl, usb, text, img, sur, inf = got
    assert fl["files_count"] == top and fl["files_bytes"] == clipboard.SAFE_INT_MAX
    assert fl["files"] == [{"name": "a.iso", "size": clipboard.SAFE_INT_MAX}]
    assert usb["files_count"] == top and usb["files_bytes"] is None
    assert text["length"] == top and text["session_id"] is None  # no session number above 65535
    assert img["image_wh"] is None  # one side missing
    assert sur["username"] == "ravi?" and sur["window_title"] == "Book?"
    assert inf["length"] is None
    ints = [r[k] for r in got for k in ("files_count", "length", "session_id") if r[k] is not None]
    assert ints and max(ints) <= top


def test_one_bad_record_or_device_never_blocks_the_run(admin: TestClient, monkeypatch: Any) -> None:
    """Each device is stored in its own SAVEPOINT; a failing batch is retried record by record; the bookmark always
    moves on. SQLite takes any integer, so the database error is made by hand here (a NOT NULL column left empty).
    On PostgreSQL the same path catches "integer out of range" (DataError): ROLLBACK TO SAVEPOINT keeps the session
    usable and only that record is lost."""
    d1, d2 = _two_devices(admin)
    zbx = FakeZabbix()
    t0 = int(NOW.timestamp())
    real_store = clipboard.store_records

    def store(db: Any, device_id: int, records: Any, now: datetime, keep_preview: bool = False) -> int:
        n = real_store(db, device_id, [r for r in records if r["app"] != "boom"], now, keep_preview)
        if any(r["app"] == "boom" for r in records):  # the database refuses this one
            db.add(ClipboardEvent(device_id=device_id, at=now, username=None, kind="text", key="boom"))
        return n

    monkeypatch.setattr(clipboard, "store_records", store)
    bad = [_rec(at="2026-09-30T08:00:01Z", sha256="1" * 64), _rec(at="2026-09-30T08:00:02Z", app="boom")]
    bad.append(_rec(at="2026-09-30T08:00:03Z", sha256="3" * 64))
    big = _rec("files", at="2026-09-30T08:00:04Z", app="explorer", files=[{"n": "a.pdf", "s": 1}], count=3e9)
    zbx.items = [_item("h1", "orbit.clipboard", {}, t0), _item("h2", "orbit.clipboard", {}, t0)]
    zbx.history = [
        {"itemid": "h1-orbit.clipboard", "clock": str(t0 - 60), "value": json.dumps({"records": bad})},
        {"itemid": "h2-orbit.clipboard", "clock": str(t0 - 60), "value": json.dumps({"records": [big]})},
    ]
    state = clipboard.ClipState()
    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        db.execute(delete(ClipboardEvent))
        db.commit()
        r = clipboard.run_zabbix_clipboard(db, zbx, state, NOW)
        assert (r.added, r.failed, r.failed_devices) == (3, 1, 1)
        assert state.since == t0  # moved on although a record failed
        assert sorted(db.scalars(select(ClipboardEvent.sha256).where(ClipboardEvent.device_id == d1))) == [
            "1" * 64,
            "3" * 64,
        ]
        stored = db.scalar(select(ClipboardEvent).where(ClipboardEvent.device_id == d2))
        assert stored is not None and stored.files_count == clipboard.INT32_MAX
        # A later run is not held up by the bad value.
        later = _rec(at="2026-09-30T09:00:30Z", sha256="4" * 64)
        zbx.history.append(
            {"itemid": "h1-orbit.clipboard", "clock": str(t0 + 30), "value": json.dumps({"records": [later]})}
        )
        r2 = clipboard.run_zabbix_clipboard(db, zbx, state, NOW + timedelta(minutes=1))
        assert r2.added == 1 and db.scalar(select(func.count()).where(ClipboardEvent.sha256 == "4" * 64)) == 1


def test_records_of_a_pc_with_clipboard_log_off_are_not_stored(admin: TestClient) -> None:
    """Audit #30: an enforced "off" is honoured by the server too (an older engine or a missing policy file leaves the
    tray recording metadata). A PC's wrong clock can't put records far in the future either."""
    d1, _ = _two_devices(admin)
    zbx = FakeZabbix()
    t0 = int(NOW.timestamp())
    zbx.items = [_item("h1", "orbit.clipboard", {}, t0), _item("h2", "orbit.clipboard", {}, t0)]
    future = _rec(at="2031-01-01T00:00:00Z", sha256="f" * 64)
    zbx.history = [
        {"itemid": "h1-orbit.clipboard", "clock": str(t0 - 60), "value": json.dumps({"records": [_rec()]})},
        {"itemid": "h2-orbit.clipboard", "clock": str(t0 - 60), "value": json.dumps({"records": [_rec(), future]})},
    ]
    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        db.execute(delete(ClipboardEvent))
        db.add(
            RestrictionException(
                device_id=d1,
                setting="clipboard_log",
                mode="enforce",
                value="off",
                ssids=[],
                note="test",
                until=NOW + timedelta(days=1),
                created_by="admin",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        db.commit()
        d = db.get(Device, d1)
        assert d is not None and rx.PolicyContext.load(db, NOW).clipboard_level(d) == "off"
        r = clipboard.run_zabbix_clipboard(db, zbx, clipboard.ClipState(), NOW)
        assert (r.added, r.dropped_off) == (2, 1)
        assert db.scalar(select(func.count()).where(ClipboardEvent.device_id == d1)) == 0
        far = db.scalar(select(ClipboardEvent).where(ClipboardEvent.sha256 == "f" * 64))
        assert far is not None and far.at == NOW - timedelta(minutes=1) + clipboard.AT_FUTURE  # value clock + 1 day


def test_orbit_clipboard_is_read_by_its_own_loop() -> None:
    from app.providers import zabbix

    assert clipboard.KEY_CLIPBOARD == "orbit.clipboard" and "orbit.clipboard" in zabbix.SEPARATELY_READ_KEYS
    assert not any("orbit.clipboard".startswith(p) for p in zabbix.ITEM_SEARCH_PREFIXES)


# ---- the report -----------------------------------------------------------------------------------------------------


def seed(c: TestClient) -> dict[str, int]:
    ho1, ho2, br1 = dev_id(c, "HO-R1-PC01"), dev_id(c, "HO-R1-PC02"), dev_id(c, "BR1-R1-PC01")
    rows = [
        # (device, at, user, kind, app, extra)
        (ho1, utc(DAY1, 9, 0), "ramesh", "text", "excel", {"length": 120, "sha256": SHA}),
        (ho1, utc(DAY1, 9, 5), "ramesh", "text", "chrome", {"length": 5, "preview": "hello"}),
        (ho1, utc(DAY1, 23, 50), "Ramesh", "files", "explorer", {"files_count": 3, "files_bytes": 3000}),
        (ho2, utc(DAY2, 10, 0), "ramesh", "image", "snippingtool", {"image_wh": "800x600"}),
        (ho2, utc(DAY2, 10, 1), "ramesh", "usb", None, {"files_count": 4, "files_bytes": 4096, "drive": "E:"}),
        (br1, utc(DAY2, 11, 0), "neha", "excluded", "keepass", {}),
        (br1, utc(DAY2, 11, 1), "neha", "text", "rdpclip", {"length": 9}),
        (br1, utc(DAY2, 12, 0), "neha", "throttled", None, {}),
        (ho1, utc(date(2026, 9, 27), 12, 0), "ramesh", "text", "excel", {"length": 1}),  # outside the range
    ]
    ids: dict[str, int] = {}
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.execute(delete(ClipboardEvent))
        for n, (device, at, user, kind, app, extra) in enumerate(rows):
            e = ClipboardEvent(
                device_id=device, at=at, username=user, session_id=1, kind=kind, app=app, key=f"k{n}", **extra
            )
            if kind == "files":
                e.files = [{"name": "a.pdf", "size": 1000}, {"name": "b.pdf", "size": 2000}]
            db.add(e)
            db.flush()
            ids.setdefault(f"{kind}:{app}", e.id)
        db.commit()
    return ids


def test_report_summary_days_tops_and_filters(admin: TestClient) -> None:
    seed(admin)
    r = admin.get("/api/reports/clipboard", params=RANGE)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"] == {"copies": 6, "usb_files": 4, "pcs": 3, "users": 2, "excluded": 1, "throttled": 1}
    assert body["by_kind"]["text"] == 3 and body["by_kind"]["usb"] == 1
    # The 23:50 IST copy of 28 Sep counts on 28 Sep (IST days), every day of the range is listed.
    assert body["per_day"] == [
        {"day": "2026-09-28", "copies": 3, "usb_files": 0},
        {"day": "2026-09-29", "copies": 3, "usb_files": 4},
    ]
    assert body["top_users"][0] == {"username": "ramesh", "copies": 4, "usb_files": 4}
    assert {a["app"] for a in body["top_apps"]} >= {"excel", "chrome", "explorer", "rdpclip"}
    assert body["total_rows"] == 8 and body["truncated"] is False and "paste" in body["note"]
    first = body["items"][0]  # newest first
    assert first["kind"] == "throttled" and first["hostname"] == "BR1-R1-PC01" and first["branch_name"]
    hello = next(i for i in body["items"] if i["app"] == "chrome")
    assert hello["has_preview"] is True and "preview" not in hello  # the list never carries the text
    img = next(i for i in body["items"] if i["kind"] == "image")
    assert (img["image_w"], img["image_h"]) == (800, 600)

    def get(**q: Any) -> dict[str, Any]:
        res = admin.get("/api/reports/clipboard", params={**RANGE, **q})
        assert res.status_code == 200, res.text
        return res.json()

    assert get(kind="usb")["total_rows"] == 1
    assert get(username="NEH")["total_rows"] == 3
    assert get(device_id=dev_id(admin, "HO-R1-PC02"))["total_rows"] == 2
    assert get(branch_id=branch_id(admin, "BR1"))["summary"]["users"] == 1
    assert admin.get("/api/reports/clipboard", params={**RANGE, "kind": "paste"}).status_code == 422
    assert admin.get("/api/reports/clipboard", params={"from": "2026-09-30", "to": "2026-09-01"}).status_code == 422


def test_report_range_defaults_to_7_days_and_keeps_at_most_92(admin: TestClient) -> None:
    seed(admin)
    body = admin.get("/api/reports/clipboard").json()
    start, end = date.fromisoformat(body["start"]), date.fromisoformat(body["end"])
    assert (end - start).days == clipboard.DEFAULT_DAYS - 1 and len(body["per_day"]) == clipboard.DEFAULT_DAYS
    ok = {"from": "2026-07-01", "to": "2026-09-30"}  # 92 days
    r = admin.get("/api/reports/clipboard", params=ok)
    assert r.status_code == 200 and r.json()["summary"]["copies"] == 7  # the copy of 27 Sep is in this range too
    for path in ("/api/reports/clipboard", "/api/reports/clipboard.xlsx"):
        r = admin.get(path, params={"from": "2026-06-30", "to": "2026-09-30"})
        assert r.status_code == 422 and "92 days" in r.text, path


def test_report_counts_come_from_sql(admin: TestClient) -> None:
    """The page's numbers are GROUP BY queries: the same totals on SQLite as a Python loop would give, and the
    per-day bars use IST days (UTC+05:30) in SQL too."""
    seed(admin)
    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        db.add(
            ClipboardEvent(
                device_id=dev_id(admin, "HO-R1-PC01"),
                at=utc(DAY2, 0, 10),
                username="RAMESH",
                session_id=1,
                kind="text",
                app="Excel",
                key="late",
            )
        )  # 00:10 IST on DAY2
        db.commit()
    body = admin.get("/api/reports/clipboard", params=RANGE).json()
    assert [d["copies"] for d in body["per_day"]] == [3, 4]
    assert body["top_users"][0]["copies"] == 5 and body["summary"]["users"] == 2
    assert body["top_apps"][0] == {"app": "excel", "copies": 2}  # app names are counted case-blind


def test_detail_and_the_preview_view_is_audited(admin: TestClient) -> None:
    ids = seed(admin)
    plain = admin.get(f"/api/reports/clipboard/{ids['text:excel']}")
    assert plain.status_code == 200, plain.text
    assert plain.json()["sha256"] == SHA and plain.json()["preview"] is None
    files = admin.get(f"/api/reports/clipboard/{ids['files:explorer']}").json()
    assert files["files"] == [{"name": "a.pdf", "size": 1000}, {"name": "b.pdf", "size": 2000}]
    assert audit_rows(admin, "report.clipboard_preview_view") == []
    with_preview = admin.get(f"/api/reports/clipboard/{ids['text:chrome']}").json()
    assert with_preview["preview"] == "hello"
    rows = audit_rows(admin, "report.clipboard_preview_view")
    assert len(rows) == 1 and rows[0]["id"] == ids["text:chrome"] and rows[0]["target_type"] == "device"
    assert admin.get("/api/reports/clipboard/999999").status_code == 404


def test_rights_and_scope(admin: TestClient) -> None:
    ids = seed(admin)
    br1 = {"all": False, "branch_ids": [branch_id(admin, "BR1")]}
    nobody = staff_client(admin, "noclip", ["devices.view", "reports.work_hours"], br1)
    for path in (
        "/api/reports/clipboard",
        "/api/reports/clipboard.xlsx",
        f"/api/reports/clipboard/{ids['text:excel']}",
    ):
        assert nobody.get(path, params=RANGE).status_code == 403, path
    staff = staff_client(admin, "clipstaff", ["reports.clipboard"], br1)
    body = staff.get("/api/reports/clipboard", params=RANGE).json()
    assert {i["hostname"] for i in body["items"]} == {"BR1-R1-PC01"} and body["summary"]["users"] == 1
    assert staff.get(f"/api/reports/clipboard/{ids['text:excel']}").status_code == 404  # head office: not theirs
    assert staff.get(f"/api/reports/clipboard/{ids['text:rdpclip']}").status_code == 200


def test_excel_has_every_row_and_is_audited(admin: TestClient) -> None:
    seed(admin)
    r = admin.get("/api/reports/clipboard.xlsx", params=RANGE)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert "orbit-copy-paste-2026-09-28-to-2026-09-29.xlsx" in r.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Copies", "By user", "By app", "About"]
    copies = list(wb["Copies"].iter_rows(values_only=True))
    assert len(copies) == 1 + 8 and copies[0][0] == "Time (IST)"
    assert copies[1][8] == "Text" and copies[1][1] == "ramesh"  # oldest first
    assert any(row[17] == "hello" for row in copies[1:])  # the preview column
    users = {row[0]: row for row in wb["By user"].iter_rows(min_row=2, values_only=True)}
    assert users["ramesh"][1] == 4 and users["ramesh"][2] == 4
    rows = audit_rows(admin, "report.clipboard_download")
    assert rows[-1]["rows"] == 8 and rows[-1]["previews"] == 1


def test_retention_removes_old_copies(admin: TestClient) -> None:
    seed(admin)
    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        assert retention.days_setting(db)["clipboard"] == 90
        now = utc(DAY2, 12, 0) + timedelta(days=90)  # everything before 29 Sep 12:00 IST is older than 90 days
        res = retention.prune(db, now, kinds=("clipboard",))
        assert res.removed["clipboard"] == 8
        assert db.scalars(select(ClipboardEvent.kind)).all() == ["throttled"]
    kinds = {k["key"]: k for k in admin.get("/api/settings/retention").json()["kinds"]}
    assert kinds["clipboard"]["days"] == 90 and kinds["clipboard"]["label"] == "Copy-paste report"


# ---- the clipboard_log setting (restrictions) ------------------------------------------------------------------------


def test_clipboard_log_setting(admin: TestClient) -> None:
    catalog = {c["key"]: c for c in rx.catalog()}
    assert [v["value"] for v in catalog["clipboard_log"]["values"]] == ["off", "metadata", "preview"]
    on = {"mode": "enforce", "value": "preview"}
    assert rx.strictness("clipboard_log", on) == 0 and not rx.is_looser("clipboard_log", on, {"mode": "off"})
    assert rx.clean_settings({})["clipboard_log"] == {"mode": "off", "value": "off"}
    pc = dev_id(admin, "HO-R1-PC01")
    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        d = db.get(Device, pc)
        assert d is not None
        ctx = rx.PolicyContext.load(db)
        assert ctx.clipboard_level(d) == "metadata"  # the default profile has it in report mode
        # An agent that never reported clipboard_log doesn't get it (an older engine would log it as unknown).
        assert "clipboard_log" not in rx.device_policy(ctx, d)["settings"]
        db.add(RestrictionState(device_id=pc, setting="clipboard_log", mode="off", state="off", changed_at=NOW))
        db.add(
            RestrictionException(
                device_id=pc,
                setting="clipboard_log",
                mode="enforce",
                value="preview",
                ssids=[],
                note="test",
                until=datetime.now(UTC) + timedelta(days=1),
                created_by="admin",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        db.commit()
        ctx = rx.PolicyContext.load(db)
        assert rx.device_policy(ctx, d)["settings"]["clipboard_log"] == {"mode": "enforce", "value": "preview"}
        assert ctx.clipboard_level(d) == "preview"
    # Nothing to unlock: it blocks nothing.
    step_up(admin, DEV_ADMIN_PASSWORD)
    body = {"setting": "clipboard_log", "minutes": 30, "reason": "copy test"}
    r = admin.post(f"/api/restrictions/devices/{pc}/unlocks", json=body)
    assert r.status_code == 409 and r.json()["code"] == "nothing_to_unlock", r.text
