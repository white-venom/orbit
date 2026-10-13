"""The remote-control link of a device (T7): can a remote session, file explorer, screenshot or power action reach it
through MeshCentral now, and if not, why and what to do, in plain English.

States (link_state):
  ok             MeshCentral knows the node the device's own Orbit agent reported, and that agent is connected.
  offline        MeshCentral knows the node, but its agent isn't connected (the PC is off, or the agent stopped).
  unknown_node   The node id the device reported is not in MeshCentral (Orbit's device group): that MeshCentral agent
                 never connected to Orbit's MeshCentral, or was deleted there (DESKTOP-IM6BU2R, 13 Oct).
  no_mesh_agent  No MeshCentral agent on the PC (its Orbit agent reports none).
  other_server   The PC's MeshCentral agent belongs to another server or device group. Every MeshCentral-based tool
                 uses the same "Mesh Agent" service and registry key, so the PC reports that tool's node id.
  blocked        Microsoft Defender flagged the agent, its program file is gone, or its service is stopped / disabled.
  not_reported   An Orbit agent too old to report a MeshCentral id at all.

Agent 0.3.3+ reports `mesh_agent` in orbit.inventory (agent/collectors/MeshAgentStatus.ps1, kept as
Device.hardware["mesh_agent"] by app/pc_inventory.py): its service, program file, .msh server and group (a hash of
the group id, never the id), a TCP check of the server and a Defender detection. Without it (older agents, Linux) the
state comes from MeshCentral's device list (mesh_nodes) alone.

MeshCentral's list (MeshView): the MeshCentral sync (app/mesh/sync.py) sets mesh_nodes.updated_at on every node it
lists, so the newest updated_at is the last good sync and a node with an older one is no longer listed. A node is
"unknown" only while that list is current (FRESH_FOR): when MeshCentral can't be read, nothing is called unknown.

broken: remote control should work on this device but doesn't (the Devices filter "Remote control broken" and the
Alerts rule pc.remote_link, raised after an hour). antivirus: yes (a Defender detection), likely (the program file is
gone while its service is still installed), no (the PC's report shows no sign of it), unknown (no report).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .agent_updates import agent_version_of, parse_version, reported_versions
from .linux import is_linux
from .models import Device, DeviceIdentityClaim, MeshNode
from .remote import MESH_ID_AGENT, NO_REMOTE_TYPES
from .schemas import AntivirusCause, MeshAgentReportOut, RemoteLinkOut, RemoteLinkState
from .timeutil import as_utc, utcnow

MESH_HOST = "mesh.orbit"  # Orbit's own MeshCentral (infra/meshcentral/config.json settings.cert)
MESH_FOLDER = r"C:\Program Files\Mesh Agent"
# The first Windows agent whose updater can repair the MeshCentral agent (app/mesh_repair.py) and whose inventory
# reports mesh_agent.
REPAIR_AGENT = (0, 3, 3)
REPAIR_AGENT_TEXT = "0.3.3"
# MeshCentral's device list counts as current while its last good sync is this recent.
FRESH_FOR = timedelta(minutes=30)
# The nodes one sync round lists share its time (one commit); a node this much older was not in the last list.
LISTED_SLACK = timedelta(seconds=5)
BROKEN_STATES: tuple[RemoteLinkState, ...] = ("unknown_node", "no_mesh_agent", "other_server", "blocked")
STOPPED = ("stopped", "stopping", "paused")
REPAIR_HINT = "Use Repair remote control: the PC reinstalls its MeshCentral agent from Orbit's own MeshCentral."
MANUAL_HINT = "Or run the Orbit installer on the PC again with -ForceMesh."


def mesh_id_hash(mesh_id: str | None) -> str | None:
    """The first 16 hex characters of the SHA-256 of a device group id in lower-case hex, the way the PC hashes the
    MeshID line of its .msh (agent/collectors/MeshAgentStatus.ps1). mesh_id: "mesh//<base64>" in MeshCentral's own
    alphabet (@ for +, $ for /)."""
    if not mesh_id:
        return None
    tail = mesh_id.rsplit("/", 1)[-1].replace("@", "+").replace("$", "/")
    try:
        raw = base64.b64decode(tail + "=" * (-len(tail) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None
    if not raw:
        return None
    return hashlib.sha256(raw.hex().encode("ascii")).hexdigest()[:16]


@dataclass
class MeshView:
    """MeshCentral's device list as the last syncs left it in mesh_nodes."""

    nodes: dict[str, MeshNode]
    last_sync: datetime | None
    now: datetime
    _hashes: set[str] | None = field(default=None, repr=False)

    @classmethod
    def load(cls, db: Session, now: datetime | None = None) -> MeshView:
        rows = list(db.scalars(select(MeshNode)))
        stamps = [as_utc(r.updated_at) for r in rows if r.updated_at is not None]
        return cls(nodes={r.node_id: r for r in rows}, last_sync=max(stamps) if stamps else None, now=now or utcnow())

    @property
    def fresh(self) -> bool:
        return self.last_sync is not None and self.now - self.last_sync <= FRESH_FOR

    def listed(self, node_id: str | None) -> bool:
        row = self.nodes.get(node_id or "")
        if row is None or row.updated_at is None or self.last_sync is None:
            return False
        return as_utc(row.updated_at) >= self.last_sync - LISTED_SLACK

    def known(self, node_id: str | None) -> bool | None:
        """True: MeshCentral lists it; False: it doesn't while the list is current; None: can't tell now."""
        if self.listed(node_id):
            return True
        if self.fresh:
            return False
        return True if (node_id or "") in self.nodes else None

    def online(self, node_id: str | None) -> bool:
        row = self.nodes.get(node_id or "")
        return bool(row is not None and row.online and self.listed(node_id))

    @property
    def group_hashes(self) -> set[str]:
        """The hashes of Orbit's device groups (every group a listed node is in: the sync reads only Orbit's)."""
        if self._hashes is None:
            self._hashes = {
                h
                for r in self.nodes.values()
                if r.mesh_id and self.listed(r.node_id) and (h := mesh_id_hash(r.mesh_id)) is not None
            }
        return self._hashes


