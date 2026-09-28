"""Lines: trading lines (kind "exchange": leased circuits to a trading member / exchange network) and
internet lines (leased + broadband)."""

from __future__ import annotations

import ipaddress
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import audit
from .. import exchange_lines as exl
from .. import market_hours as mhours
from ..deps import DbDep, ProviderDep, ScopeDep, require_permission
from ..errors import ApiError, not_found
from ..models import Branch, Device, Event, Firewall, Line, User
from ..providers.base import METRIC_UNITS, Provider
from ..providers.zabbix import ZabbixError
from ..schemas import LineIn, LineList, LineMetric, LineOut, LinePatch, MetricsOut, Range
from ..scope import Scope, require_branch
from ..timeutil import utcnow
from ..views import line_out, line_pairs

log = logging.getLogger("orbit.lines")

router = APIRouter(prefix="/lines", tags=["lines"])
ViewDep = Annotated[User, Depends(require_permission("lines.view"))]
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]

KIND_ORDER = {"exchange": 0, "internet": 1, "leased": 1, "broadband": 2}
EXCHANGE_FIELDS = (
    "exchange",
    "member",
    "segments",
    "probe_ips",
    "latency_threshold_ms",
    "market_hours",
    "pair_group",
    "pair_role",
    "check_method",
    "check_device_id",
)
LIST_FIELDS = ("segments", "probe_ips")
# Devices that can run the line-check collector (they have the Orbit agent).
CHECKER_TYPES = ("pc", "shared_pc", "server", "rdp_server", "rdp_client")


def _visible(db: Session, scope: Scope, line_id: int) -> Line:
    ln = db.get(Line, line_id)
    if ln is None or not scope.sees_branch(ln.branch_id):
        raise not_found("Line")
    return ln


def _invalid(message: str) -> ApiError:
    return ApiError(422, "validation_error", message)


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
                raise _invalid(f"{field_name}: not a valid IP address") from exc
    for ip in data.get("static_ips") or []:
        try:
            ipaddress.ip_address(ip)
        except ValueError as exc:
            raise _invalid(f"static_ips: {ip} is not a valid IP address") from exc


def _probe_ips(values: list[str]) -> list[str]:
    """IPv4 addresses only (the trading gateways / exchange-side routers), duplicates dropped, order kept."""
    out: list[str] = []
    for raw in values:
        text = str(raw).strip()
        try:
            ip = ipaddress.IPv4Address(text)
        except ValueError as exc:
            raise _invalid(f"probe_ips: {text} is not a valid IPv4 address") from exc
        if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local:
            raise _invalid(f"probe_ips: {text} can't be pinged as a trading gateway")
        if str(ip) not in out:
            out.append(str(ip))
    if len(out) > exl.MAX_PROBE_IPS:
        raise _invalid(f"probe_ips: at most {exl.MAX_PROBE_IPS} addresses per line")
    return out


def _normalize(db: Session, data: dict[str, Any], kind: str, current: Line | None, scope: Scope) -> None:
    """Trading-line fields in `data` checked and cleaned for a line of this kind (mutates `data`).
    Other kinds never keep them. The checker device must be one the user manages: Orbit changes its
    monitoring (template + ping targets) in Zabbix."""
    if kind != exl.KIND:
        for f in EXCHANGE_FIELDS:
            if f in data:
                data[f] = [] if f in LIST_FIELDS else None
        return
    segs = data["segments"] if "segments" in data else (exl.segments(current) if current is not None else [])
    segs = [s for s in exl.SEGMENTS if s in (segs or [])]
    if not segs:
        raise _invalid("segments: choose at least one exchange segment the line carries (NSE, BSE, MCX or NCDEX)")
    if "segments" in data or current is None or not current.segments:
        data["segments"] = segs
        data["exchange"] = segs[0]  # legacy single-exchange column
    if "probe_ips" in data:
        data["probe_ips"] = _probe_ips(data["probe_ips"] or [])
    if data.get("market_hours") is not None:
        try:
            mh = mhours.validate(data["market_hours"])
        except ValueError as exc:
            raise _invalid(str(exc)) from exc
        # The segments' own default is stored as "not set", so it follows the default.
        data["market_hours"] = None if mh == mhours.default_for(segs) else mh.as_dict()
    for f in ("pair_group", "member"):
        if f in data:
            data[f] = (data[f] or "").strip() or None
    if current is None and not data.get("check_method"):
        data["check_method"] = "agent"
    method = data.get("check_method") or (exl.check_method(current) if current is not None else "agent")
    if method == "server":
        data["check_device_id"] = None
    elif data.get("check_device_id") is not None:
        dev = db.get(Device, data["check_device_id"])
        unchanged = current is not None and current.check_device_id == data["check_device_id"]
        if dev is None or dev.state == "retired" or not (unchanged or scope.manages_device(dev)):
            raise not_found("Device")
        if dev.type not in CHECKER_TYPES or dev.discovered_by != "agent":
            raise _invalid("check_device_id: choose a PC or server that runs the Orbit agent")


