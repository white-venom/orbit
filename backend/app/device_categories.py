"""Device categories: what a PC is used for (Trading, Dealer desk, Back office, Accounts, KYC, Risk, IT, Server,
Development, Management, Front desk...). Super admins keep the list (Admin > Categories, routers/device_categories.py).
The PC's user picks one in Orbit Setup or the tray's "Change details" (app/setup.py); admins change it on the device
page (PATCH /devices/{id} category_id) and on Pending (approve with category_id).

"Protect during market hours" (DeviceCategory.market_hours_guard) replaced Phase 2b's "Trading PC" flag: a device in
such a category is a trading PC for the market-hours rules (Device.trading_pc, read by power.on_trading_network:
restart / shutdown / sleep, Windows updates, Phase 3's change window, alerts and PC placement). Migration 0022 moved
every "Trading PC" to the category "Trading", so the category is the only source; the old column trading_pc stays as a
copy that is never read (Device.trading_pc_copy, kept equal by a flush hook in models.py and by clear_from).

The category "Trading" is built in: it is always protected during market hours and can't be renamed or deleted, so
the Power menu's "Trading PC" switch (POST /devices/{id}/trading-pc, mark_trading) always has it to move a PC into.
Other categories may be protected too (Dealer desk is by default).

Taking the guard away from a device (its category changes from a protected one to another, or a category loses the
guard) lowers the power rules for it: on the dashboard it needs "Confirm it's you" and the Power control right, and it
always leaves a warning event `power_rule_cleared` (security review B10). The PC itself ("Change details") can never
take it away from an approved device (category_locked).

The defaults are made once: by migration 0022, or on the first start of a database made without migrations (tests,
ensure_defaults). The marker in app_settings keeps deleted categories from coming back at the next start; the
built-in "Trading" is made again if it is ever missing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, object_session

from .models import AppSetting, Device, DeviceCategory, Enrollment, Event
from .timeutil import utcnow

# Colour slots of the design palette (frontend lib/categories.ts maps them to the theme's colours). No red: it reads
# as "critical" everywhere else in Orbit.
COLORS: tuple[str, ...] = ("blue", "teal", "violet", "pink", "amber", "green", "orange", "slate")
DEFAULT_COLOR = "slate"
NAME_MAX = 40
MAX_CATEGORIES = 100
SEEDED_KEY = "device_categories.seeded"
TRADING = "Trading"
TRADING_COLOR = "blue"
# (name, colour slot, protect during market hours): the office's usual desks (same list as migration 0022).
DEFAULTS: tuple[tuple[str, str, bool], ...] = (
    (TRADING, TRADING_COLOR, True),
    ("Dealer desk", "violet", True),
    ("Back office", "teal", False),
    ("Accounts", "green", False),
    ("KYC", "pink", False),
    ("Risk", "orange", False),
    ("IT", "slate", False),
    ("Server", "amber", False),
    ("Development", "blue", False),
    ("Management", "violet", False),
    ("Front desk", "teal", False),
)

GUARD_EVENT = "power_rule_cleared"
PC_ACTOR = "a Windows administrator on the PC"
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SPACES = re.compile(r"\s+")


class CategoryError(Exception):
    """A refusal with an HTTP status, a code and a plain-English message (the routers turn it into an ApiError)."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


INVALID_CATEGORY = "Choose a category from the list."
BUILT_IN = f'"{TRADING}" is built in: it always protects its PCs during market hours and can\'t be renamed or deleted.'
PC_LOCKED = (
    "This PC is protected during market hours (category {name}). Only IT can change its category, on the Orbit "
    "dashboard."
)


def invalid_category() -> CategoryError:
    return CategoryError(422, "invalid_category", INVALID_CATEGORY)


def built_in() -> CategoryError:
    return CategoryError(409, "category_built_in", BUILT_IN)


# ---- the list ----------------------------------------------------------------------------------------------------


def ordered(db: Session) -> list[DeviceCategory]:
    """Every category in the admins' order (then by name)."""
    return list(
        db.scalars(
            select(DeviceCategory).order_by(DeviceCategory.sort, func.lower(DeviceCategory.name), DeviceCategory.id)
        )
    )


def is_built_in(cat: DeviceCategory) -> bool:
    return cat.name == TRADING


def ref(cat: DeviceCategory | None) -> dict[str, Any] | None:
    """The device list's / device page's `category` (null = none)."""
    if cat is None:
        return None
    return {"id": cat.id, "name": cat.name, "color": cat.color, "market_hours_guard": cat.market_hours_guard}


