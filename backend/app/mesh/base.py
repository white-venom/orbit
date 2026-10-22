"""What Orbit needs from MeshCentral, as one small interface.

The real client (app/mesh/client.py) talks to MeshCentral's control WebSocket inside the Docker network; the fake
one (app/mesh/fake.py) serves demo mode and the tests. Features (remote access, power, scripts, software installs,
screenshots) only use this interface, through app.state.mesh or jobs.JobContext.mesh.

Every call is synchronous and short (it runs in a worker thread, like the Zabbix calls). A call that can't reach
MeshCentral raises MeshUnavailableError; one that MeshCentral refuses raises MeshError with its message.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from .files import FilesChannel

ShareKind = Literal["desktop", "terminal", "files"]
# How the person at the PC is told about a remote session (app_settings "remote.consent"):
#   none   - nothing (servers, shared PCs nobody sits at)
#   notify - a notice and a bar on the PC's screen while someone is connected (default for PCs)
#   prompt - the person at the PC must click Allow (the session fails when nobody is there)
Consent = Literal["none", "notify", "prompt"]
PowerAction = Literal["restart", "shutdown", "sleep"]
Shell = Literal["powershell", "cmd", "bash"]  # bash: Linux devices (MeshCentral's Linux agent, app/linux.py)


class MeshError(Exception):
    """MeshCentral answered, but refused or failed the request (message is safe to show)."""


class MeshUnavailableError(MeshError):
    """MeshCentral can't be reached, or Orbit isn't set up to talk to it (no login token key)."""


class MeshUnknownNodeError(MeshError):
    """MeshCentral answered "Invalid node id": it doesn't know the device's node. Callers replace the message with the
    device's own remote-control reason and fix (app/remote_link.py), never MeshCentral's raw text."""


@dataclass
class MeshNodeInfo:
    node_id: str  # "node//<base64>"
    name: str
    mesh_id: str | None = None
    online: bool = False  # the MeshCentral agent is connected right now
    last_connect_at: datetime | None = None
    last_address: str | None = None
    os_desc: str | None = None
    # Desktop viewers the agent reports now (MeshCentral node "sessions.kvm"): viewer key -> count. A guest's key is
    # "<user id>/guest:<base64 guest name>". Empty = no desktop stream (app/remote.py desktop_stream).
    desktop_viewers: dict[str, int] = field(default_factory=dict)


@dataclass
class ShareLink:
    """A guest link for one device (no MeshCentral account needed), valid until expires_at."""

    url: str
    expires_at: datetime
    share_id: str | None = None  # to remove it early


@dataclass
class CommandResult:
    """Output of a script run on one device. exit_code None: MeshCentral gave no exit code."""

    ok: bool
    output: str = ""
    exit_code: int | None = None
    error: str | None = None  # why it failed, in plain English


@dataclass
class MeshStatus:
    """For the dashboard: can Orbit talk to MeshCentral, and how many devices does MeshCentral know?"""

    configured: bool
    reachable: bool
    message: str = ""
    nodes: int = 0
    online: int = 0
    checked_at: datetime | None = None
    extra: dict[str, str] = field(default_factory=dict)


class MeshApi(Protocol):
    def status(self) -> MeshStatus: ...

    def list_nodes(self) -> list[MeshNodeInfo]:
        """Every device in the Orbit device group(s), online or not."""
        ...

    def group_id(self) -> str | None:
        """The id ("mesh//...") of Orbit's device group (the first match), or None when MeshCentral has none.
        Orbit Linux Setup passes it to install-orbit-linux.sh --mesh-id."""
        ...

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
        """A time-limited guest link to this one device (desktop and/or terminal and/or files)."""
        ...

    def remove_share(self, node_id: str, share_id: str) -> None: ...

    def remove_node(self, node_id: str) -> None:
        """Deletes a device (node) from MeshCentral (app/mesh_cleanup.py: old nodes replaced by a newer one)."""
        ...

    def run_command(
        self,
        node_id: str,
        script: str,
        *,
        shell: Shell = "powershell",
        as_user: bool = False,
        timeout_seconds: int = 300,
    ) -> CommandResult:
        """Runs a script on one online device (as SYSTEM, or as the logged-in user) and waits for its output."""
        ...

    def power(self, node_ids: list[str], action: PowerAction) -> None:
        """Immediate power action through the MeshCentral agent (no warning to the user; app/power.py warns with
        a script first when it should)."""
        ...

    def wake(self, node_ids: list[str]) -> None:
        """Wake-on-LAN: MeshCentral asks other online agents on the same network to send the magic packet."""
        ...

    def open_files(
        self,
        node_id: str,
        *,
        consent: Consent,
        minutes: int,
        guest_name: str,
        linux: bool = False,
        users: Sequence[str] = (),
    ) -> FilesChannel:
        """A file session with one online device for Orbit's file explorer (app/mesh/files.py): a files-only device
        share (same consent and guest name as a Files link) and a relay tunnel to its agent. It waits while the person
        at the PC is asked to allow access. `linux` and `users` (usernames Orbit knows on the device) only shape the
        demo PC's folders in the fake MeshCentral."""
        ...
