"""Devices: list, detail, metrics, pending approval, manual add, edit, retire."""

from __future__ import annotations

import ipaddress
import re
import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from .. import access_history, audit, device_identity, rdp_clients, risk, wake
from .. import agent_updates as au
from .. import device_categories as dc
from .. import setup as orbit_setup
from ..antivirus_guides import list_brief as av_list_brief
from ..data_usage import DATA_SORTS, DeviceSort
from ..data_usage import sort_value as data_sort_value
from ..db import LIKE_ESCAPE, contains_pattern
from ..deps import DbDep, ProviderDep, ScopeDep, SuperAdminStepUpDep, check_step_up, require_permission
from ..device_purge import purge_device
from ..device_users import users_info
from ..errors import ApiError, forbidden, not_found
from ..live import ensure_fresh
from ..models import Branch, Device, DeviceCategory, Enrollment, Event, Network, Room, User
from ..net_purpose import IpNet, effective_internet, in_network
from ..permissions import has_permission
from ..providers.base import METRIC_UNITS
from ..providers.zabbix import ZabbixError
from ..remote_link import link_states
from ..risk import AntivirusState
from ..schemas import (
    AccessHistoryList,
    AccessHistoryOut,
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
    IdentityResolveIn,
    IgnoredDeviceOut,
    IgnoredList,
    InternetState,
    MetricsOut,
    OnlineState,
    PendingList,
    PendingRequestIn,
    PendingRequestOut,
    Range,
    ReplacedByOut,
    ServesRuleIn,
    ServesRuleMove,
    ServesRuleOut,
    ServesRuleStay,
    SkippedOut,
)
from ..scope import SERVING_TYPES, Scope, require_branch, require_manage
from ..switches import switch_info
from ..timeutil import as_utc, iso, parse_ts, utcnow
from ..views import (
    activation_detail,
    device_detail,
    device_list_query,
    device_query,
    reports_windows_state,
    summaries,
)
from .fleet_security import NotReported, security_devices_filter
from .fleet_security import not_reported as security_not_reported

router = APIRouter(prefix="/devices", tags=["devices"])
InternetFilter = InternetState | Literal["lan_only_expected"]
ActivationFilter = Literal["licensed", "not_licensed", "unknown"]
RemoteFilter = Literal["broken"]
ViewDep = Annotated[User, Depends(require_permission("devices.view"))]
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]

NAMING_RULE = re.compile(r"^(?P<branch>[A-Z0-9]+)-(?P<room>[A-Z0-9]+)-")
HISTORY_LIMIT = 500  # access history rows per answer (newest first); `total` counts them all
GUARD_NEEDS_POWER = (
    "This device is protected during market hours. Moving it out of a protected category needs the Power control right."
)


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


def _activation_group(d: Device) -> str:
    """licensed / not_licensed / unknown for the list filter (unknown = not reported yet, or the check failed)."""
    wa = activation_detail(d)
    return risk.activation_group(wa.status if wa else None)


def _detail(db: DbDep, provider: ProviderDep, scope: Scope, d: Device) -> DeviceDetail:
    detail = device_detail(db, d, _summary(db, provider, d))
    detail.switch, detail.connected_switch_port = switch_info(db, provider, scope, d)
    detail.users, detail.users_totals = users_info(db, provider, d)
    detail.view_only = scope.view_only(d)
    detail.identity_claims = device_identity.open_claims(db, d)
    detail.wake = wake.readiness(d, wake.PeerIndex(db)) if wake.applies(d) else None
    if d.state == "retired":
        detail.retired_at = d.retired_at
        new = rdp_clients.replaced_by(db, [d.id]).get(d.id)
        if new is not None and scope.sees_device(new):
            detail.replaced_by = ReplacedByOut(id=new.id, hostname=new.hostname, discovered_by=new.discovered_by)  # type: ignore[arg-type]
    return detail


def _room_or_404(db: DbDep, room_id: int) -> Room:
    room = db.get(Room, room_id)
    if room is None:
        raise ApiError(404, "room_not_found", "Room not found")
    return room


