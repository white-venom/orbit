"""Alerts: stored severity applies, late-committed events are not missed or counted twice, old events raise nothing,
and the USB request / Pending sources."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_alerts import _clear, _db, _pc

from app import alerts as al
from app.models import Alert, Device, DeviceEvent, RestrictionRequest
from app.timeutil import utcnow


def _ev(d: Device, key: str, at: Any = None, kind: str = "bsod") -> DeviceEvent:
    return DeviceEvent(device_id=d.id, at=at or utcnow(), kind=kind, title="t", detail={}, key=key)


def test_stored_severity_is_applied(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        al.save_rules(db, {"usb.storage": {"severity": "critical"}}, "t")
        a = al.raise_alert(db, rule="usb.storage", key="sev", severity="info", title="x")
        assert a is not None and a.severity == "critical"
        al.save_rules(db, {"usb.storage": {"severity": "warning"}}, "t")  # leave it tidy


def test_late_event_is_picked_up_and_not_counted_twice(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db, events=True)
        d = _pc(db)
        al._set_mark(db, al.WATERMARK_EVENTS, db.scalar(select(func.max(DeviceEvent.id))) or 0)
        low = _ev(d, "late:low")
        high = _ev(d, "late:high")
        db.add(low)
        db.flush()  # `low` has the lower id ...
        db.add(high)
        db.commit()
        # ... but the sync only saw `high` (low committed late, after the watermark moved past it).
        al._set_mark(db, al.WATERMARK_EVENTS, high.id)
        assert al.sync_device_events(db, utcnow()) == 2  # low is found by the re-scan (and high, first time)
        db.commit()
        assert al.sync_device_events(db, utcnow()) == 0  # a third pass does nothing
        db.commit()
        a = db.scalars(select(Alert).where(Alert.key == f"bsod:{d.id}:late:low")).one()
        assert a.count == 1
        # Two events with the same alert key: a re-scan still counts each once.
        e1, e2 = _ev(d, "same", kind="usb_connected"), _ev(d, "same2", kind="usb_connected")
        e1.detail = e2.detail = {"class": "storage", "name": "Pen", "serial": "Z"}
        db.add_all([e1, e2])
        db.commit()
        al.sync_device_events(db, utcnow())
        al.sync_device_events(db, utcnow())
        db.commit()
        usb = db.scalars(select(Alert).where(Alert.rule == "usb.storage")).one()
        assert usb.count == 2 and sorted(usb.detail["_ev"]) == [e1.id, e2.id]


def test_old_events_do_not_raise_alerts(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db, events=True)
        d = _pc(db)
        al._set_mark(db, al.WATERMARK_EVENTS, db.scalar(select(func.max(DeviceEvent.id))) or 0)
        db.add_all([_ev(d, "old:1", utcnow() - timedelta(days=20)), _ev(d, "new:1")])
        db.commit()
        al.sync_device_events(db, utcnow())
        db.commit()
        keys = [a.key for a in db.scalars(select(Alert))]
        assert keys == [f"bsod:{d.id}:new:1"]


def test_usb_request_and_pending_alerts(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        d = _pc(db)
        now = utcnow()
        rq = RestrictionRequest(
            device_id=d.id,
            username="ravi",
            reason="Bank file",
            minutes=15,
            state="pending",
            created_at=now,
            expires_at=now + timedelta(hours=1),
        )
        db.add(rq)
        db.commit()
        al.sync_status(db, now)
        db.commit()
        a = db.scalars(select(Alert).where(Alert.key == f"usb_request:{rq.id}", Alert.status == "open")).one()
        assert a.severity == "warning" and "ravi" in a.title
        rq.state = "approved"
        db.commit()
        al.sync_status(db, now)
        db.commit()
        assert db.get(Alert, a.id).status == "resolved"
        # A pending device opens an info alert, which closes when it is approved.
        p = db.scalars(select(Device).where(Device.state == "pending")).first()
        if p is not None:
            pa = db.scalars(select(Alert).where(Alert.key == f"pending:{p.id}", Alert.status == "open")).one()
            assert pa.rule == "device.pending" and pa.severity == "info"
            p.state = "approved"
            db.commit()
            al.sync_status(db, now)
            db.commit()
            assert db.get(Alert, pa.id).status == "resolved"
