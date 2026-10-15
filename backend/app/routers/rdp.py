"""RDP sessions (live and history) and RDP server list."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select

from ..db import LIKE_ESCAPE, contains_pattern
from ..deps import DbDep, ProviderDep, ScopeDep, require_permission
from ..device_users import server_loads
from ..live import ensure_fresh
from ..models import Device, RdpSession, Room, User
from ..schemas import RdpHistoryList, RdpServerList, RdpServerOut, RdpSessionList
from ..timeutil import utcnow
from ..views import (
    HOSTING_TYPES,
    SESSION_HOST_TYPES,
    device_list_query,
    hosting_server_ids,
    open_session_counts,
    session_query,
    session_scope_filter,
    sessions_out,
    summaries,
)

router = APIRouter(prefix="/rdp", tags=["rdp"])
RdpDep = Annotated[User, Depends(require_permission("rdp.view"))]


@router.get("/sessions", response_model=RdpSessionList)
def live_sessions(
    request: Request,
    db: DbDep,
    scope: ScopeDep,
    _: RdpDep,
    server_id: int | None = None,
    branch_id: int | None = None,
    q: str | None = None,
) -> RdpSessionList:
    ensure_fresh(request, db)
    query = session_query().where(RdpSession.ended_at.is_(None))
    sf = session_scope_filter(scope)
    if sf is not None:
        query = query.where(sf)
    if server_id is not None:
        query = query.where(RdpSession.server_id == server_id)
    if branch_id is not None:
        clients = select(Device.id).where(Device.room_id.in_(select(Room.id).where(Room.branch_id == branch_id)))
        query = query.where(RdpSession.client_device_id.in_(clients))
    rows = list(db.scalars(query.order_by(RdpSession.server_id, RdpSession.logon_at)).all())
    items = sessions_out(db, rows)
    if q:
        needle = q.strip().lower()
        items = [
            s
            for s in items
            if needle in s.username.lower()
            or needle in (s.client_name or "").lower()
            or needle in (s.client_user_name or "").lower()
            or needle in (s.client_ip or "")
            or needle in (s.client_ip_reported or "")
            or any(needle in p.name.lower() or needle in (p.title or "").lower() for p in s.processes)
        ]
    return RdpSessionList(items=items, total=len(items), as_of=utcnow())


@router.get("/history", response_model=RdpHistoryList)
def history(
    db: DbDep,
    scope: ScopeDep,
    _: RdpDep,
    server_id: int | None = None,
    username: str | None = None,
    client_name: str | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RdpHistoryList:
    query = session_query().where(RdpSession.ended_at.is_not(None))
    sf = session_scope_filter(scope)
    if sf is not None:
        query = query.where(sf)
    if server_id is not None:
        query = query.where(RdpSession.server_id == server_id)
    if username:
        query = query.where(func.lower(RdpSession.username).like(contains_pattern(username), escape=LIKE_ESCAPE))
    if client_name:
        query = query.where(func.lower(RdpSession.client_name).like(contains_pattern(client_name), escape=LIKE_ESCAPE))
    if from_ is not None:
        query = query.where(or_(RdpSession.ended_at >= from_, RdpSession.logon_at >= from_))
    if to is not None:
        query = query.where(RdpSession.logon_at <= to)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(
        db.scalars(query.order_by(RdpSession.ended_at.desc(), RdpSession.id.desc()).limit(limit).offset(offset)).all()
    )
    return RdpHistoryList(items=sessions_out(db, rows), total=int(total))


@router.get("/servers", response_model=RdpServerList)
def servers(request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, _: RdpDep) -> RdpServerList:
    """RDP hosts: rack RDP servers, shared PCs, and PCs / servers that host sessions from other machines now."""
    ensure_fresh(request, db)
    hosting = hosting_server_ids(db)
    query = device_list_query().where(
        Device.state == "approved",
        Device.type.in_(SESSION_HOST_TYPES) | (Device.type.in_(HOSTING_TYPES) & Device.id.in_(hosting)),
    )
    cond = scope.device_filter()
    if cond is not None:
        query = query.where(cond)
    devices = list(db.scalars(query.order_by(Device.hostname)).unique().all())
    counts = open_session_counts(db, [d.id for d in devices])
    loads = server_loads(provider, devices)
    items = []
    for d, lv, summary in summaries(db, provider, devices):
        c = counts.get(d.id, {})
        user_loads, mem_total = loads.get(d.id, ([], None)) if lv.online == "online" else ([], None)
        items.append(
            RdpServerOut(
                **summary.model_dump(),
                sessions_active=c.get("active", 0),
                sessions_idle=c.get("idle", 0),
                sessions_disconnected=c.get("disconnected", 0),
                cpu_pct=lv.cpu_pct,
                ram_pct=lv.ram_pct,
                user_loads=user_loads,
                mem_total_mb=mem_total,
            )
        )
    return RdpServerList(items=items, as_of=utcnow())
