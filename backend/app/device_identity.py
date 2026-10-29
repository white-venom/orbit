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
  `mesh_link_changed` event (warning) per device and node id, except in the one safe case auto_relink accepts (T7):
  the PC's own updater vouches for the new node with its update identity (it read it from the PC's registry at its
  authenticated check-in, or after a repair), MeshCentral lists that node in Orbit's device group, and the stored
  node is unknown to MeshCentral (or offline 7+ days while the new one is online; after a repair the admin asked
  for, any stored node that is not online). A node id seen only in the Zabbix report never re-links: a forged report
  through the device's own Zabbix host stays a claim. Never by name. One node belongs to one device at most (a
  unique index, 0028): take_node lets a retired device's link go first.
- An admin decides on the device page (POST /devices/{id}/identity): keep (ignore the claim for good), move
  (link the device to the other host: a real rename or reinstall) or accept_mesh (use the new node id).
- A report of another OS family (Windows <-> Linux) that nothing confirms is a claim of kind `os_family` with one
  critical event (app/os_family.py, security review C10): keep (pin the current family) or accept_os.

Known limit: an agent that uses the same Zabbix host *name* sends its data into the same Zabbix host, so Orbit
sees one host. The Zabbix PSK switch-over (only agents with the office key can connect) and the pinned
mesh_node_id limit that.

Copied PCs (lab bug L10: offices copy disk images, so a PC can carry another PC's Orbit identity):
- A second PC that reports through a device's own Zabbix host (the same Windows name) with another device key
  never overwrites the device: its facts become a claim (claim_key "<host id>#key=<its key>") with ONE
  `copied_pc` warning. "Use the new agent" (move) then takes over the new key (new hardware of the same PC);
  "Keep current" ignores it. A retired device just lets go of the host (the other PC lands on Pending).
- An update identity (update-id.txt) already bound to another device with another key is refused (409
  identity_in_use, routers/agent_updates.py and Orbit Setup's enroll) with one `copied_pc` warning.
- A MeshCentral node id that another device already uses is never linked by itself (a claim and a warning).
- A PC whose agent reports `copied_from` (agent 0.3.0+: its installed key is not its hardware) shows on Pending
  with "Copy of <original>? Its Orbit identity is being renewed"; the agent renews its identity by itself.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit
from .agent_updates import sanitize_key
from .errors import ApiError
from .models import AgentUpdateStatus, AuditLog, Device, DeviceIdentityClaim, Event, User
from .schemas import IdentityClaimOut
from .timeutil import as_utc, utcnow

KIND_HOST = "zabbix_host"
KIND_MESH = "mesh_node"
# The device reports another OS family than Orbit keeps (claim_key = the reported family; app/os_family.py, C10).
KIND_OS = "os_family"
OS_EVENT = "os_family_changed"
# "Possible copied PC" warnings (one per device and text, see note_copied_pc).
COPIED_EVENT = "copied_pc"
# claim_key of a second PC that reports through the device's own Zabbix host: "<host id>#key=<its device key>".
OTHER_KEY_MARK = "#key="
# A pending device follows a new Zabbix host with its key only when the old host was silent this long.
FOLLOW_AFTER_SILENT = timedelta(minutes=30)
# "Open RDP" targets: a new primary IP on these raises an info event.
RDP_TARGET_TYPES = ("server", "rdp_server", "shared_pc")


# ---- A unique Zabbix host name per PC (request 122) ----------------------------------------------------------------
# Two PCs with the same Windows name used to share one Zabbix host (HostnameItem=system.hostname). PC Helper (0.7+)
# names its Zabbix host "<Windows name>-<suffix>", suffix = the first 6 hex characters of SHA-256(device key, UTF-8),
# lower case (agent/installer/Install-Orbit.ps1 Get-OrbitZabbixHostName computes the same). The dashboard shows the
# plain Windows name. The PC's updater declares "zbx_unique" at its authenticated check-in (caps): only then does the
# Zabbix sync move an approved device to its new host by itself, and ignore the old plain-named one. A copied key
# alone can't: the check-in needs the PC's own update identity.
UNIQUE_CAP = "zbx_unique"
SUFFIX_LEN = 6


def name_suffix(device_key: str) -> str:
    return hashlib.sha256(device_key.encode("utf-8")).hexdigest()[:SUFFIX_LEN]


def unique_host_name(windows_name: str, device_key: str) -> str:
    return f"{windows_name.strip()[: 127 - SUFFIX_LEN]}-{name_suffix(device_key)}"


def has_suffix(host_name: str, device_key: str) -> bool:
    return host_name.lower().endswith("-" + name_suffix(device_key))


def plain_name(host_name: str, device_key: str) -> str:
    """The Windows name of a uniquely named Zabbix host ("PC-01-3fa9c1" -> "PC-01"); other names as they are."""
    if has_suffix(host_name, device_key) and len(host_name) > SUFFIX_LEN + 1:
        return host_name[: -(SUFFIX_LEN + 1)]
    return host_name


def vouched_unique_name(db: Session, device: Device, now: datetime | None = None) -> bool:
    """True when the PC's own updater declared the unique Zabbix name (caps "zbx_unique") at a check-in within
    VOUCH_FOR."""
    row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device.id))
    if row is None or row.last_check_at is None or UNIQUE_CAP not in {c.strip() for c in (row.caps or "").split(",")}:
        return False
    return (now or utcnow()) - as_utc(row.last_check_at) <= VOUCH_FOR


