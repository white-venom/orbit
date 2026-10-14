"""A new PC's details at once (docs/live-updates.md, "Details at registration").

Without this, a PC that Orbit Setup has just installed shows up on Pending only when Zabbix has its host and the first
orbit.inventory value (the item runs every 5 minutes, at a moment Zabbix spreads by item), plus up to a minute for the
host sync: a few minutes in all. Right after the install, the PC's live task (Windows: agent/updater/OrbitLive.ps1,
Linux: agent/linux/updater/orbit_live.py) runs the same two collectors (orbit.inventory and orbit.ips) and pushes their
JSON: POST /api/agent/push {device_key, kinds: ["details"], details: {inventory, ips}} (routers/live.py).

Who may push: the PC's update identity (Authorization: Orbit-Agent <id>), checked as strictly as every other push:
- a device Orbit knows: the identity it has (routers/agent_updates.py _status_row, never claimed here); a pending device
  with no identity yet only with the identity of its own Orbit Setup enrollment (which the sync's apply_pending then
  gives it, exactly as when the inventory comes through Zabbix);
- a PC Orbit doesn't know yet: only with an Orbit Setup enrollment for this key sent with this identity (Setup's enroll
  checked the install code, or the code switch was off: app/setup.py) and an identity no other device has. A PC without
  such an enrollment (a manual install) gets 404 and comes through Zabbix as before.
Failed checks are counted apart (agent_limits.count_failures, their own "details:" bucket), and a few pushes per PC per
hour are taken (the agent sends one after its install or update).

Applied through the Zabbix host sync itself (providers/zabbix.py sync_hosts), with a stand-in for the Zabbix client
that returns this one PC's pushed values: the same parsing (map_inventory), new-device rules, identity checks (the
device key, copied PCs, the MeshCentral node, the OS family), hardware change events, type guess, networks and Setup
enrollment. Only the PC's own values go in, and only while Orbit has no inventory for it yet (a device that has its
details is answered "known" and left to the sync). The stand-in host id is never stored: a PC without a Zabbix host
yet is bound when its host's own inventory names its key (the sync never binds by name; until then it doesn't add a
second "ZABBIX-<name>" device for that host, see pushed_twin). A PC whose Zabbix host is already on Pending without its
inventory ("ZABBIX-<name>") is filled in through that host, like the sync does when the inventory arrives.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import entrance
from .agent_limits import count_failures
from .agent_updates import find_device
from .device_identity import identity_owner, same_key
from .errors import ApiError
from .models import Device, DeviceIdentityClaim
from .setup import (
    IDENTITY_IN_USE,
    device_identity,
    enrollment_for,
    find_enrollment,
    identity_hash,
    same_identity,
)
from .timeutil import utcnow

log = logging.getLogger("orbit.agent_details")

# Never a real Zabbix host id (those are numbers): what sync_hosts binds a pushed PC to for one run, set back to None
# before the commit.
PUSH_HOST_ID = "orbit-push"
PLACEHOLDER_PREFIX = "ZABBIX-"
DETAILS_LIMIT = (6, 3600.0)  # details pushes per device key
DETAILS_GLOBAL_LIMIT = (120, 60.0)  # all details pushes together
MAX_INVENTORY_BYTES = 60_000  # like a Zabbix text value
OUTCOMES = ("created", "updated", "known", "waiting")

UNKNOWN_IDENTITY = (
    "Orbit has no identity for this PC yet. Wait about 15 minutes after the installation (until its updater has "
    "checked in), then try again."
)


class _PushedHost:
    """The Zabbix client as sync_hosts uses it, answering with one host: this PC and its pushed item values."""

    def __init__(self, hostid: str, host_name: str, values: dict[str, str]) -> None:
        self.hostid = hostid
        self.host_name = host_name
        self.values = values
        self.clock = str(int(utcnow().timestamp()))

    def host_get(self, **_kwargs: Any) -> list[dict[str, Any]]:
        # No Orbit OS template is known for a pushed host: os_family.settle then confirms nothing (the first family a
        # new device reports is taken; a later change stays a claim for an admin, as without a template).
        return [{"hostid": self.hostid, "host": self.host_name, "name": self.host_name, "parentTemplates": []}]

    def item_get(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [
            {"itemid": f"push-{k}", "hostid": self.hostid, "key_": k, "lastvalue": v, "lastclock": self.clock}
            for k, v in self.values.items()
        ]


def _text(value: Any) -> str:
    return str(value or "").replace("\x00", "").strip()


def item_values(details: dict[str, Any], device_key: str) -> dict[str, str]:
    """The pushed orbit.inventory (+ orbit.ips) as item values (JSON text, like Zabbix keeps them). The inventory must
    name the pushing device's key (raises ApiError 422 / 413)."""
    from .providers.zabbix import KEY_INVENTORY, KEY_IPS

    inv = details.get("inventory")
    if not isinstance(inv, dict):
        raise ApiError(422, "validation_error", "details.inventory must be the orbit.inventory object")
    reported = _text(inv.get("device_key"))
    if not reported or not same_key(reported, device_key):
        raise ApiError(422, "validation_error", "details.inventory is not this PC's (another device_key)")
    text = json.dumps(inv, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode("utf-8")) > MAX_INVENTORY_BYTES:
        raise ApiError(413, "too_large", "details.inventory is larger than a Zabbix value may be")
    values = {KEY_INVENTORY: text}
    ips = details.get("ips")
    if isinstance(ips, list):
        values[KEY_IPS] = json.dumps(ips, separators=(",", ":"), ensure_ascii=False)
    return values


