"""A new PC's details at once (docs/live-updates.md, "Details at registration").

Without this, a PC that Orbit Setup has just installed shows up on Pending only when Zabbix has its host and the first
orbit.inventory value (the item runs every 5 minutes, at a moment Zabbix spreads by item), plus up to a minute for the
host sync: a few minutes in all. Right after the install, the PC's live task (Windows: agent/updater/OrbitLive.ps1,
Linux: agent/linux/updater/orbit_live.py) runs the same two collectors (orbit.inventory and orbit.ips) and pushes their
JSON: POST /api/agent/push {device_key, kinds: ["details"], details: {inventory, ips}} (routers/live.py).

A push only ever touches its own device (security review D1, audit of 14 Oct 2026):
- It updates the device its own update identity owns (routers/agent_updates.py _status_row, never claimed here), or
  creates the one Pending device Orbit Setup enrolled for it: an enrollment for this key sent with this identity
  (Setup's enroll checked the install code, or the code switch was off: app/setup.py), with an identity no other device
  has. Anything else: 403 / 404 / 409, failures counted apart (agent_limits.count_failures, a "details:" bucket).
- The inventory must name that device's key exactly (the device's own key, or the enrollment's), and no other device may
  have that key in any spelling (letter case, the installer's clean-up): 409 key_in_use. So the sync below can only find
  this one device.
- It never follows a Zabbix host, claims, merges or opens an identity claim: nothing binds it to a host (a new PC gets
  its host when the host's own inventory names its key; then the sync drops the host's "ZABBIX-<name>" placeholder,
  see drop_placeholders); a MeshCentral node id another device has, or that differs from the device's own, is left out;
  an OS family that differs from the device's is not applied ("known"); and a guard refuses the whole push (409) if the
  sync would still add an identity claim or event, or change any other device.
- From the outside entrance (port 8444), at most OUTSIDE_NEW_PER_SOURCE new devices per source address and
  OUTSIDE_NEW_TOTAL in all per hour; past that 429 and one summarised alert (rule device.pending_flood).
- Only while Orbit has no inventory for the device (else "known": the sync keeps it current). A few pushes per PC per
  hour (the agent sends one after its install or update).

Applied through the Zabbix host sync itself (providers/zabbix.py sync_hosts), with a stand-in for the Zabbix client
that returns this one PC's pushed values: the same parsing (map_inventory), new-device rules, hardware change events,
type guess, networks and Setup enrollment. The stand-in host id is never stored.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from typing import Any

from fastapi import Request
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import alerts, entrance
from . import linux as linux_os
from .agent_limits import count_failures
from .agent_updates import find_device
from .audit import client_ip
from .device_identity import COPIED_EVENT, OS_EVENT, identity_owner, mesh_owner, same_key
from .errors import ApiError
from .models import Device, DeviceIdentityClaim, Enrollment, Event
from .setup import IDENTITY_EVENT, IDENTITY_IN_USE, device_identity, find_enrollment, identity_hash, same_identity
from .timeutil import utcnow

log = logging.getLogger("orbit.agent_details")

# Never a real Zabbix host id (those are numbers): what sync_hosts binds a pushed PC to for one run, set back to None
# before the commit.
PUSH_HOST_ID = "orbit-push"
PLACEHOLDER_PREFIX = "ZABBIX-"
DETAILS_LIMIT = (6, 3600.0)  # details pushes per device key
DETAILS_GLOBAL_LIMIT = (120, 60.0)  # all details pushes together
OUTSIDE_NEW_PER_SOURCE = (5, 3600.0)  # new devices by push from one address through the outside entrance
OUTSIDE_NEW_TOTAL = (30, 3600.0)  # new devices by push through the outside entrance, all addresses together
FLOOD_RULE = "device.pending_flood"
MAX_INVENTORY_BYTES = 60_000  # like a Zabbix text value
OUTCOMES = ("created", "updated", "known", "waiting")
# Events that belong to an identity question: a push never raises one (it would be a push speaking for another device).
IDENTITY_EVENTS = ("duplicate_device", "mesh_link_changed", OS_EVENT, COPIED_EVENT, IDENTITY_EVENT)

UNKNOWN_IDENTITY = (
    "Orbit has no identity for this PC yet. Wait about 15 minutes after the installation (until its updater has "
    "checked in), then try again."
)
KEY_IN_USE = "Another device in Orbit has this device key (in another spelling): the details come through Zabbix."


class _PushedHost:
    """The Zabbix client as sync_hosts uses it, answering with one host: this PC and its pushed item values."""

    def __init__(self, hostid: str, host_name: str, values: dict[str, str]) -> None:
        self.hostid = hostid
        self.host_name = host_name
        self.values = values
        self.clock = str(int(utcnow().timestamp()))

    def host_get(self, **_kwargs: Any) -> list[dict[str, Any]]:
        # No Orbit OS template is known for a pushed host: os_family.settle then confirms nothing.
        return [{"hostid": self.hostid, "host": self.host_name, "name": self.host_name, "parentTemplates": []}]

    def item_get(self, **_kwargs: Any) -> list[dict[str, Any]]:
        return [
            {"itemid": f"push-{k}", "hostid": self.hostid, "key_": k, "lastvalue": v, "lastclock": self.clock}
            for k, v in self.values.items()
        ]


class _RefusedError(Exception):
    """The sync would have done more than fill in this push's own device."""


