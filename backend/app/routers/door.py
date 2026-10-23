"""The outside door (request 71, app/door.py, docs/setup/outside-door-safety.md).

PC side (no user session; Caddy's door site on port 8444 passes only these):
- POST /api/door/certificate      {device_key, csr} + "Authorization: Orbit-Agent <update identity>": a door
                                  certificate for this PC (no client certificate needed for this call).
- WS   /api/door/tunnel?to=web|zabbix   with the PC's door certificate (Caddy checked it in the TLS handshake and sends
                                  its SHA-256 in X-Orbit-Door-Cert): one tunnel (app/door_tunnel.py).
- GET  /api/door/guard            the door guard on the host (only from 127.0.0.1 through the door): the block list.

Dashboard:
- GET    /api/door/status                    the Firewalls page's "Outside door" panel (firewalls.view); "enabled" false
                                              (the default since 23 Oct 2026) hides the panel
- GET/PATCH /api/door/settings                switch the door on / off (super admin; PATCH + confirm it's you)
- GET    /api/door/certificates?state=        certificates (firewalls.view)
- DELETE /api/door/blocks/{ip}               end a block early (firewall.control + confirm it's you)
- PUT    /api/door/never-block               addresses never blocked (super admin + confirm it's you)
- GET    /api/devices/{id}/door              the device page's card (devices.view, in scope)
- POST   /api/devices/{id}/door/revoke       cut the PC off now (devices.manage, in manage scope)
- POST   /api/devices/{id}/door/allow        allow it again after a Revoke (super admin + confirm it's you)
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .. import audit, door, door_tunnel, entrance
from ..audit import client_ip
from ..deps import DbDep, ScopeDep, SuperAdminDep, SuperAdminStepUpDep, UserDep, check_step_up, require_permission
from ..errors import ApiError, forbidden, not_found
from ..models import Device, User
from ..permissions import has_permission
from ..routers.agent_updates import _agent_secret
from ..scope import Scope
from ..setup import identity_hash
from ..timeutil import Ts, utcnow

log = logging.getLogger("orbit.door")
router = APIRouter(tags=["door"])
ViewDep = Annotated[User, Depends(require_permission("firewalls.view"))]
FirewallControlDep = Annotated[User, Depends(require_permission("firewall.control"))]

CERT_HEADER = "x-orbit-door-cert"
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"  # Caddy's value without a certificate
GUARD_LIMIT = (120, 60.0)


def _rt(request: Request | WebSocket) -> door.DoorRuntime:
    return door.runtime(request.app.state)


def _limit(request: Request, key: str, limit: tuple[int, float]) -> None:
    lim = entrance.limiter(request, request.app.state.agent_limiter)
    wait = lim.hit(key, *limit)
    if wait:
        raise ApiError(429, "too_many_requests", "Too many requests; try later", {"Retry-After": str(wait)})


def _refuse(db: Session, rt: door.DoorRuntime, ip: str, exc: door.DoorRefusedError) -> ApiError:
    """Counts the refused attempt for the address (when it is one that counts), commits, returns the API error."""
    if exc.reason:
        try:
            door.record_attempt(db, rt, ip, exc.reason, pc=exc.pc)
        except Exception:
            log.exception("outside door: counting a refused attempt failed")
    db.commit()
    return ApiError(exc.status, exc.code, exc.detail)


# ---------------------------------------------------------------------------------------------- PC: certificate


class CertificateIn(BaseModel):
    device_key: str = Field(min_length=1, max_length=128)
    csr: str = Field(min_length=64, max_length=16384)


class CertificateOut(BaseModel):
    state: Literal["issued"] = "issued"
    certificate: str
    serial: str
    fingerprint: str
    not_after: Ts
    renew_from: Ts
    # full = everything (approved PC); monitoring = only Zabbix until the PC is approved on Pending.
    scope: Literal["full", "monitoring"]


@router.post("/door/certificate", response_model=CertificateOut)
def request_certificate(body: CertificateIn, request: Request, db: DbDep) -> CertificateOut:
    if not door.enabled(db):  # switched off (Settings > Outside door); office PCs never call this
        raise ApiError(403, "door_off", door.OFF_DETAIL)
    rt = _rt(request)
    ip = client_ip(request)
    secret = _agent_secret(request)
    now = utcnow()
    if door.is_blocked(db, ip, now) is not None:
        raise ApiError(403, "door_blocked", "This address is blocked for a while after refused attempts.")
    if door.key_known(db, body.device_key):
        _limit(request, "door:cert:global", door.CERT_GLOBAL_LIMIT)
        _limit(request, f"door:cert:{body.device_key}", door.CERT_LIMIT)
    else:
        # A key nobody enrolled: a small limit per address, and it never touches the global limit that real PCs use.
        # Over it, each request counts toward the address's block.
        try:
            _limit(request, f"door:cert:unknown:{ip}", door.CERT_UNKNOWN_LIMIT)
        except ApiError:
            try:
                door.record_attempt(db, rt, ip, "too_many")
            except Exception:
                log.exception("outside door: counting a refused attempt failed")
            db.commit()
            raise
    try:
        row, cert, scope = door.issue(
            db, rt, device_key=body.device_key, identity_hash=identity_hash(secret), csr=body.csr, ip=ip, now=now
        )
    except door.DoorRefusedError as exc:
        raise _refuse(db, rt, ip, exc) from exc
    audit.record(
        db,
        request,
        None,
        "door.certificate",
        "device",
        row.for_device_id,
        {"serial": row.serial, "hostname": row.hostname, "scope": scope, "not_after": cert.not_after.isoformat()},
        username=f"PC {row.hostname}"[:64],
        commit=False,
    )
    db.commit()
    log.info("outside door: certificate %s for %s (%s) from %s", row.serial, row.hostname, scope, ip)
    return CertificateOut(
        certificate=cert.pem,
        serial=cert.serial,
        fingerprint=cert.fingerprint,
        not_after=cert.not_after,
        renew_from=cert.not_after - timedelta(days=door.RENEW_DAYS),
        scope=scope,  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------------------------- PC: tunnel


@router.websocket("/door/tunnel")
async def tunnel(ws: WebSocket, to: str = "web") -> None:
    rt = _rt(ws)
    ip = ws.client.host if ws.client else ""
    fp = ws.headers.get(CERT_HEADER, "").strip().lower()
    outside = ws.headers.get(entrance.HEADER, "").strip().lower() == entrance.OUTSIDE
    factory = ws.app.state.sessionmaker

    async def deny(status: int, code: str, detail: str) -> None:
        await ws.send_denial_response(JSONResponse({"detail": detail, "code": code}, status_code=status))

    if not outside or not fp or fp == EMPTY_SHA256:
        # Only Caddy's door site sets these headers (the office site removes them): nobody inside can open a tunnel.
        await deny(403, "door_certificate_required", "The tunnel is only for PCs with a door certificate.")
        return
    def on() -> bool:
        with factory() as db:
            return door.enabled(db)

    if not await asyncio.to_thread(on):
        await deny(403, "door_off", door.OFF_DETAIL)
        return
    lim = ws.app.state.agent_limiter
    wait = lim.hit(f"outside|door:tunnel:{fp}", *door.TUNNEL_LIMIT)
    if wait:
        await deny(429, "too_many_requests", "Too many tunnels; try later")
        return

    def check() -> door.Grant:
        with factory() as db:
            try:
                g = door.admit(db, rt, fingerprint=fp, target=to, ip=ip)
            except door.DoorRefusedError as exc:
                if exc.reason:
                    door.record_attempt(db, rt, ip, exc.reason, pc=exc.pc)
                db.commit()
                raise
            db.commit()
            return g

    try:
        grant = await asyncio.to_thread(check)
    except door.DoorRefusedError as exc:
        await deny(exc.status, exc.code, exc.detail)
        return

    def still(cert_id: int) -> bool:
        with factory() as db:
            return door.still_open(db, cert_id)

    await ws.accept()
    why = await door_tunnel.serve(ws, rt, grant, to, ip, still)
    if why == "revoked":
        log.info("outside door: tunnel of %s ended (certificate revoked)", grant.hostname)


# ---------------------------------------------------------------------------------------------- the door guard


@router.get("/door/guard", response_class=PlainTextResponse)
def guard(request: Request, db: DbDep) -> PlainTextResponse:
    """The guard on the host asks every 10 s through the door itself, from 127.0.0.1 (Caddy lets only that through)."""
    ip = client_ip(request)
    try:
        local = ipaddress.ip_address(ip).is_loopback
    except ValueError:
        local = False
    if not entrance.is_outside(request) or not local:
        raise forbidden("Only the door guard on the Orbit host asks this")
    want = request.app.state.settings.door_guard_secret
    if want and not hmac.compare_digest(request.headers.get("x-orbit-guard", "").encode(), want.encode()):
        raise forbidden("Only the door guard on the Orbit host asks this")
    _limit(request, "door:guard", GUARD_LIMIT)
    rt = _rt(request)
    door.guard_report(db, rt, dict(request.query_params))
    text = door.guard_text(db)
    db.commit()
    return PlainTextResponse(text, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------------------------- dashboard


class ReasonCount(BaseModel):
    reason: str
    label: str
    count: int


class RefusedOut(BaseModel):
    ip: str
    count: int
    last_at: Ts | None
    reasons: list[ReasonCount]


class BlockOut(BaseModel):
    ip: str
    until: Ts
    level: int
    duration_minutes: int
    reason: str
    times: int
    first_blocked_at: Ts
    last_blocked_at: Ts


class CaOut(BaseModel):
    fingerprint: str
    not_after: Ts
    subject: str


class GuardOut(BaseModel):
    seen_at: str
    running: bool
    version: str = ""
    up_seconds: int = 0
    open: int = 0
    accepted: int = 0
    refused: int = 0
    blocked_refused: int = 0
    listen: str = ""


class CertCounts(BaseModel):
    active: int
    pcs: int
    used_7d: int
    revoked: int
    expiring_30d: int


class RulesOut(BaseModel):
    block_after: int
    window_minutes: int
    block_steps_minutes: list[int]
    cert_days: int
    renew_days: int


class DoorStatusOut(BaseModel):
    enabled: bool  # the door is switched on (Settings > Outside door); false: the dashboard hides its panels
    ready: bool
    ca: CaOut | None
    ca_error: str | None
    guard: GuardOut | None
    tunnels_open: int
    pcs_connected: int
    certificates: CertCounts
    refused_24h: int
    addresses_24h: int
    top_refused: list[RefusedOut]
    blocked: list[BlockOut]
    never_block: list[str]
    rules: RulesOut
    can_unblock: bool
    can_edit_never_block: bool


@router.get("/door/status", response_model=DoorStatusOut)
def door_status(request: Request, db: DbDep, user: ViewDep) -> DoorStatusOut:
    data: dict[str, Any] = door.status(db, _rt(request))
    return DoorStatusOut(
        **data,
        can_unblock=has_permission(user, "firewall.control"),
        can_edit_never_block=user.role == "super_admin",
    )


class DoorSettingsOut(BaseModel):
    enabled: bool


class DoorSettingsIn(BaseModel):
    enabled: bool


@router.get("/door/settings", response_model=DoorSettingsOut)
def door_settings(db: DbDep, user: SuperAdminDep) -> DoorSettingsOut:
    return DoorSettingsOut(enabled=door.enabled(db))


@router.patch("/door/settings", response_model=DoorSettingsOut)
def update_door_settings(body: DoorSettingsIn, request: Request, db: DbDep, user: SuperAdminStepUpDep) -> DoorSettingsOut:
    """Switch the outside door on or off (super admins, after "Confirm it's you"). Off: PCs get no certificate or
    tunnel, open tunnels end, nothing new is counted, blocked or alerted, and open door alerts close."""
    before = door.set_enabled(db, _rt(request), body.enabled, user)
    if before != body.enabled:
        audit.record(
            db, request, user, "door.settings", detail={"enabled": {"from": before, "to": body.enabled}}, commit=False
        )
    db.commit()
    return DoorSettingsOut(enabled=door.enabled(db))


class CertOut(BaseModel):
    id: int
    serial: str
    fingerprint: str
    hostname: str
    device_id: int | None
    key_type: str
    state: Literal["active", "expired", "revoked"]
    issued_at: Ts
    not_after: Ts
    renew_from: Ts
    revoked_at: Ts | None
    revoked_by: str | None
    revoked_reason: str | None
    last_used_at: Ts | None
    last_ip: str | None
    uses: int


@router.get("/door/certificates", response_model=list[CertOut])
def door_certificates(
    db: DbDep, user: ViewDep, scope: ScopeDep, state: Literal["active", "revoked", "all"] = "active"
) -> list[CertOut]:
    rows = door.certificates(db, state=state)
    if not scope.all:
        ids = {r["device_id"] for r in rows if r["device_id"] is not None}
        devices = {
            d.id: d for d in db.scalars(select(Device).options(selectinload(Device.room)).where(Device.id.in_(ids)))
        }
        rows = [r for r in rows if r["device_id"] in devices and scope.sees_device(devices[r["device_id"]])]
    return [CertOut(**r) for r in rows]


@router.delete("/door/blocks/{ip}", status_code=204)
def unblock(ip: str, request: Request, db: DbDep, user: FirewallControlDep) -> None:
    check_step_up(request, user)
    addr = door.clean_ip(ip)
    if addr is None:
        raise ApiError(422, "validation_error", "Not an IP address")
    if not door.unblock(db, _rt(request), addr, by=user.username):
        raise not_found("Block")
    audit.record(db, request, user, "door.unblock", detail={"ip": addr}, commit=False)
    db.commit()


class NeverBlockIn(BaseModel):
    addresses: list[str] = Field(default_factory=list, max_length=100)


class NeverBlockOut(BaseModel):
    addresses: list[str]


@router.put("/door/never-block", response_model=NeverBlockOut)
def put_never_block(body: NeverBlockIn, request: Request, db: DbDep, user: SuperAdminStepUpDep) -> NeverBlockOut:
    before = door.never_block(db)
    try:
        saved = door.set_never_block(db, body.addresses, user.username)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from exc
    audit.record(db, request, user, "door.never_block", detail={"from": before, "to": saved}, commit=False)
    db.commit()
    return NeverBlockOut(addresses=saved)


# ---------------------------------------------------------------------------------------------- per device


def _device(db: Session, scope: Scope, device_id: int, *, manage: bool) -> Device:
    d = db.scalars(select(Device).options(selectinload(Device.room)).where(Device.id == device_id)).one_or_none()
    if d is None or not scope.sees_device(d):
        raise not_found("Device")
    if manage and not scope.manages_device(d):
        raise forbidden("This device is outside the rooms you can manage")
    return d


class DeviceDoorOut(BaseModel):
    enabled: bool = True  # false: the device page hides the outside door card
    state: Literal["none", "active", "expired", "revoked", "revoked_auto"]
    blocked: bool
    blocked_at: Ts | None
    blocked_by: str | None
    blocked_reason: str | None
    last_used_at: Ts | None
    last_ip: str | None
    tunnels_open: int
    certificates: list[CertOut]
    can_revoke: bool
    can_allow: bool


def _device_out(db: Session, request: Request, user: User, scope: Scope, d: Device) -> DeviceDoorOut:
    data = door.device_door(db, d)
    rt = _rt(request)
    ids = {c["id"] for c in data["certificates"]}
    data["tunnels_open"] = sum(1 for t in rt.open_tunnels() if t.cert_id in ids)
    return DeviceDoorOut(
        enabled=door.enabled(db),
        **data,
        can_revoke=has_permission(user, "devices.manage") and scope.manages_device(d),
        can_allow=user.role == "super_admin",
    )


@router.get("/devices/{device_id}/door", response_model=DeviceDoorOut)
def device_door(device_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> DeviceDoorOut:
    if not has_permission(user, "devices.view"):
        raise forbidden("Missing permission: devices.view")
    return _device_out(db, request, user, scope, _device(db, scope, device_id, manage=False))


class RevokeIn(BaseModel):
    reason: str = Field(default="", max_length=200)


@router.post("/devices/{device_id}/door/revoke", response_model=DeviceDoorOut)
def revoke(
    device_id: int, body: RevokeIn, request: Request, db: DbDep, user: UserDep, scope: ScopeDep
) -> DeviceDoorOut:
    """Cuts the PC off from the outside door at once (lost or stolen laptop, staff leaving...). Fast on purpose: no
    "confirm it's you" (it only takes access away); allowing it again needs a super admin who confirms."""
    if not has_permission(user, "devices.manage"):
        raise forbidden("Missing permission: devices.manage")
    d = _device(db, scope, device_id, manage=True)
    reason = body.reason.strip() or "Revoked by an admin"
    n = door.revoke_device(db, _rt(request), d, by=user.username, reason=reason)
    audit.record(db, request, user, "door.revoke", "device", d.id, {"certificates": n, "reason": reason}, commit=False)
    db.commit()
    return _device_out(db, request, user, scope, d)


@router.post("/devices/{device_id}/door/allow", response_model=DeviceDoorOut)
def allow(device_id: int, request: Request, db: DbDep, user: SuperAdminStepUpDep, scope: ScopeDep) -> DeviceDoorOut:
    d = _device(db, scope, device_id, manage=True)
    if not door.allow_device(db, d, by=user.username):
        raise ApiError(409, "not_revoked", "This PC's door access is not revoked")
    audit.record(db, request, user, "door.allow", "device", d.id, {}, commit=False)
    db.commit()
    return _device_out(db, request, user, scope, d)


__all__ = ["router"]
