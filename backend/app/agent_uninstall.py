"""Request 147: removing PC Helper from a PC, and noticing when it was removed by hand.

The PC's own uninstaller (agent/installer/Uninstall-Orbit.ps1, the single "Orbit PC Helper" entry in Programs and
Features) asks for a reason, asks Orbit whether an approval is needed, and reports who removed it BEFORE it removes
anything. It talks with the updater's identity (Authorization: Orbit-Agent <id>, never claimed here).

Agent routes (/api/agent/uninstall/...):
- POST check   {device_key, code?}: is an approval needed (the setting below), is this code valid? Changes nothing.
- POST report  {device_key, user, reason, code?, version?}: refused (403 approval_needed / code_invalid) while an
               approval is needed and the code is not valid; else the code is used up, the removal is kept for the
               device page, one critical alert "Orbit removed from <PC> by <user>: <reason>" and one audit row.
Dashboard routes:
- GET   /devices/{id}/uninstall       the device page card: the setting, a waiting code (hint only), the removal
- POST  /devices/{id}/uninstall-code  a one-time code (devices.manage in scope + "confirm it's you"; 24 h, one use,
                                      audited). Shown once; a new code replaces the old one.
- GET   /settings/uninstall           "Allow PC Helper uninstall without approval" (default off)
- PATCH /settings/uninstall           super admins, "confirm it's you", audited
Removed by hand (no report): missing_alerts() raises "PC Helper missing on a PC that is on the network" (rule
health.agent_missing) for an agent PC whose monitoring, remote control and updater have all been silent for over an
hour while the network still shows it (other PCs' neighbour tables or Orbit's scan, or an RDP session from it).
State lives in app_settings rows (no migration): the codes, the removals and when the network last showed each PC.
"""

from __future__ import annotations

import hmac
import logging
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from . import agent_updates as au
from . import alerts, audit, entrance
from . import setup as st
from .agent_limits import count_failures
from .app_settings import get_setting, set_setting
from .deps import DbDep, ScopeDep, SuperAdminDep, UserDep, check_step_up, require_permission
from .errors import ApiError, forbidden, not_found
from .models import AgentUpdateStatus, AppSetting, Device, RdpSession, User
from .timeutil import Ts, as_utc, iso, parse_ts, utcnow

log = logging.getLogger("orbit.agent_uninstall")

OPEN_KEY = "agent.uninstall_open"  # app_settings.DEFAULTS: False = an uninstall needs a one-time code
CODES_KEY = "agent.uninstall_codes"  # {device id: {hash, hint, expires_at, by, created_at}}
REPORTS_KEY = "agent.uninstall_reports"  # {device id: {by, reason, at, version, with_code}}
NET_SEEN_KEY = "agent.net_seen"  # {device id: when the network last showed this agent PC}
CODE_VALID = timedelta(hours=24)
REASON_MIN = 10  # characters ("a few words")
CHECK_LIMIT = (20, 600.0)  # per device key: check + report together
RULE_REMOVED = "agent.removed"
RULE_MISSING = "health.agent_missing"
SILENT_FOR = timedelta(hours=1)  # monitoring, remote control and updater all silent this long
NET_FRESH = timedelta(minutes=45)  # the network showed the PC this recently

agent_router = APIRouter(prefix="/agent/uninstall", tags=["agent"])
router = APIRouter(tags=["agent-uninstall"])
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]


# ---- stored state ---------------------------------------------------------------------------------------------------


def _raw(db: Session, key: str) -> dict[str, Any]:
    row = db.get(AppSetting, key)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


def _save(db: Session, key: str, value: dict[str, Any], by: str) -> None:
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value = value
    row.updated_by = by[:80]
    row.updated_at = utcnow()
    db.flush()


def uninstall_open(db: Session) -> bool:
    return get_setting(db, OPEN_KEY) is True


def note_network_seen(db: Session, seen: dict[int, datetime], now: datetime) -> None:
    """Discovery (app/discovery.py apply_finds): the agent PCs the network showed in this run. Old entries (a week)
    are dropped so the row stays small."""
    cur = _raw(db, NET_SEEN_KEY)
    for dev_id, at in seen.items():
        old = parse_ts(str(cur.get(str(dev_id)) or ""))
        if old is None or as_utc(at) > as_utc(old):
            cur[str(dev_id)] = iso(as_utc(at))
    cutoff = now - timedelta(days=7)
    cur = {k: v for k, v in cur.items() if (parse_ts(str(v)) or cutoff) > cutoff}
    _save(db, NET_SEEN_KEY, cur, "discovery")


