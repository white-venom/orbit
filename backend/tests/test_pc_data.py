"""Agent 0.2.4 PC data (Phase 2b): the new hardware / security fields in map_inventory, the pc data loop (work hours
and app usage overwritten per day, events stored once per key, the local admin comparison) and the device endpoints
with the personal-data rule (reports.work_hours / reports.app_usage) and the scope rule."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

from conftest import branch_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import pc_data
from app.demo_pc_data import EXTRA_ADMIN_PCS, SHOWCASE_PC
from app.models import AppSetting, AppUsageDay, Device, DeviceEvent, Event, UserActivityDay
from app.providers.zabbix import map_inventory

NOW = datetime(2026, 9, 30, 9, 0, tzinfo=UTC)  # 14:30 IST
TODAY = date(2026, 9, 30)


def _item(hostid: str, key: str, value: Any, clock: int, itemid: str | None = None) -> dict[str, Any]:
    return {
        "itemid": itemid or f"{hostid}-{key}",
        "hostid": hostid,
        "key_": key,
        "lastvalue": value if isinstance(value, str) else json.dumps(value),
        "lastclock": str(clock),
    }


# ---- map_inventory: the new fields ---------------------------------------------------------------------------


INVENTORY_024 = {
    "hostname": "HO-R1-PC05",
    "device_key": "KEY-5",
    "bios_serial": "ABC123",
    "os": {"name": "Windows 11 Pro"},
    "agent_version": "0.2.4",
    "monitors": [{"manufacturer": "Dell", "model": "DELL P2419H", "serial": "CN0ABC", "year": 2021}, "junk"],
    "peripherals": {"keyboards": [{"name": "HID Keyboard Device"}, {"name": "hid keyboard device"}], "mice": []},
    "printers": [
        {"name": "HP LaserJet", "driver": "HP PCL 6", "port": "IP_192.168.5.240", "network": True, "default": True},
        {"name": "", "port": "USB001"},
    ],
    "network_link": {
        "kind": "wifi",
        "wifi": {"ssid": "Office-5G", "signal_pct": 72, "band": "5 GHz", "rx_mbps": 866.7},
    },
}
SECURITY_024 = {
    "antivirus": {"name": "Microsoft Defender Antivirus", "enabled": True, "up_to_date": True},
    "windows_update": {"pending_count": 0, "last_installed_at": "2026-09-28T04:00:00Z"},
    "bitlocker": {
        "volumes": [{"drive": "c:", "protection": "on", "status": "Fully encrypted", "method": "XTS-AES 128"}],
        "system_drive": "on",
        "reason": None,
    },
    "local_admins": [
        {"name": "PC\\Administrator", "kind": "user", "source": "local", "sid": "S-1-5-21-1-2-3-500"},
        {"name": "S-1-5-21-9-9-9-1013", "kind": "weird", "source": "martian"},
    ],
    "screen_lock": {"enabled": True, "timeout_seconds": 600, "source": "policy"},
    "firewall": {"domain": True, "private": True, "public": False, "active": ["public", "bogus"]},
}


def _inv_items(inventory: dict[str, Any], security: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        "orbit.inventory": _item("1", "orbit.inventory", inventory, 1),
        "orbit.security": _item("1", "orbit.security", security, 1),
    }


def test_map_inventory_keeps_the_agent_024_fields() -> None:
    out = map_inventory(_inv_items(INVENTORY_024, SECURITY_024))
    hw, sec = out["hardware"], out["security"]
    assert hw["monitors"] == [{"manufacturer": "Dell", "model": "DELL P2419H", "serial": "CN0ABC", "year": 2021}]
    assert hw["peripherals"] == {"keyboards": [{"name": "HID Keyboard Device"}], "mice": []}  # one entry per name
    assert hw["printers"] == [
        {
            "name": "HP LaserJet",
            "driver": "HP PCL 6",
            "port": "IP_192.168.5.240",
            "network": True,
            "default": True,
            "shared": False,
        }
    ]
    assert hw["network_link"]["kind"] == "wifi"
    assert hw["network_link"]["wifi"] == {
        "ssid": "Office-5G",
        "signal_pct": 72,
        "band": "5 GHz",
        "rx_mbps": 866.7,
        "tx_mbps": None,
    }
    assert sec["bitlocker"]["system_drive"] == "on" and sec["bitlocker"]["volumes"][0]["drive"] == "C:"
    # The agent's extra "sid" is not kept; odd enum values become "user" / "unknown".
    assert sec["local_admins"] == [
        {"name": "PC\\Administrator", "kind": "user", "source": "local"},
        {"name": "S-1-5-21-9-9-9-1013", "kind": "user", "source": "unknown"},
    ]
    assert sec["screen_lock"]["enabled"] is True and sec["screen_lock"]["source"] == "policy"
    assert sec["firewall"] == {"domain": True, "private": True, "public": False, "active": ["public"]}
    assert sec["antivirus"]["enabled"] is True  # the older fields are unchanged


def test_map_inventory_older_agent_has_no_new_keys() -> None:
    inv = {k: v for k, v in INVENTORY_024.items() if k not in ("monitors", "peripherals", "printers", "network_link")}
    sec = {k: SECURITY_024[k] for k in ("antivirus", "windows_update")}
    out = map_inventory(_inv_items(inv, sec))
    # "Not reported yet": the keys are absent (risk.py, reports.py and the device page tell this apart).
    for key in ("monitors", "peripherals", "printers", "network_link"):
        assert key not in out["hardware"]
    for key in ("bitlocker", "local_admins", "screen_lock", "firewall"):
        assert key not in out["security"]


def test_map_inventory_unreadable_parts_stay_explicit() -> None:
    sec = {
        **SECURITY_024,
        "bitlocker": {"volumes": [], "system_drive": "unknown", "reason": "access_denied"},
        "local_admins": None,
        "screen_lock": {"enabled": None, "timeout_seconds": None, "source": "unknown"},
        "firewall": {"domain": None, "private": None, "public": None},
    }
    inv = {**INVENTORY_024, "network_link": {"kind": "cable?", "wifi": {"ssid": "x"}}}
    out = map_inventory(_inv_items(inv, sec))
    assert out["security"]["local_admins"] is None  # the agent could not read the group
    assert out["security"]["bitlocker"]["reason"] == "access_denied"
    assert out["hardware"]["network_link"] == {"kind": "none", "wifi": None}


# ---- parsing ---------------------------------------------------------------------------------------------------------


def test_parse_activity_merges_names_and_apps() -> None:
    value = {
        "day": "2026-09-30",
        "users": [
            {
                "username": "Pankaj",
                "first_active_at": "2026-09-30T03:40:00Z",
                "last_active_at": "2026-09-30T08:00:00Z",
                "active_seconds": 3600,
                "idle_seconds": 300,
                "apps": [{"app": "EXCEL", "title": "Microsoft Excel", "seconds": 1000}],
            },
            {
                "username": "pankaj",
                "first_active_at": "2026-09-30T03:30:00Z",
                "last_active_at": "2026-09-30T07:00:00Z",
                "active_seconds": 600,
                "idle_seconds": 60,
                "apps": [{"app": "excel", "seconds": 200}, {"app": "chrome", "title": "Google Chrome", "seconds": 0}],
            },
            {"username": "", "active_seconds": 5},
            "junk",
        ],
    }
    parsed = pc_data.parse_activity(json.dumps(value))
    assert parsed is not None
    day, users = parsed
    assert day == TODAY and len(users) == 1
    u = users[0]
    assert u["active_seconds"] == 4200 and u["idle_seconds"] == 360
    assert u["first_active_at"] == datetime(2026, 9, 30, 3, 30, tzinfo=UTC)
    assert u["apps"] == [{"app": "excel", "title": "Microsoft Excel", "seconds": 1200}]  # chrome had 0 s
    assert pc_data.parse_activity("not json") is None
    assert pc_data.parse_activity({"day": "yesterday", "users": []}) is None


def test_parse_events_keeps_only_valid_ones() -> None:
    value = {
        "events": [
            {
                "kind": "usb_connected",
                "at": "2026-09-30T05:00:00Z",
                "title": "USB drive connected: HP",
                "key": "usb:1a",
                "detail": {"vendor": "HP", "size_gb": 62.5, "nested": {"x": 1}, "Bad Key": "x"},
            },
            {"kind": "bsod", "at": "2026-09-30T05:00:00Z", "key": "bsod:2b"},
            {"kind": "admin_added", "at": "2026-09-30T05:00:00Z", "key": "admin_added:x"},  # backend-only kind
            {"kind": "usb_connected", "at": "2026-09-30T05:00:00Z", "key": "admin:1"},  # backend key space
            {"kind": "app_crash", "at": "not a time", "key": "app_crash:3"},
            {"kind": "app_hang", "at": "2026-09-30T05:00:00Z", "key": ""},
        ]
    }
    events = pc_data.parse_events(json.dumps(value))
    assert [e["kind"] for e in events] == ["usb_connected", "bsod"]
    assert events[0]["detail"] == {"vendor": "HP", "size_gb": 62.5}
    assert events[1]["title"] == "Blue screen"  # default title


def test_agent_at_least() -> None:
    assert pc_data.agent_at_least("0.2.4") and pc_data.agent_at_least("0.10.0") and pc_data.agent_at_least("7.0.4")
    assert not pc_data.agent_at_least("0.2.3") and not pc_data.agent_at_least(None) and not pc_data.agent_at_least("x")


# ---- the Zabbix run ------------------------------------------------------------------------------------------------


class FakeZabbix:
    """item.get returns `items`; history.get returns the rows of `history` inside the asked time window."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []
        self.history_calls: list[tuple[list[str], int, int]] = []

    def item_get(self, **params: Any) -> list[dict[str, Any]]:
        keys = set(params["filter"]["key_"])
        return [i for i in self.items if i["key_"] in keys and i["hostid"] in params["hostids"]]

    def history_get(self, itemids: list[str], value_type: int, time_from: int, time_till: int) -> list[dict[str, Any]]:
        self.history_calls.append((list(itemids), time_from, time_till))
        return [
            r
            for r in self.history
            if r["itemid"] in itemids and time_from <= int(r["clock"]) <= time_till and value_type == 4
        ]


