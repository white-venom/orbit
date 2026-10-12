"""Networks / subnets."""

from __future__ import annotations

import ipaddress
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..deps import DbDep, ProviderDep, ScopeDep, require_permission
from ..errors import ApiError, not_found
from ..models import Branch, Device, Firewall, Network, Room, User
from ..net_purpose import AGENT_DEFAULT_PURPOSE, DEFAULT_PURPOSE, PURPOSES, in_network
from ..network_devices import build as network_devices_build
from ..permissions import has_permission
from ..providers.base import DeviceLive
from ..rdp_clients import fleet_live
from ..schemas import NetDevicesOut, NetworkIn, NetworkList, NetworkOut, NetworkPatch, PurposeUsageOut
from ..scope import Scope, outside_scope, require_branch

router = APIRouter(prefix="/networks", tags=["networks"])
ViewDep = Annotated[User, Depends(require_permission("networks.view"))]
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]


def _normalize(cidr: str) -> str:
    try:
        return str(ipaddress.ip_network(cidr.strip(), strict=False))
    except ValueError as exc:
        raise ApiError(422, "validation_error", "cidr: not a valid network, e.g. 192.168.5.0/24") from exc


def _sees(scope: Scope, n: Network) -> bool:
    if scope.all:
        return True
    if n.room_id is not None and n.room_id in scope.room_ids:
        return True
    return scope.sees_branch(n.branch_id) if n.branch_id is not None else False


def _members(
    db: Session, provider: ProviderDep, nets: list[Network], scope: Scope
) -> tuple[dict[int, list[Device]], dict[int, DeviceLive]]:
    """Network id -> approved devices (visible to the user) with an IP in it, plus their live state."""
    q = select(Device).where(Device.state == "approved")
    cond = scope.device_filter()
    if cond is not None:
        q = q.where(cond)  # device counts include only devices this user may see
    devices = list(db.scalars(q).all())
    live = fleet_live(db, provider, devices)
    members: dict[int, list[Device]] = {}
    for n in nets:
        net = ipaddress.ip_network(n.cidr, strict=False)
        # Same rule as GET /devices?network=<cidr>, which the row links to.
        members[n.id] = [d for d in devices if in_network(d, net)]
    return members, live


def _outs(db: Session, provider: ProviderDep, nets: list[Network], scope: Scope) -> list[NetworkOut]:
    members, live = _members(db, provider, nets, scope)
    return [_out(n, members[n.id], live) for n in nets]


def _out(n: Network, members: list[Device], live: dict[int, DeviceLive]) -> NetworkOut:
    states = [live.get(d.id, DeviceLive()) for d in members]
    return NetworkOut(
        id=n.id,
        cidr=n.cidr,
        name=n.name,
        source=n.source,  # type: ignore[arg-type]
        firewall_id=n.firewall_id,
        branch_id=n.branch_id,
        room_id=n.room_id,
        gateway=n.gateway,
        vlan=n.vlan,
        purpose=n.purpose if n.purpose in PURPOSES else DEFAULT_PURPOSE,  # type: ignore[arg-type]
        devices_total=len(members),
        devices_online=sum(1 for s in states if s.online == "online"),
        devices_lan_only=sum(1 for s in states if s.online == "online" and s.internet == "lan_only"),
    )


def _purpose_usage(
    nets: list[Network], members: dict[int, list[Device]], live: dict[int, DeviceLive]
) -> list[PurposeUsageOut]:
    """Per purpose (in PURPOSES order, only those in use): networks, distinct devices, devices online."""
    out = []
    for purpose in PURPOSES:
        group = [n for n in nets if (n.purpose if n.purpose in PURPOSES else DEFAULT_PURPOSE) == purpose]
        if not group:
            continue
        devs = {d.id: d for n in group for d in members[n.id]}
        online = sum(1 for i in devs if live.get(i, DeviceLive()).online == "online")
        out.append(
            PurposeUsageOut(purpose=purpose, networks=len(group), devices=len(devs), devices_online=online)  # type: ignore[arg-type]
        )
    return out


def _require_manage(db: Session, scope: Scope, branch_id: int | None, room_id: int | None) -> None:
    """A network can be placed on (or edited in) a room in scope or a whole branch in scope."""
    if scope.all:
        return
    if room_id is None and branch_id is None:
        raise outside_scope()
    if room_id is not None:
        room = db.get(Room, room_id)
        if room is None or not scope.sees_room(room.id, room.branch_id):
            raise outside_scope()
    if branch_id is not None:
        require_branch(scope, branch_id)