def _code_entry(db: Session, device_id: int, now: datetime) -> dict[str, Any] | None:
    e = _raw(db, CODES_KEY).get(str(device_id))
    if not isinstance(e, dict):
        return None
    exp = parse_ts(str(e.get("expires_at") or ""))
    if exp is None or as_utc(exp) <= now:
        return None
    return e


def _code_matches(db: Session, device_id: int, raw: str | None, now: datetime) -> bool:
    e = _code_entry(db, device_id, now)
    norm = st.normalize_code(raw)
    if e is None or norm is None:
        return False
    return hmac.compare_digest(str(e.get("hash") or ""), st.hash_code(norm))


def _use_code(db: Session, device_id: int) -> None:
    codes = _raw(db, CODES_KEY)
    if codes.pop(str(device_id), None) is not None:
        _save(db, CODES_KEY, codes, "uninstall")


def removal_for(db: Session, device_id: int) -> dict[str, Any] | None:
    """The reported removal, while the PC's updater has not checked in after it (a reinstall ends it)."""
    r = _raw(db, REPORTS_KEY).get(str(device_id))
    if not isinstance(r, dict):
        return None
    at = parse_ts(str(r.get("at") or ""))
    last = db.scalar(select(AgentUpdateStatus.last_check_at).where(AgentUpdateStatus.device_id == device_id))
    if at is not None and last is not None and as_utc(last) > as_utc(at) + timedelta(minutes=5):
        return None
    return r


# ---- agent routes -------------------------------------------------------------------------------------------------


class CheckIn(BaseModel):
    device_key: str = Field(min_length=1, max_length=128)
    code: str | None = Field(default=None, max_length=40)


class CheckOut(BaseModel):
    approval_needed: bool
    code_ok: bool | None = None  # None: no code sent


class ReportIn(CheckIn):
    user: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=500)
    version: str | None = Field(default=None, max_length=32)


class ReportOut(BaseModel):
    ok: bool = True


def _agent_device(db: DbDep, request: Request, device_key: str) -> Device:
    from .routers.agent_updates import _agent_secret, _status_row

    secret = _agent_secret(request)
    with count_failures(request, f"uninstall:{device_key}"):
        device = au.find_device(db, device_key)
        if device is None or device.discovered_by != "agent":
            raise ApiError(404, "unknown_device", "Orbit has no device with this key")
        _status_row(db, request, device, secret, claim=False)
    lim = entrance.limiter(request, request.app.state.agent_limiter)
    wait = lim.hit(f"uninstall:{device.device_key}", *CHECK_LIMIT)
    if wait:
        db.rollback()
        raise ApiError(429, "too_many_requests", "Too many tries; wait a few minutes", {"Retry-After": str(wait)})
    return device


@agent_router.post("/check", response_model=CheckOut)
def check(body: CheckIn, request: Request, db: DbDep) -> CheckOut:
    device = _agent_device(db, request, body.device_key)
    need = not uninstall_open(db)
    code_ok = _code_matches(db, device.id, body.code, utcnow()) if body.code else None
    db.commit()  # the identity row's check time (_status_row)
    return CheckOut(approval_needed=need, code_ok=code_ok)


