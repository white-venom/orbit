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


def test_two_heals_without_a_reconnect_ask_for_repair_remote_control(admin: TestClient, monkeypatch: Any) -> None:
    """Request 142: the third heal with no reconnect since the first also asks for "Repair remote control", once a
    day, audited."""
    from types import SimpleNamespace

    from app import mesh_repair
    from app import self_heal as sh
    from app.models import AuditLog

    d = _pc(admin, 40)
    monkeypatch.setattr(mesh_repair, "pick_installer", lambda _db, _s, _v: SimpleNamespace(version="9.9.0"))
    caps = {"self_heal", "mesh_repair"}
    settings = admin.app.state.settings  # type: ignore[attr-defined]
    t0 = utcnow()
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        for key in (sh.HISTORY, sh.AUTO_REPAIRED, f"{mesh_repair.KEY_PREFIX}{d.id}"):
            row = db.get(AppSetting, key)
            if row is not None:
                db.delete(row)
        db.commit()
        dev = db.get(Device, d.id)

        def at(minutes: int) -> Any:  # MeshCentral's list read at that moment (still offline)
            for n in db.scalars(select(MeshNode)):
                n.updated_at = t0 + timedelta(minutes=minutes)
            db.flush()
            return t0 + timedelta(minutes=minutes)

        assert sh.heal_for(db, dev, caps, at(0), settings) is not None
        assert sh.heal_for(db, dev, caps, at(61), settings) is not None
        assert mesh_repair.open_request(db, d.id, t0 + timedelta(minutes=61)) is None  # two heals: not yet
        assert sh.heal_for(db, dev, caps, at(122), settings) is not None
        db.commit()
        rec = mesh_repair.open_request(db, d.id, t0 + timedelta(minutes=122))
        assert rec is not None and rec["requested_by"] == sh.AUTOFIX_USER and rec["version"] == "9.9.0"
        audit = db.scalars(select(AuditLog).where(AuditLog.action == "remote_link.repair")).all()
        assert audit[-1].username == sh.AUTOFIX_USER
        # Once a day: the request is done, more heals don't ask again within 24 hours.
        mesh_repair.report(db, dev, rec["id"], "failed", "test", now=t0 + timedelta(minutes=130))
        assert sh.heal_for(db, dev, caps, at(190), settings) is not None
        assert mesh_repair.open_request(db, d.id, t0 + timedelta(minutes=190)) is None
        db.rollback()


def test_no_heal_when_connected_recently_online_or_without_the_capability(admin: TestClient) -> None:
    assert _check(admin, _pc(admin, 5))["heal"] == []  # a short blip
    assert _check(admin, _pc(admin, None))["heal"] == []  # online
    assert _check(admin, _pc(admin, 40), caps="mesh_repair")["heal"] == []  # an older PC Helper
