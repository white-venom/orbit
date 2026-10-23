"""The Overview's "Orbit server" card (request 148): levels, the host PC's drives from its own inventory, the red-level
alert and the endpoint's guard."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import staff_client
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import orbit_server as osv
from app.models import Alert, Device


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    osv.reset_cache()
    yield
    osv.reset_cache()


def _db(c: TestClient) -> Any:
    return c.app.state.sessionmaker()  # type: ignore[attr-defined]


def test_levels() -> None:
    assert osv.level_high(50, 80, 90) == "ok"
    assert osv.level_high(85, 80, 90) == "amber"
    assert osv.level_high(95, 80, 90) == "red"
    assert osv.level_high(None, 80, 90) == "unknown"
    assert osv.level_low(40, 30, 15) == "ok"
    assert osv.level_low(29, 30, 15) == "amber"
    assert osv.level_low(10, 30, 15) == "red"
    assert osv.level_low(None, 30, 15) == "unknown"


def test_cpu_percent_is_the_change_between_two_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter([(1000, 800), (2000, 1300)])  # (total, idle): 1000 more ticks, 500 of them idle
    monkeypatch.setattr(osv, "_read_cpu_ticks", lambda: next(ticks))
    monkeypatch.setattr(osv.time, "sleep", lambda s: None)
    assert osv._cpu_percent() == 50.0  # the first read measures over a short moment (two reads)
    monkeypatch.setattr(osv, "_read_cpu_ticks", lambda: (3000, 1800))  # 1000 more, 500 idle again
    assert osv._cpu_percent() == 50.0


def test_endpoint_gives_demo_numbers_to_a_super_admin_only(admin: TestClient) -> None:
    r = admin.get("/api/overview/orbit-server")
    assert r.status_code == 200, r.text
    body = r.json()
    vm = body["vm"]
    assert vm["ram_total_gb"] == pytest.approx(5.9) and vm["ram_used_gb"] < vm["ram_total_gb"]
    assert vm["disk_total_gb"] == 96.0 and vm["disk_used_gb"] == 21.0
    assert vm["ram_level"] == "ok" and vm["disk_level"] == "ok" and body["level"] == "ok"
    assert [d["name"] for d in body["databases"]] == ["Orbit", "Zabbix"]
    assert body["host"]["drives"] and body["host"]["drives"][0]["name"] == "C:"
    staff = staff_client(admin, "cardstaff", ["devices.view", "alerts.view"], {"all": True})
    assert staff.get("/api/overview/orbit-server").status_code == 403
    assert TestClient(admin.app, base_url="http://testserver").get("/api/overview/orbit-server").status_code == 401


@pytest.fixture()
def host(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, Device]]:
    """The PC that runs Orbit: the device with the firewall source address, with its drives from PC Helper."""
    monkeypatch.setattr(admin.app.state.settings, "firewall_source_ip", "10.99.1.7")  # type: ignore[attr-defined]
    db = _db(admin)
    tag = uuid.uuid4().hex[:8]
    d = Device(
        device_key=f"HOST-{tag}",
        serial=f"S-{tag}",
        hostname=f"HOST-{tag}",
        type="shared_pc",
        state="approved",
        discovered_by="agent",
        primary_ip="10.99.1.7",
        ips=[{"interface": "Ethernet", "ip": "10.99.1.7", "prefix": 24}],
        hardware={
            "disks": [
                {"name": "C:\\", "size_gb": 244.0, "free_gb": 182.0},
                {"name": "E:", "size_gb": 222.0, "free_gb": 141.0},
            ]
        },
    )
    db.add(d)
    db.commit()
    try:
        yield db, d
    finally:
        db.rollback()
        db.execute(delete(Alert).where(Alert.rule == osv.RULE))
        db.execute(delete(Device).where(Device.id == d.id))
        db.commit()
        db.close()


def test_host_drives_come_from_the_host_pcs_inventory(admin: TestClient, host: Any) -> None:
    db, d = host
    data = osv.snapshot(db, admin.app.state.settings, fresh=True)  # type: ignore[attr-defined]
    assert data["host"]["device_id"] == d.id and data["host"]["hostname"] == d.hostname
    assert data["host"]["drives"] == [
        {"name": "C:", "free_gb": 182.0, "total_gb": 244.0, "level": "ok"},
        {"name": "E:", "free_gb": 141.0, "total_gb": 222.0, "level": "ok"},
    ]
    d.hardware = {"disks": [{"name": "C:", "size_gb": 244.0, "free_gb": 25.0}, {"name": "E:", "size_gb": 222.0, "free_gb": 9.0}]}
    db.commit()
    data = osv.snapshot(db, admin.app.state.settings, fresh=True)  # type: ignore[attr-defined]
    assert [x["level"] for x in data["host"]["drives"]] == ["amber", "red"] and data["level"] == "red"


def test_a_red_level_raises_one_critical_alert_and_closes_it_when_recovered(admin: TestClient, host: Any) -> None:
    db, d = host
    s = admin.app.state.settings  # type: ignore[attr-defined]
    d.hardware = {"disks": [{"name": "E:", "size_gb": 222.0, "free_gb": 9.0}]}
    db.commit()
    osv.reset_cache()
    osv.sync_alerts(db, s)
    db.commit()
    [a] = db.scalars(select(Alert).where(Alert.rule == osv.RULE, Alert.status.in_(("open", "acked")))).all()
    assert a.severity == "critical" and a.key == "orbit_server:drive_e" and "E:" in (a.summary or "")
    health = admin.get("/api/alerts/health").json()
    assert {x["rule"]: x["count"] for x in health["rules"]}[osv.RULE] == 1
    # Still red: no second alert.
    osv.reset_cache()
    osv.sync_alerts(db, s)
    db.commit()
    assert len(db.scalars(select(Alert).where(Alert.rule == osv.RULE, Alert.status == "open")).all()) == 1
    # Space freed: the alert closes by itself.
    d.hardware = {"disks": [{"name": "E:", "size_gb": 222.0, "free_gb": 100.0}]}
    db.commit()
    osv.reset_cache()
    osv.sync_alerts(db, s)
    db.commit()
    assert db.scalars(select(Alert).where(Alert.rule == osv.RULE, Alert.status.in_(("open", "acked")))).all() == []


def test_database_sizes_are_skipped_without_postgres(admin: TestClient) -> None:
    assert osv._databases(_db(admin)) == []  # the tests run on SQLite