def vouched_host(db: Session, device: Device) -> str | None:
    """O75 #4: the exact Zabbix host name the PC's updater sent with its vouch (its agent config's "Hostname="), when it
    carries the device's own suffix; None for updaters that don't send it."""
    row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device.id))
    name = (row.zbx_host or "").strip() if row is not None else ""
    return name if name and has_suffix(name, device.device_key) else None


# Who closes claims by itself. Any other resolved_by is an admin's own choice (O75 #10).
AUTOMATIC_BY = ("Orbit", "Orbit (automatic)")


def admin_kept(db: Session, device: Device, host_id: str) -> bool:
    """O75 #10: an admin chose "Keep current" for this host's claim: the automatic move never overrides it."""
    claim = _claim(db, device, KIND_HOST, host_id)
    return claim is not None and claim.status == "ignored" and (claim.resolved_by or "") not in AUTOMATIC_BY


def unique_move(
    db: Session,
    device: Device,
    host_name: str,
    bound_name: str | None,
    now: datetime,
    *,
    host_id: str | None = None,
    seen: datetime | None = None,
    bound_seen: datetime | None = None,
) -> str | None:
    """For the Zabbix sync, when a host other than the device's own reports its key:
    "move": the new host has the device's unique name and the PC vouched for it: bind the device to it;
    "skip": the device already sits on its unique host and this is its old plain-named host (or another of its
    suffixed hosts with older data, or not the one the updater named): ignore it quietly;
    None: anything else (a claim for an admin, as before).
    O75: when both hosts carry the suffix (a PC renamed in Windows, then upgraded) only fresher data moves it (#3); an
    updater that names its host moves it to that host only (#4); an admin's "Keep current" for the host holds (#10)."""
    if not vouched_unique_name(db, device, now):
        return None
    key = device.device_key
    bound_unique = bool(bound_name and has_suffix(bound_name, key))
    if not has_suffix(host_name, key):
        return "skip" if bound_unique else None
    if host_id is not None and admin_kept(db, device, host_id):
        return None  # stays the admin's ignored claim (quiet)
    named = vouched_host(db, device)
    if named is not None:
        if host_name.lower() == named.lower():
            return "move"
        return "skip" if bound_unique else None
    if bound_unique and (seen is None or (bound_seen is not None and seen <= bound_seen)):
        return "skip"
    return "move"


def record_unique_move(
    db: Session, device: Device, old_name: str | None, new_name: str, old_host_id: str | None = None
) -> None:
    """The move event, and the old plain-named host written down as "ignored" (like an admin's "Use the new agent"):
    once the PC's vouch runs out (off overnight), that host's stale data must not open a new "Two agents" claim, and a
    keyless placeholder from it must not become a second, pending device (audit 22 Oct 2026, findings 1 and 2)."""
    if old_host_id:
        now = utcnow()
        old = _claim(db, device, KIND_HOST, old_host_id)
        if old is None:
            old = DeviceIdentityClaim(device_id=device.id, kind=KIND_HOST, claim_key=old_host_id, first_seen_at=now)
            old.zabbix_host_id = old_host_id
            old.host_name = (old_name or "")[:128] or None
            old.ips = []
            db.add(old)
        old.status, old.resolved_at, old.resolved_by, old.updated_at = "ignored", now, "Orbit", now
    db.add(
        Event(
            severity="info",
            kind="zabbix_host_renamed",
            title=f"{device.hostname}: monitoring moved from Zabbix host {old_name or '-'} to {new_name}"[:255],
            device_id=device.id,
            room_id=device.room_id,
        )
    )


def left_behind_host(db: Session, host_id: str) -> bool:
    """A Zabbix host a device left behind (its claim was ignored or accepted) and doesn't use now: its data never
    makes a new device (audit 22 Oct 2026, finding 2: the old plain-named host turned into a pending "ORBIT-LAB-05"
    once Zabbix stopped returning its inventory)."""
    rows = db.execute(
        select(Device.zabbix_host_id)
        .join(DeviceIdentityClaim, DeviceIdentityClaim.device_id == Device.id)
        .where(
            DeviceIdentityClaim.kind == KIND_HOST,
            DeviceIdentityClaim.claim_key == host_id,
            DeviceIdentityClaim.status.in_(("ignored", "accepted")),
        )
    ).all()
    return any(bound != host_id for (bound,) in rows)


# ---- The old plain-named host a PC left behind (live 23 Oct 2026) --------------------------------------------------
# After two PCs updated to PC Helper 0.7.3 their old plain-named Zabbix hosts (no data any more, so a placeholder key
# "ZABBIX-<name>") turned into new Pending devices that waited for a "first report" for hours: no ignored claim had
# been written for those hosts (left_behind_host saw nothing). Now the host is recognised by its name as well.
LEFTOVER_BY = "Orbit (automatic)"
# A left-behind host is switched off in Zabbix (never deleted) once it has sent nothing this long.
LEFTOVER_DISABLE_AFTER = timedelta(hours=1)


def leftover_owner(db: Session, host_id: str, host_name: str, host_names: dict[str, str]) -> Device | None:
    """The device (not retired) that left this Zabbix host behind when its monitoring moved to its unique host
    "<this name>-<its suffix>" (request 122): its hostname is this host's name and the host it uses now carries its own
    suffix. None for anything else (a new PC, or another PC that only shares the Windows name)."""
    name = host_name.strip().lower()
    if not name:
        return None
    rows = db.scalars(
        select(Device)
        .where(
            func.lower(Device.hostname) == name,
            Device.state != "retired",
            Device.zabbix_host_id.is_not(None),
            Device.zabbix_host_id != host_id,
        )
        .order_by(Device.id)
    ).all()
    for d in rows:
        if d.device_key.startswith("ZABBIX-"):
            continue
        bound = host_names.get(str(d.zabbix_host_id))
        if bound and has_suffix(bound, d.device_key) and plain_name(bound, d.device_key).lower() == name:
            return d
    return None


