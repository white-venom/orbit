"""Phase 2b API: a pop-up message on PCs (app/messages.py).

- POST /messages   {device_ids?, branch_ids?, room_ids?, text (1-500), minutes (1-60, default 5)} -> a "message" job

Right: messages.send. The devices go through the control guard rails (approved, in the manage scope, step-up last);
one audit entry per PC with the text. The recent messages are the jobs of kind "message" (GET /jobs?kind=message).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .. import messages as core
from ..control import MAX_BULK_DEVICES, BulkControl, record_control, require_bulk_control
from ..deps import DbDep, ScopeDep
from ..jobs import create_job
from .jobs import JobOut, job_out

router = APIRouter(tags=["messages"])
SendDep = Annotated[BulkControl, Depends(require_bulk_control("messages.send", core.KIND))]


class MessageIn(BaseModel):
    device_ids: list[int] = Field(default_factory=list, max_length=MAX_BULK_DEVICES)
    branch_ids: list[int] = Field(default_factory=list, max_length=core.MAX_BRANCHES)
    room_ids: list[int] = Field(default_factory=list, max_length=core.MAX_ROOMS)
    text: str = Field(min_length=1, max_length=4 * core.MAX_TEXT)  # checked again after normalize_text
    minutes: int = Field(default=core.DEFAULT_MINUTES, ge=core.MIN_MINUTES, le=core.MAX_MINUTES)


@router.post("/messages", response_model=JobOut, status_code=201)
def send_message(body: MessageIn, request: Request, db: DbDep, bulk: SendDep, scope: ScopeDep) -> JobOut:
    text = core.check_text(body.text)
    ids = core.resolve_targets(db, scope, body.device_ids, body.branch_ids, body.room_ids)
    devices = bulk.check(ids)
    params = core.job_params(
        core.shown_text(text, bulk.user),
        body.minutes,
        list(dict.fromkeys(body.branch_ids)),
        list(dict.fromkeys(body.room_ids)),
    )
    job = create_job(
        db,
        kind=core.KIND,
        title=core.job_title(text, devices),
        devices=devices,
        user=bulk.user,
        params=params,
        expires_in=core.MESSAGE_EXPIRES,
        commit=False,
    )
    detail = {**core.audit_detail(params), "job_id": job.id}
    for d in devices:
        record_control(db, request, bulk.user, core.KIND, d, "ok", detail=detail, commit=False)
    db.commit()
    return job_out(db, job, scope)
