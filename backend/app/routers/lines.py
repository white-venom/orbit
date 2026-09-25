"""Internet lines (leased + broadband)."""

from __future__ import annotations

import ipaddress
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import audit
from ..deps import DbDep, ProviderDep, ScopeDep, require_permission
from ..errors import ApiError, not_found
from ..models import Branch, Event, Firewall, Line, User
from ..providers.base import METRIC_UNITS
from ..schemas import LineIn, LineList, LineMetric, LineOut, LinePatch, MetricsOut, Range
from ..scope import Scope, require_branch
from ..timeutil import utcnow
from ..views import line_out

router = APIRouter(prefix="/lines", tags=["lines"])
ViewDep = Annotated[User, Depends(require_permission("lines.view"))]
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]


def _visible(db: Session, scope: Scope, line_id: int) -> Line:
    ln = db.get(Line, line_id)
    if ln is None or not scope.sees_branch(ln.branch_id):
        raise not_found("Line")
    return ln


def _validate(db: Session, data: dict[str, Any], scope: Scope) -> None:
    if data.get("branch_id") is not None and (
        db.get(Branch, data["branch_id"]) is None or not scope.sees_branch(data["branch_id"])
    ):
        raise not_found("Branch")
    if "branch_id" in data:
        require_branch(scope, data["branch_id"])
    if data.get("firewall_id") is not None:
        fw = db.get(Firewall, data["firewall_id"])
        if fw is None or not scope.sees_branch(fw.branch_id):
            raise not_found("Firewall")
    for field_name in ("gateway_ip",):
        if data.get(field_name):
            try:
                ipaddress.ip_address(data[field_name])
            except ValueError as exc:
                raise ApiError(422, "validation_error", f"{field_name}: not a valid IP address") from exc
    for ip in data.get("static_ips") or []:
        try:
            ipaddress.ip_address(ip)
        except ValueError as exc:
            raise ApiError(422, "validation_error", f"static_ips: {ip} is not a valid IP address") from exc


@router.get("", response_model=LineList)
def list_lines(db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep) -> LineList:
    lines = [
        ln
        for ln in db.scalars(select(Line).order_by(Line.kind.desc(), Line.id)).all()
        if scope.sees_branch(ln.branch_id)
    ]
    live = provider.line_live(lines)
    return LineList(items=[line_out(ln, live.get(ln.id)) for ln in lines], as_of=utcnow())


@router.get("/{line_id}", response_model=LineOut)
def get_line(line_id: int, db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep) -> LineOut:
    ln = _visible(db, scope, line_id)
    return line_out(ln, provider.line_live([ln]).get(ln.id))


@router.get("/{line_id}/metrics", response_model=MetricsOut)
def line_metrics(
    line_id: int,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    _: ViewDep,
    metric: LineMetric = "latency",
    range: Range = "1h",  # noqa: A002 - contract name
) -> MetricsOut:
    ln = _visible(db, scope, line_id)
    return MetricsOut(metric=metric, unit=METRIC_UNITS[metric], points=provider.line_metrics(ln, metric, range))


@router.post("", response_model=LineOut, status_code=201)
def create_line(
    body: LineIn, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> LineOut:
    data = body.model_dump()
    _validate(db, data, scope)
    ln = Line(**data)
    db.add(ln)
    db.flush()
    audit.record(db, request, user, "line.create", "line", ln.id, data, commit=False)
    db.commit()
    return line_out(ln, provider.line_live([ln]).get(ln.id))


@router.patch("/{line_id}", response_model=LineOut)
def update_line(
    line_id: int, body: LinePatch, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> LineOut:
    ln = _visible(db, scope, line_id)
    require_branch(scope, ln.branch_id)
    changes = body.model_dump(exclude_unset=True)
    for required in ("name", "kind"):
        if required in changes and changes[required] is None:
            changes.pop(required)
    _validate(db, changes, scope)
    for k, v in changes.items():
        setattr(ln, k, v if not (k == "static_ips" and v is None) else [])
    audit.record(db, request, user, "line.update", "line", ln.id, changes, commit=False)
    db.commit()
    db.refresh(ln)
    return line_out(ln, provider.line_live([ln]).get(ln.id))


@router.delete("/{line_id}", status_code=204)
def delete_line(line_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> Response:
    ln = _visible(db, scope, line_id)
    require_branch(scope, ln.branch_id)
    db.execute(update(Event).where(Event.line_id == ln.id).values(line_id=None))
    audit.record(db, request, user, "line.delete", "line", ln.id, {"name": ln.name}, commit=False)
    db.delete(ln)
    db.commit()
    return Response(status_code=204)
