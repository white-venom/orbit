"""Request 116 (first part): POST /devices/{id}/agent/check-now starts the PC's updater task through MeshCentral."""

from __future__ import annotations

from conftest import staff_client
from control_helpers import audit_rows, dev_id, link_devices, step_up
from fastapi.testclient import TestClient

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.mesh import CommandResult

PC = "HO-R1-PC01"


def test_check_now_runs_the_update_task(admin: TestClient) -> None:
    mesh = link_devices(admin, [PC])
    device = dev_id(admin, PC)
    step_up(admin, DEV_ADMIN_PASSWORD)
    node = next(iter(mesh.nodes))
    mesh.outputs[node] = CommandResult(
        ok=True, output="SUCCESS|x\nORBIT-CHECK|0|SUCCESS: Attempted to run", exit_code=0
    )
    r = admin.post(f"/api/devices/{device}/agent/check-now")
    assert r.status_code == 200, r.text
    assert r.json()["started"] is True
    call = mesh.calls_of("run_command")[-1]
    assert r"\Orbit\Orbit Agent Update" in call.args["script"] and call.args["as_user"] is False
    row = audit_rows(admin, "agent.check_now")[-1]
    assert row["result"] == "ok" and row["exit_code"] == "0"
    # Twice a minute at most.
    admin.post(f"/api/devices/{device}/agent/check-now")
    r = admin.post(f"/api/devices/{device}/agent/check-now")
    assert r.status_code == 429


def test_a_new_rollout_tells_online_targets_to_check_now(admin: TestClient) -> None:
    from types import SimpleNamespace

    from app.routers import update_now as un

    mesh = link_devices(admin, [PC])
    node = next(iter(mesh.nodes))
    before = len(mesh.calls_of("run_command"))
    un.push_rollout(admin.app, 999, [(dev_id(admin, PC), node)], "admin")
    calls = mesh.calls_of("run_command")[before:]
    assert len(calls) == 1 and r"\Orbit\Orbit Agent Update" in calls[0].args["script"]
    row = audit_rows(admin, "agent.check_now_rollout")[-1]
    assert row["pcs"] == 1 and row["started"] == 1 and row["username"] == "admin"
    # A Linux rollout pushes nothing.
    linux = SimpleNamespace(version=SimpleNamespace(platform="linux"))
    with admin.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert un.rollout_targets(db, linux) == []


def test_check_now_reports_a_failure_and_needs_manage(admin: TestClient) -> None:
    mesh = link_devices(admin, [PC])
    device = dev_id(admin, PC)
    step_up(admin, DEV_ADMIN_PASSWORD)
    mesh.outputs[next(iter(mesh.nodes))] = CommandResult(
        ok=True, output="ORBIT-CHECK|1|ERROR: The system cannot find the file specified.", exit_code=0
    )
    body = admin.post(f"/api/devices/{device}/agent/check-now").json()
    assert body["started"] is False and "cannot find" in body["message"]
    assert audit_rows(admin, "agent.check_now")[-1]["result"] == "failed"
    viewer = staff_client(admin, "check.viewer", ["devices.view", "remote.control"], {"all": True})
    assert viewer.post(f"/api/devices/{device}/agent/check-now").status_code == 403
