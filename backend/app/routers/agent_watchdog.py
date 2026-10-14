"""T12: the PC's Orbit watchdog reports here: POST /api/agent/watchdog.

The watchdog on each Windows PC (agent/updater/ServiceGuard.ps1, run every minute by Orbit Live and by the updater)
starts Orbit's services again when someone stopped them, and the session guard (SessionGuard.ps1) starts the PC Helper
again in a user's session. What happened is sent here, with the updater's identity ("Authorization: Orbit-Agent <id>",
never claimed here; failed checks counted apart like the push):
  service_restarted  an Orbit service was found stopped and started again (what: monitor | remote)
  service_down       ... and it would not start
  service_killed     Windows recorded it ended unexpectedly (event 7031/7034: ended in Task Manager, or a crash);
                     Windows started it again after 5 s (the restart actions)
  service_disabled   it is disabled (event 7040 names the account that did it); Orbit does not turn it back on
  app_restarted      the PC Helper (tray) or the session helper was not running in a user's session and was started
                     again; count = how often today (IST) for that user
Alerts (app/alerts.py): agent.service_stopped for every service event (one alert per PC, service and IST day; repeats
bump its count), agent.helper_ended once one user's PC Helper or session helper had to be started again 3 times a day.
At most 50 events per report, 20 reports per PC in 10 minutes.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from .. import agent_updates as au
from .. import alerts, entrance
from ..agent_limits import count_failures
from ..deps import DbDep
from ..errors import ApiError
from ..market_hours import IST
from ..models import Device
from ..timeutil import as_utc, parse_ts, utcnow
from .agent_updates import _agent_secret, _status_row

agent_router = APIRouter(prefix="/agent", tags=["agent"])

REPORT_LIMIT = (20, 600.0)  # per device key
REPORT_GLOBAL_LIMIT = (600, 60.0)  # all watchdog reports together
HELPER_ALERT_AT = 3  # restarts of one user's PC Helper / session helper in a day
LABELS = {
    "monitor": "Orbit Monitor (the Zabbix agent)",
    "remote": "Orbit Remote (remote control)",
    "tray": "The PC Helper (Orbit icon)",
    "helper": "The Orbit session helper",
}
EventKind = Literal["service_restarted", "service_down", "service_killed", "service_disabled", "app_restarted"]


class WatchdogEventIn(BaseModel):
    kind: EventKind
    what: Literal["monitor", "remote", "tray", "helper"]
    at: str = Field(max_length=40)
    user: str | None = Field(default=None, max_length=120)
    count: int | None = Field(default=None, ge=0, le=100000)
    detail: str | None = Field(default=None, max_length=300)


class WatchdogIn(BaseModel):
    device_key: str = Field(min_length=1, max_length=128)
    events: list[WatchdogEventIn] = Field(min_length=1, max_length=50)


def _ist_day(at: object) -> str:
    return as_utc(at).astimezone(IST).date().isoformat()  # type: ignore[arg-type]


def apply_event(db: DbDep, device: Device, ev: WatchdogEventIn) -> bool:
    """One event -> an alert (or nothing). True when an alert was raised or bumped."""
    now = utcnow()
    at = parse_ts(ev.at) or now
    if at > now:
        at = now  # a PC clock ahead never puts an alert in the future
    if now - at > timedelta(days=7):
        return False  # a queue the PC kept for a week is history, not an alert
    host = device.hostname
    label = LABELS[ev.what]
    detail = (ev.detail or "").strip() or None
    where = {"device_id": device.id, "room_id": device.room_id}
    info = {"kind": ev.kind, "what": ev.what, "user": ev.user, "count": ev.count, "detail": detail}
    day = _ist_day(at)
    if ev.kind == "app_restarted":
        if (ev.count or 0) < HELPER_ALERT_AT:
            return False
        user = (ev.user or "a user").strip()
        alerts.raise_alert(
            db,
            rule="agent.helper_ended",
            # At most one such alert per PC and day (audit F9 / F10.3): the user is free text from the PC, so it never
            # becomes part of the key; later reports update the title and bump the count.
            key=f"agent_app:{device.id}:{day}",
            severity="warning",
            title=f"{label} was ended {ev.count} times today on {host} ({user})",
            summary="Orbit started it again each time. Someone may be ending it in Task Manager; tell them it is "
            "the office's IT helper.",
            detail=info,
            at=at,
            **where,
        )
        return True
    if ev.kind == "service_disabled":
        by = f" by {ev.user}" if ev.user else ""
        alerts.raise_alert(
            db,
            rule="agent.service_stopped",
            key=f"agent_service:{device.id}:{ev.what}:disabled:{day}",
            severity="warning",
            title=f"{label} was disabled on {host}{by}",
            summary="Orbit doesn't turn it back on: a Windows administrator did this. Set it back to Automatic in "
            "Services, or run the Orbit installer on the PC again.",
            detail=info,
            at=at,
            **where,
        )
        return True
    titles = {
        "service_killed": (
            "warning",
            f"{label} was ended on {host}",
            "Ended in Task Manager, or it crashed. Windows started it again within seconds.",
        ),
        "service_restarted": ("warning", f"{label} was stopped on {host}", "Orbit started it again."),
        "service_down": (
            "critical",
            f"{label} is stopped on {host} and does not start",
            "Orbit tried to start it again and could not. Check the PC (Services, the antivirus).",
        ),
    }
    severity, title, summary = titles[ev.kind]
    alerts.raise_alert(
        db,
        rule="agent.service_stopped",
        key=f"agent_service:{device.id}:{ev.what}:stopped:{day}",
        severity=severity,
        title=title,
        summary=summary,
        detail=info,
        at=at,
        **where,
    )
    return True


@agent_router.post("/watchdog", status_code=204)
def watchdog_report(body: WatchdogIn, request: Request, db: DbDep) -> Response:
    secret = _agent_secret(request)
    # The limits count only after the identity is verified (C21.7); failures go to their own small bucket.
    with count_failures(request, f"watchdog:{body.device_key}"):
        device = au.find_device(db, body.device_key)
        if device is None or device.discovered_by != "agent":
            raise ApiError(404, "unknown_device", "Orbit has no device with this key")
        _status_row(db, request, device, secret, claim=False)
    lim = entrance.limiter(request, request.app.state.agent_limiter)
    wait = lim.hit("watchdog:global", *REPORT_GLOBAL_LIMIT) or lim.hit(f"watchdog:{device.device_key}", *REPORT_LIMIT)
    if wait:
        db.rollback()
        raise ApiError(429, "too_many_requests", "Too many watchdog reports; try later", {"Retry-After": str(wait)})
    for ev in body.events:
        with db.begin_nested():
            apply_event(db, device, ev)
    db.commit()
    return Response(status_code=204)
