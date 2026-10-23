"""Builders that turn ORM rows + live data into contract response models."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, get_args

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer, joinedload, selectinload

from . import agent_updates as au
from . import exchange_lines as exl
from . import linux as linux_os
from . import market_hours as mhours
from . import remote_link, risk
from .data_usage import attach_totals as attach_data_totals
from .device_categories import ref as category_ref
from .device_identity import copy_notes
from .logons import logon_query, logons_out, visible_conditions
from . import pc_specs
from .antivirus_guides import assess as av_assess
from .antivirus_guides import list_brief as av_list_brief
from .models import AgentUpdateStatus, Device, Firewall, Line, LogonEvent, RdpSession, Room
from .net_purpose import internet_expected, load_index
from .pc_user import pc_user_name
from .providers.base import DeviceLive, FirewallLive, LineLive, Provider
from .rdp_clients import ClientIp, carried_rooms, client_ips, fleet_live, multi_branch, placement_note
from .remote import mesh_link
from .schemas import (
    AntivirusBriefOut,
    AvRiskOut,
    DeviceDetail,
    DeviceSummary,
    DeviceType,
    FirewallOut,
    HardwareOut,
    IpOut,
    LineOut,
    LinePairOut,
    LogonEventOut,
    MarketHoursModel,
    OrbitDoctorOut,
    OsOut,
    PortOut,
    ProbeCheckOut,
    ProcessOut,
    RdpSessionOut,
    RemoteOut,
    RiskyPortOut,
    RiskySoftwareOut,
    SecurityIssueOut,
    SecurityOut,
    SoftwareOut,
    StaticIpCheckOut,
    VpnTunnelOut,
    WanOut,
    WindowsActivationDetailOut,
    WindowsActivationOut,
)
from .scope import Scope
from .setup import consent_of, enrollment_info, requested_rooms
from .timeutil import as_utc, parse_ts, utcnow
from .type_guess import is_server_os

DISCOVERED_BY = ("agent", "scan", "manual", "rdp")
DEVICE_TYPES = frozenset(get_args(DeviceType))
SESSION_HISTORY_LIMIT = 20
# The Zabbix sync's device key for an agent whose first inventory hasn't arrived yet (providers/zabbix.py sync_hosts).
PLACEHOLDER_KEY = "ZABBIX-"
FIRST_REPORT_NOTE = "Waiting for the PC's first report (usually 1 to 5 minutes): approve it once its details show"
# After this long without a first report the Pending row says so, with the likely reason (live 23 Oct 2026).
FIRST_REPORT_LATE = timedelta(minutes=15)


def wait_words(minutes: int) -> str:
    """ "20 minutes", "1 hour", "3 hours", "2 days"."""
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{hours // 24} days"


def late_first_report_note(minutes: int) -> str:
    return f"No report from this PC in {wait_words(minutes)}."


def _approved_namesakes(db: Session, devices: list[Device]) -> dict[str, Device]:
    """Lower-case hostname -> the approved device with that name (the oldest), for the given pending devices."""
    names = {d.hostname.lower() for d in devices if d.hostname}
    if not names:
        return {}
    out: dict[str, Device] = {}
    rows = db.scalars(
        select(Device).where(func.lower(Device.hostname).in_(names), Device.state == "approved").order_by(Device.id)
    ).all()
    for d in rows:
        out.setdefault(d.hostname.lower(), d)
    return out


def device_query() -> Any:
    return select(Device).options(joinedload(Device.room).joinedload(Room.branch), joinedload(Device.category))


# A real PC reports about 100 installed programs and 40 open ports: most of a device row. Only the device page, the
# Security page and the compliance report read them, so the lists (polled every 30 s) leave them out.
LIST_DEFER = (defer(Device.software), defer(Device.open_ports))


def device_list_query() -> Any:
    """device_query without the installed programs and open ports (for lists that never show them)."""
    return device_query().options(*LIST_DEFER)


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


# ---- RDP hosts: the machines people work on over Remote Desktop --------------------------------------------
# Rack RDP servers and shared PCs always are; a PC or server is while someone from another machine is connected
# to it (live.sync_sessions keeps its RDP session rows open only then).
SESSION_HOST_TYPES = ("rdp_server", "shared_pc")
HOSTING_TYPES = ("pc", "server")


def hosting_server_ids(db: Session, ids: list[int] | None = None) -> set[int]:
    """Devices that have open (live) RDP sessions on them; limited to `ids` when given."""
    q = select(RdpSession.server_id).where(RdpSession.ended_at.is_(None)).distinct()
    if ids is not None:
        if not ids:
            return set()
        q = q.where(RdpSession.server_id.in_(ids))
    return set(db.scalars(q).all())


def is_session_host(d: Device, hosting: set[int]) -> bool:
    """An approved RDP server or shared PC, or a PC / server that hosts sessions from other machines right now."""
    if d.state != "approved":
        return False
    return d.type in SESSION_HOST_TYPES or (d.type in HOSTING_TYPES and d.id in hosting)


def risk_device_type(d: Device, hosting: set[int]) -> str:
    """The device type the port/security rules use. A PC that hosts other people's RDP sessions gets the Shared PC
    rules: Remote Desktop is expected there, and advice to turn it off would cut those users off."""
    if d.type == "pc" and is_session_host(d, hosting):
        return "shared_pc"
    return d.type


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
        monitoring_missing=lv.monitoring_missing,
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
        os_family=linux_os.family_of(d),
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
        discovery_listed_at=_listed_at(d),
        discovered_by=d.discovered_by if d.discovered_by in DISCOVERED_BY else "agent",  # type: ignore[arg-type]
        # Phase 2b: Orbit Setup's details and the one-time consent (app/setup.py).
        alias=d.alias,
        assigned_user=d.assigned_user,
        user_name=pc_user_name(d.assigned_user, lv.logged_in_user),
        department=d.department,
        asset_tag=d.asset_tag,
        consent=consent_of(d),
        category=category_ref(d.category),
        monitors_count=monitors_count(d.hardware, lv.screens_max),
        **_serves_fields(d),
        **_inventory_fields(d),
    )


def monitors_count(hardware: Any, screens_max: int | None) -> int | None:
    """Connected monitors: the EDID list of orbit.inventory when it has entries, else the most screens any session
    reports, else None (unknown). An empty EDID list (a VM, an RDP-only box) falls back to the sessions' screens."""
    mons = hardware.get("monitors") if isinstance(hardware, dict) else None
    edid = sum(1 for m in mons if isinstance(m, dict)) if isinstance(mons, list) else 0
    if edid > 0:
        return edid
    return screens_max if screens_max is not None and screens_max > 0 else None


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