def _activity(day: str, active: int, excel: int, user: str = "pankaj") -> dict[str, Any]:
    return {
        "day": day,
        "users": [
            {
                "username": user,
                "first_active_at": f"{day}T03:40:00Z",
                "last_active_at": f"{day}T08:30:00Z",
                "active_seconds": active,
                "idle_seconds": 120,
                "apps": [{"app": "excel", "title": "Microsoft Excel", "seconds": excel}],
            }
        ],
    }


def _two_devices(admin: TestClient) -> tuple[int, int]:
    """Two approved agent PCs linked to Zabbix hosts h1 / h2, without the demo's PC data."""
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        ds = db.scalars(
            select(Device)
            .where(Device.type == "pc", Device.state == "approved", Device.hostname.notin_(EXTRA_ADMIN_PCS))
            .order_by(Device.id)
            .limit(2)
        ).all()
        for d, host in zip(ds, ("h1", "h2"), strict=True):
            d.zabbix_host_id = host
        for model in (UserActivityDay, AppUsageDay, DeviceEvent):
            db.execute(model.__table__.delete().where(model.device_id.in_([d.id for d in ds])))
        db.commit()
        return ds[0].id, ds[1].id


def test_activity_rows_are_overwritten_never_added(admin: TestClient) -> None:
    d1, _ = _two_devices(admin)
    zbx = FakeZabbix()
    t0 = int(NOW.timestamp())
    zbx.items = [_item("h1", "orbit.activity", _activity("2026-09-30", 3000, 1000), t0 - 60)]
    state = pc_data.PcDataState()
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        r = pc_data.run_zabbix_pc_data(db, zbx, state, NOW)
        assert r.activity_users == 1 and zbx.history_calls == []  # first run: the latest value only
        # Two more values arrive; both are read from the history, the newer one wins.
        later = NOW + timedelta(minutes=5)
        zbx.history = [
            {
                "itemid": "h1-orbit.activity",
                "clock": str(t0 + 100),
                "value": json.dumps(_activity("2026-09-30", 3200, 1100)),
            },
            {
                "itemid": "h1-orbit.activity",
                "clock": str(t0 + 250),
                "value": json.dumps(_activity("2026-09-30", 3300, 1150)),
            },
        ]
        zbx.items[0]["lastclock"] = str(t0 + 250)
        pc_data.run_zabbix_pc_data(db, zbx, state, later)
        # The same values read again (overlap) change nothing.
        pc_data.run_zabbix_pc_data(db, zbx, state, later + timedelta(seconds=30))
        rows = db.scalars(select(UserActivityDay).where(UserActivityDay.device_id == d1)).all()
        assert len(rows) == 1 and rows[0].active_seconds == 3300 and rows[0].idle_seconds == 120
        assert rows[0].first_active_at == datetime(2026, 9, 30, 3, 40, tzinfo=UTC)
        apps = db.scalars(select(AppUsageDay).where(AppUsageDay.device_id == d1)).all()
        assert [(a.app, a.app_title, a.seconds) for a in apps] == [("excel", "Microsoft Excel", 1150)]
        # A value of the next day starts new rows; yesterday's stay as they were.
        nxt = later + timedelta(days=1)
        zbx.history = [
            {
                "itemid": "h1-orbit.activity",
                "clock": str(int(nxt.timestamp()) - 10),
                "value": json.dumps(_activity("2026-10-01", 60, 30)),
            }
        ]
        zbx.items[0]["lastclock"] = str(int(nxt.timestamp()) - 10)
        state.activity_since = int(nxt.timestamp()) - 200
        pc_data.run_zabbix_pc_data(db, zbx, state, nxt)
        days = {
            r.day: r.active_seconds for r in db.scalars(select(UserActivityDay).where(UserActivityDay.device_id == d1))
        }
        assert days == {TODAY: 3300, date(2026, 10, 1): 60}


