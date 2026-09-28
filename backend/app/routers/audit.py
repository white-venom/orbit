"""Audit log viewer."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from ..db import LIKE_ESCAPE, like_escape
from ..deps import DbDep, require_permission
from ..models import AuditLog, User
from ..schemas import AuditList, AuditOut

router = APIRouter(tags=["audit"])
AuditDep = Annotated[User, Depends(require_permission("audit.view"))]


@router.get("/audit", response_model=AuditList)
def list_audit(
    db: DbDep,
    _: AuditDep,
    user_id: int | None = None,
    action: str | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditList:
    q = select(AuditLog)
    if user_id is not None:
        q = q.where(AuditLog.user_id == user_id)
    if action:
        # Any part of the key: "device" matches device.approve, device.create, ...; "login" matches
        # auth.login and auth.login_failed (what a person types in the filter box).
        q = q.where(AuditLog.action.like(f"%{like_escape(action.strip())}%", escape=LIKE_ESCAPE))
    if from_ is not None:
        q = q.where(AuditLog.at >= from_)
    if to is not None:
        q = q.where(AuditLog.at <= to)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(AuditLog.at.desc(), AuditLog.id.desc()).limit(limit).offset(offset)).all()
    return AuditList(items=[AuditOut.model_validate(r) for r in rows], total=int(total))