@agent_router.post("/report", response_model=ReportOut)
def report(body: ReportIn, request: Request, db: DbDep) -> ReportOut:
    device = _agent_device(db, request, body.device_key)
    now = utcnow()
    reason = " ".join(body.reason.split())
    who = " ".join(body.user.split())[:120]
    if len(reason) < REASON_MIN:
        raise ApiError(422, "reason_too_short", f"Give a reason of at least {REASON_MIN} characters")
    with_code = False
    if not uninstall_open(db):
        if not body.code:
            raise ApiError(403, "approval_needed", "Removing PC Helper needs a one-time code from IT")
        if not _code_matches(db, device.id, body.code, now):
            raise ApiError(
                403, "code_invalid", "This code is not valid for this PC (wrong, used or older than 24 hours)"
            )
        _use_code(db, device.id)
        with_code = True
    reports = _raw(db, REPORTS_KEY)
    reports[str(device.id)] = {
        "by": who,
        "reason": reason,
        "at": iso(now),
        "version": (body.version or "")[:32] or None,
        "with_code": with_code,
    }
    _save(db, REPORTS_KEY, reports, f"PC {device.hostname}")
    # A reported uninstall frees the PC's update identity, so the next install claims a fresh one by itself instead of
    # "agent_identity_mismatch" until a super admin resets it (23 Oct 2026, LAB-05). If the removal then fails, the same
    # PC simply claims its old identity again at its next check-in.
    status = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device.id))
    if status is not None:
        status.secret_hash = None
        status.identity_mismatch_at = None
    alerts.raise_alert(
        db,
        rule=RULE_REMOVED,
        key=f"agent_removed:{device.id}",
        severity="critical",
        title=f"Orbit removed from {device.hostname} by {who}: {reason}"[:255],
        summary=(
            ("Removed with a one-time code from IT. " if with_code else "Removing without approval is allowed now. ")
            + "Monitoring, remote control and the restrictions stop on this PC. Run Orbit Setup on it again to put "
            "PC Helper back."
        ),
        detail={"by": who, "reason": reason, "with_code": with_code, "version": body.version},
        device_id=device.id,
        room_id=device.room_id,
        at=now,
    )
    audit.record(
        db,
        request,
        None,
        "agent.uninstall",
        "device",
        device.id,
        {"hostname": device.hostname, "by": who, "reason": reason, "with_code": with_code, "version": body.version},
        username=f"PC {device.hostname}"[:80],
        commit=False,
    )
    db.commit()
    log.warning("PC Helper removed from %s by %s: %s", device.hostname, who, reason)
    return ReportOut()


# ---- dashboard routes ---------------------------------------------------------------------------------------------


class CodeInfo(BaseModel):
    hint: str
    expires_at: Ts
    by: str


class RemovalOut(BaseModel):
    by: str
    reason: str
    at: Ts
    with_code: bool = False


class DeviceUninstallOut(BaseModel):
    open: bool  # uninstall allowed without approval
    code: CodeInfo | None = None
    removed: RemovalOut | None = None


class CodeCreatedOut(BaseModel):
    code: str
    expires_at: Ts


class UninstallSettingsOut(BaseModel):
    open: bool


class UninstallSettingsIn(BaseModel):
    open: bool


def _visible(db: DbDep, scope: ScopeDep, device_id: int) -> Device:
    d = db.get(Device, device_id)
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    return d


@router.get("/devices/{device_id}/uninstall", response_model=DeviceUninstallOut)
def device_uninstall(device_id: int, db: DbDep, scope: ScopeDep, _: UserDep) -> DeviceUninstallOut:
    d = _visible(db, scope, device_id)
    e = _code_entry(db, d.id, utcnow())
    r = removal_for(db, d.id)
    return DeviceUninstallOut(
        open=uninstall_open(db),
        code=CodeInfo(hint=str(e["hint"]), expires_at=parse_ts(str(e["expires_at"])), by=str(e.get("by") or ""))
        if e
        else None,
        removed=RemovalOut(
            by=str(r.get("by") or ""),
            reason=str(r.get("reason") or ""),
            at=parse_ts(str(r.get("at"))),
            with_code=bool(r.get("with_code")),
        )
        if r and parse_ts(str(r.get("at") or ""))
        else None,
    )


