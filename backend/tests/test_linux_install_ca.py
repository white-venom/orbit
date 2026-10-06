"""Security review C11: the Install agent dialog's Linux download line pins the Orbit root CA (curl --cacert) instead of
curl -k. GET /api/agent-installer gives the dialog the CA from the newest Linux tarball (bin/orbit-root-ca.crt, never
the Zabbix key next to it) and the name the dashboard's certificate is for."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import login, make_settings
from fastapi.testclient import TestClient
from test_setup_linux import CA, PSK, tarball

from app.linux_installer_ca import site_name
from app.main import create_app


@pytest.fixture
def inst(tmp_path: Path) -> Iterator[TestClient]:
    settings = make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"), public_url="https://Orbit:9443")
    with TestClient(create_app(settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        yield client


def put(c: TestClient, version: str, data: bytes) -> None:
    folder = Path(c.app.state.settings.agent_installer_dir)  # type: ignore[attr-defined]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"Orbit-Agent-Linux-{version}.tar.gz").write_bytes(data)


def linux_info(c: TestClient) -> dict[str, object]:
    r = c.get("/api/agent-installer")
    assert r.status_code == 200, r.text
    return r.json()["linux"]  # type: ignore[no-any-return]


def test_the_info_carries_the_tarballs_ca_and_the_site_name(inst: TestClient) -> None:
    put(inst, "0.3.0", tarball("0.3.0"))
    lx = linux_info(inst)
    assert lx["root_ca_pem"] == CA.strip()
    assert lx["site_name"] == "orbit"
    assert PSK not in str(lx)  # the key in the same tarball is never read out


def test_no_ca_means_no_pin_data(inst: TestClient) -> None:
    put(inst, "0.3.0", tarball("0.3.0", ca=None))
    assert linux_info(inst)["root_ca_pem"] is None
    # Not exactly one certificate, or a key in it: refused too.
    put(inst, "0.3.1", tarball("0.3.1", ca=CA + CA))
    assert linux_info(inst)["root_ca_pem"] is None
    put(inst, "0.3.2", tarball("0.3.2", ca=CA + "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"))
    assert linux_info(inst)["root_ca_pem"] is None
    # Not a tarball at all.
    put(inst, "0.3.3", b"not a tarball" * 20)
    assert linux_info(inst)["root_ca_pem"] is None


def test_site_name() -> None:
    assert site_name("https://orbit:8443") == "orbit"
    assert site_name("https://Orbit.Office.Local:8443/") == "orbit.office.local"
    assert site_name("") == "orbit" and site_name("not a url") == "orbit"