def _sync_checks(db: Session, provider: Provider, ln: Line | None, old_devices: set[int], had_host: bool) -> None:
    """zabbix mode: make the monitoring match the line (demo mode: nothing happens).
    - server method: host "orbit-line-<id>" with ping checks of the probe IPs;
    - agent method: the checker device's Zabbix host gets the "Orbit Line Checker" template and its
      {$ORBIT.LINE.TARGETS} macro = every probe IP it must ping (so a changed IP needs no reinstall);
    - a device that no longer checks a line gets its new, shorter target list."""
    db.flush()
    devices = set(old_devices)
    try:
        if ln is not None and exl.is_exchange(ln) and exl.check_method(ln) == "server" and ln.probe_ips:
            host_id = provider.link_line(ln)
            if host_id:
                ln.zabbix_host_id = host_id
        elif ln is not None and had_host and ln.zabbix_host_id:
            provider.unlink_line(ln)
            ln.zabbix_host_id = None
        if ln is not None and exl.is_exchange(ln) and exl.check_method(ln) == "agent" and ln.check_device_id:
            devices.add(ln.check_device_id)
        if devices:
            all_lines = list(db.scalars(select(Line)).all())
            for dev_id in sorted(devices):
                dev = db.get(Device, dev_id)
                if dev is not None:
                    provider.set_line_checker(dev, exl.checker_targets(all_lines, dev_id))
    except ZabbixError as exc:
        raise ApiError(502, "zabbix_error", f"Could not set up the line's ping checks in Zabbix: {exc}") from exc


def _checker_of(ln: Line) -> set[int]:
    return (
        {ln.check_device_id}
        if exl.is_exchange(ln) and exl.check_method(ln) == "agent" and ln.check_device_id
        else set()
    )


@router.get("", response_model=LineList)
def list_lines(db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep) -> LineList:
    lines = sorted(
        (ln for ln in db.scalars(select(Line)).all() if scope.sees_branch(ln.branch_id)),
        key=lambda ln: (KIND_ORDER.get(ln.kind, 3), ln.id),
    )
    live = provider.line_live(lines)
    now = utcnow()
    return LineList(
        items=[line_out(ln, live.get(ln.id), now) for ln in lines], pairs=line_pairs(lines, live, now), as_of=now
    )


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
    _normalize(db, data, data["kind"], None, scope)
    ln = Line(**data)
    db.add(ln)
    _sync_checks(db, provider, ln, set(), had_host=False)
    audit.record(db, request, user, "line.create", "line", ln.id, data, commit=False)
    db.commit()
    db.refresh(ln)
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
    was_exchange = ln.kind == exl.KIND
    old_devices = _checker_of(ln)
    had_host = was_exchange and exl.check_method(ln) == "server" and bool(ln.zabbix_host_id)
    kind = changes.get("kind", "internet" if ln.kind == "leased" else ln.kind)
    if kind != exl.KIND and was_exchange:
        # No longer a trading line: its trading settings go away.
        changes.update({f: ([] if f in LIST_FIELDS else None) for f in EXCHANGE_FIELDS})
    _normalize(db, changes, kind, ln if was_exchange else None, scope)
    for k, v in changes.items():
        setattr(ln, k, v if not (k in ("static_ips", *LIST_FIELDS) and v is None) else [])
    _sync_checks(db, provider, ln, old_devices, had_host)
    audit.record(db, request, user, "line.update", "line", ln.id, changes, commit=False)
    db.commit()
    db.refresh(ln)
    return line_out(ln, provider.line_live([ln]).get(ln.id))


@router.delete("/{line_id}", status_code=204)
def delete_line(
    line_id: int, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> Response:
    ln = _visible(db, scope, line_id)
    require_branch(scope, ln.branch_id)
    old_devices = _checker_of(ln)
    if ln.kind == exl.KIND and ln.zabbix_host_id:
        try:
            provider.unlink_line(ln)
        except ZabbixError as exc:  # the line is removed from Orbit anyway; the host can be deleted by hand
            log.warning("could not remove the Zabbix host of line %s: %s", ln.id, exc)
    db.execute(update(Event).where(Event.line_id == ln.id).values(line_id=None))
    audit.record(db, request, user, "line.delete", "line", ln.id, {"name": ln.name}, commit=False)
    db.delete(ln)
    try:
        _sync_checks(db, provider, None, old_devices, had_host=False)
    except ApiError as exc:  # the checker keeps pinging the old IPs until the next line save
        log.warning("could not update the line checker targets: %s", exc)
    db.commit()
    return Response(status_code=204)
