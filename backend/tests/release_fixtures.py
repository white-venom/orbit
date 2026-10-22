"""Test helpers: Orbit release bundles like infra/tools/New-OrbitRelease.ps1 makes them, and broken ones.

Used by tests/test_agent_releases.py, and as a command by the e2e backend (frontend/e2e/serve-backend.mjs):

    python tests/release_fixtures.py --packages <dir> --out <dir>

writes <packages>/update-pubkey.txt (a throw-away test key; the private key is never saved) and, in <out>,
Orbit-Release-0.0.7.zip (signed), Orbit-Release-0.0.6.zip (signed, for the Signing tab's fake signer) and
Orbit-Release-0.0.8-tampered.zip (its installer changed after signing). The
versions stay below the demo data's (0.1.0, 0.2.0), so the other e2e specs on the same backend see the same "Latest".

    python tests/release_fixtures.py --check <Orbit-Release-x.y.z.zip> --pubkey <update-pubkey.txt>

uploads a real bundle from New-OrbitRelease.ps1 to a throw-away backend (temp folder, SQLite) that trusts that key.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ALG = "RSA-PKCS1-SHA256"


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


def _b64int(i: int) -> str:
    return base64.b64encode(i.to_bytes((i.bit_length() + 7) // 8, "big")).decode()


def key_id(priv: rsa.RSAPrivateKey) -> str:
    n = priv.public_key().public_numbers().n
    return hashlib.sha256(n.to_bytes((n.bit_length() + 7) // 8, "big")).hexdigest()[:16]


def pubkey_text(priv: rsa.RSAPrivateKey) -> str:
    """update-pubkey.txt, like New-OrbitAgentSigningKey.ps1 writes it."""
    nums = priv.public_key().public_numbers()
    return json.dumps({"alg": ALG, "key_id": key_id(priv), "n": _b64int(nums.n), "e": _b64int(nums.e)})


def sign(priv: rsa.RSAPrivateKey, data: bytes) -> str:
    """A .sig file (manifest.sig, rollback.sig, release.sig) for the exact bytes `data`."""
    raw = priv.sign(data, padding.PKCS1v15(), hashes.SHA256())
    return json.dumps({"alg": ALG, "key_id": key_id(priv), "sig": base64.b64encode(raw).decode()})


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def installer_zip(version: str, pubkey: str | None, pad: int = 4000) -> bytes:
    """A small stand-in for Orbit-Agent-Installer-<version>.zip (New-OrbitInstallerZip.ps1)."""
    files = {
        "agent/VERSION": f"{version}\n".encode(),
        "agent/installer/Install-Orbit.ps1": b"# installer",
        "README-INSTALL.txt": f"ORBIT AGENT {version}".encode(),
        "agent/collectors/padding.bin": bytes(i % 251 for i in range(pad)),
    }
    if pubkey is not None:
        files["agent/installer/update-pubkey.txt"] = pubkey.encode()
    return _zip(files)


def update_package(version: str, priv: rsa.RSAPrivateKey, notes: str = "") -> dict[str, bytes]:
    """manifest.json, manifest.sig and orbit-agent-<version>.zip, like New-OrbitAgentPackage.ps1 + the signing step."""
    files = {
        "VERSION": f"{version}\n".encode(),
        "installer/Install-Orbit.ps1": b"# installer",
        "updater/updater.ps1": b"# updater",
        "collectors/inventory.ps1": f"# inventory {notes}".encode(),
    }
    package = _zip(files)
    manifest = {
        "format": 1,
        "product": "orbit-agent",
        "version": version,
        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "min_installer_version": "0.2.0",
        "source_commit": None,
        "notes": notes,
        "package": f"orbit-agent-{version}.zip",
        "package_sha256": hashlib.sha256(package).hexdigest(),
        "package_size": len(package),
        "files": [{"path": p, "sha256": hashlib.sha256(b).hexdigest(), "size": len(b)} for p, b in files.items()],
    }
    raw = json.dumps(manifest, indent=2).encode()
    return {"manifest.json": raw, "manifest.sig": sign(priv, raw).encode(), f"orbit-agent-{version}.zip": package}


def release_json(version: str, priv: rsa.RSAPrivateKey, manifest: bytes, installer: bytes, **patch: Any) -> bytes:
    doc: dict[str, Any] = {
        "format": 1,
        "kind": "release",
        "product": "orbit-agent",
        "version": version,
        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "created_by": "operator",
        "notes": f"Release {version}",
        "key_id": key_id(priv),
        "update": {"manifest_sha256": hashlib.sha256(manifest).hexdigest()},
        "installer": {
            "filename": f"Orbit-Agent-Installer-{version}.zip",
            "size": len(installer),
            "sha256": hashlib.sha256(installer).hexdigest(),
        },
    }
    doc.update(patch)
    return json.dumps(doc, indent=2).encode()


def bundle_files(
    version: str,
    priv: rsa.RSAPrivateKey,
    *,
    notes: str = "",
    installer: bytes | None = None,
    release_patch: dict[str, Any] | None = None,
    signer: rsa.RSAPrivateKey | None = None,
) -> dict[str, bytes]:
    """The members of Orbit-Release-<version>.zip (a dict, so a test can change or add members)."""
    pkg = update_package(version, priv, notes)
    inst = installer if installer is not None else installer_zip(version, pubkey_text(priv))
    rel = release_json(version, priv, pkg["manifest.json"], inst, **(release_patch or {}))
    files = {"release.json": rel, "release.sig": sign(signer or priv, rel).encode()}
    files.update({f"update/{n}": b for n, b in pkg.items()})
    files[f"installer/Orbit-Agent-Installer-{version}.zip"] = inst
    return files


def bundle(files: dict[str, bytes]) -> bytes:
    return _zip(files)


def check_bundle(bundle_path: Path, pubkey: Path) -> int:
    """Uploads a real bundle (from New-OrbitRelease.ps1) to a throw-away backend that trusts `pubkey`, then checks
    what Orbit Setup would get. Prints one JSON line; exit code 0 = accepted."""
    import tempfile

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from conftest import login, make_settings
    from fastapi.testclient import TestClient

    from app.bootstrap import DEV_ADMIN_PASSWORD
    from app.main import create_app

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "packages").mkdir()
        (root / "packages" / "update-pubkey.txt").write_bytes(pubkey.read_bytes())
        settings = make_settings(
            root,
            agent_packages_dir=str(root / "packages"),
            agent_installer_dir=str(root / "installer"),
            agent_releases_dir=str(root / "releases"),
        )
        with TestClient(create_app(settings), base_url="http://testserver") as c:
            login(c)
            c.post("/api/auth/step-up", json={"password": DEV_ADMIN_PASSWORD})
            r = c.post(
                "/api/agent-updates/releases",
                content=bundle_path.read_bytes(),
                headers={"Content-Type": "application/octet-stream"},
            )
            out: dict[str, Any] = {"status": r.status_code, "body": r.json()}
            if r.status_code == 201:
                code = c.post("/api/install-codes", json={"label": "check"}).json()["code"]
                pkg = c.get("/api/setup/info", params={"code": code}).json()["package"]
                rel = c.get("/api/agent-updates/releases").json()["releases"][0]
                out["setup_release"] = pkg is not None and pkg.get("release") is not None
                out["signed"] = rel["installer"]["signed"] if rel["installer"] else False
            print(json.dumps(out))
            return 0 if r.status_code == 201 and out.get("setup_release") and out.get("signed") else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--packages", help="the backend's ORBIT_AGENT_PACKAGES_DIR")
    p.add_argument("--out", help="where the bundles go")
    p.add_argument("--check", help="a bundle to upload to a throw-away backend (with --pubkey)")
    p.add_argument("--pubkey", help="update-pubkey.txt the throw-away backend trusts")
    args = p.parse_args(argv)
    if args.check:
        return check_bundle(Path(args.check), Path(args.pubkey))
    if not args.packages or not args.out:
        p.error("--packages and --out are needed")
    packages, out = Path(args.packages), Path(args.out)
    packages.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    priv = new_key()
    (packages / "update-pubkey.txt").write_text(pubkey_text(priv), encoding="utf-8")
    (out / "Orbit-Release-0.0.7.zip").write_bytes(bundle(bundle_files("0.0.7", priv, notes="e2e release")))
    # The fake Orbit Signer's upload in agent-signing.spec.ts (request 138).
    (out / "Orbit-Release-0.0.6.zip").write_bytes(bundle(bundle_files("0.0.6", priv, notes="e2e signed release")))
    tampered = bundle_files("0.0.8", priv, notes="e2e tampered")
    tampered["installer/Orbit-Agent-Installer-0.0.8.zip"] = installer_zip("0.0.8", pubkey_text(priv), pad=4100)
    (out / "Orbit-Release-0.0.8-tampered.zip").write_bytes(bundle(tampered))
    print(json.dumps({"ok": True, "key_id": key_id(priv)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
