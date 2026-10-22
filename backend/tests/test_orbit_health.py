"""Orbit health (request 117): "Online, monitoring agent missing" when Zabbix is silent but MeshCentral is connected,
the PC Helper updater silent for an hour while online, an update failed / refused / rolled back / stuck, and the
Overview card's counts (/alerts/health) with the Alerts tab's group filter."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from test_alerts import _clear, _db

from app import orbit_health as oh
from app.models import AgentUpdateStatus, Alert, AppSetting, Device, Event, MeshNode
from app.providers.base import DeviceLive
from app.timeutil import utcnow


class _Zabbix:
    """A provider whose Zabbix answer is fixed per device id."""

    def __init__(self, states: dict[int, str]) -> None:
        self.states = states

    def device_live(self, devices: list[Device]) -> dict[int, DeviceLive]:
        return {d.id: DeviceLive(online=self.states.get(d.id, "unknown"), cpu_pct=12.0) for d in devices}


@pytest.fixture()
def pc(admin: TestClient) -> Iterator[tuple[Any, Device, MeshNode]]:
    """An approved agent PC with its own MeshCentral node (connected, just synced); removed afterwards."""
    db = _db(admin)
    _clear(db)
    tag = uuid.uuid4().hex[:8]
    d = Device(
        device_key=f"HEALTH-{tag}",
        serial=f"S-{tag}",
        hostname=f"HEALTH-{tag}",
        type="pc",
        state="approved",
        discovered_by="agent",
        mesh_node_id=f"node//health{tag}",
        last_online_state="online",
    )
    db.add(d)
    db.flush()
    node = MeshNode(node_id=d.mesh_node_id, name=d.hostname, online=True, updated_at=utcnow())
    db.add(node)
    db.commit()
    try:
        yield db, d, node
    finally:
        db.rollback()
        db.execute(delete(Alert).where(Alert.device_id == d.id))
        db.execute(delete(Event).where(Event.device_id == d.id))
        db.execute(delete(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        db.execute(delete(MeshNode).where(MeshNode.id == node.id))
        db.execute(delete(AppSetting).where(AppSetting.key == oh.MISSING_SINCE))
        db.execute(delete(Device).where(Device.id == d.id))
        db.commit()
        db.close()


def _open(db: Any, rule: str) -> list[Alert]:
    return list(db.scalars(select(Alert).where(Alert.rule == rule, Alert.status.in_(("open", "acked")))))


# ---- Online, monitoring agent missing --------------------------------------------------------------------------------


def test_zabbix_silent_mesh_connected_is_online_with_monitoring_missing(pc: Any) -> None:
    db, d, _ = pc
    live = oh.mesh_presence(db, [d], {d.id: DeviceLive(online="offline", cpu_pct=50.0)})
    lv = live[d.id]
    assert lv.online == "online" and lv.monitoring_missing is True
    assert lv.cpu_pct is None and lv.internet == "unknown"  # old Zabbix values are not shown as current


def test_zabbix_unreachable_or_mesh_off_changes_nothing(pc: Any) -> None:
    db, d, node = pc
    # Zabbix itself unreachable ("unknown"): never turned into "online".
    assert oh.mesh_presence(db, [d], {d.id: DeviceLive(online="unknown")})[d.id].online == "unknown"
    # MeshCentral agent not connected: stays Offline.
    node.online = False
    db.commit()
    lv = oh.mesh_presence(db, [d], {d.id: DeviceLive(online="offline")})[d.id]
    assert lv.online == "offline" and lv.monitoring_missing is False
    # The node's row is old (MeshCentral's sync stopped, or no longer lists it): not trusted.
    node.online = True
    node.updated_at = utcnow() - timedelta(hours=2)
    db.commit()
    assert oh.mesh_presence(db, [d], {d.id: DeviceLive(online="offline")})[d.id].online == "offline"


def test_monitoring_missing_alert_waits_15_minutes_then_resolves(pc: Any) -> None:
    db, d, _ = pc
    now = utcnow()
    zbx = _Zabbix({d.id: "offline"})
    oh.sync_alerts(db, [d], now, zbx)
    db.commit()
    assert _open(db, "health.monitoring_missing") == []  # a short blip never raises it
    oh.sync_alerts(db, [d], now + timedelta(minutes=16), zbx)
    db.commit()
    [a] = _open(db, "health.monitoring_missing")
    assert a.device_id == d.id and "monitoring agent missing" in a.title
    # Zabbix reports again: resolved by itself.
    oh.sync_alerts(db, [d], now + timedelta(minutes=17), _Zabbix({d.id: "online"}))
    db.commit()
    assert _open(db, "health.monitoring_missing") == []
    assert db.get(AppSetting, oh.MISSING_SINCE).value == {}


def test_without_provider_monitoring_alerts_are_kept(pc: Any) -> None:
    db, d, _ = pc
    now = utcnow()
    zbx = _Zabbix({d.id: "offline"})
    oh.sync_alerts(db, [d], now - timedelta(minutes=20), zbx)
    oh.sync_alerts(db, [d], now, zbx)
    db.commit()
    assert len(_open(db, "health.monitoring_missing")) == 1
    oh.sync_alerts(db, [d], now, None)
    db.commit()
    assert len(_open(db, "health.monitoring_missing")) == 1


# ---- PC Helper updater silent ----------------------------------------------------------------------------------------


def test_updater_silent_for_an_hour_while_online(pc: Any) -> None:
    db, d, _ = pc
    now = utcnow()
    db.add(AgentUpdateStatus(device_id=d.id, last_check_at=now - timedelta(hours=2), reported_version="0.6.0"))
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    [a] = _open(db, "health.updater_silent")
    assert a.device_id == d.id and a.detail["version"] == "0.6.0"
    # Off now: a PC that is off can't check in, so no alert.
    d.last_online_state = "offline"
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.updater_silent") == []


def test_updater_gets_an_hour_after_the_pc_comes_online(pc: Any) -> None:
    db, d, _ = pc
    now = utcnow()
    db.add(AgentUpdateStatus(device_id=d.id, last_check_at=now - timedelta(days=1)))
    db.add(Event(at=now - timedelta(minutes=10), severity="info", kind="device_online", title="x", device_id=d.id))
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.updater_silent") == []
    oh.sync_alerts(db, [d], now + timedelta(minutes=55))
    db.commit()
    assert len(_open(db, "health.updater_silent")) == 1


def test_recent_check_in_or_no_updater_raises_nothing(pc: Any) -> None:
    db, d, _ = pc
    now = utcnow()
    oh.sync_alerts(db, [d], now)  # no updater row: an older install without the updater
    db.add(AgentUpdateStatus(device_id=d.id, last_check_at=now - timedelta(minutes=20)))
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.updater_silent") == []


def test_never_checked_in_after_an_hour_online_with_remote_control(pc: Any) -> None:
    """Request 142 (PRIYANSHU-IT): online, remote control connected, no updater row at all for an hour."""
    db, d, node = pc
    now = utcnow()
    d.created_at = d.approved_at = now - timedelta(minutes=30)
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.updater_never") == []  # approved half an hour ago: not yet
    d.created_at = d.approved_at = now - timedelta(hours=3)
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    [a] = _open(db, "health.updater_never")
    assert a.device_id == d.id and "never checked in" in a.title and "Repair PC Helper" in (a.summary or "")
    # Remote control not connected: Orbit can't repair it that way, so no alert (pc.remote_link covers it).
    node.online = False
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.updater_never") == []
    node.online = True
    db.add(AgentUpdateStatus(device_id=d.id, last_check_at=now))
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.updater_never") == []  # it checked in


def test_orbit_doctor_backoff_at_the_day_step(pc: Any) -> None:
    db, d, _ = pc
    now = utcnow()
    doc = {"doctor": True, "backoff": [{"check": "hosts", "fails": 3, "detail": "no address answers"}]}
    d.hardware = {"doctor": doc}
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.doctor_backoff") == []  # 4 h step: Orbit Doctor still tries by itself
    d.hardware = {"doctor": {**doc, "backoff": [{"check": "hosts", "fails": 4, "detail": "no address answers"}]}}
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    [a] = _open(db, "health.doctor_backoff")
    assert "the hosts line" in a.title and "no address answers" in (a.summary or "")
    d.hardware = {"doctor": {"doctor": True, "backoff": []}}
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.doctor_backoff") == []


# ---- Update failed / refused / rolled back / stuck -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "error", "age", "title"),
    [
        ("failed", "Install-Orbit.ps1 failed; rolled back to 0.5.0", 0, "failed and was rolled back"),
        ("failed", "disk full", 0, "update failed on"),
        ("rejected", "signature mismatch", 0, "update refused on"),
        ("started", None, 2, "update stuck on"),
    ],
)
def test_update_failed_alerts(pc: Any, status: str, error: str | None, age: int, title: str) -> None:
    db, d, _ = pc
    now = utcnow()
    row = AgentUpdateStatus(
        device_id=d.id,
        last_check_at=now,
        status=status,
        error=error,
        target_version="0.6.0",
        reported_version="0.5.0",
        last_report_at=now - timedelta(hours=age),
    )
    db.add(row)
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    [a] = _open(db, "health.update_failed")
    assert title in a.title and a.detail["target_version"] == "0.6.0"
    # The next update works: resolved by itself.
    row.status, row.error = "updated", None
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.update_failed") == []


def test_update_just_started_is_not_stuck(pc: Any) -> None:
    db, d, _ = pc
    now = utcnow()
    db.add(AgentUpdateStatus(device_id=d.id, last_check_at=now, status="started", last_report_at=now))
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    assert _open(db, "health.update_failed") == []


# ---- API: the Overview card and the Alerts tab's group filter --------------------------------------------------------


def test_health_counts_and_group_filter(admin: TestClient, pc: Any) -> None:
    db, d, _ = pc
    now = utcnow()
    db.add(AgentUpdateStatus(device_id=d.id, last_check_at=now - timedelta(hours=3), status="failed", error="x"))
    db.commit()
    oh.sync_alerts(db, [d], now)
    db.commit()
    r = admin.get("/api/alerts/health")
    assert r.status_code == 200, r.text
    body = r.json()
    by_rule = {x["rule"]: x for x in body["rules"]}
    assert {"health.monitoring_missing", "pc.remote_link", "health.updater_silent", "health.update_failed"} <= set(
        by_rule
    )
    assert by_rule["health.updater_silent"]["count"] == 1 and by_rule["health.updater_silent"]["severity"] == "warning"
    assert by_rule["health.update_failed"]["count"] == 1
    assert by_rule["pc.remote_link"]["count"] == 0 and by_rule["pc.remote_link"]["severity"] is None
    assert body["total"] == sum(x["count"] for x in body["rules"]) == 2
    items = admin.get("/api/alerts", params={"group": "Orbit health"}).json()["items"]
    assert {a["rule"] for a in items} == {"health.updater_silent", "health.update_failed"}
    db.add(
        Alert(
            rule="pc.bsod",
            severity="warning",
            status="open",
            key=f"bsod-x:{d.id}",
            title="t",
            device_id=d.id,
            detail={},
            first_at=now,
            last_at=now,
            count=1,
        )
    )
    db.commit()
    items = admin.get("/api/alerts", params={"group": "Orbit health"}).json()["items"]
    assert "pc.bsod" not in {a["rule"] for a in items}


def test_device_list_shows_monitoring_missing(admin: TestClient, pc: Any) -> None:
    _, d, _ = pc
    body = admin.get(f"/api/devices/{d.id}").json()
    assert "monitoring_missing" in body and isinstance(body["monitoring_missing"], bool)
