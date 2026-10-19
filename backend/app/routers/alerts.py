"""In-dashboard Alerts tab.

- GET  /alerts                list (status default open + acked; filters severity, rule, group, device_id, q; paging)
- GET  /alerts/summary        open counts by severity, for the nav badge (cheap)
- GET  /alerts/health         open + acked counts of the "Orbit health" rules, for the Overview card (request 117)
- GET  /alerts/rules          every rule with its on/off and severity;  PUT /alerts/rules  (super admin) changes them
- GET  /alerts/{id}           one alert
- POST /alerts/{id}/ack | /resolve | /mute   (alerts.manage; audited)   POST /alerts/bulk  {ids, action}

Needs `alerts.view` to read and `alerts.manage` to change. Staff see the alerts of devices in their scope; alerts
about a line or firewall (no device) are for users with the "all" scope.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, and_, case, func, or_, select
from sqlalchemy.orm import Session

from .. import alerts as al
from ..audit import record
from ..deps import DbDep, ScopeDep, SuperAdminDep, require_permission
from ..errors import ApiError, not_found
from ..models import Alert, Device, User
from ..pc_user import pc_user_name
from ..scope import Scope
from ..timeutil import utcnow

router = APIRouter(tags=["alerts"])
ViewDep = Annotated[User, Depends(require_permission("alerts.view"))]
ManageDep = Annotated[User, Depends(require_permission("alerts.manage"))]

Status = Literal["open", "acked", "resolved"]


class AlertOut(BaseModel):
    id: int
    rule: str
    rule_label: str
    severity: str
    status: str
    key: str
    title: str
    summary: str | None
    device_id: int | None
    device_name: str | None
    user_name: str | None = None  # the person at the device (request 103)
    room_id: int | None
    branch_id: int | None
    line_id: int | None
    firewall_id: int | None
    detail: dict[str, Any]
    first_at: datetime
    last_at: datetime
    count: int
    acked_at: datetime | None
    acked_by: str | None
    ack_note: str | None
    resolved_at: datetime | None
    resolved_by: str | None
    resolve_reason: str | None
    muted_until: datetime | None


class AlertListOut(BaseModel):
    total: int
    items: list[AlertOut]


class AlertSummaryOut(BaseModel):
    critical: int
    warning: int
    info: int
    resolved_today: int
    badge: int  # open critical + warning that are not muted


class HealthRuleOut(BaseModel):
    rule: str
    label: str
    count: int  # open + acknowledged alerts of this rule in the user's scope
    severity: str | None  # the highest of them; null when count is 0
    enabled: bool


class HealthOut(BaseModel):
    """The Overview's "Orbit health" card: every rule of the group, in the Rules order."""

    total: int
    rules: list[HealthRuleOut]


class RuleOut(BaseModel):
    id: str
    label: str
    group: str
    default_severity: str
    severity: str
    enabled: bool


class RuleChange(BaseModel):
    enabled: bool | None = None
    severity: Literal["critical", "warning", "info"] | None = None


class RulesIn(BaseModel):
    rules: dict[str, RuleChange]


class NoteIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class MuteIn(BaseModel):
    hours: float = Field(gt=0, le=24 * 30)


class BulkIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)
    action: Literal["ack", "resolve"]
    note: str | None = Field(default=None, max_length=500)


# ---- scope ----------------------------------------------------------------------------------------------------------


def _scope_cond(db: Session, scope: Scope) -> ColumnElement[bool] | None:
    """SQL condition on Alert for what the user may see; None for everything."""
    if scope.all:
        return None
    cond = scope.device_filter()
    ids = select(Device.id).where(cond) if cond is not None else select(Device.id)
    parts: list[ColumnElement[bool]] = [Alert.device_id.in_(ids)]
    if scope.room_ids:
        parts.append(and_(Alert.device_id.is_(None), Alert.room_id.in_(scope.room_ids)))
    if scope.branch_ids:
        parts.append(and_(Alert.device_id.is_(None), Alert.branch_id.in_(scope.branch_ids)))
    return or_(*parts)


def _visible(db: Session, scope: Scope, alert_id: int) -> Alert:
    q = select(Alert).where(Alert.id == alert_id)
    cond = _scope_cond(db, scope)
    if cond is not None:
        q = q.where(cond)
    a = db.scalars(q).one_or_none()
    if a is None:
        raise not_found("Alert")
    return a


