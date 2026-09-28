"""Builders that turn ORM rows + live data into contract response models."""

from __future__ import annotations

from datetime import datetime
from typing import Any, get_args

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from . import exchange_lines as exl
from . import market_hours as mhours
from . import risk
from .logons import logon_out, logon_query
from .models import Device, Firewall, Line, LogonEvent, RdpSession, Room
from .net_purpose import internet_expected, load_index
from .providers.base import DeviceLive, FirewallLive, LineLive, Provider
from .rdp_clients import fleet_live, multi_branch, placement_note
from .schemas import (
    DeviceDetail,
    DeviceSummary,
    DeviceType,
    FirewallOut,
    HardwareOut,
    IpOut,
    LineOut,
    LinePairOut,
    MarketHoursModel,
    OsOut,
    PortOut,
    ProbeCheckOut,
    ProcessOut,
    RdpSessionOut,
    RemoteOut,
    RiskyPortOut,
    SecurityIssueOut,
    SecurityOut,
    SoftwareOut,
    StaticIpCheckOut,
    VpnTunnelOut,
    WanOut,
)
from .scope import Scope
from .timeutil import utcnow

DISCOVERED_BY = ("agent", "scan", "manual", "rdp")
DEVICE_TYPES = frozenset(get_args(DeviceType))
SESSION_HISTORY_LIMIT = 20


def device_query() -> Any:
    return select(Device).options(joinedload(Device.room).joinedload(Room.branch))


def open_session_counts(db: Session, server_ids: list[int]) -> dict[int, dict[str, int]]:
    out: dict[int, dict[str, int]] = {}
    if not server_ids:
        return out
    rows = db.execute(
        select(RdpSession.server_id, RdpSession.state, func.count())
        .where(RdpSession.ended_at.is_(None), RdpSession.server_id.in_(server_ids))
        .group_by(RdpSession.server_id, RdpSession.state)
    ).tuples()
    for sid, state, n in rows:
        out.setdefault(sid, {})[state] = n
    return out


def device_summary(
    d: Device, lv: DeviceLive, sessions_count: int | None, internet_expected: bool = True
) -> DeviceSummary:
    room = d.room
    branch = room.branch if room else None
    # On a trading-only device "LAN only" is normal: its LAN-only trigger doesn't count against health.
    health = lv.health if internet_expected or lv.health_lan_ok is None else lv.health_lan_ok
    return DeviceSummary(
        id=d.id,
        hostname=d.hostname,
        serial=d.serial,
        type=d.type,  # type: ignore[arg-type]
        state=d.state,  # type: ignore[arg-type]
        online=lv.online,  # type: ignore[arg-type]
        internet=lv.internet,  # type: ignore[arg-type]
        internet_expected=internet_expected,
        health=health,  # type: ignore[arg-type]
        type_guess=d.type_guess if d.type_guess in DEVICE_TYPES else None,  # type: ignore[arg-type]
        type_guess_reason=d.type_guess_reason if d.type_guess in DEVICE_TYPES else None,
        branch_id=branch.id if branch else None,
        room_id=room.id if room else None,
        branch_name=branch.name if branch else None,
        room_name=room.name if room else None,
        primary_ip=d.primary_ip,
        os_name=(d.os or {}).get("name") or None,
        logged_in_user=lv.logged_in_user,
        uptime_seconds=lv.uptime_seconds,
        last_seen_at=lv.last_seen_at or d.last_seen_at,
        last_input_at=lv.last_input_at,
        rx_bps=lv.rx_bps,
        tx_bps=lv.tx_bps,
        sessions_count=sessions_count,
        # orbit.users count; an RDP server without it (older agent) falls back to its open RDP sessions.
        users_count=(
            sessions_count
            if lv.users_count is None and d.type == "rdp_server" and lv.online == "online"
            else lv.users_count
        ),
        guessed_kind=_guessed_kind(d),
        discovered_by=d.discovered_by if d.discovered_by in DISCOVERED_BY else "agent",  # type: ignore[arg-type]
        **_serves_fields(d),
    )


def _serves_fields(d: Device) -> dict[str, Any]:
    """Fields for "server serves a branch", plus the RDP-client placement flags (see rdp_clients.py)."""
    out: dict[str, Any] = {"rdp_multi_branch": multi_branch(d), "placement_note": placement_note(d)}
    if d.serves_branch_id is not None:
        sb, sr = d.serves_branch, d.serves_room
        out.update(
            serves_branch_id=d.serves_branch_id,
            serves_branch_name=sb.name if sb else None,
            serves_room_id=d.serves_room_id,
            serves_room_name=sr.name if sr else None,
        )
    return out


