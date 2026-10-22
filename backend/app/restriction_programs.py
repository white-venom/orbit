"""Which programs the restrictions "Remote tools" and "Cloud drives" block (request 143): the admin ticks programs of a
fixed catalog and may add up to 50 of their own (a name and an .exe file name).

The agent's list is the source of truth for matching (agent/policy/OrbitPolicy.Common.ps1, the block between
"# catalog:begin" and "# catalog:end": process names, product names, renamed copies). This module keeps the same keys
and names for the dashboard; tests/test_restriction_programs.py reads the agent file and fails when the two differ.

A setting entry of remote_tools / cloud_drives may carry
- `items`: the ticked catalog keys. Left out (None) = every program of the catalog, so profiles saved before request
  143 keep blocking everything, and a program added to the catalog later is blocked too. Every key ticked is stored
  as None.
- `custom`: the admin's own programs, [{name, exe}], at most MAX_CUSTOM. The PC blocks them by file name and by the
  file's original name (a renamed copy). Windows and Orbit programs are refused here and again on every PC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Program:
    key: str
    label: str
    group: str  # remote | torrent | cloud


GROUP_LABELS = {"remote": "Remote control", "torrent": "Torrent programs", "cloud": "Cloud drives"}

PROGRAM_CATALOG: dict[str, tuple[Program, ...]] = {
    "remote_tools": (
        Program("anydesk", "AnyDesk", "remote"),
        Program("teamviewer", "TeamViewer", "remote"),
        Program("ultraviewer", "UltraViewer", "remote"),
        Program("rustdesk", "RustDesk", "remote"),
        Program("chrome_remote_desktop", "Chrome Remote Desktop", "remote"),
        Program("todesk", "ToDesk", "remote"),
        Program("splashtop", "Splashtop", "remote"),
        Program("screenconnect", "ScreenConnect", "remote"),
        Program("radmin", "Radmin", "remote"),
        Program("vnc", "VNC", "remote"),
        Program("supremo", "Supremo", "remote"),
        Program("ammyy", "Ammyy Admin", "remote"),
        Program("aeroadmin", "AeroAdmin", "remote"),
        Program("nomachine", "NoMachine", "remote"),
        Program("parsec", "Parsec", "remote"),
        Program("dwservice", "DWService", "remote"),
        Program("logmein", "LogMeIn", "remote"),
        Program("zoho_assist", "Zoho Assist", "remote"),
        Program("utorrent", "uTorrent", "torrent"),
        Program("bittorrent", "BitTorrent", "torrent"),
        Program("qbittorrent", "qBittorrent", "torrent"),
        Program("vuze", "Vuze", "torrent"),
        Program("deluge", "Deluge", "torrent"),
        Program("transmission", "Transmission", "torrent"),
        Program("tixati", "Tixati", "torrent"),
        Program("bitcomet", "BitComet", "torrent"),
        Program("frostwire", "FrostWire", "torrent"),
    ),
    "cloud_drives": (
        Program("onedrive", "OneDrive", "cloud"),
        Program("google_drive", "Google Drive", "cloud"),
        Program("dropbox", "Dropbox", "cloud"),
        Program("mega", "MEGA", "cloud"),
        Program("box", "Box Drive", "cloud"),
        Program("pcloud", "pCloud", "cloud"),
        Program("icloud", "iCloud Drive", "cloud"),
    ),
}
PROGRAM_SETTINGS = frozenset(PROGRAM_CATALOG)
KEYS: dict[str, tuple[str, ...]] = {s: tuple(p.key for p in progs) for s, progs in PROGRAM_CATALOG.items()}
LABELS: dict[str, dict[str, str]] = {s: {p.key: p.label for p in progs} for s, progs in PROGRAM_CATALOG.items()}
MAX_CUSTOM = 50
NAME_MAX = 64
EXE_MAX = 64

# Programs no custom entry may name (lower case, no .exe): ending or blocking one would break Windows, the remote
# desktop or Orbit itself. The agent has the same list ($script:PolProtectedExe) and also refuses any program found in
# the PC's Windows folders.
PROTECTED_EXE = frozenset(
    {
        "explorer", "svchost", "lsass", "lsaiso", "csrss", "winlogon", "wininit", "services", "smss", "dwm",
        "conhost", "taskhostw", "sihost", "ctfmon", "fontdrvhost", "logonui", "userinit", "rundll32", "dllhost",
        "spoolsv", "audiodg", "runtimebroker", "searchhost", "searchindexer", "startmenuexperiencehost",
        "shellexperiencehost", "wmiprvse", "taskmgr", "mmc", "msiexec", "regedit", "reg", "sc", "schtasks", "netsh",
        "gpupdate", "cmd", "powershell", "powershell_ise", "pwsh", "wscript", "cscript", "mstsc", "rdpclip",
        "msmpeng", "mpcmdrun", "securityhealthservice", "securityhealthsystray", "smartscreen",
        "orbit", "orbit-setup", "orbitsetup", "zabbix_agent2", "zabbix_agentd", "meshagent", "meshcentral",
    }
)  # fmt: skip

_NAME_RE = re.compile(r"[A-Za-z0-9 ._-]+")
_EXE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]*\.exe", re.IGNORECASE)


def exe_key(exe: str) -> str:
    """The program name the PC matches: AnyDesk.exe -> anydesk."""
    x = exe.strip().lower()
    return x[:-4] if x.endswith(".exe") else x


def custom_problem(name: str, exe: str) -> str | None:
    """Why an own program is refused, or None. The agent's Test-PolCustomShape + Test-PolProtectedProgram."""
    if not name or not name.strip():
        return "give it a name"
    if len(name) > NAME_MAX or not _NAME_RE.fullmatch(name):
        return f"the name may have letters, digits, spaces and . _ - (at most {NAME_MAX} characters)"
    if not exe:
        return "give its .exe file name"
    if "\\" in exe or "/" in exe or ":" in exe:
        return "only the file name, without a folder (e.g. tool.exe)"
    if len(exe) > EXE_MAX or not _EXE_RE.fullmatch(exe):
        return f"a plain file name ending in .exe: letters, digits, spaces and . _ - (at most {EXE_MAX} characters)"
    if exe_key(exe) in PROTECTED_EXE:
        return "it is a Windows or Orbit program, which Orbit never blocks"
    return None


