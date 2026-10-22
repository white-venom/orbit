"""Signing PC Helper releases from the dashboard (request 138: app/release_signing.py, routers/signing.py).

Pairing (one-time code: single use, 10 minutes, only hashes kept), the signer's token auth, rights and "confirm it's
you", the job flow (the encrypted passphrase is deleted at pickup, expiry, one job at a time, a released version is
refused, 5 wrong passphrases lock signing for an hour), the upload running the same checks as "Upload release", the
passphrase never reaching the audit log or the server log, and the outside door passing none of these routes."""

from __future__ import annotations

import base64
import json
import logging
import re
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import release_fixtures as rf
from conftest import login, make_settings, new_client, staff_client
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_outside_entrance import DOOR_ENROLL, _api_routes, _matcher, _passes

from app import agent_installer as ai
from app import release_signing as rs
from app.app_settings import get_setting
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.config import Settings
from app.main import create_app
from app.models import AuditLog, ReleaseSigner, ReleaseSignerCode, ReleaseSignJob
from app.timeutil import utcnow

OCTET = {"Content-Type": "application/octet-stream"}
ALL_SCOPE = {"all": True, "branch_ids": [], "room_ids": []}
_UPDATE_KEY = rf.new_key()
_SIGNER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=3072)
PASSPHRASE = b"correct horse battery staple"
OAEP = padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)


