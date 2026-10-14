"""Phase 3: "Ask IT for USB access" (app/restriction_requests.py; docs/api-contract.md "Restrictions";
docs/policy-contract.md section 5).

Tray app on the PC (no user session; header `Authorization: Orbit-Request <token>`, the token the PC got with its
policy, never the update identity):
- POST /agent/usb-requests                 {device_key, username, reason, minutes} -> 201 the request's status
- GET  /agent/usb-requests/{id}            the request's status (the tray polls every 30 s for up to an hour)

Dashboard (Restrictions -> Requests). Reading needs one of restrictions.view / .assign / .unlock and shows the devices
in the user's view; deciding needs restrictions.unlock and the device in the user's manage scope:
- GET  /restrictions/requests?status=pending|history&device_id=
- GET  /restrictions/requests/count          {pending, as_of}: the Restrictions nav badge (cheap; polled)
- POST /restrictions/requests/{id}/approve  {minutes?, note?}: an unlock through the unlock endpoint (guard rails,
                                            step-up); audit restrictions.request_approve
- POST /restrictions/requests/{id}/decline  {note?}; audit restrictions.request_decline
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import Select, func, select, update
from sqlalchemy.orm import Session, joinedload

from .. import agent_updates as au
from .. import restriction_requests as rq
from .. import restrictions as rx
from ..agent_limits import count_failures
from ..agent_updates import find_device
from ..control import record_control, require_device_control
from ..deps import DbDep, ProviderDep, ScopeDep
from ..errors import ApiError, forbidden, not_found
from ..models import Device, RestrictionRequest, RestrictionUnlock, Room, User
from ..pc_user import pc_user_name
from ..permissions import has_permission
from ..providers.base import Provider
from ..restrictions_schemas import UnlockIn
from ..scope import Scope
from ..timeutil import Ts, as_utc, utcnow
from .restrictions import UNLOCK, ReadDep, _clean_text, _where, create_unlock

router = APIRouter(tags=["restrictions"])
agent_router = APIRouter(prefix="/agent", tags=["agent"])

CREATE_LIMIT = (6, 600.0)  # per device key: 6 tries in 10 minutes (then the open / daily rules)
POLL_LIMIT = (40, 600.0)  # per request: the tray polls every 30 s (20 in 10 minutes)
RequestState = Literal["pending", "approved", "declined", "expired"]


class UsbRequestIn(BaseModel):
    device_key: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=rq.USERNAME_MAX)
    reason: str = Field(min_length=1, max_length=rq.REASON_MAX)
    minutes: int


class UsbRequestStatusOut(BaseModel):
    """What the tray sees: no names of IT staff, only the answer."""

    id: int
    state: RequestState
    minutes: int
    created_at: Ts
    expires_at: Ts
    decided_at: Ts | None = None
    note: str | None = None
    until: Ts | None = None  # approved: when the unlock ends (ended early: when it ended)
    active: bool = False  # approved and the unlock still runs
    poll_seconds: int = rq.POLL_SECONDS


class UsbRequestOut(BaseModel):
    id: int
    device_id: int
    hostname: str
    alias: str | None
    user_name: str | None = None  # the person at the PC (request 103); not the typed `username`
    branch_name: str | None
    room_name: str | None
    username: str
    reason: str
    minutes: int
    state: RequestState
    created_at: Ts
    expires_at: Ts
    decided_by: str | None
    decided_at: Ts | None
    note: str | None
    unlock_id: int | None
    until: Ts | None
    active: bool
    can_decide: bool
    # The name is typed on the PC by whoever asks (the tray, not checked by Windows). True / False: that user has /
    # has no open session on the PC now (orbit.users); None: not known (answered request, or no recent user data).
    username_signed_in: bool | None = None


class UsbRequestList(BaseModel):
    items: list[UsbRequestOut]
    pending: int  # waiting for IT now, in the user's view (the tab's count)
    as_of: Ts


class UsbRequestCount(BaseModel):
    pending: int  # waiting for IT now, in the user's view (the Restrictions nav badge)
    as_of: Ts


class ApproveIn(BaseModel):
    minutes: int | None = Field(default=None, ge=1, le=24 * 60)  # default: what the PC user asked for
    note: str = Field(default="", max_length=rq.NOTE_MAX)


class DeclineIn(BaseModel):
    note: str = Field(default="", max_length=rq.NOTE_MAX)


# ---------------------------------------------------------------------------------------------- the tray


def _limit(request: Request, key: str, limit: tuple[int, float]) -> None:
    lim: au.RateLimiter = request.app.state.agent_limiter
    wait = lim.hit("global", *au.GLOBAL_LIMIT) or lim.hit(key, *limit)
    if wait:
        raise ApiError(
            429, "too_many_requests", "Too many tries from this PC. Wait a few minutes.", {"Retry-After": str(wait)}
        )


def _request_token(request: Request) -> str:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    value = value.strip().lower()
    if scheme.lower() != "orbit-request" or not rq.TOKEN_RE.match(value):
        raise ApiError(
            401, "request_token_required", "Send this PC's request token (Authorization: Orbit-Request <token>)"
        )
    return value


def _bad_token() -> ApiError:
    return ApiError(
        403,
        "request_token_invalid",
        "This PC's request key is out of date. Wait a few minutes (until Orbit has checked this PC) and try again.",
    )


def _status_out(db: Session, r: RestrictionRequest, now: datetime) -> UsbRequestStatusOut:
    state = rq.effective_state(r, now)
    until, active = None, False
    if state == "approved" and r.unlock_id is not None:
        until, active = rq.unlock_end(db.get(RestrictionUnlock, r.unlock_id), now)
    return UsbRequestStatusOut(
        id=r.id,
        state=state,  # type: ignore[arg-type]
        minutes=r.minutes,
        created_at=r.created_at,
        expires_at=r.expires_at,
        decided_at=r.decided_at,
        note=r.note if state in ("approved", "declined") else None,
        until=until,
        active=active,
    )


def _hhmm(at: datetime) -> str:
    return as_utc(at).astimezone(rx.mhours.IST).strftime("%H:%M")


@agent_router.post("/usb-requests", response_model=UsbRequestStatusOut, status_code=201)
def create_usb_request(body: UsbRequestIn, request: Request, db: DbDep) -> UsbRequestStatusOut:
    """A PC user asks IT for USB access (the tray's "Ask IT for USB access..."). The messages are shown to that user."""
    token = _request_token(request)
    # The limits count only after the token is verified (C21.7); failed checks have their own small bucket.
    with count_failures(request, f"usbreq:{body.device_key}"):
        d = find_device(db, body.device_key)
        if d is None or d.discovered_by != "agent":
            raise ApiError(404, "unknown_device", "Orbit does not know this PC yet")
        if not rq.token_ok(db, d.id, token):
            raise _bad_token()
    _limit(request, f"usbreq:{body.device_key}", CREATE_LIMIT)
    if not rx.applies_to(d):
        raise ApiError(409, "not_applicable", "Orbit sets no restrictions on this PC, so there is nothing to unlock")
    username = _clean_text(body.username, "username", 1)
    reason = _clean_text(body.reason, "reason")
    if body.minutes not in rq.MINUTES:
        raise ApiError(422, "validation_error", "minutes: 30, 60, 120 or 240")
    limit = rx.unlock_max_minutes(db)
    if body.minutes > limit:
        raise ApiError(
            422, "validation_error", f"IT unlocks USB for at most {rq.minutes_label(limit)}: pick a shorter time"
        )
    now = utcnow()
    setting, unlock = rq.usb_status(db, d, now)
    if not rq.requestable(setting):
        raise ApiError(409, "usb_not_blocked", "USB drives are not blocked on this PC, so there is nothing to ask for")
    if unlock is not None:
        raise ApiError(409, "already_unlocked", f"USB is already unlocked on this PC until {_hhmm(unlock.until)}")
    rq.expire_stale(db, now, d.id)
    open_n, day_n = rq.counts(db, d.id, now)
    if open_n >= rq.MAX_OPEN:
        db.commit()
        raise ApiError(
            429,
            "too_many_open",
            f"{open_n} requests from this PC are already waiting for IT. Wait for an answer, or call IT.",
        )
    if day_n >= rq.MAX_PER_DAY:
        db.commit()
        raise ApiError(429, "daily_limit", f"This PC asked {day_n} times in the last 24 hours. Please call IT.")
    r = rq.create_request(db, d, username, reason, body.minutes, now)
    db.commit()
    return _status_out(db, r, now)


@agent_router.get("/usb-requests/{request_id}", response_model=UsbRequestStatusOut)
def usb_request_status(request_id: int, request: Request, db: DbDep) -> UsbRequestStatusOut:
    token = _request_token(request)
    with count_failures(request, f"usbpoll:{request_id}"):
        r = db.get(RestrictionRequest, request_id)
        if r is None:
            raise ApiError(404, "unknown_request", "Orbit has no such request")
        if not rq.token_ok(db, r.device_id, token):
            raise _bad_token()
    _limit(request, f"usbpoll:{request_id}", POLL_LIMIT)
    now = utcnow()
    if r.state == "pending" and rq.effective_state(r, now) == "expired":
        r.state = "expired"
        db.commit()
    return _status_out(db, r, now)


# ---------------------------------------------------------------------------------------------- dashboard


def _plain_name(name: str) -> str:
    """ "DOMAIN\\user" and "user@domain" read as "user", lower case."""
    return name.strip().rsplit("\\", 1)[-1].split("@", 1)[0].casefold()


def _signed_in(provider: Provider, rows: list[tuple[RestrictionRequest, Device]]) -> dict[int, set[str]]:
    """Device id -> the user names with an open session now (orbit.users), for the devices of waiting requests. A
    device without fresh data is left out (unknown)."""
    devices = list({d.id: d for r, d in rows if r.state == "pending"}.values())
    if not devices:
        return {}
    return {did: {_plain_name(u.username) for u in lu.users} for did, lu in provider.users(devices).items()}


def _rows_out(
    db: Session,
    rows: list[tuple[RestrictionRequest, Device]],
    user: User,
    scope: Scope,
    now: datetime,
    signed: dict[int, set[str]] | None = None,
) -> list[UsbRequestOut]:
    ids = [r.unlock_id for r, _ in rows if r.unlock_id is not None]
    unlocks = (
        {u.id: u for u in db.scalars(select(RestrictionUnlock).where(RestrictionUnlock.id.in_(ids)))} if ids else {}
    )
    can = has_permission(user, UNLOCK)
    out = []
    for r, d in rows:
        state = rq.effective_state(r, now)
        until, active = rq.unlock_end(unlocks.get(r.unlock_id) if r.unlock_id else None, now)
        _, bname, _, rname = _where(d)
        out.append(
            UsbRequestOut(
                id=r.id,
                device_id=d.id,
                hostname=d.hostname,
                alias=d.alias,
                user_name=pc_user_name(d.assigned_user),
                branch_name=bname,
                room_name=rname,
                username=r.username,
                reason=r.reason,
                minutes=r.minutes,
                state=state,  # type: ignore[arg-type]
                created_at=r.created_at,
                expires_at=r.expires_at,
                decided_by=r.decided_by,
                decided_at=r.decided_at,
                note=r.note,
                unlock_id=r.unlock_id,
                until=until if state == "approved" else None,
                active=active and state == "approved",
                can_decide=can and state == "pending" and scope.manages_device(d),
                username_signed_in=(
                    _plain_name(r.username) in signed[d.id] if signed is not None and d.id in signed else None
                ),
            )
        )
    return out


def _scoped(scope: Scope) -> Select[tuple[RestrictionRequest, Device]]:
    q = (
        select(RestrictionRequest, Device)
        .join(Device, Device.id == RestrictionRequest.device_id)
        .options(joinedload(Device.room).joinedload(Room.branch))
    )
    filt = scope.device_filter()
    return q.where(filt) if filt is not None else q


@router.get("/restrictions/requests", response_model=UsbRequestList)
def list_requests(
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    user: ReadDep,
    status: Literal["pending", "history"] = "pending",
    device_id: int | None = None,
) -> UsbRequestList:
    """Waiting requests (oldest first) or the answered / expired ones (newest first, at most 500)."""
    now = utcnow()
    if rq.expire_stale(db, now):
        db.commit()
    q = _scoped(scope)
    if device_id is not None:
        q = q.where(RestrictionRequest.device_id == device_id)
    if status == "pending":
        q = q.where(RestrictionRequest.state == "pending").order_by(
            RestrictionRequest.created_at, RestrictionRequest.id
        )
    else:
        q = q.where(RestrictionRequest.state != "pending").order_by(
            RestrictionRequest.created_at.desc(), RestrictionRequest.id.desc()
        )
    rows = [(r, d) for r, d in db.execute(q.limit(500)).unique().all()]
    signed = _signed_in(provider, rows) if status == "pending" else None
    items = _rows_out(db, rows, user, scope, now, signed)
    return UsbRequestList(items=items, pending=_pending_count(db, scope, now), as_of=now)


def _pending_count(db: Session, scope: Scope, now: datetime) -> int:
    """Requests waiting for IT on the devices the user sees (one past its hour counts as expired, without a write)."""
    q = (
        select(func.count(RestrictionRequest.id))
        .join(Device, Device.id == RestrictionRequest.device_id)
        .where(RestrictionRequest.state == "pending", RestrictionRequest.expires_at > now)
    )
    filt = scope.device_filter()
    return int(db.scalar(q.where(filt) if filt is not None else q) or 0)


@router.get("/restrictions/requests/count", response_model=UsbRequestCount)
def count_requests(db: DbDep, scope: ScopeDep, user: ReadDep) -> UsbRequestCount:
    """Only the number waiting (the nav badge polls it): no rows, no call to the monitoring provider, no write."""
    now = utcnow()
    return UsbRequestCount(pending=_pending_count(db, scope, now), as_of=now)


def _visible(db: Session, scope: Scope, request_id: int) -> tuple[RestrictionRequest, Device]:
    r = db.get(RestrictionRequest, request_id)
    d = db.get(Device, r.device_id) if r is not None else None
    if r is None or d is None or not scope.sees_device(d):
        raise not_found("Request")
    return r, d


def _still_open(db: Session, r: RestrictionRequest, now: datetime) -> None:
    state = rq.effective_state(r, now)
    if state == "expired":
        if r.state == "pending":
            r.state = "expired"
            db.commit()
        raise ApiError(
            409, "request_expired", "Nobody answered this request within an hour. The PC user can ask again."
        )
    if state != "pending":
        who = f" by {r.decided_by}" if r.decided_by else ""
        raise ApiError(409, "request_decided", f"This request was already {state}{who}")


def _claim(db: Session, r: RestrictionRequest, now: datetime, state: str, user: User, note: str | None) -> None:
    """Changes the request's state only while it is still pending: UPDATE ... WHERE state = 'pending', then the row
    count says whether this approver won (C21.9). Two people who click at the same moment cannot both decide; the
    other one gets 409. The caller commits (or the whole change is rolled back)."""
    res = db.execute(
        update(RestrictionRequest)
        .where(
            RestrictionRequest.id == r.id, RestrictionRequest.state == "pending", RestrictionRequest.expires_at > now
        )
        .values(state=state, decided_by=user.username, decided_at=now, note=note)
        .execution_options(synchronize_session="fetch")
    )
    if res.rowcount != 1:
        db.rollback()
        db.refresh(r)
        _still_open(db, r, now)  # says why: expired, or already approved / declined (and by whom)
        raise ApiError(409, "request_decided", "This request was already answered")


def _one(db: Session, r: RestrictionRequest, d: Device, user: User, scope: Scope) -> UsbRequestOut:
    return _rows_out(db, [(r, d)], user, scope, utcnow())[0]


@router.post("/restrictions/requests/{request_id}/approve", response_model=UsbRequestOut)
def approve_request(
    request_id: int, body: ApproveIn, request: Request, db: DbDep, scope: ScopeDep, user: ReadDep
) -> UsbRequestOut:
    """Unlocks USB storage on the PC for the asked time (or `minutes`), through the unlock endpoint: the same right
    (restrictions.unlock), guard rails (approved, manage scope), step-up, limit, event and audit as an unlock made on
    the device page; plus audit restrictions.request_approve."""
    r, _ = _visible(db, scope, request_id)
    now = utcnow()
    _still_open(db, r, now)
    target = require_device_control(UNLOCK, "restrictions.request_approve")(r.device_id, request, db, user, scope)
    note = _clean_text(body.note, "note", 0) or None
    minutes = body.minutes or r.minutes
    reason = f"Asked on the PC by {r.username}: {r.reason}"[:500]
    _claim(db, r, now, "approved", user, note)
    # create_unlock checks the rules (USB still enforced, the limit) and commits the unlock with this decision; when
    # it refuses, nothing is stored and the request stays open.
    unlock = create_unlock(
        target.device.id, UnlockIn(setting=rq.USB, minutes=minutes, reason=reason), request, db, target
    )
    r.unlock_id = unlock.id
    record_control(
        db,
        request,
        user,
        "restrictions.request_approve",
        target.device,
        "ok",
        detail={
            "request_id": r.id,
            "username": r.username,
            "reason": r.reason,
            "asked_minutes": r.minutes,
            "minutes": minutes,
            "note": note,
            "unlock_id": unlock.id,
            "job_id": unlock.job_id,
        },
        commit=False,
    )
    db.commit()
    return _one(db, r, target.device, user, scope)


@router.post("/restrictions/requests/{request_id}/decline", response_model=UsbRequestOut)
def decline_request(
    request_id: int, body: DeclineIn, request: Request, db: DbDep, scope: ScopeDep, user: ReadDep
) -> UsbRequestOut:
    """Declines with an optional note (the PC user sees it). Needs restrictions.unlock and the device in the manage
    scope; no step-up (nothing on the PC changes)."""
    r, d = _visible(db, scope, request_id)
    now = utcnow()
    _still_open(db, r, now)
    action = "restrictions.request_decline"
    if not has_permission(user, UNLOCK):
        record_control(db, request, user, action, d, "refused", f"missing_permission:{UNLOCK}")
        raise forbidden(f"Missing permission: {UNLOCK}")
    if not scope.manages_device(d):
        record_control(db, request, user, action, d, "refused", "view_only")
        raise forbidden("You can view this PC because it serves your branch, but you can't decide its requests")
    note = _clean_text(body.note, "note", 0) or None
    _claim(db, r, now, "declined", user, note)
    record_control(
        db,
        request,
        user,
        action,
        d,
        "ok",
        detail={"request_id": r.id, "username": r.username, "reason": r.reason, "note": note},
        commit=False,
    )
    db.commit()
    return _one(db, r, d, user, scope)