def test_events_are_stored_once_per_key(admin: TestClient) -> None:
    d1, d2 = _two_devices(admin)
    zbx = FakeZabbix()
    t0 = int(NOW.timestamp())
    usb = {"kind": "usb_connected", "at": "2026-09-30T05:00:00Z", "title": "USB drive connected: HP", "key": "usb:aa"}
    crash = {
        "kind": "app_crash",
        "at": "2026-09-30T06:00:00Z",
        "title": "EXCEL.EXE crashed",
        "key": "app_crash:bb",
        "detail": {"app": "EXCEL.EXE"},
    }
    zbx.items = [_item("h1", "orbit.events", {"events": []}, t0), _item("h2", "orbit.events", {"events": []}, t0)]
    zbx.history = [
        {"itemid": "h1-orbit.events", "clock": str(t0 - 600), "value": json.dumps({"events": [usb]})},
        {"itemid": "h1-orbit.events", "clock": str(t0 - 300), "value": json.dumps({"events": [usb, crash]})},  # re-sent
        {
            "itemid": "h2-orbit.events",
            "clock": str(t0 - 300),
            "value": json.dumps({"events": [usb]}),
        },  # same key, other PC
        {"itemid": "h2-orbit.events", "clock": str(t0 - 200), "value": "{broken"},
    ]
    state = pc_data.PcDataState()
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        r = pc_data.run_zabbix_pc_data(db, zbx, state, NOW)
        assert r.events_added == 3
        # The first run looked back a day; the next run reads from the previous one on (with a small overlap).
        assert zbx.history_calls[0][1] <= t0 - 24 * 3600
        r = pc_data.run_zabbix_pc_data(db, zbx, state, NOW + timedelta(minutes=5))
        assert r.events_added == 0
        assert zbx.history_calls[-1][1] >= t0 - pc_data.HISTORY_OVERLAP
        kinds = sorted(k for (k,) in db.execute(select(DeviceEvent.kind).where(DeviceEvent.device_id == d1)))
        assert kinds == ["app_crash", "usb_connected"]
        assert db.scalar(select(func.count(DeviceEvent.id)).where(DeviceEvent.device_id == d2)) == 1


