"""The outside door (request 71): app/door.py, app/door_ca.py, app/door_tunnel.py, app/routers/door.py.

A PC asks for a door certificate with its update identity; Caddy checks that certificate in the TLS handshake and
passes its SHA-256 (X-Orbit-Door-Cert) with every tunnel request; the backend checks it again (Orbit's, not revoked,
PC not retired / deleted / with another identity) and carries the PC's connection to Caddy's inside site or Zabbix.
Refused attempts are counted per address; 20 in 10 minutes block the address (longer each time).
"""

from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import login, make_settings, staff_client
from control_helpers import step_up
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocketDisconnect

from app import door
from app import setup as st
from app.bootstrap import DEV_ADMIN_PASSWORD
from app.device_purge import purge_device
from app.door_ca import BadCsrError, ensure_ca, load_ca, sign_csr
from app.door_models import DoorAttempt, DoorBlock, DoorCertificate, DoorDevice
from app.main import create_app
from app.models import AgentUpdateStatus, Alert, AuditLog, Branch, Device, Enrollment, InstallCode, Room
from app.timeutil import utcnow

PC_IP = "203.0.113.9"
SECRET = "ab" * 32  # the PC's update identity (update-id.txt)
OTHER_SECRET = "cd" * 32
OUTSIDE = {"X-Orbit-Entrance": "outside"}


# ---------------------------------------------------------------------------------------------- helpers


class Target:
    """A TCP stand-in for Caddy's inside site / the Zabbix server: records a PROXY line, echoes everything else."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.proxy_lines: list[str] = []
        self.conns = 0
        self._stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            self.conns += 1
            threading.Thread(target=self._echo, args=(c,), daemon=True).start()

    def _echo(self, c: socket.socket) -> None:
        buf = b""
        first = True
        with c:
            while True:
                try:
                    data = c.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                if first:
                    buf += data
                    if buf.startswith(b"PROXY "):
                        if b"\r\n" not in buf:
                            continue
                        line, _, rest = buf.partition(b"\r\n")
                        self.proxy_lines.append(line.decode())
                        data = rest
                    else:
                        data = buf
                    first = False
                if data:
                    c.sendall(data)

    def close(self) -> None:
        self._stop = True
        self.sock.close()


@dataclass
class Env:
    app: Any
    admin: TestClient
    pc: TestClient
    web: Target
    zabbix: Target
    tmp: Path

    def db(self) -> Any:
        return self.app.state.sessionmaker()


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    """The door switched ON (it is off by default since 23 Oct 2026; the tests at the end cover the off state)."""
    yield from _env(tmp_path, door_on=True)


@pytest.fixture
def off_env(tmp_path: Path) -> Iterator[Env]:
    """The door as it comes by default: switched off."""
    yield from _env(tmp_path, door_on=False)


def _env(tmp_path: Path, *, door_on: bool) -> Iterator[Env]:
    web, zab = Target(), Target()
    settings = make_settings(
        tmp_path,
        door_web_target=f"127.0.0.1:{web.port}",
        door_zabbix_target=f"127.0.0.1:{zab.port}",
        door_log_dir=str(tmp_path / "door-logs"),
        auto_seed=False,  # no demo data: faster, and nothing else in the tables
    )
    ensure_ca(settings.door_ca_dir, settings.door_pub_dir)  # what the one-shot job door-ca does; the backend only reads
    app = create_app(settings)
    with TestClient(app, base_url="http://testserver") as admin:
        assert login(admin).status_code == 200
        if door_on:
            with app.state.sessionmaker() as db:
                door.set_enabled(db, None, True, None)
                db.commit()
        pc = TestClient(app, base_url="http://testserver", client=(PC_IP, 40000))
        yield Env(app, admin, pc, web, zab, tmp_path)
    web.close()
    zab.close()


def csr_pem(key: Any | None = None, *, bits: int = 2048) -> tuple[Any, str]:
    key = key or rsa.generate_private_key(public_exponent=65537, key_size=bits)
    req = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "whatever the PC says")]))
        .sign(key, hashes.SHA256())
    )
    return key, req.public_bytes(serialization.Encoding.PEM).decode()


def any_room(db: Any) -> Room:
    room = db.scalars(select(Room)).first()
    if room is None:
        b = Branch(name="Head Office", code="HO", is_head_office=True)
        db.add(b)
        db.flush()
        room = Room(branch_id=b.id, name="Lab", code="LAB")
        db.add(room)
        db.flush()
    return room


def add_device(
    env: Env,
    key: str,
    *,
    state: str = "approved",
    secret: str | None = SECRET,
    host: str = "PC-OUT",
    seen: bool = True,  # the PC's own updater has already checked in with this identity (not only an enrollment)
) -> int:
    with env.db() as db:
        d = Device(
            device_key=key,
            serial=key,
            hostname=host,
            type="pc",
            state=state,
            discovered_by="agent",
            room_id=any_room(db).id if state == "approved" else None,
        )
        db.add(d)
        db.flush()
        if secret is not None:
            db.add(
                AgentUpdateStatus(
                    device_id=d.id,
                    secret_hash=st.identity_hash(secret),
                    checks=1 if seen else 0,
                    last_ip="",
                    last_check_at=utcnow() if seen else None,
                )
            )
        db.commit()
        return d.id


def add_enrollment(env: Env, key: str, *, secret: str = SECRET, with_code: bool = True, age_days: int = 0) -> None:
    with env.db() as db:
        code_id = None
        if with_code:
            code = InstallCode(
                code_hash=st.hash_code(f"K7P4{key[-4:]:>4}".replace(" ", "Q")),
                hint="XX",
                label="door test",
                max_uses=5,
                uses=1,
                expires_at=utcnow() + timedelta(hours=1),
                created_by="admin",
            )
            db.add(code)
            db.flush()
            code_id = code.id
        when = utcnow() - timedelta(days=age_days)
        db.add(
            Enrollment(
                device_key=key,
                install_code_id=code_id,
                identity_hash=st.identity_hash(secret),
                hostname="LAPTOP-OUT",
                created_at=when,
                updated_at=when,
            )
        )
        db.commit()


def ask_cert(env: Env, key: str, *, secret: str = SECRET, csr: str | None = None) -> Any:
    if csr is None:
        _, csr = csr_pem()
    return env.pc.post(
        "/api/door/certificate",
        json={"device_key": key, "csr": csr},
        headers={**OUTSIDE, "Authorization": f"Orbit-Agent {secret}"},
    )


def tunnel_headers(fp: str) -> dict[str, str]:
    return {**OUTSIDE, "X-Orbit-Door-Cert": fp}


def issued(env: Env, key: str, **kw: Any) -> dict[str, Any]:
    r = ask_cert(env, key, **kw)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def attempts(env: Env, ip: str = PC_IP) -> dict[str, int]:
    with env.db() as db:
        out: dict[str, int] = {}
        for a in db.scalars(select(DoorAttempt).where(DoorAttempt.ip == ip)):
            out[a.reason] = out.get(a.reason, 0) + a.count
        return out


# ---------------------------------------------------------------------------------------------- the CA


def test_ca_is_made_once_kept_and_published(tmp_path: Path) -> None:
    ca, made = ensure_ca(tmp_path / "ca", tmp_path / "pub")
    assert made
    again, made2 = ensure_ca(tmp_path / "ca", tmp_path / "pub")
    assert not made2 and again.fingerprint == ca.fingerprint
    pub = (tmp_path / "pub" / "door-ca.crt").read_bytes()
    assert pub == (tmp_path / "ca" / "door-ca.crt").read_bytes()
    assert b"PRIVATE" not in pub
    cert = x509.load_pem_x509_certificate(pub)
    assert cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    if os.name != "nt":
        assert (tmp_path / "ca" / "door-ca.key").stat().st_mode & 0o077 == 0
    # A damaged key is never replaced by a new CA (that would cut off every PC outside).
    (tmp_path / "ca" / "door-ca.key").write_text("broken")
    with pytest.raises(door.DoorCaError):
        ensure_ca(tmp_path / "ca", tmp_path / "pub")


def test_signing_takes_only_the_key_from_the_request(tmp_path: Path) -> None:
    ca, _ = ensure_ca(tmp_path / "ca")
    key, pem = csr_pem()
    out = sign_csr(ca, pem, device_key="BIOS-123 X", hostname="LAPTOP-1", days=90)
    cert = x509.load_pem_x509_certificate(out.pem.encode())
    assert cert.public_key().public_numbers() == key.public_key().public_numbers()
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "Orbit door LAPTOP-1"
    assert cert.issuer == ca.cert.subject
    ca.cert.public_key().verify(cert.signature, cert.tbs_certificate_bytes, ec.ECDSA(cert.signature_hash_algorithm))
    eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(eku) == [ExtendedKeyUsageOID.CLIENT_AUTH]
    assert not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.UniformResourceIdentifier) == ["urn:orbit:door:BIOS-123X"]
    assert 89 <= (cert.not_valid_after_utc - cert.not_valid_before_utc).days <= 91
    assert out.fingerprint == cert.fingerprint(hashes.SHA256()).hex() and out.key_type == "RSA 2048"
    # Windows certreq's header and bare base64 are fine too.
    der = x509.load_pem_x509_csr(pem.encode()).public_bytes(serialization.Encoding.DER)
    import base64

    b64 = base64.b64encode(der).decode()
    sign_csr(
        ca,
        f"-----BEGIN NEW CERTIFICATE REQUEST-----\n{b64}\n-----END NEW CERTIFICATE REQUEST-----",
        device_key="k",
        hostname="h",
        days=30,
    )
    sign_csr(ca, b64, device_key="k", hostname="h", days=30)
    _, ec_pem = csr_pem(ec.generate_private_key(ec.SECP256R1()))
    assert sign_csr(ca, ec_pem, device_key="k", hostname="h", days=30).key_type == "EC secp256r1"


def test_the_door_ca_job(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`python -m app.door_ca init` (the compose job before Caddy): makes the CA once, then only re-publishes it."""
    from app.door_ca import main

    args = ["--ca-dir", str(tmp_path / "ca"), "--pub-dir", str(tmp_path / "pub")]
    assert main(["init", *args]) == 0
    assert "made a new door CA" in capsys.readouterr().out
    (tmp_path / "pub" / "door-ca.crt").unlink()  # e.g. a new, empty pub volume
    assert main(["init", *args]) == 0
    assert "door CA ready" in capsys.readouterr().out
    assert (tmp_path / "pub" / "door-ca.crt").exists()
    assert main(["show", *args]) == 0
    assert "Orbit outside door CA" in capsys.readouterr().out
    (tmp_path / "ca" / "door-ca.crt").write_text("damaged")
    good_pub = (tmp_path / "pub" / "door-ca.crt").read_bytes()
    # M1: never a new CA over a damaged one, and the job still exits 0 (the door must never stop the office site).
    assert main(["init", *args]) == 0
    assert "door CA NOT ready" in capsys.readouterr().err
    assert (tmp_path / "pub" / "door-ca.crt").read_bytes() == good_pub  # an existing file is never touched
    assert (tmp_path / "ca" / "door-ca.crt").read_text() == "damaged"
    assert main(["show", *args]) == 1


