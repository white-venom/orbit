"""Agent releases: signed release bundles a super admin uploads on the dashboard (Admin > Agent updates > Releases).

The operator builds Orbit-Release-<version>.zip on the host PC with infra/tools/New-OrbitRelease.ps1:
    release.json   {"format": 1, "kind": "release", "product": "orbit-agent", "version", "created_at", "created_by",
                    "notes", "key_id", "update": {"manifest_sha256"}, "installer": {"filename", "size", "sha256"}}
    release.sig    release.json signed exactly like manifest.sig (RSA-PKCS1-SHA256, the host's DPAPI-protected key)
    update/        manifest.json, manifest.sig, orbit-agent-<version>.zip (the signed update package)
    installer/     Orbit-Agent-Installer-<version>.zip (the installer zip for new PCs)

Trust: the server never signs anything. An upload is accepted only when
- release.sig verifies with a trusted update public key: <ORBIT_AGENT_PACKAGES_DIR>/update-pubkey.txt (the key the
  publish script puts there over SSH, the one the backend checks manifest.sig with) and, during a key rotation,
  update-pubkey.previous.txt next to it. Both sit in the read-only host-published folder: nothing on the dashboard
  can add a key;
- the update package passes the checks register_version makes (manifest.sig, package SHA-256, file list) and its
  manifest is the one release.json names;
- the installer zip has the name, size and SHA-256 release.json names, holds that agent version and an update key
  Orbit trusts.
The bundle is read by exact member names only: nothing else is unpacked and no path comes from the zip; member count
and sizes are limited. Versions never change: the same version again is accepted only when it is identical ("already
uploaded"), other content is refused (409). Error messages never show server paths.

Storage (read-write, backend only; nothing is ever pruned):
    <ORBIT_AGENT_RELEASES_DIR>/packages/<version>/        like the host-published package folder
    <ORBIT_AGENT_RELEASES_DIR>/installers/Orbit-Agent-Installer-<version>.zip (+ .release.json, .release.sig)

Linux releases (New-OrbitRelease.ps1 -Linux -> Orbit-Release-Linux-<version>.zip): the same checks and layout with
product "orbit-agent-linux", update/orbit-agent-linux-<version>.tar.gz (the signed update package the Linux updater
installs) and installer/Orbit-Agent-Linux-<version>.tar.gz (the installer for new Linux devices, holding agent
<version> and the trusted update key as Orbit-Agent-Linux-<version>/bin/update-pubkey.txt). Stored as
packages/linux/<version>/ and installers/Orbit-Agent-Linux-<version>.tar.gz (+ .release.json, .release.sig).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import tarfile
import threading
import zipfile
import zlib
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from . import agent_installer as ai
from . import agent_updates as au
from .config import Settings
from .models import AgentVersion
from .timeutil import parse_ts

RELEASE_FORMAT = 1
RELEASE_KIND = "release"
MAX_BUNDLE_BYTES = 300 * 1024 * 1024
MAX_MEMBERS = 12  # a release has 6 files (plus, at most, 2 folder entries)
MAX_SIG_BYTES = ai.MAX_RELEASE_SIG_BYTES
MAX_TOTAL_BYTES = 320 * 1024 * 1024  # every member together, unpacked
FREE_SPACE_MARGIN = 512 * 1024 * 1024  # keep this much free after an upload
UPLOADS_PER_USER = (10, 3600.0)  # uploads per super admin and hour (in memory)
KEY_FILES = ("update-pubkey.txt", "update-pubkey.previous.txt")

_V = r"\d{1,4}\.\d{1,4}\.\d{1,6}"
MEMBER_RE = re.compile(
    rf"^(?:release\.json|release\.sig|update/manifest\.json|update/manifest\.sig|update/orbit-agent-{_V}\.zip"
    rf"|installer/Orbit-Agent-Installer-{_V}\.zip"
    rf"|update/orbit-agent-linux-{_V}\.tar\.gz|installer/Orbit-Agent-Linux-{_V}\.tar\.gz)$"
)
DIR_MEMBERS = {"update/", "installer/"}
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_commit_lock = threading.Lock()

REBUILD = "Build and sign the release again on the host PC with New-OrbitRelease.ps1."
NEW_VERSION = "Versions never change: raise agent\\VERSION on the host PC and build a new release."


class ReleaseError(Exception):
    """An upload that must not be stored: HTTP status, code and a plain-English message (no server paths)."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def _refuse(code: str, detail: str, status: int = 422) -> ReleaseError:
    return ReleaseError(status, code, detail)


