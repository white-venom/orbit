"""Linux devices (the Linux Orbit agent, agent/linux): how Orbit tells a Linux device from a Windows one, the
Linux-only parts of orbit.security, and which control actions are Windows-only.

Is it Linux?
    No database column: ``Device.os`` decides. The Linux agent sends ``os.family = "linux"`` in orbit.inventory, which
    providers/zabbix.py keeps in ``Device.os["family"]``. Without it (older data) a known distribution name in the OS
    name counts ("Ubuntu 24.04.1 LTS", "Debian GNU/Linux 12", "Rocky Linux 9.4", ...). Anything else is not Linux, so
    every Windows rule stays as it was for devices whose OS is not known yet.

Linux parts of orbit.security (shapes in docs/api-contract.md, "Linux devices"), cleaned into Device.security:
    linux_updates   {pending_count, security_count, reboot_required, last_upgrade_at, manager}
    linux_firewall  {enabled, tool}                    tool: ufw | firewalld | nftables | iptables | ...
    luks            {root: on|off|unknown, volumes: [{device, mount, encrypted}]}
    local_admins    the members of the sudo / wheel / admin groups, in the Windows shape [{name, kind, source}]
The Linux agent (agent/linux/collectors/orbit_collect.py, build_security) sends them as "updates" {manager,
pending_count, security_count, reboot_required, last_installed_at, ...}, "disk_encryption" {system_drive, volumes:
[{name, device, mountpoints, protection}]}, "firewall" {tool, enabled, rules, input_policy} and "local_admins", next to
"platform": "linux". security_fields() also accepts a few other spellings, so one renamed key never breaks the device
page. Its "antivirus" (ClamAV etc.) and "screen_lock" (GNOME dconf policy) are not kept: those rules are Windows-only.

Control (Phase 2) on Linux: remote desktop / terminal / files and power go through MeshCentral's Linux agent; warned
restart and shutdown use `shutdown` (app/power.py); scripts run in bash (app/scripts.py). Screenshots, messages,
Windows updates and the software library (MSI / EXE) are Windows-only: control.py refuses them for Linux devices with
the reason below (409 "windows_only"), and the dashboard hides those buttons.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from . import pc_inventory

OsFamily = Literal["windows", "linux"]

# A distribution name in os.name (whole words, any case). "Linux" itself covers "Arch Linux", "Linux Mint", ...
_LINUX_NAME = re.compile(
    r"\b(linux|gnu|ubuntu|kubuntu|xubuntu|lubuntu|debian|fedora|centos|red hat|rhel|rocky|almalinux|suse|opensuse|"
    r"sles|raspbian|alpine|kali|pop!_os|elementary os|zorin os|nixos)\b",
    re.IGNORECASE,
)
_WINDOWS_NAME = re.compile(r"\bwindows\b", re.IGNORECASE)


def os_family(os_: Any) -> OsFamily | None:
    """windows / linux from an os dict (Device.os, or orbit.inventory's os), else None (not known)."""
    if not isinstance(os_, dict):
        return None
    family = str(os_.get("family") or "").strip().lower()
    if family in ("linux", "windows"):
        return family  # type: ignore[return-value]
    name = str(os_.get("name") or "")
    if _WINDOWS_NAME.search(name):
        return "windows"
    if _LINUX_NAME.search(name):
        return "linux"
    return None


def is_linux(device: Any) -> bool:
    """True for a device whose OS is Linux (Device.os)."""
    return os_family(getattr(device, "os", None)) == "linux"


def family_of(device: Any) -> OsFamily | None:
    return os_family(getattr(device, "os", None))


# ---- Windows-only control actions --------------------------------------------------------------------------------
# Keyed by the audit action / job kind the control guard rails get (control.py). Each reason says what to do instead.

SCREENSHOT_REASON = (
    "Screenshots work on Windows PCs and servers. On a Linux device, open Remote and choose Desktop to see the screen."
)
MESSAGE_REASON = (
    "Messages pop up on Windows PCs. On a Linux device, run a bash script instead (for example wall or notify-send)."
)
UPDATES_REASON = (
    "Windows updates are for Windows PCs and servers. On a Linux device, run a bash script instead "
    "(for example apt-get upgrade or dnf upgrade)."
)
SOFTWARE_REASON = (
    "The software library holds Windows installers (MSI / EXE). On a Linux device, install with a bash script "
    "(apt-get install or dnf install) instead."
)
AGENT_UPDATE_REASON = (
    "Linux devices take only Linux agent versions (their own version line). A Linux agent without the updater "
    "(before agent/linux/updater) is updated by running install-orbit-linux.sh from the newer Linux installer again "
    "(it upgrades in place)."
)
FIX_WAKE_REASON = (
    "'Fix wake settings' changes Windows network card settings. On a Linux device, run a bash script instead "
    "(for example ethtool -s <card> wol g)."
)

WINDOWS_ONLY: dict[str, str] = {
    "remote.screenshot": SCREENSHOT_REASON,
    "screenshot": SCREENSHOT_REASON,
    "message": MESSAGE_REASON,
    "messages.send": MESSAGE_REASON,
    "windows.update": UPDATES_REASON,
    "updates.install": UPDATES_REASON,
    "software.install": SOFTWARE_REASON,
    "power.fix_wake": FIX_WAKE_REASON,
}


def windows_only_reason(action: str | None) -> str | None:
    """Why a Linux device can't take this control action (None: Linux devices can)."""
    return WINDOWS_ONLY.get(action or "")


# ---- scripts: which shell fits which OS --------------------------------------------------------------------------

LINUX_SHELLS = frozenset({"bash"})
WINDOWS_SHELLS = frozenset({"powershell", "cmd"})


def shell_fits(shell: str, device: Any) -> bool:
    """bash runs only on Linux devices; PowerShell and cmd only on the others (Windows, or OS not known yet)."""
    return (shell in LINUX_SHELLS) == is_linux(device)


# ---- SSH logons (orbit.logons) -------------------------------------------------------------------------------------
# The Linux agent sends an SSH logon as logon_type 10 (the Windows "Remote Desktop" type) plus "method": "ssh". Orbit
# stores it under its own code instead, so it reads "Remote (SSH)" in the login history and never takes part in the
# Remote Desktop rules keyed on type 10 (reconnects, the RDP client's address, RDP users in the type guess). Windows
# logon types end at 13, so this code can't clash. Other Linux remote logons (an xrdp desktop) keep type 10.

SSH_LOGON_TYPE = 100
SSH_LOGON_LABEL = "Remote (SSH)"


def logon_type_for(logon_type: int | None, method: Any) -> int | None:
    """The logon type Orbit stores for one orbit.logons entry: SSH_LOGON_TYPE for the Linux agent's SSH logons."""
    if str(method or "").strip().lower() == "ssh":
        return SSH_LOGON_TYPE
    return logon_type


# ---- desktop or not (type guess) ---------------------------------------------------------------------------------

_GRAPHICAL_SESSIONS = frozenset({"x11", "wayland", "mir"})


def desktop_signal(os_: Any, users: list[dict[str, Any]] | None = None) -> bool | None:
    """True when the Linux device has a desktop (a desktop environment, or a graphical session now), False when the
    agent says it has none, None when nothing says either way. From orbit.inventory os.desktop / os.graphical /
    os.product_type and the session types in orbit.users."""
    o = os_ if isinstance(os_, dict) else {}
    for u in users or []:
        if not isinstance(u, dict):
            continue
        kind = str(u.get("session_type") or u.get("type") or "").strip().lower()
        if kind in _GRAPHICAL_SESSIONS or str(u.get("display") or "").startswith(":"):
            return True
    graphical = o.get("graphical")
    desktop = o.get("desktop")
    if isinstance(desktop, str) and desktop.strip():
        return True
    if graphical is True:
        return True
    product = str(o.get("product_type") or "").strip().lower()
    if product in ("workstation", "desktop"):
        return True
    if graphical is False or desktop is False:
        return False
    return None


# ---- orbit.security on Linux -------------------------------------------------------------------------------------

UPDATE_KEYS = ("linux_updates", "updates", "package_updates", "pending_updates")
FIREWALL_KEYS = ("linux_firewall", "firewall")
ENCRYPTION_KEYS = ("luks", "disk_encryption", "encryption")
ADMIN_KEYS = ("local_admins", "sudo_members", "sudoers", "admins")
_ON_WORDS = frozenset({"active", "running", "on", "enabled", "yes", "true", "1"})
_OFF_WORDS = frozenset({"inactive", "not running", "stopped", "off", "disabled", "no", "false", "0", "dead"})
_WINDOWS_PROFILES = ("domain", "private", "public")


def _int(value: Any, lo: int = 0, hi: int = 1_000_000) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in _ON_WORDS:
            return True
        if v in _OFF_WORDS:
            return False
    return None


def _first(d: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def updates(raw: Any) -> dict[str, Any] | None:
    """{pending_count, security_count, reboot_required, last_upgrade_at, manager}; None when it is not a dict."""
    if not isinstance(raw, dict):
        return None
    return {
        "pending_count": _int(_first(raw, "pending_count", "pending", "count", "upgradable")),
        "security_count": _int(_first(raw, "security_count", "security", "security_pending")),
        "reboot_required": _bool(_first(raw, "reboot_required", "reboot")),
        "last_upgrade_at": pc_inventory.clip(_first(raw, "last_upgrade_at", "last_update_at", "last_installed_at"), 40),
        "manager": pc_inventory.clip(_first(raw, "manager", "package_manager", "source", "tool"), 20),
    }


def firewall(raw: Any) -> dict[str, Any] | None:
    """{enabled, tool}; None for a Windows-shaped value (domain / private / public profiles) or no dict."""
    if not isinstance(raw, dict) or any(p in raw for p in _WINDOWS_PROFILES):
        return None
    enabled = _bool(_first(raw, "enabled", "active", "on"))
    if enabled is None:
        enabled = _bool(_first(raw, "state", "status"))
    tool = pc_inventory.clip(_first(raw, "tool", "name", "backend", "manager"), 20)
    return {"enabled": enabled, "tool": None if tool in (None, "unknown", "none") else tool}


def encryption(raw: Any) -> dict[str, Any] | None:
    """{root: on|off|unknown, volumes: [{device, mount, encrypted}]}; None when it is not a dict."""
    if not isinstance(raw, dict):
        return None
    volumes = []
    for v in pc_inventory._dicts(_first(raw, "volumes", "devices", "disks")):
        device = pc_inventory.clip(_first(v, "device", "name", "source"), 128)
        mounts = v.get("mountpoints") if isinstance(v.get("mountpoints"), list) else []
        # The agent lists every mount point of a volume ("mountpoints"): "/" first when it is one of them.
        mount = pc_inventory.clip(
            _first(v, "mount", "mountpoint", "target") or ("/" if "/" in mounts else next(iter(mounts), None)), 128
        )
        if not device and not mount:
            continue
        encrypted = _bool(v.get("encrypted"))
        if encrypted is None and v.get("protection") in ("on", "off"):
            encrypted = v.get("protection") == "on"
        if encrypted is None and v.get("type") is not None:
            encrypted = str(v.get("type")).strip().lower() in ("crypt", "luks", "luks1", "luks2", "dm-crypt")
        volumes.append({"device": device, "mount": mount, "encrypted": encrypted})
    root = _first(raw, "root", "system_drive", "root_encrypted", "encrypted")
    state = "unknown"
    if isinstance(root, str) and root.strip().lower() in ("on", "off", "unknown"):
        state = root.strip().lower()
    elif _bool(root) is not None:
        state = "on" if _bool(root) else "off"
    elif volumes:
        on_root = [v for v in volumes if v["mount"] == "/"]
        if on_root and on_root[0]["encrypted"] is not None:
            state = "on" if on_root[0]["encrypted"] else "off"
    return {"root": state, "volumes": volumes}


def admins(raw: Any) -> list[dict[str, Any]] | None:
    """sudo / wheel members in the Windows local_admins shape; plain names become {name, kind: user, source: local}.
    None when the agent could not read the groups (it sends null then)."""
    if not isinstance(raw, list):
        return None
    items: list[Any] = []
    for a in raw:
        if isinstance(a, str):
            items.append({"name": a, "kind": "user", "source": "local"})
        elif isinstance(a, dict):
            items.append({"source": "local", **a})
    return pc_inventory.local_admins(items)


def security_fields(sec: dict[str, Any]) -> dict[str, Any]:
    """The Linux-only security fields present in one orbit.security value (each kept only when the agent sent it)."""
    out: dict[str, Any] = {}
    key = next((k for k in UPDATE_KEYS if k in sec), None)
    if key is not None:
        out["linux_updates"] = updates(sec.get(key))
    for k in FIREWALL_KEYS:
        if k in sec:
            fw = firewall(sec.get(k))
            if fw is not None or k == "linux_firewall":
                out["linux_firewall"] = fw
                break
    key = next((k for k in ENCRYPTION_KEYS if k in sec), None)
    if key is not None:
        out["luks"] = encryption(sec.get(key))
    key = next((k for k in ADMIN_KEYS if k in sec), None)
    if key is not None:
        out["local_admins"] = admins(sec.get(key))
    return out
