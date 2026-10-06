"""Branch -> Room hierarchy."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import delete, func, select, update

from .. import audit
from ..deps import DbDep, ProviderDep, ScopeDep, UserDep, require_permission
from ..errors import ApiError, not_found
from ..models import Branch, Device, Firewall, Line, Network, Room, RoomIpRange, User
from ..providers.base import DeviceLive
from ..rdp_clients import fleet_live
from ..schemas import BranchIn, BranchOut, BranchPatch, RoomIn, RoomOut, RoomPatch
from ..scope import require_all_scope, require_branch
from ..setup import forget_rooms
from ..views import LIST_DEFER

router = APIRouter(tags=["tree"])
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]


@router.get("/tree", response_model=list[BranchOut])
def tree(db: DbDep, provider: ProviderDep, scope: ScopeDep, _: UserDep) -> list[BranchOut]:
    q = select(Device).options(*LIST_DEFER).where(Device.state == "approved", Device.room_id.is_not(None))
    devices = list(db.scalars(q).all())
    live = fleet_live(db, provider, devices)
    per_room: dict[int, list[int]] = {}
    for d in devices:
        assert d.room_id is not None
        per_room.setdefault(d.room_id, [0, 0, 0])  # online, total, offline
        per_room[d.room_id][1] += 1
        state = live.get(d.id, DeviceLive()).online
        if state == "online":
            per_room[d.room_id][0] += 1
        elif state == "offline":
            per_room[d.room_id][2] += 1
    out: list[BranchOut] = []
    # PC placement: how many IP ranges each room has (the Locations page's "IP ranges" chip).
    ranges = dict(db.execute(select(RoomIpRange.room_id, func.count()).group_by(RoomIpRange.room_id)).tuples().all())
    for b in db.scalars(select(Branch).order_by(Branch.is_head_office.desc(), Branch.code)).all():
        if not scope.sees_branch(b.id):
            continue
        rooms = []
        for r in b.rooms:
            if not scope.sees_room(r.id, b.id):
                continue
            on, tot, off = per_room.get(r.id, [0, 0, 0])
            rooms.append(
                RoomOut(
                    id=r.id,
                    branch_id=b.id,
                    name=r.name,
                    code=r.code,
                    online=on,
                    total=tot,
                    offline=off,
                    kind=r.kind or "office",
                    ip_ranges=ranges.get(r.id, 0),
                )
            )
        out.append(
            BranchOut(
                id=b.id,
                name=b.name,
                code=b.code,
                is_head_office=b.is_head_office,
                rooms=rooms,
                online=sum(r.online for r in rooms),
                total=sum(r.total for r in rooms),
                offline=sum(r.offline for r in rooms),
            )
        )
    return out


def _branch_out(b: Branch) -> BranchOut:
    return BranchOut(
        id=b.id,
        name=b.name,
        code=b.code,
        is_head_office=b.is_head_office,
        rooms=[_room_out(r) for r in b.rooms],
        online=0,
        total=0,
    )


def _room_out(r: Room) -> RoomOut:
    return RoomOut(id=r.id, branch_id=r.branch_id, name=r.name, code=r.code, online=0, total=0, kind=r.kind or "office")


def _code_taken(db: DbDep, code: str, exclude: int | None = None) -> bool:
    q = select(Branch.id).where(func.upper(Branch.code) == code.upper())
    if exclude is not None:
        q = q.where(Branch.id != exclude)
    return db.scalar(q) is not None


@router.post("/branches", response_model=BranchOut, status_code=201)
def create_branch(body: BranchIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> BranchOut:
    require_all_scope(scope)
    if _code_taken(db, body.code):
        raise ApiError(409, "code_exists", "A branch with this code already exists")
    b = Branch(name=body.name, code=body.code.upper(), is_head_office=body.is_head_office)
    db.add(b)
    db.flush()
    audit.record(db, request, user, "branch.create", "branch", b.id, body.model_dump(), commit=False)
    db.commit()
    return _branch_out(b)


@router.patch("/branches/{branch_id}", response_model=BranchOut)
def update_branch(
    branch_id: int, body: BranchPatch, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep
) -> BranchOut:
    b = db.get(Branch, branch_id)
    if b is None or not scope.sees_branch(b.id):
        raise not_found("Branch")
    require_all_scope(scope)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "code" in changes:
        if _code_taken(db, changes["code"], exclude=b.id):
            raise ApiError(409, "code_exists", "A branch with this code already exists")
        changes["code"] = changes["code"].upper()
    for k, v in changes.items():
        setattr(b, k, v)
    audit.record(db, request, user, "branch.update", "branch", b.id, changes, commit=False)
    db.commit()
    return _branch_out(b)


def _devices_in_rooms(db: DbDep, room_ids: list[int]) -> dict[int, int]:
    """Non-retired devices per room (pending and approved both block a delete)."""
    if not room_ids:
        return {}
    rows = db.execute(
        select(Device.room_id, func.count())
        .where(Device.room_id.in_(room_ids), Device.state != "retired")
        .group_by(Device.room_id)
    ).tuples()
    return {rid: n for rid, n in rows if rid is not None}


@router.delete("/branches/{branch_id}", status_code=204)
def delete_branch(
    branch_id: int,
    request: Request,
    db: DbDep,
    scope: ScopeDep,
    user: ManageDep,
    with_empty_rooms: Annotated[bool, Query()] = False,
) -> Response:
    """Delete a branch. With `with_empty_rooms=true` its rooms go too, but only if none of them has devices."""
    b = db.get(Branch, branch_id)
    if b is None or not scope.sees_branch(b.id):
        raise not_found("Branch")
    require_all_scope(scope)
    rooms = list(b.rooms)
    if rooms:
        used = _devices_in_rooms(db, [r.id for r in rooms])
        if used:
            busy = ", ".join(f"{r.name} ({used[r.id]})" for r in rooms if r.id in used)
            total = sum(used.values())
            raise ApiError(409, "not_empty", f"This branch still has {total} devices in: {busy}. Move them first.")
        if not with_empty_rooms:
            raise ApiError(409, "not_empty", f"This branch still has {len(rooms)} rooms. Delete them first.")
    room_ids = [r.id for r in rooms]
    # Servers that served this branch stop serving it.
    db.execute(update(Device).where(Device.serves_branch_id == b.id).values(serves_branch_id=None, serves_room_id=None))
    if room_ids:
        db.execute(update(Device).where(Device.room_id.in_(room_ids)).values(room_id=None))
        db.execute(update(Device).where(Device.serves_room_id.in_(room_ids)).values(serves_room_id=None))
        db.execute(update(Network).where(Network.room_id.in_(room_ids)).values(room_id=None))
        db.execute(delete(RoomIpRange).where(RoomIpRange.room_id.in_(room_ids)))
    for model in (Line, Firewall, Network):
        db.execute(update(model).where(model.branch_id == b.id).values(branch_id=None))
    # Install codes and Orbit Setup enrollments that pointed here keep working, without a preselected place.
    forget_rooms(db, room_ids, b.id)
    detail = {"code": b.code, "name": b.name, "rooms": [{"id": r.id, "code": r.code, "name": r.name} for r in rooms]}
    audit.record(db, request, user, "branch.delete", "branch", b.id, detail, commit=False)
    for r in rooms:
        db.delete(r)
    db.flush()
    db.delete(b)
    db.commit()
    return Response(status_code=204)


def _room_code_taken(db: DbDep, branch_id: int, code: str, exclude: int | None = None) -> bool:
    q = select(Room.id).where(Room.branch_id == branch_id, func.upper(Room.code) == code.upper())
    if exclude is not None:
        q = q.where(Room.id != exclude)
    return db.scalar(q) is not None


@router.post("/rooms", response_model=RoomOut, status_code=201)
def create_room(body: RoomIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> RoomOut:
    if db.get(Branch, body.branch_id) is None or not scope.sees_branch(body.branch_id):
        raise not_found("Branch")
    require_branch(scope, body.branch_id)
    if _room_code_taken(db, body.branch_id, body.code):
        raise ApiError(409, "code_exists", "A room with this code already exists in the branch")
    r = Room(branch_id=body.branch_id, name=body.name, code=body.code.upper(), kind=body.kind)
    db.add(r)
    db.flush()
    audit.record(db, request, user, "room.create", "room", r.id, body.model_dump(), commit=False)
    db.commit()
    return _room_out(r)


@router.patch("/rooms/{room_id}", response_model=RoomOut)
def update_room(
    room_id: int, body: RoomPatch, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep
) -> RoomOut:
    r = db.get(Room, room_id)
    if r is None or not scope.sees_room(r.id, r.branch_id):
        raise not_found("Room")
    # Both the room's branch and a new branch must be fully in scope: moving another branch's room into
    # your own branch would otherwise hand you its devices.
    require_branch(scope, r.branch_id)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    branch_id = changes.get("branch_id", r.branch_id)
    if "branch_id" in changes and (db.get(Branch, branch_id) is None or not scope.sees_branch(branch_id)):
        raise not_found("Branch")
    require_branch(scope, branch_id)
    code = changes.get("code", r.code)
    if ("code" in changes or "branch_id" in changes) and _room_code_taken(db, branch_id, code, exclude=r.id):
        raise ApiError(409, "code_exists", "A room with this code already exists in the branch")
    if "code" in changes:
        changes["code"] = changes["code"].upper()
    if branch_id != r.branch_id:
        # A server's default room must be in the branch it serves: moving the room away clears it.
        db.execute(
            update(Device)
            .where(Device.serves_room_id == r.id, Device.serves_branch_id != branch_id)
            .values(serves_room_id=None)
        )
    for k, v in changes.items():
        setattr(r, k, v)
    audit.record(db, request, user, "room.update", "room", r.id, changes, commit=False)
    db.commit()
    return _room_out(r)


@router.delete("/rooms/{room_id}", status_code=204)
def delete_room(room_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> Response:
    r = db.get(Room, room_id)
    if r is None or not scope.sees_room(r.id, r.branch_id):
        raise not_found("Room")
    require_branch(scope, r.branch_id)
    in_use = _devices_in_rooms(db, [r.id]).get(r.id, 0)
    if in_use:
        raise ApiError(409, "not_empty", f"This room still has {in_use} devices. Move or retire them first.")
    db.execute(update(Device).where(Device.room_id == r.id).values(room_id=None))
    db.execute(update(Device).where(Device.serves_room_id == r.id).values(serves_room_id=None))
    db.execute(update(Network).where(Network.room_id == r.id).values(room_id=None))
    db.execute(delete(RoomIpRange).where(RoomIpRange.room_id == r.id))  # PC placement: its IP ranges go with it
    forget_rooms(db, [r.id])
    audit.record(db, request, user, "room.delete", "room", r.id, {"code": r.code, "name": r.name}, commit=False)
    db.delete(r)
    db.commit()
    return Response(status_code=204)
