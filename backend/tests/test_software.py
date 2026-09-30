"""Software library and installs (app/software.py, routers/software.py): streamed uploads into the package store
(sha256 by the server, size limit, kind check, duplicates, no path tricks), the install job with a one-time
download token for each PC, the install script's values and result line, guard rails and deletes."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import STAFF_PASSWORD, branch_id, login, make_settings, new_client, staff_client
from control_helpers import audit_rows, dev_id, job_count, link_devices, node_of, run_jobs, step_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import software as core
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.jobs import hash_token
from app.main import create_app
from app.mesh import CommandResult, FakeMesh
from app.models import ControlJob, ControlJobTarget

MSI = core.MAGIC["msi"] + os.urandom(3000)
EXE = b"MZ" + os.urandom(2000)
OCTET = {"Content-Type": "application/octet-stream"}


@pytest.fixture
def store(tmp_path: Path) -> Path:
    return tmp_path / "package-store"


@pytest.fixture
def sw(tmp_path: Path, store: Path) -> Iterator[TestClient]:
    app = create_app(make_settings(tmp_path, package_store_dir=str(store)))
    with TestClient(app, base_url="http://testserver") as c:
        assert login(c).status_code == 200
        yield c


def upload(c: TestClient, data: bytes | Any = MSI, **query: Any) -> Any:
    params = {"name": "Tally Prime", "version": "5.1", "kind": "msi", "file_name": "tally.msi", **query}
    return c.post("/api/software/upload", params=params, content=data, headers=OCTET)


def store_files(store: Path) -> list[str]:
    return sorted(p.name for p in store.iterdir()) if store.exists() else []


def test_upload_streams_into_the_store(sw: TestClient, store: Path) -> None:
    r = upload(sw, file_name="..\\..\\Windows\\System32\\evil name.msi", detect_name="Tally")
    assert r.status_code == 201, r.text
    p = r.json()
    sha = hashlib.sha256(MSI).hexdigest()
    assert p["sha256"] == sha and p["size_bytes"] == len(MSI) and p["kind"] == "msi"
    assert p["install_args"] == "/qn /norestart" and p["detect_name"] == "Tally" and p["file_present"] is True
    assert p["file_name"] == "evil name.msi"  # shown only, never used as a path
    assert store_files(store) == [f"{sha}.msi"]  # no leftover temporary file
    assert (store / f"{sha}.msi").read_bytes() == MSI
    assert audit_rows(sw, "software.upload")[-1]["sha256"] == sha

    # A chunked upload (no Content-Length) streams the same way; the same content is stored once.
    r = upload(sw, data=iter([MSI[:1000], MSI[1000:]]), version="5.2")
    assert r.status_code == 201 and r.json()["sha256"] == sha
    assert store_files(store) == [f"{sha}.msi"]
    names = [(x["name"], x["version"]) for x in sw.get("/api/software").json()["items"]]
    assert ("Tally Prime", "5.1") in names and ("Tally Prime", "5.2") in names and ("7-Zip", "24.08") in names


def test_upload_refusals(sw: TestClient, store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert upload(sw, kind="zip").status_code == 422
    r = upload(sw, data=EXE, kind="exe")
    assert r.status_code == 422 and "silent-install arguments" in r.json()["detail"]
    r = upload(sw, data=MSI, kind="exe", install_args="/S")
    assert r.status_code == 422 and r.json() == {
        "detail": "This file is not a Windows program (EXE)",
        "code": "wrong_file_type",
    }
    r = upload(sw, data=EXE)
    assert r.status_code == 422 and r.json()["code"] == "wrong_file_type"
    assert upload(sw, data=b"").status_code == 422
    assert upload(sw, detect_name="a\nb").status_code == 422
    assert upload(sw, name="   ").status_code == 422
    assert upload(sw).status_code == 201
    r = upload(sw, name="tally prime")
    assert r.status_code == 409 and r.json()["code"] == "package_exists"

    monkeypatch.setattr(core, "MAX_PACKAGE_BYTES", 1000)
    r = upload(sw, version="6.0")  # Content-Length says too much: refused before reading
    assert r.status_code == 413 and r.json()["code"] == "too_large"
    r = upload(sw, data=iter([MSI[:800], MSI[800:1600]]), version="6.1")  # chunked: refused while streaming
    assert r.status_code == 413
    assert len(store_files(store)) == 1  # only the accepted upload; no partial files

    # Only JSON or this one binary type is accepted; staff can't upload.
    r = sw.post(
        "/api/software/upload",
        params={"name": "x", "version": "1", "kind": "msi"},
        content=MSI,
        headers={"Content-Type": "text/plain"},
    )
    assert r.status_code == 415
    staff = staff_client(sw, "installer", ["devices.view", "software.install"], {"all": True})
    assert upload(staff, version="9").status_code == 403


def test_store_paths_never_leave_the_store(sw: TestClient, store: Path) -> None:
    settings = sw.app.state.settings  # type: ignore[attr-defined]
    good = "a" * 64 + ".msi"
    assert core.stored_path(settings, good) == (store / good).resolve()
    for bad in ("../" + good, "..\\" + good, "A" * 64 + ".msi", "a" * 64 + ".zip", "x.msi", "", "/etc/passwd"):
        assert core.stored_path(settings, bad) is None, bad
    assert core.display_file_name("C:\\a\\b/c\x00d.exe", "exe") == "cd.exe"
    assert core.display_file_name("\\\\", "msi") == "installer.msi"


def test_install_script_values_are_quoted() -> None:
    text = core.install_script(
        url="https://orbit:8443/api/agent/packages/download?token=abc_-1",
        sha256="AB" * 32,
        size_bytes=1234,
        kind="exe",
        install_args="/S /D=C:\\Program Files\\It's",
        detect_name="O\u2019Brien 'Tool'",
        file_name="f" * 64 + ".exe",
    )
    assert "$Url = 'https://orbit:8443/api/agent/packages/download?token=abc_-1'" in text
    assert f"$Sha256 = '{'ab' * 32}'" in text and "$Size = [long]1234" in text and "$Kind = 'exe'" in text
    assert "$InstallArgs = '/S /D=C:\\Program Files\\It''s'" in text
    assert "$Detect = 'O\u2019\u2019Brien ''Tool'''" in text
    assert "__" not in text  # every placeholder was filled
    # The TLS check pins the Orbit root CA for this one request; certificate checks are never switched off.
    assert "orbit-root-ca.crt" in text and "req.ServerCertificateValidationCallback = Validate;" in text
    assert "ServicePointManager]::ServerCertificateValidationCallback" not in text and "{ $true }" not in text


def test_result_line_mapping() -> None:
    def out(line: str) -> Any:
        return core.outcome_of(CommandResult(ok=True, output=f"text\n{line}", exit_code=0))

    assert out("ORBIT-INSTALL|ok|0|Installed").status == "ok"
    r = out("ORBIT-INSTALL|restart|3010|Installed; a restart is needed to finish")
    assert (r.status, r.reason, r.exit_code) == ("ok", "Installed; a restart is needed to finish", 3010)
    r = out("ORBIT-INSTALL|skipped|-|Already installed: 7-Zip 24.08 (x64)")
    assert (r.status, r.reason, r.exit_code) == ("skipped", "Already installed: 7-Zip 24.08 (x64)", None)
    r = out("ORBIT-INSTALL|failed|1603|The installer ended with exit code 1603")
    assert r.status == "failed" and r.reason == "Installer exit code 1603: fatal error during installation"
    assert r.output == "text"
    r = out("ORBIT-INSTALL|failed|-|Download failed: HTTP 403")
    assert (r.status, r.reason) == ("failed", "Download failed: HTTP 403")
    r = core.outcome_of(CommandResult(ok=True, output="something else", exit_code=0))
    assert (r.status, r.reason) == ("failed", "The install script gave no result")
    assert core.outcome_of(CommandResult(ok=True, output="(demo) ran: # Orbit", exit_code=0)).status == "ok"


class DownloadingMesh(FakeMesh):
    """Plays the PC: downloads the package with the token in the install script, checks it, answers like the
    real script."""

    def __init__(self, pc: TestClient, expected_sha: str) -> None:
        super().__init__()
        self.pc = pc
        self.expected_sha = expected_sha
        self.downloads: list[tuple[str, int]] = []

    def run_command(self, node_id: str, script: str, **kw: Any) -> CommandResult:
        super().run_command(node_id, script, **kw)
        token = re.search(r"download\?token=([A-Za-z0-9_\-]+)'", script)
        assert token is not None
        r = self.pc.get("/api/agent/packages/download", params={"token": token.group(1)})
        again = self.pc.get("/api/agent/packages/download", params={"token": token.group(1)})
        self.downloads.append((node_id, r.status_code))
        assert again.status_code == 403  # the token works once
        if r.status_code != 200 or hashlib.sha256(r.content).hexdigest() != self.expected_sha:
            return CommandResult(ok=True, output=f"ORBIT-INSTALL|failed|-|Download failed: HTTP {r.status_code}")
        return CommandResult(ok=True, output="Installed\nORBIT-INSTALL|ok|0|Installed", exit_code=0)


def test_install_downloads_once_per_pc(sw: TestClient) -> None:
    pkg = upload(sw, detect_name="Tally").json()
    pcs = ["HO-R1-PC01", "HO-R1-PC02"]
    mesh = link_devices(sw, pcs, mesh=DownloadingMesh(new_client(sw), pkg["sha256"]))  # the PC has no session
    step_up(sw, DEV_ADMIN_PASSWORD)
    r = sw.post(f"/api/software/{pkg['id']}/install", json={"device_ids": [dev_id(sw, h) for h in pcs]})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["kind"] == "software.install" and job["title"] == "Install Tally Prime 5.1"
    assert run_jobs(sw) == 2
    detail = sw.get(f"/api/jobs/{job['id']}").json()
    assert [t["status"] for t in detail["targets"]] == ["ok", "ok"]
    assert sorted(mesh.downloads) == sorted((node_of(sw, h), 200) for h in pcs)
    script = mesh.calls_of("run_command")[0].args["script"]
    assert "https://orbit:8443/api/agent/packages/download?token=" in script
    assert f"$Sha256 = '{pkg['sha256']}'" in script and "$Detect = 'Tally'" in script
    assert mesh.calls_of("run_command")[0].args["as_user"] is False
    downloads = audit_rows(sw, "software.download")
    assert {d["target"]["name"] for d in downloads} == set(pcs) and {d["username"] for d in downloads} == {"admin"}
    assert audit_rows(sw, "software.install")[0]["package"]["sha256"] == pkg["sha256"]
    with sw.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert all(t.token_hash is None for t in db.scalars(select(ControlJobTarget)))


def test_download_token_only_for_its_running_target(sw: TestClient) -> None:
    pkg = upload(sw).json()
    link_devices(sw, ["HO-R1-PC01"], offline={"HO-R1-PC01"})
    step_up(sw, DEV_ADMIN_PASSWORD)
    job = sw.post(f"/api/software/{pkg['id']}/install", json={"device_ids": [dev_id(sw, "HO-R1-PC01")]}).json()
    pc = new_client(sw)
    with sw.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        t = db.scalar(select(ControlJobTarget).where(ControlJobTarget.job_id == job["id"]))
        assert t is not None
        t.token_hash = hash_token("queued-token")
        db.commit()
    # Not running yet: refused.
    assert pc.get("/api/agent/packages/download", params={"token": "queued-token"}).status_code == 403
    with sw.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        t = db.scalar(select(ControlJobTarget).where(ControlJobTarget.job_id == job["id"]))
        assert t is not None
        t.status, t.token_hash = "running", hash_token("good-token")
        db.commit()
    assert pc.get("/api/agent/packages/download", params={"token": "wrong"}).json()["code"] == "token_invalid"
    assert pc.get("/api/agent/packages/download").status_code == 403
    r = pc.get("/api/agent/packages/download", params={"token": "good-token"})
    assert r.status_code == 200 and r.content == MSI
    assert pc.get("/api/agent/packages/download", params={"token": "good-token"}).status_code == 403

    # A running target of another kind never gets a package.
    with sw.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        t = db.scalar(select(ControlJobTarget).where(ControlJobTarget.job_id == job["id"]))
        assert t is not None
        t.job.kind, t.token_hash = "script.run", hash_token("other-kind")
        db.commit()
    assert pc.get("/api/agent/packages/download", params={"token": "other-kind"}).status_code == 403


def test_install_guard_rails(sw: TestClient) -> None:
    pkg = upload(sw).json()
    pc, ho = dev_id(sw, "BR1-R1-PC01"), dev_id(sw, "HO-R1-PC01")
    scope = {"all": False, "branch_ids": [branch_id(sw, "BR1")]}
    no_right = staff_client(sw, "noinstall", ["devices.view", "scripts.run"], scope)
    assert no_right.get("/api/software").status_code == 403
    r = no_right.post(f"/api/software/{pkg['id']}/install", json={"device_ids": [pc]})
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission: software.install"

    c = staff_client(sw, "br1install", ["devices.view", "software.install"], scope)
    step_up(c, STAFF_PASSWORD)
    assert c.post(f"/api/software/{pkg['id']}/install", json={"device_ids": [pc, ho]}).status_code == 404
    assert job_count(sw) == 0
    assert c.post(f"/api/software/{pkg['id']}/install", json={"device_ids": [pc]}).status_code == 201

    # Turned off: hidden from staff and not installable.
    assert sw.patch(f"/api/software/{pkg['id']}", json={"is_active": False}).json()["is_active"] is False
    assert pkg["id"] not in [p["id"] for p in c.get("/api/software").json()["items"]]
    r = c.post(f"/api/software/{pkg['id']}/install", json={"device_ids": [pc]})
    assert r.status_code == 409 and r.json()["code"] == "package_inactive"
    sw.patch(f"/api/software/{pkg['id']}", json={"is_active": True})

    # Outside demo mode the file must be there.
    settings = sw.app.state.settings  # type: ignore[attr-defined]
    for f in Path(settings.package_store_dir).iterdir():
        f.unlink()
    settings.data_source = "zabbix"
    try:
        r = c.post(f"/api/software/{pkg['id']}/install", json={"device_ids": [pc]})
        assert r.status_code == 409 and r.json()["code"] == "package_missing"
    finally:
        settings.data_source = "demo"


def test_edit_and_delete(sw: TestClient, store: Path) -> None:
    a = upload(sw).json()
    b = upload(sw, version="5.2").json()  # same file
    exe = upload(sw, data=EXE, kind="exe", install_args="/S", name="Notepad++", version="8.6").json()
    r = sw.patch(f"/api/software/{exe['id']}", json={"install_args": ""})
    assert r.status_code == 422
    r = sw.patch(f"/api/software/{b['id']}", json={"version": "5.1"})
    assert r.status_code == 409 and r.json()["code"] == "package_exists"
    r = sw.patch(
        f"/api/software/{a['id']}", json={"install_args": "/quiet", "detect_name": "Tally", "notes": "HO only"}
    )
    assert (
        r.json()["install_args"] == "/quiet" and r.json()["detect_name"] == "Tally" and r.json()["notes"] == "HO only"
    )
    assert audit_rows(sw, "software.update")[-1]["changed"] == ["detect_name", "install_args", "notes"]

    # A job still installing it blocks the delete.
    link_devices(sw, ["HO-R1-PC01"], offline={"HO-R1-PC01"})
    step_up(sw, DEV_ADMIN_PASSWORD)
    job = sw.post(f"/api/software/{a['id']}/install", json={"device_ids": [dev_id(sw, "HO-R1-PC01")]}).json()
    r = sw.delete(f"/api/software/{a['id']}")
    assert r.status_code == 409 and r.json()["code"] == "package_in_use"
    assert sw.post(f"/api/jobs/{job['id']}/cancel").status_code == 200
    assert sw.delete(f"/api/software/{a['id']}").status_code == 204
    assert len(store_files(store)) == 2  # b still uses the shared file
    assert sw.delete(f"/api/software/{b['id']}").status_code == 204
    assert store_files(store) == [f"{exe['sha256']}.exe"]
    # The demo package has no file: deleting it is fine too.
    demo = next(p for p in sw.get("/api/software").json()["items"] if p["name"] == "7-Zip")
    assert demo["file_present"] is False
    assert sw.delete(f"/api/software/{demo['id']}").status_code == 204
    assert [e["name"] for e in audit_rows(sw, "software.delete")] == ["Tally Prime", "Tally Prime", "7-Zip"]
    with sw.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.get(ControlJob, job["id"]) is not None  # the history stays
