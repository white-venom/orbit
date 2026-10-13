"""Copies MeshCentral's device list into mesh_nodes (online state, last address) every mesh_sync_seconds.

The job runner and the device page read the online state from here. Linking a node to an Orbit device happens
elsewhere, and only through the node id the device's own Orbit agent reports (Device.mesh_node_id)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..models import MeshNode
from ..timeutil import utcnow
from .base import MeshApi, MeshError

log = logging.getLogger("orbit.mesh")


@dataclass
class SyncState:
    """The last sync round of this process (GET /api/mesh/status). Empty until the first round."""

    last_ok_at: datetime | None = None
    last_try_at: datetime | None = None
    last_error: str | None = None
    nodes: int = 0


SYNC_STATE = SyncState()


def sync_nodes(db: Session, mesh: MeshApi) -> int:
    """Upserts every node MeshCentral lists; nodes it no longer lists are marked offline (kept). Returns the
    number of nodes seen. updated_at = the last sync that listed the node: a node MeshCentral no longer lists keeps an
    older one, which is how app/remote_link.py tells "MeshCentral doesn't know this node" apart."""
    now = utcnow()
    seen = mesh.list_nodes()
    rows = {n.node_id: n for n in db.scalars(select(MeshNode))}
    for info in seen:
        row = rows.pop(info.node_id, None)
        if row is None:
            row = MeshNode(node_id=info.node_id)
            db.add(row)
        row.name = (info.name or "")[:128]
        row.mesh_id = info.mesh_id
        row.online = info.online
        row.last_connect_at = info.last_connect_at or row.last_connect_at
        row.last_address = info.last_address
        row.os_desc = info.os_desc[:255] if info.os_desc else None
        row.updated_at = now
    for gone in rows.values():
        if gone.online:
            gone.online = False
    db.commit()
    return len(seen)


def _relink_repaired(db: Session) -> None:
    """A PC whose MeshCentral agent was just repaired ("Repair remote control") is linked to its new node as soon as
    MeshCentral lists it (app/device_identity.relink_after_repairs). Never fails the sync."""
    from ..device_identity import relink_after_repairs

    try:
        if relink_after_repairs(db):
            db.commit()
    except Exception:
        db.rollback()
        log.exception("re-linking repaired MeshCentral agents failed")


def run_sync(factory: sessionmaker[Session], mesh: MeshApi, state: SyncState = SYNC_STATE) -> int:
    """One sync round that records its outcome in `state`. Raises what sync_nodes raises."""
    state.last_try_at = utcnow()
    try:
        with factory() as db:
            n = sync_nodes(db, mesh)
            _relink_repaired(db)
    except MeshError as exc:
        state.last_error = str(exc)[:300]
        raise
    except Exception:
        state.last_error = "Orbit error while reading MeshCentral's device list (see the server log)"
        raise
    state.last_ok_at, state.last_error, state.nodes = state.last_try_at, None, n
    return n


async def mesh_sync_loop(factory: sessionmaker[Session], mesh: MeshApi, interval: float, stop: asyncio.Event) -> None:
    while not stop.is_set():
        before = SYNC_STATE.last_error
        try:
            await asyncio.to_thread(run_sync, factory, mesh)
        except MeshError as exc:
            if str(exc)[:300] != before:  # once per new reason, not every minute
                log.info("MeshCentral sync skipped: %s", exc)
        except Exception:
            log.exception("MeshCentral sync failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=max(5.0, interval))
