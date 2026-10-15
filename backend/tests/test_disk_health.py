"""Disk health (req 28): the state/reasons rules, the per-device endpoint, the fleet view and the "needs agent
0.2.3" case for older agents."""

from __future__ import annotations

from conftest import branch_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import disk_health as dh
from app.models import Device


def test_state_rules() -> None:
    assert dh.disk_state({"health": "healthy"})[0] == "ok"
    assert dh.disk_state({"health": "unhealthy"})[0] == "critical"
    crit, reasons = dh.disk_state({"health": "healthy", "predict_failure": True})
    assert crit == "critical" and any("predicts a failure" in r for r in reasons)
    assert dh.disk_state({"health": "warning"})[0] == "warning"
    assert dh.disk_state({"health": "healthy", "wear_pct": 92})[0] == "critical"
    assert dh.disk_state({"health": "healthy", "wear_pct": 82})[0] == "warning"
    assert dh.disk_state({"health": "healthy", "temperature_c": 71})[0] == "critical"
    assert dh.disk_state({"health": "healthy", "temperature_c": 63})[0] == "warning"
    assert dh.disk_state({"health": "healthy", "read_errors": 3})[0] == "warning"
    # No health reported at all (older agent): unknown, not "ok".
    assert dh.disk_state({})[0] == "unknown"


def test_has_disk_health_and_device_state() -> None:
    old = {"physical_disks": [{"model": "X", "size_gb": 500, "media": "ssd"}]}  # agent 0.2.2, no health field
    assert dh.has_disk_health(old) is False and dh.device_state(old) == "unknown"
    new = {"physical_disks": [{"health": "healthy"}, {"health": "warning"}]}
    assert dh.has_disk_health(new) is True and dh.device_state(new) == "warning"  # worst wins


_PC = select(Device).where(Device.state == "approved", Device.type == "pc").order_by(Device.id)


def _one_device(admin: TestClient) -> int:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalars(_PC).first()
        assert d is not None
        return int(d.id)


def _set_hardware(admin: TestClient, device_id: int, physical_disks: list[dict[str, object]]) -> None:
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, device_id)
        assert d is not None
        hw = dict(d.hardware or {})
        hw["physical_disks"] = physical_disks
        d.hardware = hw
        db.commit()


def test_device_endpoint(admin: TestClient) -> None:
    dev = _one_device(admin)
    _set_hardware(admin, dev, [{"model": "Samsung", "size_gb": 500, "media": "ssd", "health": "unhealthy"}])
    r = admin.get(f"/api/devices/{dev}/disk-health").json()
    assert r["state"] == "critical" and r["has_data"] is True and r["needs_agent"] is False
    assert r["disks"][0]["state"] == "critical" and r["disks"][0]["reasons"]

    # Older agent: no health field -> needs agent 0.2.3.
    _set_hardware(admin, dev, [{"model": "Samsung", "size_gb": 500, "media": "ssd"}])
    r = admin.get(f"/api/devices/{dev}/disk-health").json()
    assert r["needs_agent"] is True and r["state"] == "unknown"


def test_fleet_endpoint_lists_only_attention(admin: TestClient) -> None:
    # The demo seed marks a couple of PCs with a failing/worn disk.
    r = admin.get("/api/disk-health").json()
    assert r["totals"]["critical"] >= 1 and r["totals"]["warning"] >= 1
    for item in r["items"]:
        assert item["state"] in ("critical", "warning")
    # Sorted with critical first.
    states = [i["state"] for i in r["items"]]
    assert states == sorted(states, key=lambda s: 0 if s == "critical" else 1)


def test_fleet_row_carries_the_pc_user(admin: TestClient) -> None:
    """Request 103: each listed PC shows the person set in its details."""
    first = admin.get("/api/disk-health").json()['items'][0]
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, first['device_id'])
        assert d is not None
        d.assigned_user = 'Zubinaa'
        db.commit()
    rows = {i['device_id']: i for i in admin.get('/api/disk-health').json()['items']}
    assert rows[first['device_id']]['user_name'] == 'Zubinaa'


def test_fleet_endpoint_is_scope_filtered(admin: TestClient) -> None:
    br1 = branch_id(admin, "BR1")
    staff = staff_client(admin, "diskstaff", ["devices.view"], {"all": False, "branch_ids": [br1]})
    scoped = staff.get("/api/disk-health").json()
    everyone = admin.get("/api/disk-health").json()
    assert scoped["totals"]["devices"] <= everyone["totals"]["devices"]
