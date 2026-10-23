"""Dashboard overview counts."""

from __future__ import annotations

from collections import Counter
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import orbit_server
from ..deps import DbDep, ProviderDep, ScopeDep, SettingsDep, SuperAdminDep, UserDep
from ..live import ensure_fresh
from ..models import Branch, Device, Event, Firewall, Line, RdpSession, Room
from ..net_purpose import effective_internet, expected_map
from ..providers.base import DeviceLive, LineLive
from ..rdp_clients import fleet_live, replaced_by
from ..schemas import (
    BranchCount,
    EventOut,
    FirewallsCount,
    InternetCount,
    LinesCount,
    LinesCountPart,
    OverviewOut,
    RdpCount,
    SystemsCount,
)
from ..scope import Scope
from ..timeutil import utcnow
from ..views import device_list_query, hosting_server_ids, is_session_host, session_scope_filter

router = APIRouter(tags=["overview"])

Level = Literal["ok", "amber", "red", "unknown"]
SYSTEM_TYPES =("pc", "server", "rdp_server", "shared_pc", "rdp_client")


def visible_events(db: Session, scope: Scope, limit: int = 20) -> list[Event]:
    q = select(Event).order_by(Event.at.desc(), Event.id.desc())
    if not scope.all:
        dev_cond = scope.device_filter()
        visible_devices = select(Device.id).where(dev_cond) if dev_cond is not None else select(Device.id)
        branch_ids = list(scope.branch_ids | scope.room_branch_ids)
        conds = [
            Event.device_id.in_(visible_devices),
            Event.line_id.in_(select(Line.id).where(Line.branch_id.in_(branch_ids))),
            Event.firewall_id.in_(select(Firewall.id).where(Firewall.branch_id.in_(branch_ids))),
        ]
        if scope.room_ids or scope.branch_ids:
            conds.append(
                Event.room_id.in_(scope.room_ids)
                | Event.room_id.in_(select(Room.id).where(Room.branch_id.in_(scope.branch_ids)))
            )
        q = q.where(or_(*conds))
    return list(db.scalars(q.limit(limit)).all())


def _line_counts(lines: list[Line], live: dict[int, LineLive]) -> LinesCountPart:
    states = Counter(live[ln.id].state if ln.id in live else "unknown" for ln in lines)
    return LinesCountPart(
        total=len(lines), up=states.get("up", 0), degraded=states.get("degraded", 0), down=states.get("down", 0)
    )


