"""Device categories (Admin > Categories, app/device_categories.py): what each PC is used for.

- GET    /device-categories               the list in order, with the devices in each (devices.view)
- POST   /device-categories               add one (super admin)
- PATCH  /device-categories/{id}          rename, colour, "protect during market hours" (super admin; changing the
                                          protection needs "Confirm it's you")
- POST   /device-categories/order         the new order (super admin)
- DELETE /device-categories/{id}          remove one (super admin + "Confirm it's you"); one with devices only with
                                          ?reassign=none (its devices then have no category)
The built-in "Trading" can be recoloured and moved in the order, never renamed, deleted or unprotected (409
category_built_in). Every change is audited (device_category.*). A device's own category: PATCH /devices/{id}
category_id.
"""

from __future__ import annotations

from typing import Annotated, Literal, get_args

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

from .. import audit
from .. import device_categories as dc
from ..deps import DbDep, SuperAdminDep, check_step_up, require_permission
from ..errors import ApiError, not_found
from ..models import DeviceCategory, User
from ..timeutil import Ts, utcnow

router = APIRouter(prefix="/device-categories", tags=["device categories"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]
Color = Literal["blue", "teal", "violet", "pink", "amber", "green", "orange", "slate"]
assert set(get_args(Color)) == set(dc.COLORS)


class CategoryOut(BaseModel):
    id: int
    name: str
    color: str
    market_hours_guard: bool
    built_in: bool  # "Trading": always protected during market hours, never renamed or deleted
    sort: int
    devices: int  # devices in it now (retired ones left out)
    created_at: Ts
    updated_at: Ts


class CategoryList(BaseModel):
    items: list[CategoryOut]
    colors: list[str]


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    color: Color = "slate"
    market_hours_guard: bool = False


class CategoryPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    color: Color | None = None
    market_hours_guard: bool | None = None


class OrderIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=dc.MAX_CATEGORIES)


def _api(exc: dc.CategoryError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail)