def mark_left_behind(db: Session, owner: Device, host_id: str, host_name: str, now: datetime) -> DeviceIdentityClaim:
    """The left-behind host written down on its device as "ignored" (as record_unique_move does), so later syncs and
    left_behind_host know it. Returns the claim; its first_seen_at is when Orbit first set the host aside."""
    claim = _claim(db, owner, KIND_HOST, host_id)
    if claim is None:
        claim = DeviceIdentityClaim(device_id=owner.id, kind=KIND_HOST, claim_key=host_id, first_seen_at=now)
        claim.zabbix_host_id = host_id
        claim.host_name = host_name[:128] or None
        claim.ips = []
        db.add(claim)
    if claim.status not in ("ignored", "accepted"):
        claim.status, claim.resolved_at, claim.resolved_by, claim.updated_at = "ignored", now, LEFTOVER_BY, now
    return claim


def leftover_reason(owner: Device, new_host_name: str | None) -> str:
    return f"leftover of {owner.hostname} after its Zabbix name moved to {new_host_name or 'its new host'}"[:255]


def retire_leftover(db: Session, device: Device, owner: Device, new_host_name: str | None, now: datetime) -> None:
    """A Pending device made from a left-behind host (like 732 / 733 on 23 Oct 2026) is retired by itself, with the
    reason in its access history and the audit log, so it leaves Pending."""
    from . import access_history

    reason = leftover_reason(owner, new_host_name)
    device.state, device.retired_at = "retired", now
    access_history.record_auto(db, "retired", device, note=f"Retired: {reason}"[:255])
    db.add(
        AuditLog(
            user_id=None,
            username=LEFTOVER_BY,
            action="device.retire",
            target_type="device",
            target_id=device.id,
            detail={"hostname": device.hostname, "reason": reason, "leftover_of": owner.id},
        )
    )


def settle_own_host_claims(db: Session, now: datetime | None = None) -> int:
    """Closes open "Two agents claim to be ..." claims about the Zabbix host the device already uses. They are left
    over when the new unique-named host (request 122) was seen a few minutes before the PC's updater vouched for it:
    the sync then raised a claim, and a minute later moved the device to that same host (22 Oct 2026, the 0.7.1
    rollout). A claim about a device's own host means nothing. Returns how many were closed."""
    now = now or utcnow()
    rows = list(
        db.scalars(
            select(DeviceIdentityClaim)
            .join(Device, Device.id == DeviceIdentityClaim.device_id)
            .where(
                DeviceIdentityClaim.kind == KIND_HOST,
                DeviceIdentityClaim.status == "open",
                DeviceIdentityClaim.claim_key == Device.zabbix_host_id,
            )
        )
    )
    for claim in rows:
        claim.status, claim.resolved_at, claim.resolved_by, claim.updated_at = "accepted", now, "Orbit", now
        device = db.get(Device, claim.device_id)
        if device is not None:
            db.add(
                Event(
                    severity="info",
                    kind="identity_settled",
                    title=f"{device.hostname}: the second agent was this PC under its new Zabbix name "
                    f"{claim.host_name or claim.claim_key}; closed by itself"[:255],
                    device_id=device.id,
                    room_id=device.room_id,
                )
            )
    return len(rows)


def settle_own_mesh_claims(db: Session, now: datetime | None = None) -> int:
    """O75 #9: closes open "remote control link changed" claims about the MeshCentral node the device already uses (it
    got that node another way: an admin, a repair, a re-link). Returns how many were closed."""
    now = now or utcnow()
    rows = list(
        db.scalars(
            select(DeviceIdentityClaim)
            .join(Device, Device.id == DeviceIdentityClaim.device_id)
            .where(
                DeviceIdentityClaim.kind == KIND_MESH,
                DeviceIdentityClaim.status == "open",
                DeviceIdentityClaim.claim_key == Device.mesh_node_id,
            )
        )
    )
    for claim in rows:
        claim.status, claim.resolved_at, claim.resolved_by, claim.updated_at = "accepted", now, "Orbit", now
    return len(rows)


# ---- A changed device key (O75 #8) ----------------------------------------------------------------------------
# A PC whose key changed (a new mainboard, a BIOS update that fixed a "Default string" serial) reports through a new
# Zabbix host with a key Orbit doesn't know. It used to become a silent second device on Pending. Now, when its MAC
# address or its real BIOS serial matches an approved PC Helper device, it is a claim on that device instead
# ("Use the new agent" takes the new key and host; "These are 2 different PCs" makes it its own device). The Windows
# name alone is not enough: two PCs may share it (request 122); the Duplicates page still shows those.
_PLACEHOLDER_SERIALS = ("", "default string", "to be filled by o.e.m.", "none", "n/a", "system serial number", "0")


def _real_serial(serial: str | None, key: str | None) -> str:
    s = (serial or "").strip().lower()
    return "" if s in _PLACEHOLDER_SERIALS or s == (key or "").strip().lower() else s