def _set_admins(db: Any, device_id: int, names: list[str] | None) -> None:
    d = db.get(Device, device_id)
    sec = dict(d.security or {})
    if names is None:
        sec.pop("local_admins", None)
    else:
        sec["local_admins"] = [{"name": n, "kind": "user", "source": "local"} for n in names]
    d.security = sec
    db.commit()


def test_admin_changes_become_events(admin: TestClient) -> None:
    d1, _ = _two_devices(admin)
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.execute(DeviceEvent.__table__.delete().where(DeviceEvent.kind.in_(["admin_added", "admin_removed"])))
        db.execute(AppSetting.__table__.delete().where(AppSetting.key == pc_data.ADMIN_SNAPSHOT_KEY))
        db.commit()
        _set_admins(db, d1, ["PC\\Administrator", "PC\\itadmin"])
        # First list: remembered, no event (for every agent device of the demo too).
        assert pc_data.diff_admins(db, NOW) == 0
        db.commit()
        assert db.scalar(select(func.count(DeviceEvent.id)).where(DeviceEvent.kind == "admin_added")) == 0
        # A new member (other case of an old one is no change).
        _set_admins(db, d1, ["PC\\ADMINISTRATOR", "PC\\itadmin", "PC\\rahul"])
        assert pc_data.diff_admins(db, NOW + timedelta(minutes=5)) == 1
        db.commit()
        added = db.scalars(
            select(DeviceEvent).where(DeviceEvent.device_id == d1, DeviceEvent.kind == "admin_added")
        ).all()
        assert [e.detail["name"] for e in added] == ["PC\\rahul"]
        feed = db.scalars(select(Event).where(Event.kind == "admin_added", Event.device_id == d1)).all()
        assert len(feed) == 1 and feed[0].severity == "warning" and feed[0].title.startswith("New admin account on ")
        assert feed[0].title.endswith(": PC\\rahul")
        # Nothing new: nothing added. Not readable this time (older agent / null): the last list is kept.
        assert pc_data.diff_admins(db, NOW + timedelta(minutes=10)) == 0
        _set_admins(db, d1, None)
        assert pc_data.diff_admins(db, NOW + timedelta(minutes=15)) == 0
        db.commit()
        # Removed later.
        _set_admins(db, d1, ["PC\\Administrator", "PC\\itadmin"])
        assert pc_data.diff_admins(db, NOW + timedelta(minutes=20)) == 1
        db.commit()
        removed = db.scalars(
            select(DeviceEvent).where(DeviceEvent.device_id == d1, DeviceEvent.kind == "admin_removed")
        )
        assert [e.detail["name"] for e in removed] == ["PC\\rahul"]
        assert db.scalar(select(func.count(Event.id)).where(Event.kind == "admin_added", Event.device_id == d1)) == 1


