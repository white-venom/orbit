"""Automatic agent updates (T1b, app/agent_auto.py): the version new installs get rolls out by itself in stages (pilot
-> 25 % -> all) with soak times, success counts and failure thresholds; it pauses itself (and raises an alert), goes on
after Resume, lets manual rollouts win, keeps trading PCs waiting during market hours, and its API is super-admin only
with "confirm it's you"."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import login, make_settings, new_client, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_agent_updates import AUTH, check, packages, pick_device, register, reset_limits

from app import agent_auto
from app import agent_updates as au
from app.app_settings import set_setting
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.main import create_app
from app.models import AgentAutoRun, AgentRollout, AgentUpdateStatus, Alert, AuditLog, Device, Room

WED_MARKET = datetime(2026, 9, 30, 5, 30, tzinfo=UTC)  # Wednesday 11:00 IST: the market is open
SATURDAY = datetime(2026, 10, 3, 6, 0, tzinfo=UTC)  # no market


@pytest.fixture
def app_client(tmp_path: Path) -> Iterator[TestClient]:
    """A super admin who confirmed it's them; packages, installers and releases in this test's own folders."""
    settings = make_settings(
        tmp_path,
        agent_packages_dir=str(tmp_path / "packages"),
        agent_installer_dir=str(tmp_path / "installers"),
        agent_releases_dir=str(tmp_path / "releases"),
    )
    with TestClient(create_app(settings), base_url="http://testserver") as c:
        assert login(c).status_code == 200
        assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
        # Demo PCs on the trading LAN would wait during real market hours; the market-hours tests switch it back on.
        guard(c, False)
        yield c


def guard(c: TestClient, on: bool) -> None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        set_setting(db, au.MARKET_HOURS_SETTING, on, None)
        db.commit()


def sm(c: TestClient) -> Any:
    return c.app.state.sessionmaker  # type: ignore[attr-defined]


def configure(c: TestClient, **values: Any) -> None:
    cfg = {"enabled": True, "pilot_device_ids": [], "soak_hours": 24, "min_successes": 2, "max_failures": 2}
    cfg.update(values)
    with sm(c)() as db:
        set_setting(db, agent_auto.SETTING, cfg, None)
        db.commit()


def step(c: TestClient, now: datetime) -> None:
    with sm(c)() as db:
        agent_auto.step(db, c.app.state.settings, now)  # type: ignore[attr-defined]
        db.commit()


def run_of(c: TestClient, platform: str = "windows") -> AgentAutoRun:
    with sm(c)() as db:
        run = agent_auto.current_run(db, platform)
        assert run is not None
        assert run.version.version  # loaded before the session closes
        db.expunge(run)
        return run


def rows_of(c: TestClient, run_id: int) -> list[AgentRollout]:
    with sm(c)() as db:
        rows = list(
            db.scalars(select(AgentRollout).where(AgentRollout.auto_run_id == run_id).order_by(AgentRollout.id))
        )
        for r in rows:
            db.expunge(r)
        return rows


def report(c: TestClient, ids: list[int], version: str, status: str | None = None, at: datetime | None = None) -> None:
    """What the PCs' updaters would report: the installed version, the last check, an install result."""
    with sm(c)() as db:
        for i in ids:
            row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == i))
            if row is None:
                row = AgentUpdateStatus(device_id=i, checks=1)
                db.add(row)
            row.last_check_at = at or au.utcnow()
            if status in ("failed", "rejected"):
                row.status, row.target_version, row.error = status, version, "Install-Orbit.ps1 exited with 1"
            else:
                row.reported_version, row.status, row.target_version = version, "updated", version
        db.commit()


def windows_ids(c: TestClient) -> list[int]:
    with sm(c)() as db:
        return [d.id for d in au.agent_devices(db)]


def quarter_ids(c: TestClient, run_id: int) -> list[int]:
    """The devices the run's 25 % row decides for now."""
    with sm(c)() as db:
        rollouts = au.load_rollouts(db)
        quarter = next(r for r in rollouts if r.auto_run_id == run_id and r.target == "all")
        return [d.id for d in au.agent_devices(db) if au.governing_rollout(rollouts, d) is quarter]


def auto_page(c: TestClient) -> dict[str, Any]:
    r = c.get("/api/agent-updates/auto")
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------------------------- settings and target


def test_config_defaults_and_damaged_values(app_client: TestClient) -> None:
    c = app_client
    with sm(c)() as db:
        cfg = agent_auto.load_config(db)
        assert cfg == agent_auto.AutoConfig() and cfg.enabled is False
        set_setting(
            db,
            agent_auto.SETTING,
            {"enabled": 1, "pilot_device_ids": [3, "x", True, -1, 3], "soak_hours": 9999, "min_successes": "a"},
            None,
        )
        cfg = agent_auto.load_config(db)
        assert cfg.enabled is True and cfg.pilot_device_ids == (3,)
        assert cfg.soak_hours == 336 and cfg.min_successes == 2 and cfg.max_failures == 2


