"""Control jobs: one action (restart, script, install, screenshot...) on one or more devices, each device with its
own state and result (models ControlJob / ControlJobTarget).

Flow
1. An endpoint checks rights and scope (control.py), applies the feature's guard rules, then calls create_job().
   Devices a guard rule refuses start as "refused" with the reason, the others as "queued".
2. The job runner (JobRunner.run_due, every few seconds) takes queued and waiting targets:
   - job cancelled -> target "cancelled"; job past expires_at -> "expired"
   - the device has no MeshCentral link (its agent didn't report a node id) -> "failed"
   - the handler needs the PC online and its MeshCentral agent isn't connected -> "waiting" (tried again later)
   - otherwise "running": the kind's handler runs in a worker thread and its outcome is written back.
3. A handler may answer "running" (e.g. a screenshot the PC uploads later). Another path (the upload endpoint)
   then ends it with finish_target(); the runner fails it when the handler's time is up.
4. A job is "done" when no target is queued, waiting or running.

Features register one Handler per kind (register()). Online state comes from the MeshCentral sync (mesh_nodes),
so a PC that was just switched on can take up to one sync interval to be picked up.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import secrets
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .linux import family_of
from .mesh import MeshApi, MeshError, MeshUnavailableError, MeshUnknownNodeError
from .models import ControlJob, ControlJobTarget, Device, MeshNode, User
from .timeutil import as_utc, utcnow

log = logging.getLogger("orbit.jobs")

WAITING = "Waiting for the PC to come online"


def _waiting_reason(db: Session, device: Device, cache: dict[str, Any]) -> str:
    """Why a target waits: the PC is off, or (T7) its remote-control link is broken (then the plain reason, e.g.
    MeshCentral doesn't know its MeshCentral agent), so nobody waits a day for a screenshot that can't come."""
    from .remote_link import BROKEN_STATES, LinkFacts, MeshView, link_state

    try:
        with db.begin_nested():  # read only; a failure must not spoil the round's transaction
            facts = cache.get("facts")
            if facts is None:
                facts = cache["facts"] = LinkFacts(view=MeshView.load(db))
            link = link_state(db, device, facts)
    except Exception:
        log.exception("remote-control state of device %s failed", device.id)
        return WAITING
    if link.state in BROKEN_STATES and link.reason:
        return f"Waiting: {link.reason}"[:255]
    return WAITING


MAX_OUTPUT = 64_000  # characters of command output kept per device
DEFAULT_EXPIRES = timedelta(hours=24)  # a PC that is off this long ends "expired"
MAX_MESH_RETRIES = 5  # "MeshCentral unreachable" retries before a target fails

OPEN_STATES = ("queued", "waiting", "running")
FINAL_STATES = ("ok", "failed", "refused", "skipped", "cancelled", "expired")
TargetStatus = Literal["queued", "waiting", "running", "ok", "failed", "refused", "skipped", "cancelled", "expired"]

NO_LINK = "No remote-control link: this PC's Orbit agent hasn't reported its MeshCentral id (agent 0.2.1 or later)"
EXPIRED = "The PC did not come online in time"
CANCELLED = "Cancelled before it started"
TIMED_OUT = "No answer from the PC in time"


@dataclass
class TargetOutcome:
    status: Literal["ok", "failed", "running", "refused", "skipped"]
    reason: str | None = None
    output: str | None = None
    exit_code: int | None = None


@dataclass
class JobContext:
    """What a handler gets for one device. It must not touch the database: it returns a TargetOutcome."""

    job_id: int
    target_id: int
    kind: str
    title: str
    params: dict[str, Any]
    forced: bool
    device_id: int
    hostname: str
    device_type: str
    node_id: str
    mesh: MeshApi
    settings: Settings
    token: str | None = None  # one-time token for this device (Handler.needs_token)
    created_by: str = ""
    os_family: str | None = None  # "linux" for a Linux device (app/linux.py): power and scripts run in bash there
    # Short-lived, in-memory only secrets for this job (JobRunner.put_job_secret), e.g. the Windows admin
    # credentials of an "install by IP" push. Never stored, never logged (app/push_install.py).
    secrets: dict[str, Any] | None = None


@dataclass
class Handler:
    run: Callable[[JobContext], TargetOutcome]
    needs_online: bool = True  # False for wake-on-LAN
    needs_token: bool = False  # a one-time token for a download / upload by the PC
    timeout_seconds: int = 900  # how long a target may stay "running"
    extra: dict[str, Any] = field(default_factory=dict)


HANDLERS: dict[str, Handler] = {}


def register(kind: str, handler: Handler) -> None:
    HANDLERS[kind] = handler


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clip(text: str | None) -> str | None:
    if text is None:
        return None
    return text if len(text) <= MAX_OUTPUT else text[: MAX_OUTPUT - 40] + "\n… (output cut: too long)"


# ---- creating, cancelling and finishing -----------------------------------------------------------------------


def create_job(
    db: Session,
    *,
    kind: str,
    title: str,
    devices: Iterable[Device],
    user: User | None,
    created_by: str | None = None,
    params: dict[str, Any] | None = None,
    forced: bool = False,
    expires_in: timedelta | None = DEFAULT_EXPIRES,
    schedule_id: int | None = None,
    refused: dict[int, str] | None = None,
    skipped: dict[int, str] | None = None,
    commit: bool = True,
) -> ControlJob:
    """A job with one target per device. `refused` / `skipped` map device id -> plain-English reason: those
    devices start final (a guard rule said no, or there is nothing to do)."""
    if kind not in HANDLERS:
        raise ValueError(f"no handler for job kind {kind!r}")
    now = utcnow()
    refused = refused or {}
    skipped = skipped or {}
    job = ControlJob(
        kind=kind,
        title=title[:255],
        params=params or {},
        status="queued",
        forced=forced,
        created_by_id=user.id if user is not None else None,
        created_by=(created_by or (user.username if user is not None else ""))[:64],
        schedule_id=schedule_id,
        created_at=now,
        expires_at=now + expires_in if expires_in is not None else None,
    )
    db.add(job)
    db.flush()
    for d in dict.fromkeys(devices):  # keeps the order, drops repeats
        status: TargetStatus = "queued"
        reason = None
        if d.id in refused:
            status, reason = "refused", refused[d.id]
        elif d.id in skipped:
            status, reason = "skipped", skipped[d.id]
        db.add(
            ControlJobTarget(
                job_id=job.id,
                device_id=d.id,
                status=status,
                reason=reason[:255] if reason else None,
                finished_at=now if status != "queued" else None,
                updated_at=now,
            )
        )
    db.flush()
    _settle(db, job, now)
    if commit:
        db.commit()
    return job


def cancel_job(db: Session, job: ControlJob) -> int:
    """Cancels what hasn't started (queued / waiting). Running targets finish on their own. Returns how many."""
    now = utcnow()
    n = 0
    for t in job.targets:
        if t.status in ("queued", "waiting"):
            t.status, t.reason, t.finished_at, t.updated_at = "cancelled", CANCELLED, now, now
            n += 1
    if not any(t.status == "running" for t in job.targets):
        job.status, job.finished_at = "cancelled", now
    db.flush()
    return n


def finish_target(
    db: Session,
    target: ControlJobTarget,
    status: Literal["ok", "failed", "skipped"],
    reason: str | None = None,
    output: str | None = None,
    exit_code: int | None = None,
) -> None:
    """Ends a running target from outside the runner (e.g. the PC uploaded its screenshot)."""
    now = utcnow()
    target.status = status
    target.reason = reason[:255] if reason else None
    if output is not None:
        target.output = clip(output)
    if exit_code is not None:
        target.exit_code = exit_code
    target.token_hash = None  # a token works once
    target.finished_at = target.updated_at = now
    db.flush()
    _settle(db, target.job, now)


def target_by_token(db: Session, token: str, kinds: Iterable[str]) -> ControlJobTarget | None:
    """The running target this one-time token belongs to (for PC downloads / uploads), else None."""
    if not token or len(token) > 200:
        return None
    t = db.scalar(select(ControlJobTarget).where(ControlJobTarget.token_hash == hash_token(token)))
    if t is None or t.status != "running" or t.job.kind not in set(kinds):
        return None
    return t


def _settle(db: Session, job: ControlJob, now: datetime) -> None:
    """Job status from its targets: done when nothing is open any more (cancelled stays cancelled)."""
    states = [t.status for t in db.scalars(select(ControlJobTarget).where(ControlJobTarget.job_id == job.id))]
    if any(s in OPEN_STATES for s in states):
        if job.status == "queued" and any(s == "running" for s in states):
            job.status = "running"
            job.started_at = job.started_at or now
        return
    if job.status != "cancelled":
        job.status = "done"
    job.finished_at = job.finished_at or now


# ---- the runner -----------------------------------------------------------------------------------------------


class JobRunner:
    """Runs due targets in a small thread pool. One instance per app (app.state.jobs)."""

    def __init__(self, factory: sessionmaker[Session], mesh: MeshApi, settings: Settings, max_workers: int = 8) -> None:
        self.factory = factory
        self.mesh = mesh
        self.settings = settings
        self.max_workers = max_workers
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="orbit-job")
        self._inflight: dict[int, Future[None]] = {}
        self._lock = threading.Lock()
        # Secrets a handler needs for one run but that must never reach the database, the audit log or a log line
        # (e.g. the typed Windows admin password of an "install by IP" push): job_id -> (expires_at, value). They
        # are read into the JobContext when the job runs and pruned by their own expiry; a restart loses them.
        self._job_secrets: dict[int, tuple[datetime, dict[str, Any]]] = {}
        # Results are written one at a time: two devices of one job finishing together would otherwise each see
        # the other still "running" in _settle, and the job would never be marked done. run_due also settles every
        # open job each round (_sweep), which repairs a job finished from outside (an upload) the same way.
        self._write_lock = threading.Lock()

    def shutdown(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            self._job_secrets.clear()

    def put_job_secret(self, job_id: int, value: dict[str, Any], ttl: timedelta) -> None:
        """Keep a secret for `job_id` in memory only, for at most `ttl`. The handler reads it when the job runs."""
        with self._lock:
            self._job_secrets[job_id] = (utcnow() + ttl, dict(value))

    def get_job_secret(self, job_id: int) -> dict[str, Any] | None:
        with self._lock:
            entry = self._job_secrets.get(job_id)
            if entry is None:
                return None
            if utcnow() > entry[0]:
                self._job_secrets.pop(job_id, None)
                return None
            return dict(entry[1])

    def _prune_secrets(self, now: datetime) -> None:
        with self._lock:
            for jid in [j for j, (exp, _) in self._job_secrets.items() if now > exp]:
                self._job_secrets.pop(jid, None)

    def run_due(self, wait_for_results: bool = False) -> int:
        """One round. Returns how many targets were started. Tests pass wait_for_results=True."""
        now = utcnow()
        self._prune_secrets(now)
        started: list[JobContext] = []
        with self.factory() as db:
            self._time_out(db, now)
            self._sweep(db, now)
            online = {n.node_id: n.online for n in db.scalars(select(MeshNode))}
            link_facts: dict[str, Any] = {}  # loaded once a round, only when a target starts to wait
            due = db.scalars(
                select(ControlJobTarget)
                .join(ControlJob, ControlJob.id == ControlJobTarget.job_id)
                .where(ControlJobTarget.status.in_(("queued", "waiting")))
                .where(ControlJob.status.in_(("queued", "running", "cancelled")))
                .order_by(ControlJobTarget.id)
                .limit(500)
            ).all()
            touched: dict[int, ControlJob] = {}
            for t in due:
                job = t.job
                touched[job.id] = job
                if job.status == "cancelled":
                    self._end(t, "cancelled", CANCELLED, now)
                    continue
                if job.expires_at is not None and now > as_utc(job.expires_at):
                    self._end(t, "expired", EXPIRED, now)
                    continue
                handler = HANDLERS.get(job.kind)
                if handler is None:
                    self._end(t, "failed", f"Orbit can't run '{job.kind}' actions", now)
                    continue
                device = t.device
                node = device.mesh_node_id
                if not node:
                    self._end(t, "failed", NO_LINK, now)
                    continue
                if handler.needs_online and not online.get(node, False):
                    if t.status != "waiting":
                        t.status, t.reason, t.updated_at = "waiting", _waiting_reason(db, device, link_facts), now
                    continue
                with self._lock:
                    busy = len(self._inflight)
                if busy + len(started) >= self.max_workers * 2:
                    break  # the rest waits for the next round
                token = secrets.token_urlsafe(32) if handler.needs_token else None
                t.status, t.reason, t.attempts = "running", None, t.attempts + 1
                t.started_at = t.updated_at = now
                t.token_hash = hash_token(token) if token else None
                started.append(
                    JobContext(
                        job_id=job.id,
                        target_id=t.id,
                        kind=job.kind,
                        title=job.title,
                        params=dict(job.params or {}),
                        forced=job.forced,
                        device_id=device.id,
                        hostname=device.hostname,
                        device_type=device.type,
                        node_id=node,
                        mesh=self.mesh,
                        settings=self.settings,
                        token=token,
                        created_by=job.created_by,
                        os_family=family_of(device),
                        secrets=self.get_job_secret(job.id),
                    )
                )
            db.flush()
            for job in touched.values():
                _settle(db, job, now)
            db.commit()
        futures = []
        for ctx in started:
            fut = self.pool.submit(self._run_one, ctx)
            with self._lock:
                self._inflight[ctx.target_id] = fut
            futures.append(fut)
        if wait_for_results and futures:
            wait(futures)
        return len(started)

    @staticmethod
    def _sweep(db: Session, now: datetime) -> None:
        """Settles every job that is still open (or cancelled but not finished): ends the ones whose devices all
        finished in the meantime."""
        jobs = db.scalars(
            select(ControlJob).where(
                ControlJob.status.in_(("queued", "running"))
                | ((ControlJob.status == "cancelled") & ControlJob.finished_at.is_(None))
            )
        ).all()
        for job in jobs:
            _settle(db, job, now)

    @staticmethod
    def _end(t: ControlJobTarget, status: TargetStatus, reason: str, now: datetime) -> None:
        t.status, t.reason, t.finished_at, t.updated_at = status, reason[:255], now, now
        t.token_hash = None

    def _time_out(self, db: Session, now: datetime) -> None:
        running = db.scalars(select(ControlJobTarget).where(ControlJobTarget.status == "running")).all()
        for t in running:
            with self._lock:
                if t.id in self._inflight:
                    continue
            handler = HANDLERS.get(t.job.kind)
            # A kind can watch its running targets (Handler.extra["watch"](db, target, now) -> TargetOutcome or None),
            # e.g. a wake-up that waits for the PC to come back online. It may read the database, not change it.
            watch = handler.extra.get("watch") if handler else None
            if watch is not None:
                try:
                    outcome = watch(db, t, now)
                except Exception:
                    log.exception("watching control job %s (%s) failed", t.job_id, t.job.kind)
                    outcome = None
                if outcome is not None and outcome.status != "running":
                    if outcome.output is not None:
                        t.output = clip(outcome.output)
                    if outcome.exit_code is not None:
                        t.exit_code = outcome.exit_code
                    self._end(t, outcome.status, outcome.reason or "", now)
                    if not outcome.reason:
                        t.reason = None
                    _settle(db, t.job, now)
                    continue
            limit = timedelta(seconds=handler.timeout_seconds if handler else 900)
            if t.started_at is None or now - as_utc(t.started_at) > limit:
                self._end(t, "failed", TIMED_OUT, now)
                _settle(db, t.job, now)

    def _run_one(self, ctx: JobContext) -> None:
        try:
            try:
                outcome = HANDLERS[ctx.kind].run(ctx)
            except MeshUnavailableError as exc:
                outcome = None
                self._retry_later(ctx, str(exc))
            except MeshUnknownNodeError:
                # "Invalid node id": the device's own reason and fix (app/remote_link.py), never MeshCentral's words.
                outcome = TargetOutcome("failed", self._unknown_node_reason(ctx)[:255])
            except MeshError as exc:
                outcome = TargetOutcome("failed", str(exc)[:255])
            except Exception:
                log.exception("control job %s (%s) failed on device %s", ctx.job_id, ctx.kind, ctx.device_id)
                outcome = TargetOutcome("failed", "Orbit error while running this (see the server log)")
            if outcome is not None:
                self._write(ctx, outcome)
        finally:
            with self._lock:
                self._inflight.pop(ctx.target_id, None)

    def _unknown_node_reason(self, ctx: JobContext) -> str:
        from .remote_link import unknown_node_message

        try:
            with self.factory() as db:
                d = db.get(Device, ctx.device_id)
                if d is not None:
                    return unknown_node_message(db, d)
        except Exception:
            log.exception("remote-control reason for device %s failed", ctx.device_id)
        return "MeshCentral doesn't know this PC's MeshCentral agent: use Repair remote control on its page"

    def _retry_later(self, ctx: JobContext, message: str) -> None:
        now = utcnow()
        with self._write_lock, self.factory() as db:
            t = db.get(ControlJobTarget, ctx.target_id)
            if t is None or t.status != "running":
                return
            if t.attempts >= MAX_MESH_RETRIES:
                self._end(t, "failed", message, now)
            else:
                t.status, t.reason, t.updated_at, t.token_hash = "waiting", message[:255], now, None
            _settle(db, t.job, now)
            db.commit()

    def _write(self, ctx: JobContext, outcome: TargetOutcome) -> None:
        now = utcnow()
        with self._write_lock, self.factory() as db:
            t = db.get(ControlJobTarget, ctx.target_id)
            if t is None or t.status != "running":
                return  # finished meanwhile (e.g. an upload arrived first)
            if outcome.output is not None:
                t.output = clip(outcome.output)
            if outcome.exit_code is not None:
                t.exit_code = outcome.exit_code
            t.reason = outcome.reason[:255] if outcome.reason else None
            t.updated_at = now
            if outcome.status != "running":
                t.status = outcome.status
                t.finished_at = now
                t.token_hash = None
            _settle(db, t.job, now)
            db.commit()


async def jobs_loop(runner: JobRunner, interval: float, stop: asyncio.Event) -> None:
    """Runs due control jobs every `interval` seconds until `stop` is set."""
    while not stop.is_set():
        try:
            await asyncio.to_thread(runner.run_due)
        except Exception:
            log.exception("control job round failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=max(1.0, interval))