def test_loop_stops_and_survives_errors(admin: TestClient) -> None:
    factory = admin.app.state.sessionmaker  # type: ignore[attr-defined]

    async def run() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            pc_data.pc_data_loop(factory, admin.app.state.provider, admin.app.state.settings, stop)
        )  # type: ignore[attr-defined]
        await asyncio.sleep(0.5)  # one pass (demo provider: the admin comparison only) and the clean-up
        stop.set()
        await asyncio.wait_for(task, timeout=10)

    asyncio.run(run())


# ---- endpoints -----------------------------------------------------------------------------------------------------


def _showcase(admin: TestClient) -> int:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return int(db.scalar(select(Device.id).where(Device.hostname == SHOWCASE_PC)))


def _hq_room_scope(admin: TestClient) -> dict[str, Any]:
    return {"all": False, "branch_ids": [branch_id(admin, "HO")]}


def test_activity_endpoint_with_all_rights(admin: TestClient) -> None:
    dev = _showcase(admin)
    r = admin.get(f"/api/devices/{dev}/activity?days=14")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["work_hours"] is True and body["app_usage"] is True and body["needs_agent"] is False
    assert len(body["days"]) == 14 and body["days"][0]["day"] >= body["days"][1]["day"]  # today first
    worked = [d for d in body["days"] if d["totals"]["users"] > 0]
    assert worked, "the demo seeds work hours for the showcase PC"
    d0 = worked[0]
    u = d0["users"][0]
    assert u["username"] and u["active_seconds"] > 0 and u["apps"] and u["apps"][0]["seconds"] > 0
    assert d0["totals"]["active_seconds"] == sum(x["active_seconds"] for x in d0["users"])
    assert len(u["apps"]) <= 10


def test_activity_endpoint_personal_data_rule(admin: TestClient) -> None:
    dev = _showcase(admin)
    scope = _hq_room_scope(admin)
    plain = staff_client(admin, "viewonly", ["devices.view"], scope)
    body = plain.get(f"/api/devices/{dev}/activity").json()
    assert body["work_hours"] is False and body["app_usage"] is False
    assert all(d["users"] == [] for d in body["days"])  # no names, no apps
    assert any(d["totals"]["active_seconds"] > 0 for d in body["days"])  # the totals stay

    hours = staff_client(admin, "hoursonly", ["devices.view", "reports.work_hours"], scope)
    body = hours.get(f"/api/devices/{dev}/activity").json()
    users = [u for d in body["days"] for u in d["users"]]
    assert users and all(u["active_seconds"] is not None and u["apps"] == [] for u in users)

    apps = staff_client(admin, "appsonly", ["devices.view", "reports.app_usage"], scope)
    body = apps.get(f"/api/devices/{dev}/activity").json()
    users = [u for d in body["days"] for u in d["users"]]
    assert users and all(u["active_seconds"] is None and u["first_active_at"] is None for u in users)
    assert any(u["apps"] for u in users)


