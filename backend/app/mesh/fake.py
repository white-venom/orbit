"""A MeshCentral stand-in for demo mode and the tests. It answers every call at once and remembers the calls,
so tests can check what would have been sent. Nothing leaves the process."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from ..timeutil import utcnow
from .base import (
    CommandResult,
    Consent,
    MeshError,
    MeshNodeInfo,
    MeshStatus,
    MeshUnknownNodeError,
    PowerAction,
    ShareKind,
    ShareLink,
    Shell,
)


@dataclass
class FakeCall:
    method: str
    node_ids: list[str]
    args: dict[str, Any] = field(default_factory=dict)


class FakeMesh:
    """`node_source` gives the current nodes (demo mode builds them from the demo devices). Tests can also set
    `nodes` directly, make some nodes fail (`fail_nodes`) or give scripted outputs (`outputs[node_id]`)."""

    def __init__(
        self,
        node_source: Callable[[], list[MeshNodeInfo]] | None = None,
        public_url: str = "https://mesh.orbit:8443",
    ) -> None:
        self.node_source = node_source
        self.nodes: dict[str, MeshNodeInfo] = {}
        self.calls: list[FakeCall] = []
        self.fail_nodes: set[str] = set()
        # Nodes MeshCentral answers "Invalid node id" for (it doesn't know them: app/remote_link.py unknown_node).
        self.unknown_nodes: set[str] = set()
        self.outputs: dict[str, CommandResult] = {}
        self.public_url = public_url.rstrip("/")
        self.group: str | None = "mesh//DemoOrbitGroup0123456789abcdefghijklmnopqrstuvwxyz"  # None: no device group
        self._lock = threading.Lock()
        # Orbit's file explorer: one in-memory PC file system per node (kept between sessions), and test switches
        # for a person at the PC who refuses access (`files_denied`) or an agent that never joins (`files_offline`).
        self.file_systems: dict[str, Any] = {}
        self.files_denied: set[str] = set()
        self.files_offline: set[str] = set()

    def _record(self, method: str, node_ids: list[str], **args: Any) -> None:
        with self._lock:
            self.calls.append(FakeCall(method, list(node_ids), args))

    def calls_of(self, method: str) -> list[FakeCall]:
        return [c for c in self.calls if c.method == method]

    def _check(self, node_ids: list[str]) -> None:
        if any(n in self.unknown_nodes for n in node_ids):
            raise MeshUnknownNodeError("MeshCentral doesn't know this device's MeshCentral agent")
        bad = [n for n in node_ids if n in self.fail_nodes]
        if bad:
            raise MeshError(f"MeshCentral refused the request for {', '.join(bad)} (test)")

    def status(self) -> MeshStatus:
        nodes = self.list_nodes()
        return MeshStatus(
            configured=True,
            reachable=True,
            message="Demo mode: remote actions are simulated",
            nodes=len(nodes),
            online=sum(1 for n in nodes if n.online),
            checked_at=utcnow(),
            extra={"user": "user//demo", "groups": "Orbit", "groups_found": "Orbit"},
        )

    def list_nodes(self) -> list[MeshNodeInfo]:
        if self.node_source is not None:
            return list(self.node_source())
        return list(self.nodes.values())

    def group_id(self) -> str | None:
        return self.group

    def share_link(
        self,
        node_id: str,
        *,
        kinds: set[ShareKind],
        view_only: bool,
        consent: Consent,
        minutes: int,
        guest_name: str,
    ) -> ShareLink:
        self._check([node_id])
        share_id = secrets.token_hex(8)
        self._record(
            "share_link",
            [node_id],
            kinds=sorted(kinds),
            view_only=view_only,
            consent=consent,
            minutes=minutes,
            guest_name=guest_name,
        )
        return ShareLink(
            url=f"{self.public_url}/sharing?c=demo-{share_id}",
            expires_at=utcnow() + timedelta(minutes=minutes),
            share_id=share_id,
        )

    def remove_share(self, node_id: str, share_id: str) -> None:
        self._record("remove_share", [node_id], share_id=share_id)

    def remove_node(self, node_id: str) -> None:
        self._check([node_id])
        self._record("remove_node", [node_id])
        with self._lock:
            self.nodes.pop(node_id, None)

    def run_command(
        self,
        node_id: str,
        script: str,
        *,
        shell: Shell = "powershell",
        as_user: bool = False,
        timeout_seconds: int = 300,
    ) -> CommandResult:
        self._record("run_command", [node_id], script=script, shell=shell, as_user=as_user, timeout=timeout_seconds)
        if node_id in self.unknown_nodes:
            raise MeshUnknownNodeError("MeshCentral doesn't know this device's MeshCentral agent")
        if node_id in self.fail_nodes:
            return CommandResult(ok=False, error="The script failed on this PC (test)", exit_code=1)
        if node_id in self.outputs:
            return self.outputs[node_id]
        # Orbit's own scripts answer the way the real ones do (app/wake.py: a wake-up sender, "Fix wake settings").
        if "ORBIT-WOL sent" in script:
            return CommandResult(ok=True, output="ORBIT-WOL sent 12", exit_code=0)
        if "ORBIT-WAKEFIX" in script:
            answer = (
                '{"card":"(demo) network card","changed":["Wake on Magic Packet"],'
                '"already":["Allow this device to wake the computer"],"failed":[],'
                '"before":{"Wake on Magic Packet":"Disabled"},"restart":true}'
            )
            return CommandResult(ok=True, output=f"ORBIT-WAKEFIX {answer}", exit_code=0)
        first = next((line.strip() for line in script.splitlines() if line.strip()), "")
        return CommandResult(ok=True, output=f"(demo) ran: {first[:80]}", exit_code=0)

    def power(self, node_ids: list[str], action: PowerAction) -> None:
        self._check(node_ids)
        self._record("power", node_ids, action=action)

    def wake(self, node_ids: list[str]) -> None:
        self._check(node_ids)
        self._record("wake", node_ids)

    def open_files(
        self,
        node_id: str,
        *,
        consent: Consent,
        minutes: int,
        guest_name: str,
        linux: bool = False,
        users: Sequence[str] = (),
    ) -> Any:
        """A file session on an in-memory demo PC (app/mesh/fake_files.py)."""
        from .fake_files import FakeFiles, MemFS
        from .files import DENIED_TEXT, OFFLINE_TEXT, FilesError

        self._check([node_id])
        self._record("open_files", [node_id], consent=consent, minutes=minutes, guest_name=guest_name, linux=linux)
        if node_id in self.files_offline:
            raise FilesError("offline", OFFLINE_TEXT)
        if node_id in self.files_denied:
            raise FilesError("consent_denied", DENIED_TEXT)
        with self._lock:
            fs = self.file_systems.get(node_id)
            if fs is None:
                fs = self.file_systems[node_id] = MemFS(linux=linux, users=tuple(users))
        return FakeFiles(fs, share_id=secrets.token_hex(8), expires_at=utcnow() + timedelta(minutes=minutes))
