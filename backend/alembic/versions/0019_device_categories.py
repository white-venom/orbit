"""device categories: what a PC is used for, chosen from a list (replaces the "Trading PC" pill)

Revision ID: 0019
Revises: 0018
Create Date: 2026-10-05 20:00:00

- device_categories: the list super admins keep (name unique, a colour slot of the design palette, "protect during
  market hours", the order). Seeded here with the office's usual desks: Trading and Dealer desk protected during market
  hours, then Back office, Accounts, KYC, Risk, IT, Server, Development, Management and Front desk. The marker
  app_settings "device_categories.seeded" keeps a deleted list from coming back at the next start
  (app/device_categories.py ensure_defaults).
- devices.category_id, enrollments.category_id (null = none): the device's category, and the one chosen in Orbit
  Setup / "Change details" on the PC.
- Every device marked "Trading PC" (devices.trading_pc, 0015) moves to the category "Trading" and the flag is
  cleared: the market-hours rules then see the same trading PCs as before (Device.trading_pc reads the category).
Downgrade: devices in a category protected during market hours get the "Trading PC" flag back, then the columns,
the marker and the table go.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEEDED_KEY = "device_categories.seeded"
# (name, colour slot, protect during market hours). Frozen here: later changes to the app's defaults never rewrite
# what a database already got.
DEFAULTS: tuple[tuple[str, str, bool], ...] = (
    ("Trading", "blue", True),
    ("Dealer desk", "violet", True),
    ("Back office", "teal", False),
    ("Accounts", "green", False),
    ("KYC", "pink", False),
    ("Risk", "orange", False),
    ("IT", "slate", False),
    ("Server", "amber", False),
    ("Development", "blue", False),
    ("Management", "violet", False),
    ("Front desk", "teal", False),
)
TRADING = "Trading"

categories = sa.table(
    "device_categories",
    sa.column("id", sa.Integer()),
    sa.column("name", sa.String()),
    sa.column("color", sa.String()),
    sa.column("market_hours_guard", sa.Boolean()),
    sa.column("sort", sa.Integer()),
    sa.column("created_at", app.timeutil.UTCDateTime()),
    sa.column("updated_at", app.timeutil.UTCDateTime()),
)
devices = sa.table(
    "devices",
    sa.column("id", sa.Integer()),
    sa.column("trading_pc", sa.Boolean()),
    sa.column("category_id", sa.Integer()),
)
settings = sa.table(
    "app_settings",
    sa.column("key", sa.String()),
    sa.column("value", sa.JSON()),
    sa.column("updated_by", sa.String()),
    sa.column("updated_at", app.timeutil.UTCDateTime()),
)


def upgrade() -> None:
    op.create_table(
        "device_categories",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("color", sa.String(length=16), server_default="slate", nullable=False),
        sa.Column("market_hours_guard", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("sort", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_categories")),
        sa.UniqueConstraint("name", name=op.f("uq_device_categories_name")),
    )
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.add_column(sa.Column("category_id", sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f("ix_devices_category_id"), ["category_id"], unique=False)
        batch_op.create_foreign_key(
            batch_op.f("fk_devices_category_id_device_categories"), "device_categories", ["category_id"], ["id"]
        )
    with op.batch_alter_table("enrollments", schema=None) as batch_op:
        batch_op.add_column(sa.Column("category_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            batch_op.f("fk_enrollments_category_id_device_categories"), "device_categories", ["category_id"], ["id"]
        )

    # 2-step secrets are stored encrypted now (app/totp_secrets.py): the columns need room for a Fernet token.
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.alter_column("totp_secret", existing_type=sa.String(length=64), type_=sa.String(length=512))
        batch_op.alter_column("totp_pending_secret", existing_type=sa.String(length=64), type_=sa.String(length=512))

    bind = op.get_bind()
    now = datetime.now(UTC).replace(microsecond=0)
    bind.execute(
        categories.insert(),
        [
            {"name": name, "color": color, "market_hours_guard": guard, "sort": i, "created_at": now, "updated_at": now}
            for i, (name, color, guard) in enumerate(DEFAULTS)
        ],
    )
    trading_id = bind.execute(sa.select(categories.c.id).where(categories.c.name == TRADING)).scalar_one()
    # The "Trading PC" mark becomes the category; the flag is cleared so the category alone decides from now on.
    bind.execute(
        devices.update().where(devices.c.trading_pc == sa.true()).values(category_id=trading_id, trading_pc=False)
    )
    bind.execute(settings.delete().where(settings.c.key == SEEDED_KEY))
    bind.execute(settings.insert().values(key=SEEDED_KEY, value=True, updated_by="migration 0019", updated_at=now))


def downgrade() -> None:
    bind = op.get_bind()
    guarded = sa.select(categories.c.id).where(categories.c.market_hours_guard == sa.true())
    bind.execute(devices.update().where(devices.c.category_id.in_(guarded)).values(trading_pc=True))
    bind.execute(settings.delete().where(settings.c.key == SEEDED_KEY))

    with op.batch_alter_table("enrollments", schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f("fk_enrollments_category_id_device_categories"), type_="foreignkey")
        batch_op.drop_column("category_id")
    with op.batch_alter_table("devices", schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f("fk_devices_category_id_device_categories"), type_="foreignkey")
        batch_op.drop_index(batch_op.f("ix_devices_category_id"))
        batch_op.drop_column("category_id")
    op.drop_table("device_categories")
    # Encrypted 2-step secrets would not fit: they are cleared (users turn 2-step on again), then the columns narrow.
    op.execute(sa.text("UPDATE users SET totp_secret = NULL, totp_enabled = false WHERE length(totp_secret) > 64"))
    op.execute(sa.text("UPDATE users SET totp_pending_secret = NULL WHERE length(totp_pending_secret) > 64"))
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.alter_column("totp_secret", existing_type=sa.String(length=512), type_=sa.String(length=64))
        batch_op.alter_column("totp_pending_secret", existing_type=sa.String(length=512), type_=sa.String(length=64))
