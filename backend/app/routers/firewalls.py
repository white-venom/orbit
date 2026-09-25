"""Firewalls: stats, add, edit, remove and connection test. Secrets are stored encrypted and never returned."""

from __future__ import annotations

import ipaddress
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import audit
from ..deps import DbDep, ProviderDep, ScopeDep, require_permission
from ..errors import ApiError, not_found
from ..models import Branch, Event, Firewall, Line, Network, User
from ..schemas import FirewallIn, FirewallList, FirewallOut, FirewallPatch, FirewallTestOut
from ..scope import Scope, require_branch
from ..security import SecretBox
from ..timeutil import utcnow
from ..views import firewall_out

router = APIRouter(prefix="/firewalls", tags=["firewalls"])
ViewDep = Annotated[User, Depends(require_permission("firewalls.view"))]
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]

SECRET_FIELDS = {"password", "auth_password", "priv_password", "auth_passphrase", "priv_passphrase", "community"}


def _box(request: Request) -> SecretBox:
    return request.app.state.secret_box  # type: ignore[no-any-return]


def _visible(db: Session, scope: Scope, fw_id: int) -> Firewall:
    fw = db.get(Firewall, fw_id)
    if fw is None or not scope.sees_branch(fw.branch_id):
        raise not_found("Firewall")
    return fw


def _one_out(db: Session, provider: ProviderDep, fw: Firewall) -> FirewallOut:
    lines = list(db.scalars(select(Line)).all())
    return firewall_out(fw, provider.firewall_live([fw], lines).get(fw.id))


def _check_ip(value: str) -> None:
    """A firewall's management address. Orbit connects to it (connection test, later the REST API),
    so addresses that point at the Orbit server itself or at special ranges are refused."""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ApiError(422, "validation_error", "mgmt_ip: not a valid IP address") from exc
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise ApiError(422, "validation_error", "mgmt_ip: use the firewall's LAN or WAN address")


def _redacted_snmp(snmp: dict[str, object] | None) -> dict[str, object]:
    return {k: ("***" if k in SECRET_FIELDS else v) for k, v in (snmp or {}).items()}


@router.get("", response_model=FirewallList)
def list_firewalls(db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep) -> FirewallList:
    fws = [f for f in db.scalars(select(Firewall).order_by(Firewall.id)).all() if scope.sees_branch(f.branch_id)]
    lines = list(db.scalars(select(Line)).all())
    live = provider.firewall_live(fws, lines)
    return FirewallList(items=[firewall_out(f, live.get(f.id)) for f in fws], as_of=utcnow())


@router.get("/{fw_id}", response_model=FirewallOut)
def get_firewall(fw_id: int, db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep) -> FirewallOut:
    return _one_out(db, provider, _visible(db, scope, fw_id))