@dataclass
class LinkFacts:
    """What link_state needs besides the device, loaded once for many devices (link_states)."""

    view: MeshView
    versions: dict[int, str | None] = field(default_factory=dict)  # device id -> newest known agent version
    claims: dict[int, list[str]] = field(default_factory=dict)  # device id -> node ids of its open mesh claims

    def ensure(self, db: Session, devices: Iterable[Device]) -> None:
        """Loads the agent versions and open mesh claims of the devices not loaded yet (two queries)."""
        ds = [d for d in devices if d.id not in self.versions]
        if not ds:
            return
        ids = [d.id for d in ds]
        reported = reported_versions(db, ids)
        for d in ds:
            self.versions[d.id] = agent_version_of(d, reported.get(d.id))
        rows = db.execute(
            select(DeviceIdentityClaim.device_id, DeviceIdentityClaim.mesh_node_id).where(
                DeviceIdentityClaim.device_id.in_(ids),
                DeviceIdentityClaim.kind == "mesh_node",
                DeviceIdentityClaim.status == "open",
            )
        ).all()
        for device_id, node_id in rows:
            if node_id:
                self.claims.setdefault(int(device_id), []).append(str(node_id))


def _noun(d: Device) -> str:
    return "server" if d.type in ("server", "rdp_server") else "PC"


def _report(d: Device) -> dict[str, Any] | None:
    hw = d.hardware if isinstance(d.hardware, dict) else {}
    rep = hw.get("mesh_agent")
    return rep if isinstance(rep, dict) else None


def _av_name(d: Device) -> str | None:
    sec = d.security if isinstance(d.security, dict) else {}
    av = sec.get("antivirus")
    name = av.get("name") if isinstance(av, dict) else None
    return str(name)[:60] if name else None


