"""Agent installer download ("Install agent"): folder scan, rights, 1-hour links, rate limits, audit rows."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from conftest import login, make_settings, new_client, staff_client
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import agent_installer as ai
from app.config import Settings
from app.main import create_app
from app.models import AuditLog, Device, User
from app.security import make_purpose_token, make_session_token
from app.timeutil import utcnow

ALL = {"all": True, "branch_ids": [], "room_ids": []}


@pytest.fixture
def inst_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, agent_installer_dir=str(tmp_path / "installer"))


@pytest.fixture
def c(inst_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(inst_settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        yield client


def folder(c: TestClient) -> Path:
    p = Path(c.app.state.settings.agent_installer_dir)  # type: ignore[attr-defined]
    p.mkdir(parents=True, exist_ok=True)
    return p


def put_zip(c: TestClient, version: str, content: bytes | None = None) -> bytes:
    data = content if content is not None else f"PK-fake-installer-{version}".encode() * 100
    (folder(c) / f"Orbit-Agent-Installer-{version}.zip").write_bytes(data)
    return data


def audit_rows(c: TestClient, action: str) -> list[AuditLog]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all())


def token_of(url: str) -> str:
    return parse_qs(urlsplit(url).query)["token"][0]


# ---------------------------------------------------------------------------------------------- info


def test_missing_folder_or_zip_means_not_available(c: TestClient, tmp_path: Path) -> None:
    r = c.get("/api/agent-installer")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is False and body["version"] is None
    assert "New-OrbitInstallerZip.ps1 -Upload" in body["reason"]
    d = c.get("/api/agent-installer/download")
    assert d.status_code == 404 and d.json()["code"] == "no_installer"
    assert c.post("/api/agent-installer/link", json={}).status_code == 404

    folder(c)  # empty folder, and files that are not installer zips
    (folder(c) / "notes.txt").write_text("x")
    (folder(c) / "Orbit-Agent-Installer-latest.zip").write_bytes(b"x")
    (folder(c) / "Orbit-Agent-Installer-0.3.0.zip").mkdir()
    assert c.get("/api/agent-installer").json()["available"] is False
    for resp in (c.get("/api/agent-installer"), c.get("/api/agent-installer/download")):
        assert str(tmp_path) not in resp.text and "installer" in resp.text.lower()


def test_latest_version_is_offered(c: TestClient) -> None:
    put_zip(c, "0.2.0")
    newest = put_zip(c, "0.10.0")
    put_zip(c, "0.9.1")
    body = c.get("/api/agent-installer").json()
    assert body["available"] is True and body["reason"] is None
    assert body["version"] == "0.10.0" and body["filename"] == "Orbit-Agent-Installer-0.10.0.zip"
    assert body["size_bytes"] == len(newest)
    assert body["sha256"] == hashlib.sha256(newest).hexdigest()
    assert body["built_at"].endswith("Z")


def test_session_download_and_audit(c: TestClient) -> None:
    data = put_zip(c, "0.2.1")
    r = c.get("/api/agent-installer/download")
    assert r.status_code == 200 and r.content == data
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["content-length"] == str(len(data))
    assert 'filename="Orbit-Agent-Installer-0.2.1.zip"' in r.headers["content-disposition"]
    assert r.headers["cache-control"] == "no-store"
    [row] = audit_rows(c, "agent.installer_download")
    assert row.username == "admin" and row.detail["via"] == "dashboard" and row.detail["version"] == "0.2.1"
    assert row.target_type is None

    # With the PC the dialog was opened for: audited against that device.
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        dev = db.scalar(select(Device).where(Device.discovered_by == "rdp", Device.state != "retired"))
        assert dev is not None
        dev_id, host = dev.id, dev.hostname
    assert c.get(f"/api/agent-installer/download?device_id={dev_id}").status_code == 200
    row = audit_rows(c, "agent.installer_download")[-1]
    assert (row.target_type, row.target_id, row.detail["hostname"]) == ("device", dev_id, host)
    assert c.get("/api/agent-installer/download?device_id=999999").status_code == 404


def test_rights(c: TestClient) -> None:
    put_zip(c, "0.2.1")
    viewer = staff_client(c, "viewer", ["devices.view"], ALL)
    for resp in (
        viewer.get("/api/agent-installer"),
        viewer.get("/api/agent-installer/download"),
        viewer.post("/api/agent-installer/link", json={}),
    ):
        assert resp.status_code == 403, resp.text
    manager = staff_client(c, "manager", ["devices.view", "devices.install"], ALL)
    assert manager.get("/api/agent-installer").json()["available"] is True
    assert manager.get("/api/agent-installer/download").status_code == 200
    anon = new_client(c)
    assert anon.get("/api/agent-installer").status_code == 401
    assert anon.get("/api/agent-installer/download").status_code == 401
    assert anon.post("/api/agent-installer/link", json={}).status_code == 401


# ---------------------------------------------------------------------------------------------- 1-hour links


def test_link_works_without_a_session(c: TestClient) -> None:
    data = put_zip(c, "0.2.1")
    r = c.post("/api/agent-installer/link", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["url"].startswith("/api/agent-installer/download?token=")
    assert body["version"] == "0.2.1" and body["filename"] == "Orbit-Agent-Installer-0.2.1.zip"
    [made] = audit_rows(c, "agent.installer_link")
    assert made.detail["link_id"] and made.detail["expires_at"] == body["expires_at"]

    anon = new_client(c)  # the browser on the PC: no cookie
    d = anon.get(body["url"])
    assert d.status_code == 200 and d.content == data
    assert 'filename="Orbit-Agent-Installer-0.2.1.zip"' in d.headers["content-disposition"]
    row = audit_rows(c, "agent.installer_download")[-1]
    assert row.username == "admin" and row.detail["via"] == "link"
    assert row.detail["link_id"] == made.detail["link_id"]

    # A newer upload does not break the link: it keeps serving the version it was made for.
    put_zip(c, "0.2.2")
    assert anon.get(body["url"]).content == data
    # The version it was made for is gone (deleted by hand on the server): 404, plain message.
    (folder(c) / "Orbit-Agent-Installer-0.2.1.zip").unlink()
    gone = anon.get(body["url"])
    assert gone.status_code == 404 and "no longer on the Orbit server" in gone.json()["detail"]


def test_link_for_a_device_is_audited_against_it(c: TestClient) -> None:
    put_zip(c, "0.2.1")
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        dev = db.scalar(select(Device).where(Device.discovered_by == "rdp", Device.state != "retired"))
        assert dev is not None
        dev_id = dev.id
    body = c.post("/api/agent-installer/link", json={"device_id": dev_id}).json()
    assert audit_rows(c, "agent.installer_link")[-1].target_id == dev_id
    assert new_client(c).get(body["url"]).status_code == 200
    assert audit_rows(c, "agent.installer_download")[-1].target_id == dev_id
    assert c.post("/api/agent-installer/link", json={"device_id": 999999}).status_code == 404


def test_expired_tampered_and_foreign_tokens(c: TestClient, inst_settings: Settings, tmp_path: Path) -> None:
    put_zip(c, "0.2.1")
    anon = new_client(c)
    f = ai.latest(inst_settings.agent_installer_dir)
    assert f is not None
    old = ai.make_link_token(inst_settings, f, 1, None, utcnow() - timedelta(hours=1, minutes=1), "old-link")
    r = anon.get(f"/api/agent-installer/download?token={old}")
    assert r.status_code == 403 and r.json()["code"] == "link_expired" and "expired" in r.json()["detail"]

    good = token_of(c.post("/api/agent-installer/link", json={}).json()["url"])
    head, payload, sig = good.split(".")
    tampered = f"{head}.{payload}.{sig[:-3]}{'AAA' if sig[-3:] != 'AAA' else 'BBB'}"
    # A changed payload (another version) with the old signature.
    other = jwt.encode(
        {**jwt.decode(good, options={"verify_signature": False}), "ver": "9.9.9"},
        "another-key-that-is-long-enough-for-hs256",
        algorithm="HS256",
    )
    session = make_session_token(inst_settings, 1, 1)  # a login cookie is not a download link
    wrong_purpose = make_purpose_token(
        inst_settings, "something-else", {"ver": "0.2.1", "sub": "1", "jti": "x"}, timedelta(hours=1)
    )
    for bad in (tampered, other, session, wrong_purpose, "not-a-token", ""):
        r = anon.get("/api/agent-installer/download", params={"token": bad})
        assert r.status_code == 403, (bad, r.text)
        assert r.json()["code"] == "link_invalid"
        assert str(tmp_path) not in r.text
    assert not [a for a in audit_rows(c, "agent.installer_download") if a.detail.get("via") == "link"]


def test_link_stops_when_its_maker_loses_the_right(c: TestClient) -> None:
    put_zip(c, "0.2.1")
    manager = staff_client(c, "manager", ["devices.view", "devices.install"], ALL)
    url = manager.post("/api/agent-installer/link", json={}).json()["url"]
    anon = new_client(c)
    assert anon.get(url).status_code == 200
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        u = db.scalar(select(User).where(User.username == "manager"))
        assert u is not None
        u.permissions = ["devices.view"]
        db.commit()
    r = anon.get(url)
    assert r.status_code == 403 and r.json()["code"] == "link_revoked"


def test_link_download_rate_limit(c: TestClient) -> None:
    put_zip(c, "0.2.1")
    url = c.post("/api/agent-installer/link", json={}).json()["url"]
    anon = new_client(c)
    limit = ai.LINK_DOWNLOADS[0]
    for _ in range(limit):
        assert anon.get(url).status_code == 200
    r = anon.get(url)
    assert r.status_code == 429 and r.json()["code"] == "too_many_requests" and r.headers["retry-after"]
    # Another link still works.
    assert anon.get(c.post("/api/agent-installer/link", json={}).json()["url"]).status_code == 200