# ---------------------------------------------------------------------------------------------- places and keys


def root_dir(settings: Settings) -> Path:
    return Path(settings.agent_releases_dir)


def packages_dir(settings: Settings) -> Path:
    return root_dir(settings) / "packages"


def installers_dir(settings: Settings) -> Path:
    return root_dir(settings) / "installers"


def ensure_dirs(settings: Settings) -> Path:
    for p in (packages_dir(settings), installers_dir(settings)):
        p.mkdir(parents=True, exist_ok=True)
    return root_dir(settings)


def trusted_keys(settings: Settings) -> list[au.PublicKey]:
    """The update public keys the backend trusts: update-pubkey.txt (and update-pubkey.previous.txt during a key
    rotation) in the read-only host-published package folder."""
    keys: list[au.PublicKey] = []
    for name in KEY_FILES:
        try:
            key = au.load_public_key((Path(settings.agent_packages_dir) / name).read_text(encoding="utf-8"))
        except (OSError, au.PackageError):
            continue
        if all(k.key_id != key.key_id for k in keys):
            keys.append(key)
    return keys


def signer(keys: list[au.PublicKey], data: bytes, sig_text: str) -> au.PublicKey | None:
    return next((k for k in keys if au.verify_signature(k, data, sig_text)), None)


# ---------------------------------------------------------------------------------------------- release.json


@dataclass(frozen=True)
class ReleaseDoc:
    version: str
    created_at: datetime | None
    created_by: str
    notes: str
    key_id: str
    manifest_sha256: str
    installer_filename: str
    installer_size: int
    installer_sha256: str
    platform: str = au.WINDOWS  # linux: product "orbit-agent-linux"


def installer_filename(platform: str, version: str) -> str:
    return f"Orbit-Agent-Linux-{version}.tar.gz" if platform == au.LINUX else f"Orbit-Agent-Installer-{version}.zip"


def release_paths(folder: Path, version: str, platform: str = au.WINDOWS) -> tuple[Path, Path]:
    """<installer name>.release.json / .release.sig next to the installer (Windows: agent_installer.release_paths)."""
    if platform != au.LINUX:
        return ai.release_paths(folder, version)
    base = f"Orbit-Agent-Linux-{version}"
    return folder / f"{base}.release.json", folder / f"{base}.release.sig"


def parse_release(raw: bytes) -> ReleaseDoc:
    """release.json, checked field by field (the signature is checked separately, before this)."""
    try:
        d = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _refuse("bad_release", f"release.json is not valid JSON. {REBUILD}") from exc
    if not isinstance(d, dict) or d.get("format") != RELEASE_FORMAT or d.get("kind") != RELEASE_KIND:
        raise _refuse("bad_release", f"release.json is not an Orbit agent release (format 1). {REBUILD}")
    if d.get("product") not in (au.PRODUCT, au.LINUX_PRODUCT):
        raise _refuse("bad_release", f"release.json is not for the Orbit agent. {REBUILD}")
    platform = au.LINUX if d.get("product") == au.LINUX_PRODUCT else au.WINDOWS
    version = str(d.get("version") or "")
    if au.parse_version(version) is None:
        raise _refuse("bad_release", f"release.json has no valid version (like 1.2.3). {REBUILD}")
    update, inst = d.get("update"), d.get("installer")
    manifest_sha = str(update.get("manifest_sha256") or "").lower() if isinstance(update, dict) else ""
    if not _HEX64.match(manifest_sha):
        raise _refuse("bad_release", f"release.json does not name the update package (manifest_sha256). {REBUILD}")
    if not isinstance(inst, dict):
        raise _refuse("bad_release", f"release.json does not name the installer zip. {REBUILD}")
    name, size, sha = inst.get("filename"), inst.get("size"), str(inst.get("sha256") or "").lower()
    if name != installer_filename(platform, version):
        raise _refuse("bad_release", f"release.json must name {installer_filename(platform, version)}. {REBUILD}")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= ai.MAX_INSTALLER_BYTES:
        raise _refuse("bad_release", f"release.json has no valid installer size. {REBUILD}")
    if not _HEX64.match(sha):
        raise _refuse("bad_release", f"release.json has no valid installer SHA-256. {REBUILD}")
    return ReleaseDoc(
        version=version,
        created_at=parse_ts(str(d.get("created_at") or "")),
        created_by=str(d.get("created_by") or "")[:64],
        notes=str(d.get("notes") or "")[:4000],
        key_id=str(d.get("key_id") or "")[:32],
        manifest_sha256=manifest_sha,
        installer_filename=name,
        installer_size=size,
        installer_sha256=sha,
        platform=platform,
    )


