"""Agentless "RDP-connected PC" devices, built from the session data of the RDP servers.

A branch PC that only uses the head office RDP servers does not need the Orbit agent to show up:
every RDP session carries the client's CLIENTNAME and IP. The live refresh turns each client it
cannot match to a known device into a Device with `type="rdp_client"` and `discovered_by="rdp"`.

Matching order for a session's client:
1. hostname, case-insensitive (also the first 15 characters, because CLIENTNAME is a NetBIOS name)
2. the client's own earlier record (device key `RDP-<NAME>`)
3. IP, only for agent/manual devices seen in the last 24 h, only for private IPs, and only when the
   IP is not shared by several client names in the same refresh (NAT would merge different PCs)

Where a new client goes is decided by `decide_placement` (naming rule first, then the "server
serves a branch" rule; see its docstring). Otherwise it waits under Pending with a note.

Presence: we can't know if such a PC is off, so it is "online" while it has an active or idle
session and "unknown" otherwise, never "offline". Internet is always unknown. Its "last seen" and
"last used" also follow the login history: a logon (or failed logon) on any machine whose source IP
is the PC's current address, when no other device has that address (`logon_seen_at`).

The client's address: the RDP client reports its own IP (often a network card the office can't
reach). The server's Remote Desktop and unlock logons carry the address the connection really came
from, so that one is preferred when it is safe (`client_ips`); the reported one is kept next to it.

When the agent is installed later and a device with the same hostname appears, the agent device
wins: session links move to it and the RDP-only record is retired (auto, so it may come back).
The same happens by address when the names differ but it is safe (`_ip_target`): one agent device
seen in the last 24 h has the record's private address, nothing else has it, and the record's
latest session came from it in that time.
While the agent device waits under Pending, the room the RDP-only record had is suggested
(`carried_rooms`); an admin still approves it.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from . import access_history
from .models import Branch, Device, Event, LogonEvent, RdpSession, Room
from .providers.base import DeviceLive, Provider
from .timeutil import as_utc, iso, utcnow

log = logging.getLogger("orbit.rdp_clients")

RDP_SOURCE = "rdp"
KEY_PREFIX = "RDP-"
NAMING_RULE = re.compile(r"^(?P<branch>[A-Z0-9]+)-(?P<room>[A-Z0-9]+)-")
IP_MATCH_WINDOW = timedelta(hours=24)
NETBIOS_LEN = 15
PRESENT_STATES = ("active", "idle")
PENDING_NOTE = "Seen as an RDP client"
LOGON_SEEN_WINDOW = timedelta(days=90)  # logons from an agentless PC's address older than this are not looked at
SERVER_RULE_WINDOW = timedelta(days=30)
GENERAL_ROOM_NAME = "general"
MULTI_BRANCH_KEY = "rdp_multi_branch"


def is_rdp_only(d: Device) -> bool:
    return d.discovered_by == RDP_SOURCE


def device_key_for(client_name: str) -> str:
    return (KEY_PREFIX + client_name.strip().upper())[:128]


def _info(d: Device) -> dict[str, Any]:
    hw = d.hardware if isinstance(d.hardware, dict) else {}
    info = hw.get("discovery")
    return dict(info) if isinstance(info, dict) else {}


def _set_info(d: Device, info: dict[str, Any]) -> None:
    hw = dict(d.hardware) if isinstance(d.hardware, dict) else {}
    hw["discovery"] = info
    d.hardware = hw  # new object so SQLAlchemy sees the change


def _ips_of(d: Device) -> set[str]:
    out = {d.primary_ip} if d.primary_ip else set()
    for i in d.ips or []:
        if isinstance(i, dict) and i.get("ip"):
            out.add(str(i["ip"]))
    return out


def _is_private(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return False


def usable_client_ip(ip: str | None) -> bool:
    """A private address of another machine: not loopback ("127.0.0.1" on a console logon), link-local or empty."""
    try:
        a = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return False
    return a.is_private and not (a.is_loopback or a.is_link_local or a.is_unspecified)


def same_pc_name(a: str | None, b: str | None) -> bool:
    """Host names equal, also when one is the 15-character NetBIOS form (CLIENTNAME) of the other."""
    if not a or not b:
        return False
    x, y = a.strip().upper(), b.strip().upper()
    return x == y or (x[:NETBIOS_LEN] == y[:NETBIOS_LEN] and NETBIOS_LEN in (len(x), len(y)))


def _is_open_scan_unknown(d: Device) -> bool:
    return d.discovered_by == "scan" and d.state == "pending"


def _name_keys(hostname: str) -> list[str]:
    up = hostname.strip().upper()
    return [up, up[:NETBIOS_LEN]] if len(up) > NETBIOS_LEN else [up]


def multi_branch(d: Device) -> bool:
    return bool(_info(d).get(MULTI_BRANCH_KEY))


def placement_note(d: Device) -> str | None:
    note = _info(d).get("placement_note")
    return str(note) if note else None


# ---- Placement: naming rule, then "server serves a branch" -------------------------------------


@dataclass
class Placement:
    room: Room | None  # approved in this room; None = stays pending
    rule: str  # "naming" | "server" | "general" | "none"
    note: str | None  # note for the device (pending reason, or the several-branches flag)
    multi_branch: bool = False
    branch_ids: list[int] = field(default_factory=list)  # branches of the servers it used, most used first
    server: Device | None = None  # the server whose rule decided


def rooms_by_code(db: Session) -> dict[tuple[str, str], Room]:
    rows = db.execute(select(Room, Branch.code, Room.code).join(Branch)).tuples().all()
    return {(b_code.upper(), r_code.upper()): r for r, b_code, r_code in rows}


def _general_room(db: Session, branch_id: int) -> Room | None:
    return db.scalar(
        select(Room)
        .where(Room.branch_id == branch_id, func.lower(Room.name) == GENERAL_ROOM_NAME)
        .order_by(Room.code, Room.id)
        .limit(1)
    )


def decide_placement(
    db: Session,
    name: str,
    device_id: int | None,
    now: datetime,
    rooms: dict[tuple[str, str], Room] | None = None,
) -> Placement:
    """Where an RDP client that has no room yet goes. Rules, in this order:

    1. **Naming rule**: the name looks like `BR1-R2-PC05` and branch BR1 has room R2 → approved there.
    2. **Server rule**: the RDP servers it used in the last 30 days (sessions open or ended in that
       window, matched by client name or device id) include servers that serve a branch
       (`Device.serves_branch_id`).
       - The branch with the most sessions wins; a tie goes to the branch used most recently.
       - Room: the `serves_room_id` of that branch's most used server that has one; else the
         branch's first room named "General"; else it stays **pending** with the note
         "Connects to <server> (serves <branch>) — choose a room".
       - Servers of two or more branches: flagged (`rdp_multi_branch` in hardware.discovery and a
         note), and still placed by the rule above.
    3. Nothing matches → pending, note "Seen as an RDP client".

    The caller only runs this for a device that has no room yet (first placement, still pending or
    unassigned). A device an admin has placed is never moved.
    """
    rooms = rooms if rooms is not None else rooms_by_code(db)
    m = NAMING_RULE.match(name.strip().upper())
    if m:
        room = rooms.get((m.group("branch"), m.group("room")))
        if room is not None:
            return Placement(room=room, rule="naming", note=None)

    db.flush()  # the session being processed right now counts too (the session factory has autoflush off)
    since = now - SERVER_RULE_WINDOW
    who = [func.upper(RdpSession.client_name) == name.strip().upper()]
    if device_id is not None:
        who.append(RdpSession.client_device_id == device_id)
    usage = db.execute(
        select(RdpSession.server_id, func.count(), func.max(RdpSession.logon_at))
        .where(or_(*who), or_(RdpSession.ended_at.is_(None), RdpSession.ended_at >= since))
        .group_by(RdpSession.server_id)
    ).all()
    per_server = {sid: (int(n), last) for sid, n, last in usage}
    servers = (
        list(
            db.scalars(
                select(Device).where(
                    Device.id.in_(list(per_server)),
                    Device.serves_branch_id.is_not(None),
                    Device.state != "retired",
                )
            ).all()
        )
        if per_server
        else []
    )
    if not servers:
        return Placement(room=None, rule="none", note=PENDING_NOTE)

    per_branch: dict[int, list[Device]] = {}
    for s in servers:
        assert s.serves_branch_id is not None
        per_branch.setdefault(s.serves_branch_id, []).append(s)

    def server_key(s: Device) -> tuple[int, datetime]:
        n, last = per_server[s.id]
        return (n, last)

    def branch_key(bid: int) -> tuple[int, datetime]:
        ss = per_branch[bid]
        return (sum(per_server[s.id][0] for s in ss), max(per_server[s.id][1] for s in ss))

    ranked = sorted(per_branch, key=branch_key, reverse=True)
    chosen = ranked[0]
    chosen_servers = sorted(per_branch[chosen], key=server_key, reverse=True)
    top = chosen_servers[0]
    branch = top.serves_branch
    branch_name = branch.name if branch is not None else f"branch {chosen}"
    multi = len(ranked) > 1
    flag = None
    if multi:
        parts = []
        for bid in ranked:
            b = per_branch[bid][0].serves_branch
            n = branch_key(bid)[0]
            parts.append(f"{b.name if b else bid} ({n} {'session' if n == 1 else 'sessions'})")
        flag = f"Uses RDP servers of several branches: {', '.join(parts)}"

    room: Room | None = None
    rule = "server"
    for s in chosen_servers:
        r = s.serves_room
        if r is not None and r.branch_id == chosen:
            room = r
            break
    if room is None:
        room = _general_room(db, chosen)
        rule = "general"
    if room is not None:
        note = f"{flag}; placed in {branch_name} (most used)" if flag else None
        return Placement(room, rule, note, multi, ranked, top)
    note = f"Connects to {top.hostname} (serves {branch_name}) — choose a room"
    if flag:
        note = f"{note}. {flag}"
    return Placement(None, "server", note, multi, ranked, top)


def serves_rule_candidates(db: Session, server: Device, now: datetime) -> list[Device]:
    """RDP clients of `server` (last 30 days) that have no room yet: pending, or approved without a room."""
    used = select(RdpSession.client_device_id).where(
        RdpSession.server_id == server.id,
        RdpSession.client_device_id.is_not(None),
        or_(RdpSession.ended_at.is_(None), RdpSession.ended_at >= now - SERVER_RULE_WINDOW),
    )
    return list(
        db.scalars(
            select(Device)
            .where(
                Device.id.in_(used),
                Device.type == "rdp_client",
                Device.state != "retired",
                or_(Device.state == "pending", Device.room_id.is_(None)),
            )
            .order_by(Device.hostname, Device.id)
        ).all()
    )


def place_client(d: Device, p: Placement, now: datetime) -> None:
    """Apply a placement to a client that has no room yet. Never call it for a device already placed."""
    auto_note = d.notes in (None, PENDING_NOTE) or d.notes == placement_note(d)
    if p.room is not None:
        d.state = "approved"
        d.room_id = p.room.id
        d.approved_at = d.approved_at or now
    if auto_note:
        d.notes = p.note
    apply_flags(d, p)


def apply_flags(d: Device, p: Placement) -> None:
    """Store the rule's result in hardware.discovery (branches used, several-branches flag, note)."""
    info = _info(d)
    info["rdp_branch_ids"] = list(p.branch_ids)
    info[MULTI_BRANCH_KEY] = p.multi_branch
    info["placement_note"] = p.note
    if p.server is not None:
        info["placed_via_server"] = p.server.hostname
    _set_info(d, info)


