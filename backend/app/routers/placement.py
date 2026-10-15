"""PC placement: wrong room and wrong role (app/placement.py).

- GET  /placement/summary            counts by status for the chips, last check, what is set up
- GET  /placement/devices?status=    compact rows (status: attention (default), ok, possible_move, moved, role_misuse,
                                     unknown, snoozed, all)
- POST /placement/evaluate           "Check all now" (besides the live loop, the only way to run the checks)
- GET  /devices/{id}/placement/chip  light: status and one line, for the chip on the device page
- GET  /devices/{id}/placement       state, evidence in plain English, history (when the dialog opens)
- POST /devices/{id}/placement/move-back {note} | /change-room {room_id, note} | /snooze {hours, reason}
       | /rebaseline {note} | /keep-in-room {on, note} | /evaluate
- GET / PATCH /placement/settings         the IP-range switch (PATCH: super admin + step-up)
- GET / POST /rooms/{room_id}/ip-ranges, DELETE /rooms/{room_id}/ip-ranges/{range_id}

Reading needs `placement.view`; actions and room IP ranges need `placement.manage`. Staff see the PCs in their scope;
actions need the PC in their manage scope ("Change its room": the new room too), IP ranges the room's whole branch
(like editing the room). Every action is in the audit log.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from .. import audit
from .. import placement as pl
from ..app_settings import set_setting
from ..deps import DbDep, ProviderDep, ScopeDep, SuperAdminStepUpDep, require_permission
from ..errors import ApiError, not_found
from ..models import Device, DevicePlacement, PlacementHistory, Room, RoomIpRange, User
from ..pc_user import pc_user_name
from ..scope import Scope, require_branch, require_manage
from ..timeutil import Ts, utcnow

router = APIRouter(tags=["placement"])
ViewDep = Annotated[User, Depends(require_permission("placement.view"))]
ManageDep = Annotated[User, Depends(require_permission("placement.manage"))]

StatusFilter = Literal["attention", "ok", "possible_move", "moved", "role_misuse", "unknown", "snoozed", "all"]
ATTENTION = ("possible_move", "moved", "role_misuse")
MAX_SNOOZE_HOURS = 24 * 30


class PlacementCounts(BaseModel):
    ok: int = 0
    possible_move: int = 0
    moved: int = 0
    role_misuse: int = 0
    unknown: int = 0
    snoozed: int = 0


class PlacementSummaryOut(BaseModel):
    counts: PlacementCounts
    total: int
    last_checked_at: Ts | None
    rooms_with_ranges: int
    trading_rooms: int
    server_rooms: int
    as_of: Ts


class PlacementRowOut(BaseModel):
    device_id: int
    hostname: str
    user_name: str | None = None  # the person at the PC (request 103)
    alias: str | None
    type: str
    status: str
    snoozed: bool
    keep_in_room: bool = False  # request 102: placed by hand
    assigned_room_id: int | None
    assigned_room: str | None  # "Head Office → Room 1"
    seen_room_id: int | None
    seen_room: str | None
    confidence: int
    since: Ts | None
    last_checked_at: Ts | None
    headline: str


class PlacementListOut(BaseModel):
    items: list[PlacementRowOut]
    total: int
    as_of: Ts


class PlacementChipOut(BaseModel):
    device_id: int
    status: str
    snoozed: bool
    keep_in_room: bool = False
    last_checked_at: Ts | None
    headline: str


class EvidenceOut(BaseModel):
    signal: str
    room_id: int | None = None
    room: str | None = None
    weight: int = 0
    against: bool = False
    text: str


class HistoryOut(BaseModel):
    id: int
    at: Ts
    kind: str
    from_room: str | None
    to_room: str | None
    by_user: str
    note: str | None


class PlacementDetailOut(PlacementRowOut):
    room_status: str
    role_text: str | None
    evidence: list[EvidenceOut]
    role: list[EvidenceOut]
    role_check_active: bool  # office rooms are checked for the wrong role once a trading room exists
    mismatch_streak: int
    baseline_at: Ts | None
    snooze_until: Ts | None
    snooze_reason: str | None
    snoozed_by: str | None
    move_back_requested_at: Ts | None
    move_back_requested_by: str | None
    history: list[HistoryOut]
    keep_in_room_by: str | None = None
    keep_in_room_at: Ts | None = None
    can_manage: bool


class NoteIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class ChangeRoomIn(BaseModel):
    room_id: int
    note: str | None = Field(default=None, max_length=500)


class SnoozeIn(BaseModel):
    hours: int = Field(ge=0, le=MAX_SNOOZE_HOURS)  # 0 ends it now
    reason: str = Field(default="", max_length=200)


class KeepIn(BaseModel):
    on: bool
    note: str | None = Field(default=None, max_length=500)


class PlacementSettingsOut(BaseModel):
    use_ip_ranges: bool  # request 101: placement by room IP ranges is on


class PlacementSettingsIn(BaseModel):
    use_ip_ranges: bool | None = None


class IpRangeIn(BaseModel):
    start_ip: str = Field(min_length=7, max_length=45)  # also "192.168.5.0/26" or one address
    end_ip: str | None = Field(default=None, max_length=45)
    label: str = Field(default="", max_length=80)


class IpRangeOut(BaseModel):
    id: int
    room_id: int
    start_ip: str
    end_ip: str
    label: str
    size: int
    created_by: str
    created_at: Ts


class IpRangeList(BaseModel):
    items: list[IpRangeOut]


# ---- helpers --------------------------------------------------------------------------------------------------------


def _room_names(db: Session) -> dict[int, str]:
    rooms = db.scalars(select(Room).options(selectinload(Room.branch))).all()
    return {r.id: f"{r.branch.name} → {r.name}" if r.branch is not None else r.name for r in rooms}


def _checked_devices(db: Session, scope: Scope) -> list[Device]:
    q = select(Device).options(selectinload(Device.room)).where(Device.state == "approved")
    cond = scope.device_filter()
    if cond is not None:
        q = q.where(cond)
    return [d for d in db.scalars(q).all() if pl.checked(d)]


def _row_out(d: Device, row: DevicePlacement | None, names: dict[int, str], headline: str) -> PlacementRowOut:
    now = utcnow()
    seen = row.observed_room_id if row is not None else None
    return PlacementRowOut(
        device_id=d.id,
        hostname=d.hostname,
        user_name=pc_user_name(d.assigned_user),
        alias=d.alias,
        type=d.type,
        status=row.status if row is not None else "unknown",
        snoozed=pl.is_snoozed(row, now),
        keep_in_room=bool(d.keep_in_room),
        assigned_room_id=d.room_id,
        assigned_room=names.get(d.room_id) if d.room_id is not None else None,
        seen_room_id=seen,
        seen_room=names.get(seen) if seen is not None else None,
        confidence=row.confidence if row is not None else 0,
        since=row.first_mismatch_at if row is not None else None,
        last_checked_at=row.last_checked_at if row is not None else None,
        headline=headline,
    )


def _headline(ctx: pl.Context | None, d: Device, row: DevicePlacement | None) -> str:
    if row is None or row.last_checked_at is None:
        return "Not checked yet."
    if ctx is None:
        return ""
    return pl.headline(ctx, d, row)


def _light_ctx(db: Session) -> pl.Context:
    """Rooms and branches only (for the plain-English lines): no devices, no provider calls."""
    return pl.rooms_context(db)


def _get_device(db: Session, scope: Scope, device_id: int) -> Device:
    d = db.scalars(select(Device).options(selectinload(Device.room)).where(Device.id == device_id)).one_or_none()
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    return d


def _detail(db: Session, scope: Scope, user: User, d: Device) -> PlacementDetailOut:
    from ..permissions import has_permission

    db.expire_all()
    d = _get_device(db, scope, d.id)
    row = db.get(DevicePlacement, d.id)
    ctx = _light_ctx(db)
    names = _room_names(db)
    base = _row_out(d, row, names, _headline(ctx, d, row))
    obs = row.observed if row is not None and isinstance(row.observed, dict) else {}

    def ev(items: list[dict]) -> list[EvidenceOut]:  # type: ignore[type-arg]
        out = []
        for e in items or []:
            if not isinstance(e, dict) or not e.get("text"):
                continue
            rid = e.get("room_id")
            out.append(
                EvidenceOut(
                    signal=str(e.get("signal") or ""),
                    room_id=rid if isinstance(rid, int) else None,
                    room=names.get(rid) if isinstance(rid, int) else None,
                    weight=int(e.get("weight") or 0),
                    against=bool(e.get("against")),
                    text=str(e["text"]),
                )
            )
        return out

    hist = db.scalars(
        select(PlacementHistory)
        .where(PlacementHistory.device_id == d.id)
        .order_by(PlacementHistory.at.desc(), PlacementHistory.id.desc())
        .limit(50)
    ).all()
    room = d.room
    return PlacementDetailOut(
        **base.model_dump(),
        room_status=str(obs.get("room_status") or base.status),
        role_text=obs.get("role_text"),
        evidence=ev(row.evidence if row is not None else []),
        role=ev(obs.get("role") or []),
        role_check_active=ctx.has_trading_room or (room is not None and room.kind == "server"),
        mismatch_streak=row.mismatch_streak if row is not None else 0,
        baseline_at=row.baseline_at if row is not None else None,
        snooze_until=row.snooze_until if row is not None and pl.is_snoozed(row) else None,
        snooze_reason=row.snooze_reason if row is not None and pl.is_snoozed(row) else None,
        snoozed_by=row.snoozed_by if row is not None and pl.is_snoozed(row) else None,
        move_back_requested_at=row.move_back_requested_at if row is not None else None,
        move_back_requested_by=row.move_back_requested_by if row is not None else None,
        history=[
            HistoryOut(
                id=h.id,
                at=h.at,
                kind=h.kind,
                from_room=names.get(h.from_room_id) if h.from_room_id is not None else None,
                to_room=names.get(h.to_room_id) if h.to_room_id is not None else None,
                by_user=h.by_user,
                note=h.note,
            )
            for h in hist
        ],
        keep_in_room_by=d.keep_in_room_by if d.keep_in_room else None,
        keep_in_room_at=d.keep_in_room_at if d.keep_in_room else None,
        can_manage=has_permission(user, "placement.manage") and scope.manages_device(d) and d.state == "approved",
    )


def _managed_checked(db: Session, scope: Scope, device_id: int) -> Device:
    d = _get_device(db, scope, device_id)
    require_manage(scope, d)
    if not pl.checked(d):
        raise ApiError(409, "not_checked", "Placement checks only approved PCs and servers with the Orbit agent")
    return d


# ---- placement ------------------------------------------------------------------------------------------------------


@router.get("/placement/summary", response_model=PlacementSummaryOut)
def placement_summary(db: DbDep, scope: ScopeDep, _: ViewDep) -> PlacementSummaryOut:
    now = utcnow()  # read-only: checks run in the live loop or on POST /placement/evaluate
    devices = _checked_devices(db, scope)
    rows = {p.device_id: p for p in db.scalars(select(DevicePlacement)).all()}
    counts = PlacementCounts()
    last: list = []  # type: ignore[type-arg]
    for d in devices:
        row = rows.get(d.id)
        if row is not None and row.last_checked_at is not None:
            last.append(row.last_checked_at)
        if pl.is_snoozed(row, now):
            counts.snoozed += 1
            continue
        status = row.status if row is not None else "unknown"
        setattr(counts, status, getattr(counts, status, 0) + 1)
    kinds = dict(db.execute(select(Room.kind, func.count()).group_by(Room.kind)).tuples().all())
    ranged = db.scalar(select(func.count(func.distinct(RoomIpRange.room_id)))) or 0
    return PlacementSummaryOut(
        counts=counts,
        total=len(devices),
        last_checked_at=max(last) if last else None,
        rooms_with_ranges=int(ranged),
        trading_rooms=int(kinds.get("trading", 0)),
        server_rooms=int(kinds.get("server", 0)),
        as_of=now,
    )


@router.get("/placement/devices", response_model=PlacementListOut)
def placement_devices(
    db: DbDep,
    scope: ScopeDep,
    _: ViewDep,
    status: Annotated[StatusFilter, Query()] = "attention",
) -> PlacementListOut:
    now = utcnow()
    devices = _checked_devices(db, scope)
    rows = {p.device_id: p for p in db.scalars(select(DevicePlacement)).all()}
    ctx = _light_ctx(db)
    names = _room_names(db)
    items: list[PlacementRowOut] = []
    for d in devices:
        row = rows.get(d.id)
        st = row.status if row is not None else "unknown"
        snoozed = pl.is_snoozed(row, now)
        keep = (
            status == "all"
            or (status == "snoozed" and snoozed)
            or (status == "attention" and st in ATTENTION and not snoozed)
            or (status == st and (not snoozed or st in ("ok", "unknown")))
        )
        if keep:
            items.append(_row_out(d, row, names, _headline(ctx, d, row)))
    order = {"role_misuse": 0, "moved": 1, "possible_move": 2, "unknown": 3, "ok": 4}
    items.sort(key=lambda r: (order.get(r.status, 5), (r.alias or r.hostname).lower()))
    return PlacementListOut(items=items, total=len(items), as_of=now)


@router.post("/placement/evaluate", response_model=PlacementSummaryOut)
def evaluate_everything(db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep) -> PlacementSummaryOut:
    """ "Check all now": one check of every PC (the same run the live loop does every 5 minutes)."""
    pl.maybe_run(db, provider, force=True)
    return placement_summary(db, scope, user)


@router.get("/devices/{device_id}/placement/chip", response_model=PlacementChipOut)
def device_placement_chip(device_id: int, db: DbDep, scope: ScopeDep, _: ViewDep) -> PlacementChipOut:
    """Light read for the chip on the device page: status and one line, no evidence or history."""
    d = _get_device(db, scope, device_id)
    row = db.get(DevicePlacement, d.id)
    return PlacementChipOut(
        device_id=d.id,
        status=row.status if row is not None else "unknown",
        snoozed=pl.is_snoozed(row, utcnow()),
        keep_in_room=bool(d.keep_in_room),
        last_checked_at=row.last_checked_at if row is not None else None,
        headline=_headline(_light_ctx(db), d, row),
    )


@router.get("/devices/{device_id}/placement", response_model=PlacementDetailOut)
def device_placement(device_id: int, db: DbDep, scope: ScopeDep, user: ViewDep) -> PlacementDetailOut:
    return _detail(db, scope, user, _get_device(db, scope, device_id))


@router.post("/devices/{device_id}/placement/evaluate", response_model=PlacementDetailOut)
def evaluate_now(
    device_id: int, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ViewDep
) -> PlacementDetailOut:
    """ "Check now": re-checks one PC (not counted as a second check in a row unless it sent new data)."""
    d = _get_device(db, scope, device_id)
    if pl.checked(d):
        pl.evaluate_device(db, provider, d, force=True)
        db.commit()
    return _detail(db, scope, user, d)


@router.post("/devices/{device_id}/placement/move-back", response_model=PlacementDetailOut)
def move_back(
    device_id: int, body: NoteIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep
) -> PlacementDetailOut:
    """ "Move it back": noted on the PC (and the alert) until a check sees it in its room again."""
    d = _managed_checked(db, scope, device_id)
    row = db.get(DevicePlacement, d.id)
    if row is None or row.status not in ATTENTION:
        raise ApiError(409, "in_place", "This PC is in its room: nothing to move back")
    now = utcnow()
    row.move_back_requested_at, row.move_back_requested_by = now, user.username
    note = (body.note or "").strip() or None
    pl.history(
        db,
        d.id,
        "move_back_requested",
        from_room=row.observed_room_id,
        to_room=d.room_id,
        by=user.username,
        note=note,
        at=now,
    )
    detail = {"room_id": d.room_id, "seen_room_id": row.observed_room_id, "note": note}
    audit.record(db, request, user, "placement.move_back", "device", d.id, detail, commit=False)
    db.commit()
    return _detail(db, scope, user, d)


@router.post("/devices/{device_id}/placement/change-room", response_model=PlacementDetailOut)
def change_room(
    device_id: int,
    body: ChangeRoomIn,
    request: Request,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    user: ManageDep,
) -> PlacementDetailOut:
    """ "Change its room": the PC's room becomes the given one, and where it is now becomes its baseline."""
    d = _managed_checked(db, scope, device_id)
    room = db.get(Room, body.room_id)
    if room is None or not scope.sees_room(room.id, room.branch_id):
        raise ApiError(404, "room_not_found", "Room not found")
    old = d.room_id
    d.room_id = room.id
    db.flush()
    note = (body.note or "").strip() or None
    pl.accept_position(
        db,
        provider,
        d,
        by=user.username,
        kind="room_changed",
        from_room=old,
        note=note or "Room changed to where the PC is now",
    )
    detail = {"from_room_id": old, "room_id": room.id, "note": note}
    audit.record(db, request, user, "placement.change_room", "device", d.id, detail, commit=False)
    db.commit()
    return _detail(db, scope, user, d)