def _out(a: Alert, names: dict[int, str], users: dict[int, str | None] | None = None) -> AlertOut:
    r = al.RULE_BY_ID.get(a.rule)
    return AlertOut(
        id=a.id,
        rule=a.rule,
        rule_label=r.label if r else a.rule,
        severity=a.severity,
        status=a.status,
        key=a.key,
        title=a.title,
        summary=a.summary,
        device_id=a.device_id,
        device_name=names.get(a.device_id) if a.device_id is not None else None,
        user_name=(users or {}).get(a.device_id) if a.device_id is not None else None,
        room_id=a.room_id,
        branch_id=a.branch_id,
        line_id=a.line_id,
        firewall_id=a.firewall_id,
        detail=a.detail or {},
        first_at=a.first_at,
        last_at=a.last_at,
        count=a.count,
        acked_at=a.acked_at,
        acked_by=a.acked_by,
        ack_note=a.ack_note,
        resolved_at=a.resolved_at,
        resolved_by=a.resolved_by,
        resolve_reason=a.resolve_reason,
        muted_until=a.muted_until,
    )


def _outs(db: Session, rows: list[Alert]) -> list[AlertOut]:
    ids = {a.device_id for a in rows if a.device_id is not None}
    names: dict[int, str] = {}
    users: dict[int, str | None] = {}
    if ids:
        for did, host, person in db.execute(
            select(Device.id, Device.hostname, Device.assigned_user).where(Device.id.in_(ids))
        ).tuples():
            names[did] = host
            users[did] = pc_user_name(person)
    return [_out(a, names, users) for a in rows]


# ---- reading --------------------------------------------------------------------------------------------------------


@router.get("/alerts", response_model=AlertListOut)
def list_alerts(
    db: DbDep,
    scope: ScopeDep,
    _: ViewDep,
    status: Annotated[list[Status] | None, Query()] = None,
    severity: Literal["critical", "warning", "info"] | None = None,
    rule: str | None = None,
    group: str | None = Query(default=None, max_length=40),  # a Rules group, e.g. "Orbit health"
    device_id: int | None = None,
    q: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> AlertListOut:
    query = select(Alert).where(Alert.status.in_(status or ["open", "acked"]))
    cond = _scope_cond(db, scope)
    if cond is not None:
        query = query.where(cond)
    if severity:
        query = query.where(Alert.severity == severity)
    if rule:
        query = query.where(Alert.rule == rule)
    if group:
        query = query.where(Alert.rule.in_([r.id for r in al.RULES if r.group == group]))
    if device_id is not None:
        query = query.where(Alert.device_id == device_id)
    if q and q.strip():
        like = f"%{q.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(Alert.title).like(like),
                func.lower(func.coalesce(Alert.summary, "")).like(like),
                Alert.device_id.in_(
                    select(Device.id).where(func.lower(func.coalesce(Device.assigned_user, "")).like(like))
                ),
            )
        )
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    sev_order = case((Alert.severity == "critical", 0), (Alert.severity == "warning", 1), else_=2)
    rows = list(
        db.scalars(query.order_by(sev_order, Alert.last_at.desc(), Alert.id.desc()).limit(limit).offset(offset))
    )
    return AlertListOut(total=total, items=_outs(db, rows))


@router.get("/alerts/summary", response_model=AlertSummaryOut)
def alerts_summary(db: DbDep, scope: ScopeDep, _: ViewDep) -> AlertSummaryOut:
    cond = _scope_cond(db, scope)
    now = utcnow()
    open_q = select(Alert.severity, func.count()).where(Alert.status == "open").group_by(Alert.severity)
    muted_q = select(func.count()).where(
        Alert.status == "open", Alert.severity.in_(("critical", "warning")), Alert.muted_until > now
    )
    from ..market_hours import IST

    midnight = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    res_q = select(func.count()).where(Alert.status == "resolved", Alert.resolved_at >= midnight)
    if cond is not None:
        open_q, muted_q, res_q = open_q.where(cond), muted_q.where(cond), res_q.where(cond)
    counts = {s: n for s, n in db.execute(open_q).tuples().all()}
    crit, warn, info = counts.get("critical", 0), counts.get("warning", 0), counts.get("info", 0)
    muted = db.scalar(muted_q) or 0
    return AlertSummaryOut(
        critical=crit,
        warning=warn,
        info=info,
        resolved_today=db.scalar(res_q) or 0,
        badge=max(0, crit + warn - muted),
    )