def _out(c: DeviceCategory, used: dict[int, int]) -> CategoryOut:
    return CategoryOut(
        id=c.id,
        name=c.name,
        color=c.color if c.color in dc.COLORS else dc.DEFAULT_COLOR,
        market_hours_guard=c.market_hours_guard,
        built_in=dc.is_built_in(c),
        sort=c.sort,
        devices=used.get(c.id, 0),
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


def _list(db: DbDep) -> CategoryList:
    used = dc.in_use(db)
    return CategoryList(items=[_out(c, used) for c in dc.ordered(db)], colors=list(dc.COLORS))


def _get(db: DbDep, category_id: int) -> DeviceCategory:
    c = db.get(DeviceCategory, category_id)
    if c is None:
        raise not_found("Category")
    return c


def _who(user: User) -> str:
    return (user.full_name or "").strip() or user.username


def _step_up(request: Request, db: DbDep, user: User, action: str, c: DeviceCategory) -> None:
    """Changing who is protected during market hours, and deleting, need "Confirm it's you" (refusals audited)."""
    try:
        check_step_up(request, user)
    except ApiError:
        audit.record(
            db,
            request,
            user,
            action,
            "device_category",
            c.id,
            {"name": c.name, "result": "refused", "reason": "step_up_required"},
        )
        raise


def _clean(raw: str) -> str:
    try:
        return dc.clean_name(raw)
    except dc.CategoryError as exc:
        raise _api(exc) from exc


@router.get("", response_model=CategoryList)
def list_categories(db: DbDep, _: ViewDep) -> CategoryList:
    return _list(db)


@router.post("", response_model=CategoryOut, status_code=201)
def create_category(body: CategoryIn, request: Request, db: DbDep, user: SuperAdminDep) -> CategoryOut:
    name = _clean(body.name)
    if dc.name_taken(db, name):
        raise _api(dc.name_in_use())
    if len(dc.ordered(db)) >= dc.MAX_CATEGORIES:
        raise ApiError(409, "too_many_categories", f"At most {dc.MAX_CATEGORIES} categories")
    now = utcnow()
    c = DeviceCategory(
        name=name,
        color=body.color,
        market_hours_guard=body.market_hours_guard,
        sort=dc.next_sort(db),
        created_at=now,
        updated_at=now,
    )
    db.add(c)
    db.flush()
    audit.record(
        db,
        request,
        user,
        "device_category.create",
        "device_category",
        c.id,
        {"name": name, "color": body.color, "market_hours_guard": body.market_hours_guard},
        commit=False,
    )
    db.commit()
    return _out(c, {})


@router.post("/order", response_model=CategoryList)
def order_categories(body: OrderIn, request: Request, db: DbDep, user: SuperAdminDep) -> CategoryList:
    cats = dc.reorder(db, body.ids)
    audit.record(
        db, request, user, "device_category.reorder", None, None, {"order": [c.name for c in cats]}, commit=False
    )
    db.commit()
    return _list(db)


@router.patch("/{category_id}", response_model=CategoryOut)
def update_category(
    category_id: int, body: CategoryPatch, request: Request, db: DbDep, user: SuperAdminDep
) -> CategoryOut:
    c = _get(db, category_id)
    name = _clean(body.name) if body.name is not None else None
    if dc.is_built_in(c) and ((name is not None and name != c.name) or body.market_hours_guard is False):
        raise _api(dc.built_in())
    changes: dict[str, dict[str, object]] = {}
    if body.market_hours_guard is not None and body.market_hours_guard != c.market_hours_guard:
        _step_up(request, db, user, "device_category.update", c)
    if name is not None and name != c.name:
        if dc.name_taken(db, name, except_id=c.id):
            raise _api(dc.name_in_use())
        changes["name"] = {"from": c.name, "to": name}
        c.name = name
    if body.color is not None and body.color != c.color:
        changes["color"] = {"from": c.color, "to": body.color}
        c.color = body.color
    used = dc.in_use(db)
    if body.market_hours_guard is not None and body.market_hours_guard != c.market_hours_guard:
        changes["market_hours_guard"] = {"from": c.market_hours_guard, "to": body.market_hours_guard}
        if not body.market_hours_guard and used.get(c.id):
            dc.guard_lost_event(db, c, _who(user), used[c.id])
        c.market_hours_guard = body.market_hours_guard
    if changes:
        c.updated_at = utcnow()
        audit.record(
            db,
            request,
            user,
            "device_category.update",
            "device_category",
            c.id,
            {"name": c.name, "changes": changes, "devices": used.get(c.id, 0)},
            commit=False,
        )
        db.commit()
    return _out(c, used)


@router.delete("/{category_id}", status_code=204)
def delete_category(
    category_id: int,
    request: Request,
    db: DbDep,
    user: SuperAdminDep,
    reassign: Annotated[Literal["none"] | None, Query()] = None,
) -> Response:
    """Only an unused category, or with ?reassign=none: its devices are left without a category."""
    c = _get(db, category_id)
    if dc.is_built_in(c):
        raise _api(dc.built_in())
    used = dc.in_use(db).get(c.id, 0)
    if used and reassign != "none":
        noun = "device is" if used == 1 else "devices are"
        raise ApiError(
            409,
            "category_in_use",
            f"{used} {noun} in this category. Move them to another category first, or delete it and leave them "
            "without a category.",
        )
    _step_up(request, db, user, "device_category.delete", c)
    if used and c.market_hours_guard:
        dc.guard_lost_event(db, c, _who(user), used)
    cleared = dc.clear_from(db, c)
    audit.record(
        db,
        request,
        user,
        "device_category.delete",
        "device_category",
        c.id,
        {"name": c.name, "market_hours_guard": c.market_hours_guard, "devices_cleared": cleared},
        commit=False,
    )
    db.delete(c)
    db.commit()
    return Response(status_code=204)