def linux_release_files(f: ai.InstallerFile) -> ai.InstallerFile:
    """A Linux tarball with its uploaded release files attached (ai.list_linux_installers does not look for them)."""
    if f.has_release or not ai.is_linux_file(f):
        return f
    rj, rs = release_paths(f.path.parent, f.version, au.LINUX)
    if rj.is_file() and rs.is_file() and ai.release_installer_entry(rj) == (f.filename, f.size_bytes, f.sha256):
        return replace(f, release_json=rj, release_sig=rs)
    return f


def read_release(f: ai.InstallerFile) -> tuple[bytes, str] | None:
    """The exact bytes of the release.json that names this zip, and its release.sig; None when there is none."""
    if f.release_json is None or f.release_sig is None:
        return None
    try:
        raw = f.release_json.read_bytes()
        sig = f.release_sig.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if len(raw) > ai.MAX_RELEASE_JSON_BYTES or len(sig) > MAX_SIG_BYTES:
        return None
    return raw, sig


def release_doc(f: ai.InstallerFile) -> ReleaseDoc | None:
    rel = read_release(f)
    if rel is None:
        return None
    try:
        return parse_release(rel[0])
    except ReleaseError:
        return None


def signed_by_trusted(f: ai.InstallerFile, keys: list[au.PublicKey]) -> bool:
    """True when a release.json signed with a trusted key names exactly this zip (what Orbit Setup accepts)."""
    rel = read_release(f)
    if rel is None or signer(keys, rel[0], rel[1]) is None:
        return False
    doc = release_doc(f)
    return doc is not None and (doc.version, doc.installer_filename, doc.installer_size, doc.installer_sha256) == (
        f.version,
        f.filename,
        f.size_bytes,
        f.sha256,
    )


def setup_release(f: ai.InstallerFile) -> dict[str, str] | None:
    """For Orbit Setup: release.json as base64 (the exact signed bytes) and release.sig. Setup checks both with
    the keys built into it and refuses the installer without them."""
    rel = read_release(f)
    if rel is None:
        return None
    return {"json_b64": base64.b64encode(rel[0]).decode("ascii"), "sig": rel[1]}


# ---------------------------------------------------------------------------------------------- the bundle


def _member_limit(name: str) -> int:
    if name == "release.json":
        return ai.MAX_RELEASE_JSON_BYTES
    if name in ("release.sig", "update/manifest.sig"):
        return MAX_SIG_BYTES
    if name == "update/manifest.json":
        return au.MAX_MANIFEST_BYTES
    if name.startswith("update/"):
        return au.MAX_PACKAGE_BYTES
    return ai.MAX_INSTALLER_BYTES


def _unsafe(name: str) -> bool:
    parts = name.split("/")
    return (
        "\\" in name
        or ":" in name
        or name.startswith("/")
        or any(p in ("..", ".") for p in parts)
        or any(ord(c) < 32 for c in name)
    )


