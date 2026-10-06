"""Response shapes of the PC data endpoints (routers/pc_data.py, docs/api-contract.md "Phase 2b")."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

from .timeutil import Ts

DeviceEventKind = Literal[
    "usb_connected",
    "usb_removed",
    "usb_at_boot",
    "usb_unseen",
    "bsod",
    "app_crash",
    "app_hang",
    "admin_added",
    "admin_removed",
    "hw_changed",
]


class AppSecondsOut(BaseModel):
    app: str  # process name, lower case, e.g. "excel"
    title: str | None = None  # the program's description, e.g. "Microsoft Excel"
    seconds: int


class ActivityUserOut(BaseModel):
    username: str
    # null without reports.work_hours (the entry is there only for its apps)
    first_active_at: Ts | None = None
    last_active_at: Ts | None = None
    active_seconds: int | None = None
    idle_seconds: int | None = None
    apps: list[AppSecondsOut] = Field(default_factory=list)  # empty without reports.app_usage; top 10


class ActivityTotalsOut(BaseModel):
    users: int  # Windows users with activity that day
    first_active_at: Ts | None = None
    last_active_at: Ts | None = None
    active_seconds: int  # added up over the users
    idle_seconds: int


class ActivityDayOut(BaseModel):
    day: date  # IST day
    totals: ActivityTotalsOut
    users: list[ActivityUserOut] = Field(default_factory=list)  # empty without reports.work_hours / app_usage


class DeviceActivityOut(BaseModel):
    device_id: int
    work_hours: bool  # the caller sees per-user work hours (reports.work_hours)
    app_usage: bool  # the caller sees per-user apps (reports.app_usage)
    needs_agent: bool  # no data at all and the agent is older than 0.2.4
    last_update: Ts | None = None
    days: list[ActivityDayOut]


class DeviceEventOut(BaseModel):
    id: int
    at: Ts
    kind: DeviceEventKind
    title: str
    detail: dict[str, Any] = Field(default_factory=dict)


class DeviceEventListOut(BaseModel):
    items: list[DeviceEventOut]
    total: int  # matching the kind filter
    counts: dict[str, int]  # every kind of this device, unfiltered
    needs_agent: bool  # no events at all and the agent is older than 0.2.4
