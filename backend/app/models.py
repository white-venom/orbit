"""SQLAlchemy models. Orbit's database owns inventory, hierarchy and users; live metrics come from a provider."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    event,
    false,
    text,
    true,
    update,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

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
    # What the room is for: office | trading | server | other (0021). PC placement (app/placement.py) uses it: a PC
    # that is not a trading PC must not be used for trading outside a trading room, above all in a server room.
    kind: Mapped[str] = mapped_column(String(20), default="office", server_default="office")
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
    # trading | internet | office | branch | management | unknown (see net_purpose.py). A device whose IPs
    # are all in trading networks is not expected to reach the internet ("LAN only" is normal there).
    purpose: Mapped[str] = mapped_column(String(20), default="office", server_default="office")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class DeviceCategory(Base):
    """What a PC is used for (Trading, Accounts, IT, Server...): a list super admins keep (app/device_categories.py).
    The PC's user picks one in Orbit Setup; admins change it on the device page and on Pending. `color` is a palette
    slot name (device_categories.COLORS). market_hours_guard = "protect during market hours": the power, Windows
    update and Phase 3 market-hours rules treat its devices as trading PCs (Device.trading_pc). The category
    "Trading" is built in: always protected, never renamed or deleted (0022 replaced the old "Trading PC" flag)."""

    __tablename__ = "device_categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)
    color: Mapped[str] = mapped_column(String(16), default="slate", server_default="slate")
    market_hours_guard: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    sort: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Device(Base):
    __tablename__ = "devices"
    # T7 (0028): one MeshCentral node belongs to one device at most (also retired ones: linking a node to a device
    # first takes it from a retired one, device_identity.take_node).
    __table_args__ = (
        Index(
            "uq_devices_mesh_node_id",
            "mesh_node_id",
            unique=True,
            sqlite_where=text("mesh_node_id IS NOT NULL"),
            postgresql_where=text("mesh_node_id IS NOT NULL"),
        ),
    )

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
    # Agent devices: the type Orbit guesses from OS, chassis and users (type_guess.py), with a short reason
    # for the Pending page. While pending the sync keeps `type` on the guess; after approval `type` is final.
    type_guess: Mapped[str | None] = mapped_column(String(20), nullable=True)
    type_guess_reason: Mapped[str | None] = mapped_column(String(160), nullable=True)
    # Phase 2: "never switch off" (e.g. trading PCs, servers). Shutdown / restart / scheduled shutdown skip it
    # unless a super admin forces the action (app/power.py).
    power_protect: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Request 102 (0037): "Keep in this room". The PC stays in its room whatever its IP; placement never flags it as in
    # the wrong room (wrong-role checks still run). Who set it and when are kept for the device page.
    keep_in_room: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    keep_in_room_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    keep_in_room_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # What the PC is used for (0022); null = no category. A category "protected during market hours" makes the device
    # a trading PC for the market-hours rules (`trading_pc` below), even when none of its addresses is on a trading
    # network (e.g. a dealer PC on the office LAN). It replaced Phase 2b's "Trading PC" flag as the only source.
    category_id: Mapped[int | None] = mapped_column(ForeignKey("device_categories.id"), nullable=True, index=True)
    # Phase 2b's "Trading PC" flag column (trading_pc, 0015), kept by the additive migration 0022 as a copy of
    # `trading_pc` (the category) for anyone reading the database and for a downgrade. Orbit never reads it; the flush
    # hook below and device_categories.clear_from keep it equal to the category.
    trading_pc_copy: Mapped[bool] = mapped_column("trading_pc", Boolean, default=False, server_default=false())
    # Phase 2b: details entered in Orbit Setup (or edited later). `alias` is the friendly name shown next to the
    # Windows name; `hostname` stays the Windows name (RDP sessions are matched by it).
    alias: Mapped[str | None] = mapped_column(String(64), nullable=True)
    assigned_user: Mapped[str | None] = mapped_column(String(120), nullable=True)  # who normally uses this PC
    department: Mapped[str | None] = mapped_column(String(80), nullable=True)
    asset_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The PC's user agreed once (at install) to remote help, screenshots, restarts, installs and the usage data.
    consent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    consent_by: Mapped[str | None] = mapped_column(String(120), nullable=True)  # the name typed on the consent page
    consent_version: Mapped[str | None] = mapped_column(String(16), nullable=True)

    room: Mapped[Room | None] = relationship(foreign_keys=[room_id])
    serves_branch: Mapped[Branch | None] = relationship(foreign_keys=[serves_branch_id])
    serves_room: Mapped[Room | None] = relationship(foreign_keys=[serves_room_id])
    category: Mapped[DeviceCategory | None] = relationship(foreign_keys=[category_id])

    @property
    def trading_pc(self) -> bool:
        """A trading PC for the market-hours rules (power.on_trading_network; an address on a trading network counts
        there too): its category is "protected during market hours". The category is the only source (0022); the
        column trading_pc is only a copy of this (trading_pc_copy)."""
        cat = self.category
        return bool(cat is not None and cat.market_hours_guard)

    @trading_pc.setter
    def trading_pc(self, on: bool) -> None:
        # Older code and tests: on = the "Trading" category (unless already protected), off = no category (when
        # protected). The device must be in a session (app/device_categories.py mark_trading).
        from .device_categories import mark_trading

        mark_trading(self, bool(on))


@event.listens_for(Session, "before_flush")
def _keep_trading_pc_copy(session: Session, _context: Any, _instances: Any) -> None:
    """Keep the column trading_pc (Device.trading_pc_copy) equal to the category on every flush: new devices, devices
    whose category changed, and the devices of a category whose "protected during market hours" changed (one UPDATE).
    Autoflush is off while a flush runs, so the look-ups here are safe."""
    for obj in list(session.dirty):
        if (
            isinstance(obj, DeviceCategory)
            and obj.id is not None
            and sa_inspect(obj).attrs.market_hours_guard.history.has_changes()
        ):
            session.execute(
                update(Device.__table__)
                .where(Device.__table__.c.category_id == obj.id)
                .values(trading_pc=bool(obj.market_hours_guard))
            )
    for obj in [*session.new, *session.dirty]:
        if not isinstance(obj, Device):
            continue
        state = sa_inspect(obj)
        if state.persistent and not (
            state.attrs.category.history.has_changes() or state.attrs.category_id.history.has_changes()
        ):
            continue
        if state.attrs.category.history.has_changes():
            cat = obj.category  # the relationship decides the column at this flush
        elif obj.category_id is None:
            cat = None
        else:
            cat = session.get(DeviceCategory, obj.category_id)  # only the id was set
        want = bool(cat is not None and cat.market_hours_guard)
        if obj.trading_pc_copy is not want:
            obj.trading_pc_copy = want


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
    connect_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    disconnect_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_input_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    processes: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    server: Mapped[Device] = relationship(foreign_keys=[server_id])
    client_device: Mapped[Device | None] = relationship(foreign_keys=[client_device_id])


class Line(Base):
    __tablename__ = "lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    # exchange (NSE/BSE/MCX leased circuit) | internet (internet leased line; "leased" before 0008) | broadband
    kind: Mapped[str] = mapped_column(String(20), default="internet")
    # The provider (ISP / telco), e.g. Tata, Airtel. For exchange lines too.
    isp: Mapped[str] = mapped_column(String(120), default="")
    circuit_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    speed_mbps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    gateway_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    static_ips: Mapped[list[str]] = mapped_column(JSON, default=list)
    firewall_id: Mapped[int | None] = mapped_column(ForeignKey("firewalls.id"), nullable=True)
    firewall_port: Mapped[str | None] = mapped_column(String(40), nullable=True)
    support_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Exchange lines only (see app/exchange_lines.py): NSE | BSE | MCX | NCDEX | other, the exchange-side
    # IPs to ping, the latency limit for "degraded" (null = 50 ms), the market hours (null = the
    # exchange default, {start, end, days} in IST), and the redundant pair: group key (null = the
    # exchange) and role primary | backup.
    exchange: Mapped[str | None] = mapped_column(String(20), nullable=True)
    probe_ips: Mapped[list[str]] = mapped_column(JSON, default=list)
    latency_threshold_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    market_hours: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    pair_group: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pair_role: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Trading lines: the trading member / broker network the line goes to (e.g. "Share India",
    # "CNB Finwiz"; the default group), and the segments it carries ["NSE", "BSE", "MCX", "NCDEX"].
    # `exchange` above is the legacy single segment (0008), kept equal to segments[0].
    member: Mapped[str | None] = mapped_column(String(80), nullable=True)
    segments: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Who pings the exchange IPs: "agent" = check_device (a PC/server on the trading network, collector
    # orbit.linecheck; the default) or "server" = Zabbix simple checks from the Orbit VM (host orbit-line-<id>).
    check_method: Mapped[str | None] = mapped_column(String(20), nullable=True)
    check_device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True)
    zabbix_host_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_change_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    branch: Mapped[Branch | None] = relationship()
    check_device: Mapped[Device | None] = relationship(foreign_keys=[check_device_id])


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
    # Fernet-encrypted with the app's secret box (app/totp_secrets.py); a plain legacy value is re-encrypted.
    totp_secret: Mapped[str | None] = mapped_column(String(512), nullable=True)
    totp_pending_secret: Mapped[str | None] = mapped_column(String(512), nullable=True)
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
    # The Windows session of a lock / unlock (Security 4800 / 4801; 0034); null for other events and older agents.
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    device: Mapped[Device] = relationship()


class AgentVersion(Base):
    """A signed Orbit agent package, registered by the operator's publish script (app/agent_updates.py).
    The files live in ORBIT_AGENT_PACKAGES_DIR/<version>/ (Linux: .../linux/<version>/); PCs verify the signature
    themselves. Windows and Linux have their own version lines (platform), so one number may exist once per platform."""

    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("platform", "version", name="uq_agent_versions_platform_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(32))
    platform: Mapped[str] = mapped_column(String(16), default="windows", server_default="windows")  # windows | linux
    built_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # manifest created_at
    published_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    published_by: Mapped[str] = mapped_column(String(64), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    package_file: Mapped[str] = mapped_column(String(128))
    package_sha256: Mapped[str] = mapped_column(String(64))
    package_size: Mapped[int] = mapped_column(Integer, default=0)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    key_id: Mapped[str] = mapped_column(String(32), default="")
    min_installer_version: Mapped[str] = mapped_column(String(32), default="0.2.0")
    source_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # A signed rollback authorization (rollback.json/.sig) lets PCs go back to this version until it expires.
    rollback_issued_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    rollback_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class AgentAutoRun(Base):
    """One automatic rollout of one version (T1b, app/agent_auto.py): the stages pilot -> 25 % -> all devices of a
    platform, each after a soak time with enough successes and no failures. It owns the AgentRollout rows it made
    (AgentRollout.auto_run_id); they rank by this run's started_at, so a manual rollout made later always wins.
    status: running | paused | done | stopped (automatic updates turned off) | replaced (a newer version's run)."""

    __tablename__ = "agent_auto_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), default="windows")  # windows | linux
    version_id: Mapped[int] = mapped_column(ForeignKey("agent_versions.id"), index=True)
    stage: Mapped[str] = mapped_column(String(16), default="pilot")  # pilot | quarter | all
    status: Mapped[str] = mapped_column(String(16), default="running", index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    stage_started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    pause_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    paused_by: Mapped[str | None] = mapped_column(String(64), nullable=True)  # "Automatic updates" or a username
    # Devices whose failure on this version a super admin accepted (Resume / Next stage now): they no longer count.
    accepted_failures: Mapped[list[int]] = mapped_column(JSON, default=list)
    # [{"at": iso, "text": "..."}], newest last, at most 50: stage changes, pauses, resumes.
    history: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)

    version: Mapped[AgentVersion] = relationship()


class AgentRollout(Base):
    """Who gets which agent version. Evaluated newest first: the first rollout that matches a device decides. A row
    made by an automatic run (auto_run_id) ranks by that run's start, so manual rollouts made later win over it."""

    __tablename__ = "agent_rollouts"

    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("agent_versions.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="update")  # update | rollback
    target: Mapped[str] = mapped_column(String(16))  # devices | branches | rooms | all
    target_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    percent: Mapped[int] = mapped_column(Integer, default=100)
    paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # T1b: the automatic run that made this rollout (null = made by a super admin).
    auto_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_auto_runs.id"), nullable=True, index=True)

    version: Mapped[AgentVersion] = relationship()
    auto_run: Mapped[AgentAutoRun | None] = relationship()


class AgentUpdateStatus(Base):
    """Per-device update state as reported by the PC's updater. secret_hash = SHA-256 of the random update
    identity the installer created on the PC (trusted on first use; a super admin can reset it)."""

    __tablename__ = "agent_update_status"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), unique=True)
    secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reported_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)  # started | updated | failed | rejected
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_check_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_report_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    identity_mismatch_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_ip: Mapped[str] = mapped_column(String(64), default="")
    checks: Mapped[int] = mapped_column(Integer, default=0)
    # T7 (0028): what the updater declared at its last check-in (comma list, e.g. "mesh_repair"), and the MeshCentral
    # node id it read from the PC's registry then. Only this identity-bound id re-links remote control by itself
    # (device_identity.auto_relink); an id seen only in the Zabbix report stays an identity claim for an admin.
    caps: Mapped[str | None] = mapped_column(String(128), nullable=True)
    mesh_node_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    mesh_node_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # O75 #4 (0043): the "Hostname=" of the PC's Zabbix agent config the updater sent at its last check-in (an updater
    # that sends it). With the "zbx_unique" vouch the sync moves the device to exactly that host.
    zbx_host: Mapped[str | None] = mapped_column(String(128), nullable=True)


