"""Request 142: old MeshCentral nodes replaced by a newer node of the same device more than 7 days ago are removed from
MeshCentral (app/mesh_cleanup.py): planned first (dry run), removed a day later, never a node linked to any device."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session
from test_identity_conflict import db  # noqa: F401 (fixture)

from app import mesh_cleanup as mc
from app.mesh import FakeMesh
from app.models import AuditLog, Device, MeshNode
from app.timeutil import utcnow

OLD, NEW = "node//old", "node//new"


def _world(s: Session, *, relinked_days: int = 10) -> Device:
    now = utcnow()
    d = Device(device_key="K9", serial="K9", hostname="WIN-OLDNODE", type="pc", state="approved", mesh_node_id=NEW)
    s.add(d)
    s.flush()
    s.add_all(
        [
            MeshNode(node_id=OLD, name="x", online=False, last_connect_at=now - timedelta(days=12), updated_at=now),
            MeshNode(node_id=NEW, name="x", online=True, last_connect_at=now, updated_at=now),
            AuditLog(
                at=now - timedelta(days=relinked_days),
                username="Orbit (automatic)",
                action="device.mesh_relink",
                target_type="device",
                target_id=d.id,
                detail={"from_mesh_node_id": OLD, "to_mesh_node_id": NEW},
            ),
        ]
    )
    s.commit()
    return d


def _actions(s: Session) -> list[str]:
    return [a.action for a in s.scalars(select(AuditLog).where(AuditLog.action.like("mesh.old_node%")))]


def test_planned_first_then_removed_a_day_later(db: Session) -> None:  # noqa: F811
    _world(db)
    mesh = FakeMesh()
    t0 = utcnow()
    assert mc.run_once(db, mesh, t0) == (1, 0)  # dry run: only planned
    assert mesh.calls_of("remove_node") == [] and _actions(db) == ["mesh.old_node_planned"]
    assert mc.run_once(db, mesh, t0 + timedelta(minutes=30)) == (0, 0)  # once an hour
    for n in db.scalars(select(MeshNode)):
        n.updated_at = t0 + timedelta(hours=25)  # MeshCentral's list read again
    db.commit()
    assert mc.run_once(db, mesh, t0 + timedelta(hours=25)) == (0, 1)
    assert [c.node_ids for c in mesh.calls_of("remove_node")] == [[OLD]]
    assert db.scalar(select(MeshNode).where(MeshNode.node_id == OLD)) is None
    assert _actions(db)[-1] == "mesh.old_node_removed"


def test_never_a_linked_recent_or_reconnected_node(db: Session) -> None:  # noqa: F811
    d = _world(db, relinked_days=3)  # re-linked 3 days ago: too recent
    assert mc.candidates(db, utcnow()) == {}
    row = db.scalar(select(AuditLog).where(AuditLog.action == "device.mesh_relink"))
    assert row is not None
    row.at = utcnow() - timedelta(days=10)
    db.commit()
    assert set(mc.candidates(db, utcnow())) == {OLD}
    other = Device(device_key="K10", serial="K10", hostname="RETIRED", type="pc", state="retired", mesh_node_id=OLD)
    db.add(other)
    db.commit()
    assert mc.candidates(db, utcnow()) == {}  # linked to a device (even a retired one): never
    db.delete(other)
    old = db.scalar(select(MeshNode).where(MeshNode.node_id == OLD))
    assert old is not None
    old.last_connect_at = utcnow() - timedelta(days=1)  # it connected after the re-link
    db.commit()
    assert mc.candidates(db, utcnow()) == {}
    old.last_connect_at, old.online = utcnow() - timedelta(days=12), True  # online now
    db.commit()
    assert mc.candidates(db, utcnow()) == {}
    assert d.mesh_node_id == NEW
