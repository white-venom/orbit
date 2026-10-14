"""Phase 2b API: install pending Windows updates on PCs (app/windows_updates.py).

- GET  /windows-updates   the PCs and servers the user may update, with the Windows Update status their agent reports
                          (pending count, last install), whether they are on a trading network, and the market now
- POST /windows-updates   {device_ids?, branch_ids?, room_ids?, scope: "all"|"security", restart_after?, force?}
                          -> a "windows.update" job

Right: updates.install ("restart after install" also needs power.control). Control guard rails (approved, manage
scope, step-up last). Trading PCs are refused during market hours unless a super admin forces it; one audit entry per
PC with the result (ok / refused), the scope and the force.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import messages as targets
from .. import reports
from .. import windows_updates as core
from ..app_settings import get_setting
from ..control import MAX_BULK_DEVICES, BulkControl, record_control, require_bulk_control
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import forbidden
from ..jobs import create_job
from ..linux import is_linux
from ..models import Device, MeshNode
from ..net_purpose import load_index
from ..pc_user import pc_user_name
from ..permissions import has_permission
from ..power import on_trading_network
from ..timeutil import Ts
from ..views import device_query
from .jobs import JobOut, job_out

router = APIRouter(tags=["updates"])
RunDep = Annotated[BulkControl, Depends(require_bulk_control("updates.install", core.KIND))]


class UpdateDeviceOut(BaseModel):
    id: int
    hostname: str
    alias: str | None
    user_name: str | None = None  # the person at the PC (request 103)
    type: str
    branch_id: int | None
    branch_name: str | None
    room_id: int | None
    room_name: str | None
    pending: int | None  # the agent's last Windows Update scan; null = not reported
    last_installed_at: Ts | None
    state: Literal["up_to_date", "pending", "overdue", "unknown"]  # overdue: 10+ pending or none in 30 days
    linked: bool  # its agent reported a MeshCentral id (nothing runs without it)
    online: bool | None  # MeshCentral agent connected now (None: no link)
    pc_online: bool | None = None  # the PC by the monitoring: True on, False off, None unknown
    trading: bool  # has an address on a trading network
    refusal: str | None  # why the market-hours rule refuses it right now


class MarketOut(BaseModel):
    open: bool
    segments: list[str]
    until: str | None  # "23:30" IST


class UpdateCounts(BaseModel):
    pending: int = 0
    overdue: int = 0
    up_to_date: int = 0
    unknown: int = 0


class UpdatesPageOut(BaseModel):
    as_of: Ts
    items: list[UpdateDeviceOut]
    totals: UpdateCounts
    market: MarketOut
    guard: bool  # the market-hours rule is on (setting updates.market_hours_guard)
    can_force: bool  # super admin
    can_restart: bool  # power.control: "Restart after install" is allowed


class UpdateRunIn(BaseModel):
    device_ids: list[int] = Field(default_factory=list, max_length=MAX_BULK_DEVICES)
    branch_ids: list[int] = Field(default_factory=list, max_length=targets.MAX_BRANCHES)
    room_ids: list[int] = Field(default_factory=list, max_length=targets.MAX_ROOMS)
    scope: core.UpdateScope = "all"
    restart_after: bool = False
    force: bool = False


@router.get("/windows-updates", response_model=UpdatesPageOut)
def windows_updates_page(db: DbDep, user: UserDep, scope: ScopeDep) -> UpdatesPageOut:
    if not has_permission(user, "updates.install"):
        raise forbidden("Missing permission: updates.install")
    now = core.utcnow()  # the module's clock (the market-hours rule uses it too)
    q = device_query().where(
        Device.state == "approved", Device.type.in_(targets.TARGET_TYPES), Device.discovered_by == "agent"
    )
    mf = scope.manage_filter()
    if mf is not None:
        q = q.where(mf)
    # Linux devices have no Windows Update (their package updates are on the Security page; app/linux.py).
    devices = [d for d in db.scalars(q.order_by(Device.hostname)).unique() if not is_linux(d)]
    nodes = [d.mesh_node_id for d in devices if d.mesh_node_id]
    online: dict[str, bool] = {}
    for i in range(0, len(nodes), 500):
        online.update(
            {n.node_id: n.online for n in db.scalars(select(MeshNode).where(MeshNode.node_id.in_(nodes[i : i + 500])))}
        )
    guard = bool(get_setting(db, core.GUARD_SETTING))
    market = core.open_now(core.market_sessions(db), now)
    index = load_index(db)
    totals = UpdateCounts()
    items: list[UpdateDeviceOut] = []
    for d in devices:
        sec: dict[str, Any] = d.security if isinstance(d.security, dict) else {}
        wu = reports.updates_state(sec, now)  # the Security page's rule
        setattr(totals, wu["state"], getattr(totals, wu["state"]) + 1)
        trading = on_trading_network(d, index)
        room = d.room
        items.append(
            UpdateDeviceOut(
                id=d.id,
                hostname=d.hostname,
                alias=d.alias,
                user_name=pc_user_name(d.assigned_user),
                type=d.type,
                branch_id=room.branch_id if room else None,
                branch_name=room.branch.name if room else None,
                room_id=d.room_id,
                room_name=room.name if room else None,
                pending=wu["pending"],
                last_installed_at=wu["last_installed_at"],
                state=wu["state"],
                linked=bool(d.mesh_node_id),
                online=online.get(d.mesh_node_id, False) if d.mesh_node_id else None,
                pc_online={"online": True, "offline": False}.get(d.last_online_state or ""),
                trading=trading,
                refusal=core.refusal_text(d.type, market) if guard and market and trading else None,
            )
        )
    return UpdatesPageOut(
        as_of=now,
        items=items,
        totals=totals,
        market=MarketOut(
            open=market is not None, segments=market[0] if market else [], until=market[1] if market else None
        ),
        guard=guard,
        can_force=user.role == "super_admin",
        can_restart=has_permission(user, "power.control"),
    )


@router.post("/windows-updates", response_model=JobOut, status_code=201)
def run_windows_updates(body: UpdateRunIn, request: Request, db: DbDep, bulk: RunDep, scope: ScopeDep) -> JobOut:
    user = bulk.user
    ids = targets.resolve_targets(db, scope, body.device_ids, body.branch_ids, body.room_ids)
    devices = bulk.check(ids)
    if body.force and user.role != "super_admin":
        for d in devices:
            record_control(db, request, user, core.KIND, d, "refused", "force_not_allowed", commit=False)
        db.commit()
        raise forbidden(core.FORCE_DENIED)
    core.ensure_restart_right(user, body.restart_after)
    would = core.refusals(db, devices, forced=False, user=user)
    refused = {} if body.force else would
    params = core.job_params(db, devices, body.scope, body.restart_after)
    job = create_job(
        db,
        kind=core.KIND,
        title=core.job_title(devices, body.scope, body.restart_after),
        devices=devices,
        user=user,
        params=params,
        forced=body.force,
        refused=refused,
        commit=False,
    )
    base = {**core.audit_detail(params), "job_id": job.id}
    for d in devices:
        if d.id in refused:
            record_control(db, request, user, core.KIND, d, "refused", refused[d.id], base, commit=False)
            continue
        detail = dict(base)
        if body.force:
            detail["forced"] = True
            if d.id in would:
                detail["overrode"] = would[d.id]
        record_control(db, request, user, core.KIND, d, "ok", None, detail, commit=False)
    db.commit()
    return job_out(db, job, scope)