def _validate(db: Session, data: dict[str, Any], scope: Scope) -> None:
    if data.get("branch_id") is not None and (
        db.get(Branch, data["branch_id"]) is None or not scope.sees_branch(data["branch_id"])
    ):
        raise not_found("Branch")
    if data.get("room_id") is not None:
        room = db.get(Room, data["room_id"])
        if room is None or not scope.sees_room(room.id, room.branch_id):
            raise not_found("Room")
    if data.get("firewall_id") is not None:
        fw = db.get(Firewall, data["firewall_id"])
        if fw is None or not scope.sees_branch(fw.branch_id):
            raise not_found("Firewall")
    if data.get("gateway"):
        try:
            ipaddress.ip_address(data["gateway"])
        except ValueError as exc:
            raise ApiError(422, "validation_error", "gateway: not a valid IP address") from exc


def _devices_in(db: Session, n: Network) -> int:
    """Approved devices (all branches, not only the user's) with an address in this network."""
    net = ipaddress.ip_network(n.cidr, strict=False)
    return sum(1 for d in db.scalars(select(Device).where(Device.state == "approved")).all() if in_network(d, net))


def _cidr_taken(db: Session, cidr: str, exclude: int | None = None) -> bool:
    q = select(Network.id).where(Network.cidr == cidr)
    if exclude is not None:
        q = q.where(Network.id != exclude)
    return db.scalar(q) is not None


@router.get("", response_model=NetworkList)
def list_networks(db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep) -> NetworkList:
    nets = [n for n in db.scalars(select(Network).order_by(Network.id)).all() if _sees(scope, n)]
    members, live = _members(db, provider, nets, scope)
    return NetworkList(items=[_out(n, members[n.id], live) for n in nets], purposes=_purpose_usage(nets, members, live))


@router.get("/devices", response_model=NetDevicesOut)
def network_devices(db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ViewDep) -> NetDevicesOut:
    """Switches (with ports), routers/firewalls, inferred switches and gateways nobody added yet."""
    return network_devices_build(db, provider, scope, can_see_firewalls=has_permission(user, "firewalls.view"))


@router.post("", response_model=NetworkOut, status_code=201)
def create_network(
    body: NetworkIn, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> NetworkOut:
    data = body.model_dump()
    data["cidr"] = _normalize(body.cidr)
    if data.get("purpose") is None:
        # A network found from agent data has no known purpose yet; the admin sets it on the Networks page.
        data["purpose"] = AGENT_DEFAULT_PURPOSE if body.source == "agent" else DEFAULT_PURPOSE
    _validate(db, data, scope)
    _require_manage(db, scope, data.get("branch_id"), data.get("room_id"))
    if _cidr_taken(db, data["cidr"]):
        raise ApiError(409, "cidr_exists", "This network already exists")
    n = Network(**data)
    db.add(n)
    db.flush()
    audit.record(db, request, user, "network.create", "network", n.id, data, commit=False)
    db.commit()
    return _outs(db, provider, [n], scope)[0]


@router.patch("/{network_id}", response_model=NetworkOut)
def update_network(
    network_id: int,
    body: NetworkPatch,
    request: Request,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    user: ManageDep,
) -> NetworkOut:
    n = db.get(Network, network_id)
    if n is None or not _sees(scope, n):
        raise not_found("Network")
    _require_manage(db, scope, n.branch_id, n.room_id)
    changes = body.model_dump(exclude_unset=True)
    if changes.get("cidr"):
        changes["cidr"] = _normalize(changes["cidr"])
        if _cidr_taken(db, changes["cidr"], exclude=n.id):
            raise ApiError(409, "cidr_exists", "This network already exists")
    elif "cidr" in changes:
        changes.pop("cidr")
    if "purpose" in changes and changes["purpose"] is None:
        changes.pop("purpose")
    _validate(db, changes, scope)
    _require_manage(db, scope, changes.get("branch_id", n.branch_id), changes.get("room_id", n.room_id))
    detail = dict(changes)
    if "purpose" in changes:
        detail["purpose_from"] = n.purpose
    for k, v in changes.items():
        setattr(n, k, v)
    audit.record(db, request, user, "network.update", "network", n.id, detail, commit=False)
    db.commit()
    return _outs(db, provider, [n], scope)[0]


@router.delete("/{network_id}", status_code=204)
def delete_network(network_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> Response:
    n = db.get(Network, network_id)
    if n is None or not _sees(scope, n):
        raise not_found("Network")
    _require_manage(db, scope, n.branch_id, n.room_id)
    if n.source == "firewall":
        raise ApiError(
            409,
            "network_from_firewall",
            f"{n.cidr} comes from a firewall. Remove it on the firewall; Orbit lists what the firewall reports.",
        )
    in_use = _devices_in(db, n)
    if in_use:
        raise ApiError(
            409,
            "network_in_use",
            f"{n.cidr} still has {in_use} {'device' if in_use == 1 else 'devices'}. "
            "Remove it once no approved device has an address in it.",
        )
    audit.record(db, request, user, "network.delete", "network", n.id, {"cidr": n.cidr}, commit=False)
    db.delete(n)
    db.commit()
    return Response(status_code=204)
