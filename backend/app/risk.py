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
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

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


def _rule_by_port(port: int, proto: str) -> PortRule | None:
    for rule in RULES:
        if port in rule.ports and rule.proto in ("any", proto):
            return rule
    return None


def _rule_by_process(process: str) -> PortRule | None:
    name = process.strip().lower().removesuffix(".exe")
    if not name:
        return None
    for rule in RULES:
        if name in rule.processes:
            return rule
    return None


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
) -> list[dict[str, Any]]:
    """All security issues for one device, most severe first."""
    issues: list[dict[str, Any]] = []
    sec = security if isinstance(security, dict) else {}

    av = sec.get("antivirus")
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

    wu = sec.get("windows_update")
    if isinstance(wu, dict) and wu.get("pending_count") is not None:
        pending = int(_num(wu.get("pending_count")))
        if pending > 0:
            last = parse_ts(wu.get("last_installed_at")) if isinstance(wu.get("last_installed_at"), str) else None
            days = (now - last).days if last else None
            old = days is not None and days > UPDATES_CRITICAL_DAYS
            severity: Severity = "critical" if pending >= UPDATES_CRITICAL_COUNT or old else "warning"
            noun = "update" if pending == 1 else "updates"
            detail = f"{pending} Windows {noun} waiting to install."
            if days is not None:
                ago = "1 day" if days == 1 else f"{days} days"
                detail += f" Last update installed {ago} ago."
            issues.append(_issue("updates_pending", severity, f"{pending} Windows {noun} pending", detail))

    seen_ports: set[tuple[int, str]] = set()
    for r in risky_ports(open_ports, device_type):
        key = (r["port"], r["name"])
        if key in seen_ports:  # e.g. RDP on TCP and UDP, or on IPv4 and IPv6: one issue
            continue
        seen_ports.add(key)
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
