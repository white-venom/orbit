"""Request 152: Dashboard PCs (app/dashboard_pcs.py, routers/dashboard_ready.py): the per-PC setting, the SYSTEM script
through MeshCentral (hosts line + only the Orbit root CA, checked by thumbprint), undo, retries, rights and audit."""

from __future__ import annotations

import base64
import io
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import login, make_settings, staff_client
from control_helpers import audit_rows, dev_id, link_devices, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import dashboard_pcs as dp
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.helper_repair import CA_MEMBER
from app.main import create_app
from app.mesh import CommandResult
from app.models import DashboardPc, Device, User
from app.timeutil import utcnow

PC = "HO-R1-PC01"
# The public Orbit root CA (also in agent/tools/Set-OrbitDashboardPC.ps1) and its Windows thumbprint.
CA_PEM = """-----BEGIN CERTIFICATE-----
MIIBojCCAUmgAwIBAgIQXiAWdmdT4TBGEz6ko4U1mzAKBggqhkjOPQQDAjAwMS4w
LAYDVQQDEyVDYWRkeSBMb2NhbCBBdXRob3JpdHkgLSAyMDI2IEVDQyBSb290MB4X
DTI2MDkyNTA3MzE1MloXDTM2MDgwMzA3MzE1MlowMDEuMCwGA1UEAxMlQ2FkZHkg
TG9jYWwgQXV0aG9yaXR5IC0gMjAyNiBFQ0MgUm9vdDBZMBMGByqGSM49AgEGCCqG
SM49AwEHA0IABJk8wk4lgnvyEORuLEzoqHqaWhLHwAARSBJhVGQT1rX1Tc5Kq8y1
yOPRCUWcvTjc4Hgb0AUc4rtaKYz/Q3n6TmmjRTBDMA4GA1UdDwEB/wQEAwIBBjAS
BgNVHRMBAf8ECDAGAQH/AgEBMB0GA1UdDgQWBBQziDNfeowtADDkYqHvYYSsWplV
iDAKBggqhkjOPQQDAgNHADBEAiBrue0DnSuR3e52Gbrwq/PTOnW8RnUfRLPmSzv4
shdstQIgNcPtLPih7iLtw6ch2Xlv4Xe6D69Ja5d1N5lMVzMNZRM=
-----END CERTIFICATE-----
"""
THUMB = "E24E9CBB53FBA2864C1F48A7437B6C34D4E135A0"
DER_B64 = "".join(CA_PEM.strip().splitlines()[1:-1])
OK_LINE = "ORBIT-READY|ok|1|1|hosts line already there (192.168.5.67); Orbit root certificate now trusted"


def _zip(ca: str | None = CA_PEM) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("agent/installer/Install-Orbit.ps1", "# installer")
        if ca is not None:
            z.writestr(CA_MEMBER, ca)
    return buf.getvalue()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"))


def _client(settings: Settings, ca: str | None = CA_PEM) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        d = Path(settings.agent_installer_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / "Orbit-Agent-Installer-9.9.0.zip").write_bytes(_zip(ca))
        yield client


@pytest.fixture
def c(settings: Settings) -> Iterator[TestClient]:
    yield from _client(settings)


def _row(c: TestClient, device: int) -> DashboardPc | None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.get(DashboardPc, device)
        if row is not None:
            db.expunge(row)
        return row


def test_turning_on_runs_the_script_with_only_the_orbit_root_ca(c: TestClient) -> None:
    mesh = link_devices(c, [PC])
    device = dev_id(c, PC)
    mesh.outputs[next(iter(mesh.nodes))] = CommandResult(ok=True, output=OK_LINE, exit_code=0)
    # "Confirm it's you" first.
    assert c.put(f"/api/devices/{device}/dashboard-pc", json={"on": True}).status_code in (401, 403)
    assert not mesh.calls_of("run_command")
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.put(f"/api/devices/{device}/dashboard-pc", json={"on": True})
    assert r.status_code == 200, r.text
    assert r.json()["on"] is True and r.json()["state"] == "ready" and "now trusted" in r.json()["detail"]
    call = mesh.calls_of("run_command")[-1]
    script = call.args["script"]
    assert f"$Thumb = '{THUMB}'" in script and f"$CaB64 = '{DER_B64}'" in script and "$Mode = 'make'" in script
    assert script.count("$CaB64 = '") == 1 and "BEGIN CERTIFICATE" not in script
    assert "LocalMachine" in script and "orbit mesh.orbit" not in script  # names come from $Names
    assert "https://orbit:8443/api/health" in script
    assert audit_rows(c, dp.SET_ACTION)[-1]["on"] is True
    tried = audit_rows(c, dp.ACTION)[-1]
    assert tried["result"] == "ok" and tried["ready"] is True and tried["thumbprint"] == THUMB
    assert c.get(f"/api/devices/{device}/dashboard-pc").json()["state"] == "ready"


def test_turning_off_removes_the_root_ca_only(c: TestClient) -> None:
    mesh = link_devices(c, [PC])
    device = dev_id(c, PC)
    node = next(iter(mesh.nodes))
    mesh.outputs[node] = CommandResult(ok=True, output=OK_LINE, exit_code=0)
    step_up(c, DEV_ADMIN_PASSWORD)
    c.put(f"/api/devices/{device}/dashboard-pc", json={"on": True})
    said = "ORBIT-READY|ok|1|0|Orbit root certificate removed; the hosts line stays (PC Helper needs it)"
    mesh.outputs[node] = CommandResult(ok=True, output=said, exit_code=0)
    r = c.put(f"/api/devices/{device}/dashboard-pc", json={"on": False})
    assert r.json()["on"] is False and r.json()["state"] == "off", r.text
    assert "$Mode = 'undo'" in mesh.calls_of("run_command")[-1].args["script"]
    assert audit_rows(c, dp.UNDO_ACTION)[-1]["ready"] is False