def changed_key_match(db: Session, inv: dict[str, Any], exclude_id: int | None = None) -> tuple[Device, str] | None:
    """The approved PC Helper device a new agent (an unknown key) looks like, and why ("same MAC address" / "same BIOS
    serial"); None when nothing points at one."""
    from .switches import norm_mac

    key = str(inv.get("device_key") or "")
    if not key:
        return None
    macs = {m for e in inv.get("ips") or [] if isinstance(e, dict) and (m := norm_mac(e.get("mac")))}
    serial = _real_serial(inv.get("serial"), key)
    if not macs and not serial:
        return None
    rows = db.scalars(
        select(Device)
        .where(Device.state == "approved", Device.discovered_by == "agent", Device.device_key != key)
        .order_by(Device.id)
    ).all()
    for d in rows:
        if d.id == exclude_id or d.device_key.startswith("ZABBIX-"):
            continue
        if serial and _real_serial(d.serial, d.device_key) == serial:
            return d, "same BIOS serial"
        own = {m for e in d.ips or [] if isinstance(e, dict) and (m := norm_mac(e.get("mac")))}
        if macs & own:
            return d, "same MAC address"
    return None


def retire_changed_key(db: Session, device: Device, owner: Device, why: str, now: datetime) -> None:
    """A Pending placeholder ("ZABBIX-<name>", made before the inventory came) whose key shows it is `owner` with a
    changed key leaves Pending by itself, with the reason in its access history and the audit log (O75 #8)."""
    from . import access_history

    reason = f"its new agent has the {why} of {owner.hostname} (a changed device key); see {owner.hostname}'s page"
    device.state, device.retired_at = "retired", now
    access_history.record_auto(db, "retired", device, note=f"Retired: {reason}"[:255])
    db.add(
        AuditLog(
            user_id=None,
            username=LEFTOVER_BY,
            action="device.retire",
            target_type="device",
            target_id=device.id,
            detail={"hostname": device.hostname, "reason": reason[:255], "changed_key_of": owner.id},
        )
    )


def drop_host_placeholders(db: Session, holder: Device, host_id: str | None, by: str = LEFTOVER_BY) -> list[str]:
    """The Pending "ZABBIX-<name>" placeholders made from `host_id` before its inventory came are `holder`, the same PC,
    once `holder` uses that host (live 24 Oct 2026: after "Use the new agent", PRIYANSHU-IT-da5169 stayed on Pending
    next to PRIYANSHU-IT). They go like agent_details.drop_placeholders (deleted, so they never come back), with one
    audit row each. Returns their names."""
    from .agent_details import PLACEHOLDER_PREFIX
    from .device_purge import purge_device

    if not host_id or holder.state == "retired" or holder.device_key.startswith(PLACEHOLDER_PREFIX):
        return []
    rows = db.scalars(
        select(Device).where(
            Device.zabbix_host_id == host_id,
            Device.id != holder.id,
            Device.state == "pending",
            Device.discovered_by == "agent",
            Device.device_key.startswith(PLACEHOLDER_PREFIX),
        )
    ).all()
    names: list[str] = []
    for ph in rows:
        names.append(ph.hostname)
        db.add(
            AuditLog(
                user_id=None,
                username=by,
                action="device.placeholder_dropped",
                target_type="device",
                target_id=holder.id,
                detail={
                    "hostname": ph.hostname,
                    "placeholder_id": ph.id,
                    "reason": f"its Zabbix host is {holder.hostname}'s now (the same PC)"[:255],
                },
            )
        )
        purge_device(db, ph)
    return names


def same_pc_as(db: Session, device: Device) -> Device | None:
    """The approved device that `device` (a Pending "ZABBIX-<name>" placeholder) already is: the one that uses the same
    Zabbix host. Approving the placeholder would put the PC in Orbit twice (live 26 Oct 2026: PRIYANSHU-IT-da5169)."""
    from .agent_details import PLACEHOLDER_PREFIX

    if not device.zabbix_host_id or not device.device_key.startswith(PLACEHOLDER_PREFIX):
        return None
    return db.scalar(
        select(Device)
        .where(
            Device.zabbix_host_id == device.zabbix_host_id,
            Device.id != device.id,
            Device.state == "approved",
            ~Device.device_key.startswith(PLACEHOLDER_PREFIX),
        )
        .order_by(Device.id)
        .limit(1)
    )


def settle_host_placeholders(db: Session) -> int:
    """Every approved device's host: its Pending placeholders go (drop_host_placeholders). Returns how many."""
    holders = db.scalars(
        select(Device).where(Device.state == "approved", Device.zabbix_host_id.is_not(None)).order_by(Device.id)
    ).all()
    return sum(len(drop_host_placeholders(db, d, d.zabbix_host_id)) for d in holders)


def record_changed_key(
    db: Session,
    device: Device,
    host_id: str,
    host_name: str,
    inv: dict[str, Any],
    seen: datetime | None,
    why: str,
) -> bool:
    """The new agent kept as a claim on `device` (claim_key "<host id>#key=<its key>", like record_other_hardware), with
    ONE warning per device and key. Nothing from it is used. True when the claim is new."""
    other_key = str(inv.get("device_key") or "")[:128]
    claim_key = f"{host_id}{OTHER_KEY_MARK}{other_key}"[:128]
    now = utcnow()
    claim, new = _open_or_reuse(db, device, _claim(db, device, KIND_HOST, claim_key), KIND_HOST, claim_key, now)
    claim.zabbix_host_id = host_id
    claim.host_name = host_name[:128]
    claim.bound_host_id = device.zabbix_host_id
    claim.bound_host_name = plain_name(host_name, other_key)[:128]  # the name a split device gets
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
        db.add(
            Event(
                severity="warning",
                kind="duplicate_device",
                title=(
                    f"Possible duplicate of {device.hostname}: a new agent ({host_name}) has the {why} but another "
                    "device key; nothing changes until an admin decides on its page"
                )[:255],
                device_id=device.id,
            )
        )
    db.flush()
    return new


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