# ---- Presence --------------------------------------------------------------------------------


def _later(a: datetime | None, b: datetime | None) -> datetime | None:
    if a is None or b is None:
        return a or b
    return a if as_utc(a) >= as_utc(b) else b


def logon_seen_at(db: Session, devices: Sequence[Device]) -> dict[int, datetime]:
    """Agentless RDP-connected PCs: the latest logon or failed logon, on any machine, whose source IP is the PC's
    current address (e.g. a user unlocking their session on an RDP server from it), when it is not older than the
    PC's stored last_seen_at (the live refresh stores it there) and at most 90 days old. Only private addresses, and
    only when no other device has that address: then it is not clear whose logon it was. Agent devices never use
    this (their agent is the truth)."""
    by_ip: dict[str, list[Device]] = {}
    for d in devices:
        if is_rdp_only(d) and d.state != "retired" and d.id is not None and usable_client_ip(d.primary_ip):
            by_ip.setdefault(str(d.primary_ip).strip(), []).append(d)
    if not by_ip:
        return {}
    ips = list(by_ip)
    owners = dict(
        db.execute(
            select(Device.primary_ip, func.count())
            .where(Device.primary_ip.in_(ips), Device.state != "retired")
            .group_by(Device.primary_ip)
        )
        .tuples()
        .all()
    )
    wanted = {ip: ds[0] for ip, ds in by_ip.items() if len(ds) == 1 and owners.get(ip, 0) <= 1}
    if not wanted:
        return {}
    now = utcnow()
    since = now - LOGON_SEEN_WINDOW
    stored = [as_utc(d.last_seen_at) for d in wanted.values() if d.last_seen_at is not None]
    if len(stored) == len(wanted):
        since = max(since, min(stored))  # older logons can't matter (the index on `at` keeps this cheap)
    rows = db.execute(
        select(LogonEvent.source_ip, func.max(LogonEvent.at))
        .where(
            LogonEvent.source_ip.in_(list(wanted)),
            LogonEvent.event.in_(("logon", "failed")),
            LogonEvent.at >= since,
        )
        .group_by(LogonEvent.source_ip)
    ).tuples()
    out: dict[int, datetime] = {}
    for ip, at in rows:
        d = wanted.get(str(ip))
        if d is not None and at is not None and (d.last_seen_at is None or as_utc(at) >= as_utc(d.last_seen_at)):
            out[d.id] = min(as_utc(at), now)
    return out


