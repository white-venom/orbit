"""Phase 3 (optional item of the plan, section 3): "Ask IT for USB access" from the Orbit tray icon.

How it fits together (docs/policy-contract.md section 5, docs/api-contract.md "Restrictions"):
- **Token.** The tray runs as the signed-in user and can't read the PC's update identity (admins only). So every
  GET /agent/policy answer of a device that gets a policy carries a fresh random `request_token` (issue_token); the
  SYSTEM policy engine writes it to a file every user on the PC may read. Only SHA-256 hashes are kept: the newest and
  the one before it, so a tray that read the file just before the PC fetched again still works. The token proves only
  "someone on this PC": it can ask IT, nothing else. A device that gets no policy any more (retired, back in Pending,
  a Linux host) loses its token at its next fetch, and the request routes refuse devices that get no policy.
- **Request.** POST /agent/usb-requests {device_key, username, reason, minutes} with
  `Authorization: Orbit-Request <token>`: only while USB storage is enforced as read only, company pendrives only or
  blocked (and not unlocked now); at most MAX_OPEN open requests per device and MAX_PER_DAY in 24 hours; event
  `usb_access_requested` (info) once per request. Unanswered requests expire after an hour (EXPIRES_AFTER).
- **Decision** (dashboard, Restrictions → Requests): approve = an unlock of usb_storage made by the unlock endpoint
  (right restrictions.unlock, the control guard rails, step-up); decline with an optional note. Both audited.
  The tray polls GET /agent/usb-requests/{id} and shows the answer.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from . import restrictions as rx
from .models import Device, Event, RestrictionRequest, RestrictionRequestToken, RestrictionUnlock
from .timeutil import as_utc, utcnow

USB = "usb_storage"
REQUESTABLE = ("read_only", "company_only", "blocked")  # pendrives don't work (fully) here, so asking makes sense
MINUTES = (30, 60, 120, 240)  # what the tray offers
MAX_OPEN = 3  # open (pending) requests per device
MAX_PER_DAY = 10  # requests per device in 24 hours
DAY = timedelta(hours=24)
EXPIRES_AFTER = timedelta(hours=1)
POLL_SECONDS = 30
REASON_MAX = 200
NOTE_MAX = 200
USERNAME_MAX = 128
STATES = ("pending", "approved", "declined", "expired")
EVENT_KIND = "usb_access_requested"
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")


# ---- the request token ----------------------------------------------------------------------------------------------


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def issue_token(db: Session, device: Device, now: datetime | None = None) -> str:
    """A fresh token for this device's policy answer; the one before stays valid until the next fetch."""
    row = db.scalar(select(RestrictionRequestToken).where(RestrictionRequestToken.device_id == device.id))
    token = secrets.token_hex(32)
    if row is None:
        db.add(RestrictionRequestToken(device_id=device.id, token_hash=token_hash(token), issued_at=now or utcnow()))
    else:
        row.prev_hash = row.token_hash
        row.token_hash = token_hash(token)
        row.issued_at = now or utcnow()
    return token


def clear_token(db: Session, device: Device) -> None:
    db.execute(delete(RestrictionRequestToken).where(RestrictionRequestToken.device_id == device.id))


def token_ok(db: Session, device_id: int, token: str) -> bool:
    row = db.scalar(select(RestrictionRequestToken).where(RestrictionRequestToken.device_id == device_id))
    if row is None or not TOKEN_RE.match(token):
        return False
    want = token_hash(token)
    return any(h is not None and hmac.compare_digest(h, want) for h in (row.token_hash, row.prev_hash))


# ---- rules ---------------------------------------------------------------------------------------------------------


def expire_stale(db: Session, now: datetime, device_id: int | None = None) -> int:
    """Pending requests past their end become "expired" (nobody answered within the hour). The caller commits."""
    stmt = update(RestrictionRequest).where(RestrictionRequest.state == "pending", RestrictionRequest.expires_at <= now)
    if device_id is not None:
        stmt = stmt.where(RestrictionRequest.device_id == device_id)
    return int(db.execute(stmt.values(state="expired")).rowcount or 0)


def effective_state(r: RestrictionRequest, now: datetime) -> str:
    """The state now (a pending request past its end reads as expired before the next write marks it)."""
    if r.state == "pending" and as_utc(r.expires_at) <= now:
        return "expired"
    return r.state


def usb_status(db: Session, device: Device, now: datetime) -> tuple[dict[str, Any] | None, RestrictionUnlock | None]:
    """The device's effective usb_storage setting right now ({mode, value, ...}; None while paused) and its active
    unlock of usb_storage, if any."""
    ctx = rx.PolicyContext.load(db, now, [device.id])
    setting = None if ctx.paused.get("on") else ctx.effective(device).settings.get(USB)
    unlock = next((u for u in ctx.unlocks.get(device.id, []) if u.setting == USB), None)
    return setting, unlock


