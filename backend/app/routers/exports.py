"""PDF exports (T9). The browser builds each PDF from data the user can already see (the same API calls as the page),
so the server only:

- GET  /exports/info   {firm_name}: the name printed above the title (Reports settings; "" = none)
- POST /exports/log    {page, title, note?, sections, rows, device_id?} -> 204: the audit entry "export.pdf" for a saved
                       PDF. Best effort: the browser sends it after the file is saved and ignores a failure.

Any signed-in user (each page's data API checks its own right). Never the exported data itself in the audit log.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .. import audit
from ..app_settings import get_setting
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import ApiError
from ..models import Device

router = APIRouter(tags=["exports"])
FIRM_NAME_KEY = "reports.firm_name"

# Every page with an Export button (frontend/src/lib/export/registry.ts; registry.test.ts checks both lists agree).
EXPORT_PAGES = frozenset(
    {
        "overview",
        "devices",
        "device",
        "placement",
        "pending",
        "rdp",
        "logins",
        "security",
        "alerts",
        "lines",
        "firewalls",
        "networks",
        "network-devices",
        "usage",
        "jobs",
        "job",
        "scripts",
        "software",
        "power-schedules",
        "messages",
        "windows-updates",
        "restrictions",
        "work-hours",
        "app-usage",
        "copy-paste",
        "compliance",
        "locations",
        "install-codes",
        "staff",
        "categories",
        "agent-updates",
        "audit",
    }
)
# 30 saved PDFs a minute per user is far more than a person makes; more is a script filling the audit log.
LOG_LIMIT = (30, 60.0)

# C0 / C1 controls and the bidi controls that could make an audit line read differently than it was typed.
UNSAFE_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")

Key = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")]


def clean_line(value: str, limit: int) -> str:
    """One line of plain text: controls and bidi marks become spaces, spaces collapse."""
    return " ".join(UNSAFE_CHARS.sub(" ", value).split())[:limit]


class ExportInfoOut(BaseModel):
    firm_name: str


class ExportLogIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: Key
    title: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=500)
    sections: list[Key] = Field(default_factory=list, max_length=40)
    rows: int = Field(ge=0, le=10_000_000)
    device_id: int | None = Field(default=None, ge=1)

    @field_validator("page")
    @classmethod
    def known_page(cls, v: str) -> str:
        if v not in EXPORT_PAGES:
            raise ValueError("unknown page")
        return v


@router.get("/exports/info", response_model=ExportInfoOut)
def export_info(db: DbDep, _: UserDep) -> ExportInfoOut:
    value = get_setting(db, FIRM_NAME_KEY)
    return ExportInfoOut(firm_name=value.strip() if isinstance(value, str) else "")


@router.post("/exports/log", status_code=204)
def log_export(body: ExportLogIn, request: Request, db: DbDep, scope: ScopeDep, user: UserDep) -> Response:
    wait = request.app.state.agent_limiter.hit(f"export-log:{user.id}", *LOG_LIMIT)
    if wait:
        raise ApiError(429, "too_many_requests", "Too many exports; try again in a minute", {"Retry-After": str(wait)})
    detail: dict[str, Any] = {
        "page": body.page,
        "title": clean_line(body.title, 200),
        "sections": list(dict.fromkeys(body.sections)),
        "rows": body.rows,
        "format": "pdf",
    }
    note = clean_line(body.note, 500)
    if note:
        detail["note"] = note
    target_type: str | None = None
    target_id: int | None = None
    if body.device_id is not None:
        # Name the device only when this user may see it (the audit page shows its current host name).
        device = db.get(Device, body.device_id)
        if device is not None and scope.sees_device(device):
            target_type, target_id = "device", device.id
    audit.record(db, request, user, "export.pdf", target_type, target_id, detail)
    return Response(status_code=204)