def apply_presence(db: Session, devices: list[Device], live: dict[int, DeviceLive]) -> dict[int, DeviceLive]:
    """Replace the provider's live state of RDP-only devices with what their open sessions say.

    last_seen_at is the latest update of any active/idle open session (never older than the stored value):
    a session that goes on for days keeps the PC "last seen" now, not when the record was created. A newer logon
    from the PC's address (`logon_seen_at`) counts too, for last_seen_at and last_input_at ("last used"), but
    never makes the PC "online": only an open session does. The live refresh (live.update_devices) stores
    last_seen_at."""
    rdp_ids = [d.id for d in devices if is_rdp_only(d) and d.id is not None]
    if not rdp_ids:
        return live
    by_logon = logon_seen_at(db, devices)
    best: dict[int, RdpSession] = {}
    seen: dict[int, datetime] = {}
    for i in range(0, len(rdp_ids), 500):
        rows = db.scalars(
            select(RdpSession).where(
                RdpSession.ended_at.is_(None),
                RdpSession.client_device_id.in_(rdp_ids[i : i + 500]),
                RdpSession.state.in_(PRESENT_STATES),
            )
        ).all()
        for r in rows:
            assert r.client_device_id is not None
            cur = best.get(r.client_device_id)
            if cur is None or (r.state == "active", r.logon_at) > (cur.state == "active", cur.logon_at):
                best[r.client_device_id] = r
            latest = _later(seen.get(r.client_device_id), r.updated_at)
            if latest is not None:
                seen[r.client_device_id] = latest
    for d in devices:
        if not is_rdp_only(d):
            continue
        s = best.get(d.id)
        if d.state == "retired":
            live[d.id] = DeviceLive()
            continue
        logon = by_logon.get(d.id)
        if s is None:
            # Unknown, never offline: we can't tell. A logon from its address still says when it was last seen / used.
            live[d.id] = DeviceLive(last_seen_at=_later(d.last_seen_at, logon), last_input_at=logon)
            continue
        last_input = s.updated_at - timedelta(seconds=s.idle_seconds) if s.idle_seconds is not None else None
        live[d.id] = DeviceLive(
            online="online",
            internet="unknown",
            health="unknown",
            logged_in_user=s.username,
            last_input_at=_later(last_input, logon),
            last_seen_at=_later(_later(d.last_seen_at, seen.get(d.id)), logon),
        )
    return live