def requestable(setting: dict[str, Any] | None) -> bool:
    return setting is not None and setting.get("mode") == "enforce" and setting.get("value") in REQUESTABLE


def counts(db: Session, device_id: int, now: datetime) -> tuple[int, int]:
    """(open requests, requests in the last 24 hours) of one device."""
    open_n = db.scalar(
        select(func.count(RestrictionRequest.id)).where(
            RestrictionRequest.device_id == device_id,
            RestrictionRequest.state == "pending",
            RestrictionRequest.expires_at > now,
        )
    )
    day_n = db.scalar(
        select(func.count(RestrictionRequest.id)).where(
            RestrictionRequest.device_id == device_id, RestrictionRequest.created_at > now - DAY
        )
    )
    return int(open_n or 0), int(day_n or 0)


def minutes_label(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} minutes"
    h, m = divmod(minutes, 60)
    hours = f"{h} {'hour' if h == 1 else 'hours'}"
    return f"{hours} {m} min" if m else hours


def create_request(
    db: Session, device: Device, username: str, reason: str, minutes: int, now: datetime
) -> RestrictionRequest:
    """Stores a checked request and its event (the caller checked the rules and commits)."""
    r = RestrictionRequest(
        device_id=device.id,
        username=username,
        reason=reason,
        minutes=minutes,
        state="pending",
        created_at=now,
        expires_at=now + EXPIRES_AFTER,
    )
    db.add(r)
    title = f"USB access asked on {rx.device_label(device)} by {username} for {minutes_label(minutes)}: {reason}"
    db.add(Event(at=now, severity="info", kind=EVENT_KIND, title=title[:255], device_id=device.id))
    db.flush()
    return r


def unlock_end(u: RestrictionUnlock | None, now: datetime) -> tuple[datetime | None, bool]:
    """For an approved request's unlock: when it ends (or ended early) and whether it still runs."""
    if u is None:
        return None, False
    if u.ended_at is not None and as_utc(u.ended_at) < as_utc(u.until):
        return u.ended_at, False
    return u.until, as_utc(u.until) > now and u.ended_at is None


# ---- demo data -----------------------------------------------------------------------------------------------------


DEMO_PENDING = (
    ("HO-R2-PC15", "rahul", "Client gave KYC scans on a pendrive; copy them for account opening", 30, 6),
    ("BR2-R2-PC03", "meena", "Print the dispatch list from the courier's pendrive", 60, 18),
)


def seed_demo(db: Session, now: datetime | None = None) -> None:
    """Demo mode: two requests waiting for IT, one approved (linked to the demo's running unlock), one declined, one
    expired. No events (the demo's event list stays as it was)."""
    now = now or utcnow()
    names = [h for h, *_ in DEMO_PENDING]
    hosts = {
        d.hostname: d for d in db.scalars(select(Device).where(Device.state == "approved", Device.hostname.in_(names)))
    }
    for host, user, reason, minutes, ago in DEMO_PENDING:
        d = hosts.get(host)
        if d is None or not rx.applies_to(d):
            continue
        at = now - timedelta(minutes=ago)
        db.add(
            RestrictionRequest(
                device_id=d.id,
                username=user,
                reason=reason,
                minutes=minutes,
                state="pending",
                created_at=at,
                expires_at=at + EXPIRES_AFTER,
            )
        )
    running = db.scalar(
        select(RestrictionUnlock)
        .where(RestrictionUnlock.setting == USB, RestrictionUnlock.ended_at.is_(None))
        .order_by(RestrictionUnlock.until.desc())
        .limit(1)
    )
    if running is not None:
        at = as_utc(running.starts_at) - timedelta(minutes=4)
        db.add(
            RestrictionRequest(
                device_id=running.device_id,
                username="pankaj",
                reason="Copy the audit files for the visiting auditor",
                minutes=120,
                state="approved",
                created_at=at,
                expires_at=at + EXPIRES_AFTER,
                decided_by=running.created_by,
                decided_at=running.starts_at,
                unlock_id=running.id,
            )
        )
    for host, user, reason, state, days in (
        ("HO-R2-PC15", "rahul", "Install my own mouse software", "declined", 2),
        ("BR2-R2-PC03", "meena", "Copy songs for the office party", "expired", 4),
    ):
        d = hosts.get(host)
        if d is None or not rx.applies_to(d):
            continue
        at = now - timedelta(days=days, hours=3)
        declined = state == "declined"
        db.add(
            RestrictionRequest(
                device_id=d.id,
                username=user,
                reason=reason,
                minutes=30,
                state=state,
                created_at=at,
                expires_at=at + EXPIRES_AFTER,
                decided_by="admin" if declined else None,
                decided_at=at + timedelta(minutes=9) if declined else None,
                note="The mouse works without it; ask IT if something is missing" if declined else None,
            )
        )
    db.flush()
