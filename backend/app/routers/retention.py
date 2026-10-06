"""Settings > Data kept (super admins): how many days each kind of history is kept before the nightly clean-up
deletes it (app/retention.py).

- GET   /settings/retention   the days per kind with their limits, the kinds kept by their own rule, the last clean-up
                              (super admins)
- PATCH /settings/retention   {days: {kind: n}} only the kinds to change; step-up; audited "retention.settings"
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from .. import audit, data_usage, site_usage
from .. import retention as core
from ..deps import DbDep, SuperAdminDep, SuperAdminStepUpDep
from ..errors import ApiError
from ..models import Event
from ..screenshots import keep_days as screenshot_days
from ..timeutil import Ts, parse_ts

router = APIRouter(tags=["settings"])


class RetentionKindOut(BaseModel):
    key: str
    label: str
    help: str
    days: int
    default_days: int
    min_days: int
    max_days: int


class RetentionFixedOut(BaseModel):
    label: str
    days: int


class RetentionRunOut(BaseModel):
    at: Ts
    seconds: float
    removed: int  # rows, every kind together
    more: bool  # some kinds had more old rows than one night deletes; the rest goes the next night


class RetentionOut(BaseModel):
    kinds: list[RetentionKindOut]
    fixed: list[RetentionFixedOut]  # kept by their own rule (not changed here)
    run_at: str  # "01:30": the clean-up starts every night at about this time (IST)
    last_run: RetentionRunOut | None


class RetentionIn(BaseModel):
    days: dict[str, Any] = Field(min_length=1, max_length=len(core.KINDS))


def _out(db: Any) -> RetentionOut:
    days = core.days_setting(db)
    run = core.last_run(db) or {}
    at = parse_ts(run.get("at"))
    last = None
    if at is not None:
        removed = run.get("removed")
        last = RetentionRunOut(
            at=at,
            seconds=float(run.get("seconds") or 0),
            removed=sum(int(v) for v in removed.values()) if isinstance(removed, dict) else 0,
            more=bool(run.get("more")),
        )
    return RetentionOut(
        kinds=[
            RetentionKindOut(
                key=k.key,
                label=k.label,
                help=k.help,
                days=days[k.key],
                default_days=k.default,
                min_days=k.minimum,
                max_days=core.MAX_DAYS,
            )
            for k in core.KINDS
        ],
        fixed=[
            RetentionFixedOut(label="Sites per device (firewall logs)", days=site_usage.KEEP_DAYS),
            RetentionFixedOut(label="Data used per network card", days=data_usage.KEEP_DAYS),
            RetentionFixedOut(label="Screenshots", days=screenshot_days(db)),
        ],
        run_at=f"{core.NIGHT_START:%H:%M}",
        last_run=last,
    )


@router.get("/settings/retention", response_model=RetentionOut)
def get_retention(db: DbDep, _: SuperAdminDep) -> RetentionOut:
    return _out(db)


@router.patch("/settings/retention", response_model=RetentionOut)
def update_retention(body: RetentionIn, request: Request, db: DbDep, user: SuperAdminStepUpDep) -> RetentionOut:
    problems = core.check_days(body.days)
    if problems:
        raise ApiError(422, "validation_error", "; ".join(problems))
    changes = core.set_days(db, body.days, user)
    if changes:
        audit.record(db, request, user, "retention.settings", detail=changes, commit=False)
        # Keeping data for fewer days deletes history at the next night's clean-up: a warning event (C21.17).
        for key, c in changes.items():
            if c["to"] < c["from"]:
                label = core.KIND_BY_KEY[key].label
                db.add(
                    Event(
                        severity="warning",
                        kind="retention_lowered",
                        title=f"{label} is now kept {c['to']} days instead of {c['from']} (by {user.username}): "
                        "older history goes at the next nightly clean-up"[:255],
                    )
                )
    db.commit()
    return _out(db)
