"""Security checks computed from the cached device inventory (open ports, antivirus, updates, disks).

Nothing here talks to Zabbix or the database: the same functions run in demo and Zabbix mode, because
both keep `Device.open_ports`, `Device.security` and `Device.hardware` up to date (see docs/zabbix-items.md,
items `orbit.ports`, `orbit.security`, `orbit.inventory`).

Risky port rules
----------------
Each rule gives a severity for a normal PC (`pc`, `rdp_client`) and for a server (`server`, `rdp_server`).
`None` means "expected here, not a risk". A port that listens only on loopback (127.0.0.0/8 or ::1) is
never a risk, because other machines cannot reach it. A `shared_pc` (a Windows Server desktop that
several people use) gets the PC column, except Remote Desktop (3389), which is expected there.

| Port(s)            | Proto | Service              | PC       | Server   |
|--------------------|-------|----------------------|----------|----------|
| 21                 | tcp   | FTP                  | critical | warning  |
| 23                 | tcp   | Telnet               | critical | critical |
| 69                 | udp   | TFTP                 | warning  | warning  |
| 135                | tcp   | Windows RPC          | info     | -        |
| 139                | tcp   | NetBIOS file sharing | warning  | -        |
| 445                | tcp   | SMB file sharing     | warning  | -        |
| 3389               | any   | Remote Desktop (RDP) | warning  | -        |
| 5900-5903          | tcp   | VNC                  | critical | critical |
| 5938               | any   | TeamViewer           | critical | critical |
| 7070               | any   | AnyDesk              | critical | critical |
| 1433               | tcp   | Microsoft SQL Server | warning  | info     |
| 3306               | tcp   | MySQL                | warning  | info     |
| 5432               | tcp   | PostgreSQL           | warning  | info     |
| 6379               | tcp   | Redis                | critical | warning  |
| 27017              | tcp   | MongoDB              | critical | warning  |
| 9200               | tcp   | Elasticsearch        | critical | warning  |
| 11211              | any   | memcached            | critical | warning  |
| 161                | udp   | SNMP                 | warning  | info     |
| 1900               | udp   | SSDP / UPnP          | info     | info     |
| 8000, 8080, 8888   | tcp   | Development web server | info   | info     |

Remote-control tools (AnyDesk, TeamViewer, VNC) are also matched by program name, so they are flagged
even when they listen on a non-default port.

Risky software
--------------
Installed programs (orbit.software) are matched by name (SOFTWARE_RULES): remote-control tools (AnyDesk,
TeamViewer, UltraViewer, VNC servers, RustDesk, Chrome Remote Desktop, Splashtop, Ammyy, Supremo…) are
critical, torrent programs and games are warnings. One issue (`risky_software`) per rule and device.

Security status (agent 0.2.4, orbit.security)
---------------------------------------------
- `disk_not_encrypted`: BitLocker is off on the system drive. Warning; critical on a laptop (chassis "laptop").
- `screen_lock_off`: the screen never locks by itself, or only after more than SCREEN_LOCK_MAX_MINUTES. Warning on
  PCs, info on servers (nobody sits at a rack server's console).
- `firewall_off`: Windows Firewall is off for one or more profiles (Domain, Private, Public). Warning; critical when
  every profile is off.
- `too_many_admins`: more than MAX_LOCAL_ADMINS members in the local Administrators group. Warning.
An older agent sends none of these: the device gets no issue and counts as "not reported" on the Security page.

Linux devices (app/linux.py) get their own rules instead of the Windows-only ones: see "Linux devices" at the end.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Literal, get_args

from .timeutil import parse_ts

Severity = Literal["critical", "warning", "info"]
SEVERITY_ORDER: dict[str, int] = {"critical": 0, "warning": 1, "info": 2}

SERVER_TYPES = frozenset({"server", "rdp_server"})
# A shared PC is a Windows Server desktop that several people use over RDP: PC rules, but RDP is expected.
SHARED_PC_EXPECTED_PORTS = frozenset({3389})
# Device types that run the Orbit agent and so report ports, antivirus and updates.
AGENT_TYPES = ("pc", "server", "rdp_server", "shared_pc", "rdp_client")

UPDATES_CRITICAL_COUNT = 10
UPDATES_CRITICAL_DAYS = 30
DISK_WARNING_FREE = 0.15
DISK_CRITICAL_FREE = 0.05

# Antivirus state: one rule for the Security page, the device list column and its filter.
AntivirusState = Literal["ok", "outdated", "off", "none", "not_reported"]


def antivirus_state(security: dict[str, Any] | None) -> AntivirusState:
    """ok / off / outdated from the agent's antivirus report (off wins over outdated). "none": the agent sent its
    security report, but no antivirus product was found; "not_reported": no security report at all. The Security
    page counts "none" and "not_reported" together as "not reported" (`antivirus.unknown`)."""
    sec = security if isinstance(security, dict) else {}
    av = sec.get("antivirus")
    if not isinstance(av, dict):
        return "none" if sec else "not_reported"
    if not av.get("enabled"):
        return "off"
    if not av.get("up_to_date"):
        return "outdated"
    return "ok"


# Windows activation (orbit.inventory windows_activation, stored in Device.os["windows_activation"]).
ActivationStatus = Literal["licensed", "unlicensed", "grace", "notification", "unknown"]
ACTIVATION_STATUSES: tuple[str, ...] = get_args(ActivationStatus)
ACTIVATION_NOT_LICENSED = frozenset({"unlicensed", "grace", "notification"})
ACTIVATION_FIX = "Activate Windows in Settings → System → Activation, or with the company's volume licence key."


def activation_group(status: str | None) -> Literal["licensed", "not_licensed", "unknown"]:
    """licensed / not_licensed (unlicensed, grace, notification) / unknown (not reported, or the check failed)."""
    if status == "licensed":
        return "licensed"
    if status in ACTIVATION_NOT_LICENSED:
        return "not_licensed"
    return "unknown"


# ---- Security status (agent 0.2.4: bitlocker, local_admins, screen_lock, firewall in Device.security) ----------
# One rule for the Security page, the device page's issue list and the compliance report (app/pc_inventory.py
# stores the fields). "not_reported" = the agent sent no such field (older than 0.2.4); "unknown" = it sent one but
# could not tell (e.g. BitLocker access denied, the Administrators group unreadable).
MAX_LOCAL_ADMINS = 2  # e.g. the built-in Administrator and one IT account; more is an issue
SCREEN_LOCK_MAX_MINUTES = 15
LAPTOP_CHASSIS = frozenset({"laptop"})  # a lost or stolen laptop is where an unencrypted disk hurts most
FIREWALL_PROFILES: tuple[str, ...] = ("domain", "private", "public")
FIREWALL_PROFILE_LABEL = {"domain": "Domain", "private": "Private", "public": "Public"}

EncryptionState = Literal["on", "off", "unknown", "not_reported"]
ScreenLockState = Literal["ok", "off", "long", "unknown", "not_reported"]
FirewallState = Literal["on", "off", "unknown", "not_reported"]
AdminsState = Literal["ok", "too_many", "unknown", "not_reported"]

ENCRYPTION_FIX = (
    "Turn on BitLocker for the system drive (Control Panel → BitLocker Drive Encryption; it needs a TPM chip) and "
    "keep the recovery key somewhere safe, away from the PC."
)
NO_BITLOCKER_FIX = (
    "This Windows has no BitLocker: add the BitLocker feature (servers) or use Windows Pro, then turn it on for the "
    "system drive and keep the recovery key somewhere safe."
)
SCREEN_LOCK_FIX = (
    f"Set the screen to lock after {SCREEN_LOCK_MAX_MINUTES} minutes or less, best for everyone with a Group Policy "
    '("Interactive logon: Machine inactivity limit") or Settings → Personalisation → Lock screen → Screen saver.'
)
FIREWALL_FIX = "Turn Windows Firewall back on for every profile (Windows Security → Firewall & network protection)."
ADMINS_FIX = (
    "Keep only the IT admin account (and the built-in Administrator) in the local Administrators group: Computer "
    "Management → Local Users and Groups → Groups → Administrators. Staff who are local admins can uninstall the "
    "Orbit agent and install anything."
)


def _sec(security: dict[str, Any] | None) -> dict[str, Any]:
    return security if isinstance(security, dict) else {}


def encryption_state(security: dict[str, Any] | None) -> EncryptionState:
    """BitLocker on the system drive: on / off / unknown, or not_reported (agent older than 0.2.4). A Windows without
    BitLocker at all (reason "not_installed") counts as off."""
    bl = _sec(security).get("bitlocker")
    if not isinstance(bl, dict):
        return "not_reported"
    value = bl.get("system_drive")
    if value in ("on", "off"):
        return value  # type: ignore[no-any-return]
    return "off" if bl.get("reason") == "not_installed" else "unknown"


def encryption_volumes(security: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The BitLocker volumes the agent listed: {drive, protection, status, method}."""
    bl = _sec(security).get("bitlocker")
    vols = bl.get("volumes") if isinstance(bl, dict) else None
    out = []
    for v in vols if isinstance(vols, list) else []:
        if not isinstance(v, dict) or not str(v.get("drive") or "").strip():
            continue
        protection = v.get("protection") if v.get("protection") in ("on", "off") else "unknown"
        out.append(
            {
                "drive": str(v.get("drive")).strip()[:16],
                "protection": protection,
                "status": str(v.get("status")).strip()[:64] if v.get("status") else None,
                "method": str(v.get("method")).strip()[:64] if v.get("method") else None,
            }
        )
    return out


