"""Admin > Server errors (request 149, super admins): Orbit's own errors, grouped, without reading the VM's log.

- GET    /server-errors                 {status: open|resolved|all, q, limit, offset}: the groups (newest first), the
                                        open / resolved counts, the table's size and the safety cap
- GET    /server-errors/{id}            one group with its last traceback
- POST   /server-errors/{id}/resolve    mark it resolved (it opens again if it comes back); audited
- DELETE /server-errors/{id}            delete one group; step-up; audited
- POST   /server-errors/clear           {which: resolved|all}: delete many; step-up; audited
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select

from .. import audit
from .. import server_errors as core
from ..deps import DbDep, SuperAdminDep, SuperAdminStepUpDep
from ..errors import not_found
from ..models import ServerError
from ..timeutil import Ts, utcnow

router = APIRouter(tags=["server-errors"])


class ServerErrorOut(BaseModel):
    id: int
    source: str
    exc_type: str
    message: str
    location: str
    logger: str | None
    method: str | None
    path: str | None
    count: int
    first_seen: Ts
    last_seen: Ts
    status: str
    resolved_at: Ts | None
    resolved_by: str | None


class ServerErrorDetail(ServerErrorOut):
    traceback: str


class ServerErrorList(BaseModel):
    total: int
    items: list[ServerErrorOut]
    open: int
    resolved: int
    storage_bytes: int
    max_groups: int


class ClearIn(BaseModel):
    which: Literal["resolved", "all"]


def _out(r: ServerError) -> ServerErrorOut:
    return ServerErrorOut.model_validate(r, from_attributes=True)


def _get(db: DbDep, error_id: int) -> ServerError:
    row = db.get(ServerError, error_id)
    if row is None:
        raise not_found("Server error")
    return row


@router.get("/server-errors", response_model=ServerErrorList)
def list_errors(
    db: DbDep,
    _: SuperAdminDep,
    status: Literal["open", "resolved", "all"] = "open",
    q: str = Query("", max_length=200),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> ServerErrorList:
    core.flush()  # what is still in memory first
    query = select(ServerError)
    if status != "all":
        query = query.where(ServerError.status == status)
    text = q.strip()
    if text:
        like = f"%{text.lower()}%"
        query = query.where(
            or_(
                func.lower(ServerError.exc_type).like(like),
                func.lower(ServerError.message).like(like),
                func.lower(ServerError.location).like(like),
                func.lower(func.coalesce(ServerError.path, "")).like(like),
            )
        )
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(ServerError.last_seen.desc(), ServerError.id.desc()).limit(limit).offset(offset))
    counts = dict(db.execute(select(ServerError.status, func.count()).group_by(ServerError.status)).all())
    return ServerErrorList(
        total=total,
        items=[_out(r) for r in rows],
        open=int(counts.get("open", 0)),
        resolved=int(counts.get("resolved", 0)),
        storage_bytes=core.storage_bytes(db),
        max_groups=core.MAX_GROUPS,
    )


@router.get("/server-errors/{error_id}", response_model=ServerErrorDetail)
def get_error(error_id: int, db: DbDep, _: SuperAdminDep) -> ServerErrorDetail:
    core.flush()
    return ServerErrorDetail.model_validate(_get(db, error_id), from_attributes=True)


@router.post("/server-errors/{error_id}/resolve", response_model=ServerErrorOut)
def resolve_error(error_id: int, request: Request, db: DbDep, user: SuperAdminDep) -> ServerErrorOut:
    row = _get(db, error_id)
    if row.status != "resolved":
        row.status, row.resolved_at, row.resolved_by = "resolved", utcnow(), user.username
        audit.record(
            db, request, user, "server_errors.resolve", "server_error", row.id, {"type": row.exc_type}, commit=False
        )
        db.commit()
    return _out(row)


@router.delete("/server-errors/{error_id}", status_code=204)
def delete_error(error_id: int, request: Request, db: DbDep, user: SuperAdminStepUpDep) -> None:
    row = _get(db, error_id)
    detail = {"type": row.exc_type, "message": row.message[:200], "count": row.count}
    db.delete(row)
    audit.record(db, request, user, "server_errors.delete", "server_error", error_id, detail, commit=False)
    db.commit()


@router.post("/server-errors/clear")
def clear_errors(body: ClearIn, request: Request, db: DbDep, user: SuperAdminStepUpDep) -> dict[str, int]:
    core.flush()
    stmt = delete(ServerError)
    if body.which == "resolved":
        stmt = stmt.where(ServerError.status == "resolved")
    removed = db.execute(stmt).rowcount or 0
    audit.record(
        db, request, user, "server_errors.clear", detail={"which": body.which, "removed": removed}, commit=False
    )
    db.commit()
    return {"removed": int(removed)}