def test_target_is_the_version_new_installs_get(app_client: TestClient) -> None:
    c = app_client
    settings = c.app.state.settings  # type: ignore[attr-defined]
    with sm(c)() as db:
        # Demo versions have no files: nothing to roll out.
        assert agent_auto.target_for(db, settings, "windows").version is None
    register(c, "0.3.0")
    register(c, "0.3.1")
    with sm(c)() as db:
        t = agent_auto.target_for(db, settings, "windows")
        assert t.version is not None and t.version.version == "0.3.1" and "no installer" in t.why
    inst = Path(settings.agent_installer_dir)
    inst.mkdir(parents=True, exist_ok=True)
    for v in ("0.3.0", "0.3.1", "0.3.2"):
        (inst / f"Orbit-Agent-Installer-{v}.zip").write_bytes(b"PK" + v.encode())
    with sm(c)() as db:
        t = agent_auto.target_for(db, settings, "windows")
        # The newest installer (0.3.2) has no update package: no target, and the reason says what to do.
        assert t.version is None and "0.3.2" in t.why and "update package" in t.why
        set_setting(db, "agent.installer_version", "0.3.0", None)
        t = agent_auto.target_for(db, settings, "windows")
        assert t.version is not None and t.version.version == "0.3.0" and "chosen under Releases" in t.why
        assert agent_auto.target_for(db, settings, "linux").version is None


# ---------------------------------------------------------------------------------------------- the stages


