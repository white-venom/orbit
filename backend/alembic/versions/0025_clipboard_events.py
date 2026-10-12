"""the copy-paste report: clipboard_events

Revision ID: 0025
Revises: 0024
Create Date: 2026-10-12 18:00:00

- clipboard_events: one copy in a Windows session (the Orbit tray app records it, the orbit.clipboard item ships it) or
  a burst of files copied to a USB drive. Metadata only (app, window title, type, size, SHA-256 of copied text, file
  names and sizes, picture size); a short text preview only where the PC's restriction profile asks for it
  (clipboard_log = preview). Deduped per device by `key`. Kept 90 days by default (Settings > Data kept).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import app.timeutil

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "clipboard_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("app", sa.String(length=128), nullable=True),
        sa.Column("window_title", sa.String(length=160), nullable=True),
        sa.Column("length", sa.BigInteger(), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("files", sa.JSON(), nullable=True),
        sa.Column("files_count", sa.Integer(), nullable=True),
        sa.Column("files_bytes", sa.BigInteger(), nullable=True),
        sa.Column("image_wh", sa.String(length=24), nullable=True),
        sa.Column("format_name", sa.String(length=64), nullable=True),
        sa.Column("preview", sa.String(length=200), nullable=True),
        sa.Column("drive", sa.String(length=64), nullable=True),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], name=op.f("fk_clipboard_events_device_id_devices")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_clipboard_events")),
        sa.UniqueConstraint("device_id", "key", name="uq_clipboard_events_key"),
    )
    with op.batch_alter_table("clipboard_events", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_clipboard_events_at"), ["at"], unique=False)
        batch_op.create_index(batch_op.f("ix_clipboard_events_device_id"), ["device_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_clipboard_events_kind"), ["kind"], unique=False)
        batch_op.create_index(batch_op.f("ix_clipboard_events_username"), ["username"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("clipboard_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_clipboard_events_username"))
        batch_op.drop_index(batch_op.f("ix_clipboard_events_kind"))
        batch_op.drop_index(batch_op.f("ix_clipboard_events_device_id"))
        batch_op.drop_index(batch_op.f("ix_clipboard_events_at"))
    op.drop_table("clipboard_events")
