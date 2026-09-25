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
from ..providers.base import DeviceLive
from ..rdp_clients import fleet_live
from ..schemas import NetworkIn, NetworkList, NetworkOut, NetworkPatch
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


def _device_ips(d: Device) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    raw = {d.primary_ip} | {str(i.get("ip")) for i in (d.ips or []) if isinstance(i, dict)}
    out = []
    for ip in raw:
        if not ip:
            continue
        try:
            out.append(ipaddress.ip_address(ip))
        except ValueError:
            continue
    return out


def _outs(db: Session, provider: ProviderDep, nets: list[Network], scope: Scope) -> list[NetworkOut]:
    q = select(Device).where(Device.state == "approved")
    cond = scope.device_filter()
    if cond is not None:
        q = q.where(cond)  # device counts include only devices this user may see
    devices = list(db.scalars(q).all())
    live = fleet_live(db, provider, devices)
    dev_ips = [(d, _device_ips(d)) for d in devices]
    out = []
    for n in nets:
        net = ipaddress.ip_network(n.cidr, strict=False)
        members = [d for d, ips in dev_ips if any(ip in net for ip in ips)]
        out.append(
            NetworkOut(
                id=n.id,
                cidr=n.cidr,
                name=n.name,
                source=n.source,  # type: ignore[arg-type]
                firewall_id=n.firewall_id,
                branch_id=n.branch_id,
                room_id=n.room_id,
                gateway=n.gateway,
                vlan=n.vlan,
                devices_total=len(members),
                devices_online=sum(1 for d in members if live.get(d.id, DeviceLive()).online == "online"),
            )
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


def _cidr_taken(db: Session, cidr: str, exclude: int | None = None) -> bool:
    q = select(Network.id).where(Network.cidr == cidr)
    if exclude is not None:
        q = q.where(Network.id != exclude)
    return db.scalar(q) is not None


@router.get("", response_model=NetworkList)
def list_networks(db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep) -> NetworkList:
    nets = [n for n in db.scalars(select(Network).order_by(Network.id)).all() if _sees(scope, n)]
    return NetworkList(items=_outs(db, provider, nets, scope))


@router.post("", response_model=NetworkOut, status_code=201)
def create_network(
    body: NetworkIn, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> NetworkOut:
    data = body.model_dump()
    data["cidr"] = _normalize(body.cidr)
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
    _validate(db, changes, scope)
    _require_manage(db, scope, changes.get("branch_id", n.branch_id), changes.get("room_id", n.room_id))
    for k, v in changes.items():
        setattr(n, k, v)
    audit.record(db, request, user, "network.update", "network", n.id, changes, commit=False)
    db.commit()
    return _outs(db, provider, [n], scope)[0]


@router.delete("/{network_id}", status_code=204)
def delete_network(network_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> Response:
    n = db.get(Network, network_id)
    if n is None or not _sees(scope, n):
        raise not_found("Network")
    _require_manage(db, scope, n.branch_id, n.room_id)
    audit.record(db, request, user, "network.delete", "network", n.id, {"cidr": n.cidr}, commit=False)
    db.delete(n)
    db.commit()
    return Response(status_code=204)
