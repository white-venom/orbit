"""Devices: list, detail, metrics, pending approval, manual add, edit, retire."""

from __future__ import annotations

import ipaddress
import re
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, or_, select

from .. import audit, rdp_clients
from ..db import LIKE_ESCAPE, contains_pattern
from ..deps import DbDep, ProviderDep, ScopeDep, require_permission
from ..device_users import users_info
from ..errors import ApiError, not_found
from ..live import ensure_fresh
from ..models import Branch, Device, Network, Room, User
from ..providers.base import METRIC_UNITS
from ..providers.zabbix import ZabbixError
from ..schemas import (
    ApproveBulkIn,
    ApproveBulkOut,
    ApproveIn,
    DeviceCreateIn,
    DeviceDetail,
    DeviceList,
    DeviceMetric,
    DevicePatchIn,
    DeviceState,
    DeviceSummary,
    DeviceType,
    InternetState,
    MetricsOut,
    OnlineState,
    PendingList,
    Range,
    ServesRuleIn,
    ServesRuleMove,
    ServesRuleOut,
    ServesRuleStay,
    SkippedOut,
)
from ..scope import SERVING_TYPES, Scope, require_branch, require_manage
from ..switches import switch_info
from ..timeutil import utcnow
from ..views import device_detail, device_query, summaries

router = APIRouter(prefix="/devices", tags=["devices"])
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]

NAMING_RULE = re.compile(r"^(?P<branch>[A-Z0-9]+)-(?P<room>[A-Z0-9]+)-")


def _scoped(q, scope: Scope):  # type: ignore[no-untyped-def]
    cond = scope.device_filter()
    return q.where(cond) if cond is not None else q


def _get_visible(db: DbDep, scope: Scope, device_id: int) -> Device:
    d = db.scalars(device_query().where(Device.id == device_id)).unique().one_or_none()
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    return d


def _get_managed(db: DbDep, scope: Scope, device_id: int) -> Device:
    """For writes: 404 outside the scope, 403 for a server seen only because it serves the user's branch."""
    d = _get_visible(db, scope, device_id)
    require_manage(scope, d)
    return d


def _summary(db: DbDep, provider: ProviderDep, d: Device) -> DeviceSummary:
    return summaries(db, provider, [d])[0][2]


def _detail(db: DbDep, provider: ProviderDep, scope: Scope, d: Device) -> DeviceDetail:
    detail = device_detail(db, d, _summary(db, provider, d))
    detail.switch, detail.connected_switch_port = switch_info(db, provider, scope, d)
    detail.users, detail.users_totals = users_info(db, provider, d)
    detail.view_only = scope.view_only(d)
    return detail


def _room_or_404(db: DbDep, room_id: int) -> Room:
    room = db.get(Room, room_id)
    if room is None:
        raise ApiError(404, "room_not_found", "Room not found")
    return room


def _set_serves(db: DbDep, scope: Scope, d: Device, changes: dict[str, Any], dtype: str) -> dict[str, Any]:
    """PATCH serves_branch_id / serves_room_id. Returns audit detail (old values)."""
    if dtype not in SERVING_TYPES:
        raise ApiError(422, "not_a_server", "Only servers and RDP servers can serve a branch")
    old_branch, old_room = d.serves_branch_id, d.serves_room_id
    branch_id = changes.get("serves_branch_id", old_branch)
    # Without serves_room_id, a new branch clears the old default room.
    room_id = changes.get("serves_room_id", old_room if branch_id == old_branch else None)
    if branch_id is None and room_id is not None:
        raise ApiError(422, "validation_error", "serves_room_id: choose the branch first")
    if branch_id is not None:
        branch = db.get(Branch, branch_id)
        if branch is None or not scope.sees_branch(branch_id):
            raise not_found("Branch")
    # Both the branch it served and the branch it will serve must be fully in the user's scope.
    if (branch_id, room_id) != (old_branch, old_room):
        for bid in {old_branch, branch_id} - {None}:
            require_branch(scope, bid)
    if room_id is not None:
        room = _room_or_404(db, room_id)
        if room.branch_id != branch_id:
            raise ApiError(422, "room_not_in_branch", "The default room must be in the branch the server serves")
    d.serves_branch_id, d.serves_room_id = branch_id, room_id
    return {"serves_from": {"branch_id": old_branch, "room_id": old_room}}