def test_offline_pc_waits_and_is_retried_when_online(c: TestClient) -> None:
    mesh = link_devices(c, [PC], offline={PC})
    device = dev_id(c, PC)
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.put(f"/api/devices/{device}/dashboard-pc", json={"on": True})
    assert r.json()["state"] == "waiting" and r.json()["detail"] == dp.OFFLINE
    assert not mesh.calls_of("run_command")
    mesh = link_devices(c, [PC])
    mesh.outputs[next(iter(mesh.nodes))] = CommandResult(ok=False, output="", exit_code=None, error="timed out")
    app = c.app
    with app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert dp.run_once(db, mesh, app.state.settings) == 1  # type: ignore[attr-defined]
        # No answer: still waiting, and not tried again within 30 minutes.
        assert db.get(DashboardPc, device).state == "waiting"
        assert dp.run_once(db, mesh, app.state.settings) == 0  # type: ignore[attr-defined]
        mesh.outputs[next(iter(mesh.nodes))] = CommandResult(ok=True, output=OK_LINE, exit_code=0)
        later = utcnow() + timedelta(minutes=31)
        assert dp.run_once(db, mesh, app.state.settings, now=later) == 1  # type: ignore[attr-defined]
        assert db.get(DashboardPc, device).state == "ready"


def test_failed_answer_shows_the_reason(c: TestClient) -> None:
    mesh = link_devices(c, [PC])
    device = dev_id(c, PC)
    said = "ORBIT-READY|failed|1|0|hosts line set (192.168.5.67); Access is denied"
    mesh.outputs[next(iter(mesh.nodes))] = CommandResult(ok=True, output=said, exit_code=0)
    step_up(c, DEV_ADMIN_PASSWORD)
    body = c.put(f"/api/devices/{device}/dashboard-pc", json={"on": True}).json()
    assert body["state"] == "failed" and "Access is denied" in body["detail"]


def test_linux_and_rights_are_refused(c: TestClient) -> None:
    mesh = link_devices(c, [PC])
    device = dev_id(c, PC)
    viewer = staff_client(c, "dash.viewer", ["devices.view", "remote.control"], {"all": True})
    assert viewer.put(f"/api/devices/{device}/dashboard-pc", json={"on": True}).status_code == 403
    assert viewer.get("/api/admin/dashboard-pcs").status_code == 403
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.get(Device, device).os = {"name": "Ubuntu 24.04.1 LTS", "family": "linux"}
        db.commit()
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.put(f"/api/devices/{device}/dashboard-pc", json={"on": True})
    assert r.status_code == 409 and r.json()["code"] == "not_windows"
    assert not mesh.calls_of("run_command")
    assert audit_rows(c, dp.SET_ACTION)[-1]["result"] == "refused"


def test_missing_root_ca_is_refused_with_a_clear_reason(settings: Settings) -> None:
    for c in _client(settings, ca=None):
        mesh = link_devices(c, [PC])
        device = dev_id(c, PC)
        step_up(c, DEV_ADMIN_PASSWORD)
        body = c.put(f"/api/devices/{device}/dashboard-pc", json={"on": True}).json()
        assert body["state"] == "failed" and body["detail"] == dp.NO_CA
        assert not mesh.calls_of("run_command")


def test_admin_page_sets_pcs_for_a_staff_member(c: TestClient) -> None:
    mesh = link_devices(c, [PC])
    device = dev_id(c, PC)
    mesh.outputs[next(iter(mesh.nodes))] = CommandResult(ok=True, output=OK_LINE, exit_code=0)
    staff_client(c, "prince", ["devices.view"], {"all": True})
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        prince = db.scalar(select(User.id).where(User.username == "prince"))
    cands = c.get("/api/admin/dashboard-pcs/candidates", params={"q": "ho-r1-pc01"}).json()
    assert [x["hostname"] for x in cands] == [PC] and cands[0]["on"] is False
    body = {"device_ids": [device], "on": True, "for_user_id": prince}
    assert c.post("/api/admin/dashboard-pcs", json=body).status_code in (401, 403)  # "Confirm it's you"
    step_up(c, DEV_ADMIN_PASSWORD)
    r = c.post("/api/admin/dashboard-pcs", json=body)
    assert r.status_code == 200 and r.json() == {"changed": 1, "skipped": []}, r.text
    rows = c.get("/api/admin/dashboard-pcs").json()  # the try ran right after the answer
    assert [(x["hostname"], x["state"], x["for_username"]) for x in rows] == [(PC, "ready", "prince")]
    assert audit_rows(c, dp.SET_ACTION)[-1]["for_user"] == "prince"
    mine = c.get("/api/admin/dashboard-pcs/candidates", params={"for_user_id": prince}).json()
    assert [x["hostname"] for x in mine if x["on"]] == [PC]


def test_parse_and_build_script() -> None:
    der = base64.b64decode(DER_B64)
    assert dp.parse("(demo) ok", None, "make").ready is True
    assert dp.parse("noise", "boom", "make") == dp.Answer(ok=False, ready=None, message="boom")
    with pytest.raises(ValueError):
        dp.build_script("make", der, "0" * 40)
    assert "__" not in dp.build_script("make", der, THUMB, "https://orbit:8443/api/health").replace("__ORBIT", "")
    assert "$CheckUrl = ''" in dp.build_script("make", der, THUMB, "https://evil';x/api/health")
