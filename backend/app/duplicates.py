"""Likely duplicate device records (request 119): one PC known several times, e.g. PRIYANSHU-IT as a network-scan
entry, a Remote-Desktop-only entry and the PC Helper record. Records are grouped when they share:

- the Windows name (also its first 15 characters, the NetBIOS name an RDP client reports),
- a MAC address (orbit.inventory / discovery),
- the MeshCentral node id,
- an IP address, only when at least one of the two has no Orbit agent (scan, RDP-only, manual): two PCs with the
  agent can get the same address from DHCP over time, which says nothing.

Each group names the record to keep: the PC Helper (agent) record, approved before pending, then the newest. Read-only
here; Merge is a separate step."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .models import Device
from .rdp_clients import _ips_of, _name_keys
from .switches import device_macs

AGENTLESS = ("scan", "rdp", "manual")
# An address shared by more records than this is a gateway / NAT / terminal server, not one PC.
MAX_IP_HOLDERS = 3
KEEP_ORDER = {"agent": 0, "manual": 1, "scan": 2, "rdp": 3}


@dataclass
class Group:
    devices: list[Device]
    reasons: dict[int, set[str]] = field(default_factory=dict)  # device id -> why it is in the group
    keep_id: int = 0


def keep_rank(d: Device) -> tuple[int, int, int]:
    """Smaller is better: the agent record, approved, then the newest id."""
    return (KEEP_ORDER.get(d.discovered_by, 4), 0 if d.state == "approved" else 1, -int(d.id))


def find_groups(devices: list[Device]) -> list[Group]:
    live = [d for d in devices if d.state != "retired"]
    parent: dict[int, int] = {d.id: d.id for d in live}
    why: dict[int, set[str]] = {d.id: set() for d in live}

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(ids: list[int], reason: str) -> None:
        if len(ids) < 2:
            return
        for i in ids:
            why[i].add(reason)
        first = root(ids[0])
        for i in ids[1:]:
            parent[root(i)] = first

    by: dict[tuple[str, str], list[Device]] = {}
    for d in live:
        for k in {k for k in _name_keys(d.hostname or "") if k}:
            by.setdefault(("name", k), []).append(d)
        for m in device_macs(d):
            by.setdefault(("mac", m), []).append(d)
        if d.mesh_node_id:
            by.setdefault(("mesh", d.mesh_node_id), []).append(d)
        for ip in _ips_of(d):
            by.setdefault(("ip", ip.strip()), []).append(d)
    labels = {"name": "same name", "mac": "same MAC address", "mesh": "same MeshCentral node", "ip": "same IP address"}
    for (kind, _), ds in by.items():
        ids = list(dict.fromkeys(d.id for d in ds))
        if kind == "ip" and (len(ids) > MAX_IP_HOLDERS or not any(d.discovered_by in AGENTLESS for d in ds)):
            continue
        join(ids, labels[kind])

    members: dict[int, list[Device]] = {}
    for d in live:
        members.setdefault(root(d.id), []).append(d)
    groups = []
    for ds in members.values():
        if len(ds) < 2:
            continue
        ds.sort(key=keep_rank)
        groups.append(Group(devices=ds, reasons={d.id: why[d.id] for d in ds}, keep_id=ds[0].id))
    groups.sort(key=lambda g: (g.devices[0].hostname or "").upper())
    return groups


def group_out(g: Group) -> dict[str, Any]:
    return {
        "keep_id": g.keep_id,
        "devices": [
            {
                "id": d.id,
                "hostname": d.hostname,
                "state": d.state,
                "type": d.type,
                "discovered_by": d.discovered_by,
                "primary_ip": d.primary_ip,
                "last_seen_at": d.last_seen_at,
                "reasons": sorted(g.reasons.get(d.id, set())),
            }
            for d in g.devices
        ],
    }