def _date(text: Any) -> str:
    return str(text or "")[:10] or "date unknown"


def _reach_text(rep: dict[str, Any] | None, noun: str) -> str:
    """One sentence on the PC's own TCP check of the MeshCentral server (empty without a report)."""
    if not rep or rep.get("reachable") is None:
        return ""
    where = f"{rep.get('checked_host') or MESH_HOST}:{rep.get('checked_port') or 8443}"
    if rep.get("reachable"):
        return (
            f" The {noun} reaches {where}, so the agent itself doesn't connect (stuck, or its certificate check fails)."
        )
    return f" The {noun} can't reach {where} (network, firewall or its hosts entry)."


def report_out(rep: dict[str, Any] | None, view: MeshView) -> MeshAgentReportOut | None:
    if rep is None:
        return None
    host = rep.get("server_host")
    h = rep.get("mesh_id_hash")
    hashes = view.group_hashes
    hit = rep.get("defender") if isinstance(rep.get("defender"), dict) else {}
    return MeshAgentReportOut(
        service=str(rep.get("service") or "unknown"),
        start_type=rep.get("start_type"),
        exe=bool(rep.get("exe")),
        server_host=host,
        server_port=rep.get("server_port"),
        server_ours=(host == MESH_HOST) if host else None,
        group_ours=(h in hashes) if (h and hashes) else None,
        checked_host=rep.get("checked_host"),
        checked_port=rep.get("checked_port"),
        reachable=rep.get("reachable"),
        defender_threat=hit.get("threat") if hit else None,
        defender_at=hit.get("at") if hit else None,
        defender_action=hit.get("action") if hit else None,
        checked_at=rep.get("checked_at"),
    )


def _out(
    state: RemoteLinkState,
    reason: str | None,
    fix: str | None = None,
    *,
    antivirus: AntivirusCause = "unknown",
    broken: bool | None = None,
    applies: bool = True,
) -> RemoteLinkOut:
    return RemoteLinkOut(
        state=state,
        reason=reason,
        fix=fix,
        antivirus=antivirus,
        broken=(state in BROKEN_STATES) if broken is None else broken,
        applies=applies,
    )


