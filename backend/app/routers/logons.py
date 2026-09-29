"""Login history: who logged in on which PC and when (req 24)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, not_, select

from ..db import LIKE_ESCAPE, contains_pattern
from ..deps import DbDep, ScopeDep, require_permission
from ..live import ensure_fresh
from ..logons import logon_query, logons_out, password_check_expr, visible_conditions
from ..models import Device, LogonEvent, User
from ..schemas import LogonList

router = APIRouter(prefix="/logons", tags=["logons"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]


@router.get("", response_model=LogonList)
def list_logons(
    request: Request,
    db: DbDep,
    scope: ScopeDep,
    _: ViewDep,
    device_id: int | None = None,
    username: str | None = None,
    event: Literal["logon", "logoff", "failed", "lock", "unlock"] | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LogonList:
    ensure_fresh(request, db)
    conds: list[Any] = []
    scope_cond = scope.device_filter()
    if scope_cond is not None:
        conds.append(LogonEvent.device_id.in_(select(Device.id).where(scope_cond)))
    if device_id is not None:
        conds.append(LogonEvent.device_id == device_id)
    if username and username.strip():
        conds.append(func.lower(LogonEvent.username).like(contains_pattern(username), escape=LIKE_ESCAPE))
    if event is not None:
        conds.append(LogonEvent.event == event)
    if from_ is not None:
        conds.append(LogonEvent.at >= from_)
    if to is not None:
        conds.append(LogonEvent.at <= to)
    # One row per linked-logon duplicate and per run of RDP reconnects, and no check logoffs (see app/logons.py).
    shown = [*conds, *visible_conditions(db, conds, until=to)]
    if event == "logon":
        shown.append(not_(password_check_expr(db)))  # a password check is not a login

    total = db.scalar(select(func.count(LogonEvent.id)).where(*shown)) or 0
    rows = db.scalars(
        logon_query().where(*shown).order_by(LogonEvent.at.desc(), LogonEvent.id.desc()).limit(limit).offset(offset)
    ).all()
    return LogonList(items=logons_out(db, rows), total=int(total))