def test_stages_soak_successes_and_done(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    p1, p2, other = pick_device(c, 0), pick_device(c, 1), pick_device(c, 2)
    configure(c, pilot_device_ids=[p1.id, p2.id], soak_hours=24, min_successes=2)
    t0 = au.utcnow()
    step(c, t0)
    run = run_of(c)
    assert run.stage == "pilot" and run.status == "running"
    rows = rows_of(c, run.id)
    assert [(r.target, r.target_ids, r.created_by) for r in rows] == [
        ("devices", sorted([p1.id, p2.id]), "Automatic updates")
    ]
    assert check(c, p1).json()["update"] is True
    reset_limits(c)
    assert check(c, other, headers={"Authorization": "Orbit-Agent " + "77" * 32}).json()["reason"] != "up_to_date"

    # One pilot updated: waits for the second one even after the soak time.
    report(c, [p1.id], "0.3.0", at=t0)
    report(c, [p2.id], "0.2.0", at=t0 + timedelta(hours=29))  # the second pilot is online but not updated
    step(c, t0 + timedelta(hours=30))
    assert run_of(c).stage == "pilot"
    with sm(c)() as db:
        r = agent_auto.current_run(db, "windows")
        assert r is not None
        ns = agent_auto.next_step(
            r, agent_auto.run_stats(db, r, t0), agent_auto.load_config(db), t0 + timedelta(hours=1)
        )
        assert not ns.ready and "Waiting for 2 pilot devices" in ns.why and "1 of 2" in ns.why
    # Both updated but inside the soak time: waits, and says until when.
    report(c, [p2.id], "0.3.0", at=t0)
    step(c, t0 + timedelta(hours=1))
    assert run_of(c).stage == "pilot"
    page = auto_page(c)
    win = next(p for p in page["platforms"] if p["platform"] == "windows")
    assert win["run"]["why"].startswith("Soak time") and win["run"]["next_step_at"]
    assert [s["state"] for s in win["run"]["stages"]] == ["current", "next", "next"]
    # After the soak time: 25 %.
    t1 = t0 + timedelta(hours=25)
    step(c, t1)
    run = run_of(c)
    assert run.stage == "quarter"
    rows = rows_of(c, run.id)
    assert [(r.target, r.percent) for r in rows] == [("devices", 100), ("all", 25)]
    q = quarter_ids(c, run.id)
    assert q, "the 25 % share decides for some demo PCs"
    # The 25 % stage needs half of its devices that check in: none updated yet -> waits.
    report(c, q, "0.2.0", at=t1)  # every one of them checks in, still on 0.2.0
    step(c, t1 + timedelta(hours=30))
    assert run_of(c).stage == "quarter"
    report(c, q[: (len(q) + 1) // 2], "0.3.0", at=t1 + timedelta(hours=30))
    t2 = t1 + timedelta(hours=31)
    step(c, t2)
    run = run_of(c)
    assert run.stage == "all" and [r.percent for r in rows_of(c, run.id) if r.target == "all"] == [100]
    # Every device that checks in runs 0.3.0: done. Devices that never checked in don't hold it up.
    report(c, windows_ids(c), "0.3.0", at=t2)
    step(c, t2 + timedelta(minutes=1))
    assert run_of(c).status == "done"
    with sm(c)() as db:
        actions = [a.action for a in db.scalars(select(AuditLog).where(AuditLog.username == "Automatic updates"))]
    assert actions.count("agent_update.auto_stage") == 2 and "agent_update.auto_start" in actions
    assert "agent_update.auto_done" in actions


def _view_run(c: TestClient, now: datetime) -> Any:
    with sm(c)() as db:
        _cfg, plats = agent_auto.view(db, c.app.state.settings, now)  # type: ignore[attr-defined]
        return next(p for p in plats if p.platform == "windows").run


def test_offline_pilots_are_skipped_after_the_soak_time(app_client: TestClient) -> None:
    """24 Oct 2026: lab VMs that were off held the pilot stage all night. Off pilots are skipped; one success is needed."""
    c = app_client
    register(c, "0.3.0")
    p1, p2, p3 = pick_device(c, 0), pick_device(c, 1), pick_device(c, 2)
    configure(c, pilot_device_ids=[p1.id, p2.id, p3.id], soak_hours=1, min_successes=2)
    t0 = au.utcnow()
    step(c, t0)
    report(c, [p1.id], "0.3.0", at=t0)  # one pilot updated
    report(c, [p2.id, p3.id], "0.2.0", at=t0 - timedelta(days=2))  # two switched off for days
    step(c, t0 + timedelta(minutes=30))
    assert run_of(c).stage == "pilot"  # soak time not over
    rv = _view_run(c, t0 + timedelta(minutes=30))
    assert rv.pilot_summary == "Pilot: 1 updated, 2 off (skipped)" and rv.next_step_at is not None
    step(c, t0 + timedelta(hours=2))
    assert run_of(c).stage == "quarter"


def test_pilot_stage_still_waits_without_a_success_or_with_an_online_pilot_left(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    p1, p2 = pick_device(c, 0), pick_device(c, 1)
    configure(c, pilot_device_ids=[p1.id, p2.id], soak_hours=1, min_successes=1)
    t0 = au.utcnow()
    step(c, t0)
    # Both off: no real success, so it waits (and the "No pilot PC is online" alert stays as before).
    report(c, [p1.id, p2.id], "0.2.0", at=t0 - timedelta(days=2))
    step(c, t0 + timedelta(hours=30))
    assert run_of(c).stage == "pilot"
    # One updated, the other online but not updated yet: waits for it.
    report(c, [p1.id], "0.3.0", at=t0 + timedelta(hours=30))
    report(c, [p2.id], "0.2.0", at=t0 + timedelta(hours=30))
    step(c, t0 + timedelta(hours=31))
    assert run_of(c).stage == "pilot"
    # It goes off for 6 hours: skipped, the run moves on.
    step(c, t0 + timedelta(hours=37))
    assert run_of(c).stage == "quarter"


def test_pilots_with_a_pc_side_problem_are_skipped_with_the_reason(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    p1, p2, p3 = pick_device(c, 0), pick_device(c, 1), pick_device(c, 2)
    configure(c, pilot_device_ids=[p1.id, p2.id, p3.id], soak_hours=1, min_successes=2)
    t0 = au.utcnow()
    step(c, t0)
    report(c, [p1.id], "0.3.0", at=t0)
    report(c, [p2.id], "0.3.0", status="failed", at=t0)
    with sm(c)() as db:
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == p2.id))
        assert row is not None
        row.error = "Access is denied: the antivirus blocked a file"
        db.commit()
    report(c, [p3.id], "0.2.0", at=t0)
    with sm(c)() as db:
        row3 = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == p3.id))
        assert row3 is not None
        row3.identity_mismatch_at = t0 + timedelta(minutes=1)
        db.commit()
    rv = _view_run(c, t0 + timedelta(minutes=30))
    assert rv.pilot_summary is not None and rv.pilot_summary.startswith("Pilot: 1 updated, 2 needs a look")
    reasons = {n["hostname"]: n["reason"] for n in rv.needs_look}
    assert "update identity needs a reset" in reasons[p3.hostname] and "blocked" in reasons[p2.hostname]
    step(c, t0 + timedelta(hours=2))
    assert run_of(c).stage == "quarter"

def test_no_pilot_pc_online_says_so_on_the_page_and_in_an_alert(app_client: TestClient) -> None:
    """O68: not one pilot PC checks in -> the plain sentence on the Agent updates page and in the Orbit health alert."""
    c = app_client
    register(c, "0.3.0")
    p1, p2 = pick_device(c, 0), pick_device(c, 1)
    configure(c, pilot_device_ids=[p1.id, p2.id], soak_hours=1, min_successes=2)
    t0 = au.utcnow()
    step(c, t0)
    report(c, [p1.id, p2.id], "0.2.0", at=t0 - timedelta(days=2))  # both switched off for two days

    def open_alerts() -> list[Alert]:
        with sm(c)() as db:
            return list(
                db.scalars(select(Alert).where(Alert.rule == agent_auto.PILOT_OFF_RULE, Alert.status == "open"))
            )

    step(c, t0 + timedelta(hours=2))
    assert open_alerts() == []  # a night's wait is normal
    step(c, t0 + timedelta(hours=7))
    with sm(c)() as db:  # the page words come from next_step (the page itself uses the real clock)
        r = agent_auto.current_run(db, "windows")
        assert r is not None
        t7 = t0 + timedelta(hours=7)
        ns = agent_auto.next_step(r, agent_auto.run_stats(db, r, t7), agent_auto.load_config(db), t7)
        assert not ns.ready and ns.why.startswith(agent_auto.NO_PILOT_ONLINE)
    found = open_alerts()
    assert len(found) == 1 and found[0].title.startswith(agent_auto.NO_PILOT_ONLINE)
    # One pilot turns on and checks in: the alert closes and the page goes back to the usual wait.
    report(c, [p1.id], "0.2.0", at=t0 + timedelta(hours=8))
    step(c, t0 + timedelta(hours=8, minutes=1))
    assert open_alerts() == []


def test_pilots_auto_lab_and_a_replaced_run_stops_offering(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    configure(c)
    with sm(c)() as db:
        for room in db.scalars(select(Room)):
            if agent_auto.LAB_ROOM_RE.search(room.name or ""):
                room.name = f"Room {room.id}"  # no Lab/Test room in this office
        trading = agent_auto.trading_check(db)
        devices = sorted(au.agent_devices(db), key=lambda d: d.id)
        for i, dv in enumerate(devices):
            dv.last_online_state = "online" if i % 2 == 0 else "offline"  # the live loop's state
        want = [d.id for d in devices if d.state == "approved" and d.last_online_state == "online" and not trading(d)][
            : agent_auto.AUTO_PILOTS
        ]
        db.commit()
    assert len(want) == agent_auto.AUTO_PILOTS
    # Audit F8: no picked and no Lab/Test pilots -> the first 5 online PCs that are not trading PCs, not 25 %.
    step(c, au.utcnow())
    run = run_of(c)
    rows = rows_of(c, run.id)
    assert run.stage == "pilot" and [(r.target, sorted(r.target_ids)) for r in rows] == [("devices", want)]
    page = next(p for p in auto_page(c)["platforms"] if p["platform"] == "windows")
    assert page["pilot_source"] == "auto" and len(page["pilots"]) == agent_auto.AUTO_PILOTS

    # The old run's pilot gets 0.3.0 now.
    old_pilot = want[0]
    with sm(c)() as db:
        od = db.get(Device, old_pilot)
        assert od is not None
        old_key = od.device_key
        # A room named "Lab (test PCs)" (not the old pilot's): its devices are the pilots of the next run.
        lab_dev = next(
            d for d in au.agent_devices(db) if d.room is not None and d.id not in want and d.room_id != od.room_id
        )
        lab_dev.room.name = "Lab (test PCs)"  # type: ignore[union-attr]
        lab_id, lab_host = lab_dev.id, lab_dev.hostname
        db.commit()
    hdr = {"Authorization": "Orbit-Agent " + "4c" * 32}
    q = {"device_key": old_key, "version": "0.2.0"}
    first = c.get("/api/agent/update-check", params=q, headers=hdr).json()
    assert first["update"] is True and first["version"] == "0.3.0"
    register(c, "0.3.1")  # a newer version replaces the run
    step(c, au.utcnow())
    new = run_of(c)
    assert new.id != run.id and new.stage == "pilot" and new.version.version == "0.3.1"
    new_pilots = rows_of(c, new.id)[0].target_ids
    assert lab_id in new_pilots and old_pilot not in new_pilots
    with sm(c)() as db:
        assert db.get(AgentAutoRun, run.id).status == "replaced"  # type: ignore[union-attr]
    # Audit F2: the replaced run's rollouts are paused at once: its old pilot no longer gets 0.3.0, it waits.
    assert all(r.paused for r in rows_of(c, run.id))
    reset_limits(c)
    again = c.get("/api/agent/update-check", params=q, headers=hdr).json()
    assert again["update"] is False and again["reason"] == "paused"
    page = next(p for p in auto_page(c)["platforms"] if p["platform"] == "windows")
    assert page["pilot_source"] == "lab" and lab_host in page["pilots"]


def test_no_pilot_at_all_starts_at_quarter(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    configure(c)
    with sm(c)() as db:
        for room in db.scalars(select(Room)):
            if agent_auto.LAB_ROOM_RE.search(room.name or ""):
                room.name = f"Room {room.id}"
        for d in au.agent_devices(db):
            d.last_online_state = "offline"  # no online PC to start with
        db.commit()
    step(c, au.utcnow())
    run = run_of(c)
    assert run.stage == "quarter" and [(r.target, r.percent) for r in rows_of(c, run.id)] == [("all", 25)]
    stages = next(p for p in auto_page(c)["platforms"] if p["platform"] == "windows")["run"]["stages"]
    assert [s["state"] for s in stages] == ["skipped", "current", "next"]


def test_one_run_per_platform_even_when_two_steps_meet(app_client: TestClient) -> None:
    # Audit F8: the step commits inside its lock, so a second step right after never starts a second run.
    c = app_client
    register(c, "0.3.0")
    configure(c, pilot_device_ids=[pick_device(c).id])
    now = au.utcnow()
    with sm(c)() as db1, sm(c)() as db2:
        agent_auto.step(db1, c.app.state.settings, now)  # type: ignore[attr-defined]
        agent_auto.step(db2, c.app.state.settings, now)  # type: ignore[attr-defined]
    with sm(c)() as db:
        runs = list(db.scalars(select(AgentAutoRun).where(AgentAutoRun.platform == "windows")))
    assert len(runs) == 1


def test_no_rollback_offer_below_the_service_rename(app_client: TestClient) -> None:
    # Audit F9: an installer older than T12 can't upgrade a PC whose Zabbix agent runs as OrbitMonitor.
    from test_agent_updates import key, pubkey_text, write_rollback

    c = app_client
    old = "0.3.2"
    assert au.compare_versions(old, au.SERVICE_RENAME_AGENT) < 0
    register(c, old)
    folder = packages(c) / old
    write_rollback(folder)
    with sm(c)() as db:
        au.register_rollback(db, folder, au.load_public_key(pubkey_text(key())))
    dev = pick_device(c)
    body = {"version": old, "kind": "rollback", "target": "devices", "target_ids": [dev.id]}
    assert c.post("/api/agent-updates/rollouts", json=body).status_code == 201
    r = check(c, dev, au.SERVICE_RENAME_AGENT).json()
    assert r["update"] is False and r["reason"] == "rollback_below_rename"
    # The same PC is now known to run the renamed service: a new rollback to that old version is refused up front.
    r2 = c.post("/api/agent-updates/rollouts", json=body)
    assert r2.status_code == 409 and r2.json()["code"] == "rollback_below_rename"
    assert au.SERVICE_RENAME_AGENT in str(r2.json())


# ---------------------------------------------------------------------------------------------- failures


def test_failures_block_then_pause_and_resume_accepts_them(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    p1, p2, p3, p4 = (pick_device(c, i) for i in range(4))
    configure(c, pilot_device_ids=[p1.id, p2.id, p3.id, p4.id], max_failures=2, min_successes=1)
    t0 = au.utcnow()
    step(c, t0)
    report(c, [p1.id], "0.3.0", at=t0)
    report(c, [p2.id], "0.3.0", status="failed", at=t0)
    # One PC failing: its own trouble, logged under "needs a look"; no pause and the stage isn't held.
    page = next(p for p in auto_page(c)["platforms"] if p["platform"] == "windows")["run"]
    assert [x["hostname"] for x in page["needs_look"]] == [p2.hostname] and page["failed"] == []
    # The same error on two PCs: a likely bad release, so the stage waits (no pause yet).
    report(c, [p3.id], "0.3.0", status="failed", at=t0)
    step(c, t0 + timedelta(hours=30))
    run = run_of(c)
    assert run.status == "running" and run.stage == "pilot"
    why = next(p for p in auto_page(c)["platforms"] if p["platform"] == "windows")["run"]["why"]
    assert "failed" in why and p2.hostname in why
    # The same error on three PCs: it pauses itself, its rollouts pause, and an alert says why.
    report(c, [p4.id], "0.3.0", status="failed", at=t0)
    step(c, t0 + timedelta(hours=31))
    run = run_of(c)
    assert (
        run.status == "paused"
        and run.paused_by == "Automatic updates"
        and "3 devices failed" in (run.pause_reason or "")
        and "the same way" in (run.pause_reason or "")
    )
    assert all(r.paused for r in rows_of(c, run.id))
    reset_limits(c)
    assert check(c, p2).json()["reason"] == "paused"
    with sm(c)() as db:
        alert = db.scalar(select(Alert).where(Alert.rule == "agent.update_paused"))
        assert alert is not None and alert.status == "open" and "0.3.0" in alert.title
    # Resume ("confirm it's you"): the failures are accepted, the soak time starts again, the alert closes.
    r = c.post("/api/agent-updates/auto/windows/resume")
    assert r.status_code == 200, r.text
    run = run_of(c)
    assert run.status == "running" and sorted(run.accepted_failures) == sorted([p2.id, p3.id, p4.id])
    assert not any(r.paused for r in rows_of(c, run.id))
    with sm(c)() as db:
        assert db.scalar(select(Alert).where(Alert.rule == "agent.update_paused")).status == "resolved"  # type: ignore[union-attr]
    step(c, au.utcnow() + timedelta(hours=1))
    assert run_of(c).stage == "pilot"  # the soak time started again at the resume
    step(c, au.utcnow() + timedelta(hours=25))
    assert run_of(c).stage == "quarter"


def test_failures_the_pc_caused_never_pause_the_run(app_client: TestClient) -> None:
    """Request 142, fair pausing: an interrupted install, an antivirus that denied a file write (DESKTOP-I0ICHHL) and
    a full disk are listed as "needs a look on the PC" and never count toward max_failures."""
    c = app_client
    register(c, "0.3.0")
    p1, p2, p3 = (pick_device(c, i) for i in range(3))
    configure(c, pilot_device_ids=[p1.id, p2.id, p3.id], max_failures=1, min_successes=1)
    t0 = au.utcnow()
    step(c, t0)
    report(c, [p1.id, p2.id, p3.id], "0.3.0", status="failed", at=t0)
    errors = {
        p1.id: "install of 0.3.0 was interrupted",
        p2.id: "Access to the path 'C:\\Program Files\\Orbit\\collectors\\ips.ps1' is denied.",
        p3.id: "There is not enough space on the disk.",
    }
    with sm(c)() as db:
        for dev_id, err in errors.items():
            row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == dev_id))
            assert row is not None
            row.error = err
        d2 = db.get(Device, p2.id)
        assert d2 is not None
        d2.security = {"antivirus": {"name": "360 Total Security", "enabled": True, "up_to_date": True}}
        db.commit()
    step(c, t0 + timedelta(minutes=5))
    assert run_of(c).status == "running"  # three failures, none of them the package's: no pause
    run = next(p for p in auto_page(c)["platforms"] if p["platform"] == "windows")["run"]
    looks = {x["hostname"]: x["reason"] for x in run["needs_look"]}
    assert set(looks) == {p1.hostname, p2.hostname, p3.hostname} and run["failed"] == []
    assert "cut off" in looks[p1.hostname] and "disk is full" in looks[p3.hostname]
    assert "360 Total Security" in looks[p2.hostname]
    # Another failure on one PC only: logged as that PC's trouble too, the run goes on (the user, 23 Oct 2026).
    with sm(c)() as db:
        row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == p1.id))
        assert row is not None
        row.error = "Install-Orbit.ps1 -Upgrade exited with 1: Zabbix Agent 2 did not start"
        db.commit()
    step(c, t0 + timedelta(minutes=10))
    assert run_of(c).status == "running"
    run = next(p for p in auto_page(c)["platforms"] if p["platform"] == "windows")["run"]
    looks = {x["hostname"]: x["reason"] for x in run["needs_look"]}
    assert "failed on this PC only" in looks[p1.hostname] and run["failed"] == []


