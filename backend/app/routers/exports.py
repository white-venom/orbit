"""PDF exports (T9). The browser builds each PDF from data the user can already see (the same API calls as the page),
so the server only:

- GET  /exports/info   {firm_name}: the name printed above the title (Reports settings; "" = none)
- POST /exports/log    {page, title, sections, rows, device_id?} -> 204: the audit entry "export.pdf" for a saved PDF

Any signed-in user (each page's data API checks its own right). Never the exported data itself in the audit log.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .. import audit
from ..app_settings import get_setting
from ..deps import DbDep, ScopeDep, UserDep
from ..models import Device
from ..software import CONTROL_CHARS

router = APIRouter(tags=["exports"])
FIRM_NAME_KEY = "reports.firm_name"

Key = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")]


class ExportInfoOut(BaseModel):
    firm_name: str


class ExportLogIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: Key
    title: str = Field(default="", max_length=200)
    sections: list[Key] = Field(default_factory=list, max_length=40)
    rows: int = Field(ge=0, le=10_000_000)
    device_id: int | None = Field(default=None, ge=1)


@router.get("/exports/info", response_model=ExportInfoOut)
def export_info(db: DbDep, _: UserDep) -> ExportInfoOut:
    value = get_setting(db, FIRM_NAME_KEY)
    return ExportInfoOut(firm_name=value.strip() if isinstance(value, str) else "")


@router.post("/exports/log", status_code=204)
def log_export(body: ExportLogIn, request: Request, db: DbDep, scope: ScopeDep, user: UserDep) -> Response:
    detail: dict[str, Any] = {
        "page": body.page,
        # One line, no control characters: the title is typed by the user.
        "title": " ".join(CONTROL_CHARS.sub(" ", body.title).split())[:200],
        "sections": list(dict.fromkeys(body.sections)),
        "rows": body.rows,
        "format": "pdf",
    }
    target_type: str | None = None
    target_id: int | None = None
    if body.device_id is not None:
        # Name the device only when this user may see it (the audit page shows its current host name).
        device = db.get(Device, body.device_id)
        if device is not None and scope.sees_device(device):
            target_type, target_id = "device", device.id
    audit.record(db, request, user, "export.pdf", target_type, target_id, detail)
    return Response(status_code=204)