def pushed_twin(db: Session, host_name: str) -> bool:
    """True when a pending device that came by push (no Zabbix host yet, a real key) has this host name: the Zabbix sync
    then doesn't add a "ZABBIX-<name>" placeholder for a host without inventory (it would be a second device for the
    same PC); the host is bound to that device when its own inventory names the key."""
    name = (host_name or "").strip().upper()
    if not name:
        return False
    q = select(Device.id).where(
        Device.state == "pending",
        Device.discovered_by == "agent",
        Device.zabbix_host_id.is_(None),
        func.upper(Device.hostname) == name,
        ~Device.device_key.startswith(PLACEHOLDER_PREFIX),
    )
    return db.scalar(q.limit(1)) is not None


def _placeholder(db: Session, host_name: str) -> Device | None:
    """The one pending "ZABBIX-<name>" device (its Zabbix host is known, its inventory not yet) for this host name."""
    name = (host_name or "").strip()
    if not name:
        return None
    rows = db.scalars(
        select(Device)
        .where(
            Device.state == "pending",
            Device.discovered_by == "agent",
            Device.zabbix_host_id.is_not(None),
            func.upper(Device.device_key) == (PLACEHOLDER_PREFIX + name).upper(),
        )
        .limit(2)
    ).all()
    return rows[0] if len(rows) == 1 else None


def _check(request: Request, db: Session, device_key: str, secret: str) -> tuple[Device | None, str]:
    """Who is pushing: (the device Orbit knows, or None for a new PC; its host name: the device's, or the one its
    Orbit Setup enrollment names). Raises ApiError 403 / 404 / 409 like the other agent routes."""
    from .routers.agent_updates import _status_row

    digest = identity_hash(secret)
    d = find_device(db, device_key)
    if d is not None:
        if d.discovered_by != "agent":
            raise ApiError(404, "unknown_device", "Orbit has no device with this key")
        if device_identity(db, d) is None:
            # Only the identity of this device's own Orbit Setup enrollment (apply_pending gives it to the device).
            e = enrollment_for(db, d)
            if d.state != "pending" or e is None or not same_identity(e.identity_hash, digest):
                raise ApiError(403, "agent_identity_unknown", UNKNOWN_IDENTITY)
        else:
            _status_row(db, request, d, secret, claim=False)  # 403 agent_identity_mismatch, as for every push
        return d, d.hostname
    e = find_enrollment(db, device_key)
    if e is None or not same_identity(e.identity_hash, digest):
        raise ApiError(404, "unknown_device", "Orbit has no device with this key")
    if identity_owner(db, digest, device_key) is not None:
        raise ApiError(409, "identity_in_use", IDENTITY_IN_USE)
    return None, _text(e.hostname)[:128]


def _clear_stand_in(db: Session) -> None:
    """The stand-in host id never reaches the database's committed state (nor a claim for an admin)."""
    for d in db.scalars(select(Device).where(Device.zabbix_host_id == PUSH_HOST_ID)):
        d.zabbix_host_id = None
    for c in db.scalars(
        select(DeviceIdentityClaim).where(
            (DeviceIdentityClaim.zabbix_host_id == PUSH_HOST_ID) | (DeviceIdentityClaim.bound_host_id == PUSH_HOST_ID)
        )
    ):
        if c.zabbix_host_id == PUSH_HOST_ID:
            c.zabbix_host_id = None
        if c.bound_host_id == PUSH_HOST_ID:
            c.bound_host_id = None


def push(request: Request, device_key: str, details: dict[str, Any], secret: str) -> str:
    """POST /api/agent/push with kinds ["details"]. Returns created | updated | known | waiting."""
    from .providers.zabbix import sync_hosts

    with request.app.state.sessionmaker() as db:
        # Failures in their own bucket: a new PC asks a few times before Orbit Setup has enrolled it.
        with count_failures(request, f"details:{device_key}"):
            retired = db.scalar(select(Device).where(Device.device_key == device_key, Device.state == "retired"))
            if retired is not None and retired.discovered_by == "agent" and find_device(db, device_key) is None:
                # A retired PC comes back through Zabbix (the sync decides), never by a push. Its own identity only.
                from .routers.agent_updates import _status_row

                _status_row(db, request, retired, secret, claim=False)
                return "waiting"
            d, enrolled_name = _check(request, db, device_key, secret)
        # The limits count only after the identity is verified (C21.7), in buckets of their own.
        lim = entrance.limiter(request, request.app.state.agent_limiter)
        wait = lim.hit("details:global", *DETAILS_GLOBAL_LIMIT) or lim.hit(f"details:{device_key}", *DETAILS_LIMIT)
        if wait:
            db.rollback()
            raise ApiError(429, "too_many_requests", "Too many pushes; try later", {"Retry-After": str(wait)})
        values = item_values(details, device_key)
        if d is not None and d.hardware:
            db.commit()  # the identity check's last IP
            return "known"  # its details came already; the sync keeps them current
        outcome = "updated"
        if d is not None:
            hid, host_name = (d.zabbix_host_id or PUSH_HOST_ID), d.hostname
        else:
            host_name = enrolled_name or _text(details["inventory"].get("hostname"))[:128]
            if not host_name:
                return "waiting"
            ph = _placeholder(db, host_name)
            if ph is not None:
                # Its Zabbix host is on Pending already, without its inventory: filled in through that host (the
                # sync's own "the inventory arrived" path gives the placeholder this key).
                hid, host_name = str(ph.zabbix_host_id), ph.hostname
            else:
                hid, outcome = PUSH_HOST_ID, "created"
        try:
            sync_hosts(db, _PushedHost(hid, host_name, values), commit=False)
            _clear_stand_in(db)
            db.commit()
        except IntegrityError:
            # The Zabbix sync made this device in the same moment: its next run fills it in.
            db.rollback()
            return "waiting"
    log.info("details pushed by %s (%s): %s", host_name, device_key, outcome)
    return outcome