@router.get("", response_model=DeviceList)
def list_devices(
    request: Request,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    _: ViewDep,
    branch_id: int | None = None,
    room_id: int | None = None,
    type: DeviceType | None = None,  # noqa: A002 - contract name
    online: OnlineState | None = None,
    internet: InternetState | None = None,
    state: DeviceState = "approved",
    q: str | None = None,
    unassigned: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DeviceList:
    ensure_fresh(request, db)
    query = _scoped(device_query().where(Device.state == state), scope)
    if unassigned:
        query = query.where(Device.room_id.is_(None))
    if room_id is not None:
        query = query.where(Device.room_id == room_id)
    if branch_id is not None:
        query = query.where(Device.room_id.in_(select(Room.id).where(Room.branch_id == branch_id)))
    if type is not None:
        query = query.where(Device.type == type)
    if q:
        like = contains_pattern(q)
        query = query.where(
            or_(
                func.lower(Device.hostname).like(like, escape=LIKE_ESCAPE),
                func.lower(Device.serial).like(like, escape=LIKE_ESCAPE),
                func.lower(Device.device_key).like(like, escape=LIKE_ESCAPE),
                func.lower(func.coalesce(Device.primary_ip, "")).like(like, escape=LIKE_ESCAPE),
            )
        )
    devices = list(db.scalars(query.order_by(Device.hostname)).unique().all())
    rows = summaries(db, provider, devices)
    if online is not None:
        rows = [r for r in rows if r[1].online == online]
    if internet is not None:
        rows = [r for r in rows if r[1].internet == internet]
    return DeviceList(items=[r[2] for r in rows[offset : offset + limit]], total=len(rows), as_of=utcnow())


@router.get("/pending", response_model=PendingList)
def pending_devices(db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep) -> PendingList:
    query = _scoped(device_query().where(Device.state == "pending"), scope)
    devices = list(db.scalars(query.order_by(Device.created_at.desc(), Device.id.desc())).unique().all())
    items = [r[2] for r in summaries(db, provider, devices)]
    return PendingList(items=items, total=len(items))


@router.post("/approve-bulk", response_model=ApproveBulkOut)
def approve_bulk(body: ApproveBulkIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> ApproveBulkOut:
    fallback_room = _room_or_404(db, body.room_id) if body.room_id is not None else None
    rooms_by_code = {
        (b_code.upper(), r_code.upper()): r
        for r, b_code, r_code in db.execute(select(Room, Branch.code, Room.code).join(Branch)).tuples().all()
    }
    now = utcnow()
    approved: list[int] = []
    skipped: list[SkippedOut] = []
    for device_id in dict.fromkeys(body.ids):
        d = db.get(Device, device_id)
        if d is None or not scope.manages_device(d):
            skipped.append(SkippedOut(id=device_id, reason="not_found"))
            continue
        if d.state != "pending":
            skipped.append(SkippedOut(id=device_id, reason="not_pending"))
            continue
        room = None
        if body.use_naming_rule:
            m = NAMING_RULE.match(d.hostname.upper())
            if m:
                room = rooms_by_code.get((m.group("branch"), m.group("room")))
        room = room or fallback_room
        if room is not None and not scope.sees_room(room.id, room.branch_id):
            room = None
        if room is None:
            reason = "naming_rule_no_match" if body.use_naming_rule else "no_room"
            skipped.append(SkippedOut(id=device_id, reason=reason))
            continue
        d.state = "approved"
        d.room_id = room.id
        d.approved_at = now
        approved.append(d.id)
    audit.record(
        db,
        request,
        user,
        "device.approve_bulk",
        "device",
        None,
        {
            "approved_ids": approved,
            "skipped": [s.model_dump() for s in skipped],
            "use_naming_rule": body.use_naming_rule,
            "room_id": body.room_id,
        },
        commit=False,
    )
    db.commit()
    return ApproveBulkOut(approved=len(approved), skipped=skipped)


@router.post("", response_model=DeviceDetail, status_code=201)
def create_device(
    body: DeviceCreateIn, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> DeviceDetail:
    room = _room_or_404(db, body.room_id)
    if not scope.sees_room(room.id, room.branch_id):
        raise ApiError(404, "room_not_found", "Room not found")
    try:
        ip = ipaddress.ip_address(body.ip.strip())
    except ValueError as exc:
        raise ApiError(422, "validation_error", "ip: not a valid IP address") from exc
    serial = (body.serial or "").strip() or f"MANUAL-{uuid.uuid4().hex[:10].upper()}"
    if db.scalar(select(Device.id).where((Device.device_key == serial) | (Device.serial == serial))):
        raise ApiError(409, "serial_exists", "A device with this serial already exists")
    prefix = 32 if ip.version == 4 else 128
    gateway = None
    for net in db.scalars(select(Network)).all():
        try:
            n = ipaddress.ip_network(net.cidr, strict=False)
        except ValueError:
            continue
        if ip in n:
            prefix, gateway = n.prefixlen, net.gateway
            break
    zabbix_host_id = None
    if body.type == "switch":
        # zabbix mode: create (or find) the SNMP host so the ports show up; demo mode returns None.
        try:
            zabbix_host_id = provider.link_switch(
                body.hostname.strip(), str(ip), body.snmp.model_dump() if body.snmp else None
            )
        except ZabbixError as exc:
            raise ApiError(502, "zabbix_error", f"Could not add the switch to Zabbix: {exc}") from exc
        if zabbix_host_id and db.scalar(
            select(Device.id).where(Device.zabbix_host_id == zabbix_host_id, Device.state != "retired")
        ):
            raise ApiError(409, "zabbix_host_linked", "This Zabbix host already belongs to another device")
    now = utcnow()
    d = Device(
        device_key=serial,
        serial=serial,
        hostname=body.hostname.strip(),
        type=body.type,
        state="approved",
        room_id=room.id,
        discovered_by="manual",
        primary_ip=str(ip),
        ips=[{"interface": "manual", "ip": str(ip), "prefix": prefix, "mac": "", "gateway": gateway, "dhcp": False}],
        notes=body.notes,
        approved_at=now,
        zabbix_host_id=zabbix_host_id,
    )
    db.add(d)
    db.flush()
    detail = body.model_dump(exclude={"snmp"})
    if body.snmp is not None:  # never log SNMP secrets
        detail["snmp"] = body.snmp.model_dump(include={"version", "port", "vendor_template", "security_name"})
    if zabbix_host_id:
        detail["zabbix_host_id"] = zabbix_host_id
    audit.record(db, request, user, "device.create", "device", d.id, detail, commit=False)
    db.commit()
    d = _get_visible(db, scope, d.id)
    return _detail(db, provider, scope, d)


@router.get("/{device_id}", response_model=DeviceDetail)
def get_device(
    device_id: int, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep
) -> DeviceDetail:
    ensure_fresh(request, db)
    d = _get_visible(db, scope, device_id)
    return _detail(db, provider, scope, d)


@router.get("/{device_id}/metrics", response_model=MetricsOut)
def device_metrics(
    device_id: int,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    _: ViewDep,
    metric: DeviceMetric = "cpu",
    range: Range = "1h",  # noqa: A002 - contract name
) -> MetricsOut:
    d = _get_visible(db, scope, device_id)
    points = provider.device_metrics(d, metric, range)
    return MetricsOut(metric=metric, unit=METRIC_UNITS[metric], points=points)


@router.post("/{device_id}/approve", response_model=DeviceSummary)
def approve_device(
    device_id: int,
    body: ApproveIn,
    request: Request,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    user: ManageDep,
) -> DeviceSummary:
    d = _get_managed(db, scope, device_id)
    if d.state != "pending":
        raise ApiError(409, "not_pending", "This device is not waiting for approval")
    room = _room_or_404(db, body.room_id)
    if not scope.sees_room(room.id, room.branch_id):
        raise ApiError(404, "room_not_found", "Room not found")
    d.state = "approved"
    d.room_id = room.id
    d.approved_at = utcnow()
    if body.type is not None:
        d.type = body.type
    audit.record(db, request, user, "device.approve", "device", d.id, body.model_dump(), commit=False)
    db.commit()
    db.expire_all()
    d = _get_visible(db, scope, d.id)
    return _summary(db, provider, d)


@router.patch("/{device_id}", response_model=DeviceDetail)
def update_device(
    device_id: int,
    body: DevicePatchIn,
    request: Request,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    user: ManageDep,
) -> DeviceDetail:
    d = _get_managed(db, scope, device_id)
    changes = body.model_dump(exclude_unset=True)
    detail = dict(changes)
    if "serves_branch_id" in changes or "serves_room_id" in changes:
        detail.update(_set_serves(db, scope, d, changes, changes.get("type") or d.type))
    if changes.get("room_id") is not None:
        room = _room_or_404(db, changes["room_id"])
        if not scope.sees_room(room.id, room.branch_id):
            raise ApiError(404, "room_not_found", "Room not found")
        d.room_id = room.id
    if changes.get("hostname"):
        d.hostname = changes["hostname"].strip()
    if changes.get("type"):
        d.type = changes["type"]
        if d.type not in SERVING_TYPES and d.serves_branch_id is not None:
            detail["serves_cleared"] = {"branch_id": d.serves_branch_id, "room_id": d.serves_room_id}
            d.serves_branch_id = d.serves_room_id = None
    if "notes" in changes:
        d.notes = changes["notes"]
    audit.record(db, request, user, "device.update", "device", d.id, detail, commit=False)
    db.commit()
    db.expire_all()
    d = _get_visible(db, scope, d.id)
    return _detail(db, provider, scope, d)


def _room_text(room: Room) -> str:
    return f"{room.branch.name} → {room.name}"


@router.post("/{device_id}/serves-rule", response_model=ServesRuleOut)
def apply_serves_rule(
    device_id: int, body: ServesRuleIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep
) -> ServesRuleOut:
    """Re-apply the placement rules to this server's RDP clients that have no room yet (dry run first)."""
    server = _get_managed(db, scope, device_id)
    if server.type not in SERVING_TYPES or server.serves_branch_id is None:
        raise ApiError(409, "not_serving", "This server does not serve a branch")
    require_branch(scope, server.serves_branch_id)
    now = utcnow()
    rooms = rdp_clients.rooms_by_code(db)
    moves: list[ServesRuleMove] = []
    stay: list[ServesRuleStay] = []
    plans: list[tuple[Device, rdp_clients.Placement]] = []
    for c in rdp_clients.serves_rule_candidates(db, server, now):
        p = rdp_clients.decide_placement(db, c.hostname, c.id, now, rooms)
        if p.room is not None and not scope.sees_room(p.room.id, p.room.branch_id):
            reason = f"The rule picks {_room_text(p.room)}, which is outside your access"
            stay.append(ServesRuleStay(id=c.id, hostname=c.hostname, reason=reason, multi_branch=p.multi_branch))
            continue
        plans.append((c, p))
        if p.room is not None:
            moves.append(
                ServesRuleMove(
                    id=c.id,
                    hostname=c.hostname,
                    from_label="Pending" if c.state == "pending" else None,
                    to_room_id=p.room.id,
                    to_label=_room_text(p.room),
                    rule=p.rule,  # type: ignore[arg-type]
                    multi_branch=p.multi_branch,
                )
            )
        else:
            reason = p.note or rdp_clients.PENDING_NOTE
            stay.append(ServesRuleStay(id=c.id, hostname=c.hostname, reason=reason, multi_branch=p.multi_branch))
    if body.dry_run:
        return ServesRuleOut(moves=moves, stay_pending=stay, applied=False)
    for c, p in plans:
        rdp_clients.place_client(c, p, now)
    audit.record(
        db,
        request,
        user,
        "device.serves_rule",
        "device",
        server.id,
        {
            "server": server.hostname,
            "serves_branch_id": server.serves_branch_id,
            "moves": [{"id": m.id, "hostname": m.hostname, "to_room_id": m.to_room_id, "rule": m.rule} for m in moves],
            "stay_pending": len(stay),
        },
        commit=False,
    )
    db.commit()
    return ServesRuleOut(moves=moves, stay_pending=stay, applied=True)


@router.delete("/{device_id}", status_code=204)
def retire_device(device_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> Response:
    d = _get_managed(db, scope, device_id)
    if d.state != "retired":
        d.state = "retired"
        d.retired_at = utcnow()
        audit.record(db, request, user, "device.retire", "device", d.id, {"hostname": d.hostname}, commit=False)
        db.commit()
    return Response(status_code=204)