@router.post("/devices/{device_id}/placement/rebaseline", response_model=PlacementDetailOut)
def rebaseline(
    device_id: int, body: NoteIn, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> PlacementDetailOut:
    """ "Accept new position": the PC stays in its room; how it looks now (port, monitors, gateway) is normal."""
    d = _managed_checked(db, scope, device_id)
    note = (body.note or "").strip() or None
    pl.accept_position(
        db, provider, d, by=user.username, kind="rebaselined", from_room=d.room_id, note=note or "New position accepted"
    )
    audit.record(db, request, user, "placement.rebaseline", "device", d.id, {"note": note}, commit=False)
    db.commit()
    return _detail(db, scope, user, d)


@router.post("/devices/{device_id}/placement/snooze", response_model=PlacementDetailOut)
def snooze(
    device_id: int, body: SnoozeIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep
) -> PlacementDetailOut:
    """ "Allow for a while": no placement or wrong-role alerts until it ends (hours 0 ends it now)."""
    from datetime import timedelta

    from .. import alerts

    d = _managed_checked(db, scope, device_id)
    reason = body.reason.strip()
    if body.hours > 0 and not reason:
        raise ApiError(422, "validation_error", "reason: say why this PC may stay like this")
    row = db.get(DevicePlacement, d.id)
    if row is None:
        row = DevicePlacement(device_id=d.id, status="unknown", confidence=0, evidence=[], mismatch_streak=0)
        db.add(row)
    now = utcnow()
    if body.hours == 0:
        row.snooze_until = row.snooze_reason = row.snoozed_by = None
        pl.history(db, d.id, "snoozed", to_room=d.room_id, by=user.username, note="Allowed time ended early", at=now)
    else:
        row.snooze_until = now + timedelta(hours=body.hours)
        row.snooze_reason, row.snoozed_by = reason, user.username
        pl.history(
            db,
            d.id,
            "snoozed",
            to_room=d.room_id,
            by=user.username,
            note=f"Allowed for {body.hours} h: {reason}",
            at=now,
        )
        for key in (f"placement:{d.id}", f"role:{d.id}"):
            alerts.resolve_alert(db, key=key, reason=f"Allowed for a while: {reason}", by=user.username)
    detail = {"hours": body.hours, "reason": reason or None}
    audit.record(db, request, user, "placement.snooze", "device", d.id, detail, commit=False)
    db.commit()
    return _detail(db, scope, user, d)


@router.post("/devices/{device_id}/placement/keep-in-room", response_model=PlacementDetailOut)
def keep_in_room(
    device_id: int, body: KeepIn, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> PlacementDetailOut:
    """ "Keep in this room" (request 102): on, the PC stays in its room whatever its IP and is never flagged as in the
    wrong room (wrong-role checks stay). Same right as moving PCs between rooms."""
    d = _managed_checked(db, scope, device_id)
    note = (body.note or "").strip() or None
    if bool(d.keep_in_room) != body.on:
        now = utcnow()
        d.keep_in_room = body.on
        d.keep_in_room_by, d.keep_in_room_at = (user.username, now) if body.on else (None, None)
        text = "Kept in this room by hand" if body.on else "No longer kept in this room by hand"
        pl.history(
            db,
            d.id,
            "keep_in_room" if body.on else "keep_in_room_off",
            to_room=d.room_id,
            by=user.username,
            note=note or text,
            at=now,
        )
        db.flush()
        pl.recheck_flagged(db, provider, only=d.id)
    audit.record(
        db,
        request,
        user,
        "placement.keep_in_room",
        "device",
        d.id,
        {"on": body.on, "room_id": d.room_id, "note": note},
        commit=False,
    )
    db.commit()
    return _detail(db, scope, user, d)


# ---- the IP-range switch (request 101) -------------------------------------------------------------------------


@router.get("/placement/settings", response_model=PlacementSettingsOut)
def placement_settings(db: DbDep, _: ViewDep) -> PlacementSettingsOut:
    return PlacementSettingsOut(use_ip_ranges=pl.use_ip_ranges(db))


@router.patch("/placement/settings", response_model=PlacementSettingsOut)
def update_placement_settings(
    body: PlacementSettingsIn, request: Request, db: DbDep, provider: ProviderDep, user: SuperAdminStepUpDep
) -> PlacementSettingsOut:
    """Turn placement by room IP ranges on or off (super admins, after "Confirm it's you"). Off: no wrong-room alert
    comes from IP ranges, nothing moves by them, and open alerts that only the ranges caused close at once."""
    before = pl.use_ip_ranges(db)
    if body.use_ip_ranges is not None and body.use_ip_ranges != before:
        set_setting(db, "placement.use_ip_ranges", body.use_ip_ranges, user)
        db.flush()
        if not body.use_ip_ranges:
            pl.recheck_flagged(db, provider)
        detail = {"use_ip_ranges": {"from": before, "to": body.use_ip_ranges}}
        audit.record(db, request, user, "placement.settings", detail=detail, commit=False)
    db.commit()
    return PlacementSettingsOut(use_ip_ranges=pl.use_ip_ranges(db))


# ---- room IP ranges -------------------------------------------------------------------------------------------------


def _range_out(r: RoomIpRange) -> IpRangeOut:
    try:
        size = pl._ip_int(r.end_ip) - pl._ip_int(r.start_ip) + 1
    except ValueError:
        size = 0
    return IpRangeOut(
        id=r.id,
        room_id=r.room_id,
        start_ip=r.start_ip,
        end_ip=r.end_ip,
        label=r.label,
        size=size,
        created_by=r.created_by,
        created_at=r.created_at,
    )


def _room(db: Session, scope: Scope, room_id: int) -> Room:
    room = db.get(Room, room_id)
    if room is None or not scope.sees_room(room.id, room.branch_id):
        raise not_found("Room")
    return room


@router.get("/rooms/{room_id}/ip-ranges", response_model=IpRangeList)
def list_ranges(room_id: int, db: DbDep, scope: ScopeDep, _: ViewDep) -> IpRangeList:
    room = _room(db, scope, room_id)
    rows = db.scalars(select(RoomIpRange).where(RoomIpRange.room_id == room.id)).all()
    items = sorted((_range_out(r) for r in rows), key=lambda r: pl._ip_int(r.start_ip))
    return IpRangeList(items=items)


@router.post("/rooms/{room_id}/ip-ranges", response_model=IpRangeOut, status_code=201)
def add_range(
    room_id: int, body: IpRangeIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep
) -> IpRangeOut:
    room = _room(db, scope, room_id)
    require_branch(scope, room.branch_id)
    try:
        first, last = pl.parse_range(body.start_ip, body.end_ip)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    clash = pl.overlapping(db, first, last)
    if clash is not None:
        other = db.get(Room, clash.room_id)
        where = "this room" if clash.room_id == room.id else (other.name if other is not None else "another room")
        msg = f"Overlaps {clash.start_ip} to {clash.end_ip} of {where}. Each address can belong to one room only."
        raise ApiError(409, "range_overlap", msg)
    r = RoomIpRange(room_id=room.id, start_ip=first, end_ip=last, label=body.label.strip(), created_by=user.username)
    db.add(r)
    db.flush()
    detail = {"room_id": room.id, "start_ip": first, "end_ip": last, "label": r.label}
    audit.record(db, request, user, "room.ip_range_add", "room", room.id, detail, commit=False)
    db.commit()
    return _range_out(r)


@router.delete("/rooms/{room_id}/ip-ranges/{range_id}", status_code=204)
def delete_range(
    room_id: int, range_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep
) -> Response:
    room = _room(db, scope, room_id)
    require_branch(scope, room.branch_id)
    r = db.get(RoomIpRange, range_id)
    if r is None or r.room_id != room.id:
        raise not_found("IP range")
    detail = {"room_id": room.id, "start_ip": r.start_ip, "end_ip": r.end_ip, "label": r.label}
    audit.record(db, request, user, "room.ip_range_delete", "room", room.id, detail, commit=False)
    db.delete(r)
    db.commit()
    return Response(status_code=204)
