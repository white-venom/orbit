"""Audit log viewer."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import LIKE_ESCAPE, like_escape
from ..deps import DbDep, require_permission
from ..models import AuditLog, Device, User
from ..schemas import AuditList, AuditOut

router = APIRouter(tags=["audit"])
AuditDep = Annotated[User, Depends(require_permission("audit.view"))]
BULK_NAMES_SHOWN = 3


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
    return AuditList(items=with_target_names(db, list(rows)), total=int(total))


def _approved_ids(detail: Any) -> list[int]:
    ids = detail.get("approved_ids") if isinstance(detail, dict) else None
    return [i for i in ids if isinstance(i, int) and not isinstance(i, bool)] if isinstance(ids, list) else []


def with_target_names(db: Session, rows: list[AuditLog]) -> list[AuditOut]:
    """Audit entries with the target's current name: the staff account's username, the device's host name, or the
    devices a bulk approval approved ("A, B and 3 more"). Unknown or deleted targets keep no name."""
    user_ids = {r.target_id for r in rows if r.target_type == "user" and r.target_id is not None}
    device_ids = {r.target_id for r in rows if r.target_type == "device" and r.target_id is not None}
    for r in rows:
        if r.target_type == "device" and r.target_id is None:
            device_ids.update(_approved_ids(r.detail))
    users: dict[int, str] = {}
    if user_ids:
        for uid, username in db.execute(select(User.id, User.username).where(User.id.in_(user_ids))).all():
            users[int(uid)] = str(username)
    hosts: dict[int, str] = {}
    if device_ids:
        for did, hostname in db.execute(select(Device.id, Device.hostname).where(Device.id.in_(device_ids))).all():
            hosts[int(did)] = str(hostname)
    out = []
    for r in rows:
        item = AuditOut.model_validate(r)
        if r.target_type == "user" and r.target_id is not None:
            item.target_name = users.get(r.target_id)
        elif r.target_type == "device" and r.target_id is not None:
            item.target_name = hosts.get(r.target_id)
        elif r.target_type == "device":
            names = [hosts[i] for i in _approved_ids(r.detail) if i in hosts]
            if names:
                more = len(names) - BULK_NAMES_SHOWN
                item.target_name = ", ".join(names[:BULK_NAMES_SHOWN]) + (f" and {more} more" if more > 0 else "")
        out.append(item)
    return out
