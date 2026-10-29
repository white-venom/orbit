"""Signed, staged agent updates: signatures, registration, targeting, agent check/report, admin API."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import db_url_for, login, make_settings, staff_client
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import agent_update_cli, risk
from app import agent_updates as au
from app.app_settings import set_setting
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings, get_settings
from app.db import run_migrations
from app.main import create_app
from app.models import AgentRollout, AgentUpdateStatus, AgentVersion, AuditLog, Device
from app.timeutil import iso, utcnow

# One 3072-bit key per test run (generation takes a moment).
_KEYS: dict[str, rsa.RSAPrivateKey] = {}


def key(name: str = "orbit") -> rsa.RSAPrivateKey:
    if name not in _KEYS:
        _KEYS[name] = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    return _KEYS[name]


def _b64(i: int) -> str:
    return base64.b64encode(i.to_bytes((i.bit_length() + 7) // 8, "big")).decode()


def pubkey_text(priv: rsa.RSAPrivateKey) -> str:
    nums = priv.public_key().public_numbers()
    n_bytes = nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")
    return json.dumps(
        {"alg": au.SIGNATURE_ALG, "key_id": au.key_id_for_modulus(n_bytes), "n": _b64(nums.n), "e": _b64(nums.e)}
    )


def sign(priv: rsa.RSAPrivateKey, data: bytes) -> str:
    pub = au.load_public_key(pubkey_text(priv))
    raw = priv.sign(data, padding.PKCS1v15(), hashes.SHA256())
    return json.dumps({"alg": au.SIGNATURE_ALG, "key_id": pub.key_id, "sig": base64.b64encode(raw).decode()})


def build_package(
    root: Path,
    version: str,
    priv: rsa.RSAPrivateKey | None = None,
    files: dict[str, str] | None = None,
    manifest_patch: dict[str, Any] | None = None,
) -> Path:
    """A package folder like Publish-OrbitAgentUpdate.ps1 writes: zip + manifest.json + manifest.sig."""
    priv = priv or key()
    files = files or {
        "VERSION": version,
        "installer/Install-Orbit.ps1": "# installer",
        "updater/updater.ps1": "# updater",
        "collectors/inventory.ps1": "# inventory",
    }
    folder = root / version
    folder.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path, text in files.items():
            z.writestr(path, text)
    zip_bytes = buf.getvalue()
    (folder / f"orbit-agent-{version}.zip").write_bytes(zip_bytes)
    manifest: dict[str, Any] = {
        "format": 1,
        "product": "orbit-agent",
        "version": version,
        "created_at": iso(utcnow()),
        "min_installer_version": "0.2.0",
        "notes": f"Test build {version}",
        "package": f"orbit-agent-{version}.zip",
        "package_sha256": hashlib.sha256(zip_bytes).hexdigest(),
        "package_size": len(zip_bytes),
        "files": [
            {"path": p, "sha256": hashlib.sha256(t.encode()).hexdigest(), "size": len(t.encode())}
            for p, t in files.items()
        ],
    }
    manifest.update(manifest_patch or {})
    raw = json.dumps(manifest, indent=1).encode()
    (folder / "manifest.json").write_bytes(raw)
    (folder / "manifest.sig").write_text(sign(priv, raw))
    return folder


def write_rollback(folder: Path, priv: rsa.RSAPrivateKey | None = None, days: int = 7, **patch: Any) -> None:
    manifest_sha = hashlib.sha256((folder / "manifest.json").read_bytes()).hexdigest()
    now = utcnow()
    doc = {
        "format": 1,
        "kind": "rollback",
        "product": "orbit-agent",
        "version": folder.name,
        "manifest_sha256": manifest_sha,
        "issued_at": iso(now - timedelta(minutes=1)),
        "expires_at": iso(now + timedelta(days=days)),
        **patch,
    }
    raw = json.dumps(doc).encode()
    (folder / "rollback.json").write_bytes(raw)
    (folder / "rollback.sig").write_text(sign(priv or key(), raw))


# ---------------------------------------------------------------------------------------------- fixtures


@pytest.fixture
def pkg_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, agent_packages_dir=str(tmp_path / "packages"))


@pytest.fixture
def app_client(pkg_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(pkg_settings), base_url="http://testserver") as c:
        assert login(c).status_code == 200
        # Rollouts, resume, widening and identity resets need "confirm it's you" (test_step_up.py).
        assert c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
        yield c


def packages(c: TestClient) -> Path:
    p = Path(c.app.state.settings.agent_packages_dir)  # type: ignore[attr-defined]
    p.mkdir(parents=True, exist_ok=True)
    return p


def register(c: TestClient, version: str, rollback: bool = False) -> AgentVersion:
    folder = build_package(packages(c), version)
    pub = au.load_public_key(pubkey_text(key()))
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row, _ = au.register_version(db, folder, pub, "tester")
        if rollback:
            write_rollback(folder)
            row = au.register_rollback(db, folder, pub)
        return row


def pick_device(c: TestClient, index: int = 0) -> Device:
    """An approved demo PC with the agent that no demo rollout targets."""
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        taken = {i for r in db.scalars(select(AgentRollout)) for i in (r.target_ids or [])}
        pcs = [d for d in au.agent_devices(db) if d.type == "pc" and d.state == "approved" and d.id not in taken]
        return pcs[index]


AUTH = {"Authorization": "Orbit-Agent " + "ab" * 32}
# A second PC's own identity: one identity on two devices is refused (409 identity_in_use, a copied PC).
AUTH2 = {"Authorization": "Orbit-Agent " + "ef" * 32}


def check(c: TestClient, dev: Device, version: str = "0.2.0", headers: dict[str, str] | None = None) -> Any:
    return c.get(
        "/api/agent/update-check", params={"device_key": dev.device_key, "version": version}, headers=headers or AUTH
    )


def reset_limits(c: TestClient) -> None:
    c.app.state.agent_limiter = au.RateLimiter()  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------------------------- signatures


def test_signature_round_trip_and_tampering() -> None:
    pub = au.load_public_key(pubkey_text(key()))
    data = b'{"version": "1.2.3"}'
    sig = sign(key(), data)
    assert au.verify_signature(pub, data, sig)
    assert not au.verify_signature(pub, data + b" ", sig)  # one byte changed
    assert not au.verify_signature(au.load_public_key(pubkey_text(key("attacker"))), data, sig)
    forged = json.loads(sig)
    forged["key_id"] = "0" * 16
    assert not au.verify_signature(pub, data, json.dumps(forged))
    forged = json.loads(sig)
    forged["alg"] = "none"
    assert not au.verify_signature(pub, data, json.dumps(forged))
    assert not au.verify_signature(pub, data, "not json")
    assert not au.verify_signature(pub, data, json.dumps({**json.loads(sig), "sig": "!!"}))
    # A signature by another key, relabelled with our key id, still fails.
    other = json.loads(sign(key("attacker"), data))
    other["key_id"] = pub.key_id
    assert not au.verify_signature(pub, data, json.dumps(other))


def test_public_key_rules() -> None:
    small = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(au.PackageError, match="3072"):
        au.load_public_key(pubkey_text(small))
    text = json.loads(pubkey_text(key()))
    text["key_id"] = "ffffffffffffffff"
    with pytest.raises(au.PackageError, match="key_id"):
        au.load_public_key(json.dumps(text))
    with pytest.raises(au.PackageError):
        au.load_public_key('{"alg": "ed25519"}')
    # The PowerShell tools write the file with a UTF-8 BOM sometimes; that is fine.
    assert au.load_public_key("\ufeff" + pubkey_text(key())).key_id


def test_versions() -> None:
    assert au.compare_versions("0.10.0", "0.9.9") == 1
    assert au.compare_versions("1.0.0", "1.0.0") == 0
    assert au.compare_versions("0.2.0", "0.2.1") == -1
    assert au.parse_version("1.2") is None and au.parse_version("1.2.3-beta") is None
    assert au.parse_version("v1.2.3") is None


# ---------------------------------------------------------------------------------------------- registration


def test_register_checks_like_a_pc(tmp_path: Path) -> None:
    pub = au.load_public_key(pubkey_text(key()))
    url = db_url_for(tmp_path)
    run_migrations(url)
    from app.db import make_engine, make_sessionmaker

    with make_sessionmaker(make_engine(url))() as db:
        root = tmp_path / "pk"
        folder = build_package(root, "0.3.0")
        row, created = au.register_version(db, folder, pub, "op")
        assert created and row.file_count == 4 and row.key_id == pub.key_id
        assert au.register_version(db, folder, pub)[1] is False  # same content: idempotent

        # Same version, other content (even correctly signed): versions are immutable.
        build_package(
            root, "0.3.0", files={"VERSION": "x", "installer/Install-Orbit.ps1": "evil", "updater/updater.ps1": "u"}
        )
        with pytest.raises(au.PackageError, match="already published"):
            au.register_version(db, folder, pub)

        # Signed by another key.
        bad = build_package(root, "0.4.0", priv=key("attacker"))
        with pytest.raises(au.PackageError, match=r"manifest\.sig"):
            au.register_version(db, bad, pub)

        # Zip changed after signing.
        tampered = build_package(root, "0.5.0")
        (tampered / "orbit-agent-0.5.0.zip").write_bytes(b"PK-not-the-same")
        with pytest.raises(au.PackageError, match=r"size|SHA-256"):
            au.register_version(db, tampered, pub)

        # Unsafe paths and missing required files are refused even when signed.
        for patch, msg in (
            ({"files": [{"path": "../x.ps1", "sha256": "a" * 64}]}, "Unsafe"),
            ({"files": [{"path": "C:/x.ps1", "sha256": "a" * 64}]}, "Unsafe"),
            ({"files": [{"path": "VERSION", "sha256": "a" * 64}]}, "misses"),
            ({"product": "other"}, "manifest"),
            ({"version": "0.6"}, "version"),
        ):
            with pytest.raises(au.PackageError, match=msg):
                au.register_version(db, build_package(root, "0.6.0", manifest_patch=patch), pub)

        # Folder name must equal the version.
        other = build_package(root, "0.7.0")
        moved = other.rename(root / "latest")
        with pytest.raises(au.PackageError, match="named after"):
            au.register_version(db, moved, pub)


def test_rollback_authorization_rules(tmp_path: Path) -> None:
    pub = au.load_public_key(pubkey_text(key()))
    url = db_url_for(tmp_path)
    run_migrations(url)
    from app.db import make_engine, make_sessionmaker

    with make_sessionmaker(make_engine(url))() as db:
        folder = build_package(tmp_path / "pk", "0.3.0")
        au.register_version(db, folder, pub)
        with pytest.raises(au.PackageError, match="needs rollback"):
            au.register_rollback(db, folder, pub)
        write_rollback(folder, priv=key("attacker"))
        with pytest.raises(au.PackageError, match=r"rollback\.sig"):
            au.register_rollback(db, folder, pub)
        write_rollback(folder, manifest_sha256="0" * 64)
        with pytest.raises(au.PackageError, match="another version"):
            au.register_rollback(db, folder, pub)
        write_rollback(folder, days=60)
        with pytest.raises(au.PackageError, match="31 days"):
            au.register_rollback(db, folder, pub)
        write_rollback(folder)
        row = au.register_rollback(db, folder, pub)
        assert au.rollback_valid(row)
        assert not au.rollback_valid(row, utcnow() + timedelta(days=8))


# ---------------------------------------------------------------------------------------------- agent API


def test_update_check_offer_download_and_report(app_client: TestClient) -> None:
    c = app_client
    v = register(c, "0.3.0")
    dev = pick_device(c)
    r = check(c, dev)
    assert r.status_code == 200 and r.json()["update"] is False and r.json()["reason"] == "no_rollout"

    r = c.post("/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "devices", "target_ids": [dev.id]})
    assert r.status_code == 201, r.text
    rollout = r.json()
    assert rollout["target_labels"] == [dev.hostname] and rollout["percent"] == 100

    body = check(c, dev).json()
    assert body["update"] is True and body["version"] == "0.3.0" and body["kind"] == "upgrade"
    assert body["manifest_url"] == "/api/agent/files/0.3.0/manifest.json"
    assert body["package_url"] == "/api/agent/files/0.3.0/orbit-agent-0.3.0.zip"
    assert body["rollback_url"] is None

    # Downloads: exact bytes, only known names of registered versions.
    folder = packages(c) / "0.3.0"
    assert c.get(body["manifest_url"]).content == (folder / "manifest.json").read_bytes()
    assert c.get(body["signature_url"]).content == (folder / "manifest.sig").read_bytes()
    assert c.get(body["package_url"]).content == (folder / v.package_file).read_bytes()
    for bad in (
        "/api/agent/files/0.3.0/other.txt",
        "/api/agent/files/0.3.0/..%2F..%2Fx",
        "/api/agent/files/9.9.9/manifest.json",
    ):
        assert c.get(bad).status_code == 404, bad
    (packages(c) / "8.8.8").mkdir()
    (packages(c) / "8.8.8" / "manifest.json").write_text("{}")
    assert c.get("/api/agent/files/8.8.8/manifest.json").status_code == 404  # not registered

    # Other devices are not offered it; a device already on 0.3.0 is up to date.
    other = pick_device(c, 1)
    assert check(c, other, headers=AUTH2).json()["reason"] == "no_rollout"  # each PC has its own identity
    assert check(c, dev, "0.3.0").json()["reason"] == "up_to_date"
    assert check(c, dev, "0.4.0").json()["reason"] == "newer_installed"  # an update never goes back

    # Reports.
    reset_limits(c)
    rep = {"device_key": dev.device_key, "version": "0.2.0", "target_version": "0.3.0", "status": "started"}
    assert c.post("/api/agent/report", json=rep, headers=AUTH).status_code == 204
    page = c.get("/api/agent-updates").json()
    row = next(d for d in page["devices"] if d["device_id"] == dev.id)
    assert row["state"] == "updating" and row["target_version"] == "0.3.0"
    fail = {**rep, "status": "failed", "error": "Install-Orbit.ps1 exited with 1"}
    assert c.post("/api/agent/report", json=fail, headers=AUTH).status_code == 204
    row = next(d for d in c.get("/api/agent-updates").json()["devices"] if d["device_id"] == dev.id)
    assert row["state"] == "failed" and "exited with 1" in row["error"]
    ok = {**rep, "version": "0.3.0", "status": "updated"}
    assert c.post("/api/agent/report", json=ok, headers=AUTH).status_code == 204
    page = c.get("/api/agent-updates").json()
    row = next(d for d in page["devices"] if d["device_id"] == dev.id)
    assert row["state"] == "updated" and row["current_version"] == "0.3.0"
    assert c.get(f"/api/devices/{dev.id}").json()["agent_version"] == "0.3.0"
    ro = next(r for r in page["rollouts"] if r["id"] == rollout["id"])
    assert ro["devices_governed"] == 1 and ro["devices_updated"] == 1
    assert next(v for v in page["versions"] if v["version"] == "0.3.0")["files_present"] is True

    bad = {**rep, "status": "hacked"}
    assert c.post("/api/agent/report", json=bad, headers=AUTH).status_code == 422
    assert c.post("/api/agent/report", json={**rep, "version": "latest"}, headers=AUTH).status_code == 422


def test_rollout_names_pcs_waiting_in_pending(app_client: TestClient) -> None:
    """Request 150: a rollout also covers PCs still in Pending; the count says how many of its devices those are."""
    c = app_client
    register(c, "0.3.0")
    r = c.post("/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "all", "percent": 100})
    assert r.status_code == 201
    page = c.get("/api/agent-updates").json()
    ro = next(x for x in page["rollouts"] if x["id"] == r.json()["id"])
    before = ro["devices_pending"]  # the demo data has a few PCs in Pending already
    assert 0 <= before <= ro["devices_governed"]
    dev = pick_device(c)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        db.get(Device, dev.id).state = "pending"  # type: ignore[union-attr]
        db.commit()
    page = c.get("/api/agent-updates").json()
    ro = next(x for x in page["rollouts"] if x["id"] == r.json()["id"])
    assert ro["devices_pending"] == before + 1


def test_pause_resume_percent_and_audit(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    dev = pick_device(c)
    r = c.post("/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "all", "percent": 100})
    assert r.status_code == 201
    rid = r.json()["id"]
    assert check(c, dev).json()["update"] is True
    p = c.post(f"/api/agent-updates/rollouts/{rid}/pause")
    assert p.status_code == 200 and p.json()["paused"] is True
    assert check(c, dev).json()["reason"] == "paused"
    page = c.get("/api/agent-updates").json()
    assert next(d for d in page["devices"] if d["device_id"] == dev.id)["state"] == "paused"
    assert c.post(f"/api/agent-updates/rollouts/{rid}/resume").json()["paused"] is False
    assert check(c, dev).json()["update"] is True

    reset_limits(c)
    r = c.patch(f"/api/agent-updates/rollouts/{rid}", json={"percent": 25})
    assert r.status_code == 200 and r.json()["percent"] == 25
    assert c.patch(f"/api/agent-updates/rollouts/{rid}", json={"percent": 0}).status_code == 422
    assert c.post("/api/agent-updates/rollouts/9999/pause").status_code == 404

    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        actions = [a.action for a in db.scalars(select(AuditLog))]
    for a in ("agent_update.rollout", "agent_update.pause", "agent_update.resume", "agent_update.percent"):
        assert a in actions, a
    audit = c.get("/api/audit", params={"action": "agent_update.rollout"}).json()["items"][0]
    assert audit["target_type"] == "agent_rollout" and audit["detail"]["target"] == "all"


def test_targeting_percent_branch_room_and_order(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    register(c, "0.4.0")
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        devices = [d for d in au.agent_devices(db) if d.room is not None]
        d0 = devices[0]
        v3 = db.scalar(select(AgentVersion).where(AgentVersion.version == "0.3.0"))
        v4 = db.scalar(select(AgentVersion).where(AgentVersion.version == "0.4.0"))
        assert v3 is not None and v4 is not None
        r_branch = AgentRollout(id=900, version=v3, target="branches", target_ids=[d0.room.branch_id], percent=100)
        r_room = AgentRollout(id=901, version=v4, target="rooms", target_ids=[d0.room_id], percent=100)
        assert au.rollout_matches(r_branch, d0) and au.rollout_matches(r_room, d0)
        # Newest rollout wins.
        assert au.governing_rollout([r_room, r_branch], d0) is r_room
        # Percent buckets are stable and grow monotonically.
        r_all = AgentRollout(id=902, version=v3, target="all", target_ids=[], percent=30)
        hit30 = {d.id for d in devices if au.rollout_matches(r_all, d)}
        r_all.percent = 60
        hit60 = {d.id for d in devices if au.rollout_matches(r_all, d)}
        assert hit30 <= hit60 and 0 < len(hit30) < len(hit60) < len(devices)
        assert au.bucket(902, d0.device_key) == au.bucket(902, d0.device_key)
        # Picked devices ignore the percentage.
        r_dev = AgentRollout(id=903, version=v3, target="devices", target_ids=[d0.id], percent=1)
        assert au.rollout_matches(r_dev, d0)
        # Decisions.
        pk = packages(c)
        assert au.decide_offer(r_room, "0.3.0", utcnow(), pk).update is True
        assert au.decide_offer(r_room, "0.5.0", utcnow(), pk).reason == "newer_installed"
        r_room.kind = "rollback"
        assert au.decide_offer(r_room, "0.5.0", utcnow(), pk).reason == "rollback_not_signed"
        v4.package_file = "gone.zip"
        assert au.decide_offer(AgentRollout(id=904, version=v4, target="all"), "0.1.0", utcnow(), pk).reason == (
            "package_missing"
        )
        db.rollback()

    # API validation of targets.
    bad = [
        {"version": "0.3.0", "target": "devices", "target_ids": []},
        {"version": "0.3.0", "target": "devices", "target_ids": [999999]},
        {"version": "0.3.0", "target": "branches", "target_ids": [999999]},
        {"version": "0.3.0", "target": "rooms", "target_ids": [999999]},
        {"version": "0.3.0", "target": "everyone"},
        {"version": "0.3.0", "target": "all", "percent": 0},
    ]
    for body in bad:
        assert c.post("/api/agent-updates/rollouts", json=body).status_code == 422, body
    assert c.post("/api/agent-updates/rollouts", json={"version": "9.9.9", "target": "all"}).status_code == 404


def test_rollback_needs_signed_authorization(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # These test versions are all from before the T12 service rename (test_agent_auto.py tests that block).
    monkeypatch.setattr(au, "SERVICE_RENAME_AGENT", "9.0.0")
    c = app_client
    register(c, "0.3.0")
    register(c, "0.4.0")
    dev = pick_device(c)
    body = {"version": "0.3.0", "kind": "rollback", "target": "devices", "target_ids": [dev.id]}
    r = c.post("/api/agent-updates/rollouts", json=body)
    assert r.status_code == 409 and r.json()["code"] == "rollback_not_signed"

    folder = packages(c) / "0.3.0"
    write_rollback(folder)
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        au.register_rollback(db, folder, au.load_public_key(pubkey_text(key())))
    r = c.post("/api/agent-updates/rollouts", json=body)
    assert r.status_code == 201 and r.json()["kind"] == "rollback"
    offer = check(c, dev, "0.4.0").json()
    assert offer["update"] is True and offer["kind"] == "rollback" and offer["version"] == "0.3.0"
    assert offer["rollback_url"] == "/api/agent/files/0.3.0/rollback.json"
    assert c.get(offer["rollback_signature_url"]).status_code == 200
    # An older PC under a rollback rollout still moves up to the rollback version.
    assert check(c, dev, "0.2.0").json()["kind"] == "upgrade"

    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        v = db.scalar(select(AgentVersion).where(AgentVersion.version == "0.3.0"))
        assert v is not None
        v.rollback_expires_at = utcnow() - timedelta(minutes=1)
        db.commit()
    assert check(c, dev, "0.4.0").json()["reason"] == "rollback_not_signed"
    assert any(a["action"] == "agent_update.rollback" for a in c.get("/api/audit").json()["items"])


def test_agent_auth_tofu_and_reset(app_client: TestClient) -> None:
    c = app_client
    dev = pick_device(c)
    params = {"device_key": dev.device_key, "version": "0.2.0"}
    assert c.get("/api/agent/update-check", params=params).status_code == 401
    for h in ("Bearer " + "ab" * 32, "Orbit-Agent short", "Orbit-Agent " + "zz" * 32):
        r = c.get("/api/agent/update-check", params=params, headers={"Authorization": h})
        assert r.status_code == 401 and r.json()["code"] == "agent_auth_required"
    assert check(c, dev).status_code == 200  # first identity is kept
    other = {"Authorization": "Orbit-Agent " + "cd" * 32}
    r = check(c, dev, headers=other)
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_mismatch"
    rep = {"device_key": dev.device_key, "version": "0.2.0", "status": "updated"}
    assert c.post("/api/agent/report", json=rep, headers=other).status_code == 403
    row = next(d for d in c.get("/api/agent-updates").json()["devices"] if d["device_id"] == dev.id)
    assert row["state"] == "identity_mismatch"

    assert c.post(f"/api/agent-updates/devices/{dev.id}/reset-identity").status_code == 204
    assert check(c, dev, headers=other).status_code == 200  # the new identity is trusted now
    assert check(c, dev).status_code == 403  # and the old one no longer
    assert any(a["action"] == "agent_update.reset_identity" for a in c.get("/api/audit").json()["items"])
    assert c.post("/api/agent-updates/devices/999999/reset-identity").status_code == 404


def test_a_new_identity_is_taken_once_right_after_orbits_repair(app_client: TestClient) -> None:
    """O145 (PRIYANSHU-IT, 24-29 Oct 2026): the repair reinstalled the PC, its installer made a new update identity and
    the server refused it for five days. Now: once, within REBIND_WINDOW of the PC's repair download; never again
    after that, never without a repair, never an identity another PC uses."""
    from app.models import AuditLog

    c = app_client
    dev = pick_device(c)
    assert check(c, dev).status_code == 200  # the first identity
    new = {"Authorization": "Orbit-Agent " + "c1" * 32}
    newer = {"Authorization": "Orbit-Agent " + "c2" * 32}
    # No repair: refused, and the Agent updates page shows the mismatch (with its Reset identity button).
    assert check(c, dev, headers=new).json()["code"] == "agent_identity_mismatch"

    def repair_download(ago: timedelta) -> None:
        with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
            db.add(
                AuditLog(
                    at=utcnow() - ago,
                    user_id=None,
                    username="agent:repair-helper",
                    action="agent.repair_helper_download",
                    target_type="device",
                    target_id=dev.id,
                    detail={"version": "0.7.9", "job_id": 1},
                    ip="",
                )
            )
            db.commit()

    repair_download(timedelta(hours=4))  # too long ago
    assert check(c, dev, headers=new).status_code == 403
    repair_download(timedelta(minutes=20))  # Orbit repaired it 20 minutes ago
    assert check(c, dev, headers=new).status_code == 200  # the new identity is taken
    assert check(c, dev).status_code == 403  # the old one no longer
    assert check(c, dev, headers=newer).status_code == 403  # and only once per repair
    rebound = [a for a in c.get("/api/audit").json()["items"] if a["action"] == "agent_update.identity_rebound"]
    assert len(rebound) == 1 and rebound[0]["detail"]["hostname"] == dev.hostname


def test_a_mismatch_shows_even_when_no_check_ever_got_through(app_client: TestClient) -> None:
    """O145: PRIYANSHU-IT's very first check after the repair was refused, so it showed as "not checking in" and the
    Reset identity button never appeared."""
    with app_client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = AgentUpdateStatus(device_id=1, secret_hash="x" * 64, checks=0)
        row.identity_mismatch_at = utcnow()
        assert au.device_state(row, None, "0.7.7")[0] == "identity_mismatch"
        row.identity_mismatch_at = None
        assert au.device_state(row, None, "0.7.7")[0] == "not_checking_in"
        db.rollback()


def test_unknown_device_and_bad_input(app_client: TestClient) -> None:
    c = app_client
    r = c.get("/api/agent/update-check", params={"device_key": "NOPE-123", "version": "0.2.0"}, headers=AUTH)
    assert r.status_code == 200 and r.json() == {**r.json(), "update": False, "reason": "unknown_device"}
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == -1)) is None
    dev = pick_device(c)
    assert check(c, dev, "latest").status_code == 422
    r = c.post("/api/agent/report", json={"device_key": "NOPE", "version": "0.2.0", "status": "failed"}, headers=AUTH)
    assert r.status_code == 404
    # The installer strips characters such as spaces from HostMetadata keys: both spellings match.
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, dev.id)
        assert d is not None
        d.device_key = "ABC 123/XY"
        db.commit()
    r = c.get("/api/agent/update-check", params={"device_key": "ABC123XY", "version": "0.2.0"}, headers=AUTH)
    assert r.json()["reason"] == "no_rollout"


def test_rate_limits(app_client: TestClient) -> None:
    c = app_client
    reset_limits(c)
    dev = pick_device(c)
    for _ in range(au.CHECK_LIMIT[0]):
        assert check(c, dev).status_code == 200
    r = check(c, dev)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    assert check(c, pick_device(c, 1), headers=AUTH2).status_code == 200  # per device, not per IP (NAT)

    lim = au.RateLimiter(max_keys=4)
    assert lim.hit("a", 2, 60) == 0 and lim.hit("a", 2, 60) == 0 and lim.hit("a", 2, 60) > 0
    for k in "bcdefgh":
        assert lim.hit(k, 1, 60) == 0  # pruning keeps memory bounded
    assert len(lim._hits) <= 4


def test_admin_api_is_super_admin_only(app_client: TestClient) -> None:
    c = app_client
    register(c, "0.3.0")
    all_perms = [
        "devices.view",
        "devices.manage",
        "rdp.view",
        "lines.view",
        "networks.view",
        "firewalls.view",
        "remote.view",
        "remote.control",
        "remote.screenshot",
        "power.control",
        "scripts.run",
        "software.install",
        "audit.view",
        "firewall.control",
    ]
    staff = staff_client(c, "updstaff", all_perms, {"all": True, "branch_ids": [], "room_ids": []})
    rid = c.post("/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "all"}).json()["id"]
    calls = [
        ("get", "/api/agent-updates", None),
        ("post", "/api/agent-updates/rollouts", {"version": "0.3.0", "target": "all"}),
        ("post", f"/api/agent-updates/rollouts/{rid}/pause", None),
        ("post", f"/api/agent-updates/rollouts/{rid}/resume", None),
        ("patch", f"/api/agent-updates/rollouts/{rid}", {"percent": 10}),
        ("post", f"/api/agent-updates/devices/{pick_device(c).id}/reset-identity", None),
    ]
    for method, path, body in calls:
        kwargs = {"json": body} if body is not None else {}
        r = getattr(staff, method)(path, **kwargs)
        assert r.status_code == 403 and r.json()["code"] == "forbidden", (method, path)
    anon = TestClient(c.app, base_url="http://testserver")
    assert anon.get("/api/agent-updates").status_code == 401
    # The agent routes need no session, but never expose admin data.
    assert "rollouts" not in check(staff, pick_device(c, 2)).json()


def test_demo_seed_page(client: TestClient) -> None:
    assert login(client).status_code == 200
    assert client.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD}).status_code == 200
    page = client.get("/api/agent-updates").json()
    assert [v["version"] for v in page["versions"]] == ["0.2.0", "0.1.0"]
    assert page["latest_version"] == "0.2.0"
    v1 = page["versions"][1]
    assert v1["demo"] is True and v1["rollback_available"] is True and v1["files_present"] is False
    assert page["rollouts"][0]["target"] == "devices" and page["rollouts"][0]["devices_governed"] == 3
    states = {d["state"] for d in page["devices"]}
    assert {"updated", "failed", "no_rollout", "not_checking_in"} <= states
    t = page["totals"]
    assert (
        t["devices"]
        == len(page["devices"])
        == sum(t[k] for k in ("updated", "pending", "failed", "not_checking_in", "no_rollout"))
    )
    # A demo version has no files, so a PC is never offered it.
    r = client.post("/api/agent-updates/rollouts", json={"version": "0.2.0", "target": "all"})
    assert r.status_code == 201
    dev = next(d for d in page["devices"] if d["state"] == "no_rollout")
    with client.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, dev["device_id"])
        assert d is not None
        key_ = d.device_key
    r = client.get("/api/agent/update-check", params={"device_key": key_, "version": "0.1.0"}, headers=AUTH)
    assert r.json()["reason"] == "package_missing"


def test_cli_register(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    url = db_url_for(tmp_path, "cli.db")
    run_migrations(url)
    root = tmp_path / "packages"
    folder = build_package(root, "0.3.0")
    (root / "update-pubkey.txt").write_text(pubkey_text(key()))
    monkeypatch.setenv("ORBIT_DATABASE_URL", url)
    monkeypatch.setenv("ORBIT_AGENT_PACKAGES_DIR", str(root))
    get_settings.cache_clear()
    try:
        assert agent_update_cli.main(["register", str(folder), "--by", "sujeet"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] and out["created"] and out["version"] == "0.3.0"
        assert agent_update_cli.main(["register", str(folder)]) == 0
        assert json.loads(capsys.readouterr().out)["created"] is False
        # Outside the packages folder, or signed by another key: refused with exit code 2.
        stray = build_package(tmp_path / "elsewhere", "0.4.0")
        assert agent_update_cli.main(["register", str(stray)]) == 2
        assert "Copy the package" in json.loads(capsys.readouterr().out)["error"]
        evil = build_package(root, "0.5.0", priv=key("attacker"))
        assert agent_update_cli.main(["register", str(evil)]) == 2
        assert "manifest.sig" in json.loads(capsys.readouterr().out)["error"]
        write_rollback(folder)
        assert agent_update_cli.main(["register-rollback", str(folder)]) == 0
        assert json.loads(capsys.readouterr().out)["rollback_expires_at"]
        assert agent_update_cli.main(["list"]) == 0
        assert [v["version"] for v in json.loads(capsys.readouterr().out)["versions"]] == ["0.3.0"]
    finally:
        get_settings.cache_clear()


def test_shared_pc_gets_agent_updates(app_client: TestClient) -> None:
    """A Shared PC runs the Orbit agent too (bug found live 2026-09-30: a rollout to it gave 422 "Unknown devices
    with the Orbit agent")."""
    assert set(au.AGENT_DEVICE_TYPES) == set(risk.AGENT_TYPES)
    c = app_client
    register(c, "0.3.0")
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        spc = next(d for d in au.agent_devices(db) if d.type == "shared_pc" and d.state == "approved")
        # The demo shared PC is on the trading LAN: during market hours it would wait (test_agent_auto.py tests that).
        set_setting(db, au.MARKET_HOURS_SETTING, False, None)
        db.commit()
    r = c.post("/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "devices", "target_ids": [spc.id]})
    assert r.status_code == 201, r.text
    body = check(c, spc).json()
    assert body["update"] is True and body["version"] == "0.3.0"
    row = next(d for d in c.get("/api/agent-updates").json()["devices"] if d["device_id"] == spc.id)
    assert row["target_version"] == "0.3.0"


def test_newest_version_rule() -> None:
    assert au.newest_version("0.2.5", "0.2.6") == "0.2.6"
    assert au.newest_version("0.10.0", "0.9.9") == "0.10.0"
    assert au.newest_version(None, "0.2.6") == "0.2.6"
    assert au.newest_version("0.2.6", None) == "0.2.6"
    assert au.newest_version("garbage", "0.2.1") == "0.2.1"  # a value that parses wins
    assert au.newest_version("7.0.4", None) == "7.0.4"
    assert au.newest_version(None, "") is None


def test_rollout_state_rule() -> None:
    # matched, governed, updated
    assert au.rollout_state(False, 1, 0, 0) == "superseded"  # newer rollouts decide for its only device
    assert au.rollout_state(True, 2, 0, 0) == "superseded"  # paused, but nothing left to resume
    assert au.rollout_state(True, 1, 1, 0) == "paused"
    assert au.rollout_state(True, 1, 1, 1) == "paused"  # can still be resumed
    assert au.rollout_state(False, 2, 2, 2) == "finished"
    assert au.rollout_state(False, 2, 2, 1) == "active"
    assert au.rollout_state(False, 0, 0, 0) == "active"  # covers nobody yet (an empty room): may still get devices


def test_rollouts_superseded_and_finished(app_client: TestClient) -> None:
    """QA 2026-10-04 (B3): an older rollout to the same PC showed "Active" with a Pause button although a newer one
    decides for that PC; a rollout whose PCs all updated showed "Done" with Pause."""
    c = app_client
    register(c, "0.3.0")
    register(c, "0.4.0")
    dev = pick_device(c)
    old = c.post("/api/agent-updates/rollouts", json={"version": "0.3.0", "target": "devices", "target_ids": [dev.id]})
    new = c.post("/api/agent-updates/rollouts", json={"version": "0.4.0", "target": "devices", "target_ids": [dev.id]})
    assert old.status_code == 201 and new.status_code == 201
    page = c.get("/api/agent-updates").json()
    states = {r["id"]: r["state"] for r in page["rollouts"]}
    assert states[old.json()["id"]] == "superseded"
    assert states[new.json()["id"]] == "active"

    reset_limits(c)
    assert check(c, dev).json()["version"] == "0.4.0"  # the PC checks in and gets the newer rollout's version
    ok = {"device_key": dev.device_key, "version": "0.4.0", "target_version": "0.4.0", "status": "updated"}
    assert c.post("/api/agent/report", json=ok, headers=AUTH).status_code == 204
    page = c.get("/api/agent-updates").json()
    assert next(r for r in page["rollouts"] if r["id"] == new.json()["id"])["state"] == "finished"
    paused = c.post(f"/api/agent-updates/rollouts/{new.json()['id']}/pause").json()
    assert paused["state"] == "paused"  # a paused one can always be resumed


def test_agent_version_is_the_newest_of_inventory_and_updater(app_client: TestClient) -> None:
    """QA 2026-10-04 (B4): right after an update the device page showed the old version for ~10 minutes (the Zabbix
    inventory item had not caught up) while Agent updates already showed the new one."""
    c = app_client
    dev = pick_device(c)
    reset_limits(c)
    ok = {"device_key": dev.device_key, "version": "0.3.0", "target_version": "0.3.0", "status": "updated"}
    assert c.post("/api/agent/report", json=ok, headers=AUTH).status_code == 204
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, dev.id)
        assert d is not None
        d.agent_version = "0.2.0"  # the next Zabbix sync writes the inventory's (older) value back
        db.commit()
    assert c.get(f"/api/devices/{dev.id}").json()["agent_version"] == "0.3.0"
    row = next(x for x in c.get("/api/agent-updates").json()["devices"] if x["device_id"] == dev.id)
    assert row["current_version"] == "0.3.0"

    # A reinstall with a newer installer: the inventory knows first, the updater reports at its next check.
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        d = db.get(Device, dev.id)
        assert d is not None
        d.agent_version = "0.5.0"
        db.commit()
    assert c.get(f"/api/devices/{dev.id}").json()["agent_version"] == "0.5.0"
    row = next(x for x in c.get("/api/agent-updates").json()["devices"] if x["device_id"] == dev.id)
    assert row["current_version"] == "0.5.0"
