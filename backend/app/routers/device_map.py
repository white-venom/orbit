"""GET /map (request 129): the Map tab's diagram data in one call: every branch and room the user can see, with its
approved devices (type, live status, user) and the approved devices that have no room yet."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from ..deps import DbDep, ProviderDep, ScopeDep, UserDep
from ..models import Branch, Device
from ..pc_user import pc_user_name
from ..providers.base import DeviceLive
from ..rdp_clients import fleet_live, is_rdp_only
from ..timeutil import Ts, utcnow
from ..views import LIST_DEFER

router = APIRouter(tags=["devices"])


class MapDeviceOut(BaseModel):
    id: int
    name: str  # the alias when there is one, else the Windows name
    hostname: str
    type: str
    online: Literal["online", "offline", "unknown"]
    monitoring_missing: bool = False  # online only through MeshCentral (request 117)
    rdp_only: bool  # known only from Remote Desktop sessions (no agent)
    user_name: str | None
    ip: str | None


class MapRoomOut(BaseModel):
    id: int
    name: str
    code: str
    kind: str
    devices: list[MapDeviceOut]


class MapBranchOut(BaseModel):
    id: int
    name: str
    code: str
    is_head_office: bool
    rooms: list[MapRoomOut]


class MapOut(BaseModel):
    as_of: Ts
    branches: list[MapBranchOut]
    unplaced: list[MapDeviceOut]  # approved, no room yet


@router.get("/map", response_model=MapOut)
def device_map(db: DbDep, provider: ProviderDep, scope: ScopeDep, _: UserDep) -> MapOut:
    q = select(Device).options(*LIST_DEFER).where(Device.state == "approved")
    cond = scope.device_filter()
    if cond is not None:
        q = q.where(cond)
    devices = list(db.scalars(q).all())
    live = fleet_live(db, provider, devices)

    def out(d: Device) -> MapDeviceOut:
        lv = live.get(d.id, DeviceLive())
        return MapDeviceOut(
            id=d.id,
            name=(d.alias or "").strip() or d.hostname,
            hostname=d.hostname,
            type=d.type,
            online=lv.online if lv.online in ("online", "offline") else "unknown",  # type: ignore[arg-type]
            monitoring_missing=lv.monitoring_missing,
            rdp_only=is_rdp_only(d),
            user_name=pc_user_name(d.assigned_user, lv.logged_in_user),
            ip=d.primary_ip,
        )

    by_room: dict[int, list[MapDeviceOut]] = {}
    unplaced: list[MapDeviceOut] = []
    for d in sorted(devices, key=lambda x: (x.hostname or "").upper()):
        if d.room_id is None:
            unplaced.append(out(d))
        else:
            by_room.setdefault(d.room_id, []).append(out(d))
    branches = []
    for b in db.scalars(select(Branch).order_by(Branch.is_head_office.desc(), Branch.code)).all():
        if not scope.sees_branch(b.id):
            continue
        rooms = [
            MapRoomOut(id=r.id, name=r.name, code=r.code, kind=r.kind or "office", devices=by_room.get(r.id, []))
            for r in sorted(b.rooms, key=lambda r: r.code or r.name)
            if scope.sees_room(r.id, b.id)
        ]
        branches.append(MapBranchOut(id=b.id, name=b.name, code=b.code, is_head_office=b.is_head_office, rooms=rooms))
    return MapOut(as_of=utcnow(), branches=branches, unplaced=unplaced)
