"""Request 152: Dashboard PCs (app/dashboard_pcs.py).

- GET/PUT /devices/{id}/dashboard-pc: the device page's switch. devices.manage + remote.control + "Confirm it's you";
  the first try runs at once (its answer comes back), later tries come from the autofix loop.
- GET /admin/dashboard-pcs, GET /admin/dashboard-pcs/candidates, POST /admin/dashboard-pcs: Admin > Dashboard PCs and
  the staff dialog's "Their PC(s)" (super admin; one "Confirm it's you" per save). The tries run right after the answer.
Every change is audited (device.dashboard_pc: who, which PC, on / off, for whom); every try too
(device.dashboard_ready).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from .. import dashboard_pcs as dp
from ..control import record_control, require_device_control
from ..deps import DbDep, ScopeDep, SuperAdminDep, SuperAdminStepUpDep, UserDep
from ..errors import ApiError, forbidden, not_found
from ..linux import is_linux
from ..models import DashboardPc, Device, User
from ..permissions import has_permission

router = APIRouter(tags=["devices"])


class DashboardPcOut(BaseModel):
    on: bool
    state: str  # waiting | ready | failed | off
    detail: str | None = None
    for_username: str | None = None
    set_by: str | None = None
    set_at: datetime | None = None
    tried_at: datetime | None = None
    done_at: datetime | None = None


class DashboardPcIn(BaseModel):
    on: bool


@router.get("/devices/{device_id}/dashboard-pc", response_model=DashboardPcOut)
def get_dashboard_pc(device_id: int, db: DbDep, user: UserDep, scope: ScopeDep) -> DashboardPcOut:
    d = db.get(Device, device_id)
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    return DashboardPcOut(**dp.view(db.get(DashboardPc, device_id)))


@router.put("/devices/{device_id}/dashboard-pc", response_model=DashboardPcOut)
def put_dashboard_pc(
    device_id: int, body: DashboardPcIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> DashboardPcOut:
    if not has_permission(user, "devices.manage"):
        record_control(
            db, request, user, dp.SET_ACTION, None, "refused", "missing_permission:devices.manage", device_id=device_id
        )
        raise forbidden("Missing permission: devices.manage")
    d = require_device_control("remote.control", dp.SET_ACTION)(device_id, request, db, user, scope).device
    why = dp.blocker(d) if body.on else None
    if why:
        record_control(db, request, user, dp.SET_ACTION, d, "refused", why)
        raise ApiError(409, "not_windows" if is_linux(d) else "not_eligible", why)
    row = dp.set_pc(db, d, body.on, by=user.username)
    record_control(db, request, user, dp.SET_ACTION, d, "ok", None, detail={"on": body.on}, commit=False)
    db.commit()
    if row is not None and row.state == "waiting":
        dp.attempt(db, request.app.state.mesh, request.app.state.settings, row, d)
        db.commit()
    return DashboardPcOut(**dp.view(db.get(DashboardPc, device_id)))


# ---- Admin > Dashboard PCs ----------------------------------------------------------------------------------------


class AdminRow(DashboardPcOut):
    device_id: int
    hostname: str
    primary_ip: str | None = None


class Candidate(BaseModel):
    id: int
    hostname: str
    primary_ip: str | None = None
    on: bool


class BulkIn(BaseModel):
    device_ids: list[int] = Field(min_length=1, max_length=200)
    on: bool = True
    for_user_id: int | None = None


class BulkOut(BaseModel):
    changed: int
    skipped: list[str]  # "<hostname>: <why>"


@router.get("/admin/dashboard-pcs", response_model=list[AdminRow])
def list_dashboard_pcs(db: DbDep, user: SuperAdminDep) -> list[AdminRow]:
    rows = db.execute(
        select(DashboardPc, Device)
        .join(Device, Device.id == DashboardPc.device_id)
        .where(or_(DashboardPc.on.is_(True), DashboardPc.state != "off"))
        .order_by(Device.hostname)
    ).all()
    return [AdminRow(device_id=d.id, hostname=d.hostname, primary_ip=d.primary_ip, **dp.view(r)) for r, d in rows]


def _candidates(db: Any) -> list[Device]:
    devices = db.scalars(
        select(Device)
        .where(Device.state == "approved", Device.retired_at.is_(None), Device.mesh_node_id.is_not(None))
        .where(Device.discovered_by == "agent")
        .order_by(Device.hostname)
    ).all()
    return [d for d in devices if dp.blocker(d) is None]


@router.get("/admin/dashboard-pcs/candidates", response_model=list[Candidate])
def dashboard_pc_candidates(
    db: DbDep, user: SuperAdminDep, q: str = "", for_user_id: int | None = None
) -> list[Candidate]:
    """Windows PCs with PC Helper and remote control (the "Add PCs" and staff "Their PC(s)" pickers)."""
    on = {r.device_id: r for r in db.scalars(select(DashboardPc).where(DashboardPc.on.is_(True))).all()}
    needle = q.strip().lower()
    out = []
    for d in _candidates(db):
        if needle and needle not in d.hostname.lower() and needle not in (d.primary_ip or ""):
            continue
        row = on.get(d.id)
        mine = row is not None and (for_user_id is None or row.for_user_id == for_user_id)
        out.append(Candidate(id=d.id, hostname=d.hostname, primary_ip=d.primary_ip, on=mine))
    return out[:500]


@router.post("/admin/dashboard-pcs", response_model=BulkOut)
def set_dashboard_pcs(
    body: BulkIn, request: Request, background: BackgroundTasks, db: DbDep, user: SuperAdminStepUpDep
) -> BulkOut:
    for_user = db.get(User, body.for_user_id) if body.for_user_id is not None else None
    if body.for_user_id is not None and for_user is None:
        raise not_found("User")
    changed, skipped, ids = 0, [], []
    for device_id in dict.fromkeys(body.device_ids):
        d = db.get(Device, device_id)
        if d is None:
            skipped.append(f"#{device_id}: not found")
            continue
        why = dp.blocker(d) if body.on else None
        if why:
            skipped.append(f"{d.hostname}: {why}")
            record_control(db, request, user, dp.SET_ACTION, d, "refused", why, commit=False)
            continue
        row = dp.set_pc(db, d, body.on, by=user.username, for_user=for_user)
        detail: dict[str, Any] = {"on": body.on}
        if for_user is not None:
            detail["for_user"] = for_user.username
        record_control(db, request, user, dp.SET_ACTION, d, "ok", None, detail=detail, commit=False)
        changed += 1
        if row is not None and row.state == "waiting":
            ids.append(d.id)
    db.commit()
    if ids:
        background.add_task(
            _run_now, request.app.state.sessionmaker, request.app.state.mesh, request.app.state.settings, ids
        )
    return BulkOut(changed=changed, skipped=skipped)


def _run_now(factory: Any, mesh: Any, settings: Any, ids: list[int]) -> None:
    with factory() as db:
        dp.run_once(db, mesh, settings, device_ids=ids)