def record_mesh_claim(
    db: Session,
    device: Device,
    mesh_node_id: str,
    host_id: str,
    host_name: str,
    *,
    copied_of: str | None = None,
    copied: bool = False,
) -> bool:
    """A different MeshCentral node id for a device that already has one (or one that another device already uses):
    kept as a claim, not applied. True when it is new (one warning event). copied_of: the other device that has this
    node id; copied: the reporting agent says this PC is a copy (orbit.inventory copied_from). Both make the event a
    "Possible copied PC" one, so nobody accepts the link of another PC by mistake."""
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
        if copied_of:
            title = (
                f"Possible copied PC: {device.hostname} reports the remote control link of {copied_of}; "
                "not used until an admin accepts it"
            )
        elif copied:
            title = (
                f"Possible copied PC: remote control link of {device.hostname} changed (reported by {host_name}); "
                "not used until an admin accepts it"
            )
        else:
            title = (
                f"Remote control link of {device.hostname} changed (reported by {host_name}); "
                "not used until an admin accepts it"
            )
        db.add(Event(severity="warning", kind="mesh_link_changed", title=title[:255], device_id=device.id))
    db.flush()
    return new


# ---- Safe automatic re-link of remote control (T7) ----------------------------------------------------------------

RELINK_EVENT = "mesh_relinked"
RELINK_BY = "Orbit (automatic)"
# The node id the PC's updater vouched for at its check-in counts this long.
VOUCH_FOR = timedelta(hours=2)
# The stored node counts as replaced when it has been offline with its last connection this old.
RELINK_OFFLINE_FOR = timedelta(days=7)


def vouched_node(db: Session, device: Device, now: datetime | None = None) -> str | None:
    """The MeshCentral node id the PC's own updater read from its registry and sent with its update identity
    (AgentUpdateStatus.mesh_node_id, routers/agent_updates.py check-in or the repair result) within VOUCH_FOR."""
    row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == device.id))
    if row is None or not row.mesh_node_id or row.mesh_node_at is None:
        return None
    if (now or utcnow()) - as_utc(row.mesh_node_at) > VOUCH_FOR:
        return None
    return row.mesh_node_id


def take_node(db: Session, device: Device, node_id: str) -> None:
    """Links `node_id` to `device`. A retired device that still holds it lets it go first (one node belongs to one
    device: the unique index of 0028). Callers check mesh_owner first: a device that is not retired never loses it."""
    others = db.scalars(select(Device).where(Device.mesh_node_id == node_id, Device.id != device.id)).all()
    for other in others:
        other.mesh_node_id = None
    if others:
        db.flush()
    device.mesh_node_id = node_id


def relink_reason(
    db: Session, device: Device, mesh_node_id: str, view: Any = None, *, repaired: bool = False
) -> str | None:
    """Why a node id the PC's updater vouches for may replace the stored one by itself, or None (then it stays the
    admin's decision):
    - MeshCentral lists the new node now (mesh_nodes holds only Orbit's device groups), no other device (not retired)
      uses it, and the admin did not choose "keep" (ignore) for this id before;
    - and the stored node is unknown to MeshCentral ("unknown"); or, right after a repair the admin asked for, it is
      not online ("repaired"); or it is offline with its last connection 7+ days old while the new one is online
      ("replaced"). MeshCentral's address of an agent is not used (behind the VirtualBox NAT all agents share one)."""
    from .remote_link import MeshView

    old = device.mesh_node_id
    key = mesh_node_id[:128]
    if not old or key == old:
        return None
    if mesh_owner(db, key, device.id) is not None:
        return None
    claim = _claim(db, device, KIND_MESH, key)
    if claim is not None and claim.status == "ignored":
        return None
    view = view or MeshView.load(db)
    if not view.listed(key):
        return None
    known = view.known(old)
    if known is False:
        return "unknown"
    if known is None:
        return None  # MeshCentral's list is not current: wait
    if repaired and not view.online(old):
        return "repaired"
    old_row, new_row = view.nodes.get(old), view.nodes.get(key)
    if old_row is not None and new_row is not None and not old_row.online and new_row.online:
        last = old_row.last_connect_at
        if last is not None and view.now - as_utc(last) >= RELINK_OFFLINE_FOR:
            return "replaced"
    return None


_RELINK_TEXT = {
    "unknown": "its old MeshCentral agent is unknown to MeshCentral",
    "repaired": "its MeshCentral agent was repaired",
    "replaced": "its old MeshCentral agent has been offline for over 7 days",
}


