"""Signing PC Helper releases from the dashboard (request 138)

Revision ID: 0038
Revises: 0037
Create Date: 2026-10-22 14:00:00

- release_signers: the Orbit Signer on the host PC (one active), its RSA-OAEP public key, the SHA-256 of its token and
  what its heartbeat reports.
- release_signer_codes: one-time pairing codes (SHA-256 only, 10 minutes, single use).
- release_sign_jobs: "Sign and publish" requests with their step list; the encrypted passphrase is deleted when the
  signer picks a job up.
Downgrade drops the three tables.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

import app.timeutil
from alembic import op

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "release_signers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("key_id", sa.String(length=16), nullable=False),
        sa.Column("key_n", sa.Text(), nullable=False),
        sa.Column("key_e", sa.String(length=16), nullable=False),
        sa.Column("host_name", sa.String(length=64), nullable=False),
        sa.Column("user_name", sa.String(length=64), nullable=False),
        sa.Column("paired_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("paired_by", sa.String(length=64), nullable=False),
        sa.Column("unpaired_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("last_seen_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("signer_version", sa.String(length=32), nullable=False),
        sa.Column("main_version", sa.String(length=32), nullable=True),
        sa.Column("suggested_notes", sa.String(length=500), nullable=False),
        sa.Column("key_has_passphrase", sa.Boolean(), nullable=True),
        sa.Column("problem", sa.String(length=500), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_release_signers")),
    )
    op.create_index(op.f("ix_release_signers_active"), "release_signers", ["active"], unique=False)
    op.create_table(
        "release_signer_codes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("expires_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("used_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_release_signer_codes")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_release_signer_codes_code_hash")),
    )
    op.create_table(
        "release_sign_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("signer_id", sa.Integer(), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("notes", sa.String(length=2000), nullable=False),
        sa.Column("use_for_new_installs", sa.Boolean(), nullable=False),
        sa.Column("publish_setup", sa.Boolean(), nullable=False),
        sa.Column("enc_passphrase", sa.Text(), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("error_code", sa.String(length=32), nullable=True),
        sa.Column("error", sa.String(length=1000), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_by_id", sa.Integer(), nullable=True),
        sa.Column("picked_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("updated_at", app.timeutil.UTCDateTime(), nullable=False),
        sa.Column("finished_at", app.timeutil.UTCDateTime(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(
            ["signer_id"], ["release_signers.id"], name=op.f("fk_release_sign_jobs_signer_id_release_signers")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_release_sign_jobs")),
    )
    op.create_index(op.f("ix_release_sign_jobs_signer_id"), "release_sign_jobs", ["signer_id"], unique=False)
    op.create_index(op.f("ix_release_sign_jobs_state"), "release_sign_jobs", ["state"], unique=False)
    op.create_index(op.f("ix_release_sign_jobs_finished_at"), "release_sign_jobs", ["finished_at"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_release_sign_jobs_finished_at"), table_name="release_sign_jobs")
    op.drop_index(op.f("ix_release_sign_jobs_state"), table_name="release_sign_jobs")
    op.drop_index(op.f("ix_release_sign_jobs_signer_id"), table_name="release_sign_jobs")
    op.drop_table("release_sign_jobs")
    op.drop_table("release_signer_codes")
    op.drop_index(op.f("ix_release_signers_active"), table_name="release_signers")
    op.drop_table("release_signers")
