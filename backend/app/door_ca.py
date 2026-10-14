"""The outside door's own small CA (request 71; app/door.py, docs/setup/outside-door-safety.md).

Orbit signs one client certificate per PC for the outside door (Caddy's port 8444). This CA is separate from Caddy's
local CA (that one signs the server certificates the PCs pin): it signs only door client certificates, and Caddy trusts
it for nothing else (client_auth trust_pool of the door site only).

Files:
- <door_ca_dir>/door-ca.key   EC P-256 private key (PEM, mode 600). Never served, never in git. The volume
                              orbit-door-ca is in the nightly backup (infra/backup/orbit-backup.sh).
- <door_ca_dir>/door-ca.crt   the CA certificate (20 years).
- <door_pub_dir>/door-ca.crt  a copy for Caddy: the only door file Caddy can read (volume orbit-door-pub, read-only).

`python -m app.door_ca init` (the one-shot service door-ca in infra/docker-compose.yml) is the ONLY place that makes
them: on the first start, and it copies the public certificate again on every later start. The backend only reads them
(app/door.py: "door CA not ready" until they exist). Nothing else ever replaces them: a new CA would cut off every PC
outside at once. The job always exits 0 and Caddy does not depend on it succeeding: the door must never stop the
office site.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .timeutil import as_utc, utcnow

KEY_FILE = "door-ca.key"
CERT_FILE = "door-ca.crt"
CA_NAME = "Orbit outside door CA"
CA_YEARS = 20
MAX_CSR_BYTES = 16 * 1024
# What a PC may use for its key: RSA 2048-4096 (Windows CNG, the agent's default) or EC P-256 / P-384.
RSA_SIZES = range(2048, 4097)
EC_CURVES = (ec.SECP256R1, ec.SECP384R1)


class DoorCaError(Exception):
    """The CA files are missing or damaged (the door then signs nothing; Caddy refuses every certificate)."""


class BadCsrError(ValueError):
    """The certificate request can't be used (detail in the message, plain English)."""


@dataclass(frozen=True)
class DoorCa:
    key: ec.EllipticCurvePrivateKey
    cert: x509.Certificate

    @property
    def fingerprint(self) -> str:
        return self.cert.fingerprint(hashes.SHA256()).hex()


@dataclass(frozen=True)
class Issued:
    pem: str
    serial: str
    fingerprint: str
    subject: str
    key_type: str
    not_before: datetime
    not_after: datetime


def _write_private(path: Path, data: bytes) -> None:
    """Writes a file only the owner can read (created with mode 600, never readable in between)."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _write_public(path: Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _new_ca(now: datetime) -> DoorCa:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Orbit"), x509.NameAttribute(NameOID.COMMON_NAME, CA_NAME)]
    )
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365 * CA_YEARS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ski, critical=False)
        .sign(key, hashes.SHA256())
    )
    return DoorCa(key, cert)


def load_ca(ca_dir: str | Path) -> DoorCa:
    d = Path(ca_dir)
    try:
        key = serialization.load_pem_private_key((d / KEY_FILE).read_bytes(), password=None)
        cert = x509.load_pem_x509_certificate((d / CERT_FILE).read_bytes())
    except (OSError, ValueError) as exc:
        raise DoorCaError(f"the door CA in {d} can't be read: {exc}") from exc
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise DoorCaError("the door CA key is not an EC key")
    if key.public_key().public_numbers() != cert.public_key().public_numbers():  # type: ignore[union-attr]
        raise DoorCaError("the door CA key and certificate do not belong together")
    return DoorCa(key, cert)


def ensure_ca(
    ca_dir: str | Path, pub_dir: str | Path | None = None, now: datetime | None = None
) -> tuple[DoorCa, bool]:
    """The CA, made on the first call (True = made now). Copies the public certificate to pub_dir when it differs.
    An existing key is never replaced; damaged files raise DoorCaError (fix by restoring the backup)."""
    d = Path(ca_dir)
    made = False
    if not (d / KEY_FILE).exists() and not (d / CERT_FILE).exists():
        d.mkdir(parents=True, exist_ok=True)
        ca = _new_ca(now or utcnow())
        _write_private(
            d / KEY_FILE,
            ca.key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ),
        )
        _write_public(d / CERT_FILE, ca.cert.public_bytes(serialization.Encoding.PEM))
        made = True
    ca = load_ca(d)
    if pub_dir:
        p = Path(pub_dir)
        p.mkdir(parents=True, exist_ok=True)
        pem = ca.cert.public_bytes(serialization.Encoding.PEM)
        target = p / CERT_FILE
        if not target.exists() or target.read_bytes() != pem:
            _write_public(target, pem)
    return ca, made


def ensure_placeholder(pub_dir: str | Path) -> bool:
    """Only when <pub_dir>/door-ca.crt is missing: a throwaway self-signed certificate whose key is dropped at once,
    so Caddy's trust_pool file always exists and loads. No door certificate can verify against it (the door refuses
    them all) until the real CA's certificate replaces it. Never touches an existing file. True = written."""
    p = Path(pub_dir)
    target = p / CERT_FILE
    if target.exists():
        return False
    p.mkdir(parents=True, exist_ok=True)
    _write_public(target, _new_ca(utcnow()).cert.public_bytes(serialization.Encoding.PEM))
    return True


