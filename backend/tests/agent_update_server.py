"""Test-only HTTPS Orbit backend for agent/tests/Test-Updater.ps1. Never used in production.

    python tests/agent_update_server.py --workdir <dir> --packages <dir>

- Makes a throw-away CA + a certificate for localhost/127.0.0.1 (and a second, unrelated CA) in --workdir.
- Creates a SQLite database there with the demo data.
- Registers every package folder in --packages (checked with <packages>/update-pubkey.txt, exactly like the
  real CLI), plus rollback.json/.sig where present.
- Rollouts: the newest version to all devices; the oldest version with a rollback authorization as a
  rollback to one other device.
- Prints one JSON line {port, device_key, rollback_device_key, ca, other_ca, db} and serves HTTPS on
  127.0.0.1 until it is killed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app import agent_updates as au
from app.config import Settings
from app.db import Base, make_engine, make_sessionmaker
from app.main import create_app
from app.models import AgentRollout
from app.seed import seed_demo


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def make_ca(cn: str) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(cn))
        .issuer_name(_name(cn))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def make_leaf(ca_key: rsa.RSAPrivateKey, ca: x509.Certificate) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt.datetime.now(dt.UTC)
    san = x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name("localhost"))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=7))
        .add_extension(san, critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    return key, cert


def write_pem(path: Path, cert: x509.Certificate, key: rsa.RSAPrivateKey | None = None) -> None:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    if key is not None:
        path.with_suffix(".key").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--workdir", required=True)
    p.add_argument("--packages", required=True)
    args = p.parse_args()
    work, packages = Path(args.workdir), Path(args.packages)
    work.mkdir(parents=True, exist_ok=True)

    ca_key, ca = make_ca("Orbit Test Root CA")
    leaf_key, leaf = make_leaf(ca_key, ca)
    _, other = make_ca("Some Other Root CA")
    write_pem(work / "ca.crt", ca)
    write_pem(work / "other-ca.crt", other)
    write_pem(work / "server.crt", leaf, leaf_key)

    db_path = work / "orbit.db"
    db_path.unlink(missing_ok=True)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=f"sqlite:///{db_path.as_posix()}",
        secret_key="agent-update-test-server-secret-0123456789",
        data_source="demo",
        auto_migrate=False,
        auto_seed=True,
        refresh_seconds=0,
        agent_packages_dir=str(packages),
        door_ca_dir=str(work / "door-ca"),
        door_pub_dir=str(work / "door-pub"),
        door_loop=False,
    )
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    pub = au.load_public_key((packages / "update-pubkey.txt").read_text(encoding="utf-8"))
    with make_sessionmaker(engine)() as db:
        seed_demo(db)
        rows = []
        for folder in sorted(packages.iterdir(), key=lambda f: au.parse_version(f.name) or (0, 0, 0)):
            if not folder.is_dir() or au.parse_version(folder.name) is None:
                continue
            row, _ = au.register_version(db, folder, pub, "test")
            if (folder / "rollback.json").is_file():
                row = au.register_rollback(db, folder, pub)
            rows.append(row)
        pcs = [d for d in au.agent_devices(db) if d.type == "pc" and d.state == "approved"]
        device, rb_device = pcs[0], pcs[1]
        db.add(AgentRollout(version_id=rows[-1].id, kind="update", target="all", target_ids=[], percent=100))
        db.flush()
        rollbackable = [r for r in rows if r.rollback_expires_at is not None]
        if rollbackable:
            db.add(
                AgentRollout(
                    version_id=rollbackable[0].id, kind="rollback", target="devices", target_ids=[rb_device.id]
                )
            )
        db.commit()
        info = {"device_key": device.device_key, "rollback_device_key": rb_device.device_key}
    engine.dispose()

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    print(
        json.dumps(
            {
                "port": port,
                **info,
                "ca": str(work / "ca.crt"),
                "other_ca": str(work / "other-ca.crt"),
                "db": str(db_path),
            }
        ),
        flush=True,
    )
    uvicorn.run(
        create_app(settings),
        host="127.0.0.1",
        port=port,
        ssl_certfile=str(work / "server.crt"),
        ssl_keyfile=str(work / "server.key"),
        log_level="warning",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
