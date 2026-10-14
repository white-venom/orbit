"""Power actions (app/power.py, routers/power.py): the handlers and what they send to MeshCentral, the guard rules
(never switch off, users logged in, trading PCs in market hours), force for super admins only, the endpoints and
their audit entries."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import power
from app.app_settings import set_setting
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.errors import ApiError
from app.mesh import CommandResult, FakeMesh, MeshNodeInfo
from app.mesh.sync import sync_nodes
from app.models import AuditLog, ControlJob, Device, Event
from app.providers.base import LiveUser, LiveUsers

WED_MARKET = datetime(2026, 9, 30, 5, 30, tzinfo=UTC)  # Wednesday 11:00 IST: NSE, BSE and MCX open
WED_EVENING = datetime(2026, 9, 30, 16, 0, tzinfo=UTC)  # Wednesday 21:30 IST: only MCX (until 23:30)
SATURDAY = datetime(2026, 10, 3, 6, 0, tzinfo=UTC)  # no market

Users = dict[str, list[tuple[str, str | None]]]  # hostname -> [(username, client name or None)]


def sm(c: TestClient) -> Any:
    return c.app.state.sessionmaker  # type: ignore[attr-defined]


def dev_id(c: TestClient, hostname: str) -> int:
    with sm(c)() as db:
        found = db.scalar(select(Device.id).where(Device.hostname == hostname, Device.state != "retired"))
        assert found is not None, hostname
        return int(found)


def step_up(c: TestClient, password: str = DEV_ADMIN_PASSWORD) -> None:
    assert c.post("/api/auth/step-up", json={"password": password}).status_code == 200


def audit(c: TestClient, action: str) -> list[dict[str, Any]]:
    with sm(c)() as db:
        rows = db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()
        return [{"username": r.username, "target_id": r.target_id, **r.detail} for r in rows]


@pytest.fixture
def mesh(admin: TestClient) -> FakeMesh:
    """A fresh fake MeshCentral that knows every demo device with a node id, all online."""
    fake = FakeMesh()
    admin.app.state.mesh = fake  # type: ignore[attr-defined]
    admin.app.state.jobs.mesh = fake  # type: ignore[attr-defined]
    with sm(admin)() as db:
        for d in db.scalars(select(Device).where(Device.mesh_node_id.is_not(None))):
            fake.nodes[str(d.mesh_node_id)] = MeshNodeInfo(node_id=str(d.mesh_node_id), name=d.hostname, online=True)
        sync_nodes(db, fake)
    return fake


@pytest.fixture
def users(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Users], None]]:
    """Sets who is logged in (by hostname); devices not listed have no fresh data."""
    table: dict[int, list[tuple[str, str | None]]] = {}

    def fake(devices: list[Device]) -> dict[int, LiveUsers]:
        return {
            d.id: LiveUsers(
                users=[
                    LiveUser(session_id=i + 1, username=u, state="active", client_name=client)
                    for i, (u, client) in enumerate(table[d.id])
                ]
            )
            for d in devices
            if d.id in table
        }

    monkeypatch.setattr(admin.app.state.provider, "users", fake)  # type: ignore[attr-defined]

    def set_users(by_host: Users) -> None:
        table.clear()
        for host, sessions in by_host.items():
            table[dev_id(admin, host)] = sessions

    yield set_users


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    def set_now(now: datetime) -> None:
        monkeypatch.setattr(power, "utcnow", lambda: now)

    set_now(SATURDAY)
    return set_now


def node(c: TestClient, hostname: str) -> str:
    with sm(c)() as db:
        d = db.scalar(select(Device).where(Device.hostname == hostname))
        assert d is not None and d.mesh_node_id
        return str(d.mesh_node_id)


def run_jobs(c: TestClient) -> None:
    c.app.state.jobs.run_due(wait_for_results=True)  # type: ignore[attr-defined]


def job(c: TestClient, job_id: int) -> ControlJob:
    with sm(c)() as db:
        j = db.get(ControlJob, job_id)
        assert j is not None
        _ = [(t.status, t.reason, t.output) for t in j.targets]
        db.expunge_all()
        return j


# ---- handlers ------------------------------------------------------------------------------------------------------


def test_restart_with_a_warning_runs_shutdown_exe_with_a_countdown(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({"HO-R1-PC01": [("ramesh", None)]})
    step_up(admin)
    pc = dev_id(admin, "HO-R1-PC01")
    r = admin.post(f"/api/devices/{pc}/power", json={"action": "restart"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "power.restart" and body["title"] == "Restart HO-R1-PC01 (5 min warning)"
    assert body["params"] == {"action": "restart", "warn_minutes": 5} and body["forced"] is False
    assert [t["status"] for t in body["targets"]] == ["queued"] and body["counts"]["queued"] == 1
    run_jobs(admin)
    t = job(admin, body["id"]).targets[0]
    assert t.status == "ok" and t.output == "Restarting in 5 min (the logged-in users see a countdown)"
    call = mesh.calls_of("run_command")[-1]
    assert call.node_ids == [node(admin, "HO-R1-PC01")]
    assert call.args["script"].startswith(
        'shutdown.exe /r /t 300 /d p:0:0 /c "IT will restart this PC in 5 minutes. Save your work."'
    )
    assert call.args["as_user"] is False  # as SYSTEM
    assert mesh.calls_of("power") == []


def test_without_a_warning_meshcentral_switches_at_once(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({"HO-R1-PC01": [("ramesh", None)]})
    step_up(admin)
    pc = dev_id(admin, "HO-R1-PC01")
    ids = []
    for action in ("shutdown", "sleep"):
        r = admin.post(f"/api/devices/{pc}/power", json={"action": action, "warn_minutes": 0})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    run_jobs(admin)
    assert [c.args["action"] for c in mesh.calls_of("power")] == ["shutdown", "sleep"]
    assert [job(admin, i).targets[0].output for i in ids] == ["Shutdown sent", "Sleep sent"]
    assert job(admin, ids[0]).title == "Shut down HO-R1-PC01"


def test_wake_works_on_an_offline_pc_and_cancel_reads_the_exit_code(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({})
    step_up(admin)
    pc = dev_id(admin, "HO-R1-PC02")
    nid = node(admin, "HO-R1-PC02")
    mesh.nodes[nid].online = False
    with sm(admin)() as db:
        sync_nodes(db, mesh)
    wake = admin.post(f"/api/devices/{pc}/power", json={"action": "wake"}).json()
    run_jobs(admin)
    t = job(admin, wake["id"]).targets[0]
    # Sent; the job then waits for the PC to come back (tests/test_wake.py).
    assert t.status == "running" and t.output.startswith("MeshCentral sent the wake-up")  # type: ignore[union-attr]
    assert mesh.calls_of("wake")[-1].node_ids == [nid]

    # Cancel: "nothing to cancel" is fine; another error fails with the code.
    mesh.nodes[nid].online = True
    with sm(admin)() as db:
        sync_nodes(db, mesh)
    mesh.outputs[nid] = CommandResult(ok=True, output="ORBIT-EXIT 1116\n")
    nothing = admin.post(f"/api/devices/{pc}/power", json={"action": "cancel"}).json()
    run_jobs(admin)
    t = job(admin, nothing["id"]).targets[0]
    assert (t.status, t.output) == ("ok", "Nothing to cancel")
    assert mesh.calls_of("run_command")[-1].args["script"].startswith("shutdown.exe /a")
    mesh.outputs[nid] = CommandResult(ok=True, output="ORBIT-EXIT 5\n")
    failed = admin.post(f"/api/devices/{pc}/power", json={"action": "cancel"}).json()
    run_jobs(admin)
    t = job(admin, failed["id"]).targets[0]
    assert (t.status, t.reason, t.exit_code) == ("failed", "Windows refused the cancel command (exit code 5)", 5)


def test_a_restart_already_pending_fails_with_a_plain_reason(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({"HO-R1-PC01": [("ramesh", None)]})
    step_up(admin)
    mesh.outputs[node(admin, "HO-R1-PC01")] = CommandResult(ok=True, output="ORBIT-EXIT 1190")
    r = admin.post(f"/api/devices/{dev_id(admin, 'HO-R1-PC01')}/power", json={"action": "shutdown", "warn_minutes": 1})
    run_jobs(admin)
    t = job(admin, r.json()["id"]).targets[0]
    assert t.status == "failed" and t.reason == "A restart or shutdown is already pending on this PC (cancel it first)"
    assert (
        '/s /t 60 /d p:0:0 /c "IT will shut down this PC in 1 minute. Save your work."'
        in (mesh.calls_of("run_command")[-1].args["script"])
    )


# ---- guard rules ---------------------------------------------------------------------------------------------------


def test_guard_rules_refuse_with_plain_reasons(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users(
        {
            "HO-SR-RDP01": [("a", "BR1-R1-PC01"), ("b", "BR1-R1-PC02"), ("c", "BR1-R1-PC03")],
            "HO-R1-SPC01": [("desk", None), ("pankaj", "HO-R3-PC02")],
            "HO-R1-PC01": [("ramesh", None)],  # one person at the console: warned, not refused
            "HO-R1-PC02": [("neha", "HO-R3-PC09")],  # someone works on it by Remote Desktop
            "HO-R1-PC03": [("amit", None), ("pooja", None)],  # two sessions (fast user switching)
            "HO-R1-TRD01": [("dealer", None)],
        }
    )
    with sm(admin)() as db:
        names = ["HO-SR-RDP01", "HO-R1-SPC01", "HO-R1-PC01", "HO-R1-PC02", "HO-R1-PC03", "HO-R1-TRD01", "HO-R1-PC04"]
        devices = [db.scalar(select(Device).where(Device.hostname == n)) for n in names]
        assert all(devices)
        devices[-1].power_protect = True  # type: ignore[union-attr]
        db.flush()
        refused = power.power_refusals(
            db,
            devices,
            "restart",
            forced=False,
            user=None,
            provider=admin.app.state.provider,  # type: ignore[attr-defined, arg-type]
        )
        by_name = {d.hostname: refused.get(d.id) for d in devices}  # type: ignore[union-attr]
        assert by_name == {
            "HO-SR-RDP01": "3 users are logged in (RDP server)",
            "HO-R1-SPC01": "2 users are logged in (shared PC)",
            "HO-R1-PC01": None,
            "HO-R1-PC02": "1 user is logged in (Remote Desktop from HO-R3-PC09)",
            "HO-R1-PC03": "2 users are logged in",
            "HO-R1-TRD01": None,  # Saturday: no market
            "HO-R1-PC04": "Marked never switch off",
        }
        # Wake and cancel are never refused.
        assert power.power_refusals(db, devices, "wake", forced=False, user=None) == {}
        assert power.power_refusals(db, devices, "cancel", forced=False, user=None) == {}
        db.rollback()


def test_trading_pcs_are_refused_while_a_traded_segment_is_open(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({"HO-R1-TRD01": [("dealer", None)], "HO-R1-PC01": [("ramesh", None)]})
    with sm(admin)() as db:
        trd = db.scalar(select(Device).where(Device.hostname == "HO-R1-TRD01"))
        office = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC01"))
        assert trd is not None and office is not None

        def reason(now: datetime) -> str | None:
            return power.power_refusals(db, [trd, office], "shutdown", forced=False, user=None, now=now).get(trd.id)

        # The demo trades NSE, BSE and MCX (MCX until 23:30): the latest close is named.
        assert reason(WED_MARKET) == "Trading PC during market hours (MCX open until 23:30)"
        assert reason(WED_EVENING) == "Trading PC during market hours (MCX open until 23:30)"
        assert reason(SATURDAY) is None
        # An office PC (not on the trading LAN) is never refused for market hours...
        assert power.power_refusals(db, [office], "shutdown", forced=False, user=None, now=WED_MARKET) == {}
        # ...unless it is marked "Trading PC" (a dealer PC on the office LAN, like the live trader PC).
        office.trading_pc = True
        assert power.power_refusals(db, [office], "shutdown", forced=False, user=None, now=WED_EVENING) == {
            office.id: "Trading PC during market hours (MCX open until 23:30)"
        }
        # The setting switches the rule off.
        set_setting(db, "power.market_hours_guard", False, None)
        assert reason(WED_MARKET) is None
        db.rollback()


def test_trading_pc_flag_endpoint(admin: TestClient, mesh: FakeMesh) -> None:
    with sm(admin)() as db:
        office = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC01"))
        assert office is not None and office.trading_pc is False
        device_id = office.id
    assert admin.get(f"/api/devices/{device_id}/power").json()["trading_pc"] is False
    r = admin.post(f"/api/devices/{device_id}/trading-pc", json={"on": True})
    assert r.status_code == 200 and r.json() == {"device_id": device_id, "trading_pc": True}
    assert admin.get(f"/api/devices/{device_id}/power").json()["trading_pc"] is True
    with sm(admin)() as db:
        entry = db.scalars(select(AuditLog).where(AuditLog.action == "power.trading_pc")).one()
        assert entry.target_id == device_id and entry.detail["on"] is True and entry.detail["was"] is False

    # Clearing a protection lowers the rules: "Confirm it's you" first, and a warning event (security review B10).
    r = admin.post(f"/api/devices/{device_id}/trading-pc", json={"on": False})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert admin.get(f"/api/devices/{device_id}/power").json()["trading_pc"] is True
    step_up(admin)
    assert admin.post(f"/api/devices/{device_id}/trading-pc", json={"on": False}).json()["trading_pc"] is False
    assert admin.post(f"/api/devices/{device_id}/power-protect", json={"on": True}).status_code == 200
    assert admin.post(f"/api/devices/{device_id}/power-protect", json={"on": False}).json()["power_protect"] is False
    with sm(admin)() as db:
        events = db.scalars(select(Event).where(Event.kind == "power_rule_cleared", Event.device_id == device_id)).all()
        assert [e.severity for e in events] == ["warning", "warning"]
        assert any('"Trading PC" cleared by' in e.title for e in events)
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "power.trading_pc")).all()
        refused = [a.detail for a in rows if a.detail.get("result") == "refused"]
        assert [d["reason"] for d in refused] == ["step_up_required"]


def test_market_hours_follow_the_trading_lines(admin: TestClient) -> None:
    from app.models import Line

    with sm(admin)() as db:
        for ln in db.scalars(select(Line).where(Line.kind == "exchange")):
            db.delete(ln)
        db.flush()
        # No trading lines yet: every segment, so the MCX evening session is covered too.
        assert power.market_open_now(db, WED_MARKET) == (["MCX"], "23:30")
        assert power.market_open_now(db, WED_EVENING) == (["MCX"], "23:30")
        db.add(Line(name="X", kind="exchange", isp="Tata", segments=["NSE", "BSE"], exchange="NSE", static_ips=[]))
        db.add(
            Line(
                name="Y",
                kind="exchange",
                isp="Airtel",
                segments=["NCDEX"],
                exchange="NCDEX",
                static_ips=[],
                market_hours={"start": "10:00", "end": "15:30", "days": [0, 1, 2, 3, 4]},
            )
        )
        db.flush()
        assert power.market_open_now(db, WED_MARKET) == (["NSE", "BSE", "NCDEX"], "15:30")
        db.rollback()


def test_rdp_server_without_fresh_user_data_counts_as_busy(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({})  # nobody reports
    with sm(admin)() as db:
        rdp = db.scalar(select(Device).where(Device.hostname == "HO-SR-RDP01"))
        pc = db.scalar(select(Device).where(Device.hostname == "HO-R1-PC01"))
        assert rdp is not None and pc is not None
        refused = power.power_refusals(db, [rdp, pc], "restart", forced=False, user=None, provider=None)
        assert refused == {rdp.id: "No fresh data on who is logged in (RDP server)"}


def test_refused_device_shows_on_the_job_and_nothing_is_sent(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({"HO-SR-RDP01": [("a", "BR1-R1-PC01"), ("b", "BR1-R1-PC02")]})
    step_up(admin)
    rdp = dev_id(admin, "HO-SR-RDP01")
    r = admin.post(f"/api/devices/{rdp}/power", json={"action": "restart"})
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "done" and body["counts"]["refused"] == 1
    assert body["targets"][0]["reason"] == "2 users are logged in (RDP server)"
    run_jobs(admin)
    assert mesh.calls == []
    entry = audit(admin, "power.restart")[-1]
    assert entry["result"] == "refused" and entry["reason"] == "2 users are logged in (RDP server)"
    assert entry["job_id"] == body["id"]


def test_super_admin_force_is_audited_and_staff_force_is_refused(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({"HO-SR-RDP01": [("a", "BR1-R1-PC01"), ("b", "BR1-R1-PC02")]})
    step_up(admin)
    rdp = dev_id(admin, "HO-SR-RDP01")
    r = admin.post(f"/api/devices/{rdp}/power", json={"action": "restart", "force": True, "warn_minutes": 10})
    assert r.status_code == 201
    body = r.json()
    assert body["forced"] is True and body["targets"][0]["status"] == "queued"
    entry = audit(admin, "power.restart")[-1]
    assert entry["result"] == "ok" and entry["forced"] is True
    assert entry["overrode"] == "2 users are logged in (RDP server)" and entry["warn_minutes"] == 10
    run_jobs(admin)
    assert "/r /t 600" in mesh.calls_of("run_command")[-1].args["script"]

    # A force that overrides nothing is not marked forced.
    users({"HO-R1-PC01": [("ramesh", None)]})
    pc = dev_id(admin, "HO-R1-PC01")
    assert admin.post(f"/api/devices/{pc}/power", json={"action": "restart", "force": True}).json()["forced"] is False

    # Staff: force is a 403 (audited), even with the right and the device in scope.
    br1 = branch_id(admin, "BR1")
    staff = staff_client(admin, "br1power", ["devices.view", "power.control"], {"all": False, "branch_ids": [br1]})
    step_up(staff, STAFF_PASSWORD)
    br1pc = dev_id(admin, "BR1-R1-PC01")
    r = staff.post(f"/api/devices/{br1pc}/power", json={"action": "shutdown", "force": True})
    assert r.status_code == 403 and r.json()["detail"] == "Only a super admin can force a power action"
    assert audit(admin, "power.shutdown")[-1]["reason"] == "force_not_allowed"
    with pytest.raises(ApiError, match="super admin"), sm(admin)() as db:
        power.power_refusals(db, [], "restart", forced=True, user=None)


def test_endpoint_rights_scope_and_step_up(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({})
    br1 = branch_id(admin, "BR1")
    no_right = staff_client(admin, "br1view", ["devices.view"], {"all": False, "branch_ids": [br1]})
    pc = dev_id(admin, "BR1-R1-PC01")
    assert no_right.post(f"/api/devices/{pc}/power", json={"action": "wake"}).status_code == 403
    assert no_right.get(f"/api/devices/{pc}/power").status_code == 403
    staff = staff_client(admin, "br1pwr", ["devices.view", "power.control"], {"all": False, "branch_ids": [br1]})
    # The step-up is asked last.
    r = staff.post(f"/api/devices/{pc}/power", json={"action": "wake"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    # A head office PC is outside the scope: 404; the RDP server serving Branch 1 is view only: 403.
    assert staff.post(f"/api/devices/{dev_id(admin, 'HO-R1-PC01')}/power", json={"action": "wake"}).status_code == 404
    assert staff.get(f"/api/devices/{dev_id(admin, 'HO-SR-RDP01')}/power").status_code == 403
    step_up(staff, STAFF_PASSWORD)
    r = staff.post(f"/api/devices/{pc}/power", json={"action": "wake"})
    assert r.status_code == 201 and r.json()["created_by"] == "br1pwr"
    assert admin.post(f"/api/devices/{pc}/power", json={"action": "reboot"}).status_code in (403, 422)
    step_up(admin)
    assert admin.post(f"/api/devices/{pc}/power", json={"action": "reboot"}).status_code == 422
    assert admin.post(f"/api/devices/{pc}/power", json={"action": "restart", "warn_minutes": 61}).status_code == 422


def test_power_info_for_the_device_menu(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({"HO-R1-SPC01": [("desk", None), ("pankaj", "HO-R3-PC02")], "HO-R1-PC01": [("ramesh", None)]})
    info = admin.get(f"/api/devices/{dev_id(admin, 'HO-R1-SPC01')}/power").json()
    assert info["refusals"] == {
        "restart": "2 users are logged in (shared PC)",
        "shutdown": "2 users are logged in (shared PC)",
        "sleep": "2 users are logged in (shared PC)",
    }
    assert (info["users"], info["remote_users"], info["can_force"], info["warn_minutes"]) == (2, 1, True, 5)
    assert info["linked"] is True and info["online"] is True and info["power_protect"] is False
    assert info["skips"]["wake"] == "Already on"

    pc = dev_id(admin, "HO-R1-PC01")
    info = admin.get(f"/api/devices/{pc}/power").json()
    assert set(info["refusals"].values()) == {None}
    # MeshCentral and the monitoring both say off: nothing to switch off (the job skips it too).
    mesh.nodes[node(admin, "HO-R1-PC01")].online = False
    with sm(admin)() as db:
        sync_nodes(db, mesh)
        d = db.get(Device, pc)
        assert d is not None
        d.last_online_state = "offline"
        db.commit()
    info = admin.get(f"/api/devices/{pc}/power").json()
    assert info["online"] is False and info["skips"]["shutdown"] == "The PC is off" and info["skips"]["wake"] is None
    step_up(admin)
    body = admin.post(f"/api/devices/{pc}/power", json={"action": "shutdown"}).json()
    assert body["targets"][0]["status"] == "skipped" and body["targets"][0]["reason"] == "The PC is off"


def test_never_switch_off_toggle_is_audited_and_scoped(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users({"BR1-R1-PC01": [("x", None)]})
    br1 = branch_id(admin, "BR1")
    staff = staff_client(admin, "br1prot", ["devices.view", "power.control"], {"all": False, "branch_ids": [br1]})
    pc = dev_id(admin, "BR1-R1-PC01")
    r = staff.post(f"/api/devices/{pc}/power-protect", json={"on": True})
    assert r.status_code == 200 and r.json() == {"device_id": pc, "power_protect": True}
    assert audit(admin, "power.protect")[-1] | {"username": ""} == {
        "username": "",
        "target_id": pc,
        "target": {"id": pc, "name": "BR1-R1-PC01"},
        "result": "ok",
        "on": True,
        "was": False,
    }
    step_up(staff, STAFF_PASSWORD)
    body = staff.post(f"/api/devices/{pc}/power", json={"action": "restart"}).json()
    assert body["targets"][0]["reason"] == "Marked never switch off"
    # Outside the scope: 404 (audited without the name); the served RDP server: 403.
    ho = dev_id(admin, "HO-R1-PC01")
    assert staff.post(f"/api/devices/{ho}/power-protect", json={"on": True}).status_code == 404
    assert audit(admin, "power.protect")[-1]["target"] == {"id": ho, "name": None}
    rdp = dev_id(admin, "HO-SR-RDP01")
    assert staff.post(f"/api/devices/{rdp}/power-protect", json={"on": True}).status_code == 403
    step_up(admin)  # clearing a protection needs "Confirm it's you"
    assert admin.post(f"/api/devices/{pc}/power-protect", json={"on": False}).json()["power_protect"] is False


def test_bulk_power_run(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    users(
        {
            "HO-R1-PC01": [("a", None)],
            "HO-R1-PC02": [("b", None)],
            "HO-SR-RDP01": [("x", "BR1-R1-PC01"), ("y", "BR1-R1-PC02")],
        }
    )
    ids = [dev_id(admin, h) for h in ("HO-R1-PC01", "HO-R1-PC02", "HO-SR-RDP01")]
    r = admin.post("/api/power/run", json={"device_ids": ids, "action": "restart"})
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    step_up(admin)
    body = admin.post("/api/power/run", json={"device_ids": ids, "action": "restart", "warn_minutes": 2}).json()
    assert body["title"] == "Restart 3 devices (2 min warning)"
    assert [t["status"] for t in body["targets"]] == ["queued", "queued", "refused"]
    run_jobs(admin)
    assert len(mesh.calls_of("run_command")) == 2
    assert [e["result"] for e in audit(admin, "power.restart")] == ["ok", "ok", "refused"]


def test_retry_from_the_jobs_page_rechecks_the_rules_and_keeps_the_short_expiry(
    admin: TestClient, mesh: FakeMesh, users: Callable[[Users], None], clock: Callable[[datetime], None]
) -> None:
    """Jobs page -> Retry failed: a power job goes through its guard rules again (someone may have logged in
    since) and expires after 30 minutes like a new one."""
    users({"HO-R1-PC01": [("ramesh", None)]})
    step_up(admin)
    pc = dev_id(admin, "HO-R1-PC01")
    first = admin.post(f"/api/devices/{pc}/power", json={"action": "restart"}).json()
    with sm(admin)() as db:
        j = db.get(ControlJob, first["id"])
        assert j is not None
        j.targets[0].status, j.status = "failed", "done"
        db.commit()
    # Now an RDP user is on it too: the retry refuses it with the reason, and sends nothing.
    users({"HO-R1-PC01": [("ramesh", None), ("sunil", "BR1-R1-PC02")]})
    r = admin.post(f"/api/jobs/{first['id']}/retry", json={"which": "failed"})
    assert r.status_code == 201, r.text
    retry = job(admin, r.json()["id"])
    assert retry.title.startswith("Retry: ") and [t.status for t in retry.targets] == ["refused"]
    assert retry.expires_at is not None and retry.created_at is not None
    assert (retry.expires_at - retry.created_at).total_seconds() == power.ACTION_EXPIRES.total_seconds()
