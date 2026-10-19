"""Firewalls: stats, add, edit, remove and connection test. Secrets are stored encrypted and never returned."""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import audit
from ..config import Settings
from ..deps import DbDep, ProviderDep, ScopeDep, SettingsDep, require_permission
from ..errors import ApiError, not_found
from ..firewalls import credentials as fwcreds
from ..firewalls import intake
from ..firewalls import snmp as fwsnmp
from ..firewalls.credentials import ApiCredentials
from ..models import Branch, Event, Firewall, Line, Network, User
from ..providers.base import Provider
from ..providers.zabbix import ZabbixError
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
from ..timeutil import Ts, utcnow
from ..views import firewall_out

log = logging.getLogger(__name__)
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


def _clean_snmp(snmp: dict[str, Any] | None) -> dict[str, Any]:
    """SNMP settings in Orbit's form ("AES" -> aes128, "SHA-256" -> sha256); 422 for what Zabbix can't use."""
    try:
        return fwsnmp.clean_settings(snmp or {})
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc


def _link_snmp_host(provider: Provider, fw: Firewall, snmp: dict[str, Any]) -> bool:
    """Create or update Orbit's Zabbix host of the firewall from its SNMP settings (zabbix mode). Zabbix refusing
    -> 502 and nothing is saved, like the lines and switches. True when Orbit's own host was created or updated."""
    if not fwsnmp.usable(snmp):
        return False
    try:
        hostid = provider.link_firewall(fw, snmp)
    except ZabbixError as exc:
        raise ApiError(502, "zabbix_error", f"Could not add the firewall's SNMP settings to Zabbix: {exc}") from exc
    if hostid:
        fw.zabbix_host_id = hostid
    return bool(hostid)


def _unlink_snmp_host(provider: Provider, fw: Firewall) -> bool:
    """Remove Orbit's own Zabbix host of the firewall (best effort: the settings are gone from Orbit anyway)."""
    try:
        removed = provider.unlink_firewall(fw)
    except ZabbixError as exc:
        log.warning("could not remove the Zabbix host of firewall %s: %s", fw.id, exc)
        return False
    fw.zabbix_host_id = None
    return bool(removed)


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
    snmp = _clean_snmp(body.snmp)
    creds = _merge_api(None, body.model_dump(include=API_FIELDS, exclude_unset=True))
    fw = Firewall(
        name=body.name,
        brand=body.brand,
        model=body.model,
        mgmt_ip=body.mgmt_ip,
        branch_id=body.branch_id,
        snmp_secret=box.encrypt_json(snmp) if snmp else None,
        api_token_secret=box.encrypt(fwcreds.encode(creds)) if creds else None,
    )
    db.add(fw)
    db.flush()
    zabbix_linked = _link_snmp_host(provider, fw, snmp)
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
            "snmp": _redacted_snmp(snmp),
            **_api_audit(creds),
            **({"zabbix_host_created": True} if zabbix_linked else {}),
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
    if changes.get("snmp"):
        changes["snmp"] = _clean_snmp(changes["snmp"])
    box = _box(request)
    had_snmp = fw.snmp_secret is not None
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
    zabbix_note: dict[str, bool] = {}
    if "snmp" in changes or ip_changed:
        # Zabbix polls with what is saved here: a new address or new SNMP settings update Orbit's host of this
        # firewall; deleted (or dropped) settings remove it, so its passwords never poll another address.
        if fw.snmp_secret is not None:
            saved_snmp = box.decrypt_json(fw.snmp_secret)
            if _link_snmp_host(provider, fw, saved_snmp if isinstance(saved_snmp, dict) else {}):
                zabbix_note["zabbix_host_updated"] = True
        elif had_snmp:
            zabbix_note["zabbix_host_removed"] = _unlink_snmp_host(provider, fw)
    detail = {k: v for k, v in changes.items() if k != "snmp" and k not in API_FIELDS}
    detail.update(zabbix_note)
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
def delete_firewall(
    fw_id: int, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, user: ManageDep
) -> Response:
    fw = _visible(db, scope, fw_id)
    require_branch(scope, fw.branch_id)
    _unlink_snmp_host(provider, fw)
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
    detail: dict[str, object] = {"snmp_ok": result.snmp_ok, "api_ok": result.api_ok}
    if result.linked_host_id:
        # The test added the firewall to Zabbix (or found Orbit's host of it again): remember the host.
        fw.zabbix_host_id = result.linked_host_id
        detail["zabbix_host_linked"] = True
    audit.record(db, request, user, "firewall.test", "firewall", fw.id, detail)
    return FirewallTestOut(
        snmp_ok=result.snmp_ok,
        api_ok=result.api_ok,
        message=result.message,
        firmware=result.firmware,
        model=result.model,
        snmp_message=result.snmp_message,
        api_message=result.api_message,
    )


# ---- Request 53: the read-only "IPs and ports" panel ------------------------------------------------------------


class PanelInterfaceOut(BaseModel):
    name: str
    alias: str | None
    role: str | None  # wan | lan | dmz | undefined
    ip: str | None  # "192.168.5.1/24"
    vlan: int | None
    access: list[str]  # the firewall's own admin access on it: ping, https, ssh, snmp...
    enabled: bool


class PanelForwardOut(BaseModel):
    name: str
    external_ip: str | None
    external_interface: str | None
    external_port: str | None  # null: the whole address is forwarded (no port-forward)
    internal_ip: str | None
    internal_port: str | None
    protocol: str | None


class PanelServiceOut(BaseModel):
    name: str
    ports: str | None  # "TCP 80 443, UDP 53"; null when Orbit doesn't know the service


class PanelRuleOut(BaseModel):
    id: int | None
    name: str | None
    from_: list[str] = Field(alias="from")
    to: list[str]
    sources: list[str]
    destinations: list[str]
    services: list[PanelServiceOut]
    action: str | None
    enabled: bool

    model_config = {"populate_by_name": True}


class FirewallPanelOut(BaseModel):
    as_of: Ts
    interfaces: list[PanelInterfaceOut]
    port_forwards: list[PanelForwardOut]
    rules: list[PanelRuleOut]
    notes: list[str]  # parts the read-only login could not read, demo mode


@router.get("/{fw_id}/panel", response_model=FirewallPanelOut, response_model_by_alias=True)
def firewall_panel(
    fw_id: int, request: Request, db: DbDep, provider: ProviderDep, scope: ScopeDep, _: ViewDep
) -> FirewallPanelOut:
    """Read live from the firewall's API with its saved read-only login: interfaces and IPs (with the admin access on
    each), port-forwards, and the rules with the ports they open. Nothing is stored; nothing is changed."""
    from ..firewalls import ApiError as FwApiError
    from ..providers.demo import DemoProvider

    fw = _visible(db, scope, fw_id)
    creds = _saved_api(_box(request), fw)
    if (creds is None or not creds.secret) and not isinstance(provider, DemoProvider):
        raise ApiError(409, "no_api_login", "Save this firewall's read-only API login first (Edit → API), then test it")
    try:
        data = provider.firewall_panel(fw, creds)  # type: ignore[arg-type]
    except FwApiError as exc:
        raise ApiError(502, "firewall_api", str(exc)) from exc
    return FirewallPanelOut.model_validate({"as_of": utcnow(), **data})