def auto_relink(
    db: Session,
    device: Device,
    mesh_node_id: str,
    source: str,
    *,
    copied: bool = False,
    view: Any = None,
    now: datetime | None = None,
) -> bool:
    """Accept a new MeshCentral node id by itself, only when the PC's own updater vouches for it (vouched_node: the
    node id came with the PC's update identity, not just with a Zabbix report anyone could forge) and relink_reason
    allows it. A copied PC never re-links by itself. True when linked: an open claim for this id is closed as accepted,
    one audit entry and one "Remote control re-linked" event."""
    from . import mesh_repair

    key = mesh_node_id[:128]
    if copied or vouched_node(db, device, now) != key:
        return False
    repaired = mesh_repair.repaired_node(db, device, now) == key
    why = relink_reason(db, device, key, view, repaired=repaired)
    if why is None:
        return False
    old = device.mesh_node_id
    stamp = utcnow()
    take_node(db, device, key)
    claim = _claim(db, device, KIND_MESH, key)
    if claim is not None and claim.status == "open":
        claim.status, claim.resolved_at, claim.resolved_by, claim.updated_at = "accepted", stamp, RELINK_BY, stamp
    db.add(
        Event(
            severity="info",
            kind=RELINK_EVENT,
            title=f"Remote control re-linked: {device.hostname} uses its new MeshCentral agent ({_RELINK_TEXT[why]})"[
                :255
            ],
            device_id=device.id,
        )
    )
    db.add(
        AuditLog(
            user_id=None,
            username=RELINK_BY,
            action="device.mesh_relink",
            target_type="device",
            target_id=device.id,
            detail={
                "hostname": device.hostname,
                "from_mesh_node_id": old,
                "to_mesh_node_id": key,
                "reason": why,
                "vouched_by": source[:128],
            },
        )
    )
    db.flush()
    return True


def relink_vouched(db: Session, view: Any = None, now: datetime | None = None) -> int:
    """After a MeshCentral sync: devices whose updater vouched for another node id (at its check-in, or after a
    repair) are linked to it as soon as MeshCentral lists it, by auto_relink's rules. Done repairs are finalised (they
    stop being looked at once linked, or after 24 hours). Returns how many devices were linked."""
    from . import mesh_repair
    from .remote_link import MeshView

    now = now or utcnow()
    view = view or MeshView.load(db, now)
    linked = 0
    rows = db.scalars(
        select(AgentUpdateStatus).where(
            AgentUpdateStatus.mesh_node_id.is_not(None), AgentUpdateStatus.mesh_node_at >= now - VOUCH_FOR
        )
    ).all()
    for row in rows:
        d = db.get(Device, row.device_id)
        if d is None or d.state == "retired" or not d.mesh_node_id or d.mesh_node_id == row.mesh_node_id:
            continue
        node = str(row.mesh_node_id)
        if auto_relink(db, d, node, "the PC's updater", copied=mesh_repair.copied(d), view=view, now=now):
            linked += 1
    mesh_repair.finalise(db, now)
    return linked


_OS_LABEL = {"windows": "Windows", "linux": "Linux"}


def record_os_claim(
    db: Session,
    device: Device,
    reported: str,
    kept: str,
    host_id: str,
    host_name: str,
    inv: dict[str, Any],
    reason: str,
) -> bool:
    """The device reports another OS family than Orbit keeps, and nothing confirms the change (app/os_family.py,
    security review C10). Nothing of the new family is used; ONE critical event per device and family. True when new."""
    now = utcnow()
    claim, new = _open_or_reuse(db, device, _claim(db, device, KIND_OS, reported), KIND_OS, reported, now)
    claim.zabbix_host_id = host_id
    claim.host_name = host_name[:128]
    claim.bound_host_id = device.zabbix_host_id
    claim.bound_host_name = _OS_LABEL.get(kept, kept)[:128]  # the family Orbit keeps
    if inv.get("agent_version"):
        claim.agent_version = str(inv["agent_version"])[:32]
    claim.updated_at = now
    if new:
        title = (
            f"{device.hostname} reports {_OS_LABEL.get(reported, reported)}, but Orbit keeps it as "
            f"{_OS_LABEL.get(kept, kept)} ({reason}); its {_OS_LABEL.get(kept, kept)} rules stay on until an admin "
            "decides on its page"
        )
        db.add(Event(severity="critical", kind=OS_EVENT, title=title[:255], device_id=device.id))
    db.flush()
    return new


# ---- Copied PCs (lab bug L10) ------------------------------------------------------------------------------------


def same_key(a: str | None, b: str | None) -> bool:
    """Two device keys of the same PC: equal after the installer's HostMetadata clean-up, ignoring case."""
    if not a or not b:
        return False
    return sanitize_key(a).lower() == sanitize_key(b).lower()


def other_hardware(device: Device, reported_key: str | None) -> bool:
    """True when a Zabbix host bound to `device` reports another real device key in orbit.inventory: another PC sends
    through this host (the same Windows name, e.g. a copied disk image). A placeholder key (ZABBIX-<host>, before the
    first inventory) is no identity yet."""
    if not reported_key or device.device_key.startswith("ZABBIX-"):
        return False
    return not same_key(device.device_key, reported_key)


def note_copied_pc(db: Session, device_id: int | None, title: str, *, since: datetime | None = None) -> bool:
    """One warning event "Possible copied PC: ..." per device and text: raised when it starts, not on every check-in
    or sync. With `since` (e.g. the device's last good check-in) a repeat after that time counts as new."""
    title = title[:255]
    q = select(Event.id).where(Event.kind == COPIED_EVENT, Event.title == title)
    q = q.where(Event.device_id == device_id) if device_id is not None else q.where(Event.device_id.is_(None))
    if since is not None:
        q = q.where(Event.at > since)
    if db.scalar(q.limit(1)) is not None:
        return False
    db.add(Event(severity="warning", kind=COPIED_EVENT, title=title, device_id=device_id))
    return True


def identity_owner(db: Session, digest: str, device_key: str, exclude_device_id: int | None = None) -> Device | None:
    """The other device (not retired) whose update identity (AgentUpdateStatus.secret_hash) is `digest`, when its key
    is not `device_key`: the PC that sends it is a copy of that device. None when the identity is free."""
    rows = db.scalars(
        select(Device)
        .join(AgentUpdateStatus, AgentUpdateStatus.device_id == Device.id)
        .where(AgentUpdateStatus.secret_hash == digest, Device.state != "retired")
        .order_by(Device.id)
    ).all()
    for d in rows:
        if d.id != exclude_device_id and not same_key(d.device_key, device_key):
            return d
    return None


