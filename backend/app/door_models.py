"""Tables of the outside door (request 71, app/door.py; migration 0035).

Kept out of models.py on purpose: the door is one feature with its own four tables.

- door_certificates: every client certificate Orbit signed for a PC (active, expired or revoked; never deleted, so the
  device page and the audit trail keep the history). `for_device_id` ends in "_device_id" on purpose: purging a device
  (app/device_purge.py) clears it, and the door's sweep then marks the certificate revoked ("device deleted").
- door_devices: a PC (by device_key) an admin cut off with Revoke. While `blocked` is set Orbit signs no new
  certificate for it, whatever the PC sends, until a super admin clicks "Allow again". No device_id column: a purge
  never lifts the block.
- door_blocks: addresses the door refuses for a while after repeated refused attempts (longer each time).
- door_attempts: refused attempts per address, reason and hour (the counts on the Firewalls page and the alerts).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .timeutil import UTCDateTime, utcnow


class DoorCertificate(Base):
    __tablename__ = "door_certificates"

    id: Mapped[int] = mapped_column(primary_key=True)
    serial: Mapped[str] = mapped_column(String(48), unique=True)  # hex
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)  # SHA-256 of the DER, lower-case hex (Caddy's)
    device_key: Mapped[str] = mapped_column(String(128), index=True)
    for_device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), nullable=True, index=True
    )
    had_device: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    identity_hash: Mapped[str] = mapped_column(String(64))  # the PC's update identity when it asked (SHA-256)
    hostname: Mapped[str] = mapped_column(String(128), default="")
    subject: Mapped[str] = mapped_column(String(255), default="")
    key_type: Mapped[str] = mapped_column(String(24), default="")
    not_before: Mapped[datetime] = mapped_column(UTCDateTime)
    not_after: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    issued_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    issued_ip: Mapped[str] = mapped_column(String(64), default="")
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    revoked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    uses: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class DoorDevice(Base):
    __tablename__ = "door_devices"

    device_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    blocked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    blocked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    blocked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    blocked_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    allowed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    allowed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # When the revoked PC last tried the door (the critical alert is raised once a day per PC).
    last_refused_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class DoorBlock(Base):
    __tablename__ = "door_blocks"

    ip: Mapped[str] = mapped_column(String(64), primary_key=True)
    blocked_until: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    level: Mapped[int] = mapped_column(Integer, default=0)  # index into door.BLOCK_STEPS (longer on repeat)
    reason: Mapped[str] = mapped_column(String(255), default="")
    times: Mapped[int] = mapped_column(Integer, default=1)  # blocks in total
    first_blocked_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_blocked_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    unblocked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    unblocked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class DoorAttempt(Base):
    __tablename__ = "door_attempts"
    __table_args__ = (UniqueConstraint("ip", "reason", "hour", name="uq_door_attempts_ip_reason_hour"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ip: Mapped[str] = mapped_column(String(64), index=True)
    reason: Mapped[str] = mapped_column(String(32))
    hour: Mapped[datetime] = mapped_column(UTCDateTime, index=True)  # start of the hour (UTC)
    count: Mapped[int] = mapped_column(Integer, default=0)
    first_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
