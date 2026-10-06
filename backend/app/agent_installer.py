"""The agent installer zip for new PCs, offered on the dashboard ("Install agent").

Two places hold installer zips, and every reader looks in both (host-published first):
- ORBIT_AGENT_INSTALLER_DIR (read-only here): the operator builds Orbit-Agent-Installer-<version>.zip on the host PC
  (infra/tools/New-OrbitInstallerZip.ps1) and copies it in over SSH with -Upload.
- <ORBIT_AGENT_RELEASES_DIR>/installers: installer zips from signed release bundles uploaded on the dashboard
  (app/agent_releases.py), each next to its signed Orbit-Agent-Installer-<version>.release.json / .release.sig.
The version offered for new installs is the super admin's choice (setting `agent.installer_version`), else the newest;
older ones stay downloadable for links made before. Nothing is ever deleted here.

Who may download it (the zip holds the MeshCentral agent, which enrolls a PC into the Orbit device group):
- a signed-in user with `devices.install`, or
- anyone with a 1-hour link that such a user made: a signed token (own key per purpose, see
  security.make_purpose_token) bound to one zip version, so the person at the PC needs no dashboard login.
Errors never show the folder or file paths.

Linux devices (app/linux.py) install from Orbit-Agent-Linux-<version>.tar.gz (infra/tools/New-OrbitLinuxInstaller.ps1
builds it with the CA and the Zabbix key and copies it into the same host folder with -Upload). The same folders,
rights, links (the token then carries "os": "linux") and rate limits apply; the newest version is offered (no signed
release and no "chosen version" for it yet).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from .agent_updates import parse_version
from .app_settings import get_setting
from .config import Settings
from .security import TokenExpiredError, make_purpose_token, read_purpose_token

FILENAME_RE = re.compile(r"^Orbit-Agent-Installer-(\d{1,4}\.\d{1,4}\.\d{1,6})\.zip$")
LINUX_FILENAME_RE = re.compile(r"^Orbit-Agent-Linux-(\d{1,4}\.\d{1,4}\.\d{1,6})\.tar\.gz$")
LINUX = "linux"
MAX_INSTALLER_BYTES = 200 * 1024 * 1024
MAX_RELEASE_JSON_BYTES = 64 * 1024
MAX_RELEASE_SIG_BYTES = 16 * 1024
# Where installer zips come from (InstallerFile.source).
HOST, UPLOADED = "host", "uploaded"
LINK_PURPOSE = "agent-installer"
LINK_TTL = timedelta(hours=1)
# Rate limits (in memory; per link, per user and for all installer downloads together). Never per IP: behind the
# VirtualBox NAT every PC has the same source address.
LINK_DOWNLOADS = (10, 3600.0)  # downloads per link
USER_LIMIT = (30, 600.0)  # dashboard downloads + links made, per user
GLOBAL_LIMIT = (120, 600.0)  # every installer download together

NO_INSTALLER = (
    "No installer zip is on the Orbit server yet. A super admin uploads a signed release in Admin > Agent updates "
    "(built on the host PC with New-OrbitRelease.ps1), or the operator copies one with "
    "New-OrbitInstallerZip.ps1 -Upload."
)
NO_LINUX_INSTALLER = (
    "No Linux installer is on the Orbit server yet. On the host PC the operator builds "
    "Orbit-Agent-Linux-<version>.tar.gz and copies it in with infra\\tools\\New-OrbitLinuxInstaller.ps1 -Upload."
)


@dataclass(frozen=True)
class InstallerFile:
    version: str
    filename: str
    path: Path
    size_bytes: int
    sha256: str
    built_at: datetime  # the file's modification time (the upload keeps the build time)
    source: str = HOST  # host (New-OrbitInstallerZip.ps1 -Upload) | uploaded (a release bundle on the dashboard)
    # The signed release file whose installer entry (name, size, SHA-256) matches this zip, when there is one.
    # Orbit Setup refuses a zip without it; the dashboard's manual download still works.
    release_json: Path | None = None
    release_sig: Path | None = None

    @property
    def has_release(self) -> bool:
        return self.release_json is not None and self.release_sig is not None


Folders = str | Path | Sequence[tuple[str | Path, str]]


def installer_dirs(settings: Settings) -> list[tuple[str | Path, str]]:
    """Where installer zips are, in the order they are looked at: host-published first, then uploaded releases."""
    return [(settings.agent_installer_dir, HOST), (Path(settings.agent_releases_dir) / "installers", UPLOADED)]


def _folders(folders: Folders) -> list[tuple[Path, str]]:
    if isinstance(folders, (str, Path)):
        return [(Path(folders), HOST)]
    return [(Path(p), source) for p, source in folders]


def release_paths(folder: Path, version: str) -> tuple[Path, Path]:
    """Orbit-Agent-Installer-<v>.release.json / .release.sig next to the zip."""
    base = f"Orbit-Agent-Installer-{version}"
    return folder / f"{base}.release.json", folder / f"{base}.release.sig"


def release_installer_entry(path: Path) -> tuple[str, int, str] | None:
    """(filename, size, sha256) of the installer a release.json names; None when the file is missing or not a
    release. The signature is not checked here (agent_releases.verify_release and Orbit Setup do that)."""
    try:
        if path.stat().st_size > MAX_RELEASE_JSON_BYTES:
            return None
        doc = json.loads(path.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError):
        return None
    inst = doc.get("installer") if isinstance(doc, dict) else None
    if not isinstance(inst, dict):
        return None
    name, size, sha = inst.get("filename"), inst.get("size"), inst.get("sha256")
    if not isinstance(name, str) or not isinstance(size, int) or not isinstance(sha, str):
        return None
    return name, size, sha.lower()


_hash_cache: dict[tuple[str, int, int], str] = {}
_hash_lock = threading.Lock()


def _sha256(path: Path, size: int, mtime_ns: int) -> str:
    """SHA-256 of the zip, cached per (path, size, mtime) so each 18 MB file is hashed once per upload."""
    key = (str(path), size, mtime_ns)
    with _hash_lock:
        known = _hash_cache.get(key)
    if known is not None:
        return known
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    with _hash_lock:
        # Every installer version is kept (both folders, plus Orbit Setup EXEs): room for all of them, so a page
        # load never hashes the zips again.
        if len(_hash_cache) > 1024:
            _hash_cache.clear()
        _hash_cache[key] = digest
    return digest


def sha256_of(path: Path) -> str:
    st = path.stat()
    return _sha256(path, st.st_size, st.st_mtime_ns)


def _scan(root: Path, source: str, pattern: re.Pattern[str] = FILENAME_RE) -> list[InstallerFile]:
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    found: list[InstallerFile] = []
    for p in entries:
        m = pattern.match(p.name)
        if m is None or parse_version(m.group(1)) is None:
            continue
        try:
            if not p.is_file():
                continue
            st = p.stat()
            if st.st_size <= 0 or st.st_size > MAX_INSTALLER_BYTES:
                continue
            found.append(
                InstallerFile(
                    version=m.group(1),
                    filename=p.name,
                    path=p,
                    size_bytes=st.st_size,
                    sha256=_sha256(p, st.st_size, st.st_mtime_ns),
                    built_at=datetime.fromtimestamp(st.st_mtime, UTC).replace(microsecond=0),
                    source=source,
                )
            )
        except OSError:
            continue
    return found


def _with_release(f: InstallerFile, roots: list[Path]) -> InstallerFile:
    """The zip with the release file that names exactly it (its own folder first), if any."""
    own = f.path.parent
    for root in [own, *[r for r in roots if r != own]]:
        rj, rs = release_paths(root, f.version)
        if rj.is_file() and rs.is_file() and release_installer_entry(rj) == (f.filename, f.size_bytes, f.sha256):
            return replace(f, release_json=rj, release_sig=rs)
    return f


def list_installers(folders: Folders) -> list[InstallerFile]:
    """Every usable installer zip, newest version first, one per version. With several folders (host-published
    first, then uploaded releases) the first copy with a matching signed release file wins, else the first copy.
    A missing folder = none."""
    dirs = _folders(folders)
    roots = [p for p, _ in dirs]
    by_ver: dict[str, list[InstallerFile]] = {}
    for root, source in dirs:
        for f in _scan(root, source):
            by_ver.setdefault(f.version, []).append(_with_release(f, roots))
    chosen = [next((c for c in copies if c.has_release), copies[0]) for copies in by_ver.values()]
    chosen.sort(key=lambda f: parse_version(f.version) or (0, 0, 0), reverse=True)
    return chosen


def latest(folders: Folders) -> InstallerFile | None:
    files = list_installers(folders)
    return files[0] if files else None


def by_version(folders: Folders, version: str) -> InstallerFile | None:
    return next((f for f in list_installers(folders) if f.version == version), None)


# ---------------------------------------------------------------------------------------------- Linux tarballs


def list_linux_installers(folders: Folders) -> list[InstallerFile]:
    """Every usable Orbit-Agent-Linux-<version>.tar.gz, newest version first, one per version (the first folder
    wins: host-published before uploaded). A missing folder = none."""
    by_ver: dict[str, InstallerFile] = {}
    for root, source in _folders(folders):
        for f in _scan(root, source, LINUX_FILENAME_RE):
            by_ver.setdefault(f.version, f)
    return sorted(by_ver.values(), key=lambda f: parse_version(f.version) or (0, 0, 0), reverse=True)


def latest_linux(folders: Folders) -> InstallerFile | None:
    files = list_linux_installers(folders)
    return files[0] if files else None


def linux_by_version(folders: Folders, version: str) -> InstallerFile | None:
    return next((f for f in list_linux_installers(folders) if f.version == version), None)


def is_linux_file(f: InstallerFile) -> bool:
    return LINUX_FILENAME_RE.match(f.filename) is not None


# ---------------------------------------------------------------------------------------------- new installs

INSTALLER_VERSION_KEY = "agent.installer_version"


@dataclass(frozen=True)
class Choice:
    """The installer new installs get now: `file` (None = no zip at all), the super admin's setting ("" = the
    newest) and a plain-English warning when the chosen version's zip is gone (new installs then get the newest)."""

    file: InstallerFile | None
    setting: str
    warning: str | None