@router.post("/devices/{device_id}/uninstall-code", response_model=CodeCreatedOut)
def make_code(device_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> CodeCreatedOut:
    d = _visible(db, scope, device_id)
    if not scope.manages_device(d):
        raise forbidden("This PC is outside the branches and rooms you manage")
    if d.discovered_by != "agent":
        raise ApiError(422, "no_agent", "This device has no PC Helper")
    check_step_up(request, user)
    now = utcnow()
    norm = st.new_code()
    expires = now + CODE_VALID
    codes = _raw(db, CODES_KEY)
    codes[str(d.id)] = {
        "hash": st.hash_code(norm),
        "hint": st.code_hint(norm),
        "expires_at": iso(expires),
        "by": user.username,
        "created_at": iso(now),
    }
    _save(db, CODES_KEY, codes, user.username)
    audit.record(
        db,
        request,
        user,
        "agent.uninstall_code",
        "device",
        d.id,
        {"hostname": d.hostname, "hint": st.code_hint(norm), "expires_at": iso(expires)},
        commit=False,
    )
    db.commit()
    return CodeCreatedOut(code=st.format_code(norm), expires_at=expires)


@router.get("/settings/uninstall", response_model=UninstallSettingsOut)
def get_uninstall_settings(db: DbDep, _: UserDep) -> UninstallSettingsOut:
    return UninstallSettingsOut(open=uninstall_open(db))


@router.patch("/settings/uninstall", response_model=UninstallSettingsOut)
def set_uninstall_settings(
    body: UninstallSettingsIn, request: Request, db: DbDep, admin: SuperAdminDep
) -> UninstallSettingsOut:
    was = uninstall_open(db)
    if body.open != was:
        check_step_up(request, admin)
        set_setting(db, OPEN_KEY, body.open, admin)
        audit.record(
            db,
            request,
            admin,
            "agent.uninstall_setting",
            None,
            None,
            {"open": {"from": was, "to": body.open}},
            commit=False,
        )
        db.commit()
    return UninstallSettingsOut(open=uninstall_open(db))


# ---- removed by hand ----------------------------------------------------------------------------------------------


def missing_alerts(db: Session, devices: list[Device], now: datetime) -> dict[str, Any]:
    """Wanted "PC Helper missing on a PC that is on the network" alerts: an approved Windows agent PC that is not
    online (monitoring silent), whose remote control is not connected and whose updater has not checked in for
    SILENT_FOR, while the network showed it within NET_FRESH (neighbour tables / Orbit's scan, or an RDP session from
    it). A PC that reported its own removal is left out (its critical alert says it already)."""
    from .linux import is_linux
    from .rdp_clients import is_rdp_only
    from .remote_link import MeshView

    cands = [
        d
        for d in devices
        if d.state == "approved"
        and d.discovered_by == "agent"
        and d.last_online_state != "online"
        and not is_linux(d)
        and not is_rdp_only(d)
    ]
    if not cands:
        return {}
    view = MeshView.load(db, now)
    if not view.fresh:
        return {}  # can't tell whether remote control is connected
    cands = [d for d in cands if not (d.mesh_node_id and view.online(d.mesh_node_id))]
    if not cands:
        return {}
    ids = [d.id for d in cands]
    checks = dict(
        db.execute(
            select(AgentUpdateStatus.device_id, AgentUpdateStatus.last_check_at).where(
                AgentUpdateStatus.device_id.in_(ids)
            )
        ).all()
    )
    net = _raw(db, NET_SEEN_KEY)
    rdp: dict[int, datetime] = {}
    names = {d.hostname.upper(): d.id for d in cands if d.hostname}
    for cid, cname, upd in db.execute(
        select(RdpSession.client_device_id, RdpSession.client_name, RdpSession.updated_at).where(
            RdpSession.ended_at.is_(None),
            RdpSession.updated_at >= now - NET_FRESH,
            or_(RdpSession.client_device_id.in_(ids), RdpSession.client_name.is_not(None)),
        )
    ).all():
        dev_id = cid if cid in ids else names.get(str(cname or "").upper())
        if dev_id is not None and upd is not None:
            rdp[dev_id] = max(rdp.get(dev_id, as_utc(upd)), as_utc(upd))
    want: dict[str, Any] = {}
    for d in cands:
        last = checks.get(d.id)
        if last is not None and now - as_utc(last) <= SILENT_FOR:
            continue
        if last is None and now - as_utc(d.approved_at or d.created_at or now) <= SILENT_FOR:
            continue
        seen_net = parse_ts(str(net.get(str(d.id)) or ""))
        seen = [t for t in (as_utc(seen_net) if seen_net else None, rdp.get(d.id)) if t is not None]
        if not seen or now - max(seen) > NET_FRESH:
            continue
        if removal_for(db, d.id) is not None:
            continue
        how = "an RDP session from it" if d.id in rdp else "other PCs' network tables or Orbit's network scan"
        want[f"agent_missing:{d.id}"] = dict(
            severity="warning",
            title=f"PC Helper missing on {d.hostname}, but the PC is on the network",
            summary=(
                f"The network still shows this PC ({how}), but its monitoring, remote control and updater have all "
                "been silent for over an hour. PC Helper may have been removed or blocked by hand (an antivirus, or "
                "an uninstall without Orbit's uninstaller). Check the PC and run Orbit Setup on it again."
            ),
            detail={"network_seen_at": iso(max(seen)), "updater_last_check": iso(as_utc(last)) if last else None},
            device_id=d.id,
            room_id=d.room_id,
        )
    return want