def fleet_live(db: Session, provider: Provider, devices: list[Device]) -> dict[int, DeviceLive]:
    """provider.device_live plus the RDP presence of agentless RDP clients, and MeshCentral's presence of PCs whose
    monitoring agent is silent (app/orbit_health.py). Use this everywhere."""
    from .orbit_health import mesh_presence

    return mesh_presence(db, devices, apply_presence(db, devices, provider.device_live(devices)))


# ---- Merge with agent devices ------------------------------------------------------------------


MERGED_BY_KEY = "merged_by"  # "ip" on a record merged by its address (merge_into_agents); the name needs no mark


def merge_into_agents(db: Session, now: datetime) -> int:
    """Retire RDP-only records whose PC now has a real (agent/manual) device: the same name, else the same address
    when that is safe (`_ip_target`; e.g. RDP client "manik" and the agent device DESKTOP-3M2L8UG both at
    192.168.5.246). Either way the session links move to the device, the record is auto-retired with
    `superseded_by`, and a pending device gets the record's room suggested (`carried_rooms`)."""
    rdp_devices = list(
        db.scalars(select(Device).where(Device.discovered_by == RDP_SOURCE, Device.state != "retired")).all()
    )
    if not rdp_devices:
        return 0
    others = list(
        db.scalars(
            select(Device).where(Device.discovered_by != RDP_SOURCE, Device.state != "retired").order_by(Device.id)
        ).all()
    )
    targets: dict[str, Device] = {}
    for d in others:
        if _is_open_scan_unknown(d):
            continue
        for k in _name_keys(d.hostname):
            targets.setdefault(k, d)
    holders: dict[str, list[Device]] = {}  # address -> every non-retired device that has it
    for d in [*others, *rdp_devices]:
        for ip in _ips_of(d):
            holders.setdefault(ip.strip(), []).append(d)
    merged = 0
    for r in rdp_devices:
        target = targets.get(r.hostname.strip().upper())
        by_ip = False
        if target is None:
            target = _ip_target(db, r, holders, now)
            by_ip = target is not None
        if target is None:
            continue
        # An RDP-only record is never merged into a server its own sessions are on (its sessions would then point
        # at their own server).
        if db.scalar(
            select(RdpSession.id).where(RdpSession.client_device_id == r.id, RdpSession.server_id == target.id).limit(1)
        ):
            continue
        db.execute(update(RdpSession).where(RdpSession.client_device_id == r.id).values(client_device_id=target.id))
        info = _info(r)
        info.update({"superseded_by": target.id, "auto_retired": True})
        if by_ip:
            info[MERGED_BY_KEY] = "ip"
        _set_info(r, info)
        r.state = "retired"
        r.retired_at = now
        access_history.record_auto(
            db,
            "retired",
            r,
            f"Merged into {target.alias or target.hostname}" + (" (the same address)" if by_ip else " (the same name)"),
        )
        merged += 1
        log.info(
            "RDP-only device %s merged into device %s%s", r.hostname, target.id, " (same address)" if by_ip else ""
        )
    return merged