def installer_setting(db: Session) -> str:
    value = get_setting(db, INSTALLER_VERSION_KEY)
    return value if isinstance(value, str) and parse_version(value) is not None else ""


def chosen(db: Session, settings: Settings) -> Choice:
    """What "Install agent", new 1-hour links and Orbit Setup offer now."""
    return choose(list_installers(installer_dirs(settings)), installer_setting(db))


def choose(files: list[InstallerFile], setting: str) -> Choice:
    newest = files[0] if files else None
    if not setting:
        return Choice(newest, "", None)
    picked = next((f for f in files if f.version == setting), None)
    if picked is not None:
        return Choice(picked, setting, None)
    fallback = f"New installs get the newest one ({newest.version}) until you choose again." if newest else ""
    return Choice(
        newest,
        setting,
        f"The installer {setting} chosen for new installs is no longer on the Orbit server. {fallback}".strip(),
    )


# ---------------------------------------------------------------------------------------------- 1-hour links


def make_link_token(
    settings: Settings, f: InstallerFile, user_id: int, device_id: int | None, now: datetime, link_id: str
) -> str:
    claims: dict[str, Any] = {"ver": f.version, "sub": str(user_id), "jti": link_id}
    if device_id is not None:
        claims["dev"] = device_id
    if is_linux_file(f):
        claims["os"] = LINUX  # the link serves the Linux tarball of that version
    return make_purpose_token(settings, LINK_PURPOSE, claims, LINK_TTL, now)


class LinkError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def read_link_token(settings: Settings, token: str) -> dict[str, Any]:
    """The claims of a valid link token. Raises LinkError (plain message, no paths) otherwise."""
    try:
        claims = read_purpose_token(settings, LINK_PURPOSE, token, ["ver", "sub", "jti"])
    except TokenExpiredError as exc:
        raise LinkError(
            "link_expired", "This download link has expired. Make a new one on the Orbit dashboard (Install agent)."
        ) from exc
    if claims is None or parse_version(str(claims.get("ver"))) is None:
        raise LinkError(
            "link_invalid", "This download link is not valid. Make a new one on the Orbit dashboard (Install agent)."
        )
    return claims