def test_endpoints_follow_scope_and_rights(admin: TestClient) -> None:
    dev = _showcase(admin)  # head office
    other = staff_client(
        admin,
        "br1staff",
        ["devices.view", "reports.work_hours"],
        {"all": False, "branch_ids": [branch_id(admin, "BR1")]},
    )
    assert other.get(f"/api/devices/{dev}/activity").status_code == 404
    assert other.get(f"/api/devices/{dev}/events").status_code == 404
    none = staff_client(admin, "norights", [], _hq_room_scope(admin))
    assert none.get(f"/api/devices/{dev}/activity").status_code == 403
    assert admin.get("/api/devices/999999/activity").status_code == 404
    assert admin.get(f"/api/devices/{dev}/activity?days=0").status_code == 422
    assert admin.get(f"/api/devices/{dev}/activity?days=32").status_code == 422


def test_events_endpoint(admin: TestClient) -> None:
    dev = _showcase(admin)
    body = admin.get(f"/api/devices/{dev}/events").json()
    kinds = {e["kind"] for e in body["items"]}
    assert {"usb_connected", "app_crash", "bsod", "admin_added", "admin_removed"} <= kinds
    assert body["total"] == len(body["items"]) == sum(body["counts"].values())
    ats = [e["at"] for e in body["items"]]
    assert ats == sorted(ats, reverse=True)  # newest first
    usb = next(e for e in body["items"] if e["kind"] == "usb_connected")
    assert usb["detail"]["vendor"] and usb["title"].startswith("USB drive connected")

    only = admin.get(f"/api/devices/{dev}/events?kind=admin_added,admin_removed").json()
    assert {e["kind"] for e in only["items"]} == {"admin_added", "admin_removed"} and only["total"] == 3
    assert only["counts"] == body["counts"]  # counts are never filtered
    page = admin.get(f"/api/devices/{dev}/events?limit=2&offset=1").json()
    assert [e["id"] for e in page["items"]] == [e["id"] for e in body["items"][1:3]]
    bad = admin.get(f"/api/devices/{dev}/events?kind=usb_connected,nope")
    assert bad.status_code == 422 and bad.json()["code"] == "validation_error"


def test_needs_agent_for_an_old_agent_without_data(admin: TestClient) -> None:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalars(
            select(Device).where(Device.type == "pc", Device.state == "approved").order_by(Device.id.desc())
        ).first()
        assert d is not None
        for model in (UserActivityDay, AppUsageDay, DeviceEvent):
            db.execute(model.__table__.delete().where(model.device_id == d.id))
        d.agent_version = "0.2.3"
        db.commit()
        dev = d.id
    assert admin.get(f"/api/devices/{dev}/activity").json()["needs_agent"] is True
    assert admin.get(f"/api/devices/{dev}/events").json()["needs_agent"] is True


def test_device_detail_carries_the_new_fields(admin: TestClient) -> None:
    dev = _showcase(admin)
    d = admin.get(f"/api/devices/{dev}").json()
    hw, sec = d["hardware"], d["security"]
    assert len(hw["monitors"]) == 2 and hw["monitors"][0]["model"]
    assert hw["peripherals"]["keyboards"] and hw["printers"][0]["network"] is True
    assert hw["network_link"]["kind"] == "ethernet"
    assert sec["bitlocker"]["system_drive"] == "on" and sec["screen_lock"]["timeout_seconds"] == 600
    assert len(sec["local_admins"]) == 3 and sec["firewall"]["public"] is True
    # A Wi-Fi PC of the demo.
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        wifi = int(db.scalar(select(Device.id).where(Device.hostname == "HO-R2-PC04")))
    link = admin.get(f"/api/devices/{wifi}").json()["hardware"]["network_link"]
    assert link["kind"] == "wifi" and link["wifi"]["ssid"] and 0 <= link["wifi"]["signal_pct"] <= 100
    # The showcase PC has 3 local admins: the security issue list says so (risk.py rule).
    assert any(i["kind"] == "too_many_admins" for i in d["security_issues"])
