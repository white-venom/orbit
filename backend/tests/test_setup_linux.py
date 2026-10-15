"""Orbit Linux Setup's server side: /setup/info names the Linux agent tarball (package_linux), /setup/package?os=linux
serves it with the same code rules, limits and audit as the Windows zip (whose answers stay exactly as they were),
and /setup/orbit-linux-setup.py serves the setup script with the Orbit root CA from that tarball (never its key)."""

from __future__ import annotations

import hashlib
import io
import tarfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import login, make_settings, new_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import linux_setup_script as lss
from app.config import Settings
from app.main import create_app
from app.models import AuditLog

REPO = Path(__file__).resolve().parents[2]
SCRIPT = (REPO / "agent" / "linux" / "orbit-linux-setup.py").read_text(encoding="utf-8")
CA = "-----BEGIN CERTIFICATE-----\n" + ("MIIBszCCAVmgAwIBAgIUQ2" * 3 + "\n") * 4 + "-----END CERTIFICATE-----\n"
PSK = "5e" * 32


@pytest.fixture
def s_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"))


@pytest.fixture
def c(s_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(s_settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        yield client


def folder(c: TestClient) -> Path:
    p = Path(c.app.state.settings.agent_installer_dir)  # type: ignore[attr-defined]
    p.mkdir(parents=True, exist_ok=True)
    return p


def put_zip(c: TestClient, version: str = "0.2.6") -> bytes:
    data = f"PK-fake-installer-{version}".encode() * 50
    (folder(c) / f"Orbit-Agent-Installer-{version}.zip").write_bytes(data)
    return data


def tarball(version: str = "0.1.0", script: str | None = SCRIPT, ca: str | None = CA) -> bytes:
    """A Linux agent tarball like New-OrbitLinuxInstaller.ps1 builds (the Zabbix key inside, as in the real one)."""
    top = f"Orbit-Agent-Linux-{version}"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        files = {f"{top}/install-orbit-linux.sh": "#!/usr/bin/env bash\n", f"{top}/bin/orbit-zabbix.psk": PSK}
        if script is not None:
            files[f"{top}/orbit-linux-setup.py"] = script
        if ca is not None:
            files[f"{top}/bin/orbit-root-ca.crt"] = ca
        for name, text in files.items():
            data = text.encode()
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode = len(data), 0o644
            tar.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def put_tarball(c: TestClient, version: str = "0.1.0", **kw: Any) -> bytes:
    data = tarball(version, **kw)
    (folder(c) / f"Orbit-Agent-Linux-{version}.tar.gz").write_bytes(data)
    return data


def make_code(c: TestClient, **body: Any) -> dict[str, Any]:
    r = c.post("/api/install-codes", json={"label": "Linux PCs", **body})
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def downloads(c: TestClient) -> list[AuditLog]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "agent.installer_download").order_by(AuditLog.id))
        return [r for r in rows if r.detail.get("via") == "setup"]


def test_info_gives_the_mesh_group_id_after_the_code_gate(c: TestClient) -> None:
    from app.mesh.fake import FakeMesh

    fake = FakeMesh()
    c.app.state.mesh = fake  # type: ignore[attr-defined]
    anon = new_client(c)
    code = make_code(c)["code"]
    assert anon.get("/api/setup/info", params={"code": code}).json()["mesh_id"] == fake.group
    # The code switch is on by default: no code, no group id (the same 403 as the rest of /setup/info).
    refused = anon.get("/api/setup/info")
    assert refused.status_code == 403 and "mesh_id" not in refused.text
    # No device group in MeshCentral: null, Setup warns.
    fake.group = None
    assert anon.get("/api/setup/info", params={"code": code}).json()["mesh_id"] is None

    # MeshCentral down: still null, never an error for the (Windows) Setup.
    class Down:
        def group_id(self) -> str:
            raise RuntimeError("down")

    c.app.state.mesh = Down()  # type: ignore[attr-defined]
    ok = anon.get("/api/setup/info", params={"code": code})
    assert ok.status_code == 200 and ok.json()["mesh_id"] is None


