"""Phase 3 "agent silent after a drift" (app/restrictions.py check_silent, run by the orbit.policy loop): one critical
restriction_drift event per silence, the "silent" state on Control → Restrictions, the device page and the Security
page; and the restriction part of the compliance report page (GET /reports/compliance `restrictions`, report_rows)."""

from __future__ import annotations

import io
import json
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import delete, select

from app import restrictions as rx
from app.models import (
    Device,
    Event,
    RestrictionBlocked,
    RestrictionDeviceStatus,
    RestrictionState,
    RestrictionStateChange,
)
from app.timeutil import utcnow


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def _fresh(c: TestClient, hostname: str, zabbix_host_id: str | None = None) -> int:
    """The device without any restriction data or events (the demo seeds some)."""
    with _db(c) as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None and rx.applies_to(d), hostname
        d.zabbix_host_id = zabbix_host_id
        for model in (RestrictionState, RestrictionDeviceStatus, RestrictionStateChange, RestrictionBlocked, Event):
            db.execute(delete(model).where(model.device_id == d.id))
        db.commit()
        return int(d.id)


class FakeZabbix:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []

    def item_get(self, **params: Any) -> list[dict[str, Any]]:
        keys = set(params["filter"]["key_"])
        return [i for i in self.items if i["key_"] in keys and i["hostid"] in params["hostids"]]

    def history_get(self, itemids: list[str], value_type: int, time_from: int, time_till: int) -> list[dict[str, Any]]:
        return [r for r in self.history if r["itemid"] in itemids and time_from <= int(r["clock"]) <= time_till]


def _report(state: str, actual: str) -> dict[str, Any]:
    usb = {"mode": "enforce", "required": "read_only", "actual": actual, "state": state, "detail": None}
    return {
        "v": 1,
        "agent": "0.3.0",
        "edition": "Professional",
        "policy_version": "3f1c0a9e7b2d4c11",
        "paused": False,
        "settings": {"usb_storage": usb},
        "usb_devices": [],
        "blocked": [],
        "errors": [],
    }


OK = _report("ok", "read_only")
DRIFT = _report("drift", "allowed")


def test_silent_after_a_drift_while_the_agent_runs(admin: TestClient) -> None:
    device_id = _fresh(admin, "HO-R2-PC11", "10901")
    z = FakeZabbix()
    z.items = [{"itemid": "6001", "hostid": "10901", "key_": "orbit.policy", "lastclock": 0, "lastvalue": ""}]
    state = rx.LoopState()
    base = utcnow() - timedelta(minutes=55)

    def run(minute: int, report: dict[str, Any] | None = None) -> rx.RunResult:
        at = base + timedelta(minutes=minute)
        with _db(admin) as db:
            d = db.get(Device, device_id)
            d.last_online_state, d.last_seen_at = "online", at  # its Zabbix agent keeps sending
            db.commit()
        if report is not None:
            z.items[0]["lastclock"] = int(at.timestamp())
            z.items[0]["lastvalue"] = json.dumps(report)
            z.history.append({"itemid": "6001", "clock": str(int(at.timestamp())), "value": json.dumps(report)})
        with _db(admin) as db:
            return rx.run_zabbix_policy(db, z, state, at + timedelta(seconds=20))

    def silent_events() -> list[Event]:
        with _db(admin) as db:
            q = select(Event).where(Event.device_id == device_id, Event.kind == "restriction_drift").order_by(Event.id)
            return [e for e in db.scalars(q) if "silent" in e.title]

    def item() -> dict[str, Any]:
        items = admin.get("/api/restrictions/compliance").json()["items"]
        return next(i for i in items if i["device_id"] == device_id)

    run(0, OK)
    run(5, DRIFT)
    for minute in range(10, 35, 5):
        run(minute)  # 25 minutes without a report at most: not yet
    assert silent_events() == [] and item()["state"] == "drift"
    run(35)  # 30 minutes since the last report (minute 5), the agent running all the time
    events = silent_events()
    assert len(events) == 1 and events[0].severity == "critical"
    assert "the Orbit agent runs, but no restriction report since" in events[0].title
    assert "USB storage was changed on it" in events[0].title
    for minute in (40, 45, 50):
        run(minute)
    assert len(silent_events()) == 1  # one event per silence, no repeats

    it = item()
    assert it["state"] == "silent" and it["silent_since"]
    only = admin.get("/api/restrictions/compliance", params={"state": "silent"}).json()
    assert device_id in {i["device_id"] for i in only["items"]} and only["totals"]["silent"] >= 1
    detail = admin.get(f"/api/restrictions/devices/{device_id}").json()
    assert detail["state"] == "silent" and detail["silent_since"]
    assert "is running" in detail["silent_detail"] and "Orbit Policy task" in detail["silent_detail"]
    sec = admin.get("/api/security").json()
    issue = next(i for i in sec["issues"] if i["device_id"] == device_id and i["severity"] == "critical")
    assert issue["kind"] == "restriction_drift" and issue["title"] == "Stopped reporting restrictions after a drift"
    assert sec["restrictions"]["silent"] >= 1

    # It reports again: the silence is over.
    run(55, OK)
    with _db(admin) as db:
        st = db.scalar(select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.device_id == device_id))
        assert st.silent_at is None
    it = item()
    assert it["state"] == "compliant" and it["silent_since"] is None
    assert admin.get(f"/api/restrictions/devices/{device_id}").json()["silent_detail"] is None