def test_a_refused_package_pauses_at_once(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    p1, p2 = pick_device(c, 0), pick_device(c, 1)
    configure(c, pilot_device_ids=[p1.id, p2.id], max_failures=10)
    t0 = au.utcnow()
    step(c, t0)
    report(c, [p1.id], "0.3.0", status="rejected", at=t0)
    step(c, t0 + timedelta(minutes=1))
    run = run_of(c)
    assert run.status == "paused" and "refused the package" in (run.pause_reason or "")
    assert "signature" in (run.pause_reason or "")


def test_pause_by_hand_next_stage_now_and_turning_off(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    p1 = pick_device(c)
    configure(c, pilot_device_ids=[p1.id])
    step(c, au.utcnow())
    assert c.post("/api/agent-updates/auto/windows/pause").status_code == 200
    run = run_of(c)
    assert run.status == "paused" and run.paused_by == "admin"
    assert c.post("/api/agent-updates/auto/windows/pause").json()["code"] == "not_running"
    assert c.post("/api/agent-updates/auto/windows/advance").json()["code"] == "not_running"
    assert c.post("/api/agent-updates/auto/windows/resume").status_code == 200
    # "Next stage now": no soak, no success needed.
    r = c.post("/api/agent-updates/auto/windows/advance")
    assert r.status_code == 200
    assert run_of(c).stage == "quarter"
    c.post("/api/agent-updates/auto/windows/advance")
    assert run_of(c).stage == "all"
    assert c.post("/api/agent-updates/auto/windows/advance").json()["code"] == "last_stage"
    # Turning it off stops the run (rollouts paused, PCs keep what they have); on again goes on.
    body = {**auto_page(c)["settings"], "enabled": False}
    assert c.put("/api/agent-updates/auto", json=body).status_code == 200
    run = run_of(c)
    assert run.status == "stopped" and all(r.paused for r in rows_of(c, run.id))
    assert c.put("/api/agent-updates/auto", json={**body, "enabled": True}).status_code == 200
    run = run_of(c)
    assert run.status == "running" and not any(r.paused for r in rows_of(c, run.id))
    # The rollouts of a run change only through the run.
    rid = rows_of(c, run.id)[-1].id
    for call in (
        c.post(f"/api/agent-updates/rollouts/{rid}/pause"),
        c.patch(f"/api/agent-updates/rollouts/{rid}", json={"percent": 10}),
    ):
        assert call.status_code == 409 and call.json()["code"] == "automatic_rollout"
    page = c.get("/api/agent-updates").json()
    assert any(r["automatic"] for r in page["rollouts"]) and page["automatic"]["settings"]["enabled"] is True


def test_a_paused_run_stays_paused_when_turned_off_and_on(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    p1 = pick_device(c)
    configure(c, pilot_device_ids=[p1.id], max_failures=1)
    t0 = au.utcnow()
    step(c, t0)
    c.post("/api/agent-updates/auto/windows/pause")  # paused by hand (one PC failing never pauses it any more)
    assert run_of(c).status == "paused"
    configure(c, enabled=False, pilot_device_ids=[p1.id])
    step(c, t0)
    configure(c, enabled=True, pilot_device_ids=[p1.id])
    step(c, t0)
    assert run_of(c).status == "paused"


# ---------------------------------------------------------------------------------------------- manual rollouts win


def test_manual_rollouts_made_later_win_older_ones_lose(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    register(c, "0.3.1")
    p1, p2, p3 = (pick_device(c, i) for i in range(3))
    # A manual rollout made BEFORE the automatic run: the run (newer) decides for its pilot devices.
    assert (
        c.post(
            "/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "devices", "target_ids": [p1.id, p3.id]}
        ).status_code
        == 201
    )
    with sm(c)() as db:
        set_setting(db, "agent.installer_version", "", None)
        db.commit()
    configure(c, pilot_device_ids=[p1.id, p2.id])
    step(c, au.utcnow())  # the run starts after the manual rollout (the same second: the newer row id decides)
    assert run_of(c).version.version == "0.3.1"
    assert check(c, p1).json()["version"] == "0.3.1"
    reset_limits(c)
    assert check(c, p3, headers={"Authorization": "Orbit-Agent " + "99" * 32}).json()["version"] == "0.3.0"
    # A manual rollout made AFTER the run started wins, also over the run's later stages.
    later = c.post("/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "devices", "target_ids": [p2.id]})
    assert later.status_code == 201
    assert c.post("/api/agent-updates/auto/windows/advance").status_code == 200
    assert c.post("/api/agent-updates/auto/windows/advance").status_code == 200  # all devices now
    reset_limits(c)
    body = check(c, p2, headers={"Authorization": "Orbit-Agent " + "88" * 32}).json()
    assert body["version"] == "0.3.0" and body["update"] is True
    with sm(c)() as db:
        rollouts = au.load_rollouts(db)
        assert rollouts[0].id == later.json()["id"]  # the newest by rank


# ---------------------------------------------------------------------------------------------- market hours


def test_trading_pcs_wait_for_the_market_to_close(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.routers.agent_updates as routes

    c = app_client
    guard(c, True)
    register(c, "0.3.0")
    dev = pick_device(c)
    assert (
        c.post(
            "/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "devices", "target_ids": [dev.id]}
        ).status_code
        == 201
    )
    with sm(c)() as db:
        d = db.get(Device, dev.id)
        assert d is not None
        d.trading_pc = True
        db.commit()
        assert au.market_hold(db, d, WED_MARKET) and "after the market closes" in (
            au.market_hold(db, d, WED_MARKET) or ""
        )
        assert au.market_hold(db, d, SATURDAY) is None
    monkeypatch.setattr(routes, "utcnow", lambda: WED_MARKET)
    body = check(c, dev).json()
    assert body["update"] is False and body["reason"] == "market_hours" and body["version"] == "0.3.0"
    reset_limits(c)
    latest = c.get("/api/agent/latest", params={"device_key": dev.device_key, "version": "0.2.0"}).json()
    assert latest["update"] is False
    monkeypatch.setattr(routes, "utcnow", lambda: SATURDAY)
    reset_limits(c)
    assert check(c, dev).json()["update"] is True
    # The rule can be switched off (Automatic updates settings).
    monkeypatch.setattr(routes, "utcnow", lambda: WED_MARKET)
    guard(c, False)
    reset_limits(c)
    assert check(c, dev).json()["update"] is True


def test_page_shows_why_a_trading_pc_waits(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.routers.agent_updates as routes

    c = app_client
    guard(c, True)
    register(c, "0.3.0")
    dev = pick_device(c)
    c.post("/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "devices", "target_ids": [dev.id]})
    with sm(c)() as db:
        d = db.get(Device, dev.id)
        assert d is not None
        d.trading_pc = True
        db.commit()
    check(c, dev)
    monkeypatch.setattr(routes, "utcnow", lambda: WED_MARKET)
    row = next(x for x in c.get("/api/agent-updates").json()["devices"] if x["device_id"] == dev.id)
    assert row["state"] == "pending" and "Trading PC" in (row["hold"] or "")


# ---------------------------------------------------------------------------------------------- API rights


def test_auto_api_rights_step_up_and_audit(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    staff = staff_client(
        c, "autostaff", ["devices.view", "devices.manage"], {"all": True, "branch_ids": [], "room_ids": []}
    )
    body = {
        "enabled": True,
        "pilot_device_ids": [],
        "soak_hours": 24,
        "min_successes": 2,
        "max_failures": 2,
        "market_hours_guard": True,
    }
    for method, path, payload in (
        ("get", "/api/agent-updates/auto", None),
        ("put", "/api/agent-updates/auto", body),
        ("post", "/api/agent-updates/auto/windows/pause", None),
        ("post", "/api/agent-updates/auto/windows/resume", None),
        ("post", "/api/agent-updates/auto/windows/advance", None),
    ):
        kw = {"json": payload} if payload is not None else {}
        r = getattr(staff, method)(path, **kw)
        assert r.status_code == 403 and r.json()["code"] == "forbidden", path
    # A super admin without "confirm it's you": turning it on is refused, turning it off is not.
    fresh = new_client(c)
    assert login(fresh).status_code == 200
    r = fresh.put("/api/agent-updates/auto", json=body)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert c.put("/api/agent-updates/auto", json=body).status_code == 200
    r = fresh.put("/api/agent-updates/auto", json={**body, "enabled": False})
    assert r.status_code == 200 and r.json()["settings"]["enabled"] is False
    assert fresh.post("/api/agent-updates/auto/windows/resume").json()["code"] == "step_up_required"
    # Bad values and unknown pilot devices.
    assert c.put("/api/agent-updates/auto", json={**body, "soak_hours": 0}).status_code == 422
    assert c.put("/api/agent-updates/auto", json={**body, "pilot_device_ids": [999999]}).status_code == 422
    assert c.post("/api/agent-updates/auto/macos/pause").status_code == 422
    with sm(c)() as db:
        rows = [a for a in db.scalars(select(AuditLog).where(AuditLog.action == "agent_update.auto_settings"))]
    assert len(rows) == 2 and rows[0].detail["enabled"] == {"from": False, "to": True}


# ---------------------------------------------------------------------------------------------- check now, Devices list


def test_push_says_when_an_update_waits(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    dev = pick_device(c)
    assert check(c, dev).status_code == 200  # binds the identity, reports 0.2.0
    push = {"device_key": dev.device_key, "kinds": ["idle"]}
    r = c.post("/api/agent/push", json=push, headers=AUTH)
    assert r.status_code == 200 and r.json()["update_waiting"] is False
    c.post("/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "devices", "target_ids": [dev.id]})
    r = c.post("/api/agent/push", json=push, headers=AUTH)
    assert r.status_code == 200 and r.json()["update_waiting"] is True


def test_devices_list_has_the_agent_version_and_a_filter(app_client: TestClient) -> None:
    c = app_client
    dev = pick_device(c)
    report(c, [dev.id], "0.3.7")
    items = c.get("/api/devices", params={"limit": 500}).json()["items"]
    mine = next(d for d in items if d["id"] == dev.id)
    assert mine["agent_version"] == "0.3.7"
    only = c.get("/api/devices", params={"agent_version": "0.3.7", "limit": 500}).json()["items"]
    assert [d["id"] for d in only] == [dev.id]
    none = c.get("/api/devices", params={"agent_version": "none", "limit": 500}).json()["items"]
    assert all(d["agent_version"] is None for d in none)
    assert c.get("/api/devices", params={"agent_version": "latest"}).status_code == 422
    assert c.get(f"/api/devices/{dev.id}").json()["agent_version"] == "0.3.7"


def test_packages_folder_exists(app_client: TestClient) -> None:
    # The fixture's packages folder is where register() writes (a guard for the shared helpers above).
    assert packages(app_client).is_dir()