def identity_in_use_title(hostname: str, other: Device) -> str:
    return f"Possible copied PC: {hostname} uses the Orbit identity of {other.alias or other.hostname}"


def mesh_owner(db: Session, mesh_node_id: str, exclude_device_id: int) -> Device | None:
    """Another device (not retired) that is already linked to this MeshCentral node id."""
    return db.scalar(
        select(Device)
        .where(Device.mesh_node_id == mesh_node_id, Device.id != exclude_device_id, Device.state != "retired")
        .order_by(Device.id)
        .limit(1)
    )


def record_other_hardware(
    db: Session, device: Device, host_id: str, host_name: str, inv: dict[str, Any], seen: datetime | None
) -> bool:
    """A second PC reports through the device's own Zabbix host with another device key (copied disk image with the
    same Windows name, or new hardware under the old disk). Nothing from it is used: its facts are kept as a claim
    and ONE "Possible copied PC" warning is raised per device and key. True when that claim is new."""
    other_key = str(inv.get("device_key") or "")[:128]
    claim_key = f"{host_id}{OTHER_KEY_MARK}{other_key}"[:128]
    now = utcnow()
    claim, new = _open_or_reuse(db, device, _claim(db, device, KIND_HOST, claim_key), KIND_HOST, claim_key, now)
    serial = str(inv.get("serial") or other_key)
    claim.zabbix_host_id = host_id
    claim.host_name = f"{host_name} (other hardware: {serial})"[:128]
    claim.bound_host_id = device.zabbix_host_id
    claim.bound_host_name = host_name[:128]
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
        db.add(
            Event(
                severity="warning",
                kind=COPIED_EVENT,
                title=(
                    f"Possible copied PC: a second PC reports as {host_name} (serial {serial}); Orbit keeps the data "
                    f"of {device.hostname} until an admin decides on its page"
                )[:255],
                device_id=device.id,
            )
        )
    db.flush()
    return new


def claimed_key(claim: DeviceIdentityClaim) -> str | None:
    """The other device key of a "second PC on the same host" claim (record_other_hardware), else None."""
    if claim.kind != KIND_HOST or OTHER_KEY_MARK not in claim.claim_key or len(claim.claim_key) >= 128:
        return None  # a cut claim_key (a very long key) cannot be taken over safely
    return claim.claim_key.split(OTHER_KEY_MARK, 1)[1] or None


COPY_NOTE = "Copy of {name}? Its Orbit identity is being renewed"
COPY_NOTE_RENEWED = "Copy of {name}? Its Orbit identity was renewed"


def copy_notes(db: Session, devices: Iterable[Device]) -> dict[int, str]:
    """Pending agent devices whose agent reports `copied_from` (hardware["copied_from"], agent 0.3.0+): device id ->
    the Pending page's note "Copy of <original>? ...". The original is looked up by its key (any state)."""
    found: dict[int, tuple[str, bool]] = {}
    for d in devices:
        hw = d.hardware if isinstance(d.hardware, dict) else {}
        src = hw.get("copied_from")
        if d.state == "pending" and d.discovered_by == "agent" and isinstance(src, str) and src.strip():
            found[d.id] = (src.strip(), bool(hw.get("identity_renewed")))
    if not found:
        return {}
    keys = {k for k, _ in found.values()}
    originals = {o.device_key: o for o in db.scalars(select(Device).where(Device.device_key.in_(keys)))}
    out: dict[int, str] = {}
    for dev_id, (src, renewed) in found.items():
        o = originals.get(src)
        name = (o.alias or o.hostname) if o is not None and o.id != dev_id else "another PC"
        out[dev_id] = (COPY_NOTE_RENEWED if renewed else COPY_NOTE).format(name=name)
    return out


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
            severity="critical" if c.kind in (KIND_HOST, KIND_OS) else "warning",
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
            os_family=c.claim_key if c.kind == KIND_OS else None,  # type: ignore[arg-type]
            current_os_family=_current_family(device) if c.kind == KIND_OS else None,
            # Request 122: a second PC on this device's own Zabbix host (another hardware key): "split" applies.
            second_pc=c.kind == KIND_HOST and (k := claimed_key(c)) is not None and not same_key(k, device.device_key),
        )
        for c in rows
    ]


def _current_family(device: Device) -> str | None:
    from .linux import family_of

    return family_of(device)


Action = Literal["keep", "move", "accept_mesh", "accept_os", "split"]
# Request 122: "These are 2 different PCs" made a separate device for the second PC; until it reports through its own
# Zabbix host (PC Helper with unique names) the sync never binds it to the host it shares (hardware.discovery key).
SPLIT_SHARED_HOST = "split_shared_host"


def pick_claim(db: Session, device: Device, action: Action, claim_id: int | None) -> DeviceIdentityClaim:
    """The open claim the admin's choice applies to: 409 when there is none, 422 when several fit."""
    kinds = {
        "keep": (KIND_HOST, KIND_MESH, KIND_OS),
        "move": (KIND_HOST,),
        "split": (KIND_HOST,),
        "accept_mesh": (KIND_MESH,),
        "accept_os": (KIND_OS,),
    }[action]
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


