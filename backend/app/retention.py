"""Data kept (retention): old history is deleted once a night, so the database stops growing for ever (the scale test,
tests/load/scale-results.md, found that logons, events, the audit log, RDP sessions and jobs were never pruned).

How long each kind is kept: app_settings "retention.days" (defaults in app/app_settings.py), changed by super admins
on Settings > Data kept (routers/retention.py, audited). Every value is MIN_DAYS..MAX_DAYS (the audit log at least
365 days).

| kind          | rows                                               | default | counted from          |
|---------------|----------------------------------------------------|---------|-----------------------|
| logons        | logon_events (login history)                       | 365     | the event time        |
| events        | events (online / offline, lines, new devices ...)  | 365     | the event time        |
| audit         | audit_log                                          | 730     | the entry time        |
| rdp_sessions  | rdp_sessions that ended (open ones never)          | 365     | when the session ended|
| jobs          | finished control_jobs + their control_job_targets  | 180     | when the job was made |
| device_events | device_events (USB drives, crashes, admin changes) | 365     | the event time        |
| pc_activity   | user_activity_days + app_usage_days (work hours)   | 400     | the IST day           |
| restrictions  | USB access requests, then ended restriction unlocks | 365    | request made / unlock end |
| clipboard     | clipboard_events (the copy-paste report)           | 90      | the copy time         |

USB access requests expire after an hour, so every request this old was answered or expired long ago. An unlock goes
only when it has ended and no request still kept points at it (the request list links its unlock).

A finished job is one whose status is done or cancelled and that has no device still queued, waiting or running.
Kept longer whatever its age: a job a stored screenshot points at (the screenshot goes first, after
screenshots.keep_days) and the newest job of each power schedule (the schedule list links it).

Kept by their own rules, not here: sites per device (site_usage.KEEP_DAYS), data used per card (data_usage.KEEP_DAYS).
Kept for good, never deleted here: the devices' access history (device_access_history, app/access_history.py).
Screenshots older than screenshots.keep_days are also removed here (otherwise only a new upload prunes them).

The loop (retention_loop, demo and zabbix mode) runs once a night between 01:30 and 06:00 IST. Rows go in batches of
BATCH ids, each its own short transaction with a short pause after it, so no table is locked for long and the
dashboard and the agents keep writing. At most MAX_BATCHES batches per kind and night; the rest goes the next night
("more" in the last run). The last run is kept in app_settings "retention.last_run" and shown on the card.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from .app_settings import DEFAULTS, get_setting, set_setting
from .jobs import OPEN_STATES
from .market_hours import IST
from .models import (
    AppUsageDay,
    AuditLog,
    ClipboardEvent,
    ControlJob,
    ControlJobTarget,
    DeviceEvent,
    Event,
    LogonEvent,
    RdpSession,
    RestrictionRequest,
    RestrictionUnlock,
    Screenshot,
    UserActivityDay,
)
from .timeutil import as_utc, iso, parse_ts, utcnow

log = logging.getLogger("orbit.retention")

SETTING = "retention.days"
LAST_RUN = "retention.last_run"
MIN_DAYS = 30
MAX_DAYS = 3650
BATCH = 5000  # rows per delete (one short transaction each)
MAX_BATCHES = 200  # per kind and night (1,000,000 rows); the rest goes the next night
PAUSE_SECONDS = 0.05  # after each batch, so other writers get the table
NIGHT_START = dtime(1, 30)  # IST
NIGHT_END = dtime(6, 0)
CHECK_SECONDS = 600  # how often the loop looks at the clock
FINISHED_JOB = ("done", "cancelled")


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    help: str
    minimum: int = MIN_DAYS

    @property
    def default(self) -> int:
        return int(DEFAULTS[SETTING][self.key])


KINDS: tuple[Kind, ...] = (
    Kind("logons", "Login history", "Windows sign-ins, sign-outs, failed logins and screen locks"),
    Kind("events", "Events", "Online and offline, trading lines, new devices and the other alerts"),
    Kind("audit", "Audit log", "Every change, control action and login in Orbit", minimum=365),
    Kind("rdp_sessions", "RDP session history", "Ended Remote Desktop sessions on the RDP servers"),
    Kind("jobs", "Control jobs", "Finished restarts, scripts, installs, messages and updates, with each PC's result"),
    Kind("device_events", "PC events", "USB drives, crashes and admin account changes"),
    Kind("pc_activity", "Work hours and app usage", "Per user, PC and day"),
    Kind("restrictions", "USB requests and unlocks", "Answered and expired USB access requests, and ended unlocks"),
    Kind("clipboard", "Copy-paste report", "What was copied, by whom and from which app; files copied to USB"),
)
KIND_BY_KEY = {k.key: k for k in KINDS}


def days_setting(db: Session) -> dict[str, int]:
    """Days per kind: the stored value where it is valid, else the default (always within the limits)."""
    stored = get_setting(db, SETTING)
    stored = stored if isinstance(stored, dict) else {}
    out: dict[str, int] = {}
    for k in KINDS:
        value = stored.get(k.key)
        ok = isinstance(value, int) and not isinstance(value, bool) and k.minimum <= value <= MAX_DAYS
        out[k.key] = int(value) if ok else k.default
    return out


def check_days(changes: dict[str, Any]) -> list[str]:
    """Problems with new values (unknown kind, not a whole number, out of range), as messages for people."""
    problems: list[str] = []
    for key, value in changes.items():
        k = KIND_BY_KEY.get(key)
        if k is None:
            problems.append(f"Unknown kind of data: {key}")
        elif not isinstance(value, int) or isinstance(value, bool) or not k.minimum <= value <= MAX_DAYS:
            problems.append(f"{k.label}: a whole number of days from {k.minimum} to {MAX_DAYS}")
    return problems


def set_days(db: Session, changes: dict[str, int], user: Any) -> dict[str, dict[str, int]]:
    """Stores the new values (checked by the caller). Returns {kind: {from, to}} of what really changed."""
    before = days_setting(db)
    after = {**before, **changes}
    diff = {k: {"from": before[k], "to": after[k]} for k in after if after[k] != before[k]}
    if diff:
        set_setting(db, SETTING, after, user)
    return diff


# ---- deleting -------------------------------------------------------------------------------------------------------


@dataclass
class RunResult:
    at: datetime
    removed: dict[str, int] = field(default_factory=dict)
    more: list[str] = field(default_factory=list)  # kinds with old rows left after MAX_BATCHES (next night)
    seconds: float = 0.0
    stopped: bool = False

    @property
    def total(self) -> int:
        return sum(self.removed.values())


@dataclass
class _Batcher:
    db: Session
    batch: int = BATCH
    max_batches: int = MAX_BATCHES
    pause: float = 0.0
    stop: Callable[[], bool] | None = None
    stopped: bool = False

    def delete(self, model: Any, condition: ColumnElement[bool]) -> tuple[int, bool]:
        """Deletes the rows of `model` that match, oldest id first, `batch` at a time, each batch committed on its
        own. Returns (rows deleted, old rows left)."""
        total = 0
        for _ in range(self.max_batches):
            if self.stop is not None and self.stop():
                self.stopped = True
                return total, True
            ids = list(self.db.scalars(select(model.id).where(condition).order_by(model.id).limit(self.batch)))
            if not ids:
                return total, False
            self.db.execute(delete(model).where(model.id.in_(ids)).execution_options(synchronize_session=False))
            self.db.commit()
            total += len(ids)
            if len(ids) < self.batch:
                return total, False
            if self.pause:
                time.sleep(self.pause)
        more = self.db.scalar(select(model.id).where(condition).limit(1)) is not None
        return total, more


def ist_today(now: datetime) -> date:
    return as_utc(now).astimezone(IST).date()


def _job_has(model: Any, *conditions: ColumnElement[bool]) -> ColumnElement[bool]:
    """EXISTS a row of `model` for the ControlJob of the enclosing query (correlated to control_jobs only)."""
    return select(model.id).where(model.job_id == ControlJob.id, *conditions).correlate(ControlJob).exists()


def old_jobs(cutoff: datetime) -> ColumnElement[bool]:
    """Finished jobs made before `cutoff`, without a screenshot that points at them and not the newest job of a power
    schedule."""
    newest_of_schedule = (
        select(func.max(ControlJob.id))
        .where(ControlJob.schedule_id.is_not(None))
        .group_by(ControlJob.schedule_id)
        .correlate(None)  # every schedule's newest job, not one about the outer row
    )
    return and_(
        ControlJob.status.in_(FINISHED_JOB),
        ControlJob.created_at < cutoff,
        ~_job_has(ControlJobTarget, ControlJobTarget.status.in_(OPEN_STATES)),
        ~_job_has(Screenshot),
        ControlJob.id.not_in(newest_of_schedule),
    )


def _prune_jobs(b: _Batcher, cutoff: datetime) -> tuple[int, bool]:
    """The per-device rows first (a job stays until it has none left), then the jobs."""
    jobs = old_jobs(cutoff)
    n_targets, more_targets = b.delete(ControlJobTarget, ControlJobTarget.job_id.in_(select(ControlJob.id).where(jobs)))
    n_jobs, more_jobs = b.delete(ControlJob, and_(jobs, ~_job_has(ControlJobTarget)))
    return n_targets + n_jobs, more_targets or more_jobs


def _prune_restrictions(b: _Batcher, cutoff: datetime) -> tuple[int, bool]:
    """USB access requests made before `cutoff` first, then the unlocks that ended before it and that no request still
    kept points at."""
    n_req, more_req = b.delete(RestrictionRequest, RestrictionRequest.created_at < cutoff)
    linked = (
        select(RestrictionRequest.id)
        .where(RestrictionRequest.unlock_id == RestrictionUnlock.id)
        .correlate(RestrictionUnlock)
        .exists()
    )
    n_unl, more_unl = b.delete(RestrictionUnlock, and_(RestrictionUnlock.until < cutoff, ~linked))
    return n_req + n_unl, more_req or more_unl


def prune(
    db: Session,
    now: datetime | None = None,
    *,
    kinds: tuple[str, ...] | None = None,
    batch: int = BATCH,
    max_batches: int = MAX_BATCHES,
    pause: float = 0.0,
    stop: Callable[[], bool] | None = None,
) -> RunResult:
    """Deletes what is older than the Data kept settings (all kinds, or `kinds`). Screenshots older than their own
    keep-days go too when every kind runs. Never raises for one kind: a failed kind is logged, the others still run."""
    from .screenshots import keep_days as screenshot_days

    now = as_utc(now or utcnow())
    started = time.monotonic()
    days = days_setting(db)
    b = _Batcher(db, batch=batch, max_batches=max_batches, pause=pause, stop=stop)
    res = RunResult(at=now)

    def cut(key: str) -> datetime:
        return now - timedelta(days=days[key])

    def cut_day(key: str) -> date:
        return ist_today(now) - timedelta(days=days[key])

    steps: list[tuple[str, Callable[[], tuple[int, bool]]]] = [
        ("logons", lambda: b.delete(LogonEvent, LogonEvent.at < cut("logons"))),
        ("events", lambda: b.delete(Event, Event.at < cut("events"))),
        ("audit", lambda: b.delete(AuditLog, AuditLog.at < cut("audit"))),
        (
            "rdp_sessions",
            lambda: b.delete(
                RdpSession, and_(RdpSession.ended_at.is_not(None), RdpSession.ended_at < cut("rdp_sessions"))
            ),
        ),
        ("device_events", lambda: b.delete(DeviceEvent, DeviceEvent.at < cut("device_events"))),
        (
            "pc_activity",
            lambda: _pair(
                b.delete(UserActivityDay, UserActivityDay.day < cut_day("pc_activity")),
                b.delete(AppUsageDay, AppUsageDay.day < cut_day("pc_activity")),
            ),
        ),
        ("restrictions", lambda: _prune_restrictions(b, cut("restrictions"))),
        ("clipboard", lambda: b.delete(ClipboardEvent, ClipboardEvent.at < cut("clipboard"))),
    ]
    if kinds is None:
        shot_cut = now - timedelta(days=screenshot_days(db))
        steps.append(("screenshots", lambda: b.delete(Screenshot, Screenshot.taken_at < shot_cut)))
    # Jobs after the screenshots: a picture that just went frees its job.
    steps.append(("jobs", lambda: _prune_jobs(b, cut("jobs"))))
    for key, step in steps:
        if kinds is not None and key not in kinds:
            continue
        if b.stopped:
            break
        try:
            n, more = step()
        except Exception:
            db.rollback()
            log.exception("data clean-up of %s failed", key)
            continue
        if n:
            res.removed[key] = n
        if more:
            res.more.append(key)
    res.stopped = b.stopped
    res.seconds = round(time.monotonic() - started, 2)
    return res


def _pair(a: tuple[int, bool], b: tuple[int, bool]) -> tuple[int, bool]:
    return a[0] + b[0], a[1] or b[1]


def prune_pc_data(db: Session, now: datetime | None = None) -> int:
    """Work hours, app usage and PC events older than their settings (app/pc_data.py's daily clean-up)."""
    return prune(db, now, kinds=("pc_activity", "device_events")).total


# ---- the nightly run ------------------------------------------------------------------------------------------------


def last_run(db: Session) -> dict[str, Any] | None:
    value = get_setting(db, LAST_RUN)
    return value if isinstance(value, dict) and parse_ts(value.get("at")) is not None else None


def in_night(now: datetime) -> bool:
    return NIGHT_START <= as_utc(now).astimezone(IST).time() < NIGHT_END


def ran_today(db: Session, now: datetime) -> bool:
    """True when the last run was this IST night (or later today)."""
    run = last_run(db)
    at = parse_ts(run.get("at")) if run else None
    return at is not None and ist_today(at) >= ist_today(now)


def run_nightly(db: Session, now: datetime | None = None, stop: Callable[[], bool] | None = None) -> RunResult:
    """One night's clean-up of every kind; the result is kept in app_settings for the card."""
    res = prune(db, now, pause=PAUSE_SECONDS, stop=stop)
    set_setting(
        db,
        LAST_RUN,
        {"at": iso(res.at), "seconds": res.seconds, "removed": res.removed, "more": res.more, "stopped": res.stopped},
        None,
    )
    # One audit row per run with the rows deleted per kind (C21.17): the last-run setting is overwritten every night.
    db.add(
        AuditLog(
            username="system",
            action="retention.run",
            detail={
                "removed": res.removed,
                "total": res.total,
                "more": res.more,
                "stopped": res.stopped,
                "seconds": res.seconds,
            },
        )
    )
    db.commit()
    if res.total or res.more:
        log.info(
            "data clean-up: %s rows removed %s in %.1f s%s",
            res.total,
            res.removed,
            res.seconds,
            f", more left: {', '.join(res.more)}" if res.more else "",
        )
    return res


async def retention_loop(
    factory: sessionmaker[Session], stop: asyncio.Event, check_seconds: float = CHECK_SECONDS
) -> None:
    """Looks at the clock every CHECK_SECONDS; once a night between NIGHT_START and NIGHT_END (IST) it runs the
    clean-up in a worker thread (one try per night). Never raises."""
    tried: date | None = None

    def once(now: datetime) -> None:
        with factory() as db:
            if not ran_today(db, now):
                run_nightly(db, now, stop=stop.is_set)

    while not stop.is_set():
        now = utcnow()
        if in_night(now) and tried != ist_today(now):
            tried = ist_today(now)
            try:
                await asyncio.to_thread(once, now)
            except Exception:
                log.exception("data clean-up crashed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=check_seconds)
