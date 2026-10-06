"""Integrity signature of the restriction policy (docs/policy-contract.md section 2).

The server holds an RSA-3072 key pair. GET /api/agent/policy answers {"policy": "<JSON text>", "sig": "<base64>",
"key_id": "..."}: `sig` is RSASSA-PKCS1-v1_5 / SHA-256 over the exact UTF-8 bytes of the `policy` string. A PC applies a
policy only when `sig` verifies with the public key its installer stored (C:\\ProgramData\\Orbit\\policy-pubkey.txt),
so a changed cache file or a changed answer on the way is refused.

The key pair is made on first use (also at start-up) in `settings.policy_key_dir`:
- policy-sign-private.pem  PKCS#8 PEM, no password, file mode 600, folder mode 700. Never in git (.gitignore), never
  served. In the Docker setup the folder is its own volume (infra/docker-compose.yml), so it survives updates.
- The public key is derived from it on every start; GET /api/agent/policy-key serves it (PEM, or JSON in the same
  format as update-pubkey.txt with ?format=json).
Losing the folder means a new key: every PC then needs the new public key (re-run the installer / upgrade).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

log = logging.getLogger("orbit.policy_signing")

KEY_BITS = 3072
ALG = "RSA-PKCS1-SHA256"
PRIVATE_FILE = "policy-sign-private.pem"

_lock = threading.Lock()
_loaded: dict[str, rsa.RSAPrivateKey] = {}


def _private_key(key_dir: str | Path) -> rsa.RSAPrivateKey:
    folder = Path(key_dir).resolve()
    cache_key = str(folder)
    with _lock:
        key = _loaded.get(cache_key)
        if key is not None:
            return key
        path = folder / PRIVATE_FILE
        if not path.exists():
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            new = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
            pem = new.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
            tmp = folder / f".{PRIVATE_FILE}.{os.getpid()}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(pem)
            try:
                os.link(tmp, path)  # fails when another worker was first: that one's key wins
                log.info("Policy signing key created (%s)", key_id(new.public_key()))
            except FileExistsError:
                pass
            finally:
                tmp.unlink(missing_ok=True)
        loaded = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(loaded, rsa.RSAPrivateKey) or loaded.key_size < KEY_BITS:
            raise RuntimeError(f"{path} is not an RSA key of at least {KEY_BITS} bits")
        _loaded[cache_key] = loaded
        return loaded


def _modulus_bytes(pub: rsa.RSAPublicKey) -> bytes:
    n = pub.public_numbers().n
    return n.to_bytes((n.bit_length() + 7) // 8, "big")


def key_id(pub: rsa.RSAPublicKey) -> str:
    """Same rule as the update key: first 16 hex of SHA-256 over the big-endian modulus."""
    return hashlib.sha256(_modulus_bytes(pub)).hexdigest()[:16]


def ensure_key(key_dir: str | Path) -> str:
    """Makes the key pair when it does not exist yet. Returns the key id."""
    return key_id(_private_key(key_dir).public_key())


def sign_policy(key_dir: str | Path, policy: dict[str, Any]) -> dict[str, str]:
    """The signed answer for GET /api/agent/policy. `policy` is serialised once, here, to the exact text that is signed
    and sent: the PC verifies the bytes it receives, it never re-serialises."""
    key = _private_key(key_dir)
    text = json.dumps(policy, separators=(",", ":"), ensure_ascii=True)
    sig = key.sign(text.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256())
    return {"policy": text, "sig": base64.b64encode(sig).decode("ascii"), "key_id": key_id(key.public_key())}


def public_pem(key_dir: str | Path) -> str:
    pem = (
        _private_key(key_dir)
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    return pem.decode("ascii")


def public_json(key_dir: str | Path) -> dict[str, str]:
    """policy-pubkey.txt, in the update-pubkey.txt format the PowerShell agent already reads."""
    pub = _private_key(key_dir).public_key()
    numbers = pub.public_numbers()
    e = numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")
    return {
        "alg": ALG,
        "key_id": key_id(pub),
        "n": base64.b64encode(_modulus_bytes(pub)).decode("ascii"),
        "e": base64.b64encode(e).decode("ascii"),
    }
