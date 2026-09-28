"""The agent installer zip for new PCs, offered on the dashboard ("Install agent").

The operator builds Orbit-Agent-Installer-<version>.zip on the host PC (infra/tools/New-OrbitInstallerZip.ps1)
and copies it into ORBIT_AGENT_INSTALLER_DIR over SSH (-Upload keeps the newest 3). The backend only reads the
folder: the newest version is offered, older ones stay downloadable for links made before an upload.

Who may download it (the zip holds the MeshCentral agent, which enrolls a PC into the Orbit device group):
- a signed-in user with `devices.manage`, or
- anyone with a 1-hour link that such a user made: a signed token (own key per purpose, see
  security.make_purpose_token) bound to one zip version, so the person at the PC needs no dashboard login.
Errors never show the folder or file paths.
"""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .agent_updates import parse_version
from .config import Settings
from .security import TokenExpiredError, make_purpose_token, read_purpose_token

FILENAME_RE = re.compile(r"^Orbit-Agent-Installer-(\d{1,4}\.\d{1,4}\.\d{1,6})\.zip$")
MAX_INSTALLER_BYTES = 200 * 1024 * 1024
LINK_PURPOSE = "agent-installer"
LINK_TTL = timedelta(hours=1)
# Rate limits (in memory; per link, per user and for all installer downloads together). Never per IP: behind the
# VirtualBox NAT every PC has the same source address.
LINK_DOWNLOADS = (10, 3600.0)  # downloads per link
USER_LIMIT = (30, 600.0)  # dashboard downloads + links made, per user
GLOBAL_LIMIT = (120, 600.0)  # every installer download together

NO_INSTALLER = (
    "No installer zip is on the Orbit server yet. The operator builds and uploads it on the host PC with "
    "New-OrbitInstallerZip.ps1 -Upload."
)


@dataclass(frozen=True)
class InstallerFile:
    version: str
    filename: str
    path: Path
    size_bytes: int
    sha256: str
    built_at: datetime  # the file's modification time (the upload keeps the build time)


_hash_cache: dict[tuple[str, int, int], str] = {}
_hash_lock = threading.Lock()


def _sha256(path: Path, size: int, mtime_ns: int) -> str:
    """SHA-256 of the zip, cached per (path, size, mtime) so the 18 MB file is hashed once per upload."""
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
        if len(_hash_cache) > 32:
            _hash_cache.clear()
        _hash_cache[key] = digest
    return digest


def list_installers(folder: str | Path) -> list[InstallerFile]:
    """Every usable installer zip in the folder, newest version first. A missing folder = none."""
    root = Path(folder)
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    found: list[tuple[tuple[int, int, int], InstallerFile]] = []
    for p in entries:
        m = FILENAME_RE.match(p.name)
        version = parse_version(m.group(1)) if m else None
        if m is None or version is None:
            continue
        try:
            if not p.is_file():
                continue
            st = p.stat()
            if st.st_size <= 0 or st.st_size > MAX_INSTALLER_BYTES:
                continue
            info = InstallerFile(
                version=m.group(1),
                filename=p.name,
                path=p,
                size_bytes=st.st_size,
                sha256=_sha256(p, st.st_size, st.st_mtime_ns),
                built_at=datetime.fromtimestamp(st.st_mtime, UTC).replace(microsecond=0),
            )
        except OSError:
            continue
        found.append((version, info))
    found.sort(key=lambda x: x[0], reverse=True)
    return [f for _, f in found]


def latest(folder: str | Path) -> InstallerFile | None:
    files = list_installers(folder)
    return files[0] if files else None


def by_version(folder: str | Path, version: str) -> InstallerFile | None:
    return next((f for f in list_installers(folder) if f.version == version), None)


# ---------------------------------------------------------------------------------------------- 1-hour links


def make_link_token(
    settings: Settings, f: InstallerFile, user_id: int, device_id: int | None, now: datetime, link_id: str
) -> str:
    claims: dict[str, Any] = {"ver": f.version, "sub": str(user_id), "jti": link_id}
    if device_id is not None:
        claims["dev"] = device_id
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
