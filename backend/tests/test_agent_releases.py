"""Agent releases: signed release bundles uploaded on the dashboard (app/agent_releases.py, routers/agent_updates.py).

Upload checks (signature, package, installer, zip safety, sizes, versions never change), rights and step-up, the
release history, "use for new installs" (Install agent, 1-hour links, Orbit Setup) with its fallback, and update
files served from the uploaded folder."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import release_fixtures as rf
from conftest import login, make_settings, new_client, staff_client
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import agent_installer as ai
from app import agent_releases as ar
from app import agent_updates as au
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.main import create_app
from app.models import AgentRollout, AgentUpdateStatus, AgentVersion, AuditLog

_KEYS: dict[str, rsa.RSAPrivateKey] = {}
OCTET = {"Content-Type": "application/octet-stream"}
ALL_SCOPE = {"all": True, "branch_ids": [], "room_ids": []}


def key(name: str = "orbit") -> rsa.RSAPrivateKey:
    if name not in _KEYS:
        _KEYS[name] = rf.new_key()
    return _KEYS[name]


@pytest.fixture
def rel_settings(tmp_path: Path) -> Settings:
    packages = tmp_path / "packages"
    packages.mkdir()
    (packages / "update-pubkey.txt").write_text(rf.pubkey_text(key()), encoding="utf-8")
    return make_settings(
        tmp_path,
        agent_packages_dir=str(packages),
        agent_installer_dir=str(tmp_path / "installer"),
        agent_releases_dir=str(tmp_path / "releases"),
    )


@pytest.fixture
def c(rel_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(rel_settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        assert client.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
        yield client


def upload(c: TestClient, data: bytes) -> Any:
    return c.post("/api/agent-updates/releases", content=data, headers=OCTET)


def files(version: str, **kw: Any) -> dict[str, bytes]:
    return rf.bundle_files(version, key(), **kw)


def audit_rows(c: TestClient, action: str) -> list[AuditLog]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


def releases_root(c: TestClient) -> Path:
    return Path(c.app.state.settings.agent_releases_dir)  # type: ignore[attr-defined]


def stored_files(c: TestClient) -> list[str]:
    root = releases_root(c)
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) if root.exists() else []


def version_row(c: TestClient, version: str) -> AgentVersion | None:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return db.scalar(select(AgentVersion).where(AgentVersion.version == version))


def release_row(c: TestClient, version: str) -> dict[str, Any]:
    page = c.get("/api/agent-updates/releases").json()
    return next(r for r in page["releases"] if r["version"] == version)


def make_code(c: TestClient) -> str:
    r = c.post("/api/install-codes", json={"label": "Release test"})
    assert r.status_code == 201, r.text
    return str(r.json()["code"])


# ---------------------------------------------------------------------------------------------- upload


def test_upload_ok_is_checked_stored_registered_and_served(c: TestClient, tmp_path: Path) -> None:
    f = files("9.1.0", notes="first release")
    r = upload(c, rf.bundle(f))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["version"] == "9.1.0" and body["result"] == "uploaded" and body["registered"] is True
    assert body["update"] == "added" and body["installer"] == "added" and body["key_id"] == rf.key_id(key())
    assert "Roll it out" in body["message"]

    assert stored_files(c) == [
        "installers/Orbit-Agent-Installer-9.1.0.release.json",
        "installers/Orbit-Agent-Installer-9.1.0.release.sig",
        "installers/Orbit-Agent-Installer-9.1.0.zip",
        "packages/9.1.0/manifest.json",
        "packages/9.1.0/manifest.sig",
        "packages/9.1.0/orbit-agent-9.1.0.zip",
    ]
    row = version_row(c, "9.1.0")
    assert row is not None and row.published_by == "admin" and row.notes == "first release"

    # Published versions: its files are present (served from the uploaded folder).
    page = c.get("/api/agent-updates").json()
    assert next(v for v in page["versions"] if v["version"] == "9.1.0")["files_present"] is True
    for name in ("manifest.json", "manifest.sig", "orbit-agent-9.1.0.zip"):
        got = c.get(f"/api/agent/files/9.1.0/{name}")
        assert got.status_code == 200 and got.content == f[f"update/{name}"]

    # History: uploaded, signed, used for new installs (the only one).
    rel = release_row(c, "9.1.0")
    assert rel["source"] == "uploaded" and rel["update_registered"] and rel["update_present"]
    assert rel["installer"]["signed"] is True and rel["installer"]["source"] == "uploaded"
    assert rel["installer"]["sha256"] == hashlib.sha256(f["installer/Orbit-Agent-Installer-9.1.0.zip"]).hexdigest()
    assert rel["used_for_new_installs"] is True and rel["built_by"] == "operator"

    # Install agent offers it, signed; Orbit Setup gets the release to check itself.
    info = c.get("/api/agent-installer").json()
    assert info["version"] == "9.1.0" and info["signed"] is True and info["chosen"] is False
    pkg = new_client(c).get("/api/setup/info", params={"code": make_code(c)}).json()["package"]
    assert pkg["version"] == "9.1.0"
    assert base64.b64decode(pkg["release"]["json_b64"]) == f["release.json"]
    assert pkg["release"]["sig"] == f["release.sig"].decode()

    [row_audit] = audit_rows(c, "agent_update.release_upload")
    assert row_audit.detail["version"] == "9.1.0" and row_audit.detail["result"] == "uploaded"
    assert row_audit.target_type == "agent_version" and row_audit.target_id == row.id
    assert str(tmp_path) not in r.text


def test_identical_upload_again_is_already_uploaded(c: TestClient) -> None:
    data = rf.bundle(files("9.1.0"))
    assert upload(c, data).status_code == 201
    again = upload(c, data)
    assert again.status_code == 200, again.text
    assert again.json()["result"] == "already_uploaded" and again.json()["registered"] is False
    assert "already uploaded" in again.json()["message"]
    assert [a.detail["result"] for a in audit_rows(c, "agent_update.release_upload")] == [
        "uploaded",
        "already_uploaded",
    ]


def test_same_version_with_other_content_is_refused(c: TestClient) -> None:
    first = files("9.1.0", notes="one")
    assert upload(c, rf.bundle(first)).status_code == 201
    before = stored_files(c)

    # Rebuilt: another manifest for the same version.
    r = upload(c, rf.bundle(files("9.1.0", notes="two")))
    assert r.status_code == 409 and r.json()["code"] == "version_exists"
    assert "raise agent\\VERSION" in r.json()["detail"]

    # The same update package with another installer (a new release.json).
    other = dict(first)
    inst = rf.installer_zip("9.1.0", rf.pubkey_text(key()), pad=5000)
    other["installer/Orbit-Agent-Installer-9.1.0.zip"] = inst
    other["release.json"] = rf.release_json("9.1.0", key(), first["update/manifest.json"], inst)
    other["release.sig"] = rf.sign(key(), other["release.json"]).encode()
    r = upload(c, rf.bundle(other))
    assert r.status_code == 409 and r.json()["code"] == "release_exists"
    assert stored_files(c) == before
    assert len(audit_rows(c, "agent_update.release_refused")) == 2


def test_host_published_versions_are_never_overwritten(c: TestClient) -> None:
    # An installer zip of 9.3.0 copied the old way (-Upload) with other bytes.
    host = Path(c.app.state.settings.agent_installer_dir)  # type: ignore[attr-defined]
    host.mkdir(parents=True)
    (host / "Orbit-Agent-Installer-9.3.0.zip").write_bytes(b"PK-other" * 100)
    r = upload(c, rf.bundle(files("9.3.0")))
    assert r.status_code == 409 and r.json()["code"] == "installer_exists"
    # An update package 9.4.0 published over SSH with another manifest.
    f = files("9.4.0")
    host_pkg = Path(c.app.state.settings.agent_packages_dir) / "9.4.0"  # type: ignore[attr-defined]
    host_pkg.mkdir()
    for name, data in rf.update_package("9.4.0", key(), notes="host").items():
        (host_pkg / name).write_bytes(data)
    r = upload(c, rf.bundle(f))
    assert r.status_code == 409 and r.json()["code"] == "version_exists"
    assert version_row(c, "9.3.0") is None and version_row(c, "9.4.0") is None


def test_the_same_signed_files_as_a_host_publish_are_accepted(c: TestClient) -> None:
    """New-OrbitRelease.ps1 -PackageDir / -InstallerZip: a release made of what the host already published."""
    f = files("9.5.0")
    host_pkg = Path(c.app.state.settings.agent_packages_dir) / "9.5.0"  # type: ignore[attr-defined]
    host_pkg.mkdir()
    for name in ("manifest.json", "manifest.sig", "orbit-agent-9.5.0.zip"):
        (host_pkg / name).write_bytes(f[f"update/{name}"])
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        au.register_version(db, host_pkg, au.load_public_key(rf.pubkey_text(key())), "operator")
    host = Path(c.app.state.settings.agent_installer_dir)  # type: ignore[attr-defined]
    host.mkdir(parents=True)
    (host / "Orbit-Agent-Installer-9.5.0.zip").write_bytes(f["installer/Orbit-Agent-Installer-9.5.0.zip"])
    assert c.get("/api/agent-installer").json()["signed"] is False
    r = upload(c, rf.bundle(f))
    assert r.status_code == 201, r.text
    assert r.json()["registered"] is False  # the version was published already
    rel = release_row(c, "9.5.0")
    assert rel["installer"]["signed"] is True and rel["published_by"] == "operator"
    assert c.get("/api/agent-installer").json()["signed"] is True


@pytest.mark.parametrize(
    ("case", "status", "code"),
    [
        ("bad_signature", 422, "bad_signature"),
        ("tampered_installer", 422, "installer_mismatch"),
        ("tampered_package", 422, "bad_package"),
        ("manifest_other_key", 422, "bad_package"),
        ("path_traversal", 422, "unsafe_path"),
        ("absolute_path", 422, "unsafe_path"),
        ("extra_file", 422, "unexpected_file"),
        ("missing_sig", 422, "not_a_release"),
        ("installer_other_version", 422, "bad_installer"),
        ("installer_untrusted_key", 422, "bad_installer"),
        ("installer_no_key", 422, "bad_installer"),
        ("release_names_other_version", 422, "wrong_files"),
        ("not_a_release_json", 422, "bad_release"),
    ],
)
def test_bad_bundles_are_refused_and_nothing_is_stored(
    c: TestClient, tmp_path: Path, case: str, status: int, code: str
) -> None:
    v = "9.2.0"
    inst_name = f"installer/Orbit-Agent-Installer-{v}.zip"
    if case == "bad_signature":
        f = rf.bundle_files(v, key(), signer=key("stranger"))
    elif case == "tampered_installer":
        f = files(v)
        f[inst_name] = rf.installer_zip(v, rf.pubkey_text(key()), pad=4100)
    elif case == "tampered_package":
        f = files(v)
        f[f"update/orbit-agent-{v}.zip"] = f[f"update/orbit-agent-{v}.zip"] + b"x"
    elif case == "manifest_other_key":
        f = files(v)
        f["update/manifest.sig"] = rf.sign(key("stranger"), f["update/manifest.json"]).encode()
    elif case == "path_traversal":
        f = {**files(v), "update/../../evil.txt": b"evil"}
    elif case == "absolute_path":
        f = {**files(v), "/tmp/evil.txt": b"evil"}
    elif case == "extra_file":
        f = {**files(v), "update/rollback.json": b"{}"}
    elif case == "missing_sig":
        f = files(v)
        del f["release.sig"]
    elif case == "installer_other_version":
        f = rf.bundle_files(v, key(), installer=rf.installer_zip("9.0.0", rf.pubkey_text(key())))
    elif case == "installer_untrusted_key":
        f = rf.bundle_files(v, key(), installer=rf.installer_zip(v, rf.pubkey_text(key("stranger"))))
    elif case == "installer_no_key":
        f = rf.bundle_files(v, key(), installer=rf.installer_zip(v, None))
    elif case == "release_names_other_version":
        # A validly signed release.json for 9.2.1 inside a bundle of 9.2.0 files.
        f = files(v)
        doc = json.loads(f["release.json"])
        doc["version"] = "9.2.1"
        doc["installer"]["filename"] = "Orbit-Agent-Installer-9.2.1.zip"
        f["release.json"] = json.dumps(doc).encode()
        f["release.sig"] = rf.sign(key(), f["release.json"]).encode()
    else:  # a signed manifest.json passed off as a release
        f = files(v)
        f["release.json"] = f["update/manifest.json"]
        f["release.sig"] = f["update/manifest.sig"]
    r = upload(c, rf.bundle(f))
    assert r.status_code == status, r.text
    assert r.json()["code"] == code
    assert str(tmp_path) not in r.text and "staging" not in r.text
    assert version_row(c, v) is None
    assert [p for p in stored_files(c) if not p.startswith(".")] == []
    assert not (tmp_path / "evil.txt").exists() and not list(tmp_path.rglob("evil.txt"))
    [refused] = audit_rows(c, "agent_update.release_refused")
    assert refused.detail["code"] == code


def test_not_a_zip_empty_and_damaged(c: TestClient) -> None:
    r = upload(c, b"this is not a zip")
    assert r.status_code == 422 and r.json()["code"] == "not_a_release"
    assert upload(c, b"").json()["code"] == "validation_error"
    data = bytearray(rf.bundle(files("9.2.0")))
    # Flip bytes in the middle of the installer member (the zip's CRC check catches it).
    cut = data.find(b"Orbit-Agent-Installer-9.2.0.zip") + 200
    data[cut : cut + 40] = bytes(40)
    r = upload(c, bytes(data))
    assert r.status_code == 422 and r.json()["code"] in ("damaged", "not_a_release", "installer_mismatch")
    assert version_row(c, "9.2.0") is None


def test_too_many_members_and_too_large(c: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    many = {**files("9.2.0"), **{f"update/x{i}.txt": b"x" for i in range(ar.MAX_MEMBERS)}}
    r = upload(c, rf.bundle(many))
    assert r.status_code == 422 and r.json()["code"] == "unexpected_file"

    data = rf.bundle(files("9.2.0"))
    monkeypatch.setattr(ar, "MAX_BUNDLE_BYTES", len(data) - 1)
    r = upload(c, data)  # Content-Length says it is too big: refused before the body is read
    assert r.status_code == 413 and r.json()["code"] == "too_large"

    def chunks() -> Iterator[bytes]:  # no Content-Length (chunked): counted while streaming
        for i in range(0, len(data), 4096):
            yield data[i : i + 4096]

    r = c.post("/api/agent-updates/releases", content=chunks(), headers=OCTET)
    assert r.status_code == 413 and r.json()["code"] == "too_large"
    assert version_row(c, "9.2.0") is None
    assert not [p for p in releases_root(c).iterdir() if p.name.startswith(".")]

    monkeypatch.setattr(ar, "MAX_BUNDLE_BYTES", 300 * 1024 * 1024)
    monkeypatch.setattr(ai, "MAX_INSTALLER_BYTES", 100)  # one member larger than its own limit
    r = upload(c, data)
    assert r.status_code == 413 and r.json()["code"] == "too_large"


def test_no_trusted_key_and_the_previous_key(c: TestClient) -> None:
    packages = Path(c.app.state.settings.agent_packages_dir)  # type: ignore[attr-defined]
    (packages / "update-pubkey.txt").unlink()
    r = upload(c, rf.bundle(files("9.2.0")))
    assert r.status_code == 409 and r.json()["code"] == "no_trusted_key"
    # Key rotation: the new key in update-pubkey.txt, the old one as previous; a release signed with the old key
    # (Publish -UsePreviousKey) is accepted.
    (packages / "update-pubkey.txt").write_text(rf.pubkey_text(key("new")), encoding="utf-8")
    (packages / "update-pubkey.previous.txt").write_text(rf.pubkey_text(key()), encoding="utf-8")
    assert upload(c, rf.bundle(files("9.2.0"))).status_code == 201
    page = c.get("/api/agent-updates/releases").json()
    assert page["trusted_key_ids"] == [rf.key_id(key("new")), rf.key_id(key())]


# ---------------------------------------------------------------------------------------------- rights


def test_only_super_admins_with_step_up(c: TestClient, rel_settings: Settings) -> None:
    data = rf.bundle(files("9.2.0"))
    staff = staff_client(c, "installer", ["devices.view", "devices.install"], ALL_SCOPE)
    for resp in (
        staff.get("/api/agent-updates/releases"),
        staff.post("/api/agent-updates/releases", content=data, headers=OCTET),
        staff.post("/api/agent-updates/releases/preflight", json={"size_bytes": 10}),
        staff.post("/api/agent-updates/installer-version", json={"version": None}),
        staff.get("/api/agent-installer/download", params={"version": "9.2.0"}),
        staff.post("/api/agent-installer/link", json={"version": "9.2.0"}),
    ):
        assert resp.status_code == 403, resp.text
        assert resp.json()["code"] == "forbidden"
    anon = new_client(c)
    assert anon.get("/api/agent-updates/releases").status_code == 401
    assert anon.post("/api/agent-updates/releases", content=data, headers=OCTET).status_code == 401

    # A super admin without a fresh "confirm it's you": 403 step_up_required, nothing stored.
    fresh = new_client(c)
    assert login(fresh).status_code == 200
    assert fresh.get("/api/agent-updates/releases").status_code == 200  # reading needs no step-up
    for resp in (
        fresh.post("/api/agent-updates/releases", content=data, headers=OCTET),
        fresh.post("/api/agent-updates/releases/preflight", json={"size_bytes": 10}),
        fresh.post("/api/agent-updates/installer-version", json={"version": None}),
    ):
        assert resp.status_code == 403 and resp.json()["code"] == "step_up_required", resp.text
    assert version_row(c, "9.2.0") is None

    # Only application/octet-stream (or JSON) bodies reach the upload.
    r = c.post("/api/agent-updates/releases", content=data, headers={"Content-Type": "text/plain"})
    assert r.status_code == 415
    r = c.post("/api/agent-updates/releases", content=data, headers={**OCTET, "Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "bad_origin"


def test_preflight(c: TestClient) -> None:
    ok = c.post("/api/agent-updates/releases/preflight", json={"size_bytes": 20_000_000, "filename": "x.zip"})
    assert ok.status_code == 200 and ok.json() == {"ok": True, "max_bytes": ar.MAX_BUNDLE_BYTES}
    big = c.post("/api/agent-updates/releases/preflight", json={"size_bytes": ar.MAX_BUNDLE_BYTES + 1})
    assert big.status_code == 413 and big.json()["code"] == "too_large"
    assert c.post("/api/agent-updates/releases/preflight", json={"size_bytes": 0}).status_code == 422


def test_upload_rate_limit(c: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ar, "UPLOADS_PER_USER", (2, 3600.0))
    data = rf.bundle(files("9.2.0"))
    assert upload(c, data).status_code == 201
    assert upload(c, data).status_code == 200
    r = upload(c, data)
    assert r.status_code == 429 and r.headers["retry-after"]


# ---------------------------------------------------------------------------------------------- new installs


def test_use_for_new_installs_decides_install_agent_links_and_setup(c: TestClient) -> None:
    old, new = files("9.1.0"), files("9.2.0")
    first = upload(c, rf.bundle(old))
    assert first.status_code == 201 and first.json()["kept_version"] is None  # nothing to keep before the first zip
    second = upload(c, rf.bundle(new))
    assert second.status_code == 201
    # Request 142: the upload alone changes nothing: new installs stay on 9.1.0 until "Roll out to all PCs".
    assert second.json()["kept_version"] == "9.1.0" and second.json()["new_installs_version"] == "9.1.0"
    assert second.json()["can_roll_out"] is True and "Nothing changes on the PCs yet" in second.json()["message"]
    assert c.get("/api/agent-installer").json()["version"] == "9.1.0"
    assert c.post("/api/agent-updates/installer-version", json={"version": None}).status_code == 200
    old_zip = old["installer/Orbit-Agent-Installer-9.1.0.zip"]
    code = make_code(c)
    anon = new_client(c)

    # "Always use the newest": the newest.
    assert c.get("/api/agent-installer").json()["version"] == "9.2.0"
    page = c.get("/api/agent-updates/releases").json()
    assert page["installer_version"] is None and page["installer_in_use"] == "9.2.0" and page["warning"] is None

    r = c.post("/api/agent-updates/installer-version", json={"version": "9.1.0"})
    assert r.status_code == 200, r.text
    assert r.json()["installer_version"] == "9.1.0" and r.json()["installer_in_use"] == "9.1.0"
    assert [x["version"] for x in r.json()["releases"] if x["used_for_new_installs"]] == ["9.1.0"]
    info = c.get("/api/agent-installer").json()
    assert info["version"] == "9.1.0" and info["chosen"] is True and info["signed"] is True
    assert c.get("/api/agent-installer/download").content == old_zip
    link = c.post("/api/agent-installer/link", json={}).json()
    assert link["version"] == "9.1.0" and anon.get(link["url"]).content == old_zip
    setup = anon.get("/api/setup/info", params={"code": code}).json()["package"]
    assert setup["version"] == "9.1.0" and base64.b64decode(setup["release"]["json_b64"]) == old["release.json"]
    assert anon.get("/api/setup/package", params={"code": code}).content == old_zip
    changed = audit_rows(c, "agent_update.installer_version")[-1]
    assert changed.detail == {"from": None, "to": "9.1.0"}

    # Unknown versions are refused; null goes back to the newest.
    assert c.post("/api/agent-updates/installer-version", json={"version": "9.9.9"}).status_code == 404
    assert c.post("/api/agent-updates/installer-version", json={"version": "latest"}).status_code == 422
    r = c.post("/api/agent-updates/installer-version", json={"version": None})
    assert r.json()["installer_version"] is None and r.json()["installer_in_use"] == "9.2.0"
    assert anon.get("/api/setup/info", params={"code": code}).json()["package"]["version"] == "9.2.0"


def test_upload_only_then_roll_out_to_all_pcs(c: TestClient) -> None:
    """Request 142: "Upload only" keeps everything as it was; "Roll out to all PCs" sets the version for new installs
    and turns automatic updates on (super admins only, audited)."""
    from app import agent_auto

    assert upload(c, rf.bundle(files("9.1.0"))).status_code == 201
    assert upload(c, rf.bundle(files("9.2.0"))).status_code == 201
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert agent_auto.target_for(db, c.app.state.settings, au.WINDOWS).version.version == "9.1.0"  # type: ignore
        assert agent_auto.load_config(db).enabled is False
    pv = c.get("/api/agent-updates/releases/9.2.0/roll-out").json()
    assert pv["ready"] is True and pv["automatic_on"] is False and pv["new_installs_version"] == "9.1.0"
    assert pv["pcs"] >= 1 and pv["trading_pcs"] <= pv["pcs"]
    missing = c.get("/api/agent-updates/releases/9.9.9/roll-out").json()
    assert missing["ready"] is False and "no installer zip" in missing["why_not"]
    assert c.post("/api/agent-updates/releases/9.9.9/roll-out").status_code == 409
    staff = staff_client(c, "installer", ["devices.view", "devices.install"], ALL_SCOPE)
    assert staff.post("/api/agent-updates/releases/9.2.0/roll-out").status_code == 403
    r = c.post("/api/agent-updates/releases/9.2.0/roll-out")
    assert r.status_code == 200, r.text
    assert "rolling out" in r.json()["message"] and "Automatic updates were turned on" in r.json()["message"]
    page = c.get("/api/agent-updates/releases").json()
    assert page["installer_version"] == "9.2.0"
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert agent_auto.load_config(db).enabled is True
        run = agent_auto.current_run(db, au.WINDOWS)
        assert run is not None and run.version.version == "9.2.0" and run.status == "running"
    [row] = audit_rows(c, "agent_update.roll_out")
    assert row.detail["version"] == "9.2.0" and row.detail["automatic_turned_on"] is True


def test_fallback_to_the_newest_when_the_chosen_zip_is_gone(c: TestClient, tmp_path: Path) -> None:
    assert upload(c, rf.bundle(files("9.1.0"))).status_code == 201
    assert upload(c, rf.bundle(files("9.2.0"))).status_code == 201
    assert c.post("/api/agent-updates/installer-version", json={"version": "9.1.0"}).status_code == 200
    (releases_root(c) / "installers" / "Orbit-Agent-Installer-9.1.0.zip").unlink()
    info = c.get("/api/agent-installer").json()
    assert info["version"] == "9.2.0" and info["chosen"] is False
    assert "9.1.0" in info["warning"] and "newest one (9.2.0)" in info["warning"]
    page = c.get("/api/agent-updates/releases").json()
    assert page["installer_version"] == "9.1.0" and page["installer_in_use"] == "9.2.0" and "9.1.0" in page["warning"]
    gone = next(x for x in page["releases"] if x["version"] == "9.1.0")
    assert gone["installer"] is None and gone["update_registered"] is True and gone["source"] == "uploaded"
    code = make_code(c)
    assert new_client(c).get("/api/setup/info", params={"code": code}).json()["package"]["version"] == "9.2.0"
    assert str(tmp_path) not in json.dumps(page)


def test_history_lists_every_version_with_sources(c: TestClient) -> None:
    # 9.0.0: installer zip copied the old way (no release); 9.0.5: update published over SSH only; 9.1.0: uploaded.
    host = Path(c.app.state.settings.agent_installer_dir)  # type: ignore[attr-defined]
    host.mkdir(parents=True)
    old_zip = rf.installer_zip("9.0.0", rf.pubkey_text(key()))
    (host / "Orbit-Agent-Installer-9.0.0.zip").write_bytes(old_zip)
    host_pkg = Path(c.app.state.settings.agent_packages_dir)  # type: ignore[attr-defined]
    folder = host_pkg / "9.0.5"
    folder.mkdir()
    for name, data in rf.update_package("9.0.5", key(), notes="ssh publish").items():
        (folder / name).write_bytes(data)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        au.register_version(db, folder, au.load_public_key(rf.pubkey_text(key())), "operator")
    assert upload(c, rf.bundle(files("9.1.0"))).status_code == 201

    page = c.get("/api/agent-updates/releases").json()
    versions = [x["version"] for x in page["releases"]]
    assert versions[:3] == ["9.1.0", "9.0.5", "9.0.0"]
    by = {x["version"]: x for x in page["releases"]}
    assert by["9.1.0"]["source"] == "uploaded" and by["9.1.0"]["installer"]["signed"] is True
    assert (
        by["9.0.5"]["source"] == "host" and by["9.0.5"]["installer"] is None and by["9.0.5"]["notes"] == "ssh publish"
    )
    assert by["9.0.5"]["update_present"] is True and by["9.0.5"]["published_by"] == "operator"
    assert by["9.0.0"]["source"] == "host" and by["9.0.0"]["update_registered"] is False
    assert by["9.0.0"]["installer"]["signed"] is False and by["9.0.0"]["installer"]["source"] == "host"
    assert page["max_upload_bytes"] == ar.MAX_BUNDLE_BYTES

    # Choosing the unsigned one works (manual downloads), with a warning that Orbit Setup refuses it.
    r = c.post("/api/agent-updates/installer-version", json={"version": "9.0.0"}).json()
    assert r["installer_in_use"] == "9.0.0" and "Orbit Setup refuses" in r["warning"]
    code = make_code(c)
    assert new_client(c).get("/api/setup/info", params={"code": code}).json()["package"]["release"] is None

    # Per-version download and 1-hour link for super admins.
    d = c.get("/api/agent-installer/download", params={"version": "9.0.0"})
    assert d.status_code == 200 and d.content == old_zip
    assert audit_rows(c, "agent.installer_download")[-1].detail["source"] == "host"
    link = c.post("/api/agent-installer/link", json={"version": "9.1.0"}).json()
    assert link["version"] == "9.1.0"
    got = new_client(c).get(link["url"])
    assert got.status_code == 200 and zipfile.ZipFile(io.BytesIO(got.content)).read("agent/VERSION") == b"9.1.0\n"
    assert c.get("/api/agent-installer/download", params={"version": "8.0.0"}).status_code == 404


def test_update_check_offers_uploaded_packages_host_folder_first(c: TestClient) -> None:
    f = files("9.1.0")
    assert upload(c, rf.bundle(f)).status_code == 201
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        taken = {i for r in db.scalars(select(AgentRollout)) for i in (r.target_ids or [])}
        dev = next(d for d in au.agent_devices(db) if d.type == "pc" and d.state == "approved" and d.id not in taken)
        dev_id, dev_key = dev.id, dev.device_key
    r = c.post("/api/agent-updates/rollouts", json={"version": "9.1.0", "target": "devices", "target_ids": [dev_id]})
    assert r.status_code == 201, r.text
    auth = {"Authorization": "Orbit-Agent " + "cd" * 32}
    check = c.get("/api/agent/update-check", params={"device_key": dev_key, "version": "0.2.0"}, headers=auth).json()
    assert check["update"] is True and check["version"] == "9.1.0"
    assert c.get(check["package_url"]).content == f["update/orbit-agent-9.1.0.zip"]
    assert c.get(check["manifest_url"]).content == f["update/manifest.json"]

    # A host-published copy of the same file wins (the read-only folder is looked at first).
    host = Path(c.app.state.settings.agent_packages_dir) / "9.1.0"  # type: ignore[attr-defined]
    host.mkdir()
    (host / "manifest.sig").write_bytes(b"host copy")
    assert c.get("/api/agent/files/9.1.0/manifest.sig").content == b"host copy"
    assert c.get("/api/agent/files/9.1.0/manifest.json").content == f["update/manifest.json"]
    # Path tricks never leave the version folder.
    assert c.get("/api/agent/files/9.1.0/..%2Fupdate-pubkey.txt").status_code == 404

    # Files gone from both folders: nothing is offered.
    for p in (releases_root(c) / "packages" / "9.1.0").iterdir():
        p.unlink()
    check = c.get("/api/agent/update-check", params={"device_key": dev_key, "version": "0.2.0"}, headers=auth).json()
    assert check["update"] is False and check["reason"] == "package_missing"


def test_devices_on_and_rollouts_in_history(c: TestClient) -> None:
    assert upload(c, rf.bundle(files("9.1.0"))).status_code == 201
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        dev = au.agent_devices(db)[0]
        dev.agent_version = "9.1.0"
        status = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == dev.id))
        if status is not None:
            status.reported_version = "9.1.0"
        db.commit()
        dev_id = dev.id
    c.post("/api/agent-updates/rollouts", json={"version": "9.1.0", "target": "devices", "target_ids": [dev_id]})
    row = release_row(c, "9.1.0")
    assert row["rollouts"] == 1 and row["devices_on"] >= 1


def test_list_installers_prefers_a_signed_copy(tmp_path: Path) -> None:
    host, up = tmp_path / "host", tmp_path / "up"
    host.mkdir()
    up.mkdir()
    zip_bytes = rf.installer_zip("9.1.0", rf.pubkey_text(key()))
    (host / "Orbit-Agent-Installer-9.1.0.zip").write_bytes(b"PK-host" * 50)
    (up / "Orbit-Agent-Installer-9.1.0.zip").write_bytes(zip_bytes)
    entry = {"filename": "Orbit-Agent-Installer-9.1.0.zip", "size": len(zip_bytes)}
    doc = {"installer": {**entry, "sha256": hashlib.sha256(zip_bytes).hexdigest()}}
    (up / "Orbit-Agent-Installer-9.1.0.release.json").write_text(json.dumps(doc))
    (up / "Orbit-Agent-Installer-9.1.0.release.sig").write_text("{}")
    [f] = ai.list_installers([(host, ai.HOST), (up, ai.UPLOADED)])
    assert f.source == ai.UPLOADED and f.has_release
    (up / "Orbit-Agent-Installer-9.1.0.release.json").unlink()
    [f] = ai.list_installers([(host, ai.HOST), (up, ai.UPLOADED)])
    assert f.source == ai.HOST and not f.has_release
