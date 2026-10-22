"""Request 140: "Online, monitoring agent missing" gets "Restart Orbit services" by itself (app/monitoring_autofix.py):
at most 2 tries an hour apart, never while a PC Helper install runs or just ended, audited, and forgotten once the
alert closes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_identity_conflict import db  # noqa: F401 (fixture)

from app import monitoring_autofix as af
from app.models import AgentUpdateStatus, Alert, AuditLog, Device, Event
from app.timeutil import utcnow


@dataclass
class Result:
    ok: bool = True
    output: str = "ORBIT-RESTART|WMI helper stopped (1); Orbit Monitor restarted (OrbitMonitor)"
    error: str | None = None


class FakeMesh:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def run_command(self, node: str, script: str, **_: Any) -> Result:
        self.calls.append(node)
        return Result()


@dataclass
class Link:
    linked: bool = True
    online: bool | None = True
    reason: str | None = None


World = tuple[Session, Device, FakeMesh]


@pytest.fixture
def world(db: Session, monkeypatch: pytest.MonkeyPatch) -> World:  # noqa: F811
    monkeypatch.setattr(af, "mesh_link", lambda _db, _d: Link())
    monkeypatch.setattr(af, "market_hold", lambda _db, _d, _now: None)
    d = Device(device_key="K1", serial="K1", hostname="WIN-LPVG9A2P1IB", type="rdp_server", state="approved")
    d.mesh_node_id = "node//abc"
    db.add(d)
    db.flush()
    db.add(Alert(rule=af.RULE, severity="warning", key=f"monitoring_missing:{d.id}", title="x", device_id=d.id))
    db.commit()
    return db, d, FakeMesh()


def test_two_tries_an_hour_apart_then_it_stops(world: World) -> None:
    s, _, mesh = world
    t0 = utcnow()
    assert af.run_once(s, mesh, t0) == 1 and mesh.calls == ["node//abc"]
    assert af.run_once(s, mesh, t0 + timedelta(minutes=5)) == 0  # not again within the hour
    assert af.run_once(s, mesh, t0 + timedelta(minutes=61)) == 1
    assert af.run_once(s, mesh, t0 + timedelta(hours=3)) == 0  # 2 tries: the alert stays for a person
    audits = list(s.scalars(select(AuditLog).where(AuditLog.action == "agent.restart_services")))
    assert [a.username for a in audits] == [af.AUTOFIX_USER] * 2 and audits[0].detail["result"] == "ok"
    assert len(list(s.scalars(select(Event).where(Event.kind == "monitoring_autofix")))) == 2


def test_never_during_an_update_and_forgotten_when_the_alert_closes(world: World) -> None:
    s, d, mesh = world
    t0 = utcnow()
    s.add(AgentUpdateStatus(device_id=d.id, status="started", last_report_at=t0 - timedelta(minutes=3)))
    s.commit()
    assert af.run_once(s, mesh, t0) == 0 and mesh.calls == []  # an install runs: a restart could break it
    row = s.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == d.id))
    assert row is not None
    row.status, row.last_report_at = "failed", t0 - timedelta(minutes=10)
    s.commit()
    assert af.run_once(s, mesh, t0) == 0  # just ended: still quiet for 30 minutes
    assert af.run_once(s, mesh, t0 + timedelta(minutes=25)) == 1  # then the autofix runs
    alert = s.scalar(select(Alert).where(Alert.rule == af.RULE))
    assert alert is not None
    alert.status = "resolved"
    s.commit()
    af.run_once(s, mesh, t0 + timedelta(minutes=30))
    _, tries = af._tries(s)
    assert tries == {}  # a later alert starts with 2 fresh tries


def test_skips_retired_and_pcs_without_remote_control(world: World) -> None:
    s, d, mesh = world
    d.mesh_node_id = None
    s.commit()
    assert af.run_once(s, mesh) == 0
    d.mesh_node_id, d.state = "node//abc", "retired"
    s.commit()
    assert af.run_once(s, mesh) == 0 and mesh.calls == []