def test_silent_rules(admin: TestClient) -> None:
    """Soon after a drift and then switched off: silent. Switched off long after the drift (a normal shutdown), a
    "would be blocked" item, a pendrive blocked just before a normal shutdown, a PC back online only minutes ago, a
    drift older than 24 hours: not silent. Silence Orbit did not watch itself (just restarted) never counts. One event
    per device."""
    now = utcnow()
    last = now - timedelta(minutes=40)
    names = ("HO-R2-PC12", "HO-R2-PC13", "HO-R2-PC14", "HO-R2-PC15", "HO-R2-PC16", "HO-R2-PC17")
    ids = {h: _fresh(admin, h) for h in names}
    running = {"HO-R2-PC14", "HO-R2-PC15", "HO-R2-PC16"}
    with _db(admin) as db:
        for device_id in ids.values():
            db.add(
                RestrictionDeviceStatus(
                    device_id=device_id,
                    agent_version="0.3.0",
                    policy_version="",
                    usb_devices=[],
                    errors=[],
                    checked_at=last,
                    updated_at=last,
                )
            )

        def drift(hostname: str, before: timedelta) -> None:
            db.add(
                RestrictionStateChange(
                    device_id=ids[hostname],
                    setting="downloads",
                    at=last - before,
                    from_state="ok",
                    to_state="drift",
                    required="block_programs",
                    actual="allowed",
                )
            )

        def blocked(hostname: str, before: timedelta, would: bool) -> None:
            at = last - before
            db.add(
                RestrictionBlocked(
                    device_id=ids[hostname],
                    at=at,
                    setting="usb_storage",
                    what="SanDisk Cruzer 32 GB",
                    would=would,
                    key=rx.blocked_key(at, "usb_storage", hostname),
                    created_at=at,
                )
            )

        drift("HO-R2-PC12", timedelta(minutes=20))  # then switched off: silent soon after a drift
        drift("HO-R2-PC13", timedelta(hours=3))  # switched off long after it: a normal shutdown
        blocked("HO-R2-PC13", timedelta(minutes=10), would=True)  # report mode: nothing was really blocked
        drift("HO-R2-PC14", timedelta(hours=5))  # agent running, but back online only 10 minutes ago
        blocked("HO-R2-PC15", timedelta(hours=5), would=False)  # agent running for hours: silent
        drift("HO-R2-PC16", timedelta(hours=30))  # older than 24 hours before its last report
        blocked("HO-R2-PC17", timedelta(minutes=20), would=False)  # a pendrive blocked at 17:40, shut down at 18:00
        for hostname, device_id in ids.items():
            d = db.get(Device, device_id)
            on = hostname in running
            d.last_online_state = "online" if on else "offline"
            d.last_seen_at = now - timedelta(minutes=1) if on else last + timedelta(minutes=2)
        db.add(
            Event(
                at=now - timedelta(minutes=10),
                severity="info",
                kind="device_online",
                title="HO-R2-PC14 is back online",
                device_id=ids["HO-R2-PC14"],
            )
        )
        db.commit()
        devices = list(db.scalars(select(Device).where(Device.id.in_(list(ids.values())))))
        assert rx.check_silent(db, devices, now, now - timedelta(minutes=5)) == 0  # Orbit watched only 5 minutes
        assert rx.check_silent(db, devices, now, now - timedelta(hours=3)) == 2
        db.commit()
        assert rx.check_silent(db, devices, now + timedelta(minutes=5), now - timedelta(hours=3)) == 0
        db.commit()
        flagged = set(
            db.scalars(
                select(Device.hostname)
                .join(RestrictionDeviceStatus, RestrictionDeviceStatus.device_id == Device.id)
                .where(RestrictionDeviceStatus.silent_at.is_not(None), Device.id.in_(list(ids.values())))
            )
        )
        titles = {
            e.device_id: e.title
            for e in db.scalars(
                select(Event).where(Event.kind == "restriction_drift", Event.device_id.in_(list(ids.values())))
            )
        }
    assert flagged == {"HO-R2-PC12", "HO-R2-PC15"}
    assert set(titles) == {ids["HO-R2-PC12"], ids["HO-R2-PC15"]}
    assert "the PC went silent at" in titles[ids["HO-R2-PC12"]]
    assert "Downloads was changed on it" in titles[ids["HO-R2-PC12"]]
    assert "the Orbit agent runs" in titles[ids["HO-R2-PC15"]]
    assert "SanDisk Cruzer 32 GB was blocked" in titles[ids["HO-R2-PC15"]]
    detail = admin.get(f"/api/restrictions/devices/{ids['HO-R2-PC12']}").json()
    assert detail["state"] == "silent" and "stopped reporting" in detail["silent_detail"]