def _b64(i: int) -> str:
    return base64.b64encode(i.to_bytes((i.bit_length() + 7) // 8, "big")).decode()


def pub_fields(key: rsa.RSAPrivateKey = _SIGNER_KEY) -> dict[str, str]:
    nums = key.public_key().public_numbers()
    return {"key_n": _b64(nums.n), "key_e": _b64(nums.e)}


def encrypt(data: bytes = PASSPHRASE, key: rsa.RSAPrivateKey = _SIGNER_KEY) -> str:
    return base64.b64encode(key.public_key().encrypt(data, OAEP)).decode()


@pytest.fixture
def rel_settings(tmp_path: Path) -> Settings:
    packages = tmp_path / "packages"
    packages.mkdir()
    (packages / "update-pubkey.txt").write_text(rf.pubkey_text(_UPDATE_KEY), encoding="utf-8")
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


def db_rows(c: TestClient, model: Any) -> list[Any]:
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        return list(db.scalars(select(model).order_by(model.id)))


def audit_rows(c: TestClient, prefix: str = "agent_update.") -> list[AuditLog]:
    return [a for a in db_rows(c, AuditLog) if a.action.startswith(prefix)]


def pair_code(c: TestClient) -> str:
    r = c.post("/api/agent-updates/signing/pair-code")
    assert r.status_code == 201, r.text
    body = r.json()
    assert "Install-OrbitSigner.ps1 -PairCode " + body["code"] in body["command"]
    # The dashboard certificate is issued for the name "orbit", never an IP.
    assert "-Server https://orbit:" in body["command"] and not re.search(r"-Server https://\d", body["command"])
    return str(body["code"])


class Signer:
    """The Orbit Signer's side, with its own client (no dashboard cookies)."""

    def __init__(self, c: TestClient, token: str) -> None:
        self.http = new_client(c)
        self.token = token

    def post(self, path: str, body: Any = None, **kw: Any) -> Any:
        headers = {"Authorization": f"Orbit-Signer {self.token}", **kw.pop("headers", {})}
        if "content" in kw:
            return self.http.post(f"/api/signer{path}", headers=headers, **kw)
        return self.http.post(f"/api/signer{path}", json=body if body is not None else {}, headers=headers, **kw)

    def beat(self, main: str = "0.3.5", **extra: Any) -> None:
        body = {
            "signer_version": "1.0.0",
            "main_version": main,
            "suggested_notes": "PC Helper: USB fix",
            "key_has_passphrase": True,
            **extra,
        }
        r = self.post("/heartbeat", body)
        assert r.status_code == 204, r.text


def pair(c: TestClient, key: rsa.RSAPrivateKey = _SIGNER_KEY) -> Signer:
    code = pair_code(c)
    r = new_client(c).post(
        "/api/signer/pair",
        json={
            "code": code,
            **pub_fields(key),
            "host_name": "WIN-OBU4J742GQC",
            "user_name": "sujeet",
            "signer_version": "1.0.0",
        },
    )
    assert r.status_code == 201, r.text
    s = Signer(c, r.json()["token"])
    s.beat()
    return s


def new_job(c: TestClient, version: str = "0.3.5", **extra: Any) -> Any:
    status = c.get("/api/agent-updates/signing").json()
    body = {
        "version": version,
        "notes": "PC Helper: USB fix",
        "use_for_new_installs": True,
        "publish_setup": False,
        "enc_passphrase": encrypt(),
        "key_id": status["signer"]["key_id"] if status["signer"] else "x",
        **extra,
    }
    return c.post("/api/agent-updates/signing/jobs", json=body)


def bundle(version: str, **kw: Any) -> bytes:
    return rf.bundle(rf.bundle_files(version, _UPDATE_KEY, **kw))


# ---------------------------------------------------------------------------------------------- pairing


def test_pairing_code_is_single_use_hashed_and_expires(c: TestClient) -> None:
    assert c.get("/api/agent-updates/signing").json()["paired"] is False
    code = pair_code(c)
    assert c.get("/api/agent-updates/signing").json()["pair_code_expires_at"] is not None
    codes = db_rows(c, ReleaseSignerCode)
    assert len(codes) == 1 and codes[0].code_hash == rs.sha256_hex(rs.normalize_code(code))
    assert code not in json.dumps([a.detail for a in audit_rows(c)])

    other = new_client(c)
    body = {"code": code.lower().replace("-", " "), **pub_fields(), "host_name": "HOST", "user_name": "op"}
    r = other.post("/api/signer/pair", json=body)
    assert r.status_code == 201, r.text
    token = r.json()["token"]
    signers = db_rows(c, ReleaseSigner)
    assert len(signers) == 1 and signers[0].token_hash == rs.sha256_hex(token) and token not in signers[0].token_hash
    assert signers[0].key_id == r.json()["key_id"] == rs.key_id_of(pub_fields()["key_n"])
    assert signers[0].paired_by == "admin"
    # The same code again: refused (single use).
    r = other.post("/api/signer/pair", json=body)
    assert r.status_code == 403 and r.json()["code"] == "bad_pair_code"

    # An expired code is refused; a new code ends the older unused one.
    old = pair_code(c)
    newer = pair_code(c)
    assert other.post("/api/signer/pair", json={**body, "code": old}).status_code == 403
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        row = db.scalar(
            select(ReleaseSignerCode).where(ReleaseSignerCode.code_hash == rs.sha256_hex(rs.normalize_code(newer)))
        )
        row.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert other.post("/api/signer/pair", json={**body, "code": newer}).status_code == 403
    assert other.post("/api/signer/pair", json={**body, "code": "not-a-code"}).status_code == 403
    actions = [a.action for a in audit_rows(c)]
    assert actions.count("agent_update.signer_paired") == 1
    assert actions.count("agent_update.signer_pair_refused") >= 3


def test_pairing_refuses_weak_keys_and_repairing_replaces_the_signer(c: TestClient) -> None:
    small = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    r = new_client(c).post("/api/signer/pair", json={"code": pair_code(c), **pub_fields(small)})
    assert r.status_code == 422 and r.json()["code"] == "bad_key"
    first = pair(c)
    second_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    second = pair(c, second_key)
    # The old token stops working; the new one works.
    assert first.post("/heartbeat", {}).status_code == 401
    second.beat()
    status = c.get("/api/agent-updates/signing").json()
    assert status["signer"]["key_id"] == rs.key_id_of(pub_fields(second_key)["key_n"])
    assert [s.active for s in db_rows(c, ReleaseSigner)] == [False, True]
    paired = [a for a in audit_rows(c) if a.action == "agent_update.signer_paired"]
    assert paired[-1].detail["replaced"] == [db_rows(c, ReleaseSigner)[0].id]


# ---------------------------------------------------------------------------------------------- auth


def test_signer_routes_need_the_token(c: TestClient) -> None:
    s = pair(c)
    anon = new_client(c)
    assert anon.post("/api/signer/heartbeat", json={}).status_code == 401
    assert anon.post("/api/signer/jobs/next", json={}).status_code == 401
    bad = {"Authorization": "Orbit-Signer " + "A" * 64}
    assert anon.post("/api/signer/jobs/next", json={}, headers=bad).status_code == 401
    assert (
        anon.post("/api/signer/heartbeat", json={}, headers={"Authorization": f"Bearer {s.token}"}).status_code == 401
    )
    # A dashboard session is not a signer.
    assert c.post("/api/signer/jobs/next", json={}).status_code == 401
    assert s.post("/jobs/next").status_code == 204


def test_dashboard_routes_are_super_admin_only_with_step_up(c: TestClient) -> None:
    pair(c)
    staff = staff_client(c, "signstaff", ["devices.view"], ALL_SCOPE)
    assert staff.get("/api/agent-updates/signing").status_code == 403
    assert staff.post("/api/agent-updates/signing/pair-code").status_code == 403
    r = staff.post(
        "/api/agent-updates/signing/jobs", json={"version": "0.3.5", "enc_passphrase": "x" * 20, "key_id": "x"}
    )
    assert r.status_code == 403 and r.json()["code"] != "step_up_required"
    # A super admin without a fresh "confirm it's you".
    fresh = new_client(c)
    assert login(fresh).status_code == 200
    assert fresh.get("/api/agent-updates/signing").status_code == 200
    for path in ("/api/agent-updates/signing/pair-code", "/api/agent-updates/signing/unpair"):
        r = fresh.post(path)
        assert r.status_code == 403 and r.json()["code"] == "step_up_required", path
    r = new_job(fresh)
    assert r.status_code == 403 and r.json()["code"] == "step_up_required"
    assert db_rows(c, ReleaseSignJob) == []
    assert new_client(c).get("/api/agent-updates/signing").status_code == 401


# ---------------------------------------------------------------------------------------------- jobs


def test_job_flow_deletes_the_ciphertext_at_pickup_and_publishes(
    c: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    s = pair(c)
    status = c.get("/api/agent-updates/signing").json()
    assert status["signer"]["online"] is True and status["signer"]["main_version"] == "0.3.5"
    assert status["signer"]["main_version_released"] is False
    assert status["signer"]["suggested_notes"] == "PC Helper: USB fix"
    enc = encrypt()
    r = new_job(c, enc_passphrase=enc, publish_setup=True)
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["state"] == "waiting" and [x["step"] for x in job["steps"]] == list(rs.STEPS)
    assert "enc_passphrase" not in job
    assert db_rows(c, ReleaseSignJob)[0].enc_passphrase == enc
    # One job at a time.
    r = new_job(c)
    assert r.status_code == 409 and r.json()["code"] == "job_running"

    r = s.post("/jobs/next")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["id"] == job["id"] and got["enc_passphrase"] == enc
    assert _SIGNER_KEY.decrypt(base64.b64decode(got["enc_passphrase"]), OAEP) == PASSPHRASE
    row = db_rows(c, ReleaseSignJob)[0]
    assert row.enc_passphrase is None and row.state == "running" and row.picked_at is not None
    assert s.post("/jobs/next").status_code == 204  # never handed out twice

    for step in ("prepare", "build", "sign"):
        assert s.post(f"/jobs/{job['id']}/progress", {"step": step, "state": "running", "text": "…"}).json() == {
            "cancel": False
        }
        assert s.post(f"/jobs/{job['id']}/progress", {"step": step, "state": "done", "text": "ok"}).status_code == 200
    # Done is refused before the release was uploaded.
    assert s.post(f"/jobs/{job['id']}/finish", {"ok": True}).status_code == 409
    r = s.post(f"/jobs/{job['id']}/release", content=bundle("0.3.5"), headers=OCTET)
    assert r.status_code == 201, r.text
    assert r.json()["used_for_new_installs"] is True and r.json()["result"] == "uploaded"
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        assert get_setting(db, ai.INSTALLER_VERSION_KEY) == "0.3.5"
    rel = next(x for x in c.get("/api/agent-updates/releases").json()["releases"] if x["version"] == "0.3.5")
    assert rel["installer"]["signed"] is True and rel["published_by"] == "admin" and rel["used_for_new_installs"]
    assert s.post(f"/jobs/{job['id']}/finish", {"ok": True}).status_code == 200
    final = c.get("/api/agent-updates/signing").json()
    assert final["job"]["state"] == "done" and final["job"]["result"]["version"] == "0.3.5"
    assert final["signer"]["main_version_released"] is True
    # The job's progress calls are refused once it ended.
    assert s.post(f"/jobs/{job['id']}/progress", {"step": "build", "state": "done"}).status_code == 409

    # The passphrase (its ciphertext) is in no audit row and no log line.
    actions = [a.action for a in audit_rows(c)]
    for a in (
        "agent_update.sign_job",
        "agent_update.release_upload",
        "agent_update.installer_version",
        "agent_update.sign_job_done",
    ):
        assert a in actions, a
    dump = json.dumps([a.detail for a in audit_rows(c, "")], default=str)
    assert enc not in dump and enc[:40] not in dump and "passphrase" not in dump.lower()
    assert enc[:40] not in caplog.text and PASSPHRASE.decode() not in caplog.text
    # Nowhere in the database either, once picked up.
    assert all(j.enc_passphrase is None for j in db_rows(c, ReleaseSignJob))


def test_waiting_job_expires_and_running_job_goes_stale(c: TestClient) -> None:
    pair(c)
    jid = new_job(c).json()["id"]
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        job = db.get(ReleaseSignJob, jid)
        job.created_at = utcnow() - timedelta(minutes=11)
        db.commit()
    status = c.get("/api/agent-updates/signing").json()
    assert status["job"]["state"] == "expired" and status["job"]["error_code"] == "not_picked_up"
    assert db_rows(c, ReleaseSignJob)[0].enc_passphrase is None

    s = Signer(c, "x")  # re-use the paired signer's token below
    s.token = _token_of_new_pairing(c)
    s.beat()
    jid = new_job(c).json()["id"]
    assert s.post("/jobs/next").status_code == 200
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        job = db.get(ReleaseSignJob, jid)
        job.updated_at = utcnow() - timedelta(minutes=31)
        db.commit()
    status = c.get("/api/agent-updates/signing").json()
    assert status["job"]["state"] == "failed" and status["job"]["error_code"] == "signer_silent"


def _token_of_new_pairing(c: TestClient) -> str:
    r = new_client(c).post("/api/signer/pair", json={"code": pair_code(c), **pub_fields()})
    assert r.status_code == 201, r.text
    return str(r.json()["token"])


def test_job_refusals_offline_released_version_changed_and_cancel(c: TestClient) -> None:
    r = new_job(c)
    assert r.status_code == 409 and r.json()["code"] == "not_paired"
    s = pair(c)
    # A version already on the server (a manual upload) is refused.
    assert c.post("/api/agent-updates/releases", content=bundle("0.3.6"), headers=OCTET).status_code == 201
    s.beat(main="0.3.6")
    assert c.get("/api/agent-updates/signing").json()["signer"]["main_version_released"] is True
    r = new_job(c, "0.3.6")
    assert r.status_code == 409 and r.json()["code"] == "already_released"
    # Main moved on since the page loaded.
    s.beat(main="0.3.7")
    r = new_job(c, "0.3.6")
    assert r.status_code == 409 and r.json()["code"] == "version_changed"
    # The signer re-paired since the page loaded (another key id).
    r = new_job(c, "0.3.7", key_id="0000000000000000")
    assert r.status_code == 409 and r.json()["code"] == "signer_changed"
    # A ciphertext that is not one block for the signer's key.
    r = new_job(c, "0.3.7", enc_passphrase=base64.b64encode(b"x" * 100).decode())
    assert r.status_code == 422
    # Offline: no heartbeat for 2 minutes.
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        signer = db.scalar(select(ReleaseSigner).where(ReleaseSigner.active.is_(True)))
        signer.last_seen_at = utcnow() - timedelta(minutes=2)
        db.commit()
    assert c.get("/api/agent-updates/signing").json()["signer"]["online"] is False
    r = new_job(c, "0.3.7")
    assert r.status_code == 409 and r.json()["code"] == "signer_offline"
    s.beat(main="0.3.7")
    # Cancel: a waiting job ends at once (ciphertext deleted); a running one is asked to stop.
    jid = new_job(c, "0.3.7").json()["id"]
    r = c.post(f"/api/agent-updates/signing/jobs/{jid}/cancel")
    assert r.status_code == 200 and r.json()["state"] == "cancelled"
    assert db_rows(c, ReleaseSignJob)[-1].enc_passphrase is None
    jid = new_job(c, "0.3.7").json()["id"]
    assert s.post("/jobs/next").status_code == 200
    assert c.post(f"/api/agent-updates/signing/jobs/{jid}/cancel").json()["cancel_requested"] is True
    assert s.post(f"/jobs/{jid}/progress", {"step": "prepare", "state": "done"}).json() == {"cancel": True}
    assert s.post(f"/jobs/{jid}/finish", {"ok": False, "error_code": "cancelled"}).status_code == 200
    assert c.get("/api/agent-updates/signing").json()["job"]["state"] == "cancelled"
    assert c.post(f"/api/agent-updates/signing/jobs/{jid}/cancel").status_code == 409


def test_upload_runs_the_release_checks(c: TestClient) -> None:
    s = pair(c)
    jid = new_job(c).json()["id"]
    # Before pickup the job is not running: no upload.
    assert s.post(f"/jobs/{jid}/release", content=bundle("0.3.5"), headers=OCTET).status_code == 409
    assert s.post("/jobs/next").status_code == 200
    tampered = rf.bundle_files("0.3.5", _UPDATE_KEY)
    tampered["installer/Orbit-Agent-Installer-0.3.5.zip"] = rf.installer_zip(
        "0.3.5", rf.pubkey_text(_UPDATE_KEY), pad=4100
    )
    r = s.post(f"/jobs/{jid}/release", content=rf.bundle(tampered), headers=OCTET)
    assert r.status_code == 422 and r.json()["code"] == "installer_mismatch"
    other_key = rf.new_key()
    r = s.post(f"/jobs/{jid}/release", content=rf.bundle(rf.bundle_files("0.3.5", other_key)), headers=OCTET)
    assert r.status_code == 422 and r.json()["code"] == "bad_signature"
    # Another version than the job's is refused, and nothing of it is stored.
    r = s.post(f"/jobs/{jid}/release", content=bundle("0.3.9"), headers=OCTET)
    assert r.status_code == 409 and r.json()["code"] == "wrong_version"
    assert all(x["version"] != "0.3.9" for x in c.get("/api/agent-updates/releases").json()["releases"])
    refused = [a for a in audit_rows(c) if a.action == "agent_update.release_refused"]
    assert len(refused) == 3 and all(a.detail.get("via") == "signer" for a in refused)
    # JSON bodies are refused on the upload path; octet-stream on other signer paths too.
    assert s.post(f"/jobs/{jid}/progress", content=b"x", headers=OCTET).status_code == 415
    assert s.post(f"/jobs/{jid}/finish", {"ok": False, "error": "Build failed: csc.exe"}).status_code == 200
    job = c.get("/api/agent-updates/signing").json()["job"]
    assert job["state"] == "failed" and job["error"] == "Build failed: csc.exe"


def test_five_wrong_passphrases_lock_signing_for_an_hour(c: TestClient) -> None:
    s = pair(c)
    for i in range(rs.WRONG_PASSPHRASE_LIMIT):
        jid = new_job(c).json()["id"]
        assert s.post("/jobs/next").status_code == 200
        r = s.post(
            f"/jobs/{jid}/finish",
            {"ok": False, "error_code": "wrong_passphrase", "error": "Cannot open the signing key"},
        )
        assert r.status_code == 200
        job = c.get("/api/agent-updates/signing").json()["job"]
        assert job["error"] == "Wrong passphrase", i
    status = c.get("/api/agent-updates/signing").json()
    assert status["locked_until"] is not None
    r = new_job(c)
    assert r.status_code == 429 and r.json()["code"] == "too_many_wrong_passphrases"
    assert [a.action for a in audit_rows(c)].count("agent_update.signing_locked") == 1
    # An hour later it opens again.
    with c.app.state.sessionmaker() as db:  # type: ignore[attr-defined]
        for j in db.scalars(select(ReleaseSignJob)):
            j.finished_at = utcnow() - timedelta(minutes=61)
        db.commit()
    assert c.get("/api/agent-updates/signing").json()["locked_until"] is None
    assert new_job(c).status_code == 201


def test_unpair_from_the_dashboard_and_from_the_signer(c: TestClient) -> None:
    s = pair(c)
    jid = new_job(c).json()["id"]
    r = c.post("/api/agent-updates/signing/unpair")
    assert r.status_code == 200 and r.json()["paired"] is False
    assert db_rows(c, ReleaseSignJob)[0].state == "failed" and db_rows(c, ReleaseSignJob)[0].enc_passphrase is None
    assert s.post("/heartbeat", {}).status_code == 401
    assert c.post("/api/agent-updates/signing/unpair").status_code == 404
    s2 = pair(c)
    assert s2.post("/unpair").status_code == 204
    assert c.get("/api/agent-updates/signing").json()["paired"] is False
    assert jid


# ---------------------------------------------------------------------------------------------- the outside door


def test_outside_door_passes_no_signing_route(c: TestClient, tmp_path: Path) -> None:
    routes = [r.path for r in _api_routes(tmp_path) if r.path.startswith(("/api/signer", "/api/agent-updates/signing"))]
    assert len(routes) >= 10
    pc = _matcher("ORBIT_SITE_NAME", "pc")
    for path in routes:
        assert not _passes(path, pc), path
        assert not _passes(path, DOOR_ENROLL), path
    # And the backend refuses requests marked as coming through the door, even with a valid token or session.
    s = pair(c)
    out = {"X-Orbit-Entrance": "outside"}
    assert s.post("/heartbeat", {}, headers=out).status_code == 403
    assert (
        new_client(c).post("/api/signer/pair", json={"code": pair_code(c), **pub_fields()}, headers=out).status_code
        == 403
    )
    assert c.get("/api/agent-updates/signing", headers=out).status_code == 403
    assert c.post("/api/agent-updates/signing/pair-code", headers=out).status_code == 403
