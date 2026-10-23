"""0.6.18 (WIN-LPVG9A2P1IB, 23 Oct 2026): the autofix stops on repeated identical failures and says so in one alert; the
restart script side-steps a stuck monitor; PC Helper updates can be held on one PC."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from conftest import login
from control_helpers import audit_rows, dev_id, link_devices, step_up
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_identity_conflict import db  # noqa: F401 (fixture)
from test_monitoring_autofix import Link
from test_update_to_latest import PC, VERSION, _prepare, c, settings  # noqa: F401 (fixtures)

from app import helper_repair as hr
from app import monitoring_autofix as af
from app import orbit_health as oh
from app import update_hold as uh
from app import update_to_latest as utl
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.models import Alert, AppSetting, AuditLog, Device, Event
from app.routers import agent_updates as agent_router
from app.routers import restart_services as rs
from app.timeutil import utcnow

BAD = "ORBIT-RESTART|Orbit Monitor not restarted: Service 'OrbitMonitor' cannot be stopped (PID 4120) / Failed to start service"


@dataclass
class Res:
    ok: bool = True
    output: str = ""
    error: str | None = None


class Mesh:
    def __init__(self, output: str) -> None:
        self.output, self.calls = output, 0

    def run_command(self, node: str, script: str, **_: Any) -> Res:
        self.calls += 1
        return Res(ok=True, output=self.output)


@pytest.fixture
def world(db: Session, monkeypatch: pytest.MonkeyPatch) -> tuple[Session, Device]:  # noqa: F811
    monkeypatch.setattr(af, "mesh_link", lambda _db, _d: Link())
    monkeypatch.setattr(af, "market_hold", lambda _db, _d, _now: None)
    d = Device(device_key="K9", serial="K9", hostname="WIN-LPVG9A2P1IB", type="pc", state="approved")
    d.mesh_node_id = "node//zombie"
    d.agent_version = "0.7.3"
    d.os = {"last_boot_at": "2026-10-01T05:00:00Z"}
    db.add(d)
    db.flush()
    db.add(Alert(rule=af.RULE, severity="warning", key=f"monitoring_missing:{d.id}", title="x", device_id=d.id))
    db.commit()
    return db, d


def _reopen(db: Session, d: Device) -> None:
    for a in db.scalars(select(Alert).where(Alert.device_id == d.id, Alert.rule == af.RULE)):
        db.delete(a)
    row = db.get(AppSetting, af.TRIES_SETTING)  # the closed alert's tries are forgotten (monitoring_autofix.run_once)
    if row is not None:
        db.delete(row)
    db.add(Alert(rule=af.RULE, severity="warning", key=f"monitoring_missing:{d.id}", title="x", device_id=d.id))
    db.commit()


# ---- 1. stop on repeated identical failures ----


def test_the_same_failure_twice_stops_the_step_and_raises_one_alert(world: tuple[Session, Device]) -> None:
    s, d = world
    mesh = Mesh(BAD)
    t0 = utcnow()
    assert af.run_once(s, mesh, t0) == 1
    # Same error, the PID differs: still the same failure.
    mesh.output = BAD.replace("4120", "977")
    assert af.run_once(s, mesh, t0 + timedelta(minutes=61)) == 1
    events = list(s.scalars(select(Event).where(Event.title.like("%self-repair stopped%"))))
    assert len(events) == 1
    # The alert closed and came back (the PC stays broken): the restart is NOT tried a third time.
    _reopen(s, d)
    assert af.run_once(s, mesh, t0 + timedelta(hours=3)) == 0 and mesh.calls == 2
    oh.sync_alerts(s, [d], t0 + timedelta(hours=3))
    s.commit()
    [alert] = list(s.scalars(select(Alert).where(Alert.rule == af.STUCK_RULE, Alert.status.in_(("open", "acked")))))
    assert "WIN-LPVG9A2P1IB: self-repair can't fix this (tried 2 times)" in alert.summary
    assert "cannot be stopped" in alert.summary and "Next step:" in alert.summary
    assert alert.detail["tries"] == 2 and "cannot be stopped" in alert.detail["last_error"]


def test_different_errors_do_not_add_up(world: tuple[Session, Device]) -> None:
    s, d = world
    mesh = Mesh(BAD)
    t0 = utcnow()
    af.run_once(s, mesh, t0)
    mesh.output = "ORBIT-RESTART|Orbit Monitor not restarted: the access is denied"
    af.run_once(s, mesh, t0 + timedelta(minutes=61))
    _, stuck = af._load(s, af.STUCK_SETTING)
    assert stuck[f"{d.id}:restart"]["count"] == 1 and not stuck[f"{d.id}:restart"]["stopped"]
    assert af.stuck_alerts(s, [d], t0) == {}


def _stop_it(s: Session, d: Device) -> tuple[Mesh, Any]:
    mesh = Mesh(BAD)
    t0 = utcnow()
    af.run_once(s, mesh, t0)
    af.run_once(s, mesh, t0 + timedelta(minutes=61))
    return mesh, t0


def test_it_retries_after_the_pc_restarted(world: tuple[Session, Device]) -> None:
    s, d = world
    mesh, t0 = _stop_it(s, d)
    _reopen(s, d)
    d.os = {"last_boot_at": "2026-10-23T09:00:00Z"}  # the PC booted again
    s.commit()
    assert af.run_once(s, mesh, t0 + timedelta(hours=3)) == 1


def test_it_retries_when_the_agent_version_changed(world: tuple[Session, Device]) -> None:
    s, d = world
    mesh, t0 = _stop_it(s, d)
    _reopen(s, d)
    d.agent_version = "0.7.4"
    s.commit()
    assert af.run_once(s, mesh, t0 + timedelta(hours=3)) == 1


def test_it_retries_after_a_hand_restart_and_after_24_hours(world: tuple[Session, Device]) -> None:
    s, d = world
    mesh, t0 = _stop_it(s, d)
    _reopen(s, d)
    assert af.run_once(s, mesh, t0 + timedelta(hours=3)) == 0
    by_hand = AuditLog(
        at=t0 + timedelta(hours=4), user_id=1, username="admin", action=rs.ACTION, target_type="device",
        target_id=d.id, detail={}, ip="",
    )  # fmt: skip
    s.add(by_hand)
    s.commit()
    assert af.run_once(s, mesh, t0 + timedelta(hours=5)) == 1  # someone pressed Restart Orbit services
    mesh2, t1 = _stop_it(s, d)  # stopped again ...
    _reopen(s, d)
    assert af.run_once(s, mesh2, utcnow() + timedelta(hours=26)) == 1  # ... and 24 hours later it may try again


def test_the_alert_closes_when_the_record_ends(world: tuple[Session, Device]) -> None:
    s, d = world
    _, t0 = _stop_it(s, d)
    oh.sync_alerts(s, [d], t0 + timedelta(hours=2))
    s.commit()
    assert list(s.scalars(select(Alert).where(Alert.rule == af.STUCK_RULE, Alert.status == "open")))
    d.agent_version = "0.7.9"
    s.commit()
    oh.sync_alerts(s, [d], t0 + timedelta(hours=2))
    s.commit()
    assert not list(s.scalars(select(Alert).where(Alert.rule == af.STUCK_RULE, Alert.status == "open")))


# ---- 2. the side-step in the restart script ----


def test_the_restart_script_has_the_side_step_and_never_restarts_the_pc() -> None:
    s = rs.SCRIPT
    for name in (
        "zabbix_agent2.buffer2.db",
        r"\\.\pipe\orbit-agent2.sock",
        "zabbix_agent2b.log",
        "PersistentBufferFile",
        "ControlSocket",
        "LogFile",
    ):
        assert name in s, name
    assert "sc.exe config OrbitMonitor start= disabled" in s
    assert "sc.exe create 'Zabbix Agent 2'" in s and "zabbix_agent2.exe" in s and "start= auto" in s
    assert "-f=false" in s and ".before-sidestep" in s  # the old config is kept
    assert "--install" not in s
    low = s.lower()
    for bad in ("restart-computer", "shutdown", "stop-computer", "shutdown.exe"):
        assert bad not in low, bad
    s.encode("ascii")  # the script travels as plain ASCII
    # The words the server looks for after the run, and the run counts as a success.
    assert uh.SIDESTEP_WORDS.replace("'", "''") in s
    said = f"Orbit Monitor was stuck and couldn't be ended: {uh.SIDESTEP_WORDS} (no restart needed)"
    ok, text = rs.parse(Res(ok=True, output="ORBIT-RESTART|" + said))
    assert ok and uh.SIDESTEP_WORDS in text


def test_a_side_step_holds_updates_until_the_next_restart(world: tuple[Session, Device]) -> None:
    s, d = world
    said = f"Orbit Monitor was stuck and couldn't be ended: {uh.SIDESTEP_WORDS} (no restart needed)"
    mesh = Mesh("ORBIT-RESTART|" + said)
    assert af.run_once(s, mesh, utcnow()) == 1
    s.commit()
    assert uh.get(s, d, utcnow()) is not None
    assert "held:" in (uh.hold_text(s, d, utcnow()) or "") and "restarts" in (uh.hold_text(s, d, utcnow()) or "")
    d.os = {"last_boot_at": "2026-10-23T09:00:00Z"}  # it restarted: the hold ends
    s.commit()
    assert uh.get(s, d, utcnow()) is None


# ---- 3. holding updates ----


def test_hold_until_a_date_and_until_restart(world: tuple[Session, Device]) -> None:
    s, d = world
    now = utcnow()
    uh.set_hold(s, d, "testing", "admin", now, until=now + timedelta(days=2))
    s.commit()
    assert uh.get(s, d, now) is not None and uh.get(s, d, now + timedelta(days=3)) is None
    assert uh.holds(s, now)(d) and "testing" in (uh.hold_text(s, d, now) or "")
    uh.set_hold(s, d, "wait", "admin", now, until_restart=True)
    s.commit()
    assert uh.get(s, d, now) is not None
    assert uh.clear_hold(s, d, now) is True
    s.commit()
    assert uh.get(s, d, now) is None and uh.holds(s, now)(d) is None


def test_a_held_pc_gets_no_offer_and_no_repair(c, settings) -> None:  # noqa: F811
    link_devices(c, [PC])
    device = _prepare(c)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, device)
        assert d is not None
        uh.set_hold(db, d, "monitor side-stepped", "admin", utcnow(), until_restart=True)
        db.commit()
        # Repair PC Helper (the button and the autofix) refuses a held PC with a plain reason.
        with pytest.raises(hr.RepairRefusedError) as e:
            hr.check(db, settings, d, utcnow())
        assert e.value.code == "update_held" and "on hold" in e.value.detail
        # The update check offers nothing.
        _, offer = agent_router._offer_for(db, settings, d, "0.2.6", None)
        assert offer.update is False
        uh.clear_hold(db, d, utcnow())
        db.commit()


def test_update_to_latest_warns_and_needs_a_confirm_for_a_held_pc(c) -> None:  # noqa: F811
    link_devices(c, [PC])
    device = _prepare(c)
    step_up(c, DEV_ADMIN_PASSWORD)
    put = c.put(f"/api/devices/{device}/agent/update-hold", json={"mode": "restart", "reason": "side-step"})
    assert put.status_code == 200 and put.json()["held"] is True and put.json()["until_restart"] is True
    plan = c.get(f"/api/devices/{device}/agent/update-to-latest").json()
    assert plan["can_update"] is True and "held:" in plan["held"]
    r = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update"})
    assert r.status_code == 409 and r.json()["code"] == "update_held"
    ok = c.post(f"/api/devices/{device}/agent/update-to-latest", json={"confirm": "update", "confirm_hold": True})
    assert ok.status_code == 200, ok.text
    assert utl.ACTION  # the update itself is audited by its own action
    assert audit_rows(c, "agent.update_hold_set")[-1]["mode"] == "restart"
    cleared = c.delete(f"/api/devices/{device}/agent/update-hold")
    assert cleared.status_code == 200 and cleared.json()["held"] is False
    assert audit_rows(c, "agent.update_hold_clear")[-1]["was_held"] is True


def test_hold_endpoints_check_dates_and_permission(c) -> None:  # noqa: F811
    link_devices(c, [PC])
    device = dev_id(c, PC)
    step_up(c, DEV_ADMIN_PASSWORD)
    url = f"/api/devices/{device}/agent/update-hold"
    assert c.put(url, json={"mode": "date"}).status_code == 422
    assert c.put(url, json={"mode": "date", "until": "2001-01-01"}).status_code == 422
    future = (utcnow() + timedelta(days=5)).strftime("%Y-%m-%d")
    r = c.put(url, json={"mode": "date", "until": future, "reason": "lab test"})
    assert r.status_code == 200 and r.json()["until"] and r.json()["reason"] == "lab test"
    assert c.get(url).json()["held"] is True
    c.delete(url)


def test_settings_row_is_plain(db: Session) -> None:  # noqa: F811
    assert db.get(AppSetting, uh.HOLD_SETTING) is None or isinstance(db.get(AppSetting, uh.HOLD_SETTING).value, dict)
    assert login  # (imported for the shared fixtures)