def setup_list(db: Session) -> list[dict[str, Any]]:
    """For Orbit Setup and the tray's "Change details": id, name and colour, in order (no guard: that is IT's)."""
    return [{"id": c.id, "name": c.name, "color": c.color} for c in ordered(db)]


def find(db: Session, category_id: int | None) -> DeviceCategory | None:
    """The category with this id; None for None. Raises 422 invalid_category for an id that doesn't exist."""
    if category_id is None:
        return None
    cat = db.get(DeviceCategory, category_id)
    if cat is None:
        raise invalid_category()
    return cat


def in_use(db: Session) -> dict[int, int]:
    """category id -> devices in it (retired devices left out)."""
    rows = db.execute(
        select(Device.category_id, func.count())
        .where(Device.category_id.is_not(None), Device.state != "retired")
        .group_by(Device.category_id)
    ).all()
    return {int(cid): int(n) for cid, n in rows}


def clean_name(raw: str | None) -> str:
    """Trimmed, inner spaces collapsed, 1-40 characters, no control characters."""
    text = _SPACES.sub(" ", (raw or "").strip())
    if not text:
        raise CategoryError(422, "validation_error", "name: must not be empty")
    if _CONTROL.search(raw or ""):
        raise CategoryError(422, "validation_error", "name: remove the special characters")
    if len(text) > NAME_MAX:
        raise CategoryError(422, "validation_error", f"name: at most {NAME_MAX} characters")
    return text


def name_taken(db: Session, name: str, except_id: int | None = None) -> bool:
    q = select(DeviceCategory.id).where(func.lower(DeviceCategory.name) == name.lower())
    if except_id is not None:
        q = q.where(DeviceCategory.id != except_id)
    return db.scalar(q.limit(1)) is not None


def name_in_use() -> CategoryError:
    return CategoryError(409, "category_exists", "A category with this name already exists.")


def next_sort(db: Session) -> int:
    top = db.scalar(select(func.max(DeviceCategory.sort)))
    return int(top) + 1 if top is not None else 0


def trading_category(db: Session) -> DeviceCategory:
    """The built-in "Trading" category, always protected during market hours. Made (or protected) again when it is
    missing or lost the guard (only possible by editing the database by hand)."""
    cat = db.scalar(select(DeviceCategory).where(DeviceCategory.name == TRADING))
    now = utcnow()
    if cat is None:
        cat = DeviceCategory(
            name=TRADING, color=TRADING_COLOR, market_hours_guard=True, sort=-1, created_at=now, updated_at=now
        )
        db.add(cat)
        db.flush()
    elif not cat.market_hours_guard:
        cat.market_hours_guard = True
        cat.updated_at = now
    return cat


def ensure_defaults(db: Session) -> bool:
    """The first start of a database made without migrations: the default list. Never again once the marker is set
    (migration 0022 sets it too), so deleted categories stay deleted; the built-in "Trading" is always there.
    Returns True when it made the list."""
    if db.get(AppSetting, SEEDED_KEY) is not None:
        trading_category(db)
        db.commit()
        return False
    now = utcnow()
    if db.scalar(select(DeviceCategory.id).limit(1)) is None:
        for i, (name, color, guard) in enumerate(DEFAULTS):
            db.add(
                DeviceCategory(name=name, color=color, market_hours_guard=guard, sort=i, created_at=now, updated_at=now)
            )
        db.flush()
    trading_category(db)
    db.add(AppSetting(key=SEEDED_KEY, value=True, updated_by="orbit", updated_at=now))
    db.commit()
    return True


# ---- the market-hours guard ----------------------------------------------------------------------------------------


def lowers_guard(d: Device, new: DeviceCategory | None) -> bool:
    """Moving the device to `new` takes "protected during market hours" away from it."""
    return d.trading_pc and not (new is not None and new.market_hours_guard)


def note_guard_cleared(
    db: Session, d: Device, who: str, old: DeviceCategory | None, new: DeviceCategory | None
) -> None:
    """One warning event: the device is no longer protected during market hours (security review B10)."""
    was = old.name if old is not None else "none"
    to = new.name if new is not None else "no category"
    db.add(
        Event(
            severity="warning",
            kind=GUARD_EVENT,
            title=(
                f'{d.alias or d.hostname}: category "{was}" changed to "{to}" by {who}; it can be restarted in market '
                "hours again"
            )[:255],
            device_id=d.id,
            room_id=d.room_id,
        )
    )


