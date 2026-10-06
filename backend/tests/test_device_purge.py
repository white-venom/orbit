"""POST /api/devices/{id}/purge: a retired device and everything tied to it is deleted for good; the audit log stays."""

from __future__ import annotations

from datetime import date
from typing import Any

from conftest import staff_client
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.db import Base
from app.models import AgentUpdateStatus as UpdateStatus
from app.models import (
    Alert,
    AppUsageDay,
    AuditLog,
    ControlJob,
    ControlJobTarget,
    Device,
    DeviceDataUsage,
    DeviceEvent,
    DeviceIdentityClaim,
    Enrollment,
    Event,
    Line,
    LogonEvent,
    MeshNode,
    RdpSession,
    RestrictionDeviceStatus,
    Screenshot,
    UserActivityDay,
)
from app.timeutil import utcnow


def step_up(c: TestClient) -> None:
    assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200


def mk(db: Session, name: str, state: str = "retired", **kw: Any) -> Device:
    d = Device(device_key=f"KEY-{name}", serial=f"SN-{name}", hostname=name, state=state, **kw)
    db.add(d)
    db.flush()
    return d


def fill(db: Session, d: Device, other: Device) -> dict[str, int]:
    now = utcnow()
    job_only = ControlJob(kind="power.restart", title="only A")
    job_shared = ControlJob(kind="power.restart", title="A and B")
    db.add_all([job_only, job_shared])
    db.flush()
    db.add_all(
        [
            ControlJobTarget(job_id=job_only.id, device_id=d.id),
            ControlJobTarget(job_id=job_shared.id, device_id=d.id),
            ControlJobTarget(job_id=job_shared.id, device_id=other.id),
            Screenshot(device_id=d.id, job_id=job_only.id, data=b"x"),
            Screenshot(device_id=other.id, job_id=job_only.id, data=b"y"),  # another PC's, stays but loses the job
            DeviceEvent(device_id=d.id, at=now, kind="usb_connected", title="usb", key="k1"),
            LogonEvent(device_id=d.id, at=now, event="logon", username="u"),
            RdpSession(server_id=d.id, session_id=1, username="u", logon_at=now),
            RdpSession(server_id=other.id, session_id=2, username="u", logon_at=now, client_device_id=d.id),
            DeviceDataUsage(device_id=d.id, day=date(2026, 10, 1), interface="Ethernet"),
            UserActivityDay(device_id=d.id, day=date(2026, 10, 1), username="u"),
            AppUsageDay(device_id=d.id, day=date(2026, 10, 1), username="u", app="excel"),
            Enrollment(device_key=d.device_key, device_id=d.id),
            RestrictionDeviceStatus(device_id=d.id),
            UpdateStatus(device_id=d.id),
            DeviceIdentityClaim(device_id=d.id, kind="zabbix_host", claim_key="9"),
            Event(kind="new_device", title="new", device_id=d.id),
            Event(kind="new_device", title="other's", device_id=other.id),
            Alert(rule="r", severity="info", key="k", title="t", device_id=d.id),
            Line(name="L", check_device_id=d.id),
            MeshNode(node_id="node//abc"),
        ]
    )
    d.mesh_node_id = "node//abc"
    db.commit()
    return {"only": job_only.id, "shared": job_shared.id}


def references(db: Session, device_id: int) -> int:
    """Rows anywhere that still point at the device (every device column of every table except audit_log)."""
    total = 0
    for table in Base.metadata.sorted_tables:
        if table.name in {"devices", "audit_log"}:
            continue
        for col in table.columns:
            if col.name == "device_id" or col.name.endswith("_device_id") or col.name == "server_id":
                if col.name == "server_id" and table.name != "rdp_sessions":
                    continue
                total += db.scalar(select(func.count()).select_from(table).where(col == device_id)) or 0
    return total


def test_purge_deletes_everything_and_keeps_the_audit_log(admin: TestClient) -> None:
    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        d, other = mk(db, "OLD-PC"), mk(db, "KEEP-PC", state="approved")
        jobs = fill(db, d, other)
        did, oid = d.id, other.id
        assert references(db, did) > 10

    r = admin.post(f"/api/devices/{did}/purge", json={"confirm_hostname": "OLD-PC"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin)
    r = admin.post(f"/api/devices/{did}/purge", json={"confirm_hostname": "OLD-PC"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["hostname"] == "OLD-PC" and "Zabbix" in out["zabbix_note"]
    assert out["deleted"]["devices"] == 1 and out["deleted"]["control_job_targets"] == 2
    assert out["deleted"]["control_jobs"] == 1 and out["deleted"]["screenshots"] == 1
    assert out["deleted"]["rdp_sessions"] == 1 and out["deleted"]["rdp_sessions.client_device_id (cleared)"] == 1

    with sm() as db:
        assert db.get(Device, did) is None
        assert references(db, did) == 0
        assert db.get(ControlJob, jobs["only"]) is None and db.get(ControlJob, jobs["shared"]) is not None
        shots = db.scalars(select(Screenshot)).all()
        assert len(shots) == 1 and shots[0].device_id == oid and shots[0].job_id is None
        assert (
            db.scalar(select(func.count()).select_from(RdpSession).where(RdpSession.server_id == oid)) == 1
        )  # the other server's session stays
        assert db.scalar(select(func.count()).select_from(Event).where(Event.device_id == oid)) == 1
        assert db.scalar(select(MeshNode).where(MeshNode.node_id == "node//abc")) is None
        assert db.get(Device, oid) is not None
        assert db.scalar(select(Line.check_device_id)) is None  # the line stays, its checker link is cleared
        [row] = db.scalars(select(AuditLog).where(AuditLog.action == "device.purge")).all()
        assert row.target_id == did and row.detail["hostname"] == "OLD-PC" and row.detail["serial"] == "SN-OLD-PC"
        assert row.detail["deleted"]["devices"] == 1


def test_purge_refuses(admin: TestClient) -> None:
    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        live, gone = mk(db, "LIVE-PC", state="approved"), mk(db, "GONE-PC")
        db.commit()
        live_id, gone_id = live.id, gone.id
    step_up(admin)
    r = admin.post(f"/api/devices/{live_id}/purge", json={"confirm_hostname": "LIVE-PC"})
    assert r.status_code == 409 and r.json()["code"] == "not_retired"
    r = admin.post(f"/api/devices/{gone_id}/purge", json={"confirm_hostname": "gone-pc"})
    assert r.status_code == 422 and r.json()["code"] == "hostname_mismatch"
    assert admin.post("/api/devices/99999/purge", json={"confirm_hostname": "x"}).status_code == 404
    with sm() as db:
        assert db.get(Device, live_id) is not None and db.get(Device, gone_id) is not None
        assert db.scalars(select(AuditLog).where(AuditLog.action == "device.purge")).first() is None


def test_staff_cannot_purge(admin: TestClient) -> None:
    sm = admin.app.state.sessionmaker  # type: ignore[attr-defined]
    with sm() as db:
        gone = mk(db, "GONE-PC")
        db.commit()
        gid = gone.id
    staff = staff_client(admin, "helper", ["devices.manage"], {"all": True, "branch_ids": [], "room_ids": []})
    r = staff.post(f"/api/devices/{gid}/purge", json={"confirm_hostname": "GONE-PC"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    with sm() as db:
        assert db.get(Device, gid) is not None