def _csr_bytes(text: str) -> bytes:
    """PEM ("CERTIFICATE REQUEST", or Windows certreq's "NEW CERTIFICATE REQUEST") or bare base64 DER -> DER."""
    raw = text.strip()
    if len(raw) > MAX_CSR_BYTES:
        raise BadCsrError("The certificate request is too large.")
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("-----")]
    try:
        return base64.b64decode("".join(lines), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise BadCsrError("The certificate request is not valid base64 or PEM.") from exc


def _key_type(key: object) -> str:
    if isinstance(key, rsa.RSAPublicKey):
        if key.key_size not in RSA_SIZES:
            raise BadCsrError(f"RSA keys must have 2048 to 4096 bits (this one has {key.key_size}).")
        return f"RSA {key.key_size}"
    if isinstance(key, ec.EllipticCurvePublicKey):
        if not isinstance(key.curve, EC_CURVES):
            raise BadCsrError(f"EC keys must use P-256 or P-384 (this one uses {key.curve.name}).")
        return f"EC {key.curve.name}"
    raise BadCsrError("Only RSA and EC keys are accepted.")


def _clean(text: str, limit: int) -> str:
    out = "".join(ch for ch in text if ch.isprintable() and ch not in '\\"<>').strip()
    return out[:limit] or "PC"


def sign_csr(
    ca: DoorCa, csr_text: str, *, device_key: str, hostname: str, days: int, now: datetime | None = None
) -> Issued:
    """A client certificate for the public key in the request. Only the key is taken from the request: the name,
    validity and extensions are Orbit's own (CN "Orbit door <hostname>", the device key as a URI SAN, client auth
    only, not a CA). The request's own signature must be valid (the PC holds the private key)."""
    try:
        csr = x509.load_der_x509_csr(_csr_bytes(csr_text))
    except ValueError as exc:
        raise BadCsrError("The certificate request can't be read.") from exc
    try:
        if not csr.is_signature_valid:
            raise BadCsrError("The certificate request's signature is not valid.")
    except InvalidSignature as exc:  # pragma: no cover - older cryptography raised here
        raise BadCsrError("The certificate request's signature is not valid.") from exc
    pub = csr.public_key()
    key_type = _key_type(pub)
    start = as_utc(now or utcnow())
    not_before = start - timedelta(minutes=10)  # PCs with a slow clock
    not_after = min(start + timedelta(days=days), as_utc(ca.cert.not_valid_after_utc))
    cn = _clean(f"Orbit door {hostname}", 64)
    key_part = "".join(ch for ch in device_key if ch.isalnum() or ch in "._:-")[:120] or "unknown"
    serial = x509.random_serial_number()
    cert = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name(
                [x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Orbit"), x509.NameAttribute(NameOID.COMMON_NAME, cn)]
            )
        )
        .issuer_name(ca.cert.subject)
        .public_key(pub)  # type: ignore[arg-type]
        .serial_number(serial)
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=isinstance(pub, rsa.RSAPublicKey),
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(f"urn:orbit:door:{key_part}")]), critical=False
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), critical=False)  # type: ignore[arg-type]
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.key.public_key()), critical=False)
        .sign(ca.key, hashes.SHA256())
    )
    return Issued(
        pem=cert.public_bytes(serialization.Encoding.PEM).decode("ascii"),
        serial=format(serial, "x"),
        fingerprint=cert.fingerprint(hashes.SHA256()).hex(),
        subject=cn,
        key_type=key_type,
        not_before=as_utc(cert.not_valid_before_utc),
        not_after=as_utc(cert.not_valid_after_utc),
    )


def main(argv: list[str] | None = None) -> int:
    """`python -m app.door_ca init [--ca-dir D] [--pub-dir D]`: make the CA once, publish its certificate for Caddy."""
    p = argparse.ArgumentParser(prog="python -m app.door_ca", description="The outside door's CA (Orbit).")
    p.add_argument("action", choices=["init", "show"])
    p.add_argument("--ca-dir", default=os.environ.get("ORBIT_DOOR_CA_DIR", "./door-ca"))
    p.add_argument("--pub-dir", default=os.environ.get("ORBIT_DOOR_PUB_DIR", "./door-pub"))
    args = p.parse_args(argv)
    if args.action == "init":
        # The door must never stop the office site (Caddy serves 443 and 8443 too): this job ALWAYS exits 0. If the CA
        # can't be made or read, it says so, never makes a second CA over damaged files, and leaves Caddy a
        # certificate to load (a throwaway one that no PC's door certificate was signed by), so the door site only
        # refuses every certificate until an admin restores the CA and the job runs again.
        try:
            ca, made = ensure_ca(args.ca_dir, args.pub_dir)
            print(("made a new door CA" if made else "door CA ready") + f", SHA-256 {ca.fingerprint}")
        except (DoorCaError, OSError) as exc:
            print(f"door CA NOT ready (the door stays closed, the office site is not affected): {exc}", file=sys.stderr)
            try:
                ensure_placeholder(args.pub_dir)
            except OSError as exc2:
                print(f"door CA: no placeholder certificate for Caddy either: {exc2}", file=sys.stderr)
        return 0
    try:
        ca = load_ca(args.ca_dir)
    except DoorCaError as exc:
        print(f"door CA: {exc}", file=sys.stderr)
        return 1
    until = ca.cert.not_valid_after_utc
    print(f"{ca.cert.subject.rfc4514_string()} SHA-256 {ca.fingerprint} until {until:%Y-%m-%d}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