def set_category(
    db: Session, d: Device, new: DeviceCategory | None, who: str, *, note: bool = True
) -> dict[str, Any] | None:
    """Put the device in `new` (None = no category). Returns the audit change {from, to} (names) or None when
    nothing changed. Taking the guard away from an approved device leaves the warning event (note=False: the caller
    leaves its own); the caller checks step-up and rights first where a person on the dashboard does it."""
    old = d.category
    if (old.id if old is not None else None) == (new.id if new is not None else None):
        return None
    lowered = d.state == "approved" and lowers_guard(d, new)
    d.category_id = new.id if new is not None else None
    d.category = new
    if lowered and note:
        note_guard_cleared(db, d, who, old, new)
    return {"from": old.name if old is not None else None, "to": new.name if new is not None else None}


def mark_trading(d: Device, on: bool, db: Session | None = None) -> dict[str, Any] | None:
    """The Power menu's "Trading PC" switch (and older code): on = the built-in "Trading" category unless the device
    is already protected; off = no category when its category is protected. No event here: the caller audits it.
    Returns the change like set_category."""
    s = db if db is not None else object_session(d)
    if s is None:
        raise RuntimeError("mark_trading: the device is not in a database session")
    if on == d.trading_pc:
        return None
    return set_category(s, d, trading_category(s) if on else None, "", note=False)


def pc_locked(d: Device, new: DeviceCategory | None) -> CategoryError | None:
    """The PC's own "Change details" may not take "protected during market hours" away from an approved device."""
    if d.state == "approved" and lowers_guard(d, new):
        name = d.category.name if d.category is not None else TRADING
        return CategoryError(409, "category_locked", PC_LOCKED.format(name=f'"{name}"'))
    return None


def guard_lost_event(db: Session, cat: DeviceCategory, who: str, devices: int) -> None:
    """A category no longer protects its devices during market hours (one warning event for the whole category)."""
    db.add(
        Event(
            severity="warning",
            kind=GUARD_EVENT,
            title=(
                f'Category "{cat.name}" no longer protected during market hours (by {who}); its {devices} '
                f"{'device' if devices == 1 else 'devices'} can be restarted in market hours again"
            )[:255],
        )
    )


def clear_from(db: Session, cat: DeviceCategory) -> int:
    """Before a category is deleted: its devices and enrollments get no category (and the trading_pc copy goes off
    with it). Returns the devices moved (retired ones included)."""
    res = db.execute(
        update(Device)
        .where(Device.category_id == cat.id)
        .values({Device.category_id: None, Device.trading_pc_copy: False})
        .execution_options(synchronize_session="fetch")
    )
    db.execute(
        update(Enrollment)
        .where(Enrollment.category_id == cat.id)
        .values(category_id=None)
        .execution_options(synchronize_session="fetch")
    )
    return int(getattr(res, "rowcount", 0) or 0)


def seed_demo(db: Session) -> None:
    """Demo mode (right after the demo data): the dealer PC on the trading LAN is "Trading", servers are "Server", and a
    few PCs get the category their desk suggests. No other device is protected during market hours."""
    from .providers.demo import DEMO_TRADING_PC

    by_name = {c.name: c for c in ordered(db)}
    named = {DEMO_TRADING_PC: TRADING, "HO-R3-PC05": "IT", "BR1-R1-PC02": "Accounts", "HO-R2-PC03": "Back office"}
    for d in db.scalars(select(Device).where(Device.state != "retired", Device.category_id.is_(None))):
        name = named.get(d.hostname) or ("Server" if d.type in ("server", "rdp_server") else None)
        cat = by_name.get(name) if name else None
        if cat is not None:
            d.category_id = cat.id
    db.commit()


def reorder(db: Session, ids: Iterable[int]) -> list[DeviceCategory]:
    """The new order: the given ids first in that order, any others after them in their old order."""
    cats = ordered(db)
    by_id = {c.id: c for c in cats}
    wanted = [by_id[i] for i in dict.fromkeys(ids) if i in by_id]
    rest = [c for c in cats if c not in wanted]
    now = utcnow()
    for i, c in enumerate([*wanted, *rest]):
        if c.sort != i:
            c.sort = i
            c.updated_at = now
    db.flush()
    return ordered(db)
