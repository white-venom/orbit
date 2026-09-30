"""Agent watchdog (the 34-hour silence of 27-28 Sep): the update-check answer carries zabbix_stale=true when a
device's last Zabbix data is older than 20 minutes while its updater can reach Orbit."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import agent_updates as au
from app.models import Device
from app.timeutil import utcnow

HEADERS = {"Authorization": "Orbit-Agent " + "a" * 64}


def _agent_device(client: TestClient) -> Device:
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalars(
            select(Device).where(Device.state == "approved", Device.discovered_by == "agent", Device.device_key != "")
        ).first()
        assert d is not None
        db.expunge(d)
        return d


def _check(client: TestClient, key: str) -> dict:
    r = client.get("/api/agent/update-check", params={"device_key": key, "version": "0.2.2"}, headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def test_stale_flag_helper() -> None:
    now = utcnow()
    fresh = Device(last_seen_at=now - timedelta(minutes=5))
    stale = Device(last_seen_at=now - timedelta(minutes=25))
    never = Device(last_seen_at=None)
    assert au.zabbix_stale(fresh, now) is False
    assert au.zabbix_stale(stale, now) is True
    assert au.zabbix_stale(never, now) is False  # a fresh install is left alone


def test_update_check_reports_zabbix_stale(client: TestClient) -> None:
    d = _agent_device(client)
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(Device, d.id)
        assert row is not None
        row.last_seen_at = utcnow() - timedelta(minutes=5)
        db.commit()
    assert _check(client, d.device_key)["zabbix_stale"] is False

    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(Device, d.id)
        assert row is not None
        row.last_seen_at = utcnow() - timedelta(minutes=40)
        db.commit()
    assert _check(client, d.device_key)["zabbix_stale"] is True
