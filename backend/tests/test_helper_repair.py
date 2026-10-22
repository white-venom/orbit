"""Request 142: "Repair PC Helper" (app/helper_repair.py, routers/helper_repair.py): the job, the SYSTEM script through
MeshCentral, the one-time download token, the market-hours rule, rights and the result words."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import login, make_settings, staff_client
from control_helpers import audit_rows, dev_id, link_devices, node_of, run_jobs, step_up
from fastapi.testclient import TestClient

from app import helper_repair as hr
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.main import create_app
from app.mesh import CommandResult
from app.timeutil import utcnow

PC = "HO-R1-PC01"
VERSION = "9.9.0"
CA = b"-----BEGIN CERTIFICATE-----\nMIIBfake\n-----END CERTIFICATE-----\n"


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("agent/installer/Install-Orbit.ps1", "# installer")
        z.writestr(hr.CA_MEMBER, CA)
    return buf.getvalue()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"))


@pytest.fixture
def c(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        d = Path(settings.agent_installer_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"Orbit-Agent-Installer-{VERSION}.zip").write_bytes(_zip())
        yield client


def test_repair_makes_a_job_that_runs_the_script_as_system(c: TestClient) -> None:
    mesh = link_devices(c, [PC])
    device = dev_id(c, PC)
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post(f"/api/devices/{device}/agent/repair-helper")
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == hr.KIND
    # One open repair per PC.
    again = c.post(f"/api/devices/{device}/agent/repair-helper")
    assert again.status_code == 409 and again.json()["code"] == "repair_running"
    mesh.outputs[node_of(c, PC)] = CommandResult(ok=True, output="ORBIT-REPAIR|ok|upgrade finished OK", exit_code=0)
    assert run_jobs(c) == 1
    call = mesh.calls_of("run_command")[-1]
    script = call.args["script"]
    assert call.args["as_user"] is False
    assert "/api/agent/repair-installer?token=" in script and "-Upgrade" in script and "-SkipMesh" in script
    assert "installed.json" in script and "Orbit Repair" in script
    job = c.get(f"/api/jobs/{r.json()['id']}").json()
    t = job["targets"][0]
    assert t["status"] == "ok" and t["reason"].startswith("PC Helper repaired")
    row = audit_rows(c, hr.ACTION)[-2]
    assert row["result"] == "ok" and row["installer_version"] == VERSION


def test_market_hours_and_rights(c: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.agent_updates as au

    link_devices(c, [PC])
    device = dev_id(c, PC)
    step_up(c, DEV_ADMIN_PASSWORD)
    held = "Trading PC: it updates after the market closes (NSE open until 15:30 IST)"
    monkeypatch.setattr(au, "market_hold", lambda _db, _d, _now: held)
    r = c.post(f"/api/devices/{device}/agent/repair-helper")
    assert r.status_code == 409 and r.json()["code"] == "market_hours"
    assert "repair PC Helper after the market closes" in r.json()["detail"]
    assert audit_rows(c, hr.ACTION)[-1]["result"] == "refused"
    viewer = staff_client(c, "repair.viewer", ["devices.view", "remote.control"], {"all": True})
    assert viewer.post(f"/api/devices/{device}/agent/repair-helper").status_code == 403


def test_offline_pc_is_refused(c: TestClient) -> None:
    link_devices(c, [PC], offline={PC})
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post(f"/api/devices/{dev_id(c, PC)}/agent/repair-helper")
    assert r.status_code == 409 and r.json()["code"] == "device_offline"


def test_the_download_token_works_once(c: TestClient, settings: Settings) -> None:
    token = hr.make_token(settings, VERSION, job_id=3, device_id=4)
    first = c.get("/api/agent/repair-installer", params={"token": token})
    assert first.status_code == 200 and first.content == _zip()
    assert c.get("/api/agent/repair-installer", params={"token": token}).json()["code"] == "token_used"
    old = hr.make_token(settings, VERSION, 3, 4, now=utcnow() - timedelta(hours=1))
    assert c.get("/api/agent/repair-installer", params={"token": old}).json()["code"] == "token_expired"
    assert c.get("/api/agent/repair-installer", params={"token": "x"}).json()["code"] == "invalid_token"
    rows = audit_rows(c, "agent.repair_helper_download")
    assert len(rows) == 1 and rows[0]["version"] == VERSION


def test_script_and_result_words(tmp_path: Path) -> None:
    p = tmp_path / "z.zip"
    p.write_bytes(_zip())
    assert hr.root_ca_from_zip(p) == CA
    script = hr.build_script(
        base_url="https://orbit:8443/", token="abc_-.", sha256="a" * 64, ca_pem=CA, role="rdp_server"
    )
    assert "https://orbit:8443'" in script and "-Role $Role" in script and "$Role = 'rdp_server'" in script
    with pytest.raises(ValueError):
        hr.build_script(base_url="x", token="a'b", sha256="a" * 64, ca_pem=None, role="pc")
    assert hr.role_of("rdp_client") == "pc" and hr.role_of("server") == "server"
    assert hr.parse("noise\nORBIT-REPAIR|antivirus|Access to the path is denied") == hr.RepairResult(
        "antivirus", "Access to the path is denied"
    )
    out = hr.outcome(hr.parse("ORBIT-REPAIR|started|upgrade still running"), None)
    assert out.status == "ok" and "still running" in (out.reason or "")
    bad = hr.outcome(hr.parse("ORBIT-REPAIR|disk_full|only 120 MB free"), None)
    assert bad.status == "failed" and "system drive is full" in (bad.reason or "")
    assert hr.outcome(None, "timeout").reason == "timeout"