def check_members(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """The bundle's files by name. Refuses anything that is not exactly a release: unsafe or unknown names,
    duplicates, encryption, unusual compression, too many or too large members."""
    infos = zf.infolist()
    if len(infos) > MAX_MEMBERS:
        raise _refuse("unexpected_file", f"The bundle holds {len(infos)} entries; a release has 6 files. {REBUILD}")
    members: dict[str, zipfile.ZipInfo] = {}
    seen: set[str] = set()
    total = 0
    for info in infos:
        name = info.filename
        if name in DIR_MEMBERS:
            continue
        if _unsafe(name):
            raise _refuse(
                "unsafe_path",
                "The bundle holds a file with an unsafe path (such as ..\\ or C:\\). Nothing was unpacked. " + REBUILD,
            )
        if not MEMBER_RE.match(name):
            raise _refuse("unexpected_file", f"The bundle holds a file that does not belong in a release. {REBUILD}")
        if name.lower() in seen:
            raise _refuse("unexpected_file", f"The bundle holds the same file twice. {REBUILD}")
        seen.add(name.lower())
        if info.flag_bits & 0x1:
            raise _refuse("unexpected_file", f"The bundle is password-protected. {REBUILD}")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _refuse("unexpected_file", f"The bundle uses an unusual compression. {REBUILD}")
        if info.file_size > _member_limit(name):
            raise _refuse("too_large", f"{name} in the bundle is larger than a release allows.", 413)
        total += info.file_size
        members[name] = info
    if total > MAX_TOTAL_BYTES:
        raise _refuse("too_large", "The files in the bundle are larger than a release allows.", 413)
    if "release.json" not in members or "release.sig" not in members:
        raise _refuse(
            "not_a_release",
            "This file is not an Orbit release bundle: release.json and release.sig are missing. " + REBUILD,
        )
    return members


def _damaged(exc: Exception) -> ReleaseError:
    return _refuse("damaged", f"The bundle is damaged ({type(exc).__name__}). Copy it to this PC again. {REBUILD}")


def _read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    limit = _member_limit(info.filename)
    try:
        with zf.open(info) as src:
            data = src.read(limit + 1)
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
        raise _damaged(exc) from exc
    if len(data) > limit:
        raise _refuse("too_large", f"{info.filename} in the bundle is larger than a release allows.", 413)
    return data


def _copy_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, dest: Path) -> tuple[int, str]:
    """Streams one member to dest (a new file). Returns (size, sha256). zipfile stops at the member's declared size and
    checks its CRC; the size limit is checked again while copying."""
    limit = _member_limit(info.filename)
    h = hashlib.sha256()
    n = 0
    try:
        with zf.open(info) as src, dest.open("xb") as out:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                n += len(chunk)
                if n > limit:
                    raise _refuse("too_large", f"{info.filename} in the bundle is larger than a release allows.", 413)
                h.update(chunk)
                out.write(chunk)
    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise _damaged(exc) from exc
    return n, h.hexdigest()


def _installer_key_id(path: Path, version: str) -> str:
    """Checks the installer zip holds agent <version>; returns the key_id of the update key it gives new PCs."""
    try:
        with zipfile.ZipFile(path) as z:
            names = {i.filename.replace("\\", "/"): i for i in z.infolist()}
            ver, pub = names.get("agent/VERSION"), names.get("agent/installer/update-pubkey.txt")
            if ver is None or ver.file_size > 64:
                raise _refuse(
                    "bad_installer", f"The installer zip in the bundle is not an Orbit installer zip. {REBUILD}"
                )
            with z.open(ver) as f:
                in_zip = f.read(65).decode("ascii", "replace").strip()
            pub_text = None
            if pub is not None and pub.file_size <= 16 * 1024:
                with z.open(pub) as f:
                    pub_text = f.read(16 * 1024 + 1).decode("utf-8", "replace")
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
        raise _refuse("bad_installer", f"The installer zip in the bundle is not a valid zip. {REBUILD}") from exc
    if in_zip != version:
        raise _refuse("bad_installer", f"The installer zip holds agent {in_zip[:32]!r}, not {version}. {REBUILD}")
    if pub_text is None:
        raise _refuse(
            "bad_installer",
            "The installer zip has no update key (agent\\installer\\update-pubkey.txt): PCs installed from it would "
            "get no automatic updates. " + REBUILD,
        )
    try:
        return au.load_public_key(pub_text).key_id
    except au.PackageError as exc:
        raise _refuse("bad_installer", f"The update key in the installer zip is not valid. {REBUILD}") from exc


