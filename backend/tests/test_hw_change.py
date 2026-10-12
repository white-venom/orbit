"""Hardware change detector: RAM / disk removed or added, partial and first inventories, repeats, the alert mapping."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import alerts as al
from app import hw_change
from app.models import Alert, Device, DeviceEvent
from app.timeutil import utcnow

SSD = {"model": "Samsung SSD 870 EVO 500GB", "serial": "S6PE1", "size_gb": 465.8, "media": "SSD"}
HDD = {"model": "WDC WD10EZEX", "serial": "WD-77", "size_gb": 931.5, "media": "HDD"}
BASE: dict[str, Any] = {
    "manufacturer": "Gigabyte",
    "model": "B760M H",
    "cpu": "Intel Core i5-14600K",
    "ram_gb": 16.0,
    "bios_serial": "SN123",
    "physical_disks": [SSD, HDD],
    "monitors": [{"manufacturer": "Dell", "model": "P2422H", "serial": "M1"}],
}


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()


def _pc(db: Any) -> Device:
    d = db.scalars(select(Device).where(Device.state == "approved", Device.type == "pc").order_by(Device.id)).first()
    assert d is not None
    for e in db.scalars(select(DeviceEvent).where(DeviceEvent.device_id == d.id, DeviceEvent.kind == "hw_changed")):
        db.delete(e)
    for a in db.scalars(select(Alert)):
        db.delete(a)
    db.commit()
    return d  # type: ignore[no-any-return]


def _new(**changes: Any) -> dict[str, Any]:
    hw = deepcopy(BASE)
    hw.update(changes)
    return hw


def _rc(db: Any, d: Device, old: Any, new: Any) -> int:
    """Two inventories in a row with the same change (a change is written only when confirmed)."""
    first = deepcopy(new)
    hw_change.record_changes(db, d, old, first)
    return hw_change.record_changes(db, d, first, deepcopy(new))


def _events(db: Any, d: Device) -> list[DeviceEvent]:
    return list(db.scalars(select(DeviceEvent).where(DeviceEvent.device_id == d.id, DeviceEvent.kind == "hw_changed")))


def test_ram_removed(admin: TestClient) -> None:
    with _db(admin) as db:
        d = _pc(db)
        assert _rc(db, d, BASE, _new(ram_gb=8.0)) == 1
        (e,) = _events(db, d)
        assert e.title == "RAM removed: 16 GB → 8 GB"
        assert e.detail["severity"] == "critical" and e.detail["ram_before_gb"] == 16 and e.detail["ram_after_gb"] == 8
        assert e.detail["removed"] == ["8 GB"] and e.detail["added"] == []


def test_ram_noise_is_ignored(admin: TestClient) -> None:
    with _db(admin) as db:
        d = _pc(db)
        assert _rc(db, d, BASE, _new(ram_gb=15.9)) == 0


def test_disk_removed_and_added(admin: TestClient) -> None:
    with _db(admin) as db:
        d = _pc(db)
        assert _rc(db, d, BASE, _new(physical_disks=[SSD])) == 1
        (e,) = _events(db, d)
        assert e.title.startswith("Disk removed: WDC WD10EZEX") and "S/N WD-77" in e.title
        assert e.detail["severity"] == "critical"
        new_disk = {"model": "Kingston NV2", "serial": "K9", "size_gb": 232.9, "media": "SSD"}
        assert _rc(db, d, BASE, _new(physical_disks=[SSD, HDD, new_disk])) == 1
        added = [x for x in _events(db, d) if x.title.startswith("Disk added")]
        assert len(added) == 1 and added[0].detail["severity"] == "warning"


def test_usb_disks_are_ignored(admin: TestClient) -> None:
    usb = {"model": "Kingston DataTraveler USB Device", "serial": "U1", "size_gb": 14.5, "media": "unknown"}
    with _db(admin) as db:
        d = _pc(db)
        assert _rc(db, d, _new(physical_disks=[SSD, usb]), _new(physical_disks=[SSD])) == 0
        assert _rc(db, d, _new(physical_disks=[SSD]), _new(physical_disks=[SSD, usb])) == 0


def test_cpu_board_and_monitor(admin: TestClient) -> None:
    with _db(admin) as db:
        d = _pc(db)
        assert _rc(db, d, BASE, _new(cpu="Intel Core i7-14700K")) == 1
        assert _rc(db, d, BASE, _new(bios_serial="SN999")) == 1
        assert _rc(db, d, BASE, _new(bios_serial="Default string")) == 0  # placeholder
        assert _rc(db, d, BASE, _new(monitors=[{"manufacturer": "LG", "model": "24MK", "serial": "M2"}])) == 2
        mon = [e for e in _events(db, d) if e.detail["what"] == "monitor"]
        assert len(mon) == 2 and all(e.detail["severity"] == "info" for e in mon)


def test_partial_and_first_inventory_make_no_event(admin: TestClient) -> None:
    with _db(admin) as db:
        d = _pc(db)
        # First inventory: nothing before.
        assert _rc(db, d, None, BASE) == 0
        assert _rc(db, d, {}, BASE) == 0
        # Partial new inventory: missing / empty sections are not "removed".
        partial = {"manufacturer": "Gigabyte", "physical_disks": [], "ram_gb": 0, "cpu": "", "monitors": []}
        assert _rc(db, d, BASE, partial) == 0
        no_disks = deepcopy(BASE)
        del no_disks["physical_disks"]
        assert _rc(db, d, BASE, no_disks) == 0
        assert _rc(db, d, no_disks, BASE) == 0  # older agent had no disks: nothing to compare
        assert _events(db, d) == []


def test_repeat_does_not_duplicate(admin: TestClient) -> None:
    with _db(admin) as db:
        d = _pc(db)
        assert _rc(db, d, BASE, _new(ram_gb=8.0)) == 1
        assert _rc(db, d, BASE, _new(ram_gb=8.0)) == 0
        assert len(_events(db, d)) == 1


def test_alert_mapping(admin: TestClient) -> None:
    with _db(admin) as db:
        # The demo data's device events fall on dates relative to today; clear them so only this test's count.
        for e in db.scalars(select(DeviceEvent)):
            db.delete(e)
        db.commit()
        d = _pc(db)
        al._set_mark(db, al.WATERMARK_EVENTS, db.scalar(select(func.max(DeviceEvent.id))) or 0)
        _rc(db, d, BASE, _new(ram_gb=8.0, cpu="Intel Core i7-14700K", monitors=[]))
        _rc(db, d, BASE, _new(monitors=[{"manufacturer": "LG", "model": "24MK", "serial": "M2"}]))
        db.commit()
        assert al.sync_device_events(db, utcnow()) == 4  # ram, cpu, monitor removed, monitor added
        db.commit()
        rows = db.scalars(select(Alert).order_by(Alert.id)).all()
        assert all(a.rule == "hardware.change" for a in rows)
        sev = {a.detail["what"]: a.severity for a in rows}
        assert sev == {"ram": "critical", "cpu": "warning"}  # monitors: no alert
        assert "hardware.change" in {r["id"] for r in al.rules_state(db)}


def test_single_odd_reading_is_not_an_event(admin: TestClient) -> None:
    with _db(admin) as db:
        d = _pc(db)
        odd = _new(ram_gb=8.0)
        assert hw_change.record_changes(db, d, BASE, odd) == 0
        assert _events(db, d) == []
        assert hw_change.PENDING in odd
        # back to normal: the marker is cleared and nothing is written
        back = _new()
        assert hw_change.record_changes(db, d, odd, back) == 0
        assert hw_change.PENDING not in back and _events(db, d) == []


def test_two_readings_write_one_event(admin: TestClient) -> None:
    with _db(admin) as db:
        d = _pc(db)
        first = _new(ram_gb=8.0)
        assert hw_change.record_changes(db, d, BASE, first) == 0
        second = _new(ram_gb=8.0)
        assert hw_change.record_changes(db, d, first, second) == 1
        assert len(_events(db, d)) == 1
        third = _new(ram_gb=8.0)  # still 8 GB: the new baseline is confirmed, nothing more
        assert hw_change.record_changes(db, d, second, third) == 0
        assert len(_events(db, d)) == 1