def _ip_target(db: Session, r: Device, holders: dict[str, list[Device]], now: datetime) -> Device | None:
    """The agent/manual device an RDP-only record is the same PC as, by address, only when all of these hold:
    - the record's address is a private address of another machine (usable_client_ip);
    - exactly one other non-retired device has that address (any kind: a second one means NAT, a shared or reused
      address), and it is an agent/manual device (not an open scan find) seen within IP_MATCH_WINDOW;
    - the record's latest session is within IP_MATCH_WINDOW and came from that address (what the client reported,
      or the address the server's own logon for that session came from), so an old session from an address DHCP has
      since given to another PC never counts."""
    ip = (r.primary_ip or "").strip()
    if not usable_client_ip(ip):
        return None
    others = [d for d in holders.get(ip, []) if d.id != r.id]
    if len(others) != 1:
        return None
    target = others[0]
    since = now - IP_MATCH_WINDOW
    if is_rdp_only(target) or _is_open_scan_unknown(target):
        return None
    if target.last_seen_at is None or as_utc(target.last_seen_at) < since:
        return None
    latest = db.scalar(
        select(RdpSession)
        .where(RdpSession.client_device_id == r.id)
        .order_by(RdpSession.updated_at.desc(), RdpSession.logon_at.desc(), RdpSession.id.desc())
        .limit(1)
    )
    if latest is None:
        return None
    last = _later(latest.updated_at, latest.ended_at)
    if last is None or as_utc(last) < since:
        return None
    # The other device claiming the address is the point here, so the logon's address counts even though it does.
    seen_from = {(latest.client_ip or "").strip(), client_ips(db, [latest], now, check_claims=False)[0].ip}
    return target if ip in seen_from else None


def replaced_by(db: Session, device_ids: list[int]) -> dict[int, Device]:
    """Retired RDP-only records that were merged into another device: record id -> the device that replaced it
    (following superseded_by to the end, at most 5 steps). Links to the old record (e.g. its "New PC seen as an
    RDP client" event) lead to that device instead; the old record's page names it."""
    ids = sorted({i for i in device_ids if i is not None})
    if not ids:
        return {}
    rows = db.scalars(
        select(Device).where(Device.id.in_(ids), Device.discovered_by == RDP_SOURCE, Device.state == "retired")
    ).all()
    out: dict[int, Device] = {}
    for r in rows:
        cur, seen = r, {r.id}
        for _ in range(5):
            nxt = _info(cur).get("superseded_by")
            target = db.get(Device, nxt) if isinstance(nxt, int) and nxt not in seen else None
            if target is None:
                break
            seen.add(target.id)
            cur = target
            if target.state != "retired" or not is_rdp_only(target):
                break
        if cur is not r:
            out[r.id] = cur
    return out


def is_pending_note(d: Device) -> bool:
    """The device's notes are a placement rule's "waiting for a room" note (not an admin's own text)."""
    note = d.notes
    if not note or not (note == PENDING_NOTE or note == placement_note(d)):
        return False
    return note == PENDING_NOTE or "choose a room" in note


def drop_pending_note(d: Device) -> None:
    """Once an RDP-connected PC has a room, "Seen as an RDP client" / "… choose a room" is no longer true."""
    if is_rdp_only(d) and d.room_id is not None and is_pending_note(d):
        d.notes = None


def drop_pending_notes(db: Session) -> int:
    """drop_pending_note for every placed RDP-only device (the live refresh runs it; approvals call the one above)."""
    rows = db.scalars(
        select(Device).where(
            Device.discovered_by == RDP_SOURCE,
            Device.state == "approved",
            Device.room_id.is_not(None),
            Device.notes.is_not(None),
        )
    ).all()
    n = 0
    for d in rows:
        if is_pending_note(d):
            d.notes = None
            n += 1
    return n