@router.get("/overview", response_model=OverviewOut)
def overview(request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, _: UserDep) -> OverviewOut:
    ensure_fresh(request, db)
    q = device_list_query().where(Device.state != "retired")
    cond = scope.device_filter()
    if cond is not None:
        q = q.where(cond)
    devices = list(db.scalars(q).unique().all())
    live = fleet_live(db, provider, devices)  # agentless RDP clients: online in a session, else unknown

    approved = [d for d in devices if d.state == "approved"]
    systems = [d for d in approved if d.type in SYSTEM_TYPES]
    # RDP hosts: rack RDP servers, shared PCs, and PCs / servers that host sessions from other machines now.
    hosting = hosting_server_ids(db)
    rdp = [d for d in approved if is_session_host(d, hosting)]

    def online_count(ds: list[Device]) -> int:
        return sum(1 for d in ds if live.get(d.id, DeviceLive()).online == "online")

    def offline_count(ds: list[Device]) -> int:
        return sum(1 for d in ds if live.get(d.id, DeviceLive()).online == "offline")

    sq = select(RdpSession.state, func.count()).where(RdpSession.ended_at.is_(None)).group_by(RdpSession.state)
    sf = session_scope_filter(scope)
    if sf is not None:
        sq = sq.where(sf)
    sess = dict(db.execute(sq).tuples().all())

    # "LAN only" on a trading-only device is normal: counted apart, never as a warning.
    expected = expected_map(db, systems)
    inet = Counter(effective_internet(live.get(d.id, DeviceLive()).internet, expected[d.id]) for d in systems)

    lines = [ln for ln in db.scalars(select(Line)).all() if scope.sees_branch(ln.branch_id)]
    line_live = provider.line_live(lines)
    lstates = Counter(line_live[ln.id].state if ln.id in line_live else "unknown" for ln in lines)

    fws = [f for f in db.scalars(select(Firewall)).all() if scope.sees_branch(f.branch_id)]
    all_lines = list(db.scalars(select(Line)).all())
    fw_live = provider.firewall_live(fws, all_lines)
    fstates = Counter(fw_live[f.id].health if f.id in fw_live else "unknown" for f in fws)

    pending = [d for d in devices if d.state == "pending"]

    branches = []
    for b in db.scalars(select(Branch).order_by(Branch.is_head_office.desc(), Branch.code)).all():
        if not scope.sees_branch(b.id):
            continue
        in_branch = [d for d in approved if d.room is not None and d.room.branch_id == b.id]
        branches.append(
            BranchCount(id=b.id, name=b.name, code=b.code, online=online_count(in_branch), total=len(in_branch))
        )

    return OverviewOut(
        as_of=utcnow(),
        systems=SystemsCount(total=len(systems), online=online_count(systems), offline=offline_count(systems)),
        rdp_servers=RdpCount(
            total=len(rdp),
            online=online_count(rdp),
            offline=offline_count(rdp),
            sessions_active=sess.get("active", 0),
            sessions_idle=sess.get("idle", 0),
            sessions_disconnected=sess.get("disconnected", 0),
            hosts_by_type=dict(Counter(d.type for d in rdp)),
        ),
        internet=InternetCount(
            internet_ok=inet.get("internet_ok", 0),
            lan_only=inet.get("lan_only", 0),
            offline=inet.get("offline", 0),
            unknown=inet.get("unknown", 0),
            lan_only_expected=inet.get("lan_only_expected", 0),
        ),
        lines=LinesCount(
            total=len(lines),
            up=lstates.get("up", 0),
            degraded=lstates.get("degraded", 0),
            down=lstates.get("down", 0),
            exchange=_line_counts([ln for ln in lines if ln.kind == "exchange"], line_live),
            internet=_line_counts([ln for ln in lines if ln.kind != "exchange"], line_live),
        ),
        firewalls=FirewallsCount(
            total=len(fws),
            ok=fstates.get("ok", 0),
            warning=fstates.get("warning", 0),
            critical=fstates.get("critical", 0),
            unknown=fstates.get("unknown", 0),
        ),
        # "Asked to join": PCs that asked themselves (agent, Orbit Setup, PC Helper). RDP-only records counted apart.
        pending_devices=sum(1 for d in pending if d.type != "unknown" and d.discovered_by != "rdp"),
        rdp_pending_devices=sum(1 for d in pending if d.type != "unknown" and d.discovered_by == "rdp"),
        unknown_devices=sum(1 for d in pending if d.type == "unknown"),
        branches=branches,
        recent_events=events_out(db, scope, visible_events(db, scope)),
    )


class VmOut(BaseModel):
    cpu_percent: float | None
    cpus: int | None
    ram_used_gb: float | None
    ram_total_gb: float | None
    ram_percent: float | None
    disk_used_gb: float | None
    disk_total_gb: float | None
    disk_free_percent: float | None
    cpu_level: Level
    ram_level: Level
    disk_level: Level


class DatabaseOut(BaseModel):
    name: str
    size_mb: float


class DriveOut(BaseModel):
    name: str
    free_gb: float
    total_gb: float
    level: Level


class HostOut(BaseModel):
    device_id: int | None
    hostname: str | None
    drives: list[DriveOut]


class OrbitServerOut(BaseModel):
    as_of: str
    level: Level
    vm: VmOut
    databases: list[DatabaseOut]
    host: HostOut


@router.get("/overview/orbit-server", response_model=OrbitServerOut)
def orbit_server_card(db: DbDep, settings: SettingsDep, _: SuperAdminDep) -> OrbitServerOut:
    """The Orbit server's own CPU, RAM, disk, database sizes and the host PC's drives (request 148); cached 60 s."""
    return OrbitServerOut(**orbit_server.snapshot(db, settings))


def events_out(db: Session, scope: Scope, events: list[Event]) -> list[EventOut]:
    """Events of an RDP-connected PC record that its agent device replaced link to that device instead.
    A "… waiting for approval" event whose device was approved (or retired) since gets that as its outcome;
    the stored event itself is history and stays as it was."""
    ids = [e.device_id for e in events if e.device_id is not None]
    moved = replaced_by(db, ids)
    states = dict(db.execute(select(Device.id, Device.state).where(Device.id.in_(ids))).tuples().all()) if ids else {}
    out = []
    for e in events:
        item = EventOut.model_validate(e)
        new = moved.get(e.device_id) if e.device_id is not None else None
        if new is not None and new.state != "retired" and scope.sees_device(new):
            item.device_id = new.id
        if e.kind == "new_device" and "waiting for approval" in e.title and e.device_id is not None:
            state = new.state if new is not None else states.get(e.device_id)
            item.outcome = {"approved": "approved", "retired": "retired"}.get(state or "")
        out.append(item)
    return out