def _text(value: Any) -> str:
    return str(value or "").replace("\x00", "").strip()


def _inventory(details: dict[str, Any]) -> dict[str, Any]:
    inv = details.get("inventory")
    if not isinstance(inv, dict):
        raise ApiError(422, "validation_error", "details.inventory must be the orbit.inventory object")
    return inv


def item_values(inv: dict[str, Any], ips: Any) -> dict[str, str]:
    """The pushed orbit.inventory (+ orbit.ips) as item values (JSON text, like Zabbix keeps them)."""
    from .providers.zabbix import KEY_INVENTORY, KEY_IPS

    text = json.dumps(inv, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode("utf-8")) > MAX_INVENTORY_BYTES:
        raise ApiError(413, "too_large", "details.inventory is larger than a Zabbix value may be")
    values = {KEY_INVENTORY: text}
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


def drop_placeholders(db: Session, device: Device, host_id: str) -> int:
    """The sync just bound `host_id` to `device` because the host's own inventory names the device's key: a pending
    "ZABBIX-<name>" placeholder of the same host (made before that inventory came, while the PC's details came by
    push) is the same PC, so it goes (deleted with its few rows). Approved ones stay for an admin. Returns how many."""
    from .device_purge import purge_device

    if not host_id or host_id == PUSH_HOST_ID or device.device_key.startswith(PLACEHOLDER_PREFIX):
        return 0
    rows = db.scalars(
        select(Device).where(
            Device.zabbix_host_id == host_id,
            Device.id != device.id,
            Device.state == "pending",
            Device.discovered_by == "agent",
            Device.device_key.startswith(PLACEHOLDER_PREFIX),
        )
    ).all()
    for ph in rows:
        log.info("placeholder %s dropped: host %s is %s now", ph.device_key, host_id, device.device_key)
        purge_device(db, ph)
    return len(rows)


def _other_with_key(db: Session, key: str, exclude_id: int | None) -> bool:
    """Another device (any state) whose key is this one in any spelling (letter case, the installer's clean-up)."""
    rows = db.execute(select(Device.id, Device.device_key)).tuples()
    return any(did != exclude_id and same_key(k, key) for did, k in rows)


def _check(request: Request, db: Session, device_key: str, secret: str) -> tuple[Device | None, Enrollment | None]:
    """Who is pushing: (the device its identity owns, None) or (None, its Orbit Setup enrollment for a new PC).
    Raises ApiError 403 / 404 / 409 like the other agent routes."""
    from .routers.agent_updates import _status_row

    digest = identity_hash(secret)
    d = find_device(db, device_key)
    if d is not None:
        if d.discovered_by != "agent":
            raise ApiError(404, "unknown_device", "Orbit has no device with this key")
        if device_identity(db, d) is None:
            raise ApiError(403, "agent_identity_unknown", UNKNOWN_IDENTITY)
        _status_row(db, request, d, secret, claim=False)  # 403 agent_identity_mismatch, as for every push
        return d, None
    e = find_enrollment(db, device_key)
    if e is None or not same_identity(e.identity_hash, digest):
        raise ApiError(404, "unknown_device", "Orbit has no device with this key")
    if identity_owner(db, digest, e.device_key) is not None:
        raise ApiError(409, "identity_in_use", IDENTITY_IN_USE)
    return None, e