@router.post("", response_model=FirewallOut, status_code=201)
def create_firewall(
    body: FirewallIn, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> FirewallOut:
    _check_ip(body.mgmt_ip)
    if body.branch_id is not None and (db.get(Branch, body.branch_id) is None or not scope.sees_branch(body.branch_id)):
        raise not_found("Branch")
    require_branch(scope, body.branch_id)
    box = _box(request)
    fw = Firewall(
        name=body.name,
        brand=body.brand,
        model=body.model,
        mgmt_ip=body.mgmt_ip,
        branch_id=body.branch_id,
        snmp_secret=box.encrypt_json(body.snmp) if body.snmp else None,
        api_token_secret=box.encrypt(body.api_token) if body.api_token else None,
    )
    db.add(fw)
    db.flush()
    audit.record(
        db,
        request,
        user,
        "firewall.create",
        "firewall",
        fw.id,
        {
            "name": fw.name,
            "brand": fw.brand,
            "mgmt_ip": fw.mgmt_ip,
            "branch_id": fw.branch_id,
            "snmp": _redacted_snmp(body.snmp),
            "api_token_set": bool(body.api_token),
        },
        commit=False,
    )
    db.commit()
    return _one_out(db, provider, fw)


@router.patch("/{fw_id}", response_model=FirewallOut)
def update_firewall(
    fw_id: int,
    body: FirewallPatch,
    request: Request,
    db: DbDep,
    provider: ProviderDep,
    scope: ScopeDep,
    user: ManageDep,
) -> FirewallOut:
    fw = _visible(db, scope, fw_id)
    require_branch(scope, fw.branch_id)
    changes = body.model_dump(exclude_unset=True)
    box = _box(request)
    secrets_dropped = False
    if changes.get("mgmt_ip"):
        _check_ip(changes["mgmt_ip"])
        if changes["mgmt_ip"] != fw.mgmt_ip:
            # Saved credentials only ever go to the address they were entered for. A new address without
            # new credentials drops them, so a changed IP can't be used to send the token elsewhere.
            if "snmp" not in changes and fw.snmp_secret:
                fw.snmp_secret = None
                secrets_dropped = True
            if "api_token" not in changes and fw.api_token_secret:
                fw.api_token_secret = None
                secrets_dropped = True
        fw.mgmt_ip = changes["mgmt_ip"]
    if "branch_id" in changes:
        if changes["branch_id"] is not None and (
            db.get(Branch, changes["branch_id"]) is None or not scope.sees_branch(changes["branch_id"])
        ):
            raise not_found("Branch")
        require_branch(scope, changes["branch_id"])
        fw.branch_id = changes["branch_id"]
    if changes.get("name"):
        fw.name = changes["name"]
    if "model" in changes:
        fw.model = changes["model"]
    if "snmp" in changes:
        fw.snmp_secret = box.encrypt_json(changes["snmp"]) if changes["snmp"] else None
    if "api_token" in changes:
        fw.api_token_secret = box.encrypt(changes["api_token"]) if changes["api_token"] else None
    detail = {k: v for k, v in changes.items() if k not in ("snmp", "api_token")}
    if "snmp" in changes:
        detail["snmp"] = _redacted_snmp(changes["snmp"])
    if "api_token" in changes:
        detail["api_token_set"] = bool(changes["api_token"])
    if secrets_dropped:
        detail["saved_credentials_cleared"] = True
    audit.record(db, request, user, "firewall.update", "firewall", fw.id, detail, commit=False)
    db.commit()
    db.refresh(fw)
    return _one_out(db, provider, fw)


@router.delete("/{fw_id}", status_code=204)
def delete_firewall(fw_id: int, request: Request, db: DbDep, scope: ScopeDep, user: ManageDep) -> Response:
    fw = _visible(db, scope, fw_id)
    require_branch(scope, fw.branch_id)
    db.execute(update(Line).where(Line.firewall_id == fw.id).values(firewall_id=None))
    db.execute(update(Network).where(Network.firewall_id == fw.id).values(firewall_id=None))
    db.execute(update(Event).where(Event.firewall_id == fw.id).values(firewall_id=None))
    audit.record(db, request, user, "firewall.delete", "firewall", fw.id, {"name": fw.name}, commit=False)
    db.delete(fw)
    db.commit()
    return Response(status_code=204)


@router.post("/{fw_id}/test", response_model=FirewallTestOut)
def test_firewall(
    fw_id: int, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> FirewallTestOut:
    fw = _visible(db, scope, fw_id)
    box = _box(request)
    snmp = box.decrypt_json(fw.snmp_secret) if fw.snmp_secret else None
    token = box.decrypt(fw.api_token_secret) if fw.api_token_secret else None
    result = provider.test_firewall(fw, snmp, token)
    audit.record(
        db, request, user, "firewall.test", "firewall", fw.id, {"snmp_ok": result.snmp_ok, "api_ok": result.api_ok}
    )
    return FirewallTestOut(snmp_ok=result.snmp_ok, api_ok=result.api_ok, message=result.message)