class DeviceIdentityClaim(Base):
    """Another agent claims to be this device (security review D1). Nothing from it is applied: the Zabbix sync
    keeps its facts here and raises one event; an admin decides (app/device_identity.py).

    kind "zabbix_host": a second Zabbix host reports the device's key (claim_key = that host id).
    kind "mesh_node": a different MeshCentral node id was reported (claim_key = the node id).
    status: open | ignored (admin chose "keep", or the old host after a move) | accepted."""

    __tablename__ = "device_identity_claims"
    __table_args__ = (UniqueConstraint("device_id", "kind", "claim_key", name="uq_device_identity_claims_claim"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    claim_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    zabbix_host_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    host_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    bound_host_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    bound_host_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ips: Mapped[list[str]] = mapped_column(JSON, default=list)
    agent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    mesh_node_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class DeviceDataUsage(Base):
    """Bytes per device, network card and IST calendar day, from the agent's NIC counters (Zabbix
    net.if.in/out, see app/data_usage.py). All traffic of the card, not only internet. Kept 400 days."""

    __tablename__ = "device_data_usage"
    __table_args__ = (UniqueConstraint("device_id", "day", "interface", name="uq_device_data_usage_day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)  # IST date
    interface: Mapped[str] = mapped_column(String(128))  # e.g. "Ethernet 2" (orbit.ips name when matched)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)  # the card's IPv4 when known
    cidr: Mapped[str | None] = mapped_column(String(64), nullable=True)  # the Orbit network it is in
    purpose: Mapped[str | None] = mapped_column(String(20), nullable=True)  # that network's purpose
    rx_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    tx_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SiteUsage(Base):
    """Bytes per source (a device, or an IP no device has), IST day and site, from the firewalls' traffic and
    web filter logs (syslog, app/site_usage.py). device_id 0 = no known device with that IP. Kept 90 days."""

    __tablename__ = "site_usage"
    __table_args__ = (UniqueConstraint("day", "src_ip", "device_id", "site", name="uq_site_usage_day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)  # IST date the log arrived
    device_id: Mapped[int] = mapped_column(Integer, default=0, index=True)
    src_ip: Mapped[str] = mapped_column(String(64))
    site: Mapped[str] = mapped_column(String(255))  # registrable domain, a public IP, or "(internal)"
    app: Mapped[str | None] = mapped_column(String(80), nullable=True)
    category: Mapped[str | None] = mapped_column(String(80), nullable=True)
    firewall: Mapped[str | None] = mapped_column(String(120), nullable=True)  # devname / device_name
    rx_bytes: Mapped[int] = mapped_column(BigInteger, default=0)  # download (to the device)
    tx_bytes: Mapped[int] = mapped_column(BigInteger, default=0)  # upload
    sessions: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SyslogCursor(Base):
    """How far the site-usage reader got in each firewall syslog file (so a restart never counts twice)."""

    __tablename__ = "syslog_cursors"

    id: Mapped[int] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(String(255), unique=True)
    inode: Mapped[str] = mapped_column(String(64), default="")
    byte_offset: Mapped[int] = mapped_column(BigInteger, default=0)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


# ---- Phase 2: control -----------------------------------------------------------------------------------------


class MeshNode(Base):
    """A MeshCentral device (node) as last seen by the MeshCentral sync (app/mesh/). It is linked to an Orbit
    device only through the node id that device's own Orbit agent reports (Device.mesh_node_id), never by name:
    anyone with the installer can add a node with any name (security review D1)."""

    __tablename__ = "mesh_nodes"

    id: Mapped[int] = mapped_column(primary_key=True)
    node_id: Mapped[str] = mapped_column(String(128), unique=True)  # "node//<base64>"
    name: Mapped[str] = mapped_column(String(128), default="")
    mesh_id: Mapped[str | None] = mapped_column(String(128), nullable=True)  # the MeshCentral device group
    online: Mapped[bool] = mapped_column(Boolean, default=False)  # the MeshCentral agent is connected now
    last_connect_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    os_desc: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ControlJob(Base):
    """One control action on one or more devices (app/jobs.py): a restart, a script run, a software install, a
    screenshot... Each device is a ControlJobTarget with its own state and result. A device that is off waits
    until it comes back, at most until expires_at.

    kind: power.restart | power.shutdown | power.sleep | power.wake | power.cancel | script.run |
          software.install | screenshot
    status: queued | running | done | cancelled"""

    __tablename__ = "control_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(String(255))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    forced: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64), default="")  # username, or "schedule: <name>"
    schedule_id: Mapped[int | None] = mapped_column(ForeignKey("power_schedules.id"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    targets: Mapped[list[ControlJobTarget]] = relationship(back_populates="job", order_by="ControlJobTarget.id")


class ControlJobTarget(Base):
    """One device of a ControlJob.

    status: queued (not started) | waiting (PC off, waits for it) | running | ok | failed | refused (a guard
            rule said no, e.g. users logged in) | skipped | cancelled | expired (never came back in time)
    token_hash: SHA-256 of a one-time token for this device (the PC downloads a package or uploads a
            screenshot with it); the token itself is never stored."""

    __tablename__ = "control_job_targets"
    __table_args__ = (UniqueConstraint("job_id", "device_id", name="uq_control_job_targets_device"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("control_jobs.id"), index=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)  # command output, clipped (jobs.MAX_OUTPUT)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    job: Mapped[ControlJob] = relationship(back_populates="targets")
    device: Mapped[Device] = relationship()


class Script(Base):
    """A script in the library (super admins write them; staff with scripts.run run them). It runs as SYSTEM
    (or as the logged-in user) through MeshCentral. sha256 of the body is shown when it is run and audited."""

    __tablename__ = "scripts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    shell: Mapped[str] = mapped_column(String(16), default="powershell")  # powershell | cmd
    body: Mapped[str] = mapped_column(Text, default="")
    run_as: Mapped[str] = mapped_column(String(16), default="system")  # system | user
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=300)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SoftwarePackage(Base):
    """An installer in Orbit's package store (super admins upload it). A PC downloads it once per install with
    a one-time token and checks sha256 before it runs it silently."""

    __tablename__ = "software_packages"
    __table_args__ = (UniqueConstraint("name", "version", name="uq_software_packages_name_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    version: Mapped[str] = mapped_column(String(64), default="")
    kind: Mapped[str] = mapped_column(String(8), default="msi")  # msi | exe
    file_name: Mapped[str] = mapped_column(String(255))  # the uploaded file's name (shown only)
    stored_name: Mapped[str] = mapped_column(String(128))  # file name in the package store (<sha256>.<kind>)
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    install_args: Mapped[str] = mapped_column(String(500), default="")
    detect_name: Mapped[str | None] = mapped_column(String(255), nullable=True)  # installed-software name to skip
    notes: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class PowerSchedule(Base):
    """A scheduled shutdown or restart for a group of devices (app/power.py makes a ControlJob at the time).

    time_ist "21:00"; days ["mon", ..., "sun"]; target all | branches | rooms | devices (+ target_ids);
    exclude_device_ids never included. Devices with power_protect are always left out."""

    __tablename__ = "power_schedules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    action: Mapped[str] = mapped_column(String(16), default="shutdown")  # shutdown | restart
    time_ist: Mapped[str] = mapped_column(String(5), default="21:00")
    days: Mapped[list[str]] = mapped_column(JSON, default=list)
    target: Mapped[str] = mapped_column(String(16), default="rooms")
    target_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    exclude_device_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    warn_minutes: Mapped[int] = mapped_column(Integer, default=5)
    skip_if_user_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class Screenshot(Base):
    """One picture of one user session's screen (JPEG). Kept a short time (app/screenshots.py)."""

    __tablename__ = "screenshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("control_jobs.id"), nullable=True, index=True)
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    taken_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    taken_by: Mapped[str] = mapped_column(String(64), default="")
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    mime: Mapped[str] = mapped_column(String(32), default="image/jpeg")
    data: Mapped[bytes] = mapped_column(LargeBinary)


class AppSetting(Base):
    """Small settings changed in the dashboard (e.g. the consent mode for remote sessions): key → JSON value.
    Read with app/app_settings.py, which knows each key's default."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=True)
    updated_by: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


# ---- Phase 2b: easy install, consent, more PC data -------------------------------------------------------------


class InstallCode(Base):
    """A code IT makes on the dashboard so Orbit Setup may install on a PC (app/setup.py). Found by its SHA-256;
    the code itself is kept only encrypted (code_secret). Valid until expires_at and for max_uses installs; revoked
    ends it early."""

    __tablename__ = "install_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    hint: Mapped[str] = mapped_column(String(8), default="")  # the last characters, to tell codes apart
    label: Mapped[str] = mapped_column(String(120), default="")
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)  # preselected
    room_id: Mapped[int | None] = mapped_column(ForeignKey("rooms.id"), nullable=True)  # preselected
    max_uses: Mapped[int] = mapped_column(Integer, default=1)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    # Installer package downloads with this code (at most max_uses x setup.PACKAGE_PER_USE; kept across restarts).
    downloads: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # The code itself, encrypted with the app's secret box (Fernet, ORBIT_ENCRYPTION_KEY), so the people who may see
    # the code can show it again ("Show code", after "Confirm it's you"). None: made before migration 0018.
    code_secret: Mapped[str | None] = mapped_column(Text, nullable=True)


class Enrollment(Base):
    """What Orbit Setup sent for one PC (keyed by the PC's device_key). The Zabbix sync and the approval use it to
    fill in the device: alias, room (preselected on Pending), user, department, asset tag, notes, consent.
    identity_hash = SHA-256 of the PC's update identity (update-id.txt) that sent it: the enrollment reaches the
    device only when that identity is the device's (AgentUpdateStatus.secret_hash), or claims it while it has none.
    None: an enrollment from before identities were sent (Orbit Setup 0.2.5) or demo data."""

    __tablename__ = "enrollments"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_key: Mapped[str] = mapped_column(String(128), unique=True)
    install_code_id: Mapped[int | None] = mapped_column(ForeignKey("install_codes.id"), nullable=True)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"), nullable=True, index=True)
    identity_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hostname: Mapped[str] = mapped_column(String(128), default="")
    alias: Mapped[str] = mapped_column(String(64), default="")
    branch_id: Mapped[int | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    room_id: Mapped[int | None] = mapped_column(ForeignKey("rooms.id"), nullable=True)
    assigned_user: Mapped[str | None] = mapped_column(String(120), nullable=True)
    department: Mapped[str | None] = mapped_column(String(80), nullable=True)
    asset_tag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The device category chosen in Orbit Setup or "Change details" (0022); null = none chosen.
    category_id: Mapped[int | None] = mapped_column(ForeignKey("device_categories.id"), nullable=True)
    consent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    consent_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    consent_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="setup")  # setup | pc (edited on the PC later)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class DeviceAccessHistory(Base):
    """A device's lifetime access history (app/access_history.py, 0027): every request to join, every decision on it
    and every change Orbit makes by itself. Append-only and never deleted: not by the nightly clean-up (retention.py),
    not by "Delete for good" or the discovery clean-up (they keep the rows and clear device_id; hostname and device_key
    stay), not by a downgrade of 0027, and there is no delete API. device_id is a plain column (no foreign key) for
    that reason.

    event: requested | rejoined | setup_rerun | found | approved | rejected | retired | restored | purged | added.
    hostname: the device's name at that time. install_code_label is the install code's NAME at that time (never the
    code itself). agent_version / setup_version: the Orbit agent and Orbit Setup versions that sent the request (null =
    not known). source_ip: the address the request or action came from (a sync sighting: the PC's own address).
    actor: the dashboard user for admin actions, "Orbit (automatic)" for Orbit's own changes (the reason in `note`),
    else who sent it ("Orbit Setup", "Orbit agent"). backfilled: made by migration 0027 from older records
    (enrollments, devices, audit log)."""

    __tablename__ = "device_access_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    device_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    device_key: Mapped[str] = mapped_column(String(128), default="", index=True)
    hostname: Mapped[str] = mapped_column(String(128), default="")
    event: Mapped[str] = mapped_column(String(16), index=True)
    install_code_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    install_code_label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    agent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    setup_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # A short plain-English addition, e.g. "Head office → Sales" (the room asked for or approved to).
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    backfilled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class UserActivityDay(Base):
    """Work hours: per device, IST day and Windows user (from agent 0.2.4's orbit.activity): first and last
    activity, active and idle seconds (idle = no keyboard / mouse for 5+ minutes)."""

    __tablename__ = "user_activity_days"
    __table_args__ = (UniqueConstraint("device_id", "day", "username", name="uq_user_activity_days"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)  # IST date
    username: Mapped[str] = mapped_column(String(128), index=True)
    first_active_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_active_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    active_seconds: Mapped[int] = mapped_column(Integer, default=0)
    idle_seconds: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AppUsageDay(Base):
    """App usage: seconds an app was in the foreground, per device, IST day and user (orbit.activity)."""

    __tablename__ = "app_usage_days"
    __table_args__ = (UniqueConstraint("device_id", "day", "username", "app", name="uq_app_usage_days"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    username: Mapped[str] = mapped_column(String(128))
    app: Mapped[str] = mapped_column(String(128), index=True)  # process name, e.g. "excel"
    app_title: Mapped[str | None] = mapped_column(String(160), nullable=True)  # product name, e.g. "Microsoft Excel"
    seconds: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class DeviceEvent(Base):
    """Things that happened on a PC, from agent 0.2.4's orbit.events or found by the backend:
    usb_connected, bsod, app_crash, app_hang, admin_added, admin_removed. `key` dedupes repeats."""

    __tablename__ = "device_events"
    __table_args__ = (UniqueConstraint("device_id", "key", name="uq_device_events_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    kind: Mapped[str] = mapped_column(String(24), index=True)
    title: Mapped[str] = mapped_column(String(255))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    key: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ClipboardEvent(Base):
    """The copy-paste report (app/clipboard.py, docs/clipboard-report.md): one copy in a Windows session, recorded by
    the Orbit tray app and shipped by the orbit.clipboard item, or a burst of files copied to a USB drive (kind "usb").
    kind: text | files | image | other | excluded (password manager: no content) | throttled (the hourly cap was
    reached) | usb. Never the copied content itself; `preview` (the first 100 characters of copied text) only when the
    PC's restriction profile says clipboard_log = preview. `key` dedupes a value read twice."""

    __tablename__ = "clipboard_events"
    __table_args__ = (UniqueConstraint("device_id", "key", name="uq_clipboard_events_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    username: Mapped[str] = mapped_column(String(128), index=True)
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    app: Mapped[str | None] = mapped_column(String(128), nullable=True)  # process name, e.g. "excel"
    window_title: Mapped[str | None] = mapped_column(String(160), nullable=True)
    length: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # text: characters
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)  # text: SHA-256 of the text (UTF-8)
    files: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)  # [{name, size}] (at most 50)
    files_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    files_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    image_wh: Mapped[str | None] = mapped_column(String(24), nullable=True)  # "1920x1080"
    format_name: Mapped[str | None] = mapped_column(String(64), nullable=True)  # kind "other": the clipboard format
    preview: Mapped[str | None] = mapped_column(String(200), nullable=True)
    drive: Mapped[str | None] = mapped_column(String(64), nullable=True)  # kind "usb": "E: (KINGSTON)"
    key: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


# ---- Phase 3: restrictions (app/restrictions.py, docs/policy-contract.md) ---------------------------------------


class RestrictionProfile(Base):
    """A named set of restriction settings. settings = {setting key: {"mode": off|report|enforce, "value": ...,
    "ssids": [...] (Wi-Fi only)}}; a missing key is mode "off". Super admins edit profiles."""

    __tablename__ = "restriction_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class RestrictionAssignment(Base):
    """Which profile applies where. target: default (everyone) | rdp_hosts (RDP servers and shared PCs) | branch |
    room | device; target_id is 0 for default and rdp_hosts. The most specific one wins (app/restrictions.py)."""

    __tablename__ = "restriction_assignments"
    __table_args__ = (UniqueConstraint("target", "target_id", name="uq_restriction_assignments_target"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    target: Mapped[str] = mapped_column(String(16))
    target_id: Mapped[int] = mapped_column(Integer, default=0)
    profile_id: Mapped[int] = mapped_column(ForeignKey("restriction_profiles.id"), index=True)
    updated_by: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class RestrictionException(Base):
    """One setting of one device that differs from its profile (e.g. "this KYC PC may use company pendrives")."""

    __tablename__ = "restriction_exceptions"
    __table_args__ = (UniqueConstraint("device_id", "setting", name="uq_restriction_exceptions_setting"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    setting: Mapped[str] = mapped_column(String(32))
    mode: Mapped[str] = mapped_column(String(16))
    value: Mapped[str] = mapped_column(String(32))
    ssids: Mapped[list[str]] = mapped_column(JSON, default=list)
    sites: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")  # websites setting
    # Remote tools / cloud drives (request 143): {"items": [...ticked keys], "custom": [{name, exe}]}; None = every
    # built-in program and none of its own (restrictions.exception_entry).
    programs: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, default=None)
    note: Mapped[str] = mapped_column(String(255), default="")
    until: Mapped[datetime] = mapped_column(UTCDateTime)  # always ends (at most 30 days); then the profile applies
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class RestrictionEnforce(Base):
    """The switch "Enforce the blocks on this PC" (user, 23 Oct 2026): a profile's Enforce settings take effect only
    on the PCs listed here. Every other PC gets each Enforce setting as Report only (PolicyContext.effective).
    `until` is optional: after it the PC reports only again."""

    __tablename__ = "restriction_enforce"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), unique=True)
    reason: Mapped[str] = mapped_column(String(500), default="")
    until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    set_by: Mapped[str] = mapped_column(String(64), default="")
    set_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class RestrictionUnlock(Base):
    """One setting switched off on one device for a time, with a reason. The PC ends it on its own clock at `until`;
    `ended_at` is set when someone ends it early."""

    __tablename__ = "restriction_unlocks"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    setting: Mapped[str] = mapped_column(String(32))
    starts_at: Mapped[datetime] = mapped_column(UTCDateTime)
    until: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    reason: Mapped[str] = mapped_column(String(500))
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ended_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class RestrictionDeviceStatus(Base):
    """What a device's agent (0.3.0+) last reported in orbit.policy, and when it last fetched its policy."""

    __tablename__ = "restriction_device_status"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), unique=True)
    agent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    edition: Mapped[str | None] = mapped_column(String(64), nullable=True)
    policy_version: Mapped[str] = mapped_column(String(16), default="")  # the version the agent last applied
    fetched_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # the agent's clock
    applied_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    usb_devices: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    errors: Mapped[list[str]] = mapped_column(JSON, default=list)
    checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # when the report arrived
    last_fetch_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)  # GET /agent/policy
    served_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # "Agent silent after a drift" (restrictions.check_silent): when Orbit flagged it (one critical event); the next
    # orbit.policy report clears it.
    silent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class RestrictionState(Base):
    """The latest reported state of one setting on one device (orbit.policy). changed_at: when `state` last
    changed."""

    __tablename__ = "restriction_states"
    __table_args__ = (UniqueConstraint("device_id", "setting", name="uq_restriction_states_setting"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    setting: Mapped[str] = mapped_column(String(32))
    mode: Mapped[str] = mapped_column(String(16), default="off")
    required: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actual: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(20), index=True)
    detail: Mapped[str | None] = mapped_column(String(255), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    changed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class RestrictionStateChange(Base):
    """One row each time a setting's state changes on a device: the drift history and the 3-in-24-hours rule."""

    __tablename__ = "restriction_state_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    setting: Mapped[str] = mapped_column(String(32))
    at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    from_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_state: Mapped[str] = mapped_column(String(20))
    required: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actual: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[str | None] = mapped_column(String(255), nullable=True)


class RestrictionBlocked(Base):
    """Something the agent blocked, or in report mode would have blocked (`would`): a USB drive, a program."""

    __tablename__ = "restriction_blocked"
    __table_args__ = (UniqueConstraint("device_id", "key", name="uq_restriction_blocked_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    setting: Mapped[str] = mapped_column(String(32))
    what: Mapped[str] = mapped_column(String(255))
    would: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    key: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


# ---- Phase 3: "Ask IT for USB access" from the tray icon (app/restriction_requests.py) ------------------------------


class RestrictionRequestToken(Base):
    """The token a PC's tray app sends with a USB access request. A fresh random one goes out with every policy answer
    (GET /agent/policy); only SHA-256 hashes are kept: the newest and the one before it. Removed when the device gets
    no policy any more (retired, back in Pending)."""

    __tablename__ = "restriction_request_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    prev_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    issued_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class RestrictionRequest(Base):
    """A PC user asked IT for USB access: pending until IT approves (an unlock, `unlock_id`) or declines (with an
    optional note); unanswered after `expires_at` (an hour) it is expired."""

    __tablename__ = "restriction_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    username: Mapped[str] = mapped_column(String(128))
    reason: Mapped[str] = mapped_column(String(200))
    minutes: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16), index=True)  # pending | approved | declined | expired
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    unlock_id: Mapped[int | None] = mapped_column(ForeignKey("restriction_unlocks.id"), nullable=True)


# ---- In-dashboard alerts (app/alerts.py) -------------------------------------------------------------------------


class Alert(Base):
    """One thing that needs a person's eye. `key` groups repeats: while an alert with that key is open or acknowledged,
    a new raise only bumps last_at / count. status: open | acked | resolved."""

    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    rule: Mapped[str] = mapped_column(String(48), index=True)
    severity: Mapped[str] = mapped_column(String(12))  # critical | warning | info
    status: Mapped[str] = mapped_column(String(12), index=True, default="open")
    key: Mapped[str] = mapped_column(String(160), index=True)
    title: Mapped[str] = mapped_column(String(255))
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    device_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    room_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    branch_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    firewall_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    first_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    count: Mapped[int] = mapped_column(Integer, default=1)
    acked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    acked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ack_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolve_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    muted_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


# ---- PC placement: wrong room and wrong role (app/placement.py) ---------------------------------------------------


class RoomIpRange(Base):
    """IPv4 addresses that belong to one room ("add IPs room wise"), first to last address included. Ranges never
    overlap (routers/placement.py refuses it). A PC with an address inside is seen in that room."""

    __tablename__ = "room_ip_ranges"

    id: Mapped[int] = mapped_column(primary_key=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("rooms.id"), index=True)
    start_ip: Mapped[str] = mapped_column(String(45))
    end_ip: Mapped[str] = mapped_column(String(45))
    label: Mapped[str] = mapped_column(String(80), default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class DevicePlacement(Base):
    """Where a PC seems to be compared to its assigned room, from the last check (app/placement.py).

    baseline: what the PC looked like when it was last known in place ({room_id, ips, gateways, monitors, switch});
    observed: the same from the last check plus the room scores and the role check. status: ok | possible_move |
    moved | role_misuse | unknown. evidence: [{signal, room_id, weight, text, against}] in plain English.
    mismatch_streak: checks in a row with strong evidence for another room (2 make it "moved")."""

    __tablename__ = "device_placement"

    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), primary_key=True)
    baseline: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    baseline_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    observed: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    observed_room_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="unknown", index=True)
    confidence: Mapped[int] = mapped_column(Integer, default=0)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    mismatch_streak: Mapped[int] = mapped_column(Integer, default=0)
    first_mismatch_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    snooze_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    snooze_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    snoozed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    move_back_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    move_back_requested_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class PlacementHistory(Base):
    """What happened to a PC's placement: detected | resolved | move_back_requested | room_changed | snoozed |
    rebaselined | role_misuse. by_user is "" for Orbit's own checks."""

    __tablename__ = "placement_history"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    kind: Mapped[str] = mapped_column(String(24))
    from_room_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_room_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    by_user: Mapped[str] = mapped_column(String(64), default="")
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)


# ---- Request 138: signing PC Helper releases from the dashboard (app/release_signing.py) ----------------------------


class ReleaseSigner(Base):
    """The Orbit Signer on the host PC (infra/host/signer/Orbit-Signer.ps1). One is active at a time; pairing again
    replaces it (the old row stays, inactive, for the record). The signer's RSA-OAEP public key (n, e base64) is what
    the browser encrypts the signing passphrase with; the server never sees the passphrase in clear text. Only the
    SHA-256 of the signer's token is kept."""

    __tablename__ = "release_signers"

    id: Mapped[int] = mapped_column(primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    key_id: Mapped[str] = mapped_column(String(16))
    key_n: Mapped[str] = mapped_column(Text)
    key_e: Mapped[str] = mapped_column(String(16))
    host_name: Mapped[str] = mapped_column(String(64), default="")
    user_name: Mapped[str] = mapped_column(String(64), default="")
    paired_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    paired_by: Mapped[str] = mapped_column(String(64), default="")  # who made the pairing code
    unpaired_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # From the heartbeat: the signer's version, agent/VERSION on origin/main, the subject of the newest commit that
    # touched agent/, whether the update signing key has a passphrase, and a plain problem text (git fetch failed...).
    signer_version: Mapped[str] = mapped_column(String(32), default="")
    main_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    suggested_notes: Mapped[str] = mapped_column(String(500), default="")
    key_has_passphrase: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    problem: Mapped[str | None] = mapped_column(String(500), nullable=True)


class ReleaseSignerCode(Base):
    """A one-time pairing code (10 minutes, single use). Only its SHA-256 is kept."""

    __tablename__ = "release_signer_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class ReleaseSignJob(Base):
    """One "Sign and publish" request. state: waiting (for the signer to pick it up) | running | done | failed |
    expired (not picked up in 10 minutes) | cancelled. enc_passphrase (RSA-OAEP ciphertext for the signer's key) is
    deleted the moment the signer picks the job up, and when the job ends any other way. steps: [{"step", "state",
    "text"}] in order; state waiting | running | done | failed | skipped."""

    __tablename__ = "release_sign_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    signer_id: Mapped[int] = mapped_column(ForeignKey("release_signers.id"), index=True)
    version: Mapped[str] = mapped_column(String(32))
    notes: Mapped[str] = mapped_column(String(2000), default="")
    use_for_new_installs: Mapped[bool] = mapped_column(Boolean, default=True)
    publish_setup: Mapped[bool] = mapped_column(Boolean, default=True)
    enc_passphrase: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(String(16), default="waiting", index=True)
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_by_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    picked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    # The upload's answer (version, key id, installer SHA-256, used for new installs) once the release is stored.
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class ServerError(Base):
    """Request 149: one row per kind of server error (app/server_errors.py), grouped by a fingerprint (the error type,
    its message without numbers, ids or paths, and the top Orbit code frame). Admin > Server errors. Only the last
    traceback and the last request's method and path are kept: never a query string, body, header or cookie.
    status: open | resolved (a resolved error that comes back opens again). recent: {epoch minute: count} for the last
    hour (the "Orbit health" alert counts it)."""

    __tablename__ = "server_errors"

    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    source: Mapped[str] = mapped_column(String(16), default="request")  # request | log
    exc_type: Mapped[str] = mapped_column(String(200), default="")
    message: Mapped[str] = mapped_column(String(1000), default="")
    location: Mapped[str] = mapped_column(String(300), default="")  # the top Orbit code frame: "app/x.py:function"
    logger: Mapped[str | None] = mapped_column(String(100), nullable=True)
    method: Mapped[str | None] = mapped_column(String(10), nullable=True)
    path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    traceback: Mapped[str] = mapped_column(Text, default="")
    count: Mapped[int] = mapped_column(Integer, default=0)
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recent: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class DashboardPc(Base):
    """Request 152 (0041): a "Dashboard PC": Orbit keeps the hosts line and the Orbit root CA on it (on) or takes the
    root CA off again (off), through MeshCentral as SYSTEM (app/dashboard_pcs.py). One row per device that was ever set.
    state: waiting (not done yet: offline, or retried after a failure) | ready | failed | off (the CA taken off
    again)."""

    __tablename__ = "dashboard_pcs"

    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True)
    on: Mapped[bool] = mapped_column(Boolean, default=True)
    state: Mapped[str] = mapped_column(String(16), default="waiting", index=True)
    detail: Mapped[str | None] = mapped_column(String(400), nullable=True)
    for_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the staff member it was set for
    for_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    set_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    set_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    tried_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