def carried_rooms(db: Session, devices: list[Device]) -> dict[int, tuple[int, str]]:
    """Pending agent/manual devices that took over an RDP-only record an admin had placed in a room:
    device id -> (that room's id, placement note). Pending suggests the room; approval stays manual.

    The link is the retired record's `superseded_by` (set by merge_into_agents); the record keeps its room. Records
    merged by name have the device's name, records merged by address its address."""
    wanted = {d.id: d for d in devices if d.state == "pending" and d.room_id is None and not is_rdp_only(d)}
    if not wanted:
        return {}
    names = {k for d in wanted.values() for k in _name_keys(d.hostname)}
    ips = {ip for d in wanted.values() for ip in _ips_of(d)}
    rows = db.scalars(
        select(Device)
        .where(
            Device.discovered_by == RDP_SOURCE,
            Device.state == "retired",
            Device.room_id.is_not(None),
            or_(func.upper(Device.hostname).in_(names), Device.primary_ip.in_(ips)),
        )
        .order_by(Device.retired_at.desc(), Device.id.desc())
    ).all()
    out: dict[int, tuple[int, str]] = {}
    for r in rows:
        target = _info(r).get("superseded_by")
        if not isinstance(target, int) or target not in wanted or target in out or r.room is None:
            continue
        out[target] = (r.room.id, f"Was in {r.room.branch.name} → {r.room.name} as an RDP-connected PC")
    return out


# ---- Resolving session clients -------------------------------------------------------------------


class ClientResolver:
    """Maps a session's (client_name, client_ip) to a device, creating RDP-only devices as needed."""

    def __init__(self, db: Session, now: datetime, shared_ips: set[str]) -> None:
        self.db = db
        self.now = now
        self.shared_ips = shared_ips
        self.by_name: dict[str, Device] = {}
        self.by_ip: dict[str, Device] = {}
        self.blocked: set[str] = set()  # client names whose RDP record an admin retired
        self.created: list[Device] = []
        devices = list(db.scalars(select(Device).where(Device.state != "retired").order_by(Device.id)).all())
        # Agent/manual devices first, so they win over RDP-only records with the same name.
        for d in sorted(devices, key=lambda x: (is_rdp_only(x), x.id)):
            if _is_open_scan_unknown(d):
                continue
            for k in _name_keys(d.hostname):
                self.by_name.setdefault(k, d)
            if is_rdp_only(d):
                continue  # an RDP-only record's IP is only what a session said, not proof of identity
            if d.last_seen_at is not None and d.last_seen_at >= now - IP_MATCH_WINDOW:
                for ip in _ips_of(d):
                    self.by_ip.setdefault(ip, d)
        self.rooms = rooms_by_code(db)

    def resolve(self, client_name: str | None, client_ip: str | None, server: Device) -> Device | None:
        name = (client_name or "").strip()
        ip = (client_ip or "").strip() or None
        if not name:
            return None  # console session or no client data: nothing to identify
        key = name.upper()
        found = self.by_name.get(key)
        if found is not None:
            # A client name equal to the host's own is the host itself: no client device (never link a session to
            # its own server).
            return found if found.id != server.id else None
        if key in self.blocked:
            return None
        existing = self.db.scalar(select(Device).where(Device.device_key == device_key_for(name)))
        if existing is not None and existing.state != "retired":
            self.by_name[key] = existing
            return existing
        merged = self._merged_by_ip(existing)
        if merged is not None:
            # Merged by address: the name stays that device's, also when its address changes later (DHCP), like a
            # record merged by name, so the record doesn't come back.
            self.by_name[key] = merged
            return merged
        if ip and _is_private(ip) and ip not in self.shared_ips and ip in self.by_ip:
            by_ip = self.by_ip[ip]
            return by_ip if by_ip.id != server.id else None  # the host's own address: not a client
        if existing is not None and not _info(existing).get("auto_retired"):
            self.blocked.add(key)  # removed by an admin: stays hidden
            return None
        return self._create(name, ip, server, existing)

    def _merged_by_ip(self, record: Device | None) -> Device | None:
        """The device an auto-retired record was merged into by address (merge_into_agents), while it isn't retired."""
        if record is None:
            return None
        info = _info(record)
        target_id = info.get("superseded_by")
        if not info.get("auto_retired") or info.get(MERGED_BY_KEY) != "ip" or not isinstance(target_id, int):
            return None
        target = self.db.get(Device, target_id)
        return target if target is not None and target.state != "retired" else None

    def _create(self, name: str, ip: str | None, server: Device, revive: Device | None) -> Device:
        placement = decide_placement(self.db, name, revive.id if revive else None, self.now, self.rooms)
        room = placement.room
        d = revive or Device(
            device_key=device_key_for(name),
            serial=device_key_for(name),
            hostname=name[:128],
            type="rdp_client",
            discovered_by=RDP_SOURCE,
            created_at=self.now,
        )
        d.hostname = name[:128]
        d.state = "approved" if room is not None else "pending"
        d.room_id = room.id if room is not None else None
        d.approved_at = self.now if room is not None else None
        d.retired_at = None
        d.notes = placement.note
        d.last_seen_at = self.now
        d.primary_ip = ip
        d.ips = _rdp_ips(ip)
        info = {k: v for k, v in _info(d).items() if k not in ("auto_retired", "superseded_by", MERGED_BY_KEY)}
        info.update({"source": RDP_SOURCE, "first_seen_at": iso(self.now), "last_server": server.hostname})
        if ip:
            info["last_client_ip"] = ip
        _set_info(d, info)
        apply_flags(d, placement)
        if revive is None:
            self.db.add(d)
        self.db.flush()
        # Earlier sessions from this client (history, before it had a device) now point to it.
        self.db.execute(
            update(RdpSession)
            .where(RdpSession.client_device_id.is_(None), func.upper(RdpSession.client_name) == name.upper())
            .values(client_device_id=d.id)
        )
        # The access history: found (or back), and approved when the placement rule found its room.
        access_history.record_auto(
            self.db,
            "rejoined" if revive is not None else "found",
            d,
            f"Seen {'again ' if revive is not None else ''}as an RDP client on {server.hostname}",
            source_ip=ip,
        )
        if room is not None:
            rule = {"naming": "naming rule", "server": "the server's branch", "general": "the branch's general room"}
            via = rule.get(placement.rule, "placement rule")
            access_history.record_auto(self.db, "approved", d, f"{room.branch.name} → {room.name} ({via})")
        where = f" in {room.branch.name} → {room.name}" if room is not None else ", waiting for approval"
        if room is not None and placement.rule != "naming" and placement.server is not None:
            where += f" (via {placement.server.hostname})"
        label = f"{name} ({ip})" if ip else name
        self.db.add(
            Event(
                at=self.now,
                severity="info",
                kind="new_device",
                title=f"New PC seen as an RDP client: {label}{where}"[:255],
                device_id=d.id,
                room_id=d.room_id,
            )
        )
        self.by_name[name.upper()] = d
        self.created.append(d)
        log.info("RDP client %s added as a device (%s)", name, d.state)
        return d