def test_info_names_the_linux_package(c: TestClient) -> None:
    anon = new_client(c)
    code = make_code(c)["code"]
    body = anon.get("/api/setup/info", params={"code": code}).json()
    assert body["package_linux"] is None and body["package"] is None  # nothing on the server yet
    zip_data = put_zip(c)
    old = put_tarball(c, "0.1.0")
    new = put_tarball(c, "0.1.2")
    body = anon.get("/api/setup/info", params={"code": code}).json()
    assert body["package_linux"] == {  # the newest tarball
        "version": "0.1.2",
        "sha256": hashlib.sha256(new).hexdigest(),
        "size_bytes": len(new),
        "filename": "Orbit-Agent-Linux-0.1.2.tar.gz",
    }
    assert hashlib.sha256(old).hexdigest() != body["package_linux"]["sha256"]
    # The Windows package is exactly what it was.
    assert body["package"] == {
        "version": "0.2.6",
        "sha256": hashlib.sha256(zip_data).hexdigest(),
        "size_bytes": len(zip_data),
        "filename": "Orbit-Agent-Installer-0.2.6.zip",
        "release": None,
    }


def test_package_os_linux_with_a_code(c: TestClient) -> None:
    anon = new_client(c)
    code = make_code(c, max_uses=1)
    r = anon.get("/api/setup/package", params={"code": code["code"], "os": "linux"})
    assert r.status_code == 404 and r.json()["code"] == "no_installer" and "Linux" in r.json()["detail"]
    data = put_tarball(c)
    zip_data = put_zip(c)
    r = anon.get("/api/setup/package", params={"code": code["code"], "os": "linux", "device_key": "LNX-1"})
    assert r.status_code == 200 and r.content == data
    assert r.headers["content-type"] == "application/gzip"
    assert 'filename="Orbit-Agent-Linux-0.1.0.tar.gz"' in r.headers["content-disposition"]
    row = downloads(c)[-1]
    assert row.username == f"Orbit Setup (code …{code['hint']})" and row.user_id is None
    assert row.detail == {
        "version": "0.1.0",
        "filename": "Orbit-Agent-Linux-0.1.0.tar.gz",
        "via": "setup",
        "code_id": code["id"],
        "device_key": "LNX-1",
        "os": "linux",
    }
    # Windows (the default) is unchanged: the zip, no "os" in the audit.
    r = anon.get("/api/setup/package", params={"code": code["code"]})
    assert r.status_code == 200 and r.content == zip_data and r.headers["content-type"] == "application/zip"
    assert "os" not in downloads(c)[-1].detail
    assert anon.get("/api/setup/package", params={"code": code["code"], "os": "windows"}).content == zip_data
    # One budget per code for both: max_uses x 3 downloads.
    r = anon.get("/api/setup/package", params={"code": code["code"], "os": "linux"})
    assert r.status_code == 429 and r.json()["code"] == "too_many_requests" and r.headers["retry-after"] == "3600"
    # Same code rules, and only the two systems.
    bad = anon.get("/api/setup/package", params={"code": "ZZZ-ZZZ-ZZ", "os": "linux"})
    assert bad.status_code == 403 and bad.json()["code"] == "code_unknown"
    assert anon.get("/api/setup/package", params={"code": code["code"], "os": "mac"}).status_code == 422


def test_linux_setup_script_route(c: TestClient) -> None:
    anon = new_client(c)
    r = anon.get("/api/setup/orbit-linux-setup.py")
    assert r.status_code == 404 and "New-OrbitLinuxInstaller.ps1" in r.text  # no Linux tarball yet
    put_tarball(c, "0.1.0")
    r = anon.get("/api/setup/orbit-linux-setup.py")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "text/plain; charset=utf-8"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert 'filename="orbit-linux-setup.py"' in r.headers["content-disposition"]
    assert lss.PLACEHOLDER not in r.text and CA.strip() in r.text
    assert PSK not in r.text and "\r\n" not in r.text
    assert r.text.replace(CA.strip(), lss.PLACEHOLDER) == SCRIPT.replace("\r\n", "\n")  # nothing else changed


def test_linux_setup_script_refuses_a_bad_tarball(c: TestClient) -> None:
    anon = new_client(c)
    key = "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"
    for kw in (
        {"ca": CA + key},
        {"ca": CA + CA},
        {"ca": "not a certificate"},
        {"ca": None},
        {"script": None},
        {"script": "print('no placeholder')\n"},
    ):
        path = folder(c) / "Orbit-Agent-Linux-0.1.0.tar.gz"
        path.write_bytes(tarball("0.1.0", **kw))
        r = anon.get("/api/setup/orbit-linux-setup.py")
        assert r.status_code == 404, kw
        assert "PRIVATE KEY" not in r.text
        path.unlink()
    # An older tarball without the script, a newer one with it: the newest that has it.
    put_tarball(c, "0.1.0", script=None)
    put_tarball(c, "0.0.9")
    assert anon.get("/api/setup/orbit-linux-setup.py").status_code == 200