def screen_lock(security: dict[str, Any] | None) -> tuple[ScreenLockState, int | None]:
    """(state, minutes). ok = locks by itself within SCREEN_LOCK_MAX_MINUTES; long = later than that; off = never
    (a timeout of 0 counts as never). An enabled lock without a known timeout counts as ok."""
    sl = _sec(security).get("screen_lock")
    if not isinstance(sl, dict):
        return "not_reported", None
    enabled = sl.get("enabled")
    seconds = sl.get("timeout_seconds")
    secs = int(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else None
    minutes = None if secs is None else max(0, (secs + 59) // 60)
    if enabled is False or (enabled is True and secs is not None and secs <= 0):
        return "off", None
    if enabled is not True:
        return "unknown", minutes
    if secs is not None and secs > SCREEN_LOCK_MAX_MINUTES * 60:
        return "long", minutes
    return "ok", minutes


def firewall_state(security: dict[str, Any] | None) -> tuple[FirewallState, list[str]]:
    """(state, the profiles that are off). on = every profile on; off = at least one off."""
    fw = _sec(security).get("firewall")
    if not isinstance(fw, dict):
        return "not_reported", []
    off = [p for p in FIREWALL_PROFILES if fw.get(p) is False]
    if off:
        return "off", off
    if all(fw.get(p) is True for p in FIREWALL_PROFILES):
        return "on", []
    return "unknown", []


def firewall_active(security: dict[str, Any] | None) -> list[str]:
    """The firewall profiles in use now (the network the PC is on); empty when not reported."""
    fw = _sec(security).get("firewall")
    active = fw.get("active") if isinstance(fw, dict) else None
    return [p for p in FIREWALL_PROFILES if isinstance(active, list) and p in active]


def local_admins(security: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """Members of the local Administrators group ({name, kind, source}); None when not reported or not readable."""
    la = _sec(security).get("local_admins")
    if not isinstance(la, list):
        return None
    out = []
    for a in la:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "").replace("\x00", "").strip()
        if name:
            kind = a.get("kind") if a.get("kind") in ("user", "group") else "user"
            source = a.get("source") if a.get("source") in ("local", "domain", "azure") else "unknown"
            out.append({"name": name[:128], "kind": kind, "source": source})
    return out


def admins_state(security: dict[str, Any] | None) -> AdminsState:
    """ok / too_many; unknown = the agent sent `local_admins: null` (it could not read the group); not_reported =
    no such field (older agent)."""
    sec = _sec(security)
    if "local_admins" not in sec:
        return "not_reported"
    admins = local_admins(sec)
    if admins is None:
        return "unknown"
    return "too_many" if len(admins) > MAX_LOCAL_ADMINS else "ok"


def _names_text(values: list[str], limit: int = 6) -> str:
    more = len(values) - limit
    return ", ".join(values[:limit]) + (f" and {more} more" if more > 0 else "")


def status_issues(
    device_type: str, security: dict[str, Any] | None, hardware: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """The security-status issues (agent 0.2.4) of one device: disk encryption, screen lock, firewall, admins."""
    issues: list[dict[str, Any]] = []
    hw = hardware if isinstance(hardware, dict) else {}
    server = device_type in SERVER_TYPES

    sec = _sec(security)
    if encryption_state(sec) == "off":
        laptop = str(hw.get("chassis") or "").strip().lower() in LAPTOP_CHASSIS
        what = "this laptop" if laptop else "this PC" if not server else "this server"
        bl = sec.get("bitlocker") if isinstance(sec.get("bitlocker"), dict) else {}
        missing = bl.get("reason") == "not_installed"
        why = (
            "This Windows has no BitLocker, so the disk is not encrypted."
            if missing
            else ("BitLocker is off on the system drive.")
        )
        issues.append(
            _issue(
                "disk_not_encrypted",
                "critical" if laptop else "warning",
                "Disk not encrypted",
                f"{why} Anyone who takes {what} or its disk can read every file on it."
                f"{' Laptops leave the office, so this is critical.' if laptop else ''} "
                f"Fix: {NO_BITLOCKER_FIX if missing else ENCRYPTION_FIX}",
            )
        )

    lock, minutes = screen_lock(sec)
    if lock in ("off", "long"):
        title = "Screen lock is off" if lock == "off" else f"Screen locks only after {minutes} minutes"
        sl = sec.get("screen_lock") if isinstance(sec.get("screen_lock"), dict) else {}
        checked, without = sl.get("users_checked"), sl.get("users_without_lock")
        if lock == "off" and isinstance(checked, int) and isinstance(without, int) and 0 < without < checked:
            why = (
                f"{without} of the {checked} signed-in users have no screen lock, so anyone passing by can use their "
                "sessions."
            )
        elif lock == "off":
            why = "The screen never locks by itself, so anyone passing by can use a signed-in session."
        else:
            why = f"Anyone passing by can use an unattended session for {minutes} minutes."
        issues.append(
            _issue("screen_lock_off", "info" if server else "warning", title, f"{why} Fix: {SCREEN_LOCK_FIX}")
        )

    fw, off = firewall_state(sec)
    if fw == "off":
        labels = [FIREWALL_PROFILE_LABEL[p] for p in off]
        every = len(off) == len(FIREWALL_PROFILES)
        active = firewall_active(sec)
        in_use = [p for p in off if p in active]
        # Off only for a profile that is not in use now (e.g. Domain on a workgroup PC): worth fixing, not urgent.
        idle = bool(active) and not in_use
        if every:
            why = (
                "Windows Firewall is off for every network profile: every program listening on this machine can be "
                "reached from the network."
            )
        else:
            noun = "profile" if len(labels) == 1 else "profiles"
            why = f"Windows Firewall is off for the {' and '.join(labels)} {noun}"
            why += (
                f" (not in use now: this {'server' if server else 'PC'} is on a "
                f"{' and '.join(FIREWALL_PROFILE_LABEL[p] for p in active)} network)."
                if idle
                else ": on such networks nothing blocks incoming connections."
            )
        issues.append(
            _issue(
                "firewall_off",
                "critical" if every else "info" if idle else "warning",
                f"Windows Firewall off ({', '.join(labels)})",
                f"{why} Fix: {FIREWALL_FIX}",
            )
        )

    admins = local_admins(sec)
    if admins is not None and len(admins) > MAX_LOCAL_ADMINS:
        names = [a["name"] for a in admins]
        issues.append(
            _issue(
                "too_many_admins",
                "warning",
                f"{len(admins)} local admin accounts",
                f"More than {MAX_LOCAL_ADMINS} accounts are in the local Administrators group: {_names_text(names)}. "
                f"Fix: {ADMINS_FIX}",
            )
        )
    return issues


@dataclass(frozen=True)
class PortRule:
    ports: tuple[int, ...]
    proto: Literal["tcp", "udp", "any"]
    name: str
    pc: Severity | None
    server: Severity | None
    reason: str
    fix: str
    processes: tuple[str, ...] = ()  # lower-case program names, without ".exe"

    def severity_for(self, device_type: str) -> Severity | None:
        if device_type in SERVER_TYPES:
            return self.server
        if device_type == "shared_pc" and SHARED_PC_EXPECTED_PORTS.intersection(self.ports):
            return None
        return self.pc


RULES: tuple[PortRule, ...] = (
    PortRule(
        (21,),
        "tcp",
        "FTP",
        "critical",
        "warning",
        "FTP sends user names, passwords and files without encryption.",
        "Stop the FTP server, or switch to SFTP or a shared folder with access control.",
    ),
    PortRule(
        (23,),
        "tcp",
        "Telnet",
        "critical",
        "critical",
        "Telnet gives a remote command line with no encryption; passwords can be read on the network.",
        "Turn off the Telnet Server feature in Windows Features.",
    ),
    PortRule(
        (69,),
        "udp",
        "TFTP",
        "warning",
        "warning",
        "TFTP shares files with no password at all.",
        "Stop the TFTP service unless it is needed to boot or update network devices.",
    ),
    PortRule(
        (135,),
        "tcp",
        "Windows RPC",
        "info",
        None,
        "Windows uses this port for remote management. It is on by default and is a common target for worms.",
        "Keep it blocked for other PCs in Windows Firewall; only IT servers should reach it.",
    ),
    PortRule(
        (139,),
        "tcp",
        "NetBIOS file sharing",
        "warning",
        None,
        "Old file and printer sharing protocol. It leaks the PC name and user names.",
        "Turn off NetBIOS over TCP/IP in the network adapter settings, and stop sharing folders from PCs.",
    ),
    PortRule(
        (445,),
        "tcp",
        "SMB file sharing",
        "warning",
        None,
        "Folders on this PC can be reached from other machines. Ransomware spreads through this port.",
        "Stop sharing folders from this PC and block port 445 for incoming traffic in Windows Firewall.",
    ),
    PortRule(
        (3389,),
        "any",
        "Remote Desktop (RDP)",
        "warning",
        None,
        "Remote Desktop is turned on for a normal PC. Anyone who guesses a password can log in.",
        "Turn off Remote Desktop in Settings, or allow it only from the IT subnet. Use Orbit remote access instead.",
    ),
    PortRule(
        (5900, 5901, 5902, 5903),
        "tcp",
        "VNC",
        "critical",
        "critical",
        "A VNC server gives full screen control, often with a weak or no password.",
        "Uninstall the VNC server. Use Orbit remote access instead.",
        ("winvnc", "tvnserver", "vncserver", "uvnc_service", "winvnc4"),
    ),
    PortRule(
        (5938,),
        "any",
        "TeamViewer",
        "critical",
        "critical",
        "TeamViewer lets people outside the office control this machine without IT knowing.",
        "Uninstall TeamViewer. Use Orbit remote access instead.",
        ("teamviewer", "teamviewer_service"),
    ),
    PortRule(
        (7070,),
        "any",
        "AnyDesk",
        "critical",
        "critical",
        "AnyDesk lets people outside the office control this machine. It is often used in support scams.",
        "Uninstall AnyDesk. Use Orbit remote access instead.",
        ("anydesk",),
    ),
    PortRule(
        (1433,),
        "tcp",
        "Microsoft SQL Server",
        "warning",
        "info",
        "A database is open to the network. Data can be stolen if its password is weak.",
        "Listen on 127.0.0.1 only, or allow only the app servers in Windows Firewall.",
    ),
    PortRule(
        (3306,),
        "tcp",
        "MySQL",
        "warning",
        "info",
        "A database is open to the network. Data can be stolen if its password is weak.",
        "Set bind-address = 127.0.0.1, or allow only the app servers in Windows Firewall.",
    ),
    PortRule(
        (5432,),
        "tcp",
        "PostgreSQL",
        "warning",
        "info",
        "A database is open to the network. Data can be stolen if its password is weak.",
        "Set listen_addresses = 'localhost', or allow only the app servers in Windows Firewall.",
    ),
    PortRule(
        (6379,),
        "tcp",
        "Redis",
        "critical",
        "warning",
        "Redis has no password by default. Anyone on the network can read or change its data.",
        "Bind Redis to 127.0.0.1 and set a password (requirepass).",
    ),
    PortRule(
        (27017,),
        "tcp",
        "MongoDB",
        "critical",
        "warning",
        "MongoDB is often installed with no login. Anyone on the network can read the data.",
        "Bind MongoDB to 127.0.0.1 and turn on authentication.",
    ),
    PortRule(
        (9200,),
        "tcp",
        "Elasticsearch",
        "critical",
        "warning",
        "Elasticsearch is often installed with no login. Anyone on the network can read the data.",
        "Bind it to 127.0.0.1 and turn on security (xpack.security.enabled).",
    ),
    PortRule(
        (11211,),
        "any",
        "memcached",
        "critical",
        "warning",
        "memcached has no password and can be abused to flood other networks.",
        "Bind memcached to 127.0.0.1 and turn off UDP.",
    ),
    PortRule(
        (161,),
        "udp",
        "SNMP",
        "warning",
        "info",
        "SNMP can reveal system details, often with the default community name 'public'.",
        "Stop the SNMP service on PCs. On servers use SNMPv3 or a strong community name.",
    ),
    PortRule(
        (1900,),
        "udp",
        "SSDP / UPnP",
        "info",
        "info",
        "UPnP discovery announces this machine to other devices on the network.",
        "Turn off the SSDP Discovery service if nothing on this machine needs it.",
    ),
    PortRule(
        (8000, 8080, 8888),
        "tcp",
        "Development web server",
        "info",
        "info",
        "A test web server or admin page is open to the network.",
        "Stop the program when it is not in use, or make it listen on 127.0.0.1 only.",
    ),
)


# The lookups below are cached: the Security page runs them for every port and program of every device (about 40
# ports and 100 programs on a real PC), and the same values repeat across the fleet.
@lru_cache(maxsize=4096)
def _rule_by_port(port: int, proto: str) -> PortRule | None:
    for rule in RULES:
        if port in rule.ports and rule.proto in ("any", proto):
            return rule
    return None


@lru_cache(maxsize=4096)
def _rule_by_process(process: str) -> PortRule | None:
    name = process.strip().lower().removesuffix(".exe")
    if not name:
        return None
    for rule in RULES:
        if name in rule.processes:
            return rule
    return None


@lru_cache(maxsize=4096)
def is_loopback(address: str | None) -> bool:
    """True for 127.0.0.0/8 and ::1 (also '[::1]' and zone ids). Unparseable addresses count as reachable."""
    a = (address or "").strip().strip("[]").split("%", 1)[0]
    if a.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(a).is_loopback
    except ValueError:
        return False


def classify_port(entry: dict[str, Any], device_type: str) -> dict[str, Any] | None:
    """One open_ports entry -> risky port dict, or None when it is not a risk on this device type."""
    try:
        port = int(entry.get("port") or 0)
    except (TypeError, ValueError):
        return None
    proto = str(entry.get("proto") or "tcp").lower()
    address = str(entry.get("address") or "")
    process = str(entry.get("process") or "")
    if port <= 0 or is_loopback(address):
        return None
    rule = _rule_by_port(port, proto) or _rule_by_process(process)
    if rule is None:
        return None
    severity = rule.severity_for(device_type)
    if severity is None:
        return None
    return {
        "proto": proto,
        "port": port,
        "address": address,
        "process": process,
        "name": rule.name,
        "severity": severity,
        "reason": rule.reason,
        "fix": rule.fix,
    }


def risky_ports(open_ports: list[dict[str, Any]] | None, device_type: str) -> list[dict[str, Any]]:
    """Risky entries of a device's open ports, most severe first. Exact duplicates are dropped."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    for entry in open_ports or []:
        if not isinstance(entry, dict):
            continue
        r = classify_port(entry, device_type)
        if r is None:
            continue
        key = (r["proto"], r["port"], r["address"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    out.sort(key=lambda r: (SEVERITY_ORDER[r["severity"]], r["port"], r["proto"]))
    return out


def risky_services(open_ports: list[dict[str, Any]] | None, device_type: str) -> list[dict[str, Any]]:
    """One entry per risky service (port + rule name) of a device, worst severity first: RDP on TCP and UDP, on
    IPv4 and IPv6 and on every network card is one service. The device's security issues and the Security page's
    "Risky ports" table both count with this rule. Each entry is the first (worst) risky_ports entry of the service
    plus `protos` (e.g. ["tcp", "udp"])."""
    out: dict[tuple[int, str], dict[str, Any]] = {}
    for r in risky_ports(open_ports, device_type):  # already worst first
        key = (r["port"], r["name"])
        if key not in out:
            out[key] = {**r, "protos": [r["proto"]]}
        elif r["proto"] not in out[key]["protos"]:
            out[key]["protos"].append(r["proto"])
    return list(out.values())


# ---- Risky software (installed programs, orbit.software) ----------------------------------------------------
SoftwareCategory = Literal["remote_control", "torrent", "game"]

SOFTWARE_CATEGORY_LABEL: dict[str, str] = {
    "remote_control": "Remote-control tool",
    "torrent": "Torrent program",
    "game": "Game",
}
_SOFTWARE_REASON: dict[str, str] = {
    "remote_control": "{name} lets someone outside the office see and control this machine without IT knowing. "
    "Scammers often ask people to install it.",
    "torrent": "Torrent programs download files from strangers (a common way malware gets in) and upload files "
    "from this PC to others. They also use a lot of the office internet.",
    "game": "Games are not work software: they use the office internet and disk space, and game launchers keep "
    "running in the background.",
}
_SOFTWARE_FIX: dict[str, str] = {
    "remote_control": "Uninstall {name} (Settings → Apps). Use Orbit remote access instead.",
    "torrent": "Uninstall {name} (Settings → Apps) and block torrent traffic on the firewall.",
    "game": "Uninstall {name} (Settings → Apps), unless it is allowed on this PC.",
}
_SOFTWARE_SEVERITY: dict[str, Severity] = {"remote_control": "critical", "torrent": "warning", "game": "warning"}


@dataclass(frozen=True)
class SoftwareRule:
    name: str
    category: SoftwareCategory
    pattern: re.Pattern[str]  # searched in the installed program's name, case-insensitive
    # The risky-port rule for the same tool: when that port is open, the port issue already covers it.
    port_rule: str | None = None


def _sw(name: str, category: SoftwareCategory, pattern: str, port_rule: str | None = None) -> SoftwareRule:
    return SoftwareRule(name, category, re.compile(pattern, re.IGNORECASE), port_rule)


# Requirement 23 (AnyDesk, TeamViewer, torrent, games). VNC *viewers* only connect out and are not listed; VNC
# servers are (TightVNC and UltraVNC install their server by default). Orbit's own "Mesh Agent" never matches.
SOFTWARE_RULES: tuple[SoftwareRule, ...] = (
    _sw("AnyDesk", "remote_control", r"\banydesk\b", "AnyDesk"),
    _sw("TeamViewer", "remote_control", r"\bteam\s?viewer\b", "TeamViewer"),
    _sw("UltraViewer", "remote_control", r"\bultra\s?viewer\b"),
    _sw("RealVNC Server", "remote_control", r"\b(real\s?vnc|vnc)\b.*\bserver\b", "VNC"),
    _sw("TightVNC", "remote_control", r"\btight\s?vnc\b", "VNC"),
    _sw("UltraVNC", "remote_control", r"\bultra\s?vnc\b", "VNC"),
    _sw("RustDesk", "remote_control", r"\brust\s?desk\b"),
    _sw("Chrome Remote Desktop", "remote_control", r"\bchrome remote desktop\b"),
    _sw("Splashtop", "remote_control", r"\bsplashtop\b"),
    _sw("Ammyy Admin", "remote_control", r"\bammyy\b"),
    _sw("Supremo", "remote_control", r"\bsupremo\b"),
    _sw("AeroAdmin", "remote_control", r"\baero\s?admin\b"),
    _sw("LogMeIn", "remote_control", r"\blogmein\b"),
    _sw("Radmin Server", "remote_control", r"\bradmin server\b"),
    _sw("µTorrent", "torrent", r"(µ|\bu)torrent\b"),
    _sw("BitTorrent", "torrent", r"\bbittorrent\b"),
    _sw("qBittorrent", "torrent", r"\bqbittorrent\b"),
    _sw("BitComet", "torrent", r"\bbitcomet\b"),
    _sw("Vuze", "torrent", r"\bvuze\b"),
    _sw("Deluge", "torrent", r"^deluge\b"),
    _sw("Transmission", "torrent", r"^transmission\b"),
    _sw("Tixati", "torrent", r"\btixati\b"),
    _sw("FrostWire", "torrent", r"\bfrostwire\b"),
    _sw("BiglyBT", "torrent", r"\bbiglybt\b"),
    _sw("Steam", "game", r"^steam$"),
    _sw("Epic Games Launcher", "game", r"\bepic games launcher\b"),
    _sw("Riot Games", "game", r"\briot (client|vanguard)\b|\bleague of legends\b|\bvalorant\b"),
    _sw("Battle.net", "game", r"\bbattle\.net\b"),
    _sw("EA app", "game", r"^(ea app|origin)$"),
    _sw("Ubisoft Connect", "game", r"\bubisoft connect\b|\buplay\b"),
    _sw("GOG Galaxy", "game", r"\bgog galaxy\b"),
    _sw("Roblox", "game", r"\broblox\b"),
    _sw("Minecraft", "game", r"\bminecraft\b"),
    _sw("PUBG", "game", r"\bpubg\b"),
    _sw("Garena", "game", r"\bgarena\b"),
    _sw("Counter-Strike", "game", r"\bcounter-strike\b"),
    _sw("Dota 2", "game", r"\bdota 2\b"),
    _sw("Grand Theft Auto", "game", r"\bgrand theft auto\b"),
)


@lru_cache(maxsize=16384)
def _software_rule(name: str) -> SoftwareRule | None:
    n = name.replace("\x00", "").strip()
    return next((r for r in SOFTWARE_RULES if r.pattern.search(n)), None) if n else None


def risky_software(software: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Installed programs that match a risky-software rule, worst first, one entry per rule (TightVNC Server and
    TightVNC Viewer are one finding): {name, version, rule, category, severity, reason, fix}."""
    out: dict[str, dict[str, Any]] = {}
    for s in software or []:
        if not isinstance(s, dict):
            continue
        name = str(s.get("name") or "").replace("\x00", "").strip()
        rule = _software_rule(name)
        if rule is None or rule.name in out:
            continue
        out[rule.name] = {
            "name": name,
            "version": str(s.get("version") or "").replace("\x00", "").strip(),
            "rule": rule.name,
            "port_rule": rule.port_rule,
            "category": rule.category,
            "severity": _SOFTWARE_SEVERITY[rule.category],
            "reason": _SOFTWARE_REASON[rule.category].format(name=rule.name),
            "fix": _SOFTWARE_FIX[rule.category].format(name=rule.name),
        }
    return sorted(out.values(), key=lambda r: (SEVERITY_ORDER[r["severity"]], r["rule"].lower()))


_IST = timezone(timedelta(hours=5, minutes=30))


def days_ago_text(then: datetime, now: datetime) -> str:
    """Returns "today", "yesterday" or "3 days ago", by calendar day in India time (the dashboard says the same)."""
    days = (now.astimezone(_IST).date() - then.astimezone(_IST).date()).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"{days} days ago"


def _issue(kind: str, severity: Severity, title: str, detail: str, port: int | None = None) -> dict[str, Any]:
    return {"kind": kind, "severity": severity, "title": title, "detail": detail, "port": port}


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def security_issues(
    device_type: str,
    open_ports: list[dict[str, Any]] | None,
    security: dict[str, Any] | None,
    hardware: dict[str, Any] | None,
    now: datetime,
    activation: dict[str, Any] | None = None,
    software: list[dict[str, Any]] | None = None,
    linux: bool = False,
) -> list[dict[str, Any]]:
    """All security issues for one device, most severe first. `activation` = Device.os["windows_activation"],
    `software` = Device.software (installed programs, for the risky-software rules). `linux`: a Linux device
    (app/linux.py): the Windows-only checks (antivirus, Windows Update, activation, BitLocker, screen lock, Windows
    Firewall profiles) never apply; the Linux checks (linux_issues) run instead. Ports, software and disks: both."""
    issues: list[dict[str, Any]] = []
    sec = security if isinstance(security, dict) else {}
    if linux:
        issues.extend(linux_issues(device_type, sec, hardware, now))

    av = sec.get("antivirus") if not linux else None
    if isinstance(av, dict):
        name = str(av.get("name") or "Antivirus")
        if not av.get("enabled"):
            issues.append(
                _issue(
                    "antivirus_off",
                    "critical",
                    "Antivirus is turned off",
                    f"{name} real-time protection is off. Turn it back on.",
                )
            )
        elif not av.get("up_to_date"):
            issues.append(
                _issue(
                    "antivirus_outdated",
                    "warning",
                    "Antivirus is out of date",
                    f"{name} virus definitions are old. Run an update.",
                )
            )

    wu = sec.get("windows_update") if not linux else None
    if isinstance(wu, dict) and wu.get("pending_count") is not None:
        pending = int(_num(wu.get("pending_count")))
        if pending > 0:
            last = parse_ts(wu.get("last_installed_at")) if isinstance(wu.get("last_installed_at"), str) else None
            days = (now - last).days if last else None
            old = days is not None and days > UPDATES_CRITICAL_DAYS
            severity: Severity = "critical" if pending >= UPDATES_CRITICAL_COUNT or old else "warning"
            noun = "update" if pending == 1 else "updates"
            detail = f"{pending} Windows {noun} waiting to install."
            if last is not None:
                detail += f" Last update installed {days_ago_text(last, now)}."
            issues.append(_issue("updates_pending", severity, f"{pending} Windows {noun} pending", detail))

    act = activation if isinstance(activation, dict) and not linux else {}
    status = act.get("status")
    if status in ACTIVATION_NOT_LICENSED:
        channel = str(act.get("channel") or "")
        what = {
            "unlicensed": "Windows has no valid licence on this machine.",
            "notification": 'Windows is not activated and shows the "Activate Windows" notice.',
            "grace": "Windows runs on a temporary grace period and stops being activated when it ends.",
        }[str(status)]
        key = f" Licence type: {channel}." if channel else ""
        title = "Windows activation grace period" if status == "grace" else "Windows is not activated"
        issues.append(_issue("windows_not_activated", "warning", title, f"{what}{key} Fix: {ACTIVATION_FIX}"))

    # One issue per service: RDP on TCP and UDP, on IPv4 and IPv6 and on every network card is one issue.
    services = risky_services(open_ports, device_type)
    for r in services:
        prog = f" ({r['process']})" if r["process"] else ""
        issues.append(
            _issue(
                "risky_port",
                r["severity"],
                f"{r['name']} open on port {r['port']}{prog}",
                f"{r['reason']} Fix: {r['fix']}",
                port=r["port"],
            )
        )

    open_services = {r["name"] for r in services}
    for s in risky_software(software):
        if s["port_rule"] in open_services:  # e.g. AnyDesk listening on 7070: that port issue already says it
            continue
        label = SOFTWARE_CATEGORY_LABEL[s["category"]]
        issues.append(
            _issue("risky_software", s["severity"], f"{s['rule']} installed", f"{label}. {s['reason']} Fix: {s['fix']}")
        )

    if not linux:
        issues.extend(status_issues(device_type, sec, hardware))

    hw = hardware if isinstance(hardware, dict) else {}
    for disk in hw.get("disks") or []:
        if not isinstance(disk, dict):
            continue
        size = _num(disk.get("size_gb"))
        free = _num(disk.get("free_gb"))
        if size <= 0:
            continue
        ratio = free / size
        if ratio >= DISK_WARNING_FREE:
            continue
        name = str(disk.get("name") or "Disk")
        issues.append(
            _issue(
                "disk_low",
                "critical" if ratio < DISK_CRITICAL_FREE else "warning",
                f"Disk {name} almost full",
                f"{free:.1f} GB free of {size:.1f} GB ({ratio * 100:.0f}% free). Delete old files or add space.",
            )
        )

    issues.sort(key=lambda i: SEVERITY_ORDER[i["severity"]])
    return issues


# ---- Linux devices (app/linux.py) ----------------------------------------------------------------------------------
# The Linux agent's security report in Device.security: linux_updates, linux_firewall, luks, and local_admins (the
# members of the sudo / wheel / admin groups). The Windows-only checks never apply to Linux devices
# (security_issues(linux=True)); the Security page counts Linux devices only in the tiles whose rule applies
# (routers/fleet_security.py). The issue kinds are the same as on Windows, so filters and reports need nothing new:
#
# - updates_pending: security updates waiting (every pending update when the distribution can't tell them apart).
#   Warning; critical at UPDATES_CRITICAL_COUNT or more, or no upgrade for UPDATES_CRITICAL_DAYS. Only other
#   (non-security) updates waiting: info.
# - firewall_off: the firewall (ufw / firewalld / nftables / iptables) is not active. Warning.
# - disk_not_encrypted: the root file system is not on LUKS. Info; warning on a laptop (servers and desktops rarely
#   use LUKS: it needs a passphrase at every boot).
# - too_many_admins: more than MAX_LOCAL_ADMINS accounts in the sudo / wheel / admin groups. Warning.

LINUX_UPDATES_FIX = (
    "Install them with a bash script from Control → Scripts (for example apt-get -y upgrade, or dnf -y upgrade "
    "--security), then restart when the system asks for it."
)
LINUX_FIREWALL_FIX = (
    "Turn the firewall on (ufw enable on Ubuntu / Debian, systemctl enable --now firewalld on Red Hat, Rocky or "
    "Fedora) and allow only the services this device needs."
)
LINUX_ENCRYPTION_FIX = (
    'Linux encrypts a disk with LUKS when the system is installed ("Encrypt the disk"); an existing system needs a '
    "reinstall or an offline conversion (cryptsetup reencrypt). Keep the passphrase somewhere safe, away from the "
    "device."
)
LINUX_ADMINS_FIX = (
    "Keep only the IT accounts in the sudo / wheel group (gpasswd -d <user> sudo, or wheel). Anyone with sudo can stop "
    "the Orbit agent and change anything on the device."
)
LinuxUpdatesState = Literal["up_to_date", "pending", "unknown"]


def linux_pending(security: dict[str, Any] | None) -> tuple[int | None, bool]:
    """(updates that count, whether they are security updates): the security updates when the agent could tell them
    apart, else every pending update. (None, False) when nothing was reported."""
    upd = _sec(security).get("linux_updates")
    if not isinstance(upd, dict):
        return None, False
    sec_n, all_n = upd.get("security_count"), upd.get("pending_count")
    if isinstance(sec_n, int) and not isinstance(sec_n, bool):
        return sec_n, True
    if isinstance(all_n, int) and not isinstance(all_n, bool):
        return all_n, False
    return None, False


def linux_updates_state(security: dict[str, Any] | None) -> LinuxUpdatesState:
    """up_to_date / pending (updates that count, see linux_pending) / unknown (not reported)."""
    n, _ = linux_pending(security)
    if n is None:
        return "unknown"
    return "pending" if n > 0 else "up_to_date"


def linux_encryption_state(security: dict[str, Any] | None) -> EncryptionState:
    """LUKS on the root file system: on / off / unknown, or not_reported (no such field)."""
    luks = _sec(security).get("luks")
    if not isinstance(luks, dict):
        return "not_reported"
    root = luks.get("root")
    return root if root in ("on", "off") else "unknown"  # type: ignore[return-value]


def linux_firewall_state(security: dict[str, Any] | None) -> FirewallState:
    """The Linux firewall: on / off / unknown (the agent could not tell), or not_reported (nothing sent)."""
    fw = _sec(security).get("linux_firewall")
    if not isinstance(fw, dict):
        return "not_reported"
    enabled = fw.get("enabled")
    if enabled is True:
        return "on"
    if enabled is False:
        return "off"
    return "unknown"


def linux_issues(
    device_type: str, security: dict[str, Any] | None, hardware: dict[str, Any] | None, now: datetime
) -> list[dict[str, Any]]:
    """The Linux security issues of one device (see the table above)."""
    issues: list[dict[str, Any]] = []
    sec = _sec(security)
    hw = hardware if isinstance(hardware, dict) else {}
    server = device_type in SERVER_TYPES

    upd = sec.get("linux_updates") if isinstance(sec.get("linux_updates"), dict) else {}
    n, security_only = linux_pending(sec)
    total = upd.get("pending_count") if isinstance(upd.get("pending_count"), int) else None
    last = parse_ts(upd.get("last_upgrade_at")) if isinstance(upd.get("last_upgrade_at"), str) else None
    when = f" Last upgrade {days_ago_text(last, now)}." if last is not None else ""
    restart = " A restart is needed to finish the last upgrade." if upd.get("reboot_required") is True else ""
    if n is not None and n > 0:
        days = (now - last).days if last is not None else None
        severity: Severity = (
            "critical"
            if n >= UPDATES_CRITICAL_COUNT or (days is not None and days > UPDATES_CRITICAL_DAYS)
            else "warning"
        )
        what = "security update" if security_only else "package update"
        noun = what if n == 1 else f"{what}s"
        more = f" ({total} package updates in all)" if security_only and total is not None and total > n else ""
        issues.append(
            _issue(
                "updates_pending",
                severity,
                f"{n} {noun} pending",
                f"{n} {noun}{more} waiting to install.{when}{restart} Fix: {LINUX_UPDATES_FIX}",
            )
        )
    elif n == 0 and security_only and total:
        noun = "package update" if total == 1 else "package updates"
        issues.append(
            _issue(
                "updates_pending",
                "info",
                f"{total} {noun} pending (none for security)",
                f"{total} {noun} waiting to install, none of them a security fix.{when}{restart} "
                f"Fix: {LINUX_UPDATES_FIX}",
            )
        )

    if linux_firewall_state(sec) == "off":
        fw = sec.get("linux_firewall") if isinstance(sec.get("linux_firewall"), dict) else {}
        tool = str(fw.get("tool") or "").strip()
        issues.append(
            _issue(
                "firewall_off",
                "warning",
                f"Firewall off ({tool})" if tool else "Firewall off",
                f"The firewall{f' ({tool})' if tool else ''} is not active: every program listening on this "
                f"{'server' if server else 'PC'} can be reached from the network. Fix: {LINUX_FIREWALL_FIX}",
            )
        )

    if linux_encryption_state(sec) == "off":
        laptop = str(hw.get("chassis") or "").strip().lower() in LAPTOP_CHASSIS
        what = "this laptop" if laptop else "this server" if server else "this PC"
        issues.append(
            _issue(
                "disk_not_encrypted",
                "warning" if laptop else "info",
                "Disk not encrypted",
                f"The root file system is not encrypted (no LUKS). Anyone who takes {what} or its disk can read every "
                f"file on it.{' Laptops leave the office, so this matters most here.' if laptop else ''} "
                f"Fix: {LINUX_ENCRYPTION_FIX}",
            )
        )

    admins = local_admins(sec)
    if admins is not None and len(admins) > MAX_LOCAL_ADMINS:
        names = [a["name"] for a in admins]
        issues.append(
            _issue(
                "too_many_admins",
                "warning",
                f"{len(admins)} accounts can use sudo",
                f"More than {MAX_LOCAL_ADMINS} accounts are in the sudo / wheel group: {_names_text(names)}. "
                f"Fix: {LINUX_ADMINS_FIX}",
            )
        )
    return issues
