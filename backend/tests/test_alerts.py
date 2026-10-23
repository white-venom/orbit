"""In-dashboard alerts: raise / dedupe / resolve, disabled rules, the device-event mapping (also old USB rows), status
alerts that close themselves, and the router (rights, ack / resolve / mute / bulk, rules)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from conftest import staff_client
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import alerts as al
from app.models import Alert, Device, DeviceEvent
from app.timeutil import utcnow


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _pc(db: Any) -> Device:
    d = db.scalars(select(Device).where(Device.state == "approved", Device.type == "pc").order_by(Device.id)).first()
    assert d is not None
    return d  # type: ignore[no-any-return]


def _clear(db: Any, events: bool = False) -> None:
    """Remove all alerts; with events=True also the demo data's device events, whose USB plugs fall on dates
    relative to today (so a test that counts alerts from its own events would otherwise depend on the date)."""
    for a in db.scalars(select(Alert)):
        db.delete(a)
    if events:
        for e in db.scalars(select(DeviceEvent)):
            db.delete(e)
    db.commit()


def test_raise_dedupe_and_resolve(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        a = al.raise_alert(db, rule="pc.bsod", key="k1", severity="info", title="One", detail={"x": 1})
        assert a is not None and a.status == "open" and a.count == 1
        b = al.raise_alert(db, rule="pc.bsod", key="k1", severity="critical", title="Two")
        assert b is not None and b.id == a.id and b.count == 2 and b.title == "Two" and b.severity == "critical"
        # A lower severity never lowers it.
        al.raise_alert(db, rule="pc.bsod", key="k1", severity="info", title="Three")
        assert db.get(Alert, a.id).severity == "critical"
        # Acknowledged still dedupes.
        a.status = "acked"
        al.raise_alert(db, rule="pc.bsod", key="k1", severity="info", title="Four")
        assert db.scalar(select(func.count()).select_from(Alert)) == 1
        al.resolve_alert(db, key="k1", reason="Fixed", by="sam")
        db.commit()
        row = db.get(Alert, a.id)
        assert row.status == "resolved" and row.resolved_by == "sam" and row.resolve_reason == "Fixed"
        # After it is resolved, the same key opens a NEW alert.
        c = al.raise_alert(db, rule="pc.bsod", key="k1", severity="info", title="Again")
        assert c is not None and c.id != a.id and c.status == "open"


def test_alert_shows_and_finds_the_pc_user(admin: TestClient) -> None:
    """Request 103: the alert carries the person at its PC, and the search finds the alert by that name."""
    with _db(admin) as db:
        _clear(db)
        d = _pc(db)
        d.assigned_user = "Zubinaa"
        db.commit()
        al.raise_alert(db, rule="pc.bsod", key="k-user", severity="info", title="Crash", device_id=d.id)
        db.commit()
    items = admin.get("/api/alerts", params={"q": "zubinaa"}).json()["items"]
    assert [i["user_name"] for i in items] == ["Zubinaa"]
    assert admin.get("/api/alerts", params={"q": "nobody-here"}).json()["items"] == []


def test_disabled_rule_is_a_no_op(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        al.save_rules(db, {"pc.bsod": {"enabled": False}}, "t")
        assert al.raise_alert(db, rule="pc.bsod", key="k", severity="warning", title="x") is None
        assert db.scalar(select(func.count()).select_from(Alert)) == 0
        state = {r["id"]: r for r in al.rules_state(db)}
        assert state["pc.bsod"]["enabled"] is False and state["usb.storage"]["enabled"] is True
        al.save_rules(db, {"usb.storage": {"severity": "critical"}}, "t")
        a = al.raise_alert(db, rule="usb.storage", key="u", severity="warning", title="x")
        assert a is not None


def test_new_alert_calls_the_notify_hook(admin: TestClient, monkeypatch: Any) -> None:
    seen: list[str] = []
    monkeypatch.setattr(al, "_notify_hook", lambda alert: seen.append(alert.key))
    with _db(admin) as db:
        _clear(db)
        al.raise_alert(db, rule="pc.bsod", key="n1", severity="info", title="x")
        al.raise_alert(db, rule="pc.bsod", key="n1", severity="info", title="x")
    assert seen == ["n1"]  # only for a new alert, not a repeat


def _event(d: Device, kind: str, detail: dict[str, Any], key: str, title: str = "t") -> DeviceEvent:
    return DeviceEvent(device_id=d.id, at=utcnow(), kind=kind, title=title, detail=detail, key=key)


def test_device_event_mapping(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db, events=True)
        d = _pc(db)
        al._set_mark(db, al.WATERMARK_EVENTS, db.scalar(select(func.max(DeviceEvent.id))) or 0)
        db.add_all(
            [
                # An old 0.2.4 row: vendor / model / serial only, no class.
                _event(d, "usb_connected", {"vendor": "Kingston", "model": "DT100", "serial": "S1"}, "t:a"),
                _event(d, "usb_connected", {"class": "storage", "name": "SanDisk", "serial": "S2"}, "t:b"),
                _event(
                    d,
                    "usb_connected",
                    {"class": "keyboard", "name": "Logitech K120", "vid": "046D", "pid": "C31C"},
                    "t:c",
                ),
                _event(d, "usb_at_boot", {"class": "storage", "name": "Pendrive"}, "t:d"),
                _event(d, "usb_unseen", {}, "t:e"),
                _event(d, "usb_removed", {"class": "storage", "name": "SanDisk"}, "t:f"),
                _event(d, "bsod", {}, "t:g"),
                _event(d, "admin_added", {"name": "tempadmin"}, "t:h"),
                _event(d, "app_crash", {}, "t:i"),
            ]
        )
        db.commit()
        assert al.sync_device_events(db, utcnow()) == 9
        db.commit()
        rows = db.scalars(select(Alert).order_by(Alert.id)).all()
        rules = sorted(a.rule for a in rows)
        assert rules == sorted(
            [
                "usb.storage",
                "usb.storage",
                "usb.peripheral",
                "usb.offline_plug",
                "usb.offline_plug",
                "pc.bsod",
                "pc.admin_added",
            ]
        )
        by_rule = {a.rule: a for a in rows if a.rule in ("pc.admin_added", "usb.peripheral")}
        assert by_rule["pc.admin_added"].severity == "critical" and by_rule["usb.peripheral"].severity == "info"
        assert any("Kingston DT100" in a.title for a in rows)
        # Idempotent: the watermark stops a second pass.
        assert al.sync_device_events(db, utcnow()) == 0


def test_usb_hubs_raise_no_alert_and_old_ones_close_once(admin: TestClient) -> None:
    """O79: hubs and composite parents are part of the PC (SERVER had 25+ such alerts)."""
    from app.usb_events import HUB_CLEANUP_REASON, is_hub

    assert is_hub({"class": "hub", "name": "Generic USB Hub"})
    assert is_hub({"class": "other", "name": "USB Composite Device"})
    assert is_hub({"class": "other", "name": "Intel(R) USB 3.10 eXtensible Host Controller"})
    assert is_hub({"class": "other", "name": "USB Root Hub (USB 3.0)"})
    assert not is_hub({"class": "storage", "name": "Hub drive"}) and not is_hub({"class": "keyboard", "name": "K120"})
    with _db(admin) as db:
        _clear(db, events=True)
        d = _pc(db)
        al._set_mark(db, al.WATERMARK_EVENTS, db.scalar(select(func.max(DeviceEvent.id))) or 0)
        db.add_all(
            [
                _event(d, "usb_connected", {"class": "hub", "name": "Generic USB Hub"}, "t:h1"),
                _event(d, "usb_at_boot", {"class": "other", "name": "USB Composite Device"}, "t:h2"),
                _event(d, "usb_connected", {"class": "mouse", "name": "Dell mouse"}, "t:h3"),
            ]
        )
        db.commit()
        al.sync_device_events(db, utcnow())
        db.commit()
        assert [a.rule for a in db.scalars(select(Alert))] == ["usb.peripheral"]
        # Open alerts of hubs (also from an older agent without a class) close by themselves at the next evaluation,
        # with the reason; a PC whose name contains "hub" does not close a real device's alert.
        old = al.raise_alert(
            db,
            rule="usb.peripheral",
            key="usb:old-hub",
            severity="info",
            title="USB device plugged in: Intel USB Hub on SERVER",
            detail={"class": "hub", "name": "Intel USB Hub"},
        )
        old2 = al.raise_alert(
            db,
            rule="usb.peripheral",
            key="usb:old-hub2",
            severity="info",
            title="USB device plugged in: Generic USB Hub on SERVER",
            detail={"name": "Generic USB Hub"},  # no class
        )
        keep = al.raise_alert(
            db,
            rule="usb.peripheral",
            key="usb:keep",
            severity="info",
            title="USB device plugged in: Dell mouse on HUB-PC",
            detail={"class": "mouse", "name": "Dell mouse"},
        )
        db.commit()
        assert old is not None and old2 is not None and keep is not None
        assert al.close_usb_hub_alerts(db, utcnow()) == 2
        db.commit()
        assert db.get(Alert, old.id).resolve_reason == HUB_CLEANUP_REASON
        assert db.get(Alert, old2.id).status == "resolved"
        assert db.get(Alert, keep.id).status == "open"
        assert al.close_usb_hub_alerts(db, utcnow()) == 0  # nothing left to close


def test_usb_repeats_group_by_day(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db, events=True)
        d = _pc(db)
        al._set_mark(db, al.WATERMARK_EVENTS, db.scalar(select(func.max(DeviceEvent.id))) or 0)
        for i in range(3):
            db.add(_event(d, "usb_connected", {"class": "storage", "name": "Pen", "serial": "SAME"}, f"t:r{i}"))
        db.commit()
        al.sync_device_events(db, utcnow())
        db.commit()
        rows = db.scalars(select(Alert)).all()
        assert len(rows) == 1 and rows[0].count == 3


def test_status_alerts_open_and_close(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        servers = db.scalars(select(Device).where(Device.state == "approved", Device.type == "server")).all()
        d = servers[0] if servers else _pc(db)
        d.type = "server"
        d.last_online_state = "offline"
        db.commit()
        al.sync_status(db, utcnow())
        db.commit()
        a = db.scalars(select(Alert).where(Alert.key == f"offline:{d.id}", Alert.status == "open")).one()
        assert a.rule == "server.offline" and a.severity == "critical"
        # Still offline: no extra count bump.
        al.sync_status(db, utcnow())
        db.commit()
        assert db.get(Alert, a.id).count == 1
        d.last_online_state = "online"
        db.commit()
        al.sync_status(db, utcnow())
        db.commit()
        assert db.get(Alert, a.id).status == "resolved"


def test_antivirus_alert(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        d = _pc(db)
        d.security = {"antivirus": {"enabled": False, "up_to_date": True, "name": "Defender"}}
        d.discovered_by = "agent"
        db.commit()
        al.sync_status(db, utcnow())
        db.commit()
        a = db.scalars(select(Alert).where(Alert.key == f"antivirus:{d.id}")).one()
        assert a.rule == "pc.antivirus_off" and a.status == "open"
        d.security = {"antivirus": {"enabled": True, "up_to_date": True}}
        db.commit()
        al.sync_status(db, utcnow())
        db.commit()
        assert db.get(Alert, a.id).status == "resolved"


def _seed(c: TestClient, n: int = 3) -> list[int]:
    with _db(c) as db:
        _clear(db)
        d = _pc(db)
        ids = []
        for i, sev in enumerate(["critical", "warning", "info"][:n]):
            a = al.raise_alert(
                db, rule="pc.bsod", key=f"s{i}", severity=sev, title=f"Alert {i}", device_id=d.id, room_id=d.room_id
            )
            assert a is not None
            ids.append(a.id)
        db.commit()
        return ids


def test_router_list_summary_and_actions(admin: TestClient) -> None:
    ids = _seed(admin)
    r = admin.get("/api/alerts").json()
    assert r["total"] == 3 and [i["severity"] for i in r["items"]] == ["critical", "warning", "info"]
    assert r["items"][0]["device_name"]
    s = admin.get("/api/alerts/summary").json()
    assert (s["critical"], s["warning"], s["info"], s["badge"]) == (1, 1, 1, 2)
    assert admin.get("/api/alerts?severity=warning").json()["total"] == 1
    assert admin.get("/api/alerts?q=alert 2").json()["total"] == 1

    r = admin.post(f"/api/alerts/{ids[0]}/ack", json={"note": "looking"}).json()
    assert r["status"] == "acked" and r["acked_by"] and r["ack_note"] == "looking"
    assert admin.get("/api/alerts?status=acked").json()["total"] == 1
    assert admin.post(f"/api/alerts/{ids[1]}/mute", json={"hours": 1}).json()["muted_until"]
    assert admin.get("/api/alerts/summary").json()["badge"] == 0  # one acked, one muted
    r = admin.post(f"/api/alerts/{ids[0]}/resolve", json={"note": "done"}).json()
    assert r["status"] == "resolved" and r["resolve_reason"] == "done"
    assert admin.get("/api/alerts/summary").json()["resolved_today"] == 1
    b = admin.post("/api/alerts/bulk", json={"ids": ids, "action": "ack"}).json()
    assert b["changed"] == 2  # the resolved one stays resolved
    assert admin.get(f"/api/alerts/{ids[2]}").json()["status"] == "acked"
    assert admin.get("/api/alerts/999999").status_code == 404
    actions = (
        {a["action"] for a in admin.get("/api/audit").json()["items"]}
        if admin.get("/api/audit").status_code == 200
        else set()
    )
    assert not actions or {"alerts.ack", "alerts.resolve"} <= actions


def test_router_rules_super_admin_only(admin: TestClient) -> None:
    rules = admin.get("/api/alerts/rules").json()
    assert {"usb.storage", "placement.moved", "line.down"} <= {r["id"] for r in rules}
    r = admin.put("/api/alerts/rules", json={"rules": {"pc.bsod": {"enabled": False, "severity": "info"}}})
    assert r.status_code == 200
    got = {x["id"]: x for x in r.json()}["pc.bsod"]
    assert got["enabled"] is False and got["severity"] == "info"
    assert admin.put("/api/alerts/rules", json={"rules": {"nope": {"enabled": True}}}).status_code == 422


def test_router_rights(admin: TestClient) -> None:
    ids = _seed(admin, 1)
    nobody = staff_client(admin, "noalerts", ["devices.view"], {"all": True})
    assert nobody.get("/api/alerts").status_code == 403
    viewer = staff_client(admin, "viewer", ["alerts.view"], {"all": True})
    assert viewer.get("/api/alerts").status_code == 200
    assert viewer.get("/api/alerts/summary").status_code == 200
    assert viewer.post(f"/api/alerts/{ids[0]}/ack", json={}).status_code == 403
    assert viewer.put("/api/alerts/rules", json={"rules": {}}).status_code == 403
    manager = staff_client(admin, "manager", ["alerts.view", "alerts.manage"], {"all": True})
    assert manager.post(f"/api/alerts/{ids[0]}/ack", json={}).status_code == 200
    assert manager.put("/api/alerts/rules", json={"rules": {}}).status_code == 403  # super admin only
    # A scoped user with no branch sees nothing.
    scoped = staff_client(admin, "scoped", ["alerts.view"], {"all": False, "branch_ids": [], "room_ids": []})
    assert scoped.get("/api/alerts").json()["total"] == 0
    assert scoped.get(f"/api/alerts/{ids[0]}").status_code == 404


def test_old_alert_last_at_updates(admin: TestClient) -> None:
    with _db(admin) as db:
        _clear(db)
        t0 = utcnow() - timedelta(hours=2)
        a = al.raise_alert(db, rule="pc.bsod", key="t", severity="info", title="x", at=t0)
        al.raise_alert(db, rule="pc.bsod", key="t", severity="info", title="x")
        assert a is not None and a.first_at == t0 and a.last_at > t0
