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
    monkeypatch.setattr(af, "_market_open", lambda _now: False)  # the multi-user rule has its own test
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


@pytest.fixture
def repair_settings(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Settings with an installer zip, and Repair PC Helper's own checks patched like the autofix's."""
    from conftest import make_settings

    import app.agent_updates as au
    import app.remote as remote

    s = make_settings(tmp_path, agent_installer_dir=str(tmp_path / "inst"))
    (tmp_path / "inst").mkdir()
    (tmp_path / "inst" / "Orbit-Agent-Installer-9.9.0.zip").write_bytes(b"PK-fake" * 100)
    monkeypatch.setattr(remote, "mesh_link", lambda _db, _d: Link())
    monkeypatch.setattr(au, "market_hold", lambda _db, _d, _now: None)
    return s


def test_the_ladder_restarts_twice_then_repairs_once_a_day(world: World, repair_settings: Any) -> None:
    from app import helper_repair as hr
    from app.models import ControlJob

    s, d, mesh = world
    t0 = utcnow()
    assert af.run_once(s, mesh, t0, repair_settings) == 1
    assert af.run_once(s, mesh, t0 + timedelta(minutes=61), repair_settings) == 1
    assert af.run_once(s, mesh, t0 + timedelta(minutes=90), repair_settings) == 0  # an hour after the last restart
    assert af.run_once(s, mesh, t0 + timedelta(minutes=125), repair_settings) == 1  # step 2: Repair PC Helper
    [job] = s.scalars(select(ControlJob).where(ControlJob.kind == hr.KIND)).all()
    assert job.created_by == af.AUTOFIX_USER and job.params["installer_version"] == "9.9.0"
    rows = list(s.scalars(select(AuditLog).where(AuditLog.action == "agent.repair_helper")))
    assert rows[0].username == af.AUTOFIX_USER and rows[0].detail["step"] == "repair"
    assert af.run_once(s, mesh, t0 + timedelta(hours=5), repair_settings) == 0  # every step tried: a person now
    note = af.tried_text(s, f"monitoring_missing:{d.id}", af.RULE)
    assert "restarted its Orbit services" in note and "started Repair PC Helper" in note and "needs a person" in note
    # A new alert the same day: restarts again, but no second repair within 24 hours.
    alert = s.scalar(select(Alert).where(Alert.rule == af.RULE))
    assert alert is not None
    alert.status = "resolved"
    s.add(Alert(rule=af.SILENT_RULE, severity="warning", key=f"updater_silent:{d.id}", title="x", device_id=d.id))
    s.commit()
    t1 = t0 + timedelta(hours=6)
    assert af.run_once(s, mesh, t1, repair_settings) == 1
    assert af.run_once(s, mesh, t1 + timedelta(minutes=61), repair_settings) == 1
    assert af.run_once(s, mesh, t1 + timedelta(hours=3), repair_settings) == 0  # repaired 6 h ago: waits
    assert af.run_once(s, mesh, t0 + timedelta(hours=25), repair_settings) == 0  # 23 h after the repair
    assert af.run_once(s, mesh, t0 + timedelta(hours=27), repair_settings) == 1  # a day later: the repair step


def test_never_checked_in_goes_straight_to_repair(world: World, repair_settings: Any) -> None:
    s, d, mesh = world
    alert = s.scalar(select(Alert).where(Alert.rule == af.RULE))
    assert alert is not None
    alert.status = "resolved"
    s.add(Alert(rule=af.NEVER_RULE, severity="warning", key=f"updater_never:{d.id}", title="x", device_id=d.id))
    s.commit()
    assert af.run_once(s, mesh, utcnow(), repair_settings) == 1
    assert mesh.calls == []  # no restart for a missing updater


def test_an_rdp_server_gets_the_repair_only_after_the_market_close(
    world: World, repair_settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """22 Oct 2026: Repair PC Helper restarts the helpers in every signed-in session; SERVER had 41 users."""
    s, d, mesh = world
    t0 = utcnow()
    assert af.run_once(s, mesh, t0, repair_settings) == 1  # restarts stay immediate, also on an RDP server
    assert af.run_once(s, mesh, t0 + timedelta(minutes=61), repair_settings) == 1
    monkeypatch.setattr(af, "_market_open", lambda _now: True)
    assert af.run_once(s, mesh, t0 + timedelta(minutes=125), repair_settings) == 0  # market open: the repair waits
    d.type = "pc"
    s.commit()
    assert af.run_once(s, mesh, t0 + timedelta(minutes=126), repair_settings) == 1  # a normal PC: repaired now


def test_next_step_rules() -> None:
    now = utcnow()
    h = timedelta(hours=1)
    assert af.next_step(af.RULE, {}, None, now) == af.RESTART
    one = {af.RESTART: [(now - 2 * h).isoformat()]}
    assert af.next_step(af.RULE, one, None, now) == af.RESTART
    two = {af.RESTART: [(now - 3 * h).isoformat(), (now - 2 * h).isoformat()]}
    assert af.next_step(af.RULE, two, None, now) == af.REPAIR
    assert af.next_step(af.RULE, two, now - 2 * h, now) is None  # repaired 2 h ago (another alert)
    assert af.next_step(af.RULE, {**two, af.REPAIR: [now.isoformat()]}, None, now) is None
    assert af.next_step(af.NEVER_RULE, {}, None, now) == af.REPAIR


def test_skips_retired_and_pcs_without_remote_control(world: World) -> None:
    s, d, mesh = world
    d.mesh_node_id = None
    s.commit()
    assert af.run_once(s, mesh) == 0
    d.mesh_node_id, d.state = "node//abc", "retired"
    s.commit()
    assert af.run_once(s, mesh) == 0 and mesh.calls == []


# ---- Request 170: the quick monitor restart ----------------------------------------------------------------------


class ScriptMesh(FakeMesh):
    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[str] = []

    def run_command(self, node: str, script: str, **kw: Any) -> Result:
        self.scripts.append(script)
        return super().run_command(node, script, **kw)


def _silent_since(s: Session, d: Device, when: Any) -> None:
    from app.models import AppSetting
    from app.orbit_health import MISSING_SINCE
    from app.timeutil import iso

    row = s.get(AppSetting, MISSING_SINCE) or AppSetting(key=MISSING_SINCE)
    row.value = {str(d.id): iso(when)}
    s.merge(row)
    s.commit()


def test_quick_restart_after_5_silent_minutes_without_touching_remote_control(world: World) -> None:
    s, d, _ = world
    mesh = ScriptMesh()
    t0 = utcnow()
    _silent_since(s, d, t0)
    assert af.quick_once(s, mesh, t0 + timedelta(minutes=4)) == 0  # a short blip: nothing
    assert af.quick_once(s, mesh, t0 + timedelta(minutes=5)) == 1 and mesh.calls == ["node//abc"]
    script = mesh.scripts[0]
    assert "Restart-Service -Name $mon" in script and "WmiPrvSE" in script
    assert "Mesh Agent" not in script and "ORBIT-RESTART|" in script  # Orbit Remote (a remote session) is left alone
    assert af.quick_once(s, mesh, t0 + timedelta(minutes=10)) == 0  # every 15 minutes at most
    assert af.quick_once(s, mesh, t0 + timedelta(minutes=21)) == 1
    audits = list(s.scalars(select(AuditLog).where(AuditLog.action == "agent.restart_services")))
    assert [a.detail["step"] for a in audits] == ["quick_restart"] * 2 and audits[1].detail["today"] == 2
    # The ladder doesn't restart again right after a quick restart.
    assert af.run_once(s, mesh, t0 + timedelta(minutes=22)) == 0


def test_quick_restart_cap_per_day_and_the_guards(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    s, d, _ = world
    mesh = ScriptMesh()
    t0 = utcnow()
    _silent_since(s, d, t0 - timedelta(hours=1))
    for i in range(af.QUICK_PER_DAY + 2):
        af.quick_once(s, mesh, t0 + timedelta(minutes=16 * i))
    assert len(mesh.calls) == af.QUICK_PER_DAY  # then the alert and its ladder are left to do the rest
    assert af.quick_once(s, mesh, t0 + timedelta(hours=25)) == 1  # a new day
    # A trading PC in market hours waits; a PC that isn't on remote control is left alone.
    monkeypatch.setattr(af, "market_hold", lambda _db, _d, _now: "market open")
    assert af.quick_once(s, mesh, t0 + timedelta(hours=26)) == 0
    monkeypatch.setattr(af, "market_hold", lambda _db, _d, _now: None)
    monkeypatch.setattr(af, "mesh_link", lambda _db, _d: Link(online=False))
    assert af.quick_once(s, mesh, t0 + timedelta(hours=27)) == 0


def test_monitor_script_is_the_restart_script_without_the_remote_step() -> None:
    from app.routers.restart_services import MONITOR_SCRIPT, SCRIPT

    assert SCRIPT.startswith(MONITOR_SCRIPT.split("[Console]::Out.WriteLine")[0])
    assert "Mesh Agent" in SCRIPT and "Mesh Agent" not in MONITOR_SCRIPT