def _category(db: DbDep, category_id: int | None) -> DeviceCategory | None:
    """The category for an id (None for None); 422 invalid_category when it doesn't exist."""
    try:
        return dc.find(db, category_id)
    except dc.CategoryError as exc:
        raise ApiError(exc.status, exc.code, exc.detail) from exc


def _categories_by_id(db: DbDep, ids: Iterable[int | None]) -> dict[int, DeviceCategory]:
    """Every category asked for, checked before anything changes (422 invalid_category for one that doesn't exist)."""
    out: dict[int, DeviceCategory] = {}
    for cid in {i for i in ids if i}:
        cat = _category(db, cid)
        if cat is not None:
            out[cid] = cat
    return out


def _who(user: User) -> str:
    return (user.full_name or "").strip() or user.username


def _history(db: DbDep, request: Request, user: User, event: str, d: Device, note: str | None = None) -> None:
    """One row of the device's access history (app/access_history.py) for an admin's action; the caller commits."""
    access_history.record(
        db, event, device=d, actor=user.username, source_ip=audit.client_ip(request) or None, note=note
    )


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


def _network_param(value: str | None) -> IpNet | None:
    """`network=192.168.72.0/24` (a host address is widened to its network); 422 when it isn't a network."""
    if value is None or not value.strip():
        return None
    try:
        return ipaddress.ip_network(value.strip(), strict=False)
    except ValueError as exc:
        raise ApiError(422, "validation_error", "network: not a valid network, e.g. 192.168.72.0/24") from exc