def _linux_installer_key_id(path: Path, version: str) -> str:
    """Checks the Linux installer tarball holds agent <version> (Orbit-Agent-Linux-<v>/VERSION); returns the key_id of
    the update key it gives new devices (Orbit-Agent-Linux-<v>/bin/update-pubkey.txt). Only those two small regular
    files are read; nothing is unpacked."""
    top = f"Orbit-Agent-Linux-{version}"
    want = {f"{top}/VERSION": 64, f"{top}/bin/update-pubkey.txt": 16 * 1024}
    found: dict[str, bytes] = {}
    try:
        with tarfile.open(path, "r:gz") as tar:
            for m in tar:
                name = m.name[2:] if m.name.startswith("./") else m.name
                if name in want and m.isreg() and m.size <= want[name]:
                    fh = tar.extractfile(m)
                    if fh is not None:
                        found[name] = fh.read(want[name] + 1)
                if len(found) == len(want):
                    break
    except (tarfile.TarError, zlib.error, EOFError, OSError) as exc:
        raise _refuse("bad_installer", f"The Linux installer in the bundle is not a valid .tar.gz. {REBUILD}") from exc
    in_tar = found.get(f"{top}/VERSION", b"").decode("ascii", "replace").strip()
    if in_tar != version:
        raise _refuse("bad_installer", f"The Linux installer holds agent {in_tar[:32]!r}, not {version}. {REBUILD}")
    pub = found.get(f"{top}/bin/update-pubkey.txt")
    if pub is None:
        raise _refuse(
            "bad_installer",
            "The Linux installer has no update key (bin/update-pubkey.txt): devices installed from it would get no "
            "automatic updates. " + REBUILD,
        )
    try:
        return au.load_public_key(pub.decode("utf-8", "replace")).key_id
    except au.PackageError as exc:
        raise _refuse("bad_installer", f"The update key in the Linux installer is not valid. {REBUILD}") from exc


def _conflicts(db: Session, settings: Settings, doc: ReleaseDoc, raw: bytes) -> None:
    """409 when this version is already on the server with other content (host-published or uploaded)."""
    v = doc.version
    row = au.find_version(db, v, doc.platform)
    if row is not None and row.manifest_sha256 != doc.manifest_sha256:
        raise ReleaseError(409, "version_exists", f"Version {v} is already published with other content. {NEW_VERSION}")
    for d in au.package_dirs(settings):
        m = au.version_folder(d, v, doc.platform) / "manifest.json"
        if m.is_file() and au.sha256_file(m) != doc.manifest_sha256:
            raise ReleaseError(
                409,
                "version_exists",
                f"An update package {v} with other content is already on the server. {NEW_VERSION}",
            )
    rj, _ = release_paths(installers_dir(settings), v, doc.platform)
    if rj.is_file() and rj.read_bytes() != raw:
        raise ReleaseError(409, "release_exists", f"Another release {v} was already uploaded. {NEW_VERSION}")
    for folder, _source in ai.installer_dirs(settings):
        p = Path(folder) / doc.installer_filename
        if p.is_file() and (p.stat().st_size != doc.installer_size or ai.sha256_of(p) != doc.installer_sha256):
            raise ReleaseError(
                409,
                "installer_exists",
                f"{doc.installer_filename} is already on the Orbit server with other content. {NEW_VERSION}",
            )