def _judge(d: Device, rep: dict[str, Any] | None, facts: LinkFacts, version: str | None) -> RemoteLinkOut:
    noun = _noun(d)
    view = facts.view
    node = d.mesh_node_id
    if d.type in NO_REMOTE_TYPES:
        return _out(
            "no_mesh_agent",
            "Remote control works only for PCs and servers with the Orbit agent (Windows or Linux)",
            broken=False,
            applies=False,
        )
    if d.discovered_by != "agent":
        return _out(
            "no_mesh_agent",
            f"No Orbit agent on this {noun}: remote control needs the Orbit agent (with MeshCentral)",
            broken=False,
            applies=False,
        )
    known = view.known(node) if node else None
    if node and known and view.online(node):
        return _out("ok", None, antivirus="no" if rep is not None else "unknown", broken=False)
    pc_on = d.last_online_state == "online"
    if node and known and not pc_on:
        # A known node of a PC that is off: nothing to judge until it is on again (its last report may be old).
        return _out("offline", f"The {noun} is off, or its MeshCentral agent isn't connected", broken=False)
    av: AntivirusCause = "no" if rep is not None else "unknown"

    if rep is not None:
        service = str(rep.get("service") or "unknown")
        hit = rep.get("defender") if isinstance(rep.get("defender"), dict) else None
        if hit:
            action = f": {hit.get('action')}" if hit.get("action") else ""
            return _out(
                "blocked",
                f"Microsoft Defender flagged the MeshCentral agent on this {noun} ({hit.get('threat') or 'a threat'}, "
                f"{_date(hit.get('at'))}{action}), so it can't connect.",
                "On the PC, allow it in Windows Security (restore it from Protection history, or add an exclusion for "
                f"{MESH_FOLDER}), then use Repair remote control.",
                antivirus="yes",
            )
        if service == "missing" and not rep.get("exe"):
            before = " It was installed before: it was uninstalled, or removed." if node else ""
            return _out(
                "no_mesh_agent",
                f"The MeshCentral agent is not installed on this {noun}.{before}",
                f"Use Repair remote control to install it from Orbit's MeshCentral. {MANUAL_HINT}",
                antivirus="no",
            )
        if not rep.get("exe"):
            name = _av_name(d)
            by = f" ({name})" if name else ""
            return _out(
                "blocked",
                f"The MeshCentral agent's program file (MeshAgent.exe) is missing on this {noun}, though its service "
                f"is still installed: an antivirus{by} most likely removed it.",
                f"Restore it from the antivirus quarantine and allow it (an exclusion for {MESH_FOLDER}), then use "
                "Repair remote control.",
                antivirus="likely",
            )
        host = rep.get("server_host")
        if host and host != MESH_HOST:
            return _out(
                "other_server",
                f"This {noun}'s MeshCentral agent belongs to another server ({host}), not to Orbit's MeshCentral "
                f"({MESH_HOST}). MeshCentral-based tools all use the same agent, so the {noun} reports that tool's id.",
                "Find out which tool that is. Orbit's repair does not replace another tool's agent: remove that agent "
                "first if nobody needs it, then use Repair remote control.",
                antivirus="no",
            )
        h = rep.get("mesh_id_hash")
        if h and view.group_hashes and h not in view.group_hashes:
            group = f" ({rep.get('mesh_name')})" if rep.get("mesh_name") else ""
            return _out(
                "other_server",
                f"This {noun}'s MeshCentral agent is set up for another device group{group} than Orbit's.",
                f"{REPAIR_HINT} {MANUAL_HINT}",
                antivirus="no",
            )
        if service in STOPPED or rep.get("start_type") == "disabled":
            disabled = " and set to Disabled" if rep.get("start_type") == "disabled" else ""
            return _out(
                "blocked",
                f"The MeshCentral agent service on this {noun} is {service}{disabled}.",
                'Start the "Mesh Agent" service on the PC (start type Automatic), or use Repair remote control.',
                antivirus="no",
            )

    if not node:
        if rep is None and not is_linux(d):
            parsed = parse_version(version)
            if parsed is None or parsed < MESH_ID_AGENT:
                return _out(
                    "not_reported",
                    f"This {noun}'s Orbit agent is older than 0.2.1: update it to link remote control",
                    broken=False,
                )
        if rep is not None and rep.get("service") == "running":
            return _out(
                "not_reported",
                f"The MeshCentral agent runs on this {noun}, but its id hasn't reached Orbit yet (it comes with the "
                f"{noun}'s next hourly report).",
                broken=False,
                antivirus=av,
            )
        return _out(
            "no_mesh_agent",
            f"This {noun}'s Orbit agent reports no MeshCentral agent: it is not installed, or has never started.",
            f"{REPAIR_HINT} {MANUAL_HINT}",
            antivirus=av,
        )

    claimed = [n for n in facts.claims.get(d.id, []) if view.listed(n)]
    accept = (
        f" The {noun} now reports another MeshCentral id that MeshCentral knows: accept it in the identity alert "
        "on this page (check that it is this PC)."
        if claimed
        else ""
    )
    if known is False:
        if rep is None:
            reason = (
                f"MeshCentral doesn't know this {noun}'s MeshCentral agent: it has never connected to Orbit's "
                "MeshCentral, or was deleted there. Usual causes: an antivirus blocked it, it belongs to another "
                f"MeshCentral-based tool, or the {noun} can't reach {MESH_HOST}. Orbit agent {REPAIR_AGENT_TEXT} or "
                "newer reports which."
            )
        else:
            reason = (
                f"MeshCentral doesn't know this {noun}'s MeshCentral agent: it has never connected to Orbit's "
                f"MeshCentral, or was deleted there.{_reach_text(rep, noun)}"
            )
        fix = (
            "Accept the new link in the identity alert."
            if claimed
            else (
                f"Fix the network path first (TCP {rep.get('checked_port') or 8443} to the Orbit server), then use "
                "Repair remote control."
                if rep is not None and rep.get("reachable") is False
                else f"{REPAIR_HINT} {MANUAL_HINT}"
            )
        )
        return _out("unknown_node", reason + accept, fix, antivirus=av)
    if known is None:
        return _out(
            "offline",
            "MeshCentral's device list hasn't been read recently, so Orbit can't check this link now.",
            broken=False,
        )
    # Known, offline, and the PC is on (a PC that is off returned above).
    return _out(
        "offline",
        f"The {noun} is on, but its MeshCentral agent isn't connected.{_reach_text(rep, noun)}{accept}",
        'Check the "Mesh Agent" service on the PC, or use Repair remote control.',
        antivirus=av,
        broken=True,
    )


