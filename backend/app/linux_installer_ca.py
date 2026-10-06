"""The Orbit root CA for the dashboard's Linux install command (security review C11).

The "Install agent" dialog's Linux tab used `curl -k` to download the tarball on the device, so a LAN
man-in-the-middle could take the 1-hour link (and with it the tarball, which holds the office Zabbix key). Now the
command writes the Orbit root CA to a file first (a here-doc) and downloads with `curl --cacert`. The CA comes from the
same place the Linux agent pins it: bin/orbit-root-ca.crt inside the newest Linux tarball
(infra/tools/New-OrbitLinuxInstaller.ps1). The CA is public; only that one member is read (a plain file with a size
limit), never the Zabbix key next to it.
"""

from __future__ import annotations

import tarfile
import threading
import zlib
from urllib.parse import urlsplit

from .agent_installer import InstallerFile
from .linux_setup_script import MAX_CA_BYTES, ca_pem

_cache: dict[tuple[str, int, int], str | None] = {}
_lock = threading.Lock()


def _read(f: InstallerFile) -> str | None:
    name = f"Orbit-Agent-Linux-{f.version}/bin/orbit-root-ca.crt"
    try:
        with tarfile.open(f.path, "r:gz") as tar:
            try:
                m = tar.getmember(name)
            except KeyError:
                return None
            if not m.isreg() or m.size <= 0 or m.size > MAX_CA_BYTES:
                return None
            fh = tar.extractfile(m)
            raw = fh.read(MAX_CA_BYTES + 1) if fh is not None else None
    except (OSError, tarfile.TarError, EOFError, zlib.error):
        return None
    if raw is None or len(raw) > MAX_CA_BYTES:
        return None
    return ca_pem(raw)


def root_ca(f: InstallerFile) -> str | None:
    """The tarball's Orbit root CA as one clean PEM certificate, or None (missing, not exactly one certificate, or a
    key in it). Cached per file, size and time."""
    try:
        st = f.path.stat()
    except OSError:
        return None
    key = (str(f.path), st.st_size, st.st_mtime_ns)
    with _lock:
        if key in _cache:
            return _cache[key]
    pem = _read(f)
    with _lock:
        if len(_cache) > 64:
            _cache.clear()
        _cache[key] = pem
    return pem


def site_name(public_url: str) -> str:
    """The name the dashboard's certificate is issued for (ORBIT_PUBLIC_URL's host, "orbit" by default): the command
    downloads from https://<name>:<port> with curl --resolve to the host IP, so the name check passes."""
    try:
        host = urlsplit(public_url).hostname
    except ValueError:
        host = None
    return (host or "orbit").lower()
