"""The copy-paste report API (app/clipboard.py, docs/clipboard-report.md).

- GET /reports/clipboard        ?from=&to=&branch_id=&room_id=&device_id=&username=&kind=
                                summary, a bar per day, top users and apps, the newest rows
- GET /reports/clipboard.xlsx   same filters: sheets Copies, By user, By app, About (audited)
- GET /reports/clipboard/{id}   one record with every detail (a record with a text preview: the view is audited)

Right reports.clipboard; only devices in the user's MANAGE scope (personal data). Dates are IST days, both included;
the default is the last 7 days; at most 92 days (core.MAX_DAYS). Copies only: Windows has no paste event.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel

from .. import audit
from .. import clipboard as core
from ..deps import DbDep, ScopeDep, require_permission
from ..errors import not_found
from ..models import User
from ..reports import ReportFilter, xlsx_name
from ..timeutil import Ts, utcnow
from .reports import FromQ, ToQ, UserQ, _filter_names, _meta, _xlsx

router = APIRouter(tags=["reports"])
ClipDep = Annotated[User, Depends(require_permission("reports.clipboard"))]
ClipKind = Literal["text", "files", "image", "other", "excluded", "throttled", "usb", "unsupported"]
KindQ = Annotated[ClipKind | None, Query()]


class ClipRowOut(BaseModel):
    id: int
    at: Ts
    device_id: int
    hostname: str
    alias: str | None
    user_name: str | None = None  # the person at the PC (request 103); `username` is who copied
    branch_name: str | None
    room_name: str | None
    username: str
    session_id: int | None
    kind: ClipKind
    app: str | None  # process name, e.g. "excel"; "rdpclip" = from the branch PC through RDP, "mstsc" = from a server
    length: int | None  # text: characters
    files_count: int | None
    files_bytes: int | None
    image_w: int | None
    image_h: int | None
    drive: str | None  # usb: "E: (KINGSTON)"
    has_preview: bool
    reason: str | None = None  # unsupported: why copies can't be recorded there ("wayland": a Linux Wayland session)


class ClipFileOut(BaseModel):
    name: str
    size: int | None


class ClipDetailOut(ClipRowOut):
    window_title: str | None
    sha256: str | None  # text: SHA-256 of the copied text (UTF-8)
    files: list[ClipFileOut]  # files / usb: at most 50 names
    format: str | None  # other: the clipboard format's name
    preview: str | None  # the first 100 characters, only where the PC's clipboard_log is "preview"


class ClipSummaryOut(BaseModel):
    copies: int
    usb_files: int
    pcs: int
    users: int
    excluded: int
    throttled: int


class ClipDayOut(BaseModel):
    day: date
    copies: int
    usb_files: int


class ClipUserOut(BaseModel):
    username: str
    copies: int
    usb_files: int


class ClipAppOut(BaseModel):
    app: str
    copies: int


class ClipboardReportOut(BaseModel):
    start: date
    end: date
    as_of: Ts
    summary: ClipSummaryOut
    by_kind: dict[str, int]
    per_day: list[ClipDayOut]  # every day of the range, oldest first
    top_users: list[ClipUserOut]
    top_apps: list[ClipAppOut]
    items: list[ClipRowOut]  # newest first, at most core.MAX_JSON_ROWS
    total_rows: int
    truncated: bool
    note: str


def _filter(
    from_: str | None,
    to: str | None,
    branch_id: int | None,
    room_id: int | None,
    username: str | None,
    device_id: int | None,
) -> ReportFilter:
    return core.parse_clip_filter(utcnow(), from_, to, branch_id, room_id, username, device_id)


def _names(db: DbDep, scope: ScopeDep, f: Any, kind: str | None) -> list[tuple[str, Any]]:
    out = _filter_names(db, scope, f)
    if kind:
        out.append(("Type", core.KIND_TEXT.get(kind, kind)))
    return out


@router.get("/reports/clipboard", response_model=ClipboardReportOut)
def clipboard_report(
    db: DbDep,
    scope: ScopeDep,
    _: ClipDep,
    from_: FromQ = None,
    to: ToQ = None,
    branch_id: int | None = None,
    room_id: int | None = None,
    device_id: int | None = None,
    username: UserQ = None,
    kind: KindQ = None,
) -> ClipboardReportOut:
    f = _filter(from_, to, branch_id, room_id, username, device_id)
    return ClipboardReportOut.model_validate(core.report(db, scope, f, kind, utcnow()))


@router.get("/reports/clipboard.xlsx")
def clipboard_xlsx(
    request: Request,
    db: DbDep,
    scope: ScopeDep,
    user: ClipDep,
    from_: FromQ = None,
    to: ToQ = None,
    branch_id: int | None = None,
    room_id: int | None = None,
    device_id: int | None = None,
    username: UserQ = None,
    kind: KindQ = None,
) -> Response:
    f = _filter(from_, to, branch_id, room_id, username, device_id)
    rows, more = core.excel_rows(db, scope, f, kind)
    content = core.clipboard_xlsx(db, rows, more, _meta(user, f, _names(db, scope, f, kind)))
    detail: dict[str, Any] = {**f.as_dict(), "rows": len(rows), "previews": sum(1 for r in rows if r[15])}
    if kind:
        detail["kind"] = kind
    audit.record(db, request, user, "report.clipboard_download", None, None, detail)
    return _xlsx(content, xlsx_name("copy-paste", f, utcnow()))


@router.get("/reports/clipboard/{event_id}", response_model=ClipDetailOut)
def clipboard_detail(event_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ClipDep) -> ClipDetailOut:
    found = core.detail(db, scope, event_id)
    if found is None:
        raise not_found("Copy record")
    e, d = found
    out = ClipDetailOut.model_validate(core.detail_out(e, d))
    if e.preview is not None:
        # The copied text itself (its first 100 characters): who looked at it is kept in the audit log.
        audit.record(
            db,
            request,
            user,
            "report.clipboard_preview_view",
            "device",
            e.device_id,
            {"id": e.id, "at": e.at.isoformat(), "user": e.username, "hostname": d.hostname},
        )
    return out
