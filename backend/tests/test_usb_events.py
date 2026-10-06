"""USB and peripheral events from the agent's orbit.usb item (collectors/usb.ps1): the titles, parsing, the ingest into
device_events through the pc data loop, the old usb_connected rows, and the Events endpoint's kind filter."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from conftest import staff_client  # noqa: F401  (shared fixtures)
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_pc_data import NOW, FakeZabbix, _item, _two_devices

from app import pc_data
from app.models import DeviceEvent
from app.usb_events import usb_at_boot_headline, usb_title

PEN = {
    "class": "storage",
    "name": "SanDisk Cruzer Blade",
    "vendor": "SanDisk",
    "product": "Cruzer Blade",
    "vid": "0781",
    "pid": "5567",
    "serial": "4C530001230101112345",
    "unique_serial": True,
    "size_bytes": 32010928128,
    "drive": "E:",
    "user": "PC\\ravi",
    "source": "log",
}


def _ev(kind: str, at: str, detail: dict[str, Any], key: str, title: str = "agent title") -> dict[str, Any]:
    return {"kind": kind, "at": at, "title": title, "detail": detail, "key": key}


def test_titles_are_plain_words() -> None:
    at = datetime(2026, 10, 6, 3, 32, tzinfo=UTC)  # 09:02 IST
    assert usb_title("usb_connected", PEN, at) == "Pen drive SanDisk Cruzer Blade 32 GB plugged in (user ravi)"
    kb = {"class": "keyboard", "name": "Logitech K120", "size_bytes": None}
    assert usb_title("usb_removed", kb, at) == "Keyboard Logitech K120 unplugged"
    assert usb_title("usb_connected", {"class": "mouse", "name": "Logitech M90"}, at) == "Mouse Logitech M90 plugged in"
    big = dict(PEN, size_bytes=1_000_000_000_000, name="WD Passport")
    assert usb_title("usb_connected", big, at).startswith("USB disk WD Passport 1000 GB plugged in")
    boot = dict(PEN, user=None, source="boot")
    assert usb_title("usb_at_boot", boot, at) == (
        "Storage SanDisk Cruzer Blade 32 GB was plugged in while the PC was off — seen at boot 09:02"
    )
    unseen = dict(PEN, window_from="2026-10-06T05:11:00Z", window_to="2026-10-06T05:12:00Z")
    assert usb_title("usb_unseen", unseen, at).endswith("while Orbit was not watching (10:41 to 10:42)")
    assert usb_title("usb_connected", {"vendor": "HP"}, at) is None  # a 0.2.4 row has no class: the agent's title stays
    assert usb_title("bsod", PEN, at) is None


def test_at_boot_titles_say_how_the_pc_came_back() -> None:
    at = datetime(2026, 10, 6, 7, 30, tzinfo=UTC)  # 13:00 IST
    boot = dict(PEN, user=None, source="boot")
    assert usb_title("usb_at_boot", dict(boot, power_on="sleep"), at) == (
        "Storage SanDisk Cruzer Blade 32 GB was plugged in while the PC was asleep — seen after sleep 13:00"
    )
    assert usb_title("usb_at_boot", dict(boot, power_on="hibernate"), at).endswith(
        "while the PC was hibernating — seen after hibernate 13:00"
    )
    # Windows "Shut down" with Fast Startup on is "off" for the user, like a real start (and rows without power_on).
    for how in ("fast_startup", "boot", None):
        assert usb_title("usb_at_boot", dict(boot, power_on=how), at).endswith(
            "while the PC was off — seen at boot 13:00"
        )
    # The short form names the device class, never "Storage" for a keyboard.
    kb = {"class": "keyboard", "name": "Logitech K120", "power_on": "sleep"}
    assert usb_at_boot_headline(kb) == "Keyboard was plugged in while the PC was asleep"
    assert usb_at_boot_headline(dict(boot, power_on="fast_startup")) == "Pen drive was plugged in while the PC was off"
    assert usb_at_boot_headline({"class": "mouse"}) == "Mouse was plugged in while the PC was off"


def test_parse_events_keeps_power_on_in_the_detail() -> None:
    ev = _ev(
        "usb_at_boot", "2026-10-06T07:30:00Z", dict(PEN, user=None, source="boot", power_on="sleep"), "usb:at_boot:x:1"
    )
    got = pc_data.parse_events(json.dumps({"v": 1, "events": [ev], "power": {"boot_at": "2026-10-04T19:20:52Z"}}))
    assert len(got) == 1 and got[0]["detail"]["power_on"] == "sleep"
    assert "asleep" in got[0]["title"]


def test_parse_events_accepts_the_new_kinds_and_keeps_old_ones() -> None:
    value = json.dumps(
        {
            "v": 1,
            "events": [
                _ev("usb_connected", "2026-10-06T03:32:00Z", PEN, "usb:connected:07815567:aa:1"),
                _ev("usb_at_boot", "2026-10-06T03:30:00Z", dict(PEN, user=None), "usb:at_boot:07815567:aa:2"),
                _ev(
                    "usb_connected",
                    "2026-10-05T03:32:00Z",
                    {"vendor": "HP", "model": "Flash"},
                    "usb:old",
                    "USB drive connected: HP",
                ),
                _ev("usb_pretend", "2026-10-06T03:32:00Z", {}, "usb:bad"),
                _ev("usb_unseen", "bad time", PEN, "usb:badtime"),
            ],
            "present": 1,
        }
    )
    got = pc_data.parse_events(value)
    assert [e["kind"] for e in got] == ["usb_connected", "usb_at_boot", "usb_connected"]
    assert got[0]["title"] == "Pen drive SanDisk Cruzer Blade 32 GB plugged in (user ravi)"
    assert got[1]["title"].startswith("Storage SanDisk Cruzer Blade 32 GB was plugged in while the PC was off")
    assert got[2]["title"] == "USB drive connected: HP"  # old shape keeps the agent's title
    assert got[0]["detail"]["size_bytes"] == 32010928128 and got[0]["detail"]["unique_serial"] is True
    assert got[0]["detail"]["user"] == "PC\\ravi"


def test_ingest_orbit_usb_stores_each_key_once_and_the_events_tab_filters(admin: TestClient) -> None:
    d1, _ = _two_devices(admin)
    zbx = FakeZabbix()
    t0 = int(NOW.timestamp())
    plug = _ev("usb_connected", "2026-09-30T05:00:00Z", PEN, "usb:connected:07815567:aa:100")
    off = _ev("usb_at_boot", "2026-09-30T03:30:00Z", dict(PEN, user=None, source="boot"), "usb:at_boot:07815567:aa:90")
    zbx.items = [_item("h1", "orbit.usb", {"events": []}, t0)]
    zbx.history = [
        {"itemid": "h1-orbit.usb", "clock": str(t0 - 300), "value": json.dumps({"v": 1, "events": [off, plug]})},
        {"itemid": "h1-orbit.usb", "clock": str(t0 - 200), "value": json.dumps({"v": 1, "events": [plug]})},  # re-sent
    ]
    state = pc_data.PcDataState()
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        r = pc_data.run_zabbix_pc_data(db, zbx, state, NOW)
        assert r.events_added == 2
        assert pc_data.run_zabbix_pc_data(db, zbx, state, NOW + timedelta(minutes=5)).events_added == 0
        rows = db.scalars(select(DeviceEvent).where(DeviceEvent.device_id == d1).order_by(DeviceEvent.at)).all()
        assert [r.kind for r in rows] == ["usb_at_boot", "usb_connected"]
        assert rows[1].title.startswith("Pen drive SanDisk Cruzer Blade 32 GB plugged in")
        assert rows[0].detail["source"] == "boot"
    # The device's Events tab can ask for the new kinds.
    res = admin.get(f"/api/devices/{d1}/events", params={"kind": "usb_connected,usb_at_boot,usb_removed,usb_unseen"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert [e["kind"] for e in body["items"]] == ["usb_connected", "usb_at_boot"]
    assert body["counts"]["usb_at_boot"] == 1
    assert admin.get(f"/api/devices/{d1}/events", params={"kind": "usb_pretend"}).status_code == 422


def test_orbit_usb_is_read_by_its_own_loop() -> None:
    from app.providers import zabbix

    assert "orbit.usb" in zabbix.SEPARATELY_READ_KEYS
    assert pc_data.KEY_USB == "orbit.usb"
