"""Remote-control link (T7): what the updater vouches for, and one MeshCentral node per device

Revision ID: 0028
Revises: 0026
Create Date: 2026-10-13 18:00:00

- agent_update_status.caps / mesh_node_id / mesh_node_at: what the PC's updater declared at its last check-in (e.g.
  "mesh_repair") and the MeshCentral node id it read from the PC's registry then. Only this identity-bound id may
  re-link remote control by itself (app/device_identity.py auto_relink). Existing rows start empty.
- A unique index on devices.mesh_node_id (where it is set), so two threads can never link one node to two devices.
  Duplicates already in the table are cleared first: the device with the newest agent report keeps the node (a device
  that is not retired before a retired one); the others lose it, and each one is logged.
Downgrade drops the index and the columns (the cleared links stay cleared).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.runtime.migration")
INDEX = "uq_devices_mesh_node_id"


def _clear_duplicates() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, hostname, state, mesh_node_id, last_seen_at FROM devices WHERE mesh_node_id IS NOT NULL")
    ).all()
    by_node: dict[str, list[sa.Row]] = {}
    for r in rows:
        by_node.setdefault(str(r.mesh_node_id), []).append(r)
    for node, devices in by_node.items():
        if len(devices) < 2:
            continue
        # Newest report first (ISO-like text sorts by time on SQLite and PostgreSQL), then not retired first.
        devices.sort(key=lambda r: r.id)
        devices.sort(key=lambda r: str(r.last_seen_at or ""), reverse=True)
        devices.sort(key=lambda r: r.state == "retired")
        keep = devices[0]
        for r in devices[1:]:
            conn.execute(sa.text("UPDATE devices SET mesh_node_id = NULL WHERE id = :id"), {"id": r.id})
            log.warning(
                "0028: MeshCentral node %s was linked to several devices: %s (id %s) keeps it, %s (id %s) loses it",
                node,
                keep.hostname,
                keep.id,
                r.hostname,
                r.id,
            )


def upgrade() -> None:
    with op.batch_alter_table("agent_update_status", schema=None) as batch_op:
        batch_op.add_column(sa.Column("caps", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("mesh_node_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("mesh_node_at", sa.DateTime(), nullable=True))
    _clear_duplicates()
    op.create_index(
        INDEX,
        "devices",
        ["mesh_node_id"],
        unique=True,
        sqlite_where=sa.text("mesh_node_id IS NOT NULL"),
        postgresql_where=sa.text("mesh_node_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="devices")
    with op.batch_alter_table("agent_update_status", schema=None) as batch_op:
        batch_op.drop_column("mesh_node_at")
        batch_op.drop_column("mesh_node_id")
        batch_op.drop_column("caps")