def _repair_offer(d: Device, link: RemoteLinkOut, version: str | None) -> tuple[bool, str | None]:
    """(can_repair, why not) for the "Repair remote control" button (the endpoint checks again, plus the installer)."""
    if not link.applies or not link.broken:
        return False, None
    if d.state != "approved":
        return False, "Only approved devices can be repaired"
    if is_linux(d):
        return False, "On a Linux device, run the Orbit Linux installer again (it reinstalls the MeshCentral agent)"
    if link.report is not None and link.report.server_ours is False:
        return False, "This PC's MeshCentral agent belongs to another server: Orbit won't replace another tool's agent"
    parsed = parse_version(version)
    if parsed is None or parsed < REPAIR_AGENT:
        have = f" (it has {version})" if version else ""
        return False, f"Repair needs Orbit agent {REPAIR_AGENT_TEXT} or newer on the PC{have}: update its agent first"
    return True, None


def load_facts(db: Session, devices: Iterable[Device], now: datetime | None = None) -> LinkFacts:
    facts = LinkFacts(view=MeshView.load(db, now))
    facts.ensure(db, devices)
    return facts


def link_state(db: Session, d: Device, facts: LinkFacts | None = None, *, with_repair: bool = False) -> RemoteLinkOut:
    """The remote-control link of one device. with_repair: also the last "Repair remote control" (device page)."""
    facts = facts or LinkFacts(view=MeshView.load(db))
    facts.ensure(db, [d])
    rep = _report(d)
    version = facts.versions.get(d.id)
    out = _judge(d, rep, facts, version)
    out.report = report_out(rep, facts.view)
    out.can_repair, out.repair_blocker = _repair_offer(d, out, version)
    if with_repair:
        from . import mesh_repair

        out.repair = mesh_repair.repair_out(mesh_repair.get(db, d.id), facts.view.now)
    return out


def link_states(db: Session, devices: Iterable[Device], now: datetime | None = None) -> dict[int, RemoteLinkOut]:
    """link_state for many devices with one load of MeshCentral's list, the agent versions and the open claims."""
    ds = list(devices)
    facts = load_facts(db, ds, now)
    return {d.id: link_state(db, d, facts) for d in ds}


def unknown_node_message(db: Session, d: Device) -> str:
    """What a remote / files / power / screenshot error says when MeshCentral answers "Invalid node id": the device's
    own reason and what to do, never MeshCentral's raw text."""
    link = link_state(db, d)
    if link.state == "ok" or not link.reason:
        # MeshCentral just refused a node Orbit's list still shows (it was deleted since the last sync).
        return (
            f"MeshCentral doesn't know this {_noun(d)}'s MeshCentral agent any more (it was deleted there). "
            f"{REPAIR_HINT} {MANUAL_HINT}"
        )
    return f"{link.reason} {link.fix}".strip() if link.fix else link.reason
