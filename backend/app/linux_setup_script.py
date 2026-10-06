"""Orbit Linux Setup (agent/linux/orbit-linux-setup.py), served by the Orbit server for the /get page.

The script holds no secrets: only the Orbit root CA certificate, which is public. The repo copy has the placeholder
{{ORBIT_ROOT_CA}}; this module fills it in from the newest Linux agent tarball in the installer folder
(Orbit-Agent-Linux-<version>.tar.gz, built by infra/tools/New-OrbitLinuxInstaller.ps1), which carries both the script
and bin/orbit-root-ca.crt. So no new setting or volume is needed, and the script always pins the CA the Linux agent
of this server pins.

The tarball also holds the Zabbix key (bin/orbit-zabbix.psk): only the two members named here are ever read, each a
plain file with a size limit; nothing else is opened. The CA must be exactly one PEM certificate without a key.
"""

from __future__ import annotations

import re
import tarfile
import threading
import zlib
from dataclasses import dataclass
from pathlib import Path

from . import agent_installer as ai
from .config import Settings

SCRIPT_NAME = "orbit-linux-setup.py"
PLACEHOLDER = "{{ORBIT_ROOT_CA}}"
MAX_SCRIPT_BYTES = 512 * 1024
MAX_CA_BYTES = 16 * 1024
_PEM_RE = re.compile(r"^-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]{40,}-----END CERTIFICATE-----$")

SCRIPT_MISSING = (
    "Orbit Linux Setup is not on this Orbit server yet. Ask IT: the operator builds the Linux agent with "
    "New-OrbitLinuxInstaller.ps1 -Upload (the setup script comes with it)."
)


@dataclass(frozen=True)
class LinuxSetupScript:
    version: str  # the Linux agent version of the tarball it came from
    text: str  # the script with the Orbit root CA filled in


def _member(tar: tarfile.TarFile, name: str, limit: int) -> bytes | None:
    try:
        m = tar.getmember(name)
    except KeyError:
        return None
    if not m.isreg() or m.size <= 0 or m.size > limit:
        return None
    f = tar.extractfile(m)
    return f.read(limit + 1) if f is not None else None


def ca_pem(raw: bytes) -> str | None:
    """The Orbit root CA as clean PEM (LF line ends), or None when it is not exactly one certificate without a key."""
    try:
        text = raw.decode("ascii").replace("\r\n", "\n").strip()
    except UnicodeDecodeError:
        return None
    if "PRIVATE KEY" in text or text.count("-----BEGIN CERTIFICATE-----") != 1 or not _PEM_RE.match(text):
        return None
    return text


def fill(script: str, ca: str) -> str | None:
    """The script with the CA in place of its one placeholder (LF line ends); None when it has no placeholder."""
    text = script.replace("\r\n", "\n")
    if text.count(PLACEHOLDER) != 1:
        return None
    return text.replace(PLACEHOLDER, ca)


def from_tarball(path: Path, version: str) -> LinuxSetupScript | None:
    """Reads only <top>/orbit-linux-setup.py and <top>/bin/orbit-root-ca.crt from a Linux agent tarball."""
    top = f"Orbit-Agent-Linux-{version}"
    try:
        with tarfile.open(path, "r:gz") as tar:
            script = _member(tar, f"{top}/{SCRIPT_NAME}", MAX_SCRIPT_BYTES)
            ca = _member(tar, f"{top}/bin/orbit-root-ca.crt", MAX_CA_BYTES)
    except (OSError, tarfile.TarError, EOFError, zlib.error):
        return None
    if script is None or ca is None or len(script) > MAX_SCRIPT_BYTES or len(ca) > MAX_CA_BYTES:
        return None
    pem = ca_pem(ca)
    if pem is None:
        return None
    try:
        text = fill(script.decode("utf-8"), pem)
    except UnicodeDecodeError:
        return None
    return LinuxSetupScript(version=version, text=text) if text is not None else None


_cache: dict[tuple[str, int, int], LinuxSetupScript | None] = {}
_lock = threading.Lock()


def latest(settings: Settings) -> LinuxSetupScript | None:
    """The script from the newest Linux tarball that has one (cached per file, size and time)."""
    for f in ai.list_linux_installers(ai.installer_dirs(settings)):
        try:
            st = f.path.stat()
        except OSError:
            continue
        key = (str(f.path), st.st_size, st.st_mtime_ns)
        with _lock:
            hit = key in _cache
            found = _cache.get(key)
        if not hit:
            found = from_tarball(f.path, f.version)
            with _lock:
                if len(_cache) > 64:
                    _cache.clear()
                _cache[key] = found
        if found is not None:
            return found
    return None