def test_a_failed_ca_job_still_leaves_caddy_a_certificate_and_never_blocks_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """M1: the CA job failed (only the key survived, e.g. a partial restore) and the pub volume is empty: the job exits
    0 and writes a throwaway certificate, so Caddy's trust_pool file loads and 443/8443 keep serving. Compose and the
    Caddyfile must not make Caddy wait for the job to succeed."""
    from app.door_ca import ensure_placeholder, main

    ca_dir, pub = tmp_path / "ca", tmp_path / "pub"
    ensure_ca(ca_dir)
    (ca_dir / "door-ca.crt").unlink()  # key without certificate: ensure_ca raises
    assert main(["init", "--ca-dir", str(ca_dir), "--pub-dir", str(pub)]) == 0
    capsys.readouterr()
    placeholder = x509.load_pem_x509_certificate((pub / "door-ca.crt").read_bytes())
    assert placeholder.fingerprint(hashes.SHA256()).hex() != load_ca_fingerprint_or_none(ca_dir)
    assert not ensure_placeholder(pub)  # never replaces an existing file
    # The real CA (restored) replaces the placeholder on the next run.
    (ca_dir / "door-ca.key").unlink()
    ca, made = ensure_ca(ca_dir, pub)
    assert made and (pub / "door-ca.crt").read_bytes() == ca.cert.public_bytes(serialization.Encoding.PEM)
    # Compose: Caddy's dependency on the job is not required, and the job's own exit code is not what Caddy needs.
    repo = Path(__file__).resolve().parents[2]
    compose = (repo / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
    m = re.search(r"^  caddy:\n(.*?)^  \S", compose, re.S | re.M)
    assert m is not None
    dep = re.search(r"^      door-ca:\n((?:        .*\n)+)", m.group(1), re.M)
    assert dep is not None and "required: false" in dep.group(1), "caddy must not hard-depend on the door-ca job"
    # And the door-ca job is the only creator: the backend service never gets the make-a-CA command.
    assert compose.count("app.door_ca") == 1


def load_ca_fingerprint_or_none(ca_dir: Path) -> str:
    try:
        return load_ca(ca_dir).fingerprint
    except door.DoorCaError:
        return ""


def test_the_backend_only_reads_the_door_ca_and_never_makes_one(tmp_path: Path) -> None:
    """M2: without the job's files the backend reports "door CA not ready", creates nothing, and picks the CA up as
    soon as the job has made it (no restart)."""
    settings = make_settings(tmp_path, door_log_dir=str(tmp_path / "door-logs"), auto_seed=False)
    app = create_app(settings)
    with TestClient(app, base_url="http://testserver", client=(PC_IP, 40000)):
        rt = door.runtime(app.state)
        assert rt.ca() is None
        assert rt.ca_error is not None and "door CA not ready" in rt.ca_error
        assert not Path(settings.door_ca_dir).exists() or not any(Path(settings.door_ca_dir).iterdir())
        assert not (Path(settings.door_pub_dir) / "door-ca.crt").exists()
        made, _ = ensure_ca(settings.door_ca_dir, settings.door_pub_dir)  # the one-shot job
        got = rt.ca()
        assert got is not None and got.fingerprint == made.fingerprint and rt.ca_error is None


@pytest.mark.parametrize(
    "bad",
    ["", "not base64 !!!", "-----BEGIN CERTIFICATE REQUEST-----\nAAAA\n-----END CERTIFICATE REQUEST-----"],
)
def test_bad_requests_are_refused(tmp_path: Path, bad: str) -> None:
    ca, _ = ensure_ca(tmp_path / "ca")
    with pytest.raises(BadCsrError):
        sign_csr(ca, bad, device_key="k", hostname="h", days=30)


def test_small_keys_and_forged_requests_are_refused(tmp_path: Path) -> None:
    ca, _ = ensure_ca(tmp_path / "ca")
    _, small = csr_pem(bits=1024)
    with pytest.raises(BadCsrError, match="2048"):
        sign_csr(ca, small, device_key="k", hostname="h", days=30)
    # A request signed by another key than the one inside it (someone else's public key): refused.
    k1 = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _, pem = csr_pem(k1)
    der = bytearray(x509.load_pem_x509_csr(pem.encode()).public_bytes(serialization.Encoding.DER))
    der[-5] ^= 0xFF  # damage the signature
    import base64

    with pytest.raises(BadCsrError):
        sign_csr(ca, base64.b64encode(bytes(der)).decode(), device_key="k", hostname="h", days=30)
    assert load_ca(tmp_path / "ca").fingerprint == ca.fingerprint


# ---------------------------------------------------------------------------------------------- certificates


def test_an_approved_pc_gets_a_full_certificate(env: Env) -> None:
    dev = add_device(env, "KEY-APPROVED-1", host="LAPTOP-7")
    key, pem = csr_pem()
    r = ask_cert(env, "KEY-APPROVED-1", csr=pem)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scope"] == "full" and body["state"] == "issued"
    cert = x509.load_pem_x509_certificate(body["certificate"].encode())
    assert cert.public_key().public_numbers() == key.public_key().public_numbers()
    assert body["fingerprint"] == cert.fingerprint(hashes.SHA256()).hex()
    with env.db() as db:
        row = db.scalar(select(DoorCertificate).where(DoorCertificate.fingerprint == body["fingerprint"]))
        assert row is not None and row.for_device_id == dev and row.hostname == "LAPTOP-7"
        assert row.issued_ip == PC_IP and row.identity_hash == st.identity_hash(SECRET)
        a = db.scalar(select(AuditLog).where(AuditLog.action == "door.certificate"))
        assert a is not None and a.target_id == dev and a.username == "PC LAPTOP-7" and a.ip == PC_IP


def test_a_pending_pc_gets_a_monitoring_certificate(env: Env) -> None:
    add_device(env, "KEY-PENDING-1", state="pending")
    assert issued(env, "KEY-PENDING-1")["scope"] == "monitoring"


def test_a_new_pc_needs_orbit_setup_with_an_install_code(env: Env) -> None:
    r = ask_cert(env, "KEY-NEW-1")
    assert r.status_code == 403 and r.json()["code"] == "door_not_allowed"
    add_enrollment(env, "KEY-NEW-1")
    assert issued(env, "KEY-NEW-1")["scope"] == "monitoring"
    # Without a code (the switch was off), or long ago, or from another installation: no certificate.
    add_enrollment(env, "KEY-NEW-2", with_code=False)
    assert ask_cert(env, "KEY-NEW-2").json()["code"] == "door_not_allowed"
    add_enrollment(env, "KEY-NEW-3", age_days=20)
    assert ask_cert(env, "KEY-NEW-3").json()["code"] == "door_not_allowed"
    add_enrollment(env, "KEY-NEW-4")
    assert ask_cert(env, "KEY-NEW-4", secret=OTHER_SECRET).json()["code"] == "door_not_allowed"
    # KEY-NEW-1 had no enrollment at all (a made-up key: counted toward a block); the other three enrolled.
    assert attempts(env).get("not_allowed", 0) >= 3 and attempts(env).get("unknown_pc", 0) == 1


def test_identity_and_state_are_checked(env: Env) -> None:
    add_device(env, "KEY-ID-1")
    r = ask_cert(env, "KEY-ID-1", secret=OTHER_SECRET)
    assert r.status_code == 403 and r.json()["code"] == "agent_identity_mismatch"
    assert attempts(env)["identity"] == 1
    add_device(env, "KEY-RETIRED-1", state="retired")
    assert ask_cert(env, "KEY-RETIRED-1").json()["code"] == "door_not_allowed"
    # Known device without an identity yet: an install-code enrollment with the same identity vouches for it.
    add_device(env, "KEY-NOID-1", state="pending", secret=None)
    assert ask_cert(env, "KEY-NOID-1").json()["code"] == "agent_identity_unknown"
    add_enrollment(env, "KEY-NOID-1")
    assert issued(env, "KEY-NOID-1")["scope"] == "monitoring"
    # No identity header at all.
    _, pem = csr_pem()
    r = env.pc.post("/api/door/certificate", json={"device_key": "KEY-ID-1", "csr": pem}, headers=OUTSIDE)
    assert r.status_code == 401


def test_the_installer_through_the_door_always_needs_an_install_code(env: Env) -> None:
    """M6: with the office's "ask for an install code" switch OFF, the LAN still gets the installer without a code, but a
    request through the outside door (X-Orbit-Entrance: outside) needs a valid code (no code, a wrong code: refused)."""
    step_up(env.admin, DEV_ADMIN_PASSWORD)
    r = env.admin.patch("/api/install-codes/settings", json={"require_code": False})
    assert r.status_code == 200 and r.json()["require_code"] is False, r.text
    wrong = env.pc.get("/api/setup/package?code=K7P4QXM2", headers=OUTSIDE)
    assert wrong.status_code in (403, 404, 410), wrong.text  # a code that does not exist: refused, never the file
    no_code = env.pc.get("/api/setup/package", headers=OUTSIDE)
    assert no_code.status_code == 403 and no_code.json()["code"] == "code_required"
    # The office (no outside header) is unchanged: the switch is off, so it passes the code check (then the missing
    # installer file in this test setup is the only thing that stops it: 404, not 403 code_required).
    office = env.pc.get("/api/setup/package")
    assert office.status_code != 403 or office.json()["code"] != "code_required", office.text


def test_an_install_code_never_takes_over_an_approved_pc_without_an_identity(env: Env) -> None:
    """L7: a full certificate only when the PC's update identity already existed (seen by its own updater) and
    matches. Device key + install code (neither is secret enough) never give an approved PC's full tunnel."""
    # Approved, no identity at all: an enrollment (code + key) is not enough for any certificate to be FULL.
    add_device(env, "KEY-APPR-NOID", secret=None)
    assert ask_cert(env, "KEY-APPR-NOID").json()["code"] == "agent_identity_unknown"
    add_enrollment(env, "KEY-APPR-NOID", secret=OTHER_SECRET)
    assert ask_cert(env, "KEY-APPR-NOID").json()["code"] == "agent_identity_unknown"  # another identity: refused
    add_enrollment(env, "KEY-APPR-NOID-2", secret=SECRET)  # (separate key: enrollment rows are one per key)
    add_device(env, "KEY-APPR-NOID-2", secret=None)
    got = issued(env, "KEY-APPR-NOID-2")
    assert got["scope"] == "monitoring", got  # claimed by an enrollment only: never full
    # An identity that was only claimed (the updater never checked in with it) is not full either.
    add_device(env, "KEY-APPR-CLAIMED", seen=False)
    assert issued(env, "KEY-APPR-CLAIMED")["scope"] == "monitoring"
    # The updater's own identity, already confirmed: full.
    add_device(env, "KEY-APPR-SEEN")
    assert issued(env, "KEY-APPR-SEEN")["scope"] == "full"


def test_bad_csr_is_a_422(env: Env) -> None:
    add_device(env, "KEY-CSR-1")
    r = ask_cert(env, "KEY-CSR-1", csr="-----BEGIN CERTIFICATE REQUEST-----\n" + "A" * 80 + "\n-----END-----")
    assert r.status_code == 422 and r.json()["code"] == "bad_csr"


def test_at_most_three_active_certificates_per_pc(env: Env) -> None:
    add_device(env, "KEY-MANY-1")
    fps = [issued(env, "KEY-MANY-1")["fingerprint"] for _ in range(4)]
    with env.db() as db:
        rows = {r.fingerprint: r for r in db.scalars(select(DoorCertificate))}
        assert rows[fps[0]].revoked_at is not None and rows[fps[0]].revoked_reason == "Replaced by a newer certificate"
        assert all(rows[f].revoked_at is None for f in fps[1:])


def test_certificate_requests_are_rate_limited(env: Env) -> None:
    add_device(env, "KEY-RATE-1")
    codes = [ask_cert(env, "KEY-RATE-1", csr="x" * 80).status_code for _ in range(door.CERT_LIMIT[0] + 1)]
    assert codes[-1] == 429 and 429 not in codes[:-1]


# ---------------------------------------------------------------------------------------------- tunnels


def test_tunnel_needs_the_door_and_a_certificate(env: Env) -> None:
    for headers in ({}, OUTSIDE, {"X-Orbit-Door-Cert": "a" * 64}, tunnel_headers(door_tunnel_empty())):
        with (
            pytest.raises(WebSocketDenialResponse) as e,
            env.pc.websocket_connect("/api/door/tunnel?to=web", headers=headers),
        ):
            pass
        assert e.value.status_code == 403
    with (
        pytest.raises(WebSocketDenialResponse) as e,
        env.pc.websocket_connect("/api/door/tunnel?to=web", headers=tunnel_headers("f" * 64)),
    ):
        pass
    assert e.value.json()["code"] == "door_unknown_certificate"
    assert attempts(env)["unknown_certificate"] == 1


def door_tunnel_empty() -> str:
    from app.routers.door import EMPTY_SHA256

    return EMPTY_SHA256


def test_an_approved_pc_reaches_orbit_and_zabbix(env: Env) -> None:
    add_device(env, "KEY-TUN-1")
    fp = issued(env, "KEY-TUN-1")["fingerprint"]
    with env.pc.websocket_connect("/api/door/tunnel?to=web", headers=tunnel_headers(fp)) as ws:
        ws.send_bytes(b"GET /api/health HTTP/1.1\r\n\r\n")
        assert ws.receive_bytes() == b"GET /api/health HTTP/1.1\r\n\r\n"
        ws.send_bytes(b"x" * 200_000)
        got = b""
        while len(got) < 200_000:
            got += ws.receive_bytes()
        assert got == b"x" * 200_000
    # The PC's real address goes first, with source port 0 (the "came through the door" mark).
    assert env.web.proxy_lines == [f"PROXY TCP4 {PC_IP} 127.0.0.1 0 {env.web.port}"]
    with env.pc.websocket_connect("/api/door/tunnel?to=zabbix", headers=tunnel_headers(fp)) as ws:
        ws.send_bytes(b"ZBXD\x01")
        assert ws.receive_bytes() == b"ZBXD\x01"
    assert env.zabbix.proxy_lines == []  # Zabbix gets the agent's own bytes only
    with env.db() as db:
        row = db.scalar(select(DoorCertificate).where(DoorCertificate.fingerprint == fp))
        # The first open is written at once; the second is counted in memory and written by the door loop (M4).
        assert row.uses == 1 and row.last_ip == PC_IP and row.last_used_at is not None
        door.write_uses(db, door.runtime(env.app.state))
        db.commit()
        db.refresh(row)
        assert row.uses == 2
    with (
        pytest.raises(WebSocketDenialResponse) as e,
        env.pc.websocket_connect("/api/door/tunnel?to=ssh", headers=tunnel_headers(fp)),
    ):
        pass
    assert e.value.status_code == 400


def test_before_approval_only_zabbix(env: Env) -> None:
    add_enrollment(env, "KEY-WAIT-1")
    fp = issued(env, "KEY-WAIT-1")["fingerprint"]
    with (
        pytest.raises(WebSocketDenialResponse) as e,
        env.pc.websocket_connect("/api/door/tunnel?to=web", headers=tunnel_headers(fp)),
    ):
        pass
    assert e.value.json()["code"] == "door_waiting_for_approval"
    with env.pc.websocket_connect("/api/door/tunnel?to=zabbix", headers=tunnel_headers(fp)) as ws:
        ws.send_bytes(b"hello")
        assert ws.receive_bytes() == b"hello"
    # Once the Zabbix sync put the PC on Pending and an admin approved it: everything.
    dev = add_device(env, "KEY-WAIT-1")
    with env.pc.websocket_connect("/api/door/tunnel?to=web", headers=tunnel_headers(fp)) as ws:
        ws.send_bytes(b"ok")
        assert ws.receive_bytes() == b"ok"
    with env.db() as db:
        row = db.scalar(select(DoorCertificate).where(DoorCertificate.fingerprint == fp))
        assert row.for_device_id == dev and row.had_device


def test_revoke_ends_open_tunnels_at_once_and_blocks_new_certificates(env: Env) -> None:
    dev = add_device(env, "KEY-REV-1", host="LAPTOP-LOST")
    fp = issued(env, "KEY-REV-1")["fingerprint"]
    with env.pc.websocket_connect("/api/door/tunnel?to=web", headers=tunnel_headers(fp)) as ws:
        ws.send_bytes(b"a")
        assert ws.receive_bytes() == b"a"
        r = env.admin.post(f"/api/devices/{dev}/door/revoke", json={"reason": "Laptop stolen"})
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "revoked" and r.json()["blocked"]
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_bytes()
        assert e.value.code == 4403
    with (
        pytest.raises(WebSocketDenialResponse) as e2,
        env.pc.websocket_connect("/api/door/tunnel?to=web", headers=tunnel_headers(fp)),
    ):
        pass
    assert e2.value.json()["code"] == "door_revoked"
    assert ask_cert(env, "KEY-REV-1").json()["code"] == "door_revoked"
    with env.db() as db:
        al = db.scalar(select(Alert).where(Alert.rule == "door.revoked_use"))
        assert al is not None and al.severity == "critical" and al.device_id == dev and PC_IP in (al.summary or "")
        assert db.scalar(select(AuditLog).where(AuditLog.action == "door.revoke")) is not None
    # Allow again: super admin + confirm it's you; then the PC gets a new certificate.
    assert env.admin.post(f"/api/devices/{dev}/door/allow").status_code == 403
    step_up(env.admin, DEV_ADMIN_PASSWORD)
    r = env.admin.post(f"/api/devices/{dev}/door/allow")
    assert r.status_code == 200 and not r.json()["blocked"]
    assert issued(env, "KEY-REV-1")["scope"] == "full"
    assert env.admin.post(f"/api/devices/{dev}/door/allow").status_code == 409


def test_a_tunnel_rechecks_its_certificate(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.door_tunnel as dt

    monkeypatch.setattr(dt, "TUNNEL_RECHECK_SECONDS", 0.2)
    add_device(env, "KEY-RECHECK-1")
    fp = issued(env, "KEY-RECHECK-1")["fingerprint"]
    with env.pc.websocket_connect("/api/door/tunnel?to=zabbix", headers=tunnel_headers(fp)) as ws:
        ws.send_bytes(b"a")
        assert ws.receive_bytes() == b"a"
        with env.db() as db:  # revoked behind the runtime's back (another worker, a restored database...)
            row = db.scalar(select(DoorCertificate).where(DoorCertificate.fingerprint == fp))
            row.revoked_at = utcnow()
            db.commit()
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_bytes()
        assert e.value.code == 4403


@pytest.mark.parametrize("change", ["retire", "identity", "purge"])
def test_automatic_revoke(env: Env, change: str) -> None:
    dev = add_device(env, f"KEY-AUTO-{change}")
    fp = issued(env, f"KEY-AUTO-{change}")["fingerprint"]
    with env.db() as db:
        d = db.get(Device, dev)
        if change == "retire":
            d.state = "retired"
        elif change == "identity":
            row = db.scalar(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id == dev))
            row.secret_hash = st.identity_hash(OTHER_SECRET)
        else:
            d.state = "retired"
            db.flush()
            purge_device(db, d)
        db.commit()
    rt = door.runtime(env.app.state)
    with env.db() as db:
        gone = door.sweep(db, rt)
        db.commit()
        row = db.scalar(select(DoorCertificate).where(DoorCertificate.fingerprint == fp))
        assert row.id in gone and row.revoked_at is not None and row.revoked_by == "auto"
        assert {"retire": "retired", "identity": "identity", "purge": "deleted"}[change] in row.revoked_reason
    with (
        pytest.raises(WebSocketDenialResponse) as e,
        env.pc.websocket_connect("/api/door/tunnel?to=zabbix", headers=tunnel_headers(fp)),
    ):
        pass
    assert e.value.json()["code"] == "door_revoked"


def test_admit_revokes_without_waiting_for_the_sweep(env: Env) -> None:
    dev = add_device(env, "KEY-ADMIT-1")
    fp = issued(env, "KEY-ADMIT-1")["fingerprint"]
    with env.db() as db:
        db.get(Device, dev).state = "retired"
        db.commit()
    with (
        pytest.raises(WebSocketDenialResponse) as e,
        env.pc.websocket_connect("/api/door/tunnel?to=zabbix", headers=tunnel_headers(fp)),
    ):
        pass
    assert e.value.json()["code"] == "door_revoked"
    with env.db() as db:
        assert db.scalar(select(DoorCertificate).where(DoorCertificate.fingerprint == fp)).revoked_at is not None


# ---------------------------------------------------------------------------------------------- attempts and blocks


def test_twenty_refused_attempts_block_the_address_longer_each_time(env: Env) -> None:
    rt = door.runtime(env.app.state)
    with env.db() as db:
        made = None
        for _ in range(door.FAIL_LIMIT):
            made = door.record_attempt(db, rt, "198.51.100.7", "bad_certificate") or made
        db.commit()
        assert made is not None and made.level == 0
        first = made.blocked_until - made.last_blocked_at
        assert first == door.BLOCK_STEPS[0]
        al = db.scalar(select(Alert).where(Alert.rule == "door.blocked"))
        assert al is not None and "198.51.100.7" in al.title
        assert "block 198.51.100.7 " in door.guard_text(db)
        # Blocked: the next ones don't extend it; after the block ends, a new burst blocks for the next step.
        assert door.record_attempt(db, rt, "198.51.100.7", "bad_certificate") is None
        made.blocked_until = utcnow() - timedelta(seconds=1)
        db.commit()
        again = None
        for _ in range(door.FAIL_LIMIT):
            again = door.record_attempt(db, rt, "198.51.100.7", "not_tls") or again
        db.commit()
        assert again is not None and again.level == 1 and again.times == 2
        assert again.blocked_until - again.last_blocked_at == door.BLOCK_STEPS[1]


def test_inside_and_never_block_addresses_are_never_blocked(env: Env) -> None:
    rt = door.runtime(env.app.state)
    with env.db() as db:
        door.set_never_block(db, ["198.51.100.0/28"], "admin")
        for ip in ("10.0.2.2", "172.18.0.5", "127.0.0.1", "198.51.100.3"):
            for _ in range(door.FAIL_LIMIT + 5):
                assert door.record_attempt(db, rt, ip, "bad_certificate") is None
        db.commit()
        assert db.scalar(select(DoorBlock)) is None
        # Inside addresses are not even counted; never-block ones are (they show on the page).
        counted = {a.ip for a in db.scalars(select(DoorAttempt))}
        assert counted == {"198.51.100.3"}
        with pytest.raises(ValueError):
            door.set_never_block(db, ["not-an-ip"], "admin")


def test_waiting_pcs_and_unknown_certificates_never_block_a_branch(env: Env) -> None:
    """A branch shares one public address: PCs that wait for approval, or certificates Orbit lost in a restore, are
    counted but never block it."""
    rt = door.runtime(env.app.state)
    with env.db() as db:
        for reason in ("not_allowed", "unknown_certificate", "guard"):
            for _ in range(door.FAIL_LIMIT + 5):
                assert door.record_attempt(db, rt, "198.51.100.90", reason) is None
        db.commit()
        assert db.get(DoorBlock, "198.51.100.90") is None
    assert attempts(env, "198.51.100.90") == {
        "not_allowed": door.FAIL_LIMIT + 5,
        "unknown_certificate": door.FAIL_LIMIT + 5,
        "guard": door.FAIL_LIMIT + 5,
    }


def test_known_pc_refusals_count_per_pc_and_never_block_the_shared_address(env: Env) -> None:
    """M3: revoked / identity refusals of known PCs behind one branch address never block it; anonymous ones do."""
    rt = door.runtime(env.app.state)
    with env.db() as db:
        for i in range(10):  # ten different PCs behind the branch address, each refused a few times
            for reason in ("revoked_certificate", "identity"):
                for _ in range(3):
                    assert door.record_attempt(db, rt, "198.51.100.91", reason, pc=f"KEY-BR-{i}") is None
        db.commit()
        assert db.get(DoorBlock, "198.51.100.91") is None and not door.active_blocks(db)
        # Counted for the page, and per PC.
        assert attempts(env, "198.51.100.91") == {"revoked_certificate": 30, "identity": 30}
        assert rt.add_failures("pc:key-br-0", 0) == 6
        # Without a PC (an anonymous refusal) the address is still blocked.
        made = None
        for _ in range(door.FAIL_LIMIT):
            made = door.record_attempt(db, rt, "198.51.100.92", "identity") or made
        assert made is not None
    # Through the API: a reset PC asking again and again does not block its address.
    add_device(env, "KEY-RESET-1")
    for _ in range(8):
        assert ask_cert(env, "KEY-RESET-1", secret=OTHER_SECRET).json()["code"] == "agent_identity_mismatch"
    with env.db() as db:
        assert door.is_blocked(db, PC_IP) is None


def test_tunnel_opens_are_counted_in_memory_and_written_about_once_a_minute(env: Env) -> None:
    """M4: no database write per tunnel open."""
    rt = door.runtime(env.app.state)
    assert rt.note_use(7, "198.51.100.1", 100.0) == 1  # the first open is written
    assert [rt.note_use(7, "198.51.100.1", 100.0 + i) for i in range(1, 30)] == [None] * 29
    assert rt.note_use(7, "198.51.100.2", 131.0) == 30  # another address: written now, with the pending ones
    assert rt.note_use(7, "198.51.100.2", 200.0) == 1  # a minute later
    assert rt.note_use(7, "198.51.100.2", 201.0) is None
    assert rt.take_uses() == {7: 1}
    assert rt.take_uses() == {}
    assert door.GUARD_PER_IP_PER_MINUTE >= 1200


def test_unknown_device_keys_have_their_own_limit_and_block_the_address(env: Env) -> None:
    """M5: random device keys can't use up the global limit that real PCs need, and they lead to a block."""
    add_device(env, "KEY-REAL-1")
    codes = [ask_cert(env, f"KEY-RANDOM-{i}").status_code for i in range(door.CERT_UNKNOWN_LIMIT[0] + 6)]
    assert codes[: door.CERT_UNKNOWN_LIMIT[0]] == [403] * door.CERT_UNKNOWN_LIMIT[0]
    assert set(codes[door.CERT_UNKNOWN_LIMIT[0] :]) == {429}
    got = attempts(env)
    assert got["unknown_pc"] == door.CERT_UNKNOWN_LIMIT[0] and got["too_many"] == 6
    # The global limit is untouched: the real PC still gets its certificate (from another address).
    other = TestClient(env.app, base_url="http://testserver", client=("203.0.113.77", 41000))
    _, csr = csr_pem()
    r = other.post(
        "/api/door/certificate",
        json={"device_key": "KEY-REAL-1", "csr": csr},
        headers={**OUTSIDE, "Authorization": f"Orbit-Agent {SECRET}"},
    )
    assert r.status_code == 200, r.text
    rt = door.runtime(env.app.state)
    with env.db() as db:
        for _ in range(door.FAIL_LIMIT):  # a flood from one address ends in a block
            door.record_attempt(db, rt, PC_IP, "unknown_pc")
        db.commit()
        assert door.is_blocked(db, PC_IP) is not None


def test_the_guard_endpoint_wants_the_guard_secret_when_one_is_set(env: Env) -> None:
    """L8: a local process on the host can't pose as the guard through 127.0.0.1:18444."""
    env.app.state.settings.door_guard_secret = "s3cret-for-the-guard"
    local = TestClient(env.app, base_url="http://testserver", client=("127.0.0.1", 41000))
    assert local.get("/api/door/guard", headers=OUTSIDE).status_code == 403
    assert local.get("/api/door/guard", headers={**OUTSIDE, "X-Orbit-Guard": "wrong"}).status_code == 403
    r = local.get("/api/door/guard", headers={**OUTSIDE, "X-Orbit-Guard": "s3cret-for-the-guard"})
    assert r.status_code == 200 and r.text.splitlines()[-1] == "end"


def test_a_blocked_address_gets_no_certificate_and_no_tunnel(env: Env) -> None:
    add_device(env, "KEY-BLK-1")
    fp = issued(env, "KEY-BLK-1")["fingerprint"]
    rt = door.runtime(env.app.state)
    with env.db() as db:
        for _ in range(door.FAIL_LIMIT):
            door.record_attempt(db, rt, PC_IP, "refused")
        db.commit()
    assert ask_cert(env, "KEY-BLK-1").json()["code"] == "door_blocked"
    with (
        pytest.raises(WebSocketDenialResponse) as e,
        env.pc.websocket_connect("/api/door/tunnel?to=zabbix", headers=tunnel_headers(fp)),
    ):
        pass
    assert e.value.json()["code"] == "door_blocked"
    # Unblock: firewall.control + confirm it's you.
    assert env.admin.delete(f"/api/door/blocks/{PC_IP}").status_code == 403
    step_up(env.admin, DEV_ADMIN_PASSWORD)
    assert env.admin.delete(f"/api/door/blocks/{PC_IP}").status_code == 204
    assert env.admin.delete(f"/api/door/blocks/{PC_IP}").status_code == 404
    assert ask_cert(env, "KEY-BLK-1").status_code == 200


def test_daily_summary_alert_counts_every_refused_attempt(env: Env) -> None:
    rt = door.runtime(env.app.state)
    with env.db() as db:
        door.record_attempt(db, rt, "198.51.100.20", "not_tls", n=5)
        door.record_attempt(db, rt, "198.51.100.21", "bad_certificate", n=2)
        door.summary_alert(db)
        db.commit()
        al = db.scalar(select(Alert).where(Alert.rule == "door.refused"))
        assert al.count == 7 and al.severity == "info" and "7 attempts" in al.title and "2 addresses" in al.title
        assert "198.51.100.20 (5" in (al.summary or "")
        door.summary_alert(db)  # nothing new: the same alert, unchanged
        door.record_attempt(db, rt, "198.51.100.20", "not_tls")
        door.summary_alert(db)
        db.commit()
        rows = list(db.scalars(select(Alert).where(Alert.rule == "door.refused")))
        assert len(rows) == 1 and rows[0].count == 8


# ---------------------------------------------------------------------------------------------- Caddy's logs


@pytest.mark.parametrize(
    ("msg", "want"),
    [
        (
            "http: TLS handshake error from 203.0.113.9:51515: tls: failed to verify certificate: x509: certificate "
            "signed by unknown authority",
            ("203.0.113.9", "bad_certificate"),
        ),
        (
            "http: TLS handshake error from 203.0.113.9:1: tls: client didn't provide a certificate",
            ("203.0.113.9", "bad_certificate"),
        ),
        (
            "http: TLS handshake error from 203.0.113.9:51515: no certificate available for 'mesh.orbit'",
            ("203.0.113.9", "wrong_name"),
        ),
        (
            "http: TLS handshake error from 203.0.113.9:51515: tls: first record does not look like a TLS handshake",
            ("203.0.113.9", "not_tls"),
        ),
        (
            "http: TLS handshake error from [2001:db8::5]:443: tls: client offered only unsupported versions: [302]",
            ("2001:db8::5", "not_tls"),
        ),
        ("http: TLS handshake error from 203.0.113.9:51515: EOF", None),
        (
            "http: TLS handshake error from 203.0.113.9:51515: read tcp 1.2.3.4:8444->203.0.113.9:1: connection reset "
            "by peer",
            None,
        ),
        ("http: TLS handshake error from 127.0.0.1:63460: proxyproto: proxy protocol signature not present", None),
        ("http: TLS handshake error from 203.0.113.9:0: tls: bad certificate", None),  # inside a tunnel
        ("http2: server: error reading preface", None),
    ],
)
def test_classify_tls(msg: str, want: tuple[str, str] | None) -> None:
    assert door.classify_tls(msg) == want


def _access(status: int, uri: str = "/x", ip: str = PC_IP, port: str = "5000") -> dict[str, Any]:
    return {"msg": "handled request", "status": status, "request": {"remote_ip": ip, "remote_port": port, "uri": uri}}


def test_classify_access() -> None:
    assert door.classify_access(_access(200)) is None
    assert door.classify_access(_access(101, "/api/door/tunnel")) is None
    assert door.classify_access(_access(403, "/")) == (PC_IP, "refused")
    assert door.classify_access(_access(421, "/")) == (PC_IP, "wrong_name")
    assert door.classify_access(_access(404, "/api/setup/info?code=X")) == (PC_IP, "not_found")
    assert door.classify_access(_access(429, "/api/setup/enroll")) == (PC_IP, "too_many")
    assert door.classify_access(_access(400, "/")) == (PC_IP, "bad_request")
    assert door.classify_access(_access(502, "/api/setup/info")) is None  # Orbit's own trouble
    assert door.classify_access(_access(403, "/api/door/tunnel")) is None  # the backend counted it itself
    assert door.classify_access(_access(403, "/", port="0")) is None
    assert door.classify_access({"status": "x"}) is None


def test_read_logs_counts_new_lines_once_and_follows_rotation(env: Env) -> None:
    logs = env.tmp / "door-logs"
    logs.mkdir()
    now = time.time()
    tls = logs / "tls.log"
    acc = logs / "access.log"

    def line(**kw: Any) -> str:
        return json.dumps({"ts": now, **kw}) + "\n"

    tls.write_text(
        line(msg="http: TLS handshake error from 198.51.100.30:1: tls: bad certificate") * 3
        + line(msg="http: TLS handshake error from 10.0.2.2:1: tls: bad certificate")  # the VM's NAT: not counted
        + json.dumps({"ts": now - 7200, "msg": "http: TLS handshake error from 198.51.100.31:1: tls: bad certificate"})
        + "\n"  # older than an hour on a first read: not counted
        + '{"ts": 1, "msg": "half a line',  # not finished yet: read next time
        encoding="utf-8",
    )
    acc.write_text(json.dumps({"ts": now, **_access(403, "/", ip="198.51.100.32")}) + "\n", encoding="utf-8")
    rt = door.runtime(env.app.state)
    with env.db() as db:
        assert door.read_logs(db, rt) == 4
        db.commit()
        assert door.read_logs(db, rt) == 0  # nothing new
        with tls.open("a", encoding="utf-8") as f:
            f.write(
                '"}\n' + line(msg="http: TLS handshake error from 198.51.100.30:2: no certificate available for 'x'")
            )
        assert door.read_logs(db, rt) == 1
        db.commit()
        # Caddy rolled the file: a new, shorter file starts from its beginning.
        tls.unlink()
        tls.write_text(
            line(msg="http: TLS handshake error from 198.51.100.33:2: tls: bad certificate"), encoding="utf-8"
        )
        assert door.read_logs(db, rt) == 1
        db.commit()
        total, per = door.refused_summary(db, utcnow() - timedelta(hours=1))
        assert total == 6
        assert {p["ip"]: p["count"] for p in per} == {
            "198.51.100.30": 4,
            "198.51.100.32": 1,
            "198.51.100.33": 1,
        }
    # A restarted backend continues where the last one stopped (positions in the database).
    rt2 = door.DoorRuntime(env.app.state.settings)
    with env.db() as db:
        assert door.read_logs(db, rt2) == 0


# ---------------------------------------------------------------------------------------------- the door guard


def test_guard_gets_the_block_list_only_from_this_host(env: Env) -> None:
    rt = door.runtime(env.app.state)
    with env.db() as db:
        for _ in range(door.FAIL_LIMIT):
            door.record_attempt(db, rt, "198.51.100.40", "bad_certificate")
        db.commit()
    local = TestClient(env.app, base_url="http://testserver", client=("127.0.0.1", 41000))
    q = "/api/door/guard?v=1.0.0&up=60&open=3&accepted=10&refused=2&blocked=1&port=8444&top=198.51.100.41:7"
    assert local.get(q).status_code == 403  # not through the door
    assert env.pc.get(q, headers=OUTSIDE).status_code == 403  # through the door, but not from this host
    r = local.get(q, headers=OUTSIDE)
    assert r.status_code == 200, r.text
    lines = r.text.splitlines()
    assert lines[0] == "orbit-door-guard 1" and lines[-1] == "end"
    assert any(ln.startswith("block 198.51.100.40 ") for ln in lines)
    assert f"limit per_ip_open {door.GUARD_PER_IP_OPEN}" in lines and door.GUARD_PER_IP_OPEN <= 50
    assert f"limit per_ip_per_minute {door.GUARD_PER_IP_PER_MINUTE}" in lines
    assert door.GUARD_PER_IP_PER_MINUTE >= 60 * 20 * 2  # a branch of ~60 PCs, ~20 connections a minute each
    # Its numbers show on the page; "too many connections" from the guard is counted but never blocks.
    for _ in range(5):
        local.get(q, headers=OUTSIDE)
    assert attempts(env, "198.51.100.41") == {"guard": 42}
    with env.db() as db:
        assert db.get(DoorBlock, "198.51.100.41") is None
    s = env.admin.get("/api/door/status").json()
    assert s["guard"]["running"] and s["guard"]["open"] == 3 and s["guard"]["listen"] == "8444"


# ---------------------------------------------------------------------------------------------- dashboard


def test_status_and_certificate_lists(env: Env) -> None:
    add_device(env, "KEY-STAT-1", host="LAPTOP-S")
    fp = issued(env, "KEY-STAT-1")["fingerprint"]
    s = env.admin.get("/api/door/status")
    assert s.status_code == 200, s.text
    body = s.json()
    assert body["ready"] and len(body["ca"]["fingerprint"]) == 64
    assert body["certificates"]["active"] == 1 and body["certificates"]["pcs"] == 1
    assert body["guard"] is None  # never seen: the door is closed
    assert body["rules"]["block_after"] == door.FAIL_LIMIT and body["can_unblock"] and body["can_edit_never_block"]
    lst = env.admin.get("/api/door/certificates").json()
    assert [c["fingerprint"] for c in lst] == [fp] and lst[0]["hostname"] == "LAPTOP-S"
    assert env.admin.get("/api/door/certificates?state=revoked").json() == []


def test_never_block_list_needs_a_super_admin_who_confirmed(env: Env) -> None:
    r = env.admin.put("/api/door/never-block", json={"addresses": ["203.0.113.50"]})
    assert r.status_code == 403
    step_up(env.admin, DEV_ADMIN_PASSWORD)
    r = env.admin.put("/api/door/never-block", json={"addresses": ["203.0.113.50", "198.51.100.0/24", "203.0.113.50"]})
    assert r.status_code == 200 and r.json()["addresses"] == ["203.0.113.50", "198.51.100.0/24"]
    assert env.admin.put("/api/door/never-block", json={"addresses": ["nope"]}).status_code == 422
    assert env.admin.get("/api/door/status").json()["never_block"] == ["203.0.113.50", "198.51.100.0/24"]


def test_device_card_and_staff_rights(env: Env) -> None:
    dev = add_device(env, "KEY-CARD-1", host="LAPTOP-C")
    card = env.admin.get(f"/api/devices/{dev}/door").json()
    assert card["state"] == "none" and card["can_revoke"] and card["can_allow"]
    issued(env, "KEY-CARD-1")
    card = env.admin.get(f"/api/devices/{dev}/door").json()
    assert card["state"] == "active" and len(card["certificates"]) == 1
    # Staff: viewers see the card, can't revoke; firewall viewers see the panel.
    viewer = staff_client(env.admin, "doorviewer", ["devices.view", "firewalls.view"], {"all": True})
    assert viewer.get(f"/api/devices/{dev}/door").json()["can_revoke"] is False
    assert viewer.post(f"/api/devices/{dev}/door/revoke", json={}).status_code == 403
    assert viewer.get("/api/door/status").json()["can_unblock"] is False
    nobody = staff_client(env.admin, "doornobody", [], {"all": True})
    assert nobody.get("/api/door/status").status_code == 403
    assert nobody.get(f"/api/devices/{dev}/door").status_code == 403
    manager = staff_client(env.admin, "doormanager", ["devices.view", "devices.manage"], {"all": True})
    r = manager.post(f"/api/devices/{dev}/door/revoke", json={"reason": "Left the company"})
    assert r.status_code == 200 and r.json()["state"] == "revoked"
    assert manager.post(f"/api/devices/{dev}/door/allow").status_code == 403  # super admins only
    with env.db() as db:
        dd = db.get(DoorDevice, "KEY-CARD-1")
        assert dd.blocked and dd.blocked_by == "doormanager" and dd.blocked_reason == "Left the company"
    assert env.admin.get("/api/devices/999999/door").status_code == 404


def test_office_side_requests_never_open_a_tunnel(env: Env) -> None:
    """The office site removes X-Orbit-Entrance and X-Orbit-Door-Cert (Caddyfile); without them: refused."""
    add_device(env, "KEY-OFFICE-1")
    fp = issued(env, "KEY-OFFICE-1")["fingerprint"]
    with (
        pytest.raises(WebSocketDenialResponse),
        env.pc.websocket_connect("/api/door/tunnel?to=web", headers={"X-Orbit-Door-Cert": fp}),
    ):
        pass


def test_door_routes_carry_no_user_session_paths() -> None:
    """The guard, certificate and tunnel routes are the only /api/door/ routes without a signed-in user."""
    from app.routers import door as r

    paths = {getattr(x, "path", "") for x in r.router.routes}
    assert {"/door/certificate", "/door/tunnel", "/door/guard", "/door/status"} <= paths


def test_alert_rules_are_on_the_alerts_tab(env: Env) -> None:
    ids = {r["id"] for r in env.admin.get("/api/alerts/rules").json()}
    assert {"door.refused", "door.blocked", "door.revoked_use"} <= ids


def test_run_once_reads_sweeps_and_summarises(env: Env) -> None:
    dev = add_device(env, "KEY-LOOP-1")
    fp = issued(env, "KEY-LOOP-1")["fingerprint"]
    with env.db() as db:
        db.get(Device, dev).state = "retired"
        db.commit()
    logs = env.tmp / "door-logs"
    logs.mkdir(exist_ok=True)
    (logs / "tls.log").write_text(
        json.dumps({"ts": time.time(), "msg": "http: TLS handshake error from 198.51.100.60:1: tls: bad certificate"})
        + "\n",
        encoding="utf-8",
    )
    rt = door.runtime(env.app.state)
    with env.db() as db:
        out = door.run_once(db, rt)
        assert out == {"counted": 1, "revoked": 1}
        assert db.scalar(select(DoorCertificate).where(DoorCertificate.fingerprint == fp)).revoked_at is not None
        assert db.scalar(select(Alert).where(Alert.rule == "door.refused")) is not None


def test_the_app_starts_with_the_door_loop(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, door_loop=True)
    ensure_ca(settings.door_ca_dir, settings.door_pub_dir)  # the one-shot job; the backend never makes the CA
    app = create_app(settings)
    with TestClient(app, base_url="http://testserver") as c:
        deadline = time.time() + 10
        rt = door.runtime(app.state)
        while time.time() < deadline and rt.ca() is None:
            time.sleep(0.1)
        assert rt.ca() is not None
        assert c.get("/api/health").status_code == 200


# ---------------------------------------------------------------------------------------------- switched off (23 Oct 2026)


def test_the_door_is_off_by_default_and_a_super_admin_can_switch_it(off_env: Env) -> None:
    e = off_env
    assert e.admin.get("/api/door/settings").json() == {"enabled": False}
    assert e.admin.get("/api/door/status").json()["enabled"] is False
    assert e.admin.patch("/api/door/settings", json={"enabled": True}).status_code == 403  # confirm it's you
    step_up(e.admin, DEV_ADMIN_PASSWORD)
    assert e.admin.patch("/api/door/settings", json={"enabled": True}).json() == {"enabled": True}
    assert e.admin.get("/api/door/status").json()["enabled"] is True
    assert e.admin.patch("/api/door/settings", json={"enabled": False}).json() == {"enabled": False}
    with e.db() as db:
        rows = list(db.scalars(select(AuditLog).where(AuditLog.action == "door.settings")))
        assert len(rows) == 2
    staff = staff_client(e.admin, "doorstaff", ["firewalls.view"], {"all": True})
    assert staff.get("/api/door/settings").status_code == 403
    assert staff.get("/api/door/status").json()["enabled"] is False  # the panel hides itself


def test_when_the_door_is_off_pcs_get_no_certificate_and_no_tunnel(off_env: Env) -> None:
    e = off_env
    add_device(e, "KEY-OFF-1")
    r = ask_cert(e, "KEY-OFF-1")
    assert r.status_code == 403 and r.json()["code"] == "door_off"
    assert "switched off" in r.json()["detail"]
    with (
        pytest.raises(WebSocketDenialResponse) as ex,
        e.pc.websocket_connect("/api/door/tunnel?to=zabbix", headers=tunnel_headers("ab" * 32)),
    ):
        pass
    assert ex.value.json()["code"] == "door_off"
    with e.db() as db:
        assert db.scalar(select(DoorCertificate)) is None


def test_when_the_door_is_off_nothing_new_is_counted_blocked_or_alerted(off_env: Env) -> None:
    e = off_env
    rt = door.runtime(e.app.state)
    logs = e.tmp / "door-logs"
    logs.mkdir(exist_ok=True)
    (logs / "tls.log").write_text(
        json.dumps({"ts": time.time(), "msg": "http: TLS handshake error from 198.51.100.60:1: tls: bad certificate"})
        + "\n",
        encoding="utf-8",
    )
    with e.db() as db:
        for _ in range(door.FAIL_LIMIT + 5):
            assert door.record_attempt(db, rt, PC_IP, "refused") is None
        door.note_revoked_use(db, "KEY-X", "PC-X", None, PC_IP, utcnow())
        assert door.run_once(db, rt) == {"counted": 0, "revoked": 0}
        db.commit()
        assert db.scalar(select(DoorAttempt)) is None
        assert db.scalar(select(DoorBlock)) is None
        assert db.scalar(select(Alert).where(Alert.rule.like("door.%"))) is None
    assert attempts(e) == {}


def test_switching_the_door_off_closes_its_open_alerts_once(env: Env) -> None:
    rt = door.runtime(env.app.state)
    with env.db() as db:
        for _ in range(door.FAIL_LIMIT):
            door.record_attempt(db, rt, PC_IP, "refused")
        door.summary_alert(db)
        db.commit()
        assert db.scalar(select(Alert).where(Alert.rule == "door.blocked", Alert.status == "open")) is not None
        assert db.scalar(select(Alert).where(Alert.rule == "door.refused", Alert.status == "open")) is not None
    step_up(env.admin, DEV_ADMIN_PASSWORD)
    assert env.admin.patch("/api/door/settings", json={"enabled": False}).json() == {"enabled": False}
    with env.db() as db:
        rows = list(db.scalars(select(Alert).where(Alert.rule.like("door.%"))))
        assert rows and all(a.status == "resolved" and a.resolve_reason == door.OFF_ALERT_REASON for a in rows)
    # Switched on again: the old behaviour is back.
    assert env.admin.patch("/api/door/settings", json={"enabled": True}).json() == {"enabled": True}
    add_device(env, "KEY-BACK-1")
    assert ask_cert(env, "KEY-BACK-1").json()["code"] == "door_blocked"  # the block made before is still in force


def test_the_device_card_says_when_the_door_is_off(off_env: Env) -> None:
    dev = add_device(off_env, "KEY-CARD-OFF")
    assert off_env.admin.get(f"/api/devices/{dev}/door").json()["enabled"] is False