def _rdp_ips(ip: str | None) -> list[dict[str, Any]]:
    if not ip:
        return []
    prefix = 32 if ":" not in ip else 128
    return [{"interface": "RDP client", "ip": ip, "prefix": prefix, "mac": "", "gateway": None, "dhcp": False}]


def note_session(d: Device, state: str, client_ip: str | None, server: Device, now: datetime) -> None:
    """Keep an RDP-only device's last seen time and last client IP up to date."""
    if not is_rdp_only(d) or state not in PRESENT_STATES:
        return
    d.last_seen_at = _later(d.last_seen_at, now)  # never backwards
    ip = (client_ip or "").strip() or None
    info = _info(d)
    if ip and ip != d.primary_ip:
        d.primary_ip = ip
        d.ips = _rdp_ips(ip)
    changed = False
    if ip and info.get("last_client_ip") != ip:
        info["last_client_ip"] = ip
        changed = True
    if info.get("last_server") != server.hostname:
        info["last_server"] = server.hostname
        changed = True
    if server.serves_branch_id is not None:
        branches = [int(b) for b in info.get("rdp_branch_ids") or []]
        if server.serves_branch_id not in branches:
            info["rdp_branch_ids"] = [*branches, server.serves_branch_id]
            changed = True
            if branches and not info.get(MULTI_BRANCH_KEY):
                info[MULTI_BRANCH_KEY] = True  # flag only; a placed device is never moved
                auto_note = d.notes in (None, PENDING_NOTE) or d.notes == info.get("placement_note")
                if d.state == "pending" and d.room_id is None and auto_note:
                    note = "Uses RDP servers of several branches — choose a room"
                    info["placement_note"] = note
                    d.notes = note
    if changed:
        _set_info(d, info)


# ---- The client's address ---------------------------------------------------------------------------------------
# The RDP client reports its own address (mstsc sends one of the PC's IPs), which can be a network card the office
# can't reach: DESKTOP-E7RVTJK reports 192.168.0.70 while the server sees its connections from 192.168.72.5. The
# server's Remote Desktop logons (type 10, also on every reconnect) and unlocks (type 7) carry the address the
# connection really came from.

CLIENT_IP_LOGON_TYPES = (7, 10)
LOGON_SLACK = timedelta(seconds=10)  # a session's logon time and its logon event are a moment apart
CLAIMING_SOURCES = ("agent", "manual")  # devices whose address is known, not only taken from a session


