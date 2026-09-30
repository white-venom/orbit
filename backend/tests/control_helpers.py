"""Helpers for the Phase 2 job / script / software tests: link demo devices to a fake MeshCentral, run the job
runner once, read audit rows."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.mesh import FakeMesh, MeshNodeInfo
from app.mesh.sync import sync_nodes
from app.models import AuditLog, ControlJob, Device


def dev_id(c: TestClient, hostname: str) -> int:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        found = db.scalar(select(Device.id).where(Device.hostname == hostname, Device.state != "retired"))
        assert found is not None, hostname
        return int(found)


def step_up(c: TestClient, password: str) -> None:
    r = c.post("/api/auth/step-up", json={"password": password})
    assert r.status_code == 200, r.text


def link_devices(
    c: TestClient, hostnames: list[str], offline: set[str] | None = None, mesh: FakeMesh | None = None
) -> FakeMesh:
    """Gives these devices a MeshCentral node in a fresh fake MeshCentral (online unless listed in `offline`)."""
    app = c.app
    mesh = mesh or FakeMesh()
    app.state.mesh = mesh  # type: ignore[attr-defined]
    app.state.jobs.mesh = mesh  # type: ignore[attr-defined]
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        for h in hostnames:
            d = db.scalar(select(Device).where(Device.hostname == h, Device.state != "retired"))
            assert d is not None, h
            d.mesh_node_id = f"node//test-{d.id}"
            mesh.nodes[d.mesh_node_id] = MeshNodeInfo(
                node_id=d.mesh_node_id, name=h, online=h not in (offline or set())
            )
        db.commit()
        sync_nodes(db, mesh)
    return mesh


def node_of(c: TestClient, hostname: str) -> str:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        node = db.scalar(select(Device.mesh_node_id).where(Device.hostname == hostname, Device.state != "retired"))
        assert node, hostname
        return str(node)


def run_jobs(c: TestClient) -> int:
    return int(c.app.state.jobs.run_due(wait_for_results=True))  # type: ignore[attr-defined]


def audit_rows(c: TestClient, action: str) -> list[dict[str, Any]]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
        return [
            {"username": r.username, "target_type": r.target_type, "target_id": r.target_id, **r.detail} for r in rows
        ]


def job_count(c: TestClient) -> int:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return len(db.scalars(select(ControlJob.id)).all())