def test_compliance_report_page_has_the_restrictions(admin: TestClient) -> None:
    body = admin.get("/api/reports/compliance").json()
    part = body["restrictions"]
    assert part["drift_days"] == 30 and part["unlock_days"] == 365
    s, devices = part["summary"], part["devices"]
    totals = admin.get("/api/restrictions/compliance").json()["totals"]
    assert {k: s[k] for k in totals} == totals  # the same counts as Control → Restrictions
    assert s["devices"] == len(devices) and s["compliant"] > 0 and s["not_reported"] >= 1
    assert s["silent"] == 1 and s["unlocks"] >= 2 and s["active_unlocks"] >= 1 and s["drift_changes"] >= 2
    assert s["not_applicable"] == 0  # no Linux device in the demo
    by = {d["hostname"]: d for d in devices}
    assert by["HO-R2-PC04"]["active_unlocks"][0]["setting_label"] == "USB storage"
    silent = next(d for d in devices if d["state"] == "silent")  # the demo's PC that went silent after a drift
    assert silent["silent_since"] and silent["drift_count"] >= 1 and silent["drifting"] == ["Downloads"]
    drifting = next(d for d in devices if d["state"] == "drift")
    assert drifting["drift_count"] >= 1 and drifting["drifting"] and drifting["checked_at"]
    assert all(d["checked_at"] is None for d in devices if d["state"] == "not_reported")

    wb = load_workbook(io.BytesIO(admin.get("/api/reports/compliance.xlsx").content))
    summary = {row[0].value: row[1].value for row in wb["Summary"].iter_rows(min_row=3) if row[0].value}
    assert summary["Restrictions: silent after a drift (stopped reporting)"] == 1
    assert summary["Restrictions unlocked now"] >= 1 and summary["Restriction unlocks in the last 365 days"] >= 2
    assert summary["Restriction drifts in the last 30 days"] == s["drift_changes"]
    rows = [[c.value for c in row] for row in wb["Restrictions"].iter_rows(min_row=2)]
    assert any(r[0] == silent["hostname"] and r[3] == "Silent after a drift (no restriction report)" for r in rows)