def _guessed_kind(d: Device) -> str | None:
    """Kind guessed by the network scan (stored in hardware["discovery"])."""
    if d.discovered_by != "scan" or not isinstance(d.hardware, dict):
        return None
    info = d.hardware.get("discovery")
    kind = info.get("kind") if isinstance(info, dict) else None
    return str(kind) if kind else None


def summaries(db: Session, provider: Provider, devices: list[Device]) -> list[tuple[Device, DeviceLive, DeviceSummary]]:
    live = fleet_live(db, provider, devices)
    counts = open_session_counts(db, [d.id for d in devices if d.type == "rdp_server"])
    index = load_index(db)
    out = []
    for d in devices:
        lv = live.get(d.id, DeviceLive())
        sc = sum(counts.get(d.id, {}).values()) if d.type == "rdp_server" else None
        out.append((d, lv, device_summary(d, lv, sc, internet_expected(d, index))))
    return out


def session_out(row: RdpSession) -> RdpSessionOut:
    client = row.client_device
    room = client.room if client else None
    return RdpSessionOut(
        id=row.id,
        server_id=row.server_id,
        server_name=row.server.hostname if row.server else "",
        session_id=row.session_id,
        username=row.username,
        state=row.state,  # type: ignore[arg-type]
        client_name=row.client_name,
        client_ip=row.client_ip,
        client_device_id=row.client_device_id,
        client_branch_name=room.branch.name if room else None,
        client_room_name=room.name if room else None,
        logon_at=row.logon_at,
        idle_seconds=row.idle_seconds,
        ended_at=row.ended_at,
        processes=[ProcessOut(**p) for p in (row.processes or [])],
    )


def session_query() -> Any:
    return select(RdpSession).options(
        selectinload(RdpSession.server),
        selectinload(RdpSession.client_device).joinedload(Device.room).joinedload(Room.branch),
    )


def session_scope_filter(scope: Scope) -> Any:
    """A session is visible when its RDP server or its client PC is in scope."""
    cond = scope.device_filter()
    if cond is None:
        return None
    visible = select(Device.id).where(cond)
    return RdpSession.server_id.in_(visible) | RdpSession.client_device_id.in_(visible)


def _safe_list(model: Any, rows: Any) -> list[Any]:
    out = []
    for r in rows or []:
        try:
            out.append(model.model_validate(r))
        except ValidationError:
            continue
    return out


def device_detail(db: Session, d: Device, summary: DeviceSummary) -> DeviceDetail:
    sq = session_query()
    if d.type == "rdp_server":
        sq = sq.where(RdpSession.server_id == d.id)
    else:
        sq = sq.where(RdpSession.client_device_id == d.id)
    rows = db.scalars(sq.where(RdpSession.ended_at.is_(None)).order_by(RdpSession.logon_at.desc())).all()
    history: list[RdpSession] = []
    if d.type != "rdp_server":
        history = list(
            db.scalars(
                session_query()
                .where(RdpSession.client_device_id == d.id, RdpSession.ended_at.is_not(None))
                .order_by(RdpSession.ended_at.desc(), RdpSession.id.desc())
                .limit(SESSION_HISTORY_LIMIT)
            ).all()
        )
    try:
        hardware = HardwareOut.model_validate(d.hardware or {})
    except ValidationError:
        hardware = HardwareOut()
    try:
        os_ = OsOut.model_validate(d.os or {})
    except ValidationError:
        os_ = OsOut()
    try:
        security = SecurityOut.model_validate(d.security or {})
    except ValidationError:
        security = SecurityOut()
    rdp_address = d.rdp_address
    # Windows Server desktops (shared_pc) take several RDP users, so RDP doesn't log anyone off there.
    if rdp_address is None and d.type in ("server", "rdp_server", "shared_pc"):
        rdp_address = d.primary_ip
    open_ports = _safe_list(PortOut, d.open_ports)
    port_dicts = [p.model_dump() for p in open_ports]
    return DeviceDetail(
        **summary.model_dump(),
        hardware=hardware,
        os=os_,
        ips=_safe_list(IpOut, d.ips),
        open_ports=open_ports,
        software=_safe_list(SoftwareOut, d.software),
        security=security,
        risky_ports=_safe_list(RiskyPortOut, risk.risky_ports(port_dicts, d.type)),
        security_issues=_safe_list(
            SecurityIssueOut,
            risk.security_issues(d.type, port_dicts, security.model_dump(), hardware.model_dump(), utcnow()),
        ),
        sessions=[session_out(r) for r in rows],
        session_history=[session_out(r) for r in history],
        last_logons=[
            logon_out(r)
            for r in db.scalars(
                logon_query()
                .where(LogonEvent.device_id == d.id)
                .order_by(LogonEvent.at.desc(), LogonEvent.id.desc())
                .limit(10)
            ).all()
        ],
        remote=RemoteOut(mesh_node_id=d.mesh_node_id, rdp_address=rdp_address),
        zabbix_host_id=d.zabbix_host_id,
        agent_version=d.agent_version,
        notes=d.notes,
    )


