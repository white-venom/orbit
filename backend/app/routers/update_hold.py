"""Hold PC Helper updates on one PC (app/update_hold.py).

- GET    /devices/{id}/agent/update-hold   what the device page shows
- PUT    /devices/{id}/agent/update-hold   {mode: "restart" | "date", until?, reason}: devices.manage; audited
- DELETE /devices/{id}/agent/update-hold   clear it; devices.manage; audited
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from .. import update_hold as uh
from ..control import record_control, require_device_control
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import ApiError, not_found
from ..models import Device
from ..timeutil import as_utc, iso, parse_ts, utcnow

router = APIRouter(tags=["agent-updates"])

ACTION_SET = "agent.update_hold_set"
ACTION_CLEAR = "agent.update_hold_clear"
MAX_DAYS = 90


class HoldOut(BaseModel):
    held: bool
    text: str | None  # "held: <reason> (until ...)"
    reason: str | None
    until: str | None
    until_restart: bool
    set_by: str | None
    set_at: str | None


class HoldIn(BaseModel):
    mode: Literal["restart", "date"] = "restart"
    until: str | None = Field(default=None, max_length=40)  # mode "date": an ISO date or time, at most 90 days away
    reason: str = Field(default="", max_length=120)


def view(db: DbDep, d: Device, now: datetime) -> HoldOut:
    entry = uh.get(db, d, now)
    if entry is None:
        return HoldOut(held=False, text=None, reason=None, until=None, until_restart=False, set_by=None, set_at=None)
    return HoldOut(
        held=True,
        text=uh.hold_text(db, d, now),
        reason=str(entry.get("reason") or "") or None,
        until=entry.get("until"),
        until_restart=bool(entry.get("restart")),
        set_by=entry.get("set_by"),
        set_at=entry.get("set_at"),
    )


@router.get("/devices/{device_id}/agent/update-hold", response_model=HoldOut)
def get_hold(device_id: int, db: DbDep, user: UserDep, scope: ScopeDep) -> HoldOut:
    d = db.get(Device, device_id)
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    return view(db, d, utcnow())


@router.put("/devices/{device_id}/agent/update-hold", response_model=HoldOut)
def put_hold(device_id: int, body: HoldIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> HoldOut:
    d = require_device_control("devices.manage", ACTION_SET)(device_id, request, db, user, scope).device
    now = utcnow()
    until: datetime | None = None
    if body.mode == "date":
        parsed = parse_ts(body.until or "")
        if parsed is None:
            raise ApiError(422, "bad_date", "Pick the date the hold ends")
        until = as_utc(parsed)
        if until <= now or until > now + timedelta(days=MAX_DAYS):
            raise ApiError(422, "bad_date", f"The hold must end within the next {MAX_DAYS} days")
    reason = body.reason.strip() or "held by an admin"
    uh.set_hold(db, d, reason, user.username, now, until=until, until_restart=body.mode == "restart")
    db.commit()
    record_control(
        db,
        request,
        user,
        ACTION_SET,
        d,
        "ok",
        detail={"mode": body.mode, "until": iso(until) if until else None, "reason": reason},
    )
    return view(db, d, now)


@router.delete("/devices/{device_id}/agent/update-hold", response_model=HoldOut)
def delete_hold(device_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> HoldOut:
    d = require_device_control("devices.manage", ACTION_CLEAR)(device_id, request, db, user, scope).device
    now = utcnow()
    had = uh.clear_hold(db, d, now)
    db.commit()
    record_control(db, request, user, ACTION_CLEAR, d, "ok", detail={"was_held": had})
    return view(db, d, now)
