"""MeshCentral: remote desktop, terminal, files, power actions and scripts (Phase 2).

build_mesh() picks the implementation: the fake in demo mode, the real client (app/mesh/client.py) in zabbix mode
once the login token key is set, else a stand-in that refuses every call with a setup hint.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..config import Settings
from .base import (
    CommandResult,
    Consent,
    MeshApi,
    MeshError,
    MeshNodeInfo,
    MeshStatus,
    MeshUnavailableError,
    MeshUnknownNodeError,
    PowerAction,
    ShareKind,
    ShareLink,
    Shell,
)
from .fake import FakeMesh

__all__ = [
    "CommandResult",
    "Consent",
    "DisabledMesh",
    "FakeMesh",
    "MeshApi",
    "MeshError",
    "MeshNodeInfo",
    "MeshStatus",
    "MeshUnavailableError",
    "MeshUnknownNodeError",
    "PowerAction",
    "ShareKind",
    "ShareLink",
    "Shell",
    "build_mesh",
    "demo_node_source",
]

SETUP_HINT = (
    "Orbit is not connected to MeshCentral yet: the login token key is missing "
    "(ORBIT_MESH_TOKEN_KEY, set by bootstrap.sh; see docs/setup/03-inside-vm.md)."
)


class DisabledMesh:
    """Zabbix mode without the MeshCentral login token key: every control call says how to set it up."""

    def __init__(self, message: str = SETUP_HINT) -> None:
        self.message = message

    def status(self) -> MeshStatus:
        return MeshStatus(configured=False, reachable=False, message=self.message)

    def list_nodes(self) -> list[MeshNodeInfo]:
        raise MeshUnavailableError(self.message)

    def share_link(self, node_id: str, **_: object) -> ShareLink:
        raise MeshUnavailableError(self.message)

    def remove_share(self, node_id: str, share_id: str) -> None:
        raise MeshUnavailableError(self.message)

    def remove_node(self, node_id: str) -> None:
        raise MeshUnavailableError(self.message)

    def run_command(self, node_id: str, script: str, **_: object) -> CommandResult:
        raise MeshUnavailableError(self.message)

    def power(self, node_ids: list[str], action: PowerAction) -> None:
        raise MeshUnavailableError(self.message)

    def wake(self, node_ids: list[str]) -> None:
        raise MeshUnavailableError(self.message)

    def open_files(self, node_id: str, **_: object) -> object:
        raise MeshUnavailableError(self.message)


def demo_node_source(factory: sessionmaker[Session]) -> Callable[[], list[MeshNodeInfo]]:
    """Demo nodes: one per agent device with a MeshCentral node id, online exactly when the demo provider says the
    device is on (providers/demo.py _is_online). Not from last_online_state: a fresh demo has none yet, and every
    node "connected" would turn each offline demo PC into "Online, monitoring agent missing" (app/orbit_health.py)."""
    from ..models import Device
    from ..providers.demo import _is_online
    from ..timeutil import utcnow

    def nodes() -> list[MeshNodeInfo]:
        ts = utcnow().timestamp()
        with factory() as db:
            rows = db.scalars(select(Device).where(Device.mesh_node_id.is_not(None), Device.state != "retired")).all()
            return [
                MeshNodeInfo(
                    node_id=str(d.mesh_node_id),
                    name=d.hostname,
                    mesh_id="mesh//demo",
                    online=_is_online(d.hostname, d.type, ts),
                    last_connect_at=d.last_seen_at,
                    last_address=d.primary_ip,
                )
                for d in rows
            ]

    return nodes


def build_mesh(settings: Settings, factory: sessionmaker[Session]) -> MeshApi:
    if settings.data_source == "demo":
        return FakeMesh(node_source=demo_node_source(factory), public_url=settings.mesh_public_url)
    if not settings.mesh_token_key:
        return DisabledMesh()
    from .client import MeshClient  # the real client (imports the WebSocket library only when needed)

    return MeshClient(settings)
