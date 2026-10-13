"""Phase 2b API: PC data from agent 0.2.4 on the device page (app/pc_data.py).

- GET /devices/{id}/activity?days=7         work hours and app usage per IST day, today first
- GET /devices/{id}/events?kind=&limit=&offset=   USB drives, blue screens, app crashes / hangs, admin changes

Both need `devices.view` and the device in the user's scope (404 otherwise, like /devices/{id}).
Personal data rule for /activity: per-user work hours need `reports.work_hours`, per-user app lists need
`reports.app_usage`. Without either, each day has only its totals (active / idle seconds, first / last activity,
number of users) and no user names.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from .. import pc_data as core
from ..deps import DbDep, ScopeDep, require_permission
from ..errors import ApiError, not_found
from ..models import Device, User
from ..pc_data_schemas import DeviceActivityOut, DeviceEventListOut
from ..permissions import has_permission
from ..views import device_query

router = APIRouter(tags=["pc data"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]


def _device(db: DbDep, scope: ScopeDep, device_id: int) -> Device:
    d = db.scalars(device_query().where(Device.id == device_id)).unique().one_or_none()
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    return d


@router.get("/devices/{device_id}/activity", response_model=DeviceActivityOut)
def device_activity(
    device_id: int,
    db: DbDep,
    scope: ScopeDep,
    user: ViewDep,
    days: Annotated[int, Query(ge=1, le=31)] = 7,
) -> DeviceActivityOut:
    d = _device(db, scope, device_id)
    data = core.activity_view(
        db,
        d,
        days,
        work_hours=has_permission(user, "reports.work_hours"),
        app_usage=has_permission(user, "reports.app_usage"),
    )
    return DeviceActivityOut.model_validate(data)


@router.get("/devices/{device_id}/events", response_model=DeviceEventListOut)
def device_events(
    device_id: int,
    db: DbDep,
    scope: ScopeDep,
    _: ViewDep,
    kind: Annotated[str | None, Query(max_length=200, description="One kind or several, comma-separated")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
    from_: Annotated[
        datetime | None, Query(alias="from", description="Events at or after (the PDF export's dates)")
    ] = None,
    to: datetime | None = None,
) -> DeviceEventListOut:
    kinds = [k.strip() for k in (kind or "").split(",") if k.strip()]
    bad = [k for k in kinds if k not in core.EVENT_KINDS]
    if bad:
        raise ApiError(422, "validation_error", f"kind: unknown value {bad[0]!r}")
    d = _device(db, scope, device_id)
    return DeviceEventListOut.model_validate(core.event_list(db, d, kinds or None, limit, offset, from_, to))
