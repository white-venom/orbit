"""Agent self-update, part 2: the session helpers' read-only GET /api/agent/latest, Linux agent packages and rollouts
(platform "linux": migration 0024, own folder, own files route, never mixed with Windows), and Linux release bundles
(New-OrbitRelease.ps1 -Linux) in the Releases list."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import release_fixtures as rf
from conftest import db_url_for, login, make_settings
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app import agent_updates as au
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.db import make_engine, make_sessionmaker, run_migrations
from app.main import create_app
from app.models import AgentRollout, AgentUpdateStatus, AgentVersion, Branch, Device, Room
from app.timeutil import utcnow

_KEYS: dict[str, rsa.RSAPrivateKey] = {}
OCTET = {"Content-Type": "application/octet-stream"}
AUTH = {"Authorization": "Orbit-Agent " + "cd" * 32}
AUTH_WIN = {"Authorization": "Orbit-Agent " + "ab" * 32}
LINUX_OS = {"family": "linux", "name": "Ubuntu 24.04.1 LTS", "version": "24.04"}


def key(name: str = "orbit") -> rsa.RSAPrivateKey:
    if name not in _KEYS:
        _KEYS[name] = rf.new_key()
    return _KEYS[name]


def tar_gz(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def linux_package(version: str, priv: rsa.RSAPrivateKey | None = None, **patch: Any) -> dict[str, bytes]:
    """manifest.json, manifest.sig and orbit-agent-linux-<v>.tar.gz like New-OrbitRelease.ps1 -Linux builds them."""
    files = {
        "VERSION": f"{version}\n".encode(),
        "install-orbit-linux.sh": b"#!/bin/bash\n",
        "updater/orbit_updater.py": b"# updater\n",
        "collectors/orbit_collect.py": b"# collector\n",
        "bin/update-pubkey.txt": rf.pubkey_text(priv or key()).encode(),
    }
    blob = tar_gz(files)
    manifest = {
        "format": 1,
        "product": au.LINUX_PRODUCT,
        "version": version,
        "created_at": "2026-10-12T09:00:00Z",
        "min_installer_version": "0.1.0",
        "notes": f"Linux {version}",
        "package": f"orbit-agent-linux-{version}.tar.gz",
        "package_sha256": hashlib.sha256(blob).hexdigest(),
        "package_size": len(blob),
        "files": [{"path": p, "sha256": hashlib.sha256(b).hexdigest(), "size": len(b)} for p, b in files.items()],
        **patch,
    }
    raw = json.dumps(manifest, indent=1).encode()
    return {"manifest.json": raw, "manifest.sig": rf.sign(priv or key(), raw).encode(), manifest["package"]: blob}


def write_package(root: Path, version: str, **kw: Any) -> Path:
    folder = root / "linux" / version
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in linux_package(version, **kw).items():
        (folder / name).write_bytes(data)
    return folder


def linux_installer(version: str, pubkey: str | None) -> bytes:
    top = f"Orbit-Agent-Linux-{version}"
    files = {f"{top}/VERSION": f"{version}\n".encode(), f"{top}/install-orbit-linux.sh": b"#!/bin/bash\n"}
    if pubkey is not None:
        files[f"{top}/bin/update-pubkey.txt"] = pubkey.encode()
    return tar_gz(files)


def linux_bundle(version: str, priv: rsa.RSAPrivateKey | None = None, installer: bytes | None = None) -> bytes:
    priv = priv or key()
    pkg = linux_package(version, priv)
    inst = installer if installer is not None else linux_installer(version, rf.pubkey_text(priv))
    doc = json.loads(rf.release_json(version, priv, pkg["manifest.json"], inst))
    doc["product"] = au.LINUX_PRODUCT
    doc["installer"]["filename"] = f"Orbit-Agent-Linux-{version}.tar.gz"
    rel = json.dumps(doc, indent=2).encode()
    files = {"release.json": rel, "release.sig": rf.sign(priv, rel).encode()}
    files.update({f"update/{n}": b for n, b in pkg.items()})
    files[f"installer/Orbit-Agent-Linux-{version}.tar.gz"] = inst
    return rf.bundle(files)


# ---------------------------------------------------------------------------------------------- fixtures


@pytest.fixture
def lx_settings(tmp_path: Path) -> Settings:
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
def c(lx_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(lx_settings), base_url="http://testserver") as client:
        assert login(client).status_code == 200
        assert client.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
        yield client


def packages(c: TestClient) -> Path:
    return Path(c.app.state.settings.agent_packages_dir)  # type: ignore[attr-defined]


def register_linux(c: TestClient, version: str) -> AgentVersion:
    folder = write_package(packages(c), version)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row, _ = au.register_version(db, folder, au.load_public_key(rf.pubkey_text(key())), "op", platform=au.LINUX)
        return row


def register_windows(c: TestClient, version: str) -> AgentVersion:
    folder = packages(c) / version
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in rf.update_package(version, key()).items():
        (folder / name).write_bytes(data)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row, _ = au.register_version(db, folder, au.load_public_key(rf.pubkey_text(key())), "op")
        return row


def add_linux_device(c: TestClient, hostname: str = "ops-ubuntu-01", agent_version: str = "0.1.1") -> Device:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        room = db.scalar(
            select(Room).join(Branch, Branch.id == Room.branch_id).where(Branch.code == "HO", Room.code == "SR")
        )
        assert room is not None
        d = Device(
            device_key=f"LX-{hostname}",
            serial=f"LX-{hostname}",
            hostname=hostname,
            type="server",
            state="approved",
            room_id=room.id,
            discovered_by="agent",
            primary_ip="192.168.5.161",
            agent_version=agent_version,
            os=LINUX_OS,
            approved_at=utcnow(),
            last_seen_at=utcnow(),
        )
        db.add(d)
        db.commit()
        db.refresh(d)
        db.expunge(d)
        return d


def windows_device(c: TestClient) -> Device:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        taken = {i for r in db.scalars(select(AgentRollout)) for i in (r.target_ids or [])}
        d = next(x for x in au.agent_devices(db) if x.type == "pc" and x.state == "approved" and x.id not in taken)
        db.expunge(d)
        return d


def check(c: TestClient, dev: Device, version: str, platform: str | None = "linux", headers: Any = None) -> Any:
    params = {"device_key": dev.device_key, "version": version}
    if platform:
        params["platform"] = platform
    return c.get("/api/agent/update-check", params=params, headers=headers or AUTH)


def latest(c: TestClient, dev: Device, version: str, **extra: str) -> Any:
    return c.get("/api/agent/latest", params={"device_key": dev.device_key, "version": version, **extra})


def reset_limits(c: TestClient) -> None:
    c.app.state.agent_limiter = au.RateLimiter()  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------------------------- migration, packages


def test_migration_one_version_number_per_platform(tmp_path: Path) -> None:
    url = db_url_for(tmp_path)
    run_migrations(url)
    with make_sessionmaker(make_engine(url))() as db:
        common = {"package_sha256": "a" * 64, "manifest_sha256": "b" * 64, "package_file": "x"}
        db.add(AgentVersion(version="0.2.0", **common))
        db.add(AgentVersion(version="0.2.0", platform="linux", **common))
        db.commit()
        assert {(v.platform, v.version) for v in db.scalars(select(AgentVersion))} == {
            ("windows", "0.2.0"),
            ("linux", "0.2.0"),
        }
        db.add(AgentVersion(version="0.2.0", platform="linux", **common))
        with pytest.raises(IntegrityError):
            db.commit()


def test_linux_packages_are_checked_like_on_the_device(tmp_path: Path) -> None:
    pub = au.load_public_key(rf.pubkey_text(key()))
    url = db_url_for(tmp_path)
    run_migrations(url)
    with make_sessionmaker(make_engine(url))() as db:
        root = tmp_path / "pk"
        folder = write_package(root, "0.1.2")
        assert folder == au.version_folder(root, "0.1.2", au.LINUX)
        row, created = au.register_version(db, folder, pub, "op", platform=au.LINUX)
        assert created and row.platform == "linux" and row.package_file == "orbit-agent-linux-0.1.2.tar.gz"
        # A Linux package is never registered as a Windows one (product and package name differ), and the other way.
        with pytest.raises(au.PackageError, match="orbit-agent format"):
            au.register_version(db, folder, pub, "op")
        win = root / "0.3.0"
        win.mkdir()
        for name, data in rf.update_package("0.3.0", key()).items():
            (win / name).write_bytes(data)
        with pytest.raises(au.PackageError, match="orbit-agent-linux"):
            au.register_version(db, win, pub, "op", platform=au.LINUX)
        # Signed by another key, or without the updater: refused.
        bad = write_package(root, "0.1.3", priv=key("attacker"))
        with pytest.raises(au.PackageError, match=r"manifest\.sig"):
            au.register_version(db, bad, pub, platform=au.LINUX)
        with pytest.raises(au.PackageError, match="misses"):
            au.register_version(
                db,
                write_package(root, "0.1.4", files=[{"path": "VERSION", "sha256": "a" * 64}]),
                pub,
                platform=au.LINUX,
            )
        # The same number can be a Windows version too.
        win2 = root / "0.1.2"
        win2.mkdir()
        for name, data in rf.update_package("0.1.2", key()).items():
            (win2 / name).write_bytes(data)
        assert au.register_version(db, win2, pub, "op")[0].platform == "windows"


# ---------------------------------------------------------------------------------------------- Linux rollouts


def test_linux_rollout_reaches_linux_devices_only(c: TestClient) -> None:
    register_linux(c, "0.1.2")
    register_windows(c, "0.3.5")
    lx = add_linux_device(c)
    win = windows_device(c)
    assert check(c, lx, "0.1.1").json()["reason"] == "no_rollout"

    # A Windows rollout to everyone never covers the Linux device.
    assert c.post("/api/agent-updates/rollouts", json={"version": "0.3.5", "target": "all"}).status_code == 201
    assert check(c, lx, "0.1.1").json()["reason"] == "no_rollout"
    assert check(c, win, "0.3.4", platform=None, headers=AUTH_WIN).json()["version"] == "0.3.5"

    # A Linux rollout to everyone: only Linux devices; the platform comes from the version.
    r = c.post("/api/agent-updates/rollouts", json={"version": "0.1.2", "platform": "linux", "target": "all"})
    assert r.status_code == 201, r.text
    assert r.json()["platform"] == "linux"
    body = check(c, lx, "0.1.1").json()
    assert body["update"] is True and body["version"] == "0.1.2" and body["kind"] == "upgrade"
    assert body["manifest_url"] == "/api/agent/files/linux/0.1.2/manifest.json"
    assert body["package_url"] == "/api/agent/files/linux/0.1.2/orbit-agent-linux-0.1.2.tar.gz"
    reset_limits(c)
    assert check(c, win, "0.3.4", platform=None, headers=AUTH_WIN).json()["version"] == "0.3.5"  # Windows unchanged

    # Downloads come from <packages>/linux/<version>/; the Windows route has no such version.
    folder = packages(c) / "linux" / "0.1.2"
    assert c.get(body["manifest_url"]).content == (folder / "manifest.json").read_bytes()
    assert c.get(body["package_url"]).content == (folder / "orbit-agent-linux-0.1.2.tar.gz").read_bytes()
    assert c.get("/api/agent/files/0.1.2/manifest.json").status_code == 404
    assert c.get("/api/agent/files/linux/0.3.5/manifest.json").status_code == 404
    assert c.get("/api/agent/files/linux/0.1.2/other.txt").status_code == 404

    # The Linux updater reports like Windows; the page shows the state on the Linux row.
    rep = {"device_key": lx.device_key, "version": "0.1.2", "target_version": "0.1.2", "status": "updated"}
    assert c.post("/api/agent/report", json=rep, headers=AUTH).status_code == 204
    page = c.get("/api/agent-updates").json()
    row = next(d for d in page["linux_devices"] if d["device_id"] == lx.id)
    assert row["state"] == "updated" and row["current_version"] == "0.1.2" and row["rollout_id"] == r.json()["id"]
    assert lx.id not in [d["device_id"] for d in page["devices"]]  # Windows table unchanged
    assert page["latest_version"] == "0.3.5" and page["latest_linux_version"] == "0.1.2"
    versions = {(v["platform"], v["version"]): v for v in page["versions"]}
    assert versions[("linux", "0.1.2")]["devices_on"] == 1 and versions[("linux", "0.1.2")]["files_present"]
    ro = next(x for x in page["rollouts"] if x["id"] == r.json()["id"])
    assert ro["platform"] == "linux" and ro["devices_governed"] == 1 and ro["devices_updated"] == 1


def test_platform_mix_ups_are_refused(c: TestClient) -> None:
    register_linux(c, "0.1.2")
    lx = add_linux_device(c)
    win = windows_device(c)
    assert c.post("/api/agent-updates/rollouts", json={"version": "0.1.2", "target": "all"}).status_code == 201
    # A Windows PC that says "linux" (or a Linux device that says "windows") is offered nothing.
    assert check(c, win, "0.3.0", platform="linux", headers=AUTH_WIN).json()["reason"] == "wrong_platform"
    assert check(c, lx, "0.1.1", platform="windows").json()["reason"] == "wrong_platform"
    # Picked devices must run the version's platform.
    r = c.post(
        "/api/agent-updates/rollouts",
        json={"version": "0.1.2", "platform": "linux", "target": "devices", "target_ids": [win.id]},
    )
    assert r.status_code == 422 and "Linux devices" in r.json()["detail"]
    register_windows(c, "0.3.5")
    r = c.post("/api/agent-updates/rollouts", json={"version": "0.3.5", "target": "devices", "target_ids": [lx.id]})
    assert r.status_code == 422 and "Linux devices take Linux versions" in r.json()["detail"]
    r = c.post(
        "/api/agent-updates/rollouts",
        json={"version": "0.1.2", "platform": "linux", "target": "devices", "target_ids": [lx.id]},
    )
    assert r.status_code == 201
    assert (
        c.post(
            "/api/agent-updates/rollouts", json={"version": "0.1.2", "platform": "windows", "target": "all"}
        ).status_code
        == 404
    )


def test_linux_downgrade_needs_a_signed_rollback(c: TestClient) -> None:
    register_linux(c, "0.1.0")
    lx = add_linux_device(c)
    r = c.post(
        "/api/agent-updates/rollouts",
        json={"version": "0.1.0", "platform": "linux", "kind": "rollback", "target": "all"},
    )
    assert r.status_code == 409 and r.json()["code"] == "rollback_not_signed"
    assert (
        c.post(
            "/api/agent-updates/rollouts", json={"version": "0.1.0", "platform": "linux", "target": "all"}
        ).status_code
        == 201
    )
    assert check(c, lx, "0.1.1").json()["reason"] == "newer_installed"  # an update never takes a device back


# ---------------------------------------------------------------------------------------------- GET /api/agent/latest


def test_latest_is_read_only_and_needs_no_identity(c: TestClient) -> None:
    register_windows(c, "0.3.5")
    win = windows_device(c)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        before = db.scalar(select(func.count()).select_from(AgentUpdateStatus))
    assert latest(c, win, "0.3.4").json() == {
        "update": False,
        "reason": None,
        "version": None,
        "kind": None,
        "check_after_seconds": 900,
    }
    assert c.post("/api/agent-updates/rollouts", json={"version": "0.3.5", "target": "all"}).status_code == 201
    body = latest(c, win, "0.3.4", platform="windows").json()
    assert body["update"] is True and body["version"] == "0.3.5" and body["kind"] == "upgrade"
    assert "manifest_url" not in body and "package_url" not in body  # nothing to download from here
    assert latest(c, win, "0.3.5").json()["update"] is False
    unknown = Device(device_key="NOPE-1")
    # No existence oracle: an unknown key looks exactly like a known PC with nothing waiting.
    assert latest(c, unknown, "0.3.4").json() == latest(c, win, "0.3.5").json()
    assert latest(c, win, "latest").status_code == 422
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.scalar(select(func.count()).select_from(AgentUpdateStatus)) == before  # no row, no "last check"


def test_latest_has_its_own_rate_limit(c: TestClient) -> None:
    win = windows_device(c)
    reset_limits(c)
    codes = [latest(c, win, "0.3.4").status_code for _ in range(au.LATEST_LIMIT[0] + 1)]
    assert codes[:-1] == [200] * au.LATEST_LIMIT[0] and codes[-1] == 429
    # The updater's own check (with its identity) is not used up by it.
    assert check(c, win, "0.3.4", platform=None, headers=AUTH_WIN).status_code == 200


def test_latest_flood_does_not_use_up_the_shared_agent_bucket(c: TestClient) -> None:
    win = windows_device(c)
    reset_limits(c)
    codes = [
        c.get("/api/agent/latest", params={"device_key": f"RANDOM-{i}", "version": "0.3.4"}).status_code
        for i in range(au.LATEST_GLOBAL_LIMIT[0] + 5)
    ]
    assert codes[: au.LATEST_GLOBAL_LIMIT[0]] == [200] * au.LATEST_GLOBAL_LIMIT[0] and codes[-1] == 429
    assert check(c, win, "0.3.4", platform=None, headers=AUTH_WIN).status_code == 200  # update-check still answers


def test_latest_for_a_linux_device(c: TestClient) -> None:
    register_linux(c, "0.1.2")
    lx = add_linux_device(c)
    assert (
        c.post(
            "/api/agent-updates/rollouts", json={"version": "0.1.2", "platform": "linux", "target": "all"}
        ).status_code
        == 201
    )
    assert latest(c, lx, "0.1.1", platform="linux").json()["version"] == "0.1.2"
    assert latest(c, lx, "0.1.1", platform="windows").json()["update"] is False  # wrong platform: no offer


# ---------------------------------------------------------------------------------------------- Linux releases


def test_linux_release_upload_and_list(c: TestClient) -> None:
    data = linux_bundle("0.1.2")
    r = c.post("/api/agent-updates/releases", content=data, headers=OCTET)
    assert r.status_code == 201, r.text
    assert r.json()["registered"] is True and r.json()["installer"] == "added"
    root = Path(c.app.state.settings.agent_releases_dir)  # type: ignore[attr-defined]
    assert (root / "packages" / "linux" / "0.1.2" / "orbit-agent-linux-0.1.2.tar.gz").is_file()
    assert (root / "installers" / "Orbit-Agent-Linux-0.1.2.tar.gz").is_file()
    assert (root / "installers" / "Orbit-Agent-Linux-0.1.2.release.json").is_file()
    # The same bundle again: "already uploaded"; the update package is served for Linux rollouts.
    again = c.post("/api/agent-updates/releases", content=data, headers=OCTET)
    assert again.status_code == 200 and again.json()["result"] == "already_uploaded"
    rel = next(x for x in c.get("/api/agent-updates/releases").json()["releases"] if x["platform"] == "linux")
    assert rel["version"] == "0.1.2" and rel["update_registered"] and rel["update_present"]
    assert rel["installer"]["filename"] == "Orbit-Agent-Linux-0.1.2.tar.gz" and rel["installer"]["signed"] is True
    assert rel["used_for_new_installs"] is True  # the newest Linux installer
    assert c.get("/api/agent/files/linux/0.1.2/manifest.json").status_code == 200
    # New Linux installs get it (the Install agent -> Linux tab reads the same folder).
    page = c.get("/api/agent-updates").json()
    assert page["linux_installer_version"] == "0.1.2"


def test_linux_release_refusals(c: TestClient) -> None:
    def up(data: bytes) -> Any:
        return c.post("/api/agent-updates/releases", content=data, headers=OCTET)

    r = up(linux_bundle("0.1.3", installer=linux_installer("0.1.3", None)))
    assert r.status_code == 422 and "update key" in r.json()["detail"]
    r = up(linux_bundle("0.1.4", installer=linux_installer("0.1.9", rf.pubkey_text(key()))))
    assert r.status_code == 422 and r.json()["code"] == "bad_installer"
    r = up(linux_bundle("0.1.5", priv=key("attacker")))
    assert r.status_code == 422 and r.json()["code"] == "bad_signature"
    r = up(linux_bundle("0.1.6", installer=linux_installer("0.1.6", rf.pubkey_text(key("attacker")))))
    assert r.status_code == 422 and "does not trust" in r.json()["detail"]
    root = Path(c.app.state.settings.agent_releases_dir)  # type: ignore[attr-defined]
    assert not (root / "packages" / "linux").exists() or not any((root / "packages" / "linux").iterdir())
