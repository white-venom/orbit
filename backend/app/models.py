"""SQLAlchemy models. Orbit's database owns inventory, hierarchy and users; live metrics come from a provider."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .timeutil import UTCDateTime, utcnow


class Branch(Base):
    __tablename__ = "branches"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    code: Mapped[str] = mapped_column(String(20), unique=True)
    is_head_office: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    rooms: Mapped[list[Room]] = relationship(back_populates="branch", order_by="Room.code")


class Room(Base):
    __tablename__ = "rooms"
    __table_args__ = (UniqueConstraint("branch_id", "code", name="uq_rooms_branch_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    branch_id: Mapped[int] = mapped_column(ForeignKey("branches.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    code: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    branch: Mapped[Branch] = relationship(back_populates="rooms")


class Network(Base):
    __tablename__ = "networks"

    id: Mapped[int] = mapped_column(primary_key=True)
    cidr: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")
    firewall_id: Mapped[int | None] = mapped_column(ForeignKey("firewalls.id"), nullable=True)
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    room_id: Mapped[int | None] = mapped_column(ForeignKey("rooms.id"), nullable=True)
    gateway: Mapped[str | None] = mapped_column(String(64), nullable=True)
    vlan: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Identity. From the agent: orbit.inventory.device_key (first real value of BIOS serial,
    # SMBIOS UUID, baseboard serial, first NIC MAC). Manual: the given serial or MANUAL-xxxx. Scan: SCAN-<mac>.
    device_key: Mapped[str] = mapped_column(String(128), unique=True)
    # Display serial: the BIOS serial when it is real, otherwise the device key.
    serial: Mapped[str] = mapped_column(String(128), index=True)
    hostname: Mapped[str] = mapped_column(String(128), index=True)
    type: Mapped[str] = mapped_column(String(20), default="pc")
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    room_id: Mapped[int | None] = mapped_column(ForeignKey("rooms.id"), nullable=True, index=True)
    discovered_by: Mapped[str] = mapped_column(String(20), default="agent")  # agent | scan | manual
    primary_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    zabbix_host_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    mesh_node_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    agent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rdp_address: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Cached inventory (refreshed from the agent through Zabbix).
    hardware: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    os: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    ips: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    software: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    open_ports: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    security: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_online_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # Servers / RDP servers only: the branch whose PCs use this server ("S1 serves Branch 1"), and the
    # default room (in that branch) for new RDP clients placed by the server rule. See rdp_clients.py.
    serves_branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True, index=True)
    serves_room_id: Mapped[int | None] = mapped_column(ForeignKey("rooms.id"), nullable=True)

    room: Mapped[Room | None] = relationship(foreign_keys=[room_id])
    serves_branch: Mapped[Branch | None] = relationship(foreign_keys=[serves_branch_id])
    serves_room: Mapped[Room | None] = relationship(foreign_keys=[serves_room_id])


class RdpSession(Base):
    __tablename__ = "rdp_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    server_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    session_id: Mapped[int] = mapped_column(Integer)
    username: Mapped[str] = mapped_column(String(128))
    state: Mapped[str] = mapped_column(String(20), default="active")
    client_name: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    client_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    client_device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    logon_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    idle_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    processes: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    server: Mapped[Device] = relationship(foreign_keys=[server_id])
    client_device: Mapped[Device | None] = relationship(foreign_keys=[client_device_id])


class Line(Base):
    __tablename__ = "lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20), default="leased")
    isp: Mapped[str] = mapped_column(String(120), default="")
    circuit_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    speed_mbps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    gateway_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    static_ips: Mapped[list[str]] = mapped_column(JSON, default=list)
    firewall_id: Mapped[int | None] = mapped_column(ForeignKey("firewalls.id"), nullable=True)
    firewall_port: Mapped[str | None] = mapped_column(String(40), nullable=True)
    support_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    zabbix_host_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_change_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    branch: Mapped[Branch | None] = relationship()


class Firewall(Base):
    __tablename__ = "firewalls"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    brand: Mapped[str] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    mgmt_ip: Mapped[str] = mapped_column(String(64))
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    firmware: Mapped[str | None] = mapped_column(String(80), nullable=True)
    snmp_secret: Mapped[str | None] = mapped_column(Text, nullable=True)  # Fernet-encrypted JSON
    api_token_secret: Mapped[str | None] = mapped_column(Text, nullable=True)  # Fernet-encrypted
    zabbix_host_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    branch: Mapped[Branch | None] = relationship()


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    full_name: Mapped[str] = mapped_column(String(120), default="")
    designation: Mapped[str] = mapped_column(String(120), default="")
    role: Mapped[str] = mapped_column(String(20), default="staff")
    password_hash: Mapped[str] = mapped_column(String(255))
    permissions: Mapped[list[str]] = mapped_column(JSON, default=list)
    scope: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    totp_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    totp_pending_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    # Set when an admin chose the password (new account, reset); cleared by change-password.
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    username: Mapped[str] = mapped_column(String(64), default="")
    action: Mapped[str] = mapped_column(String(64), index=True)
    target_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    target_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ip: Mapped[str] = mapped_column(String(64), default="")


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    severity: Mapped[str] = mapped_column(String(20), default="info")
    kind: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(255))
    device_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    firewall_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    room_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LogonEvent(Base):
    """Windows logon history from orbit.logons (req 24). logon_id is "" when unknown so de-dup works."""

    __tablename__ = "logon_events"
    __table_args__ = (
        UniqueConstraint("device_id", "at", "event", "username", "logon_id", name="uq_logon_events_dedup"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    event: Mapped[str] = mapped_column(String(16))  # logon | logoff | failed | lock | unlock
    username: Mapped[str] = mapped_column(String(128), index=True)
    domain: Mapped[str | None] = mapped_column(String(128), nullable=True)
    logon_type: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_host: Mapped[str | None] = mapped_column(String(128), nullable=True)
    logon_id: Mapped[str] = mapped_column(String(32), default="")

    device: Mapped[Device] = relationship()
