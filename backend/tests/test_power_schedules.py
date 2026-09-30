"""Power schedules (app/power.py, routers/power.py) with a frozen clock: when a schedule is due (once a day, never
hours late, robust to restarts), which devices a run switches, skips, refuses or leaves out, the loop, and the API
(scope, step-up, validation, preview, run now, audit)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, room_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import power
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.market_hours import IST
from app.mesh import FakeMesh, MeshNodeInfo
from app.mesh.sync import sync_nodes
from app.models import AuditLog, ControlJob, Device, PowerSchedule
from app.providers.base import LiveUser, LiveUsers


def ist(y: int, mo: int, d: int, h: int, mi: int) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=IST).astimezone(UTC)


WED_2102 = ist(2026, 9, 30, 21, 2)  # Wednesday; MCX (demo trading lines) open until 23:30
SAT_2102 = ist(2026, 10, 3, 21, 2)
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]


def sched(**kw: Any) -> PowerSchedule:
    values: dict[str, Any] = {
        "name": "Evening shutdown",
        "action": "shutdown",
        "time_ist": "21:00",
        "days": WEEKDAYS,
        "target": "rooms",
        "target_ids": [],
        "exclude_device_ids": [],
        "warn_minutes": 5,
        "skip_if_user_active": True,
        "enabled": True,
        "updated_at": ist(2026, 9, 1, 10, 0),
        "last_run_at": None,
    }
    values.update(kw)
    return PowerSchedule(**values)


# ---- when is a schedule due --------------------------------------------------------------------------------------


def test_due_once_a_day_within_five_minutes() -> None:
    s = sched()
    assert power.due_slot(s, ist(2026, 9, 30, 20, 59)) is None  # not yet
    assert power.due_slot(s, ist(2026, 9, 30, 21, 0)) == datetime(2026, 9, 30, 21, 0, tzinfo=IST)
    assert power.due_slot(s, ist(2026, 9, 30, 21, 4)) is not None
    assert power.due_slot(s, ist(2026, 9, 30, 21, 5)) is None  # never hours (or minutes) late
    assert power.due_slot(s, ist(2026, 10, 3, 21, 1)) is None  # Saturday is not in the days
    s.last_run_at = ist(2026, 9, 30, 21, 0)
    assert power.due_slot(s, ist(2026, 9, 30, 21, 3)) is None  # ran today (e.g. before a restart of the server)
    assert power.due_slot(s, ist(2026, 10, 1, 21, 1)) is not None  # the next day
    s.enabled = False
    assert power.due_slot(s, ist(2026, 10, 1, 21, 1)) is None


def test_saved_after_its_time_starts_the_next_day_and_midnight_is_handled() -> None:
    s = sched(updated_at=ist(2026, 9, 30, 21, 1))
    assert power.due_slot(s, ist(2026, 9, 30, 21, 2)) is None
    assert power.next_run(s, ist(2026, 9, 30, 21, 2)) == datetime(2026, 10, 1, 21, 0, tzinfo=IST)
    late = sched(time_ist="23:58", days=["wed"])
    assert power.due_slot(late, ist(2026, 10, 1, 0, 1)) == datetime(2026, 9, 30, 23, 58, tzinfo=IST)
    late.last_run_at = ist(2026, 9, 30, 23, 58)
    assert power.due_slot(late, ist(2026, 10, 1, 0, 1)) is None


def test_next_run() -> None:
    s = sched()
    assert power.next_run(s, ist(2026, 9, 30, 12, 0)) == datetime(2026, 9, 30, 21, 0, tzinfo=IST)
    s.last_run_at = ist(2026, 9, 30, 21, 0)
    assert power.next_run(s, ist(2026, 9, 30, 21, 1)) == datetime(2026, 10, 1, 21, 0, tzinfo=IST)
    # Friday after the run: next is Monday.
    s.last_run_at = ist(2026, 10, 2, 21, 0)
    assert power.next_run(s, ist(2026, 10, 2, 22, 0)) == datetime(2026, 10, 5, 21, 0, tzinfo=IST)
    s.enabled = False
    assert power.next_run(s, ist(2026, 10, 2, 22, 0)) is None


# ---- runs ----------------------------------------------------------------------------------------------------------


def sm(c: TestClient) -> Any:
    return c.app.state.sessionmaker  # type: ignore[attr-defined]


def dev_id(c: TestClient, hostname: str) -> int:
    with sm(c)() as db:
        found = db.scalar(select(Device.id).where(Device.hostname == hostname, Device.state != "retired"))
        assert found is not None, hostname
        return int(found)


def step_up(c: TestClient, password: str = DEV_ADMIN_PASSWORD) -> None:
    assert c.post("/api/auth/step-up", json={"password": password}).status_code == 200


@pytest.fixture
def mesh(admin: TestClient) -> FakeMesh:
    fake = FakeMesh()
    admin.app.state.mesh = fake  # type: ignore[attr-defined]
    admin.app.state.jobs.mesh = fake  # type: ignore[attr-defined]
    with sm(admin)() as db:
        for d in db.scalars(select(Device).where(Device.mesh_node_id.is_not(None))):
            fake.nodes[str(d.mesh_node_id)] = MeshNodeInfo(node_id=str(d.mesh_node_id), name=d.hostname, online=True)
        sync_nodes(db, fake)
    return fake


@pytest.fixture
def logged_in(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, list[str]]]:
    """hostname -> usernames at the console. Every other device: nobody logged in."""
    table: dict[str, list[str]] = {}

    def fake(devices: list[Device]) -> dict[int, LiveUsers]:
        return {
            d.id: LiveUsers(
                users=[
                    LiveUser(session_id=i + 1, username=u, state="active")
                    for i, u in enumerate(table.get(d.hostname, []))
                ]
            )
            for d in devices
        }

    monkeypatch.setattr(admin.app.state.provider, "users", fake)  # type: ignore[attr-defined]
    yield table


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    def set_now(now: datetime) -> None:
        monkeypatch.setattr(power, "utcnow", lambda: now)

    set_now(SAT_2102)
    return set_now


def add_schedule(c: TestClient, **kw: Any) -> int:
    with sm(c)() as db:
        s = sched(**kw)
        db.add(s)
        db.commit()
        return int(s.id)


def test_a_run_switches_skips_refuses_and_leaves_out(
    admin: TestClient, mesh: FakeMesh, logged_in: dict[str, list[str]], clock: Callable[[datetime], None]
) -> None:
    ho_r1 = room_id(admin, "HO", "R1")
    with sm(admin)() as db:
        room_devices = db.scalars(
            select(Device).where(Device.room_id == ho_r1, Device.state == "approved").order_by(Device.hostname)
        ).all()
        pcs = [d for d in room_devices if d.hostname.startswith("HO-R1-PC")]
        protect = pcs[0]
        protect.power_protect = True
        off = pcs[1]
        off.last_online_state = "offline"
        mesh.nodes[str(off.mesh_node_id)].online = False
        sync_nodes(db, mesh)
        db.commit()
        excluded, busy = pcs[2].id, pcs[3].hostname
        protect_id, off_id = protect.id, off.id
    logged_in[busy] = ["ramesh"]
    logged_in["HO-R1-SPC01"] = ["desk", "pankaj", "sujeet"]
    sid = add_schedule(admin, target_ids=[ho_r1], exclude_device_ids=[excluded])

    with sm(admin)() as db:
        ids = power.run_due_schedules(db, admin.app.state.provider, WED_2102)  # type: ignore[attr-defined]
        assert len(ids) == 1
        job = db.get(ControlJob, ids[0])
        assert job is not None
        assert (job.kind, job.created_by, job.schedule_id) == ("power.shutdown", "Schedule: Evening shutdown", sid)
        assert job.params == {"action": "shutdown", "warn_minutes": 5}
        assert job.expires_at is not None and job.expires_at - job.created_at == timedelta(minutes=30)
        by = {t.device.hostname: (t.status, t.reason) for t in job.targets}
        assert protect_id not in {t.device_id for t in job.targets}  # never switch off: not on the job at all
        assert excluded not in {t.device_id for t in job.targets}
        assert by["HO-R1-SPC01"] == ("refused", "3 users are logged in (shared PC)")
        assert by["HO-R1-TRD01"] == ("refused", "Trading PC during market hours (MCX open until 23:30)")
        assert by[busy] == ("skipped", "Someone is logged in (ramesh)")
        assert by[next(h for h, _ in by.items() if dev_id(admin, h) == off_id)] == ("skipped", "The PC is off")
        queued = [h for h, (st, _) in by.items() if st == "queued"]
        assert len(queued) == len(pcs) - 4
        assert job.title == f"Evening shutdown: Shut down {len(job.targets)} devices"
        # Once a day: the next round finds nothing to do.
        assert power.run_due_schedules(db, None, WED_2102 + timedelta(minutes=1)) == []
        s = db.get(PowerSchedule, sid)
        assert s is not None and s.last_run_at == WED_2102
        entry = db.scalars(select(AuditLog).where(AuditLog.action == "power.schedule_run")).one()
        assert entry.username == "Schedule: Evening shutdown" and entry.target_id == sid
        assert entry.detail["job_id"] == job.id and entry.detail["refused"] == 2 and entry.detail["left_out"] == 2

    while admin.app.state.jobs.run_due(wait_for_results=True):  # type: ignore[attr-defined]
        pass  # the runner starts at most 16 targets per round
    assert len(mesh.calls_of("run_command")) == len(queued)
    assert all("/s /t 300" in c.args["script"] for c in mesh.calls_of("run_command"))


def test_without_skip_if_user_active_logged_in_pcs_get_the_warning(
    admin: TestClient, mesh: FakeMesh, logged_in: dict[str, list[str]], clock: Callable[[datetime], None]
) -> None:
    logged_in["HO-R1-PC05"] = ["neha"]
    pc = dev_id(admin, "HO-R1-PC05")
    sid = add_schedule(admin, target="devices", target_ids=[pc], skip_if_user_active=False, action="restart")
    with sm(admin)() as db:
        s = db.get(PowerSchedule, sid)
        assert s is not None
        plan = power.plan_schedule(db, s, admin.app.state.provider, SAT_2102)  # type: ignore[attr-defined]
        assert [d.id for d in plan.switched] == [pc] and plan.skipped == {} and plan.refused == {}


def test_schedule_loop_runs_a_due_schedule(
    admin: TestClient, mesh: FakeMesh, logged_in: dict[str, list[str]], clock: Callable[[datetime], None]
) -> None:
    clock(ist(2026, 10, 3, 9, 1))  # Saturday morning: no market
    add_schedule(admin, name="Saturday restart", action="restart", time_ist="09:00", days=["sat"], target="all")

    async def once() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(
            power.schedule_loop(
                sm(admin),
                admin.app.state.jobs,  # type: ignore[attr-defined]
                admin.app.state.settings,  # type: ignore[attr-defined]
                stop,
                provider=admin.app.state.provider,  # type: ignore[attr-defined]
            )
        )
        for _ in range(100):
            await asyncio.sleep(0.05)
            with sm(admin)() as db:
                if db.scalar(select(ControlJob.id).where(ControlJob.schedule_id.is_not(None))):
                    break
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(once())
    with sm(admin)() as db:
        jobs = db.scalars(select(ControlJob).where(ControlJob.schedule_id.is_not(None))).all()
        assert len(jobs) == 1 and jobs[0].created_by == "Schedule: Saturday restart"
        # Every approved agent PC / server of every branch, minus nobody: all devices of the "all" target.
        agent_devices = db.scalars(
            select(Device).where(
                Device.state == "approved", Device.discovered_by == "agent", Device.type.in_(power.POWER_TYPES)
            )
        ).all()
        assert len(jobs[0].targets) == len(agent_devices)


# ---- the API -------------------------------------------------------------------------------------------------------


def body(**kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": "Branch 1 evening",
        "action": "shutdown",
        "time_ist": "21:00",
        "days": ["fri", "mon", "wed"],
        "target": "branches",
        "target_ids": [],
        "warn_minutes": 5,
        "skip_if_user_active": True,
        "enabled": True,
    }
    out.update(kw)
    return out


def test_crud_with_step_up_validation_and_audit(
    admin: TestClient, mesh: FakeMesh, logged_in: dict[str, list[str]], clock: Callable[[datetime], None]
) -> None:
    br1 = branch_id(admin, "BR1")
    r = admin.post("/api/power/schedules", json=body(target_ids=[br1]))
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin)
    for bad, field in (
        (body(target_ids=[br1], time_ist="9pm"), "time_ist"),
        (body(target_ids=[br1], days=[]), "days"),
        (body(target_ids=[]), "target_ids"),
        (body(target_ids=[br1], warn_minutes=90), "warn_minutes"),
        (body(target_ids=[br1], name="   "), "name"),
    ):
        r = admin.post("/api/power/schedules", json=bad)
        assert r.status_code == 422 and field in r.json()["detail"], (field, r.text)
    assert admin.post("/api/power/schedules", json=body(target_ids=[999999])).status_code == 404
    pc = dev_id(admin, "BR1-R1-PC01")
    r = admin.post("/api/power/schedules", json=body(target_ids=[br1], exclude_device_ids=[pc], time_ist="9:05"))
    assert r.status_code == 422  # "9:05" is not HH:MM
    r = admin.post("/api/power/schedules", json=body(target_ids=[br1], exclude_device_ids=[pc]))
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["days"] == ["mon", "wed", "fri"] and s["targets"] == [{"id": br1, "name": "Branch 1"}]
    assert s["excludes"] == [{"id": pc, "name": "BR1-R1-PC01"}] and s["created_by"] == "admin"
    assert s["last_run_at"] is None and s["last_job_id"] is None and s["next_run_at"] is not None

    listed = admin.get("/api/power/schedules").json()
    assert listed["total"] == 1 and listed["warn_minutes_default"] == 5

    r = admin.patch(
        f"/api/power/schedules/{s['id']}", json={"target": "rooms", "target_ids": [room_id(admin, "BR1", "R2")]}
    )
    assert r.status_code == 200 and r.json()["targets"][0]["name"] == "Branch 1 / Stores"
    r = admin.patch(f"/api/power/schedules/{s['id']}", json={"enabled": False, "time_ist": "22:30"})
    assert r.json()["enabled"] is False and r.json()["next_run_at"] is None and r.json()["time_ist"] == "22:30"
    with sm(admin)() as db:
        actions = [a.action for a in db.scalars(select(AuditLog).where(AuditLog.target_type == "power_schedule"))]
        update = db.scalars(select(AuditLog).where(AuditLog.action == "power.schedule_update")).all()[-1]
    assert actions == ["power.schedule_create", "power.schedule_update", "power.schedule_update"]
    assert update.detail["enabled"] == {"from": True, "to": False}

    # Run now, then delete: the job stays (without the link to the schedule).
    run = admin.post(f"/api/power/schedules/{s['id']}/run-now").json()
    assert run["schedule_id"] == s["id"] and run["created_by"] == "admin" and run["title"].endswith("(run now)")
    assert admin.get("/api/power/schedules").json()["items"][0]["last_job_id"] == run["id"]
    assert admin.get("/api/power/schedules").json()["items"][0]["last_run_at"] is None  # the daily run still happens
    assert admin.delete(f"/api/power/schedules/{s['id']}").status_code == 204
    assert admin.get("/api/power/schedules").json()["total"] == 0
    with sm(admin)() as db:
        j = db.get(ControlJob, run["id"])
        assert j is not None and j.schedule_id is None
        assert db.scalar(select(AuditLog.id).where(AuditLog.action == "power.schedule_delete")) is not None


def test_preview_and_run_now(
    admin: TestClient, mesh: FakeMesh, logged_in: dict[str, list[str]], clock: Callable[[datetime], None]
) -> None:
    ho_r1 = room_id(admin, "HO", "R1")
    pcs = [dev_id(admin, h) for h in ("HO-R1-PC01", "HO-R1-PC02")]
    with sm(admin)() as db:
        d = db.get(Device, pcs[1])
        assert d is not None
        d.power_protect = True
        db.commit()
    logged_in["HO-R1-PC03"] = ["amit"]
    logged_in["HO-R1-SPC01"] = ["desk", "pankaj"]
    step_up(admin)
    s = admin.post(
        "/api/power/schedules", json=body(target="rooms", target_ids=[ho_r1], exclude_device_ids=[pcs[0]])
    ).json()
    clock(WED_2102)
    p = admin.get(f"/api/power/schedules/{s['id']}/preview").json()
    left = {x["hostname"]: x["reason"] for x in p["left_out"]}
    assert left == {"HO-R1-PC01": "Excluded in this schedule", "HO-R1-PC02": "Marked never switch off"}
    assert {x["hostname"]: x["reason"] for x in p["refused"]} == {
        "HO-R1-SPC01": "2 users are logged in (shared PC)",
        "HO-R1-TRD01": "Trading PC during market hours (MCX open until 23:30)",
    }
    assert {x["hostname"]: x["reason"] for x in p["skipped"]} == {"HO-R1-PC03": "Someone is logged in (amit)"}
    assert p["included"] and all(x["reason"] is None for x in p["included"])
    assert p["included"][0]["branch_name"] == "Head Office" and p["as_of"] == "2026-09-30T15:32:00Z"

    run = admin.post(f"/api/power/schedules/{s['id']}/run-now").json()
    assert run["counts"]["refused"] == 2 and run["counts"]["skipped"] == 1
    assert run["counts"]["queued"] == len(p["included"])
    with sm(admin)() as db:
        per_device = db.scalars(select(AuditLog).where(AuditLog.action == "power.shutdown")).all()
        assert len(per_device) == run["counts"]["total"]
        assert db.scalar(select(AuditLog.id).where(AuditLog.action == "power.schedule_run_now")) is not None


def test_staff_see_and_change_only_schedules_fully_in_their_scope(
    admin: TestClient, mesh: FakeMesh, logged_in: dict[str, list[str]], clock: Callable[[datetime], None]
) -> None:
    br1, br2 = branch_id(admin, "BR1"), branch_id(admin, "BR2")
    step_up(admin)
    everything = admin.post("/api/power/schedules", json=body(name="All", target="all")).json()
    both = admin.post("/api/power/schedules", json=body(name="Both", target_ids=[br1, br2])).json()
    staff = staff_client(admin, "br1sched", ["devices.view", "power.schedule"], {"all": False, "branch_ids": [br1]})
    viewer = staff_client(admin, "br1viewer", ["devices.view"], {"all": False, "branch_ids": [br1]})
    assert viewer.get("/api/power/schedules").status_code == 403
    # Restarting PCs by hand (power.control) doesn't open the schedules: they have their own switch.
    switcher = staff_client(admin, "br1switch", ["devices.view", "power.control"], {"all": False, "branch_ids": [br1]})
    assert switcher.get("/api/power/schedules").status_code == 403

    assert staff.get("/api/power/schedules").json()["items"] == []
    step_up(staff, STAFF_PASSWORD)
    assert staff.post("/api/power/schedules", json=body(target="all")).status_code == 403
    assert staff.post("/api/power/schedules", json=body(target_ids=[br1, br2])).status_code == 404
    ho_room = room_id(admin, "HO", "R1")
    assert staff.post("/api/power/schedules", json=body(target="rooms", target_ids=[ho_room])).status_code == 404
    rdp = dev_id(admin, "HO-SR-RDP01")  # serves Branch 1: seen, but not managed
    assert staff.post("/api/power/schedules", json=body(target="devices", target_ids=[rdp])).status_code == 403
    mine = staff.post("/api/power/schedules", json=body(name="Mine", target_ids=[br1]))
    assert mine.status_code == 201
    assert [x["name"] for x in staff.get("/api/power/schedules").json()["items"]] == ["Mine"]
    for sid in (everything["id"], both["id"]):
        assert staff.patch(f"/api/power/schedules/{sid}", json={"enabled": False}).status_code == 404
        assert staff.get(f"/api/power/schedules/{sid}/preview").status_code == 404
        assert staff.post(f"/api/power/schedules/{sid}/run-now").status_code == 404
        assert staff.delete(f"/api/power/schedules/{sid}").status_code == 404
    # Moving their own schedule outside the scope is refused.
    r = staff.patch(f"/api/power/schedules/{mine.json()['id']}", json={"target_ids": [br2]})
    assert r.status_code == 404
    assert len(admin.get("/api/power/schedules").json()["items"]) == 3
