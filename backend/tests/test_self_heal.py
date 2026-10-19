"""Request 123: the update check tells a PC to restart its stuck remote-control agent (heal = ["remote"]) when its
MeshCentral node has not been connected for 15+ minutes while its updater checks in; only to updaters with
caps=self_heal; at most once an hour; never for a node that MeshCentral has as online."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from control_helpers import link_devices
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_remote_link_api import AUTH, SECRET

from app.models import AgentUpdateStatus, AppSetting, Device, Event, MeshNode
from app.self_heal import HEALED
from app.setup import identity_hash
from app.timeutil import utcnow

PC = "HO-R1-PC01"


def _pc(c: TestClient, down_minutes: int | None) -> Device:
    """The PC with an updater identity; its MeshCentral node offline since `down_minutes` ago (None: online)."""
    link_devices(c, [PC])
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.scalar(select(Device).where(Device.hostname == PC))
        assert d is not None and d.mesh_node_id
        node = db.scalar(select(MeshNode).where(MeshNode.node_id == d.mesh_node_id))
        assert node is not None
        if down_minutes is not None:
            node.online = False
            node.last_connect_at = utcnow() - timedelta(minutes=down_minutes)
        node.updated_at = utcnow()
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
        if row is None:
            row = AgentUpdateStatus(device_id=d.id, checks=0)
            db.add(row)
        row.secret_hash = identity_hash(SECRET)
        healed = db.get(AppSetting, HEALED)
        if healed is not None:
            db.delete(healed)
        db.commit()
        db.expunge(d)
    return d


def _check(c: TestClient, d: Device, caps: str = "mesh_repair,self_heal") -> dict[str, Any]:
    r = c.get(
        "/api/agent/update-check", params={"device_key": d.device_key, "version": "0.6.0", "caps": caps}, headers=AUTH
    )
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def test_remote_down_for_15_minutes_heals_once_an_hour(admin: TestClient) -> None:
    d = _pc(admin, 40)
    assert _check(admin, d)["heal"] == ["remote"]
    assert _check(admin, d)["heal"] == []  # at most once an hour
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        ev = db.scalars(select(Event).where(Event.kind == "self_heal", Event.device_id == d.id)).all()
        assert len(ev) == 1 and "told to restart it" in ev[0].title


def test_no_heal_when_connected_recently_online_or_without_the_capability(admin: TestClient) -> None:
    assert _check(admin, _pc(admin, 5))["heal"] == []  # a short blip
    assert _check(admin, _pc(admin, None))["heal"] == []  # online
    assert _check(admin, _pc(admin, 40), caps="mesh_repair")["heal"] == []  # an older PC Helper
