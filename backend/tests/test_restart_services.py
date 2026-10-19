"""Request 116: POST /devices/{id}/agent/restart-services through MeshCentral."""

from __future__ import annotations

import pytest
from conftest import staff_client
from control_helpers import audit_rows, dev_id, link_devices, step_up
from fastapi.testclient import TestClient

from app.bootstrap import DEV_ADMIN_PASSWORD
from app.mesh import CommandResult

PC = "HO-R1-PC01"


def test_restart_runs_the_script_and_is_audited(admin: TestClient) -> None:
    mesh = link_devices(admin, [PC])
    device = dev_id(admin, PC)
    step_up(admin, DEV_ADMIN_PASSWORD)
    said = "WMI helper stopped (2); Orbit Monitor restarted (OrbitMonitor); Orbit Remote restarts in 15 seconds"
    mesh.outputs[next(iter(mesh.nodes))] = CommandResult(ok=True, output=f"ORBIT-RESTART|{said}", exit_code=0)
    r = admin.post(f"/api/devices/{device}/agent/restart-services")
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "message": said}
    script = mesh.calls_of("run_command")[-1].args["script"]
    assert "WmiPrvSE" in script and "OrbitMonitor" in script and "'Mesh Agent'" in script
    row = audit_rows(admin, "agent.restart_services")[-1]
    assert row["result"] == "ok" and row["output"] == said
    # Once every 2 minutes per PC.
    assert admin.post(f"/api/devices/{device}/agent/restart-services").status_code == 429


def test_trading_pc_waits_for_the_market_close(admin: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Same rule as agent updates: a trading PC's Orbit services restart only after the close; nothing runs."""
    import app.routers.restart_services as rs

    held = "Trading PC: it updates after the market closes (NSE, BSE open until 15:30 IST)"
    monkeypatch.setattr(rs, "market_hold", lambda _db, _d, _now: held)
    mesh = link_devices(admin, [PC])
    device = dev_id(admin, PC)
    step_up(admin, DEV_ADMIN_PASSWORD)
    r = admin.post(f"/api/devices/{device}/agent/restart-services")
    assert r.status_code == 409 and r.json()["code"] == "market_hours"
    assert "restart its Orbit services after the market closes" in r.json()["detail"]
    assert not mesh.calls_of("run_command")
    assert audit_rows(admin, "agent.restart_services")[-1]["result"] == "refused"


def test_partial_failure_and_rights(admin: TestClient) -> None:
    mesh = link_devices(admin, [PC])
    device = dev_id(admin, PC)
    step_up(admin, DEV_ADMIN_PASSWORD)
    said = "WMI helper stopped (0); Orbit Monitor not restarted: Access denied; Orbit Remote restarts in 15 seconds"
    mesh.outputs[next(iter(mesh.nodes))] = CommandResult(ok=True, output=f"ORBIT-RESTART|{said}", exit_code=0)
    body = admin.post(f"/api/devices/{device}/agent/restart-services").json()
    assert body["ok"] is False and "Access denied" in body["message"]
    assert audit_rows(admin, "agent.restart_services")[-1]["result"] == "failed"
    viewer = staff_client(admin, "restart.viewer", ["devices.view", "remote.control"], {"all": True})
    assert viewer.post(f"/api/devices/{device}/agent/restart-services").status_code == 403
