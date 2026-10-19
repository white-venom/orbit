"""Likely duplicate device records (request 119, app/duplicates.py).

- GET  /duplicates        the groups in the user's scope (devices.view)
- POST /duplicates/merge  {keep_id, merge_ids}: keep one, retire the others into it (devices.manage; audited)
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import audit
from ..deps import DbDep, ScopeDep, require_permission
from ..duplicates import find_groups, group_out, merge
from ..errors import ApiError
from ..models import Device, User
from ..timeutil import Ts

router = APIRouter(tags=["devices"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]


class DuplicateDeviceOut(BaseModel):
    id: int
    hostname: str
    state: str
    type: str
    discovered_by: str  # agent | scan | manual | rdp
    primary_ip: str | None
    last_seen_at: Ts | None
    reasons: list[str]  # "same name", "same MAC address", "same MeshCentral node", "same IP address"


class DuplicateGroupOut(BaseModel):
    keep_id: int  # the record Merge would keep (the PC Helper one first)
    devices: list[DuplicateDeviceOut]  # the one to keep first


class DuplicatesOut(BaseModel):
    groups: list[DuplicateGroupOut]


class MergeIn(BaseModel):
    keep_id: int
    merge_ids: list[int] = Field(min_length=1, max_length=20)


class MergeOut(BaseModel):
    keep_id: int
    merged: list[int]


@router.post("/duplicates/merge", response_model=MergeOut)
def merge_duplicates(body: MergeIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> MergeOut:
    """Keep one record and retire the others into it (request 119). Every record must be in the user's manage scope,
    not retired, and in the same duplicates group as the one kept (so Merge can't join two unrelated PCs). Audited
    as device.merge."""
    from .devices import _get_managed

    ids = list(dict.fromkeys(body.merge_ids))
    if body.keep_id in ids:
        raise ApiError(422, "validation_error", "The record to keep can't also be merged")
    keep = _get_managed(db, scope, body.keep_id)
    others = [_get_managed(db, scope, i) for i in ids]
    if any(d.state == "retired" for d in [keep, *others]):
        raise ApiError(409, "retired", "A retired record can't be merged: reload the list")
    group = next(
        (g for g in find_groups(list(db.scalars(select(Device)))) if any(d.id == keep.id for d in g.devices)), None
    )
    in_group = {d.id for d in group.devices} if group else set()
    if not set(ids) <= in_group:
        raise ApiError(409, "not_duplicates", "These records don't look like the same PC any more: reload the list")
    merged = merge(db, keep, others, user.username, audit.client_ip(request) or None)
    audit.record(
        db,
        request,
        user,
        "device.merge",
        "device",
        keep.id,
        {"hostname": keep.hostname, "merged": merged},
        commit=False,
    )
    db.commit()
    return MergeOut(keep_id=keep.id, merged=[m["id"] for m in merged])


@router.get("/duplicates", response_model=DuplicatesOut)
def list_duplicates(db: DbDep, scope: ScopeDep, _: ViewDep) -> DuplicatesOut:
    q = select(Device).where(Device.state != "retired")
    cond = scope.device_filter()
    if cond is not None:
        q = q.where(cond)
    groups = find_groups(list(db.scalars(q)))
    return DuplicatesOut(groups=[DuplicateGroupOut.model_validate(group_out(g)) for g in groups])
