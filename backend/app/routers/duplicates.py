"""GET /duplicates: likely duplicate device records in the user's scope (request 119, app/duplicates.py)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from ..deps import DbDep, ScopeDep, require_permission
from ..duplicates import find_groups, group_out
from ..models import Device, User
from ..timeutil import Ts

router = APIRouter(tags=["devices"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]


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


@router.get("/duplicates", response_model=DuplicatesOut)
def list_duplicates(db: DbDep, scope: ScopeDep, _: ViewDep) -> DuplicatesOut:
    q = select(Device).where(Device.state != "retired")
    cond = scope.device_filter()
    if cond is not None:
        q = q.where(cond)
    groups = find_groups(list(db.scalars(q)))
    return DuplicatesOut(groups=[DuplicateGroupOut.model_validate(group_out(g)) for g in groups])