def line_out(ln: Line, lv: LineLive | None, now: datetime | None = None) -> LineOut:
    lv = lv or LineLive()
    now = now or utcnow()
    kind = "internet" if ln.kind == "leased" else ln.kind
    extra: dict[str, Any] = {}
    if kind == exl.KIND:
        mh = exl.market(ln)
        extra = {
            "member": ln.member,
            "segments": exl.segments(ln),
            "check_method": exl.check_method(ln),
            "check_device_id": ln.check_device_id,
            "check_device_name": ln.check_device.hostname if ln.check_device is not None else None,
            "probe_ips": list(ln.probe_ips or []),
            "latency_threshold_ms": exl.threshold_ms(ln),
            "market_hours": MarketHoursModel(**mh.as_dict()),
            "market_hours_custom": bool(ln.market_hours),
            "market_open": mhours.is_open(mh, now),
            "pair_group": exl.group_key(ln),
            "pair_role": ln.pair_role if ln.pair_role in ("primary", "backup") else None,
            "probe_checks": [
                ProbeCheckOut(
                    ip=p.ip, ok=p.ok, latency_ms=p.latency_ms, max_ms=p.max_ms, loss_pct=p.loss_pct, source=p.source
                )  # type: ignore[arg-type]
                for p in lv.probe_checks
            ],
            "market_uptime_today_pct": lv.market_uptime_today_pct,
            "market_uptime_30d_pct": lv.market_uptime_30d_pct,
        }
    return LineOut(
        id=ln.id,
        name=ln.name,
        kind=kind,  # type: ignore[arg-type]
        isp=ln.isp,
        circuit_id=ln.circuit_id,
        speed_mbps=ln.speed_mbps,
        branch_id=ln.branch_id,
        branch_name=ln.branch.name if ln.branch else None,
        gateway_ip=ln.gateway_ip,
        static_ips=list(ln.static_ips or []),
        firewall_id=ln.firewall_id,
        firewall_port=ln.firewall_port,
        support_phone=ln.support_phone,
        state=lv.state,  # type: ignore[arg-type]
        latency_ms=lv.latency_ms,
        loss_pct=lv.loss_pct,
        rx_bps=lv.rx_bps,
        tx_bps=lv.tx_bps,
        inside_ok=lv.inside_ok,
        outside_ok=lv.outside_ok,
        static_ip_checks=[
            StaticIpCheckOut(ip=c.ip, outside_ok=c.outside_ok, latency_ms=c.latency_ms) for c in lv.static_ip_checks
        ],
        uptime_pct_30d=lv.uptime_pct_30d,
        last_change_at=ln.last_change_at,
        **extra,
    )


def line_pairs(lines: list[Line], live: dict[int, LineLive], now: datetime | None = None) -> list[LinePairOut]:
    """Redundant groups of the exchange lines in `lines` (see app/exchange_lines.py)."""
    now = now or utcnow()
    states = {ln.id: live[ln.id].state if ln.id in live else "unknown" for ln in lines}
    return [
        LinePairOut(
            group=p.group,
            member=p.member,
            segments=p.segments,  # type: ignore[arg-type]
            label=p.label,
            state=p.state,  # type: ignore[arg-type]
            title=p.title,
            line_ids=p.line_ids,
            market_open=p.market_open,
        )
        for p in exl.pair_statuses(lines, states, now)
    ]


def firewall_out(fw: Firewall, fl: FirewallLive | None) -> FirewallOut:
    fl = fl or FirewallLive()
    return FirewallOut(
        id=fw.id,
        name=fw.name,
        brand=fw.brand,  # type: ignore[arg-type]
        model=fw.model,
        mgmt_ip=fw.mgmt_ip,
        branch_id=fw.branch_id,
        branch_name=fw.branch.name if fw.branch else None,
        firmware=fl.firmware or fw.firmware,
        health=fl.health,  # type: ignore[arg-type]
        online=fl.online,  # type: ignore[arg-type]
        cpu_pct=fl.cpu_pct,
        mem_pct=fl.mem_pct,
        sessions=fl.sessions,
        uptime_seconds=fl.uptime_seconds,
        wan=[WanOut(name=w.name, line_id=w.line_id, state=w.state, rx_bps=w.rx_bps, tx_bps=w.tx_bps) for w in fl.wan],  # type: ignore[arg-type]
        vpn_tunnels=[VpnTunnelOut(name=str(t.get("name", "")), up=bool(t.get("up"))) for t in fl.vpn_tunnels],
        threats_24h=fl.threats_24h,
        api_connected=fl.api_connected,
        snmp_connected=fl.snmp_connected,
        snmp_saved=fw.snmp_secret is not None,
        api_saved=fw.api_token_secret is not None,
    )