def _own_values_only(db: Session, d: Device | None, inv: dict[str, Any]) -> dict[str, Any] | None:
    """The inventory without what would be a claim about another device: a MeshCentral node id another device has (or
    that differs from the device's own) is left out. None when the OS family differs from the device's (nothing is
    applied then: a family change is the sync's question for an admin, never a push's)."""
    from . import os_family
    from .providers.zabbix import KEY_INVENTORY, map_inventory

    out = dict(inv)
    mesh = _text(out.get("mesh_node_id"))
    if mesh and (
        mesh_owner(db, mesh, d.id if d is not None else -1) is not None
        or (d is not None and d.mesh_node_id and d.mesh_node_id != mesh)
    ):
        out.pop("mesh_node_id", None)
    if d is not None:
        reported = os_family.reported_family(map_inventory({KEY_INVENTORY: {"lastvalue": json.dumps(out)}}))
        current = os_family.pinned_family(d) or linux_os.os_family(d.os)
        if reported is not None and current is not None and reported != current:
            return None
    return out


def _guard(db: Session, target_id: int | None) -> Any:
    """A before_flush check on this push's session: refuse an identity claim, an identity event, a change of any other
    device, or more than the one new device."""

    made: list[Device] = []  # the one new device of a "created" push, once the sync adds it

    def check(session: Session, _ctx: Any, _instances: Any) -> None:
        for obj in list(session.new) + list(session.dirty):
            if isinstance(obj, DeviceIdentityClaim):
                raise _RefusedError("an identity claim")
            if isinstance(obj, Event) and obj.kind in IDENTITY_EVENTS:
                raise _RefusedError(f"an identity event ({obj.kind})")
        for obj in session.new:
            if isinstance(obj, Device) and not any(obj is m for m in made):
                if target_id is not None or made:
                    raise _RefusedError("a second new device")
                made.append(obj)
        for obj in session.dirty:
            if (
                isinstance(obj, Device)
                and obj.id != target_id
                and not any(obj is m for m in made)
                and session.is_modified(obj)
            ):
                raise _RefusedError("another device")

    event.listen(db, "before_flush", check)
    return check