@router.get("/alerts/health", response_model=HealthOut)
def alerts_health(db: DbDep, scope: ScopeDep, _: ViewDep) -> HealthOut:
    q = (
        select(Alert.rule, Alert.severity, func.count())
        .where(Alert.status.in_(al.OPEN), Alert.rule.in_(al.HEALTH_RULES))
        .group_by(Alert.rule, Alert.severity)
    )
    cond = _scope_cond(db, scope)
    if cond is not None:
        q = q.where(cond)
    counts: dict[str, int] = {}
    worst: dict[str, str] = {}
    rank = {s: i for i, s in enumerate(al.SEVERITIES)}
    for rule, sev, n in db.execute(q).tuples().all():
        counts[rule] = counts.get(rule, 0) + n
        if rank.get(sev, 0) >= rank.get(worst.get(rule, ""), -1):
            worst[rule] = sev
    rules = [
        HealthRuleOut(
            rule=r["id"],
            label=r["label"],
            count=counts.get(r["id"], 0),
            severity=worst.get(r["id"]),
            enabled=r["enabled"],
        )
        for r in al.rules_state(db)
        if r["group"] == al.HEALTH_GROUP
    ]
    return HealthOut(total=sum(r.count for r in rules), rules=rules)


@router.get("/alerts/rules", response_model=list[RuleOut])
def get_rules(db: DbDep, _: ViewDep) -> list[RuleOut]:
    return [RuleOut(**r) for r in al.rules_state(db)]


@router.put("/alerts/rules", response_model=list[RuleOut])
def put_rules(body: RulesIn, request: Request, db: DbDep, user: SuperAdminDep) -> list[RuleOut]:
    changes = {rid: c.model_dump(exclude_none=True) for rid, c in body.rules.items()}
    try:
        al.save_rules(db, changes, user.username)
    except KeyError as exc:
        raise ApiError(422, "validation_error", f"Unknown alert rule: {exc.args[0]}") from exc
    record(db, request, user, "alerts.rules", "alert_rules", None, {"changes": changes}, commit=False)
    db.commit()
    return [RuleOut(**r) for r in al.rules_state(db)]


@router.get("/alerts/{alert_id}", response_model=AlertOut)
def get_alert(alert_id: int, db: DbDep, scope: ScopeDep, _: ViewDep) -> AlertOut:
    return _outs(db, [_visible(db, scope, alert_id)])[0]


# ---- changing -------------------------------------------------------------------------------------------------------


def _ack(a: Alert, user: User, note: str | None) -> bool:
    if a.status != "open":
        return False
    a.status = "acked"
    a.acked_at = utcnow()
    a.acked_by = user.username
    a.ack_note = (note or "").strip()[:500] or None
    return True


def _resolve(a: Alert, user: User, note: str | None) -> bool:
    if a.status == "resolved":
        return False
    a.status = "resolved"
    a.resolved_at = utcnow()
    a.resolved_by = user.username
    a.resolve_reason = ((note or "").strip() or "Closed by hand")[:500]
    return True


@router.post("/alerts/bulk")
def bulk(body: BulkIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> dict[str, int]:
    query = select(Alert).where(Alert.id.in_(body.ids))
    cond = _scope_cond(db, scope)
    if cond is not None:
        query = query.where(cond)
    done = 0
    fn = _ack if body.action == "ack" else _resolve
    for a in db.scalars(query):
        if fn(a, user, body.note):
            done += 1
    record(db, request, user, f"alerts.{body.action}", "alert", None, {"ids": body.ids, "changed": done}, commit=False)
    db.commit()
    return {"changed": done}


@router.post("/alerts/{alert_id}/ack", response_model=AlertOut)
def ack(alert_id: int, body: NoteIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> AlertOut:
    a = _visible(db, scope, alert_id)
    _ack(a, user, body.note)
    record(db, request, user, "alerts.ack", "alert", a.id, {"rule": a.rule, "note": body.note}, commit=False)
    db.commit()
    return _outs(db, [a])[0]


@router.post("/alerts/{alert_id}/resolve", response_model=AlertOut)
def resolve(alert_id: int, body: NoteIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> AlertOut:
    a = _visible(db, scope, alert_id)
    _resolve(a, user, body.note)
    record(db, request, user, "alerts.resolve", "alert", a.id, {"rule": a.rule, "note": body.note}, commit=False)
    db.commit()
    return _outs(db, [a])[0]


@router.post("/alerts/{alert_id}/mute", response_model=AlertOut)
def mute(alert_id: int, body: MuteIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> AlertOut:
    a = _visible(db, scope, alert_id)
    a.muted_until = al.mute_until(body.hours)
    record(db, request, user, "alerts.mute", "alert", a.id, {"rule": a.rule, "hours": body.hours}, commit=False)
    db.commit()
    return _outs(db, [a])[0]