def _split(db: Session, device: Device, claim: DeviceIdentityClaim, user: User) -> int:
    """Request 122, "These are 2 different PCs": the second PC that reports through this device's Zabbix host with its
    own hardware key becomes its own device on Pending, from the facts the claim kept (address, agent version, its
    MeshCentral node when no device has it). This device keeps everything of its own. Returns the new device's id."""
    other_key = claimed_key(claim)
    if not other_key or same_key(other_key, device.device_key):
        raise ApiError(
            422,
            "not_a_second_pc",
            "This alert is not about a second PC on the same Zabbix host; use Keep or Use the new agent",
        )
    taken = db.scalar(select(Device).where(Device.device_key == other_key, Device.state != "retired").limit(1))
    if taken is not None:
        raise ApiError(409, "device_key_in_use", f"The other PC is already in Orbit as {taken.hostname}")
    name = (claim.bound_host_name or device.hostname)[:128]
    other = Device(
        device_key=other_key,
        serial=other_key,
        hostname=name,
        type=device.type if device.type in ("pc", "shared_pc", "rdp_client") else "pc",
        state="pending",
        discovered_by="agent",
        primary_ip=(claim.ips or [None])[0],
        agent_version=claim.agent_version,
        last_seen_at=claim.last_seen_at,
        # Held off the host only when it shares the device's own host; one on its own host (a changed-key claim, O75 #8)
        # is bound to it at the next sync.
        hardware={
            "discovery": {
                SPLIT_SHARED_HOST: claim.zabbix_host_id if claim.zabbix_host_id == device.zabbix_host_id else None,
                "split_from": device.id,
            }
        },
    )
    db.add(other)
    db.flush()
    if claim.mesh_node_id and mesh_owner(db, claim.mesh_node_id, other.id) is None:
        take_node(db, other, claim.mesh_node_id)
    db.add(
        Event(
            severity="info",
            kind="new_device",
            title=(f"New device waiting for approval: {name} (a second PC with the same name as {device.hostname})")[
                :255
            ],
            device_id=other.id,
        )
    )
    from . import access_history

    access_history.record(db, "found", device=other, actor=user.username, note=f"Split from {device.hostname}")
    return int(other.id)


def split_holds(device: Device, host_id: str) -> bool:
    """True while a split device must not take the Zabbix host it shares with the PC it was split from."""
    hw = device.hardware if isinstance(device.hardware, dict) else {}
    info = hw.get("discovery") if isinstance(hw.get("discovery"), dict) else {}
    return device.zabbix_host_id is None and str((info or {}).get(SPLIT_SHARED_HOST) or "") == str(host_id)


def _check_node_free(db: Session, device: Device, node_id: str) -> None:
    """409 when another device (not retired) already uses this MeshCentral node: one node, one device."""
    owner = mesh_owner(db, node_id, device.id)
    if owner is not None:
        raise ApiError(
            409,
            "mesh_node_in_use",
            f"Another device in Orbit ({owner.alias or owner.hostname}) uses this remote-control link. Retire it, or "
            "keep the current link.",
        )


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
    if claim.kind == KIND_OS:
        # app/os_family.py: the admin's choice is pinned, so later reports can't change the family by themselves.
        from .linux import family_of
        from .os_family import pin

        kept = family_of(device)
        family = claim.claim_key if action == "accept_os" else kept
        detail["os_family"] = {"from": kept, "to": family}
        if family in ("windows", "linux"):
            pin(device, family)  # type: ignore[arg-type]
        claim.status = "accepted" if action == "accept_os" else "ignored"
    elif action == "keep":
        claim.status = "ignored"
    elif action == "split":
        detail["split_device_id"] = _split(db, device, claim, user)
        claim.status = "ignored"  # this device keeps its own data; the other PC is its own device now
    elif action == "move":
        new_key = claimed_key(claim)
        if new_key is not None and not same_key(new_key, device.device_key):
            # A second PC on the device's own host (record_other_hardware): "use the new agent" means this device now
            # is that hardware (e.g. a new mainboard under the old disk). Its key must not belong to another device.
            taken = db.scalar(select(Device).where(Device.device_key == new_key, Device.id != device.id).limit(1))
            if taken is not None:
                raise ApiError(
                    409,
                    "device_key_in_use",
                    f"Another device in Orbit ({taken.hostname}) already has this hardware. Retire or remove it first.",
                )
            detail["from_device_key"] = device.device_key
            device.device_key = new_key
        old_host = device.zabbix_host_id
        detail["from_zabbix_host_id"] = old_host
        device.zabbix_host_id = claim.zabbix_host_id
        # The Pending placeholder made from the new host before its key arrived is this same PC: it goes now.
        dropped = drop_host_placeholders(db, device, claim.zabbix_host_id, by=user.username)
        if dropped:
            detail["dropped_placeholders"] = dropped
        if claim.ips:
            detail["from_primary_ip"] = device.primary_ip
            device.primary_ip = claim.ips[0]
        if claim.agent_version:
            device.agent_version = claim.agent_version
        if claim.mesh_node_id and claim.mesh_node_id != device.mesh_node_id:
            # The admin trusts this agent now, including its MeshCentral agent (unless another device has that one).
            _check_node_free(db, device, claim.mesh_node_id)
            detail["from_mesh_node_id"] = device.mesh_node_id
            take_node(db, device, claim.mesh_node_id)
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
        if claim.mesh_node_id:
            _check_node_free(db, device, claim.mesh_node_id)
            take_node(db, device, claim.mesh_node_id)
        else:
            device.mesh_node_id = None
        claim.status = "accepted"
    claim.resolved_at, claim.resolved_by, claim.updated_at = now, user.username, now
    audit.record(db, request, user, f"device.identity_{action}", "device", device.id, detail, commit=False)
    db.commit()