@dataclass(frozen=True)
class ClientIp:
    ip: str | None  # the address to show and to match the client PC by
    reported: str | None = None  # the client's own report, only when it differs from `ip`


def _session_end(s: RdpSession, now: datetime) -> datetime:
    return as_utc(s.ended_at) if s.ended_at is not None else now


def _same_windows_session(a: RdpSession, b: RdpSession) -> bool:
    return (
        a is b
        or (a.id is not None and a.id == b.id)
        or (a.server_id == b.server_id and a.session_id == b.session_id and as_utc(a.logon_at) == as_utc(b.logon_at))
    )


def client_ips(
    db: Session, sessions: Sequence[RdpSession], now: datetime | None = None, *, check_claims: bool = True
) -> list[ClientIp]:
    """The address of each session's client PC (same order as `sessions`).

    Preferred: the source IP of the latest Remote Desktop or unlock logon of the session's user on the session's
    server, between the session's logon and its end (or now). Used only when that is safe, else the reported IP:
    - never across users: only the session user's own logons count (several users can share one client address);
    - the user has no other session on that server in the same time (sessions from two PCs: whose logon was it?);
    - a private address that is not loopback / link-local;
    - no agent or manually added device with another name has that address (the logon came from another PC).
      check_claims=False skips this one (merge_into_agents: that other device is the one it checks the record
      against).
    The stored row keeps the reported IP; the live refresh matches client PCs by this one, and the API shows it
    with the reported one as `client_ip_reported`."""
    now = now or utcnow()
    out = [ClientIp((s.client_ip or "").strip() or None) for s in sessions]
    idx = [i for i, s in enumerate(sessions) if (s.client_name or "").strip() and s.username and s.server_id]
    if not idx:
        return out
    servers = {sessions[i].server_id for i in idx}
    users = {sessions[i].username.lower() for i in idx}
    start = min(as_utc(sessions[i].logon_at) for i in idx) - LOGON_SLACK
    end = max(_session_end(sessions[i], now) for i in idx)
    events: dict[tuple[int, str], list[tuple[datetime, str]]] = {}
    for dev, user, at, ip in db.execute(
        select(LogonEvent.device_id, LogonEvent.username, LogonEvent.at, LogonEvent.source_ip).where(
            LogonEvent.device_id.in_(servers),
            func.lower(LogonEvent.username).in_(users),
            LogonEvent.event == "logon",
            LogonEvent.logon_type.in_(CLIENT_IP_LOGON_TYPES),
            LogonEvent.source_ip.is_not(None),
            LogonEvent.at >= start,
            LogonEvent.at <= end,
        )
    ).tuples():
        if usable_client_ip(ip):
            events.setdefault((dev, user.lower()), []).append((as_utc(at), str(ip).strip()))
    if not events:
        return out
    # Every session of these users on these servers in that time: the given ones plus the stored ones.
    group: dict[tuple[int, str], list[RdpSession]] = {}
    stored = db.scalars(
        select(RdpSession).where(
            RdpSession.server_id.in_(servers),
            func.lower(RdpSession.username).in_(users),
            RdpSession.logon_at <= end,
            or_(RdpSession.ended_at.is_(None), RdpSession.ended_at >= start),
        )
    ).all()
    for s in [*(sessions[i] for i in idx), *stored]:
        key = (s.server_id, s.username.lower())
        known = group.setdefault(key, [])
        if not any(_same_windows_session(s, k) for k in known):
            known.append(s)
    picks: dict[int, str] = {}
    for i in idx:
        s = sessions[i]
        key = (s.server_id, s.username.lower())
        lo, hi = as_utc(s.logon_at) - LOGON_SLACK, _session_end(s, now)
        mine = [e for e in events.get(key, []) if lo <= e[0] <= hi]
        if not mine:
            continue
        others = [
            o
            for o in group.get(key, [])
            if not _same_windows_session(o, s) and as_utc(o.logon_at) < hi and _session_end(o, now) > lo
        ]
        if others:
            continue  # the user has another session there at the same time: keep what the client says
        picks[i] = max(mine)[1]
    if not picks:
        return out
    claimed: dict[str, list[str]] = {}
    if check_claims:
        for host, ip in db.execute(
            select(Device.hostname, Device.primary_ip).where(
                Device.primary_ip.in_(set(picks.values())),
                Device.state != "retired",
                Device.discovered_by.in_(CLAIMING_SOURCES),
            )
        ).tuples():
            claimed.setdefault(str(ip), []).append(host)
    for i, ip in picks.items():
        s = sessions[i]
        if any(not same_pc_name(host, s.client_name) for host in claimed.get(ip, [])):
            continue
        reported = out[i].ip
        if ip != reported:
            out[i] = ClientIp(ip, reported)
    return out