@dataclass
class ImportResult:
    version: str
    created: bool  # something new was stored; False = "already uploaded"
    registered: bool  # a new published version (AgentVersion row)
    row: AgentVersion
    doc: ReleaseDoc
    key_id: str
    update: str  # added | same
    installer: str  # added | same


def _same_package(a: Path, b: Path, package_file: str) -> bool:
    return (a / "manifest.json").read_bytes() == (b / "manifest.json").read_bytes() and au.sha256_file(
        a / package_file
    ) == au.sha256_file(b / package_file)


def import_release(
    db: Session, settings: Settings, bundle: Path, username: str, expect_version: str | None = None
) -> ImportResult:
    """Checks an uploaded bundle completely, then stores it and registers its version. Raises ReleaseError.
    expect_version (the Orbit Signer's job, request 138): only a Windows release of exactly that version is stored."""
    keys = trusted_keys(settings)
    if not keys:
        raise ReleaseError(
            409,
            "no_trusted_key",
            "Orbit has no trusted update key yet. The operator publishes one agent version from the host PC first "
            "(Publish-OrbitAgentUpdate.ps1); that puts the public key on the Orbit server.",
        )
    try:
        zf = zipfile.ZipFile(bundle)
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise _refuse(
            "not_a_release",
            "This file is not an Orbit release bundle (Orbit-Release-<version>.zip from New-OrbitRelease.ps1).",
        ) from exc
    root = ensure_dirs(settings)
    staging = root / f".staging-{secrets.token_hex(8)}"
    try:
        with zf:
            members = check_members(zf)
            raw = _read_member(zf, members["release.json"])
            sig = _read_member(zf, members["release.sig"]).decode("utf-8", "replace")
            key = signer(keys, raw, sig)
            if key is None:
                raise _refuse(
                    "bad_signature",
                    "This release is not signed with the update key the PCs trust (release.sig does not match). "
                    "Orbit stored nothing. " + REBUILD,
                )
            doc = parse_release(raw)
            if expect_version is not None and (doc.version != expect_version or doc.platform != au.WINDOWS):
                raise ReleaseError(
                    409, "wrong_version", f"This is release {doc.version}, not {expect_version}. Orbit stored nothing."
                )
            package_file = au.package_name(doc.platform, doc.version)
            expected = {
                "release.json",
                "release.sig",
                "update/manifest.json",
                "update/manifest.sig",
                f"update/{package_file}",
                f"installer/{doc.installer_filename}",
            }
            if set(members) != expected:
                raise _refuse("wrong_files", f"The bundle's files are not the ones of release {doc.version}. {REBUILD}")
            _conflicts(db, settings, doc, raw)

            # The update package: unpacked by name into a staging folder, then checked like register_version does.
            pkg = staging / "packages" / doc.version
            pkg.mkdir(parents=True)
            for name in ("manifest.json", "manifest.sig", package_file):
                _copy_member(zf, members[f"update/{name}"], pkg / name)
            manifest_raw = (pkg / "manifest.json").read_bytes()
            manifest_key = signer(
                keys, manifest_raw, (pkg / "manifest.sig").read_text(encoding="utf-8", errors="replace")
            )
            if manifest_key is None:
                raise _refuse(
                    "bad_package", f"The update package is not signed with the update key the PCs trust. {REBUILD}"
                )
            try:
                info = au.read_package_dir(pkg, manifest_key, doc.platform)
            except au.PackageError as exc:
                detail = str(exc).replace(str(staging), "").replace(str(pkg), "")
                raise _refuse("bad_package", f"The update package was refused: {detail}. {REBUILD}") from exc
            if info.version != doc.version or info.manifest_sha256 != doc.manifest_sha256:
                raise _refuse("release_mismatch", f"The update package is not the one release.json names. {REBUILD}")

            # The installer zip.
            inst = staging / doc.installer_filename
            size, sha = _copy_member(zf, members[f"installer/{doc.installer_filename}"], inst)
            if size != doc.installer_size or sha != doc.installer_sha256:
                raise _refuse(
                    "installer_mismatch",
                    f"The installer zip does not match release.json (it was changed after signing). {REBUILD}",
                )
            if doc.platform == au.LINUX:
                inst_key = _linux_installer_key_id(inst, doc.version)
            else:
                inst_key = _installer_key_id(inst, doc.version)
            if all(k.key_id != inst_key for k in keys):
                raise _refuse(
                    "bad_installer",
                    "The installer zip gives new PCs an update key Orbit does not trust, so they would refuse every "
                    "update. " + REBUILD,
                )
            (staging / "release.json").write_bytes(raw)
            (staging / "release.sig").write_text(sig, encoding="utf-8")

        with _commit_lock:
            return _commit(db, settings, doc, raw, staging, manifest_key, key.key_id, username)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _commit(
    db: Session,
    settings: Settings,
    doc: ReleaseDoc,
    raw: bytes,
    staging: Path,
    manifest_key: au.PublicKey,
    key_id: str,
    username: str,
) -> ImportResult:
    """Moves the checked files into place (same file system: renames) and registers the version. Existing identical
    files stay; anything different was refused by _conflicts (checked again here, under the lock)."""
    _conflicts(db, settings, doc, raw)
    v = doc.version
    package_file = au.package_name(doc.platform, v)
    pkg_target = au.version_folder(packages_dir(settings), v, doc.platform)
    pkg_stage = staging / "packages" / v
    if pkg_target.is_dir():
        if not _same_package(pkg_target, pkg_stage, package_file):
            raise ReleaseError(
                409, "version_exists", f"An update package {v} with other content was already uploaded. {NEW_VERSION}"
            )
        update = "same"
    else:
        pkg_target.parent.mkdir(parents=True, exist_ok=True)  # packages/linux/ for the first Linux release
        os.replace(pkg_stage, pkg_target)
        update = "added"
    inst_target = installers_dir(settings) / doc.installer_filename
    if inst_target.is_file():
        installer = "same"
    else:
        os.replace(staging / doc.installer_filename, inst_target)
        installer = "added"
    # The release files last: a zip counts as signed only once its release.json is in place.
    rj, rs = release_paths(installers_dir(settings), v, doc.platform)
    release_added = False
    if not rj.is_file():
        os.replace(staging / "release.json", rj)
        release_added = True
    if not rs.is_file() or rs.read_bytes() != (staging / "release.sig").read_bytes():
        os.replace(staging / "release.sig", rs)
        release_added = True
    row = au.find_version(db, v, doc.platform)
    registered = False
    if row is None:
        try:
            row, registered = au.register_version(
                db, pkg_target, manifest_key, published_by=username, platform=doc.platform
            )
        except au.PackageError as exc:  # pragma: no cover - the same checks passed on the staged copy
            raise _refuse("bad_package", f"The update package was refused. {REBUILD}") from exc
    return ImportResult(
        version=v,
        created=update == "added" or installer == "added" or release_added or registered,
        registered=registered,
        row=row,
        doc=doc,
        key_id=key_id,
        update=update,
        installer=installer,
    )


def stored_release(settings: Settings, version: str, platform: str = au.WINDOWS) -> ReleaseDoc | None:
    """The release.json uploaded for a version (even when its zip is gone), unchecked; None when there is none."""
    rj, _ = release_paths(installers_dir(settings), version, platform)
    try:
        raw = rj.read_bytes() if rj.is_file() and rj.stat().st_size <= ai.MAX_RELEASE_JSON_BYTES else None
    except OSError:
        raw = None
    if raw is None:
        return None
    try:
        return parse_release(raw)
    except ReleaseError:
        return None


def uploaded_package(settings: Settings, version: str, platform: str = au.WINDOWS) -> bool:
    return (au.version_folder(packages_dir(settings), version, platform) / "manifest.json").is_file()


def free_space_ok(settings: Settings, size: int) -> bool:
    """Room for the upload and its unpacked copy (the copy is then renamed into place), plus a margin."""
    try:
        free = shutil.disk_usage(ensure_dirs(settings)).free
    except OSError:
        return True
    return 2 * size + FREE_SPACE_MARGIN <= free
