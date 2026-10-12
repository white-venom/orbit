"""Firewalls: stats, add, edit, remove and connection test. Secrets are stored encrypted and never returned."""

from __future__ import annotations

import ipaddress
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import audit
from ..config import Settings
from ..deps import DbDep, ProviderDep, ScopeDep, SettingsDep, require_permission
from ..errors import ApiError, not_found
from ..firewalls import credentials as fwcreds
from ..firewalls import intake
from ..firewalls.credentials import ApiCredentials
from ..models import Branch, Event, Firewall, Line, Network, User
from ..schemas import (
    FirewallIn,
    FirewallList,
    FirewallOut,
    FirewallPatch,
    FirewallTestOut,
    LogIntakeOut,
    SyslogIntakeOut,
    TrapIntakeOut,
)
from ..scope import Scope, require_branch
from ..security import SecretBox
from ..timeutil import utcnow
from ..views import firewall_out

router = APIRouter(prefix="/firewalls", tags=["firewalls"])
ViewDep = Annotated[User, Depends(require_permission("firewalls.view"))]
ManageDep = Annotated[User, Depends(require_permission("devices.manage"))]

SECRET_FIELDS = {"password", "auth_password", "priv_password", "auth_passphrase", "priv_passphrase", "community"}
# Body fields that make up the saved read-only API login (one encrypted value, see firewalls/credentials.py).
API_FIELDS = {"api_token", "api_username", "api_port", "api_cert_sha256"}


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


def _saved_api(box: SecretBox, fw: Firewall) -> ApiCredentials | None:
    return fwcreds.decode(box.decrypt(fw.api_token_secret)) if fw.api_token_secret else None


def _merge_api(current: ApiCredentials | None, changes: dict[str, Any]) -> ApiCredentials | None:
    try:
        return fwcreds.merge(current, changes)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc


def _api_audit(creds: ApiCredentials | None) -> dict[str, object]:
    """What the audit log may say about the API login: only whether parts are set, never the values."""
    return {
        "api_token_set": bool(creds and creds.secret),
        "api_username_set": bool(creds and creds.username),
        "api_cert_pinned": bool(creds and creds.cert_sha256),
    }


def _intake(settings: Settings) -> LogIntakeOut | None:
    """The log receivers' counters in the last 24 hours (security review C6), or None when there are none."""
    found = intake.reader_for(settings.syslog_dir, settings.snmptrap_dir).read()
    if found is None:
        return None
    return LogIntakeOut(
        window_hours=found.window_hours,
        syslog=SyslogIntakeOut(**asdict(found.syslog)) if found.syslog else None,
        traps=TrapIntakeOut(**asdict(found.traps)) if found.traps else None,
    )


@router.get("", response_model=FirewallList)
def list_firewalls(
    db: DbDep, provider: ProviderDep, scope: ScopeDep, settings: SettingsDep, _: ViewDep
) -> FirewallList:
    fws = [f for f in db.scalars(select(Firewall).order_by(Firewall.id)).all() if scope.sees_branch(f.branch_id)]
    lines = list(db.scalars(select(Line)).all())
    live = provider.firewall_live(fws, lines)
    return FirewallList(items=[firewall_out(f, live.get(f.id)) for f in fws], as_of=utcnow(), intake=_intake(settings))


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
    creds = _merge_api(None, body.model_dump(include=API_FIELDS, exclude_unset=True))
    fw = Firewall(
        name=body.name,
        brand=body.brand,
        model=body.model,
        mgmt_ip=body.mgmt_ip,
        branch_id=body.branch_id,
        snmp_secret=box.encrypt_json(body.snmp) if body.snmp else None,
        api_token_secret=box.encrypt(fwcreds.encode(creds)) if creds else None,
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
            **_api_audit(creds),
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
    ip_changed = False
    if changes.get("mgmt_ip"):
        _check_ip(changes["mgmt_ip"])
        if changes["mgmt_ip"] != fw.mgmt_ip:
            ip_changed = True
            # Saved credentials only ever go to the address they were entered for. A new address without
            # new credentials drops them, so a changed IP can't be used to send the token elsewhere.
            # (The API login, port and pinned certificate are one saved value and are dropped together.)
            if "snmp" not in changes and fw.snmp_secret:
                fw.snmp_secret = None
                secrets_dropped = True
            if "api_token" not in changes and fw.api_token_secret:
                fw.api_token_secret = None
                secrets_dropped = True
        fw.mgmt_ip = changes["mgmt_ip"]
    api_changes = {k: v for k, v in changes.items() if k in API_FIELDS}
    new_creds = None
    if api_changes:
        current = None if ip_changed else _saved_api(box, fw)
        new_creds = _merge_api(current, api_changes)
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
        new_snmp = changes["snmp"]
        if new_snmp and fw.snmp_secret and not ip_changed:
            # Merge like the API login: empty values keep the saved ones ("leave empty to keep" in the edit form).
            filled = {k: v for k, v in new_snmp.items() if v not in (None, "")}
            saved = box.decrypt_json(fw.snmp_secret)
            new_snmp = {**(saved if isinstance(saved, dict) else {}), **filled}
        fw.snmp_secret = box.encrypt_json(new_snmp) if new_snmp else None
    if api_changes:
        fw.api_token_secret = box.encrypt(fwcreds.encode(new_creds)) if new_creds else None
    detail = {k: v for k, v in changes.items() if k != "snmp" and k not in API_FIELDS}
    if "snmp" in changes:
        detail["snmp"] = _redacted_snmp(changes["snmp"])
    if api_changes:
        detail.update(_api_audit(new_creds))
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
    result = provider.test_firewall(fw, snmp, _saved_api(box, fw))
    # Read-only enrichment: remember what the API reported (shown when SNMP has no firmware value).
    if result.firmware:
        fw.firmware = result.firmware[:80]
    if result.model and not fw.model:
        fw.model = result.model[:80]
    audit.record(
        db, request, user, "firewall.test", "firewall", fw.id, {"snmp_ok": result.snmp_ok, "api_ok": result.api_ok}
    )
    return FirewallTestOut(
        snmp_ok=result.snmp_ok,
        api_ok=result.api_ok,
        message=result.message,
        firmware=result.firmware,
        model=result.model,
    )