class _NewDeviceCounter:
    """New devices made by push through the outside entrance: per source address and in all, checked before counting."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def take(self, limits: list[tuple[str, int, float]]) -> int:
        """0 and counted when every bucket has room, else the seconds to wait (nothing counted)."""
        now = time.monotonic()
        with self._lock:
            wait = 0
            for key, limit, window in limits:
                q = self._hits.setdefault(key, deque())
                while q and now - q[0] >= window:
                    q.popleft()
                if len(q) >= limit:
                    wait = max(wait, int(window - (now - q[0])) + 1)
            if wait:
                return wait
            for key, _limit, _window in limits:
                self._hits[key].append(now)
            if len(self._hits) > 5000:
                self._hits = {k: q for k, q in self._hits.items() if q}
            return 0


def _outside_new_allowed(request: Request, db: Session) -> None:
    """The flood guard for new devices from the outside entrance (raises 429 after one summarised alert)."""
    if not entrance.is_outside(request):
        return
    counter = getattr(request.app.state, "details_new_counter", None)
    if counter is None:
        counter = _NewDeviceCounter()
        request.app.state.details_new_counter = counter
    source = client_ip(request) or "unknown"
    wait = counter.take([("outside:all", *OUTSIDE_NEW_TOTAL), (f"outside:{source}", *OUTSIDE_NEW_PER_SOURCE)])
    if not wait:
        return
    alerts.raise_alert(
        db,
        rule=FLOOD_RULE,
        key=FLOOD_RULE,
        severity="warning",
        title="Many new PCs asked to join from outside the office",
        summary=(
            f"More than {OUTSIDE_NEW_PER_SOURCE[0]} new PCs from one address, or {OUTSIDE_NEW_TOTAL[0]} in all, "
            f"within an hour came through the outside entrance (last from {source}). More are refused for now; "
            "check Pending and the install codes."
        ),
        detail={"source": source},
    )
    db.commit()
    raise ApiError(
        429, "too_many_requests", "Too many new PCs from outside the office; try later", {"Retry-After": str(wait)}
    )


def push(request: Request, device_key: str, details: dict[str, Any], secret: str) -> str:
    """POST /api/agent/push with kinds ["details"]. Returns created | updated | known | waiting."""
    from .providers.zabbix import sync_hosts

    with request.app.state.sessionmaker() as db:
        inv = _inventory(details)
        # Failures in their own bucket: a new PC asks a few times before Orbit Setup has enrolled it.
        with count_failures(request, f"details:{device_key}"):
            retired = db.scalar(select(Device).where(Device.device_key == device_key, Device.state == "retired"))
            if retired is not None and retired.discovered_by == "agent" and find_device(db, device_key) is None:
                # A retired PC comes back through Zabbix (the sync decides), never by a push. Its own identity only.
                from .routers.agent_updates import _status_row

                _status_row(db, request, retired, secret, claim=False)
                return "waiting"
            d, e = _check(request, db, device_key, secret)
            canonical = d.device_key if d is not None else e.device_key  # type: ignore[union-attr]
            if _text(inv.get("device_key")) != canonical:
                raise ApiError(422, "validation_error", "details.inventory must name exactly this PC's device key")
            if _other_with_key(db, canonical, d.id if d is not None else None):
                raise ApiError(409, "key_in_use", KEY_IN_USE)
        # The limits count only after the identity is verified (C21.7), in buckets of their own.
        lim = entrance.limiter(request, request.app.state.agent_limiter)
        wait = lim.hit("details:global", *DETAILS_GLOBAL_LIMIT) or lim.hit(f"details:{device_key}", *DETAILS_LIMIT)
        if wait:
            db.rollback()
            raise ApiError(429, "too_many_requests", "Too many pushes; try later", {"Retry-After": str(wait)})
        if d is not None and d.hardware:
            db.commit()  # the identity check's last IP
            return "known"  # its details came already; the sync keeps them current
        own = _own_values_only(db, d, inv)
        if own is None:
            db.commit()
            return "known"  # another OS family than the device has: the sync's question, never a push's
        values = item_values(own, details.get("ips"))
        if d is not None:
            hid, host_name, outcome, target = (d.zabbix_host_id or PUSH_HOST_ID), d.hostname, "updated", d.id
        else:
            host_name = _text(e.hostname)[:128] or _text(inv.get("hostname"))[:128]  # type: ignore[union-attr]
            if not host_name:
                return "waiting"
            _outside_new_allowed(request, db)
            # Never through a "ZABBIX-<name>" placeholder of the same name: the sync drops that one once the host's
            # own inventory names this key (drop_placeholders).
            hid, outcome, target = PUSH_HOST_ID, "created", None
        guard = _guard(db, target)
        try:
            sync_hosts(db, _PushedHost(hid, host_name, values), commit=False)
            _clear_stand_in(db)
            db.commit()
        except _RefusedError as exc:
            db.rollback()
            log.warning("details push by %s refused: the sync would have made %s", device_key, exc)
            raise ApiError(409, "identity_conflict", "These details would change another device; not used") from None
        except IntegrityError:
            # The Zabbix sync made this device in the same moment: its next run fills it in.
            db.rollback()
            return "waiting"
        finally:
            event.remove(db, "before_flush", guard)
    log.info("details pushed by %s (%s): %s", host_name, device_key, outcome)
    return outcome


def _clear_stand_in(db: Session) -> None:
    """The stand-in host id never reaches the database's committed state."""
    for d in db.scalars(select(Device).where(Device.zabbix_host_id == PUSH_HOST_ID)):
        d.zabbix_host_id = None
