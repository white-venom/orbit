"""Signed, staged Orbit agent updates: package checks, rollout targeting, rate limits and demo data.

Trust model (docs/project/DECISIONS.md, "Agent auto-update"):
- The operator signs every package on the host PC with an RSA-3072 key that is DPAPI-protected there and
  never enters the repo or the VM. A PC verifies manifest.sig with the public key its installer put in
  C:\\Program Files\\Orbit, then the package hash and every file hash, before anything runs.
  This backend stores, targets and serves packages; it cannot make one a PC would accept.
- Packages reach the backend through the CLI (`python -m app.agent_update_cli`) that the publish script runs
  over SSH, or as a signed release bundle a super admin uploads on the dashboard (app/agent_releases.py). The
  upload is checked with the same trusted public key(s) as here and never signed by the server, so a stolen
  dashboard session can't add code a PC would run.
- Going back to an older version needs a separately signed rollback authorization with an expiry.
- Linux (platform "linux"): the same scheme for the Linux agent's own packages (product "orbit-agent-linux",
  orbit-agent-linux-<version>.tar.gz, <packages dir>/linux/<version>/), checked by agent/linux/updater/orbit_updater.py.
  A rollout only covers devices of its version's platform.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .linux import family_of, is_linux
from .models import AgentRollout, AgentUpdateStatus, AgentVersion, Device
from .timeutil import as_utc, parse_ts, utcnow

SIGNATURE_ALG = "RSA-PKCS1-SHA256"
MIN_KEY_BITS = 3072
PRODUCT = "orbit-agent"
MANIFEST_FORMAT = 1
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_PACKAGE_BYTES = 100 * 1024 * 1024
# Files every package must carry: the updater runs the new installer in -Upgrade mode.
REQUIRED_FILES = ("installer/Install-Orbit.ps1", "updater/updater.ps1", "VERSION")

# Platforms. The Linux agent (agent/linux) has its own signed packages and version line: product "orbit-agent-linux",
# orbit-agent-linux-<version>.tar.gz, published under <packages dir>/linux/<version>/ and served at
# /api/agent/files/linux/<version>/<name>. Same key, signature scheme and manifest format as Windows.
WINDOWS, LINUX = "windows", "linux"
PLATFORMS = (WINDOWS, LINUX)
LINUX_PRODUCT = "orbit-agent-linux"
# agent/linux/updater/orbit_updater.py runs the new package's install-orbit-linux.sh --upgrade.
LINUX_REQUIRED_FILES = ("install-orbit-linux.sh", "updater/orbit_updater.py", "VERSION")


def product_for(platform: str) -> str:
    return LINUX_PRODUCT if platform == LINUX else PRODUCT


def package_name(platform: str, version: str) -> str:
    return f"orbit-agent-linux-{version}.tar.gz" if platform == LINUX else f"orbit-agent-{version}.zip"


def required_files(platform: str) -> tuple[str, ...]:
    return LINUX_REQUIRED_FILES if platform == LINUX else REQUIRED_FILES


# Device types that run the Orbit agent: the same list as risk.AGENT_TYPES (a test keeps them equal). "shared_pc"
# was missing here, so a Shared PC could not be picked for a rollout ("Unknown devices with the Orbit agent").
AGENT_DEVICE_TYPES = ("pc", "server", "rdp_server", "shared_pc", "rdp_client")
TARGETS = ("devices", "branches", "rooms", "all")
FILES_PREFIX = "/api/agent/files"
CHECK_AFTER_SECONDS = 900
# The agent watchdog: if a PC's updater reaches Orbit but its Zabbix data is older than this, Orbit tells the
# updater to restart the Zabbix Agent 2 service (the 34-hour silence of 27-28 Sep). The updater reaching us proves
# the PC is on and can talk to Orbit, so stale Zabbix data means the Zabbix agent itself stopped sending.
ZABBIX_STALE_AFTER = timedelta(minutes=20)

_VERSION_RE = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,6})$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
# Package paths: forward slashes, no "..", no drive letters, a conservative character set.
_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$")
_KEY_CHARS_RE = re.compile(r"[^A-Za-z0-9._:-]")


class PackageError(Exception):
    """A package or rollback authorization that must not be registered."""


# ---------------------------------------------------------------------------------------------- versions


def parse_version(value: str | None) -> tuple[int, int, int] | None:
    m = _VERSION_RE.match(value or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def compare_versions(a: str, b: str) -> int:
    """-1 / 0 / 1 like a <=> b. Unparseable versions sort first."""
    pa, pb = parse_version(a) or (-1, -1, -1), parse_version(b) or (-1, -1, -1)
    return (pa > pb) - (pa < pb)


def sanitize_key(value: str) -> str:
    """The installer strips these characters from device_key in HostMetadata; match both spellings."""
    return _KEY_CHARS_RE.sub("", value)


def newest_version(*versions: str | None) -> str | None:
    """The newest of these agent versions ("1.2.3"); a value that doesn't parse loses to one that does, and the first
    non-empty value wins when none parses. None when all are empty."""
    best: str | None = None
    for v in versions:
        if not v:
            continue
        if best is None or (parse_version(v) is not None and compare_versions(v, best) > 0):
            best = v
    return best


def reported_versions(db: Session, device_ids: Iterable[int] | None = None) -> dict[int, str]:
    """device id -> the version the updater last reported (AgentUpdateStatus.reported_version)."""
    q = select(AgentUpdateStatus.device_id, AgentUpdateStatus.reported_version).where(
        AgentUpdateStatus.reported_version.is_not(None)
    )
    if device_ids is not None:
        ids = list(device_ids)
        if not ids:
            return {}
        q = q.where(AgentUpdateStatus.device_id.in_(ids))
    return {int(i): str(v) for i, v in db.execute(q).all() if v}


def agent_version_of(device: Device, reported: str | None) -> str | None:
    """The one rule for a device's Orbit agent version everywhere it is shown (device page, Agent updates, reports):
    the newest of the Zabbix inventory's agent_version and the updater's reported_version. Right after an update the
    updater reports the new version at once, while the inventory item still says the old one for a few minutes."""
    return newest_version(device.agent_version, reported)


def agent_version_for(db: Session, device: Device) -> str | None:
    """agent_version_of for one device (one small query)."""
    return agent_version_of(device, reported_versions(db, [device.id]).get(device.id))


# ---------------------------------------------------------------------------------------------- crypto


@dataclass(frozen=True)
class PublicKey:
    key_id: str
    key: rsa.RSAPublicKey


def _b64(value: Any, what: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise PackageError(f"{what} is missing")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PackageError(f"{what} is not valid base64") from exc


def key_id_for_modulus(modulus: bytes) -> str:
    """First 16 hex characters of SHA-256 over the big-endian modulus (no leading zero bytes).
    The PowerShell tools compute the same value from RSAParameters.Modulus."""
    return hashlib.sha256(modulus.lstrip(b"\x00")).hexdigest()[:16]


def load_public_key(text: str) -> PublicKey:
    """update-pubkey.txt: {"alg": "RSA-PKCS1-SHA256", "key_id": "...", "n": "<base64>", "e": "<base64>"}."""
    try:
        data = json.loads(text.lstrip("\ufeff"))
    except ValueError as exc:
        raise PackageError("The public key file is not JSON") from exc
    if not isinstance(data, dict) or data.get("alg") != SIGNATURE_ALG:
        raise PackageError(f"The public key must be {SIGNATURE_ALG}")
    n_bytes = _b64(data.get("n"), "Public key modulus")
    e_bytes = _b64(data.get("e"), "Public key exponent")
    n, e = int.from_bytes(n_bytes, "big"), int.from_bytes(e_bytes, "big")
    if n.bit_length() < MIN_KEY_BITS or e < 3 or e % 2 == 0:
        raise PackageError(f"The public key must be RSA with at least {MIN_KEY_BITS} bits")
    key_id = key_id_for_modulus(n_bytes)
    if data.get("key_id") and data["key_id"] != key_id:
        raise PackageError("The public key's key_id does not match its modulus")
    return PublicKey(key_id=key_id, key=rsa.RSAPublicNumbers(e, n).public_key())


def verify_signature(pub: PublicKey, data: bytes, sig_text: str) -> bool:
    """manifest.sig / rollback.sig: {"alg": "RSA-PKCS1-SHA256", "key_id": "...", "sig": "<base64>"} over the
    exact bytes of the signed file."""
    try:
        sig = json.loads(sig_text.lstrip("\ufeff"))
    except ValueError:
        return False
    if not isinstance(sig, dict) or sig.get("alg") != SIGNATURE_ALG or sig.get("key_id") != pub.key_id:
        return False
    try:
        raw = _b64(sig.get("sig"), "Signature")
        pub.key.verify(raw, data, padding.PKCS1v15(), hashes.SHA256())
    except (PackageError, InvalidSignature):
        return False
    return True


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------------------------- packages


@dataclass
class PackageInfo:
    version: str
    notes: str
    built_at: datetime | None
    file_count: int
    package_file: str
    package_sha256: str
    package_size: int
    manifest_sha256: str
    key_id: str
    min_installer_version: str
    source_commit: str | None


def _check_files(files: Any, platform: str = WINDOWS) -> int:
    if not isinstance(files, list) or not files:
        raise PackageError("The manifest lists no files")
    seen: set[str] = set()
    for f in files:
        if not isinstance(f, dict):
            raise PackageError("A manifest file entry is not an object")
        path, digest = f.get("path"), f.get("sha256")
        if not isinstance(path, str) or not _PATH_RE.match(path) or ".." in path.split("/"):
            raise PackageError(f"Unsafe file path in the manifest: {path!r}")
        if not isinstance(digest, str) or not _HEX64_RE.match(digest):
            raise PackageError(f"Bad SHA-256 for {path}")
        if path.lower() in seen:
            raise PackageError(f"File listed twice: {path}")
        seen.add(path.lower())
    missing = [p for p in required_files(platform) if p.lower() not in seen]
    if missing:
        raise PackageError(f"The package misses {', '.join(missing)}")
    return len(files)


def read_package_dir(folder: Path, pub: PublicKey, platform: str = WINDOWS) -> PackageInfo:
    """Checks a published folder exactly like a PC would (signature, package hash, file list). A Linux package
    (platform "linux") must say product "orbit-agent-linux" and carry orbit-agent-linux-<version>.tar.gz."""
    product = product_for(platform)
    manifest_path, sig_path = folder / "manifest.json", folder / "manifest.sig"
    if not manifest_path.is_file() or not sig_path.is_file():
        raise PackageError(f"{folder} needs manifest.json and manifest.sig")
    if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
        raise PackageError("manifest.json is too large")
    raw = manifest_path.read_bytes()
    if not verify_signature(pub, raw, sig_path.read_text(encoding="utf-8")):
        raise PackageError("manifest.sig does not match manifest.json and the Orbit public key")
    try:
        m = json.loads(raw.decode("utf-8-sig"))
    except ValueError as exc:
        raise PackageError("manifest.json is not valid JSON") from exc
    if not isinstance(m, dict) or m.get("format") != MANIFEST_FORMAT or m.get("product") != product:
        raise PackageError(f"manifest.json is not an {product} format {MANIFEST_FORMAT} manifest")
    version = str(m.get("version", ""))
    if parse_version(version) is None:
        raise PackageError(f"Bad version in the manifest: {version!r}")
    if folder.name != version:
        raise PackageError(f"The folder must be named after the version ({version}), not {folder.name}")
    min_inst = str(m.get("min_installer_version") or "0.2.0")
    if parse_version(min_inst) is None:
        raise PackageError(f"Bad min_installer_version: {min_inst!r}")
    package_file = package_name(platform, version)
    if m.get("package") != package_file:
        raise PackageError(f"The manifest must name the package {package_file}")
    zip_path = folder / package_file
    if not zip_path.is_file():
        raise PackageError(f"{package_file} is missing")
    size = zip_path.stat().st_size
    if size > MAX_PACKAGE_BYTES or size != m.get("package_size"):
        raise PackageError("The package size does not match the manifest")
    digest = sha256_file(zip_path)
    if digest != str(m.get("package_sha256", "")).lower():
        raise PackageError("The package SHA-256 does not match the manifest")
    count = _check_files(m.get("files"), platform)
    commit = m.get("source_commit")
    return PackageInfo(
        version=version,
        notes=str(m.get("notes") or "")[:4000],
        built_at=parse_ts(str(m.get("created_at") or "")),
        file_count=count,
        package_file=package_file,
        package_sha256=digest,
        package_size=size,
        manifest_sha256=hashlib.sha256(raw).hexdigest(),
        key_id=pub.key_id,
        min_installer_version=min_inst,
        source_commit=str(commit)[:64] if commit else None,
    )


def read_rollback(
    folder: Path, pub: PublicKey, manifest_sha256: str, platform: str = WINDOWS
) -> tuple[datetime, datetime]:
    """rollback.json: {"format":1, "kind":"rollback", "product", "version", "manifest_sha256", "issued_at",
    "expires_at"}, signed like the manifest. Returns (issued_at, expires_at)."""
    doc_path, sig_path = folder / "rollback.json", folder / "rollback.sig"
    if not doc_path.is_file() or not sig_path.is_file():
        raise PackageError(f"{folder} needs rollback.json and rollback.sig")
    raw = doc_path.read_bytes()
    if len(raw) > 64 * 1024 or not verify_signature(pub, raw, sig_path.read_text(encoding="utf-8")):
        raise PackageError("rollback.sig does not match rollback.json and the Orbit public key")
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except ValueError as exc:
        raise PackageError("rollback.json is not valid JSON") from exc
    if not isinstance(doc, dict) or doc.get("kind") != "rollback" or doc.get("product") != product_for(platform):
        raise PackageError("rollback.json is not a rollback authorization")
    if doc.get("version") != folder.name or doc.get("manifest_sha256") != manifest_sha256:
        raise PackageError("rollback.json is for another version or package")
    issued, expires = parse_ts(str(doc.get("issued_at") or "")), parse_ts(str(doc.get("expires_at") or ""))
    if issued is None or expires is None or expires <= issued or expires - issued > timedelta(days=31):
        raise PackageError("rollback.json needs issued_at < expires_at, at most 31 days apart")
    return issued, expires


def version_folder(packages_dir: str | Path, version: str, platform: str = WINDOWS) -> Path:
    """<dir>/<version> (Windows) or <dir>/linux/<version> (the Linux agent's packages)."""
    return Path(packages_dir) / LINUX / version if platform == LINUX else Path(packages_dir) / version


# Package folders: the host-published one (read-only, ORBIT_AGENT_PACKAGES_DIR) first, then the packages of uploaded
# release bundles (<ORBIT_AGENT_RELEASES_DIR>/packages). One path or a list of them.
PackageDirs = str | Path | Sequence[str | Path]


def package_dirs(settings: Any) -> list[Path]:
    return [Path(settings.agent_packages_dir), Path(settings.agent_releases_dir) / "packages"]


def _dirs(dirs: PackageDirs) -> list[Path]:
    return [Path(dirs)] if isinstance(dirs, (str, Path)) else [Path(d) for d in dirs]


def find_file(dirs: PackageDirs, version: str, name: str, platform: str = WINDOWS) -> Path | None:
    """<dir>/<version>/<name> in the first folder that has it (never a path outside that version folder)."""
    for d in _dirs(dirs):
        root = version_folder(d, version, platform).resolve()
        path = (root / name).resolve()
        if path.parent == root and path.is_file():
            return path
    return None


def find_version(db: Session, version: str, platform: str = WINDOWS) -> AgentVersion | None:
    return db.scalar(select(AgentVersion).where(AgentVersion.version == version, AgentVersion.platform == platform))


def register_version(
    db: Session, folder: Path, pub: PublicKey, published_by: str = "", platform: str = WINDOWS
) -> tuple[AgentVersion, bool]:
    """Registers a checked package. Versions are immutable: the same version with other content is refused.
    Returns (row, created)."""
    info = read_package_dir(folder, pub, platform)
    row = find_version(db, info.version, platform)
    if row is not None:
        if row.package_sha256 != info.package_sha256 or row.manifest_sha256 != info.manifest_sha256:
            raise PackageError(
                f"Version {info.version} is already published with other content. "
                f"Raise {'agent/linux/VERSION' if platform == LINUX else 'agent/VERSION'} and publish again."
            )
        return row, False
    row = AgentVersion(
        platform=platform,
        version=info.version,
        built_at=info.built_at,
        published_by=published_by[:64],
        notes=info.notes,
        file_count=info.file_count,
        package_file=info.package_file,
        package_sha256=info.package_sha256,
        package_size=info.package_size,
        manifest_sha256=info.manifest_sha256,
        key_id=info.key_id,
        min_installer_version=info.min_installer_version,
        source_commit=info.source_commit,
    )
    db.add(row)
    db.commit()
    return row, True


def register_rollback(db: Session, folder: Path, pub: PublicKey, platform: str = WINDOWS) -> AgentVersion:
    row = find_version(db, folder.name, platform)
    if row is None:
        raise PackageError(f"Version {folder.name} is not published")
    issued, expires = read_rollback(folder, pub, row.manifest_sha256, platform)
    row.rollback_issued_at, row.rollback_expires_at = issued, expires
    db.commit()
    return row


def rollback_valid(v: AgentVersion, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return v.rollback_expires_at is not None and as_utc(v.rollback_expires_at) > now


def files_present(packages_dir: PackageDirs, v: AgentVersion, rollback: bool = False) -> bool:
    names = ["manifest.json", "manifest.sig", v.package_file]
    if rollback:
        names += ["rollback.json", "rollback.sig"]
    return all(find_file(packages_dir, v.version, n, v.platform or WINDOWS) is not None for n in names)


def file_urls(v: AgentVersion, rollback: bool) -> dict[str, str | None]:
    base = f"{FILES_PREFIX}/linux/{v.version}" if v.platform == LINUX else f"{FILES_PREFIX}/{v.version}"
    return {
        "manifest_url": f"{base}/manifest.json",
        "signature_url": f"{base}/manifest.sig",
        "package_url": f"{base}/{v.package_file}",
        "rollback_url": f"{base}/rollback.json" if rollback else None,
        "rollback_signature_url": f"{base}/rollback.sig" if rollback else None,
    }


# ---------------------------------------------------------------------------------------------- targeting


def bucket(rollout_id: int, device_key: str) -> int:
    """Stable 0..99 per rollout and device: raising the percentage only adds devices."""
    return int(hashlib.sha256(f"{rollout_id}:{device_key}".encode()).hexdigest()[:8], 16) % 100


def device_platform(device: Device) -> str:
    """linux for a device with the Orbit Linux agent (app/linux.py), else windows."""
    return LINUX if is_linux(device) else WINDOWS


def check_platform(device: Device, claimed: str | None) -> str | None:
    """The platform an agent's check is answered for: the device's own (Device.os) when Orbit knows it, else what the
    agent says (the Linux updater sends platform=linux; Windows updaters send nothing), else windows. None when the
    agent says another platform than the device has: then nothing is offered."""
    known = family_of(device)
    if claimed and known and claimed != known:
        return None
    return known or claimed or WINDOWS


def rollout_matches(r: AgentRollout, device: Device, platform: str | None = None) -> bool:
    # A rollout covers only devices of its version's platform: a Linux package never goes to a Windows PC (and the
    # other way round), even for "all devices". platform: the device's platform when the caller knows it better.
    if (r.version.platform or WINDOWS) != (platform or device_platform(device)):
        return False
    ids = set(r.target_ids or [])
    if r.target == "devices":
        return device.id in ids  # picked by hand: always 100 %
    if r.target == "all":
        hit = True
    elif r.target == "branches":
        hit = device.room is not None and device.room.branch_id in ids
    elif r.target == "rooms":
        hit = device.room_id in ids
    else:
        return False
    return hit and (r.percent >= 100 or bucket(r.id, device.device_key) < r.percent)


AUTO_USER = "Automatic updates"  # created_by / audit name of the rollouts the automatic runs make (app/agent_auto.py)


def rollout_rank(r: AgentRollout, first_ids: dict[int, int] | None = None) -> tuple[datetime, int, int]:
    """Newest first by this key. A manual rollout counts from when it was made; a rollout an automatic run made counts
    from when that run started (its first row), so a manual rollout made after the run started wins over every stage
    of it (T1b: "manual rollouts win"), and a newer version's run wins over older decisions like any newer rollout.
    Within one second the row ids decide (a later stage's row keeps its run's place). first_ids: run id -> the id of
    the run's first rollout row."""
    run = r.auto_run
    if run is None or r.auto_run_id is None:
        return as_utc(r.created_at), r.id, r.id
    first = (first_ids or {}).get(r.auto_run_id, r.id)
    return as_utc(run.started_at), first, r.id


def load_rollouts(db: Session) -> list[AgentRollout]:
    rows = list(
        db.scalars(
            select(AgentRollout)
            .options(joinedload(AgentRollout.version), joinedload(AgentRollout.auto_run))
            .order_by(AgentRollout.id.desc())
        )
    )
    first_ids: dict[int, int] = {}
    for r in rows:
        if r.auto_run_id is not None:
            first_ids[r.auto_run_id] = min(first_ids.get(r.auto_run_id, r.id), r.id)
    rows.sort(key=lambda r: rollout_rank(r, first_ids), reverse=True)
    return rows


def governing_rollout(
    rollouts: Sequence[AgentRollout], device: Device, platform: str | None = None
) -> AgentRollout | None:
    """The newest rollout that matches the device. A paused one still governs (the device waits)."""
    for r in rollouts:
        if rollout_matches(r, device, platform):
            return r
    return None


@dataclass
class Offer:
    update: bool
    reason: str | None
    version: str | None = None
    kind: str | None = None  # upgrade | rollback


MARKET_HOURS_SETTING = "agent.market_hours_guard"
# T12: the first Windows agent version that runs the Zabbix agent as the service "OrbitMonitor" (the lead sets it to the
# release T12 ships in). A PC on it or newer is never offered a rollback below it (decide_offer).
SERVICE_RENAME_AGENT = "0.6.0"


def market_holds(db: Session, now: datetime) -> Callable[[Device], str | None]:
    """device -> why it gets no agent update now (None = it may update). Trading PCs (a category "protected during
    market hours", or an address on a trading network: power.on_trading_network, the rule every market-hours guard
    uses) update only outside market hours (the segments the office trades, MCX's winter close included), for manual
    and automatic rollouts alike. agent.market_hours_guard = False switches it off. An update never restarts a PC, but
    it restarts the Orbit services and the tray icon for a moment. The facts are read once per call."""
    from . import power
    from .app_settings import get_setting
    from .net_purpose import load_index

    if not get_setting(db, MARKET_HOURS_SETTING):
        return lambda _d: None
    market = power.market_open_now(db, now)
    if market is None:
        return lambda _d: None
    index = load_index(db)
    segs, end = market
    text = f"Trading PC: it updates after the market closes ({', '.join(segs)} open until {end} IST)"
    return lambda d: text if power.on_trading_network(d, index) else None


def market_hold(db: Session, device: Device, now: datetime) -> str | None:
    return market_holds(db, now)(device)


# Request 146 ("Update to latest" on the device page): the admin typed "update" for ONE PC, so that PC skips the
# market-hours hold until the entry ends (a device id -> the ISO time it ends, in the setting agent.hold_override). Only
# app/update_to_latest.py writes it; _offer_for (routers/agent_updates.py) reads it.
HOLD_OVERRIDE_SETTING = "agent.hold_override"


def _overrides(db: Session) -> dict[str, str]:
    from .app_settings import get_setting

    value = get_setting(db, HOLD_OVERRIDE_SETTING)
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def hold_overridden(db: Session, device: Device, now: datetime) -> bool:
    ends = parse_ts(_overrides(db).get(str(device.id)))
    return ends is not None and as_utc(ends) > now


def set_hold_override(db: Session, device_id: int, until: datetime | None, now: datetime) -> None:
    """Starts (until) or removes (None) the override for one device; entries that ended are dropped. Not committed."""
    from .app_settings import set_setting
    from .timeutil import iso

    live = {k: v for k, v in _overrides(db).items() if (e := parse_ts(v)) is not None and as_utc(e) > now}
    if until is None:
        live.pop(str(device_id), None)
    else:
        live[str(device_id)] = iso(until)
    set_setting(db, HOLD_OVERRIDE_SETTING, live, None)


def decide_offer(rollout: AgentRollout | None, current: str, now: datetime, packages_dir: PackageDirs) -> Offer:
    if rollout is None:
        return Offer(False, "no_rollout")
    v = rollout.version
    if rollout.paused:
        return Offer(False, "paused", v.version)
    cmp = compare_versions(v.version, current)
    if cmp == 0:
        return Offer(False, "up_to_date", v.version)
    kind = "upgrade"
    if cmp < 0:
        if rollout.kind != "rollback":
            return Offer(False, "newer_installed", v.version)
        if not rollback_valid(v, now):
            return Offer(False, "rollback_not_signed", v.version)
        if (
            (v.platform or WINDOWS) == WINDOWS
            and compare_versions(current, SERVICE_RENAME_AGENT) >= 0
            and compare_versions(v.version, SERVICE_RENAME_AGENT) < 0
        ):
            # T12 (audit F9): an installer older than the service rename looks for "Zabbix Agent 2", which a renamed PC
            # no longer has (it runs OrbitMonitor), so its -Upgrade would fail. Never offered; reinstall by hand.
            return Offer(False, "rollback_below_rename", v.version)
        kind = "rollback"
    if not files_present(packages_dir, v, rollback=kind == "rollback"):
        return Offer(False, "package_missing", v.version)
    return Offer(True, None, v.version, kind)


def _agent_device_rows(db: Session) -> list[Device]:
    return list(
        db.scalars(
            select(Device)
            .options(joinedload(Device.room))
            .where(
                Device.discovered_by == "agent",
                Device.type.in_(AGENT_DEVICE_TYPES),
                Device.state != "retired",
            )
            .order_by(Device.hostname)
        )
    )


def agent_devices(db: Session) -> list[Device]:
    """The devices the Windows agent updates reach. Linux devices are listed apart (linux_agent_devices): their
    agent has its own version line and its own signed packages (platform "linux")."""
    return [d for d in _agent_device_rows(db) if not is_linux(d)]


def linux_agent_devices(db: Session) -> list[Device]:
    """Devices with the Orbit Linux agent. Its versions are a line of their own (0.1.x), not comparable with the
    Windows releases, so the Agent updates page lists them apart and no Windows rollout ever covers them. Linux
    agents with the updater (agent/linux/updater) take Linux rollouts; older ones are updated by running a newer
    install-orbit-linux.sh (app/linux.py AGENT_UPDATE_REASON)."""
    return [d for d in _agent_device_rows(db) if is_linux(d)]


def platform_devices(db: Session, platform: str) -> list[Device]:
    return linux_agent_devices(db) if platform == LINUX else agent_devices(db)


def zabbix_stale(device: Device, now: datetime | None = None) -> bool:
    """True when this device's last Zabbix data is older than ZABBIX_STALE_AFTER (the updater is reaching Orbit
    right now, so the PC is on: the Zabbix agent has stopped sending). A device that has never been seen is not
    flagged, so a fresh install is left alone while the Zabbix agent starts up."""
    if device.last_seen_at is None:
        return False
    now = now or utcnow()
    return (now - as_utc(device.last_seen_at)) > ZABBIX_STALE_AFTER


def find_device(db: Session, device_key: str) -> Device | None:
    d = db.scalar(select(Device).where(Device.device_key == device_key, Device.state != "retired"))
    if d is not None:
        return d
    wanted = sanitize_key(device_key)
    if not wanted:
        return None
    for cand in _agent_device_rows(db):  # Windows and Linux agents
        if sanitize_key(cand.device_key) == wanted:
            return cand
    return None


# Device states on the admin page, in the order the page lists them.
DEVICE_STATES = (
    "identity_mismatch",
    "rejected",
    "failed",
    "updating",
    "pending",
    "paused",
    "updated",
    "no_rollout",
    "not_checking_in",
)


def device_state(
    row: AgentUpdateStatus | None, rollout: AgentRollout | None, current: str | None
) -> tuple[str, str | None]:
    """(state, target_version) for the admin table."""
    target = rollout.version.version if rollout is not None else None
    # A mismatch is shown even when no check ever got through (O145, PRIYANSHU-IT 29 Oct 2026: it showed as "not
    # checking in", so the Reset identity button never appeared).
    if (
        row is not None
        and row.identity_mismatch_at is not None
        and (row.last_check_at is None or as_utc(row.identity_mismatch_at) >= as_utc(row.last_check_at))
    ):
        return "identity_mismatch", target
    if row is None or row.last_check_at is None:
        return "not_checking_in", target
    if rollout is None:
        return "no_rollout", None
    if current is not None and compare_versions(current, target or "") == 0:
        return "updated", target
    if rollout.paused:
        return "paused", target
    if rollout.kind == "update" and current is not None and compare_versions(current, target or "") > 0:
        return "updated", target  # already newer; an update rollout never takes a PC back
    if row.target_version == target and row.status in ("failed", "rejected"):
        return row.status, target
    if row.target_version == target and row.status == "started":
        return "updating", target
    return "pending", target


ROLLOUT_STATES = ("active", "paused", "finished", "superseded")


def rollout_state(paused: bool, matched: int, governed: int, updated: int) -> str:
    """The Rollouts table's status. superseded: it covers devices, but newer rollouts decide for every one of them
    (nothing left to pause or resume); finished: every device it decides for runs its version; paused; else active.
    A finished rollout to branches, rooms or everyone becomes active again when a new device joins its target."""
    if matched > 0 and governed == 0:
        return "superseded"
    if paused:
        return "paused"
    if governed > 0 and updated == governed:
        return "finished"
    return "active"


def target_labels(r: AgentRollout, names: dict[str, dict[int, str]]) -> list[str]:
    if r.target == "all":
        return ["All devices"]
    table = names.get(r.target, {})
    return [table.get(i, f"#{i}") for i in r.target_ids or []]


# ---------------------------------------------------------------------------------------------- rate limits


class RateLimiter:
    """Sliding-window counters in memory. Behind VirtualBox NAT every PC has the same source IP, so limits
    are per device key plus one global cap, never per IP."""

    def __init__(self, max_keys: int = 20000) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def hit(self, key: str, limit: int, window_seconds: float) -> int:
        """Records one hit. Returns 0 when allowed, else the seconds to wait."""
        now = time.monotonic()
        with self._lock:
            q = self._hits.get(key)
            if q is None:
                if len(self._hits) >= self._max_keys:
                    self._prune(now, window_seconds)
                q = self._hits.setdefault(key, deque())
            while q and now - q[0] >= window_seconds:
                q.popleft()
            if len(q) >= limit:
                return max(1, int(window_seconds - (now - q[0])) + 1)
            q.append(now)
            return 0

    def _prune(self, now: float, window_seconds: float) -> None:
        for k in [k for k, q in self._hits.items() if not q or now - q[-1] >= window_seconds]:
            del self._hits[k]
        if len(self._hits) >= self._max_keys:  # still full: drop the oldest half
            for k in list(self._hits)[: self._max_keys // 2]:
                del self._hits[k]


# Limits (agents check every 15 minutes, plus once after start-up).
CHECK_LIMIT = (6, 600.0)  # per device key: 6 checks in 10 minutes
REPORT_LIMIT = (20, 600.0)  # per device key
# GET /api/agent/latest (the session helpers' read-only question, no identity): its own per-key bucket and its own
# global bucket, so nobody can use up the updater's CHECK_LIMIT or the shared GLOBAL_LIMIT with it. The helpers of one
# PC share one check every 15 minutes (agent 0.3.1+).
LATEST_LIMIT = (10, 600.0)  # per device key
LATEST_GLOBAL_LIMIT = (300, 60.0)  # all /latest calls together
GLOBAL_LIMIT = (1200, 60.0)  # all agent calls together


# ---------------------------------------------------------------------------------------------- demo data


def _demo_hash(text: str) -> str:
    return hashlib.sha256(f"orbit-demo:{text}".encode()).hexdigest()


def seed_demo(db: Session, devices: Iterable[Device] | None = None) -> None:
    """Demo mode only: two published versions (no files), a rollout of 0.2.0 to three test PCs and
    status rows, so the Agent updates page has something to show. Runs once (no versions yet)."""
    if db.scalar(select(AgentVersion.id).limit(1)) is not None:
        return
    now = utcnow()
    v1 = AgentVersion(
        version="0.1.0",
        built_at=now - timedelta(days=9, hours=2),
        published_at=now - timedelta(days=9),
        published_by="operator",
        notes="First release: collectors, session helper, Zabbix config and installer.",
        file_count=19,
        package_file="orbit-agent-0.1.0.zip",
        package_sha256=_demo_hash("0.1.0-zip"),
        package_size=118_204,
        manifest_sha256=_demo_hash("0.1.0-manifest"),
        key_id="demo0000demo0000",
        min_installer_version="0.1.0",
        rollback_issued_at=now - timedelta(hours=6),
        rollback_expires_at=now + timedelta(days=7),
        demo=True,
    )
    v2 = AgentVersion(
        version="0.2.0",
        built_at=now - timedelta(days=1, hours=3),
        published_at=now - timedelta(days=1, hours=2),
        published_by="operator",
        notes="Signed automatic updates: the Orbit Agent Update task checks every 15 minutes.",
        file_count=21,
        package_file="orbit-agent-0.2.0.zip",
        package_sha256=_demo_hash("0.2.0-zip"),
        package_size=131_877,
        manifest_sha256=_demo_hash("0.2.0-manifest"),
        key_id="demo0000demo0000",
        min_installer_version="0.2.0",
        demo=True,
    )
    db.add_all([v1, v2])
    db.flush()
    fleet = list(devices) if devices is not None else agent_devices(db)
    pcs = [d for d in fleet if d.type == "pc" and d.state == "approved"]
    tests = pcs[:3]
    if tests:
        db.add(
            AgentRollout(
                version_id=v2.id,
                kind="update",
                target="devices",
                target_ids=[d.id for d in tests],
                percent=100,
                created_at=now - timedelta(days=1),
                updated_at=now - timedelta(days=1),
                created_by="admin",
            )
        )
    for i, d in enumerate(fleet):
        if i % 12 == 11:
            d.agent_version = "0.1.0"
            continue  # an older agent without the updater: never checks in
        version, status, error = "0.1.0", None, None
        if d in tests:
            if d is tests[-1] and len(tests) > 2:
                status = "failed"
                error = "Install-Orbit.ps1 -Upgrade exited with 1: Zabbix Agent 2 did not start (see install.log)"
            else:
                version, status = "0.2.0", "updated"
        d.agent_version = version
        db.add(
            AgentUpdateStatus(
                device_id=d.id,
                reported_version=version,
                target_version="0.2.0" if d in tests else None,
                status=status,
                error=error,
                last_check_at=now - timedelta(minutes=(i * 7) % 15 + 1),
                last_report_at=now - timedelta(hours=20) if status else None,
                last_ip=d.primary_ip or "",
                checks=40 + i,
            )
        )
    db.commit()