def _listed_at(d: Device) -> datetime | None:
    """Scan-found devices: the last scan that still listed it ("last_found_at" in hardware["discovery"]). A PC's
    neighbour table keeps an old ("stale") entry for days, so this can be much newer than last_seen_at, which only
    moves when a PC confirms the device answered."""
    if d.discovered_by != "scan" or not isinstance(d.hardware, dict):
        return None
    info = d.hardware.get("discovery")
    value = info.get("last_found_at") if isinstance(info, dict) else None
    return parse_ts(value) if isinstance(value, str) else None


# Firmware filler values that mean "not set" (cheap boards), e.g. "To Be Filled By O.E.M.", "System Product Name".
_HW_PLACEHOLDER = re.compile(
    r"^(default string|to be filled by o\.?e\.?m\.?|system manufacturer|system product name|system version"
    r"|not applicable|not specified|none|n/?a|o\.?e\.?m\.?|x+|\.+|0+|-+)$",
    re.IGNORECASE,
)


def _clean_text(value: Any) -> str | None:
    t = str(value or "").replace("\x00", "").strip()
    return t[:160] or None


def _hw_text(value: Any) -> str | None:
    t = _clean_text(value)
    return t if t and not _HW_PLACEHOLDER.match(t) else None


def _num_or_none(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return round(v, 1) if v > 0 else None


def reports_windows_state(d: Device) -> bool:
    """Windows devices that run the Orbit agent: they report antivirus and Windows activation (same device set as
    the Security page, any state). Devices seen only via RDP, found by the scan or added by hand report nothing, and
    Linux devices (app/linux.py) have neither."""
    return d.type in risk.AGENT_TYPES and d.discovered_by not in ("rdp", "scan", "manual") and not linux_os.is_linux(d)


def activation_raw(d: Device) -> dict[str, Any] | None:
    """The stored orbit.inventory windows_activation (Device.os["windows_activation"]), or None."""
    raw = d.os.get("windows_activation") if isinstance(d.os, dict) else None
    return raw if isinstance(raw, dict) else None


def activation_detail(d: Device) -> WindowsActivationDetailOut | None:
    raw = activation_raw(d)
    if raw is None or not reports_windows_state(d):
        return None
    status = raw.get("status") if raw.get("status") in risk.ACTIVATION_STATUSES else "unknown"
    code = raw.get("status_code")
    return WindowsActivationDetailOut(
        status=status,
        channel=_clean_text(raw.get("channel")),
        status_code=code if isinstance(code, int) and not isinstance(code, bool) else None,
        product=_clean_text(raw.get("product")),
        partial_key=raw.get("partial_key") if isinstance(raw.get("partial_key"), str) else None,
    )


def _inventory_fields(d: Device) -> dict[str, Any]:
    """The device list's optional columns: brand, model, CPU, RAM, storage, antivirus, Windows activation."""
    hw = d.hardware if isinstance(d.hardware, dict) else {}
    disks = [x for x in hw.get("disks") or [] if isinstance(x, dict) and _num_or_none(x.get("size_gb"))]
    out: dict[str, Any] = {
        "manufacturer": _hw_text(hw.get("manufacturer")),
        "model": _hw_text(hw.get("model")),
        "cpu": _hw_text(hw.get("cpu")),
        "ram_gb": _num_or_none(hw.get("ram_gb")),
        "storage_total_gb": round(sum(float(x["size_gb"]) for x in disks), 1) if disks else None,
        "storage_free_gb": round(sum(_num_or_none(x.get("free_gb")) or 0.0 for x in disks), 1) if disks else None,
    }
    machine = " ".join(t for t in (_hw_text(hw.get("manufacturer")), _hw_text(hw.get("model"))) if t)
    out["specs"] = pc_specs.build(hw, d.os, machine or None)
    if reports_windows_state(d):
        av = d.security.get("antivirus") if isinstance(d.security, dict) else None
        av_name, av_risk = av_list_brief(d)
        out["antivirus"] = AntivirusBriefOut(
            state=risk.antivirus_state(d.security),
            name=_clean_text(av_name or (av.get("name") if isinstance(av, dict) else None)),
            risk=av_risk,  # type: ignore[arg-type]
        )
        wa = activation_detail(d)
        out["windows_activation"] = WindowsActivationOut(status=wa.status, channel=wa.channel) if wa else None
    return out


def summaries(db: Session, provider: Provider, devices: list[Device]) -> list[tuple[Device, DeviceLive, DeviceSummary]]:
    live = fleet_live(db, provider, devices)
    counts = open_session_counts(db, [d.id for d in devices if d.type in SESSION_HOST_TYPES + HOSTING_TYPES])
    index = load_index(db)
    carried = carried_rooms(db, devices)  # pending agent PCs that replaced a placed RDP-only record
    requested = requested_rooms(db, devices)  # pending PCs that asked for a room in Orbit Setup (wins over carried)
    copies = copy_notes(db, devices)  # pending PCs whose agent says they are a copy of another PC (wins over all)
    reported = au.reported_versions(db, [d.id for d in devices])  # the updaters' versions (one query)
    now = utcnow()
    waiting = [
        d
        for d in devices
        if d.state == "pending" and d.discovered_by == "agent" and d.device_key.startswith(PLACEHOLDER_KEY)
    ]
    late = [d for d in waiting if d.created_at is not None and now - as_utc(d.created_at) >= FIRST_REPORT_LATE]
    namesakes = _approved_namesakes(db, late)
    waiting_ids, late_ids = {d.id for d in waiting}, {d.id for d in late}
    out = []
    for d in devices:
        lv = live.get(d.id, DeviceLive())
        # Open RDP sessions on it: RDP servers and shared PCs always (0 = none), a PC / server only while it hosts some.
        sc = sum(counts.get(d.id, {}).values()) if is_session_host(d, set(counts)) else None
        s = device_summary(d, lv, sc, internet_expected(d, index))
        s.agent_version = au.agent_version_of(d, reported.get(d.id))
        if d.id in copies:
            # "Copy of <original>? ...": no room is suggested, an admin looks at it first.
            s.suggested_room_id, s.placement_note = None, copies[d.id]
        elif d.id in requested:
            s.suggested_room_id, s.placement_note = requested[d.id]
        elif d.id in carried:
            s.suggested_room_id, s.placement_note = carried[d.id]
        elif d.id in late_ids:
            # 15+ minutes and still no first report: say so; an approved device with the same name means this is
            # most likely the old Zabbix host it left behind (live 23 Oct 2026). The page shows the likely reason.
            minutes = int((now - as_utc(d.created_at)).total_seconds() // 60)
            s.placement_note = late_first_report_note(minutes)
            s.first_report_wait_minutes = minutes
            twin = namesakes.get(d.hostname.lower())
            if twin is not None and twin.id != d.id:
                s.leftover_of_id, s.leftover_of_name = twin.id, twin.alias or twin.hostname
        elif d.id in waiting_ids:
            # Its agent registered but its first inventory hasn't come yet (lab: 1-5 minutes): details from Orbit
            # Setup, the hardware and the OS follow it.
            s.placement_note = FIRST_REPORT_NOTE
        out.append((d, lv, s))
    attach_data_totals(db, provider, out)  # data_today / data_7d / data_30d: stored daily totals, one query
    return out


def session_out(row: RdpSession, ip: ClientIp | None = None) -> RdpSessionOut:
    """One session; `ip` = its client's address from rdp_clients.client_ips (sessions_out works it out for a list)."""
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
        client_ip=ip.ip if ip is not None else row.client_ip,
        client_ip_reported=ip.reported if ip is not None else None,
        client_device_id=row.client_device_id,
        client_user_name=pc_user_name(client.assigned_user) if client else None,
        client_branch_name=room.branch.name if room else None,
        client_room_name=room.name if room else None,
        logon_at=row.logon_at,
        connect_at=row.connect_at,
        disconnect_at=row.disconnect_at,
        last_input_at=row.last_input_at,
        idle_seconds=row.idle_seconds,
        ended_at=row.ended_at,
        processes=[ProcessOut(**p) for p in (row.processes or [])],
    )


def sessions_out(db: Session, rows: list[RdpSession]) -> list[RdpSessionOut]:
    """Sessions with their client's address worked out once for the whole list (a few queries, not one per row)."""
    return [session_out(r, ip) for r, ip in zip(rows, client_ips(db, rows), strict=True)]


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


def _last_logons(db: Session, device_id: int) -> list[LogonEventOut]:
    conds = [LogonEvent.device_id == device_id]
    rows = db.scalars(
        logon_query()
        .where(*conds, *visible_conditions(db))
        .order_by(LogonEvent.at.desc(), LogonEvent.id.desc())
        .limit(10)
    ).all()
    return logons_out(db, rows)


def device_detail(db: Session, d: Device, summary: DeviceSummary) -> DeviceDetail:
    # Sessions on this machine (an RDP host) and sessions this PC opened on other machines, live and ended.
    mine = (RdpSession.server_id == d.id) | (RdpSession.client_device_id == d.id)
    rows = db.scalars(
        session_query().where(mine, RdpSession.ended_at.is_(None)).order_by(RdpSession.logon_at.desc())
    ).all()
    history = list(
        db.scalars(
            session_query()
            .where(mine, RdpSession.ended_at.is_not(None))
            .order_by(RdpSession.ended_at.desc(), RdpSession.id.desc())
            .limit(SESSION_HISTORY_LIMIT)
        ).all()
    )
    all_sessions = sessions_out(db, [*rows, *history])  # live first, then the ended ones
    session_host = is_session_host(d, {r.server_id for r in rows})
    rtype = risk_device_type(d, {r.server_id for r in rows})
    try:
        hardware = HardwareOut.model_validate(d.hardware or {})
    except ValidationError:
        hardware = HardwareOut()
    try:
        os_ = OsOut.model_validate(d.os or {})
    except ValidationError:
        os_ = OsOut()
    doc = (d.hardware or {}).get("doctor") if isinstance(d.hardware, dict) else None
    try:
        doctor = OrbitDoctorOut.model_validate(doc) if isinstance(doc, dict) else None
    except ValidationError:
        doctor = None
    try:
        security = SecurityOut.model_validate(d.security or {})
    except ValidationError:
        security = SecurityOut()
    rdp_address = d.rdp_address
    # Windows Server desktops (shared_pc) take several RDP users, so RDP doesn't log anyone off there. The same holds
    # for a "PC" that runs Windows Server and hosts other people's sessions (a shared PC not re-typed yet).
    raw_os = d.os if isinstance(d.os, dict) else {}
    server_os = is_server_os(str(raw_os.get("name") or ""), str(raw_os.get("product_type") or ""))
    # A Linux server has no Remote Desktop: its way in is MeshCentral's desktop / terminal (Remote button).
    linux = linux_os.is_linux(d)
    if (
        rdp_address is None
        and not linux
        and (d.type in ("server", "rdp_server", "shared_pc") or (session_host and server_os))
    ):
        rdp_address = d.primary_ip
    open_ports = _safe_list(PortOut, d.open_ports)
    port_dicts = [p.model_dump() for p in open_ports]
    activation = activation_detail(d)
    software = _safe_list(SoftwareOut, d.software)
    software_dicts = [s.model_dump() for s in software]
    ups = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
    try:
        raw_av = av_assess(d, ups.status if ups else None, ups.error if ups else None)
        av_risk = AvRiskOut.model_validate(raw_av) if raw_av else None
    except ValidationError:
        av_risk = None
    return DeviceDetail(
        av_risk=av_risk,
        **summary.model_dump(exclude={"windows_activation", "agent_version"}),
        windows_activation=activation,
        hardware=hardware,
        os=os_,
        ips=_safe_list(IpOut, d.ips),
        open_ports=open_ports,
        software=software,
        security=security,
        risky_ports=_safe_list(RiskyPortOut, risk.risky_ports(port_dicts, rtype)),
        risky_software=_safe_list(RiskySoftwareOut, risk.risky_software(software_dicts)),
        security_issues=_safe_list(
            SecurityIssueOut,
            risk.security_issues(
                rtype,
                port_dicts,
                security.model_dump(),
                hardware.model_dump(),
                utcnow(),
                activation.model_dump() if activation else None,
                software=software_dicts,
                linux=linux,
            ),
        ),
        sessions=all_sessions[: len(rows)],
        session_history=all_sessions[len(rows) :],
        session_host=session_host,
        last_logons=_last_logons(db, d.id),
        remote=RemoteOut(mesh_node_id=d.mesh_node_id, rdp_address=rdp_address, mesh=mesh_link(db, d)),
        remote_link=remote_link.link_state(db, d, with_repair=True),
        zabbix_host_id=d.zabbix_host_id,
        agent_version=au.agent_version_for(db, d),  # the newest of Zabbix inventory and the updater's report
        notes=d.notes,
        enrollment=enrollment_info(db, d),
        orbit_doctor=doctor,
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
        snmp_error=None if fl.snmp_connected else fl.snmp_error,
        api_error=None if fl.api_connected else fl.api_error,
    )
