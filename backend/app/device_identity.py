"""Identity claims: another agent says it is an existing device (security review D1).

Orbit matches agents by `device_key` (BIOS serial / UUID / board serial / MAC). Staff can see the serial, so a
device on the LAN could register in Zabbix with a copied key. Before, the Zabbix sync then linked that second
host to the device and copied its IPs and MeshCentral link: "Open RDP" and remote control would go to the
other machine. Now (providers/zabbix.py, sync_hosts):

- An approved or retired device never moves to another Zabbix host by itself. A pending device follows a new
  host only when its old host has been silent for 30+ minutes (a reinstall).
- Otherwise the other host's facts are kept here as a claim (nothing is copied), with ONE `duplicate_device`
  event (critical) per device and host.
- `mesh_node_id` is set automatically only while it is empty. A different value is kept as a claim with one
  `mesh_link_changed` event (warning) per device and node id.
- An admin decides on the device page (POST /devices/{id}/identity): keep (ignore the claim for good), move
  (link the device to the other host: a real rename or reinstall) or accept_mesh (use the new node id).

Known limit: an agent that uses the same Zabbix host *name* sends its data into the same Zabbix host, so Orbit
sees one host. The Zabbix PSK switch-over (only agents with the office key can connect) and the pinned
mesh_node_id limit that.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit
from .errors import ApiError
from .models import Device, DeviceIdentityClaim, Event, User
from .schemas import IdentityClaimOut
from .timeutil import utcnow

KIND_HOST = "zabbix_host"
KIND_MESH = "mesh_node"
# A pending device follows a new Zabbix host with its key only when the old host was silent this long.
FOLLOW_AFTER_SILENT = timedelta(minutes=30)
# "Open RDP" targets: a new primary IP on these raises an info event.
RDP_TARGET_TYPES = ("server", "rdp_server", "shared_pc")


def _ipv4s(ips: list[dict[str, Any]] | None) -> list[str]:
    return [str(i["ip"])[:64] for i in ips or [] if isinstance(i, dict) and i.get("ip") and ":" not in str(i["ip"])][
        :16
    ]


def _claim(db: Session, device: Device, kind: str, key: str) -> DeviceIdentityClaim | None:
    return db.scalar(
        select(DeviceIdentityClaim).where(
            DeviceIdentityClaim.device_id == device.id,
            DeviceIdentityClaim.kind == kind,
            DeviceIdentityClaim.claim_key == key,
        )
    )


def _open_or_reuse(
    db: Session, device: Device, claim: DeviceIdentityClaim | None, kind: str, key: str, now: datetime
) -> tuple[DeviceIdentityClaim, bool]:
    """The claim row to update, and whether it needs a new event: a new claim, or one that was accepted once
    and differs from the device again (e.g. the device was moved back). Ignored claims stay quiet."""
    if claim is None:
        claim = DeviceIdentityClaim(device_id=device.id, kind=kind, claim_key=key, status="open", first_seen_at=now)
        db.add(claim)
        return claim, True
    if claim.status == "accepted":
        claim.status, claim.resolved_at, claim.resolved_by, claim.first_seen_at = "open", None, None, now
        return claim, True
    return claim, False


def record_host_claim(
    db: Session,
    device: Device,
    host_id: str,
    host_name: str,
    bound_host_name: str | None,
    inv: dict[str, Any],
    seen: datetime | None,
) -> bool:
    """Keep what another Zabbix host (claiming this device's key) reports. True when it is a new claim
    (an event was raised). Repeated syncs only refresh the facts; an ignored claim stays quiet."""
    claim = _claim(db, device, KIND_HOST, host_id)
    now = utcnow()
    claim, new = _open_or_reuse(db, device, claim, KIND_HOST, host_id, now)
    claim.zabbix_host_id = host_id
    claim.host_name = host_name[:128]
    claim.bound_host_id = device.zabbix_host_id
    claim.bound_host_name = (bound_host_name or "")[:128] or None
    if "ips" in inv:
        claim.ips = _ipv4s(inv["ips"])
    if inv.get("agent_version"):
        claim.agent_version = str(inv["agent_version"])[:32]
    if inv.get("mesh_node_id"):
        claim.mesh_node_id = str(inv["mesh_node_id"])[:128]
    if seen is not None and (claim.last_seen_at is None or seen > claim.last_seen_at):
        claim.last_seen_at = seen
    claim.updated_at = now
    if new:
        bound = bound_host_name or f"Zabbix host {device.zabbix_host_id}"
        db.add(
            Event(
                severity="critical",
                kind="duplicate_device",
                title=f"Two agents claim to be {device.hostname}: {bound} and {host_name}"[:255],
                device_id=device.id,
            )
        )
    db.flush()
    return new


def record_mesh_claim(db: Session, device: Device, mesh_node_id: str, host_id: str, host_name: str) -> bool:
    """A different MeshCentral node id for a device that already has one: kept as a claim, not applied.
    True when it is new (one warning event)."""
    key = mesh_node_id[:128]
    now = utcnow()
    claim, new = _open_or_reuse(db, device, _claim(db, device, KIND_MESH, key), KIND_MESH, key, now)
    claim.mesh_node_id = key
    claim.zabbix_host_id = host_id
    claim.host_name = host_name[:128]
    claim.bound_host_id = device.zabbix_host_id
    claim.bound_host_name = host_name[:128]  # reported through the device's own host
    claim.updated_at = now
    if new:
        title = (
            f"Remote control link of {device.hostname} changed (reported by {host_name}); "
            "not used until an admin accepts it"
        )
        db.add(Event(severity="warning", kind="mesh_link_changed", title=title[:255], device_id=device.id))
    db.flush()
    return new


def primary_ip_event(db: Session, device: Device, old: str | None, new: str | None) -> None:
    """An "Open RDP" target got a new primary IP (DHCP, a new card): one info event per change."""
    if not old or not new or old == new or device.type not in RDP_TARGET_TYPES or device.state == "retired":
        return
    db.add(
        Event(
            severity="info",
            kind="ip_changed",
            title=f"{device.hostname}: IP changed from {old} to {new}"[:255],
            device_id=device.id,
        )
    )


# ---- Device page -----------------------------------------------------------------------------------------


def open_claims(db: Session, device: Device) -> list[IdentityClaimOut]:
    rows = db.scalars(
        select(DeviceIdentityClaim)
        .where(DeviceIdentityClaim.device_id == device.id, DeviceIdentityClaim.status == "open")
        .order_by(DeviceIdentityClaim.first_seen_at.desc(), DeviceIdentityClaim.id.desc())
    ).all()
    return [
        IdentityClaimOut(
            id=c.id,
            kind=c.kind,  # type: ignore[arg-type]
            severity="critical" if c.kind == KIND_HOST else "warning",
            host_id=c.zabbix_host_id,
            host_name=c.host_name,
            bound_host_id=c.bound_host_id,
            bound_host_name=c.bound_host_name,
            ips=list(c.ips or []),
            agent_version=c.agent_version,
            mesh_node_id=c.mesh_node_id,
            current_mesh_node_id=device.mesh_node_id,
            first_seen_at=c.first_seen_at,
            last_seen_at=c.last_seen_at,
        )
        for c in rows
    ]


Action = Literal["keep", "move", "accept_mesh"]


def pick_claim(db: Session, device: Device, action: Action, claim_id: int | None) -> DeviceIdentityClaim:
    """The open claim the admin's choice applies to: 409 when there is none, 422 when several fit."""
    kinds = {"keep": (KIND_HOST, KIND_MESH), "move": (KIND_HOST,), "accept_mesh": (KIND_MESH,)}[action]
    q = select(DeviceIdentityClaim).where(
        DeviceIdentityClaim.device_id == device.id,
        DeviceIdentityClaim.status == "open",
        DeviceIdentityClaim.kind.in_(kinds),
    )
    if claim_id is not None:
        q = q.where(DeviceIdentityClaim.id == claim_id)
    rows = db.scalars(q).all()
    if not rows:
        raise ApiError(409, "no_identity_claim", "There is no open identity alert for this choice")
    if len(rows) > 1:
        raise ApiError(422, "validation_error", "claim_id: several alerts are open; say which one")
    return rows[0]


def resolve(
    db: Session, request: Request, user: User, device: Device, action: Action, claim: DeviceIdentityClaim
) -> None:
    """An admin's decision on an identity claim (the caller checked devices.manage, scope and step-up)."""
    now = utcnow()
    detail: dict[str, Any] = {
        "hostname": device.hostname,
        "claim": {
            "id": claim.id,
            "kind": claim.kind,
            "zabbix_host_id": claim.zabbix_host_id,
            "host_name": claim.host_name,
            "ips": list(claim.ips or []),
            "mesh_node_id": claim.mesh_node_id,
        },
    }
    if action == "keep":
        claim.status = "ignored"
    elif action == "move":
        old_host = device.zabbix_host_id
        detail["from_zabbix_host_id"] = old_host
        device.zabbix_host_id = claim.zabbix_host_id
        if claim.ips:
            detail["from_primary_ip"] = device.primary_ip
            device.primary_ip = claim.ips[0]
        if claim.agent_version:
            device.agent_version = claim.agent_version
        if claim.mesh_node_id and claim.mesh_node_id != device.mesh_node_id:
            # The admin trusts this agent now, including its MeshCentral agent.
            detail["from_mesh_node_id"] = device.mesh_node_id
            device.mesh_node_id = claim.mesh_node_id
        if claim.last_seen_at and (device.last_seen_at is None or claim.last_seen_at > device.last_seen_at):
            device.last_seen_at = claim.last_seen_at
        claim.status = "accepted"
        if old_host and old_host != claim.zabbix_host_id:
            # The old host's leftover data (it stays in Zabbix until deleted there) must not raise new alerts.
            old = _claim(db, device, KIND_HOST, old_host)
            if old is None:
                old = DeviceIdentityClaim(device_id=device.id, kind=KIND_HOST, claim_key=old_host, first_seen_at=now)
                old.zabbix_host_id = old_host
                old.host_name = claim.bound_host_name
                old.ips = []
                db.add(old)
            old.status, old.resolved_at, old.resolved_by, old.updated_at = "ignored", now, user.username, now
    else:  # accept_mesh
        detail["from_mesh_node_id"] = device.mesh_node_id
        device.mesh_node_id = claim.mesh_node_id
        claim.status = "accepted"
    claim.resolved_at, claim.resolved_by, claim.updated_at = now, user.username, now
    audit.record(db, request, user, f"device.identity_{action}", "device", device.id, detail, commit=False)
    db.commit()