def clean_items(setting: str, raw: Any, stored: bool = False) -> list[str] | None:
    """The ticked catalog keys in catalog order, or None for "every program" (left out, or every key ticked).
    `stored`: a saved entry read back never fails: an odd list counts as every program, an unknown key (a program
    taken off the catalog) is dropped."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        if stored:
            return None
        raise ValueError(f"{setting}: items must be a list of program names")
    known = KEYS[setting]
    unknown = [str(k) for k in raw if k not in known]
    if unknown and not stored:
        raise ValueError(f"Unknown programs: {', '.join(sorted(unknown)[:10])}")
    picked = set(raw)
    items = [k for k in known if k in picked]
    return None if len(items) == len(known) else items


def clean_custom(raw: Any, label: str, stored: bool = False) -> list[dict[str, str]]:
    """The admin's own programs, checked; a second entry for the same file name is dropped. `stored`: a saved entry
    read back never fails (an entry that is not valid any more is left out)."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        if stored:
            return []
        raise ValueError(f"{label}: the own programs must be a list")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for c in raw:
        if not isinstance(c, dict):
            if stored:
                continue
            raise ValueError(f"{label}: each own program needs a name and an .exe file name")
        name = " ".join(str(c.get("name") or "").split())
        exe = str(c.get("exe") or "").strip()
        problem = custom_problem(name, exe)
        if problem is not None:
            if stored:
                continue
            raise ValueError(f'{label}: "{(exe or name)[:64]}" is refused: {problem}')
        if exe_key(exe) in seen:
            continue
        seen.add(exe_key(exe))
        out.append({"name": name, "exe": exe})
    if len(out) > MAX_CUSTOM:
        raise ValueError(f"{label}: at most {MAX_CUSTOM} own programs")
    return out


def program_set(setting: str, entry: dict[str, Any]) -> set[str]:
    """What an entry blocks by name: the ticked catalog keys (None = all) and "custom:<exe>" for the own ones."""
    items = entry.get("items")
    keys = set(KEYS[setting]) if items is None else set(items)
    return keys | {f"custom:{exe_key(str(c.get('exe') or ''))}" for c in entry.get("custom") or []}


def catalog_programs(setting: str) -> list[dict[str, str]]:
    return [
        {"key": p.key, "label": p.label, "group": p.group, "group_label": GROUP_LABELS[p.group]}
        for p in PROGRAM_CATALOG.get(setting, ())
    ]


def blocked_count(setting: str, entry: dict[str, Any]) -> tuple[int, int]:
    """(ticked built-in programs, all built-in programs): "26 of 30 blocked"."""
    total = len(KEYS[setting])
    items = entry.get("items")
    return (total if items is None else len(items)), total