@router.get("", response_model=DeviceList)
def list_devices(
    request: Request,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    _: ViewDep,
    branch_id: int | None = None,
    # The Orbit agent version ("0.3.2"), or "none" = devices without one (T1b; the Devices list's filter).
    agent_version: Annotated[str | None, Query(max_length=32, pattern=r"^(none|\d{1,4}\.\d{1,4}\.\d{1,6})$")] = None,
    room_id: int | None = None,
    type: DeviceType | None = None,  # noqa: A002 - contract name
    online: OnlineState | None = None,
    internet: InternetFilter | None = None,
    state: DeviceState = "approved",
    q: str | None = None,
    unassigned: bool = False,
    not_reported: NotReported | None = None,
    activation: ActivationFilter | None = None,
    antivirus: AntivirusState | None = None,
    # may_block = another antivirus than Windows Defender is on (request 139/161); no database query per row.
    av_risk: Literal["may_block"] | None = None,
    network: str | None = None,
    sort: DeviceSort | None = None,
    category_id: Annotated[int | None, Query(ge=0)] = None,  # 0 = devices without a category
    wake_state: Annotated[wake.WakeState | None, Query(alias="wake")] = None,  # can Orbit wake it (app/wake.py)
    remote: RemoteFilter | None = None,  # broken = remote control should work but doesn't (app/remote_link.py)
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DeviceList:
    ensure_fresh(request, db)
    net = _network_param(network)
    query = _scoped(device_list_query().where(Device.state == state), scope)
    if not_reported is not None:
        # The devices behind the Security page's "not reported" numbers (same device set and rule).
        query = query.where(*security_devices_filter())
    if unassigned:
        query = query.where(Device.room_id.is_(None))
    if room_id is not None:
        query = query.where(Device.room_id == room_id)
    if branch_id is not None:
        query = query.where(Device.room_id.in_(select(Room.id).where(Room.branch_id == branch_id)))
    if type is not None:
        query = query.where(Device.type == type)
    if category_id is not None:
        query = query.where(Device.category_id.is_(None) if category_id == 0 else Device.category_id == category_id)
    matched_ids: set[int] | None = None
    if q:
        like = contains_pattern(q)
        found = query.where(
            or_(
                func.lower(Device.hostname).like(like, escape=LIKE_ESCAPE),
                func.lower(Device.serial).like(like, escape=LIKE_ESCAPE),
                func.lower(Device.device_key).like(like, escape=LIKE_ESCAPE),
                func.lower(func.coalesce(Device.primary_ip, "")).like(like, escape=LIKE_ESCAPE),
                # Phase 2b details: the friendly name, the PC's user, department and asset tag.
                *(
                    func.lower(func.coalesce(col, "")).like(like, escape=LIKE_ESCAPE)
                    for col in (Device.alias, Device.assigned_user, Device.department, Device.asset_tag)
                ),
            )
        )
        # Request 103: a PC is also found by the Windows user signed in now (the user name shown next to it, which
        # is live data, not a column). So the stored columns decide here, the user name is matched on the rows below.
        matched_ids = {d.id for d in db.scalars(found).unique().all()}
    devices = list(db.scalars(query.order_by(Device.hostname)).unique().all())
    if not_reported is not None:
        devices = [d for d in devices if security_not_reported(d, not_reported)]
    # Only Windows devices with the Orbit agent report these (switches, printers, agentless PCs never match).
    if antivirus is not None:
        devices = [d for d in devices if reports_windows_state(d) and risk.antivirus_state(d.security) == antivirus]
    if av_risk is not None:
        devices = [d for d in devices if reports_windows_state(d) and av_list_brief(d)[1] == av_risk]
    if activation is not None:
        devices = [d for d in devices if reports_windows_state(d) and _activation_group(d) == activation]
    if net is not None:
        # Any of the device's addresses, not only the primary IP: the Networks page counts devices the same way.
        devices = [d for d in devices if in_network(d, net)]
    if wake_state is not None:
        # Only PCs and servers with the agent have a wake state (switches, printers and agentless PCs never match).
        peers = wake.PeerIndex(db)
        devices = [d for d in devices if (r := wake.readiness(d, peers)) is not None and r.state == wake_state]
    if remote == "broken":
        links = link_states(db, devices)
        devices = [d for d in devices if links[d.id].broken]
    rows = summaries(db, provider, devices)
    if matched_ids is not None and q:
        needle = q.strip().lower()
        rows = [r for r in rows if r[0].id in matched_ids or (needle and needle in (r[2].user_name or "").lower())]
    if online is not None:
        rows = [r for r in rows if r[1].online == online]
    if internet is not None:
        # lan_only = LAN only where internet is expected; lan_only_expected = on trading-only devices.
        rows = [r for r in rows if effective_internet(r[1].internet, r[2].internet_expected) == internet]
    if agent_version is not None:
        want = None if agent_version == "none" else agent_version
        rows = [r for r in rows if r[2].agent_version == want]
    if sort in DATA_SORTS:
        # Most data first (download + upload); devices without data last; hostname order within a tie.
        rows.sort(key=lambda r: -data_sort_value(r[2], sort))
    return DeviceList(items=[r[2] for r in rows[offset : offset + limit]], total=len(rows), as_of=utcnow())


def agent_versions(db: DbDep, devices: list[Device]) -> dict[int, str]:
    """Device id → its Orbit agent version now (the one rule of agent_updates.agent_version_of), for agent devices."""
    agents = [d for d in devices if d.discovered_by == "agent"]
    reported = au.reported_versions(db, [d.id for d in agents])
    out: dict[int, str] = {}
    for d in agents:
        v = au.agent_version_of(d, reported.get(d.id))
        if v:
            out[d.id] = v
    return out


def _requested_at(db: DbDep, devices: list[Device]) -> dict[int, datetime]:
    """When each pending device asked to join: its newest Orbit Setup enrollment (or "Change details" on the PC),
    matched by device or device_key. Devices without one are left out (the caller uses when Orbit first saw them)."""
    ids = {d.id for d in devices}
    by_key = {d.device_key: d.id for d in devices if d.device_key}
    if not ids:
        return {}
    rows = db.execute(
        select(Enrollment.device_id, Enrollment.device_key, Enrollment.updated_at).where(
            or_(Enrollment.device_id.in_(ids), Enrollment.device_key.in_(list(by_key)))
        )
    ).all()
    out: dict[int, datetime] = {}
    for device_id, key, at in rows:
        did = device_id if device_id in ids else by_key.get(key)
        if did is not None and at is not None and (did not in out or at > out[did]):
            out[did] = at
    # A retired PC that reports again comes back to Pending with a "new_device" event: that is its new request
    # (otherwise it would show the day Orbit first saw it, months ago).
    back = db.execute(
        select(Event.device_id, func.max(Event.at))
        .where(Event.kind == "new_device", Event.device_id.in_(ids))
        .group_by(Event.device_id)
    ).all()
    for did, at in back:
        if did is not None and at is not None and (did not in out or at > out[did]):
            out[did] = at
    return out


@router.get("/pending", response_model=PendingList)
def pending_devices(db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep) -> PendingList:
    query = _scoped(device_list_query().where(Device.state == "pending"), scope)
    devices = list(db.scalars(query.order_by(Device.created_at.desc(), Device.id.desc())).unique().all())
    items = _pending_items(db, provider, devices)
    return PendingList(items=items, total=len(items))


def _pending_items(db: DbDep, provider: ProviderDep, devices: list[Device]) -> list[DeviceSummary]:
    """Pending rows: the summary plus when the PC asked, the newest request's code name and versions (T1a), and what
    the PC sent in Orbit Setup or "Change details" (T6)."""
    asked = _requested_at(db, devices)
    requests = access_history.latest_requests(db, devices)  # the install code and versions of the newest request
    versions = agent_versions(db, devices)
    sent = orbit_setup.pending_requests(db, devices)
    items = []
    for d, _live, s in summaries(db, provider, devices):
        s.requested_at = asked.get(d.id) or d.created_at
        req = requests.get(d.id)
        if req is not None:
            s.request_code = req.install_code_label
            s.request_setup_version = req.setup_version
        s.request_agent_version = (req.agent_version if req is not None else None) or versions.get(d.id)
        if d.id in sent:
            s.setup_request = PendingRequestOut(**sent[d.id])
        items.append(s)
    return items


@router.patch("/{device_id}/request", response_model=DeviceSummary)
def update_pending_request(
    device_id: int,
    body: PendingRequestIn,
    request: Request,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    user: ManageDep,
) -> DeviceSummary:
    """T6: IT changes what a waiting PC sent (name, user, department, asset tag, notes, category, the room it asked
    for) before approving it. The same right as approving (devices.manage on a device the user manages); the device
    and its enrollment get the values (app/setup.py admin_update_request); audited as device.request_update."""
    d = _get_managed(db, scope, device_id)
    if d.state != "pending":
        raise ApiError(409, "not_pending", "This device is not waiting for approval")
    sent = body.model_dump(exclude_unset=True)
    details: dict[str, str | None] = {}
    for field in orbit_setup.DETAIL_FIELDS:
        if field in sent:
            try:
                details[field] = orbit_setup.clean_text(sent[field], field, multiline=field == "notes")
            except orbit_setup.SetupError as exc:
                raise ApiError(exc.status, exc.code, exc.detail) from exc
    room: Room | None = None
    if sent.get("room_id") is not None:
        if d.discovered_by != "agent":
            raise ApiError(422, "validation_error", "room_id: only a PC with the Orbit agent asks for a room")
        room = _room_or_404(db, sent["room_id"])
        if not scope.sees_room(room.id, room.branch_id):
            raise ApiError(404, "room_not_found", "Room not found")
    category_set = "category_id" in sent
    category = _category(db, sent.get("category_id")) if category_set else None
    changes = orbit_setup.admin_update_request(
        db, d, details, room, _who(user), category=category, category_set=category_set
    )
    if changes:
        audit.record(
            db,
            request,
            user,
            "device.request_update",
            "device",
            d.id,
            {"hostname": d.hostname, "changes": changes},
            commit=False,
        )
    db.commit()
    db.expire_all()
    d = _get_visible(db, scope, d.id)
    return _pending_items(db, provider, [d])[0]


def _discovery(d: Device) -> dict[str, Any]:
    hw = d.hardware if isinstance(d.hardware, dict) else {}
    info = hw.get("discovery")
    return dict(info) if isinstance(info, dict) else {}


def _set_discovery(d: Device, info: dict[str, Any]) -> None:
    hw = dict(d.hardware) if isinstance(d.hardware, dict) else {}
    hw["discovery"] = info
    d.hardware = hw  # a new object, so SQLAlchemy sees the change


def _is_ignored(d: Device) -> bool:
    return d.discovered_by == "scan" and d.state == "retired" and bool(_discovery(d).get("ignored"))


@router.get("/ignored", response_model=IgnoredList)
def ignored_devices(db: DbDep, scope: ScopeDep, _: ViewDep) -> IgnoredList:
    """Scan-found devices an admin ignored on the Pending page (newest first)."""
    query = _scoped(device_query().where(Device.state == "retired", Device.discovered_by == "scan"), scope)
    rows = [d for d in db.scalars(query).unique().all() if _is_ignored(d)]
    items = [
        IgnoredDeviceOut(
            id=d.id,
            hostname=d.hostname,
            primary_ip=d.primary_ip,
            guessed_kind=str(_discovery(d).get("kind") or "") or None,
            ignored_at=parse_ts(_discovery(d).get("ignored_at")) or d.retired_at,
            ignored_by=_discovery(d).get("ignored_by") or None,
            last_seen_at=d.last_seen_at,
        )
        for d in rows
    ]
    items.sort(key=lambda x: (x.ignored_at is None, -(x.ignored_at.timestamp() if x.ignored_at else 0), x.id))
    return IgnoredList(items=items, total=len(items))


@router.post("/{device_id}/ignore", response_model=IgnoredDeviceOut)
def ignore_device(device_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> IgnoredDeviceOut:
    """Hide a scan-found unknown device from Pending. The network scan keeps it hidden (see discovery.py)."""
    d = _get_managed(db, scope, device_id)
    if d.discovered_by != "scan":
        raise ApiError(409, "not_unknown", "Only devices found by the network scan can be ignored")
    if d.state != "pending":
        raise ApiError(409, "not_pending", "This device is not waiting for approval")
    now = utcnow()
    info = _discovery(d)
    info.pop("auto_retired", None)
    info.update({"ignored": True, "ignored_at": iso(now), "ignored_by": user.username})
    _set_discovery(d, info)
    d.state = "retired"
    d.retired_at = now
    _history(db, request, user, "rejected", d, note="Ignored (found by the network scan)")
    audit.record(
        db, request, user, "device.ignore", "device", d.id, {"hostname": d.hostname, "ip": d.primary_ip}, commit=False
    )
    db.commit()
    return IgnoredDeviceOut(
        id=d.id,
        hostname=d.hostname,
        primary_ip=d.primary_ip,
        guessed_kind=str(info.get("kind") or "") or None,
        ignored_at=now,
        ignored_by=user.username,
        last_seen_at=d.last_seen_at,
    )


@router.post("/{device_id}/restore", response_model=DeviceSummary)
def restore_device(
    device_id: int, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> DeviceSummary:
    """Bring an ignored device back to Pending."""
    d = _get_managed(db, scope, device_id)
    if not _is_ignored(d):
        raise ApiError(409, "not_ignored", "This device is not on the ignored list")
    info = _discovery(d)
    for k in ("ignored", "ignored_at", "ignored_by"):
        info.pop(k, None)
    _set_discovery(d, info)
    d.state = "pending"
    d.retired_at = None
    _history(db, request, user, "restored", d, note="Back on Pending")
    audit.record(
        db, request, user, "device.restore", "device", d.id, {"hostname": d.hostname, "ip": d.primary_ip}, commit=False
    )
    db.commit()
    db.expire_all()
    return _summary(db, provider, _get_visible(db, scope, d.id))


@router.post("/approve-bulk", response_model=ApproveBulkOut)
def approve_bulk(body: ApproveBulkIn, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> ApproveBulkOut:
    fallback_room = _room_or_404(db, body.room_id) if body.room_id is not None else None
    categories = _categories_by_id(db, (body.categories or {}).values())
    rooms_by_code = {
        (b_code.upper(), r_code.upper()): r
        for r, b_code, r_code in db.execute(select(Room, Branch.code, Room.code).join(Branch)).tuples().all()
    }
    now = utcnow()
    approved: list[int] = []
    skipped: list[SkippedOut] = []
    category_changes: dict[int, dict[str, Any] | None] = {}
    for device_id in dict.fromkeys(body.ids):
        d = db.get(Device, device_id)
        if d is None or not scope.manages_device(d):
            skipped.append(SkippedOut(id=device_id, reason="not_found"))
            continue
        if d.state != "pending":
            skipped.append(SkippedOut(id=device_id, reason="not_pending"))
            continue
        if device_identity.same_pc_as(db, d) is not None:
            skipped.append(SkippedOut(id=device_id, reason="same_pc"))  # request 169: never the same PC twice
            continue
        room = None
        if body.use_naming_rule:
            m = NAMING_RULE.match(d.hostname.upper())
            if m:
                room = rooms_by_code.get((m.group("branch"), m.group("room")))
        if room is None and body.use_requested_room:
            # The room the PC asked for in Orbit Setup (only one this user may place devices in).
            asked = orbit_setup.requested_room(db, d)
            if asked is not None and scope.sees_room(asked.id, asked.branch_id):
                room = asked
        room = room or fallback_room
        if room is not None and not scope.sees_room(room.id, room.branch_id):
            room = None
        if room is None:
            reason = "naming_rule_no_match" if body.use_naming_rule else "no_room"
            skipped.append(SkippedOut(id=device_id, reason=reason))
            continue
        orbit_setup.apply_pending(db, d)  # Orbit Setup's details and consent, if the sync hasn't copied them yet
        if body.categories and device_id in body.categories:
            # Still pending: the admin's choice wins over Orbit Setup's (no market-hours warning before approval).
            cid = body.categories[device_id]
            category_changes[d.id] = dc.set_category(db, d, categories.get(cid) if cid else None, _who(user))
        d.state = "approved"
        d.room_id = room.id
        d.approved_at = now
        rdp_clients.drop_pending_note(d)
        if body.types and device_id in body.types:
            d.type = body.types[device_id]
        _history(db, request, user, "approved", d, note=_room_text(room))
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
            **({"use_requested_room": True} if body.use_requested_room else {}),
            "room_id": body.room_id,
            **({"types": {str(k): v for k, v in body.types.items() if k in approved}} if body.types else {}),
            **(
                {"categories": {str(k): v for k, v in category_changes.items() if v is not None and k in approved}}
                if any(v is not None for v in category_changes.values())
                else {}
            ),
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
    _history(db, request, user, "added", d, note=_room_text(room))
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


@router.get("/{device_id}/access-history", response_model=AccessHistoryList)
def device_access_history(device_id: int, db: DbDep, scope: ScopeDep, user: ViewDep) -> AccessHistoryList:
    """The device's lifetime access history, newest first, at most HISTORY_LIMIT rows (`total` counts them all).
    Whoever can see the device sees it, with who did what; the addresses only users who may read the audit log
    (audit.view). Read only, never deleted."""
    d = _get_visible(db, scope, device_id)
    rows, total = access_history.for_device(db, d, limit=HISTORY_LIMIT)
    show_ip = has_permission(user, "audit.view")
    items = [
        AccessHistoryOut(
            id=r.id,
            at=r.at,
            event=r.event if r.event in access_history.EVENTS else "requested",  # type: ignore[arg-type]
            hostname=r.hostname,
            install_code=r.install_code_label,
            agent_version=r.agent_version,
            setup_version=r.setup_version,
            source_ip=r.source_ip if show_ip else None,
            actor=r.actor,
            note=r.note,
            backfilled=bool(r.backfilled),
        )
        for r in rows
    ]
    return AccessHistoryList(items=items, total=total)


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
    twin = device_identity.same_pc_as(db, d)
    if twin is not None:
        # Request 169: the PC is already in Orbit under its own name; this entry is its second monitoring name.
        raise ApiError(
            409,
            "same_pc",
            f"This is {twin.hostname}, already in Orbit (its second monitoring name after a repair). Nothing to "
            "approve: it leaves Pending by itself.",
        )
    if body.room_id is not None:
        room = _room_or_404(db, body.room_id)
    else:
        # No room given: the room the PC asked for in Orbit Setup.
        asked = orbit_setup.requested_room(db, d)
        if asked is None:
            raise ApiError(422, "validation_error", "room_id: choose a room")
        room = asked
    if not scope.sees_room(room.id, room.branch_id):
        raise ApiError(404, "room_not_found", "Room not found")
    picked = "category_id" in body.model_fields_set
    category = _category(db, body.category_id) if picked else None
    setup_fields = orbit_setup.apply_pending(db, d)  # Orbit Setup's details and consent, if not copied yet
    # The admin's category wins over Orbit Setup's; still pending here, so no market-hours warning.
    category_change = dc.set_category(db, d, category, _who(user)) if picked else None
    d.state = "approved"
    d.room_id = room.id
    d.approved_at = utcnow()
    rdp_clients.drop_pending_note(d)
    if body.type is not None:
        d.type = body.type
    detail = body.model_dump(exclude_none=True)
    detail["room_id"] = room.id
    if setup_fields:
        detail["setup_fields"] = setup_fields
    detail.pop("category_id", None)
    if category_change is not None:
        detail["category"] = category_change
    if body.hostname and body.hostname.strip() and body.hostname.strip() != d.hostname:
        detail["hostname_from"] = d.hostname
        d.hostname = body.hostname.strip()
    _history(db, request, user, "approved", d, note=_room_text(room))
    audit.record(db, request, user, "device.approve", "device", d.id, detail, commit=False)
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
    category: DeviceCategory | None = None
    if "category_id" in changes:
        category = _category(db, changes["category_id"])
        detail.pop("category_id")
        if d.state == "approved" and dc.lowers_guard(d, category):
            _check_guard_lowering(request, db, user, d, changes["category_id"])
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
    # Phase 2b details (alias, user, department, asset tag): trimmed, empty clears.
    for field in ("alias", "assigned_user", "department", "asset_tag"):
        if field in changes:
            try:
                value = orbit_setup.clean_text(changes[field], field)
            except orbit_setup.SetupError as exc:
                raise ApiError(exc.status, exc.code, exc.detail) from exc
            setattr(d, field, value)
            detail[field] = value
    if "category_id" in changes:
        moved = dc.set_category(db, d, category, _who(user))
        if moved is not None:
            detail["category"] = moved
    audit.record(db, request, user, "device.update", "device", d.id, detail, commit=False)
    db.commit()
    db.expire_all()
    d = _get_visible(db, scope, d.id)
    return _detail(db, provider, scope, d)


def _check_guard_lowering(request: Request, db: DbDep, user: User, d: Device, category_id: int | None) -> None:
    """Taking "protected during market hours" away from a device lowers its power rules, like clearing the old
    "Trading PC" mark: it needs the Power control right and "Confirm it's you" (B10). Refusals are audited and
    nothing of the request is saved."""
    if not has_permission(user, "power.control"):
        reason, err = "power_control_required", forbidden(GUARD_NEEDS_POWER)
    else:
        try:
            check_step_up(request, user)
            return
        except ApiError as exc:
            reason, err = "step_up_required", exc
    db.rollback()
    audit.record(
        db,
        request,
        user,
        "device.update",
        "device",
        d.id,
        {"category_id": category_id, "result": "refused", "reason": reason},
    )
    raise err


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
        waiting = c.state == "pending"
        rdp_clients.place_client(c, p, now)
        if waiting and c.state == "approved" and p.room is not None:
            _history(db, request, user, "approved", c, note=f"{_room_text(p.room)} (the server's placement rule)")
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


@router.post("/{device_id}/identity", response_model=DeviceDetail)
def resolve_identity(
    device_id: int,
    body: IdentityResolveIn,
    request: Request,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    user: ManageDep,
) -> DeviceDetail:
    """An admin's decision when another agent claims to be this device (device_identity.py, security review D1):
    keep, move (link to the other Zabbix host) or accept_mesh. Needs devices.manage, manage scope and step-up."""
    d = _get_managed(db, scope, device_id)
    claim = device_identity.pick_claim(db, d, body.action, body.claim_id)
    check_step_up(request, user)
    device_identity.resolve(db, request, user, d, body.action, claim)
    db.expire_all()
    d = _get_visible(db, scope, d.id)
    return _detail(db, provider, scope, d)


class PurgeIn(BaseModel):
    confirm_hostname: str = Field(max_length=128)


class PurgeOut(BaseModel):
    hostname: str
    deleted: dict[str, int]
    zabbix_note: str


@router.post("/{device_id}/purge", response_model=PurgeOut)
def purge_device_route(
    device_id: int, body: PurgeIn, request: Request, db: DbDep, user: SuperAdminStepUpDep
) -> PurgeOut:
    """Delete a RETIRED device and everything tied to it, for good (super admin + "Confirm it's you"). The body must
    repeat the hostname. The audit log stays; one `device.purge` row is added. The Zabbix host is not touched."""
    d = db.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    if d.state != "retired":
        raise ApiError(409, "not_retired", "Only a retired device can be deleted for good. Retire it first.")
    if body.confirm_hostname != d.hostname:
        raise ApiError(422, "hostname_mismatch", "The hostname you typed does not match this device")
    hostname, serial, dev_id = d.hostname, d.serial, d.id
    # The access history outlives the device: this row and the earlier ones keep the hostname and device key, and lose
    # only the device id (device_purge.KEEP_ROWS_TABLES).
    _history(db, request, user, "purged", d)
    db.flush()
    counts = purge_device(db, d)
    audit.record(
        db,
        request,
        user,
        "device.purge",
        "device",
        dev_id,
        {"hostname": hostname, "serial": serial, "deleted": counts},
        commit=False,
    )
    db.commit()
    return PurgeOut(
        hostname=hostname,
        deleted=counts,
        zabbix_note="The Zabbix host was not touched. Remove it in Zabbix if it is still there.",
    )


class RetireIn(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


# Request 120: "Undo" in the dashboard shows for 60 s after Retire; the server allows a little more for a slow click.
UNDO_RETIRE_SECONDS = 75


@router.delete("/{device_id}", status_code=204)
def retire_device(
    device_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep, body: RetireIn | None = None
) -> Response:
    d = _get_managed(db, scope, device_id)
    if d.state != "retired":
        reason = ((body.reason if body else None) or "").strip() or None
        # Retiring a device that still waits for approval turns its request down.
        _history(db, request, user, "rejected" if d.state == "pending" else "retired", d, note=reason)
        d.state = "retired"
        d.retired_at = utcnow()
        detail: dict[str, Any] = {"hostname": d.hostname}
        if reason:
            detail["reason"] = reason
        audit.record(db, request, user, "device.retire", "device", d.id, detail, commit=False)
        db.commit()
    return Response(status_code=204)


@router.post("/{device_id}/undo-retire", response_model=DeviceSummary)
def undo_retire(
    device_id: int, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> DeviceSummary:
    """Undo a Retire within about a minute (request 120): the device goes back to how it was, room and all (an approved
    device to approved, one that waited for approval back to Pending)."""
    d = _get_managed(db, scope, device_id)
    if d.state != "retired" or _is_ignored(d):
        raise ApiError(409, "not_retired", "This device is not retired, so there is nothing to undo.")
    if d.retired_at is None or (utcnow() - as_utc(d.retired_at)).total_seconds() > UNDO_RETIRE_SECONDS:
        raise ApiError(409, "undo_expired", "Undo is only possible for a minute after Retire.")
    d.state = "approved" if d.approved_at is not None else "pending"
    d.retired_at = None
    _history(db, request, user, "restored", d, note="Retire undone")
    audit.record(db, request, user, "device.retire_undo", "device", d.id, {"hostname": d.hostname}, commit=False)
    db.commit()
    db.expire_all()
    return _summary(db, provider, _get_visible(db, scope, d.id))
