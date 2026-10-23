"""Demo data seed. Run with `python -m app.seed` (add --force to wipe inventory tables first)."""

from __future__ import annotations

import argparse
import random
import sys
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from .agent_networks import ensure_agent_networks
from .demo_logons import demo_logon_rows
from .demo_pc_data import apply_pc_fields, seed_pc_data
from .models import (
    AppUsageDay,
    AuditLog,
    Branch,
    Device,
    DeviceEvent,
    Enrollment,
    Event,
    Firewall,
    InstallCode,
    Line,
    LogonEvent,
    Network,
    RdpSession,
    Room,
    UserActivityDay,
)
from .providers.demo import (
    BRANCH_SUBNET,
    DEGRADED_EXCHANGE_LINE,
    DEGRADED_LINE_NAME,
    DEMO_LINE_CHECKER,
    DEMO_PENDING_SHARED,
    DEMO_SHARED_PC,
    DEMO_TRADING_PC,
    EXCHANGE_LINES,
    LAYOUT,
    RDP_SERVER_COUNT,
    WARNING_FIREWALL_NAME,
    _h,
    branch_clients,
    rdp_server_name,
    user_for,
)
from .providers.zabbix import map_windows_activation
from .rdp_clients import RDP_SOURCE, device_key_for
from .restriction_requests import seed_demo as seed_usb_requests_demo
from .restrictions import seed_demo as seed_restrictions_demo
from .setup import seed_demo as seed_demo_setup
from .timeutil import iso, utcnow
from .type_guess import guess_device_type

PC_MODELS = [
    ("Dell Inc.", "OptiPlex 3080", "Intel(R) Core(TM) i5-10500 CPU @ 3.10GHz", 6),
    ("HP", "ProDesk 400 G7", "Intel(R) Core(TM) i3-10100 CPU @ 3.60GHz", 4),
    ("LENOVO", "ThinkCentre M70s", "Intel(R) Core(TM) i5-10400 CPU @ 2.90GHz", 6),
    ("Dell Inc.", "Vostro 3681", "Intel(R) Core(TM) i3-10100 CPU @ 3.60GHz", 4),
]
SERVER_MODEL = ("Gigabyte Technology Co., Ltd.", "B760M H", "Intel(R) Core(TM) i5-14600K", 14)
BASE_SOFTWARE = [
    ("Google Chrome", "129.0.6668.59", "Google LLC"),
    ("Microsoft Office Professional Plus 2019", "16.0.10417.20007", "Microsoft Corporation"),
    ("7-Zip 23.01 (x64)", "23.01", "Igor Pavlov"),
    ("Adobe Acrobat Reader", "24.003.20112", "Adobe"),
    ("Zabbix Agent 2 (64-bit)", "7.0.4.2400", "Zabbix SIA"),
    ("Mesh Agent", "2024-09-15", "MeshCentral"),
]
EXTRA_SOFTWARE = [
    ("TallyPrime", "5.0", "Tally Solutions Pvt. Ltd."),
    ("AnyDesk", "8.1.0", "AnyDesk Software GmbH"),
    ("WhatsApp", "2.2436.7", "WhatsApp Inc."),
    ("VLC media player", "3.0.21", "VideoLAN"),
]


def _serial(rng: random.Random, prefix: str = "") -> str:
    return prefix + "".join(rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ0123456789") for _ in range(7))


def _mac(rng: random.Random) -> str:
    return "-".join(f"{rng.randrange(256):02X}" for _ in range(6))


# Security variety for the demo (see app.risk). Keyed by hostname and hashed, never drawn from the seed RNG,
# so the rest of the demo data stays the same.
_EXTRA_PORTS: dict[str, list[tuple[str, int, str, str]]] = {
    # hostname: [(proto, port, address, process)]
    "HO-R2-PC07": [("tcp", 5938, "0.0.0.0", "TeamViewer_Service.exe")],
    "BR2-R2-PC11": [("tcp", 5938, "0.0.0.0", "TeamViewer_Service.exe")],
    "BR3-R1-PC05": [("tcp", 5938, "0.0.0.0", "TeamViewer_Service.exe")],
    "BR1-R1-PC04": [("tcp", 5900, "0.0.0.0", "tvnserver.exe")],
    "HO-R3-PC09": [("tcp", 5900, "0.0.0.0", "winvnc.exe"), ("tcp", 5800, "0.0.0.0", "winvnc.exe")],
    "HO-R3-PC02": [("tcp", 3389, "0.0.0.0", "svchost.exe"), ("udp", 3389, "0.0.0.0", "svchost.exe")],
    "HO-R1-PC14": [("tcp", 3389, "0.0.0.0", "svchost.exe")],
    "HO-R3-PC05": [("tcp", 8080, "0.0.0.0", "java.exe"), ("tcp", 3306, "0.0.0.0", "mysqld.exe")],
    "HO-R3-PC06": [("tcp", 5432, "127.0.0.1", "postgres.exe"), ("tcp", 8000, "0.0.0.0", "python.exe")],
    "BR2-R1-PC03": [("tcp", 23, "0.0.0.0", "tlntsvr.exe")],
    "HO-R1-PC20": [("udp", 161, "0.0.0.0", "snmp.exe")],
    "HO-R2-PC03": [("udp", 1900, "0.0.0.0", "svchost.exe")],
    "HO-SR-FS01": [("tcp", 21, "0.0.0.0", "filezilla-server.exe")],
    "HO-SR-APP01": [
        ("tcp", 1433, "0.0.0.0", "sqlservr.exe"),
        ("tcp", 6379, "0.0.0.0", "redis-server.exe"),
        ("tcp", 8080, "0.0.0.0", "tomcat9.exe"),
    ],
}
_EXTRA_SOFTWARE: dict[str, tuple[str, str, str]] = {
    "HO-R2-PC07": ("TeamViewer", "15.58.4", "TeamViewer Germany GmbH"),
    "BR2-R2-PC11": ("TeamViewer", "15.58.4", "TeamViewer Germany GmbH"),
    "BR3-R1-PC05": ("TeamViewer", "15.58.4", "TeamViewer Germany GmbH"),
    "BR1-R1-PC04": ("TightVNC", "2.8.85", "GlavSoft LLC."),
    "HO-R3-PC09": ("UltraVNC", "1.4.3.6", "uvnc bvba"),
}
_DEFENDER_OFF = {"BR1-R2-PC08", "HO-R2-PC15"}
_OTHER_AV = {"BR1-R2-PC08": "360 Total Security", "HO-R2-PC15": "Quick Heal Total Security"}
_DISK_FREE_OVERRIDE = {"BR2-R1-PC09": 0.03, "HO-R1-PC11": 0.11}
_MANY_UPDATES = {"BR3-R1-PC12": 14}
# Demo disk health (agent 0.2.3): a few PCs get a failing/worn/hot disk so the Disks card, the fleet
# GET /disk-health and the Security page's disk tile show real data without a PC.
_DISK_HEALTH = {
    "BR2-R1-PC09": {"health": "unhealthy", "predict_failure": True, "operational_status": "Predictive Failure"},
    "HO-R2-PC15": {"health": "unhealthy", "operational_status": "Degraded"},
    "HO-R1-PC11": {"health": "warning", "wear_pct": 84},
    "BR3-R1-PC12": {"health": "healthy", "temperature_c": 66},
}
# Windows activation: every other agent device is activated. Windows LicenseStatus codes: 0 unlicensed,
# 2 grace period, 5 notification ("Activate Windows" notice, like the dev PC).
_ACTIVATION_CODE = {"HO-R3-PC11": 0, "BR3-R1-PC03": 5, "HO-R2-PC19": 2, DEMO_SHARED_PC: 5}
_PARTIAL_KEY_CHARS = "BCDFGHJKMPQRTVWXY2346789"


def demo_activation(hostname: str, rack_server: bool, os_name: str) -> dict[str, Any]:
    """orbit.inventory windows_activation for a demo device (hash-picked by hostname, no RNG draws)."""
    if rack_server:
        channel = "Volume MAK"
    else:
        channel = "Retail" if _h(hostname, "channel") < 0.15 else "OEM"
    product = "ServerStandard" if "server" in os_name.lower() else "Professional"
    key = "".join(_PARTIAL_KEY_CHARS[int(_h(hostname, "pk", i) * len(_PARTIAL_KEY_CHARS))] for i in range(5))
    return map_windows_activation(
        {
            "status_code": _ACTIVATION_CODE.get(hostname, 1),
            "channel": channel,
            "product": f"Windows(R), {product} edition",
            "partial_key": key,
        }
    )


# Agentless branch PCs: the agent rollout has not reached these rooms fully, so Orbit knows them only
# from the RDP servers' session data (discovered_by="rdp"). Hash-picked, never PCs with special demo data.
_AGENTLESS_ROOMS = {("BR1", "R2"), ("BR2", "R2")}
_KEEP_AGENT = {"BR2-R2-PC07"} | set(_EXTRA_PORTS) | set(_EXTRA_SOFTWARE) | _DEFENDER_OFF | set(_DISK_FREE_OVERRIDE)


def demo_serves_branch(n: int) -> str | None:
    """Branch code served by demo RDP server n: 01-05 Branch 1, 06-10 Branch 2, 11-13 Branch 3, rest head office."""
    if n <= 5:
        return "BR1"
    if n <= 10:
        return "BR2"
    if n <= 13:
        return "BR3"
    return None


def demo_agentless(hostname: str) -> bool:
    bcode, rcode = hostname.split("-")[:2]
    return (bcode, rcode) in _AGENTLESS_ROOMS and hostname not in _KEEP_AGENT and _h(hostname, "agentless") < 0.45


def _make_rdp_only(d: Device, ip: str, server_name: str, first_seen: datetime) -> None:
    """Turn a seeded branch PC into an agentless RDP client (same shape the live refresh creates)."""
    key = device_key_for(d.hostname)
    d.device_key = key
    d.serial = key
    d.discovered_by = RDP_SOURCE
    d.hardware = {
        "discovery": {
            "source": RDP_SOURCE,
            "first_seen_at": iso(first_seen),
            "last_client_ip": ip,
            "last_server": server_name,
        }
    }
    d.ips = [{"interface": "RDP client", "ip": ip, "prefix": 32, "mac": "", "gateway": None, "dhcp": False}]
    d.os = d.software = d.open_ports = d.security = None
    d.agent_version = d.mesh_node_id = None


# Network purposes of the demo subnets (net_purpose.py). 10.10.3.0/24 was "seen by agents": purpose not set yet.
DEMO_NET_PURPOSE = {
    "192.168.5.0/24": "office",
    "192.168.72.0/24": "trading",
    "192.168.10.0/24": "management",
    "10.10.1.0/24": "branch",
    "10.10.2.0/24": "branch",
    "10.10.3.0/24": "unknown",
}


def _demo_chassis(hostname: str, dtype: str) -> str:
    if dtype in ("server", "rdp_server"):
        return "rack"
    return "laptop" if hostname.upper().startswith("LAPTOP-") else "desktop"


def _set_demo_guess(d: Device, *, rdp_client_seen: bool = False, users_seen: int = 1, rdp_users: int = 0) -> None:
    """The Pending page's type guess, from the same rules the Zabbix sync uses (type_guess.py)."""
    os_name = str((d.os or {}).get("name") or "")
    guess = guess_device_type(
        os_name=os_name,
        product_type="server" if "server" in os_name.lower() else "workstation",
        chassis=str((d.hardware or {}).get("chassis") or ""),
        users_seen=users_seen,
        rdp_users=rdp_users,
        rdp_client_seen=rdp_client_seen,
    )
    d.type_guess, d.type_guess_reason = guess.type, guess.reason


def _fixed_inventory(
    hostname: str, serial: str, server_os: bool, ips: list[tuple[str, str, str | None]], now: datetime
) -> dict[str, Any]:
    """Inventory without RNG draws: a Gigabyte desktop (like the dev PC) with Server 2022, or a Dell with Windows 10."""
    if server_os:
        manu, model, cpu, cores = SERVER_MODEL
        ram, os_ = 32, {"name": "Windows Server 2022 Standard", "version": "21H2", "build": "20348.2762"}
    else:
        manu, model, cpu, cores = PC_MODELS[0]
        ram, os_ = 8, {"name": "Windows 10 Pro", "version": "22H2", "build": "19045.4894"}
    os_["install_date"] = (now - timedelta(days=400)).strftime("%Y-%m-%dT00:00:00Z")
    os_["last_boot_at"] = None
    os_["windows_activation"] = demo_activation(hostname, False, os_["name"])
    ports = [{"proto": "tcp", "port": 135, "address": "0.0.0.0", "process": "svchost.exe"}]
    if server_os:
        ports += [
            {"proto": "tcp", "port": 3389, "address": "0.0.0.0", "process": "svchost.exe"},
            {"proto": "udp", "port": 3389, "address": "0.0.0.0", "process": "svchost.exe"},
        ]
    return {
        "hardware": {
            "manufacturer": manu,
            "model": model,
            "cpu": cpu,
            "cpu_cores": cores,
            "ram_gb": ram,
            "disks": [{"name": "C:", "size_gb": 237.9, "free_gb": 142.3, "media": "SSD"}],
            "physical_disks": _demo_physical_disks(hostname, [{"size_gb": 237.9, "media": "SSD"}]),
            "bios_serial": serial,
            "chassis": "desktop",
        },
        "os": os_,
        "ips": [
            {"interface": iface, "ip": ip, "prefix": 24, "mac": "", "gateway": gw, "dhcp": False}
            for iface, ip, gw in ips
        ],
        "software": [
            {"name": n, "version": v, "publisher": p, "installed_on": (now - timedelta(days=90)).strftime("%Y-%m-%d")}
            for n, v, p in BASE_SOFTWARE
        ],
        "open_ports": ports,
        "security": {
            "antivirus": {"name": "Microsoft Defender Antivirus", "enabled": True, "up_to_date": True},
            "windows_update": {
                "pending_count": 0,
                "last_installed_at": (now - timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        },
    }


def _add_trading_examples(db: Session, rooms: dict[tuple[str, str], Room], now: datetime) -> None:
    """Demo of the shared PC type and the trading LAN (no RNG: added after every random draw).

    - DEMO_SHARED_PC: a Windows Server desktop that several people use, on the office LAN and the trading LAN.
    - DEMO_TRADING_PC: a dealer PC on the trading LAN only: "LAN only" there is normal.
    - DEMO_PENDING_SHARED: a new agent device whose guess is "Shared PC" (Pending page).
    """
    room = rooms[("HO", "R1")]
    examples: list[tuple[str, str, str, bool, list[tuple[str, str, str | None]]]] = [
        (
            DEMO_SHARED_PC,
            "shared_pc",
            "approved",
            True,
            [("Ethernet", "192.168.5.231", "192.168.5.1"), ("Ethernet 2", "192.168.72.231", None)],
        ),
        (DEMO_TRADING_PC, "pc", "approved", False, [("Ethernet", "192.168.72.101", None)]),
        (
            DEMO_PENDING_SHARED,
            "shared_pc",
            "pending",
            True,
            [("Ethernet", "192.168.5.232", "192.168.5.1"), ("Ethernet 2", "192.168.72.232", None)],
        ),
    ]
    for i, (hostname, dtype, state, server_os, ips) in enumerate(examples):
        serial = f"DEMO-TRD-{i + 1:03d}"
        d = Device(
            device_key=serial,
            serial=serial,
            hostname=hostname,
            type=dtype,
            state=state,
            room_id=room.id if state == "approved" else None,
            discovered_by="agent",
            primary_ip=ips[0][1],
            approved_at=now - timedelta(days=12) if state == "approved" else None,
            created_at=now - timedelta(days=12) if state == "approved" else now - timedelta(hours=3),
            last_seen_at=now - timedelta(minutes=2),
            agent_version="7.0.4",
            mesh_node_id=f"node//DEMOTRD{i + 1:03d}",
        )
        for k, v in _fixed_inventory(hostname, serial, server_os, ips, now).items():
            setattr(d, k, v)
        if hostname == DEMO_TRADING_PC:
            # No internet on the trading LAN, and Windows Update is off there: "not reported" on the Security page.
            d.security = {**(d.security or {}), "windows_update": None}
        if server_os:
            _set_demo_guess(d, users_seen=3, rdp_users=2)
        db.add(d)
        db.flush()
        if state == "pending":
            db.add(
                Event(
                    at=d.created_at,
                    severity="info",
                    kind="new_device",
                    title=f"New device waiting for approval: {hostname}",
                    device_id=d.id,
                )
            )


def _demo_physical_disks(hostname: str, disks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Physical disks with health/SMART for demo mode (what agent 0.2.3 reports). Built from the logical disks;
    a few hosts (see _DISK_HEALTH) get a failing, worn or hot disk."""
    override = _DISK_HEALTH.get(hostname)
    out: list[dict[str, Any]] = []
    for i, d in enumerate(disks):
        ssd = str(d.get("media", "")).upper() == "SSD"
        pd: dict[str, Any] = {
            "model": "Samsung SSD 870 EVO 500GB" if ssd else "Seagate BarraCuda 1TB",
            "serial": f"S{hostname.replace('-', '')}{i}",
            "size_gb": d.get("size_gb"),
            "media": "ssd" if ssd else "hdd",
            "health": "healthy",
            "operational_status": "OK",
            "predict_failure": False,
            "temperature_c": 38 + i * 3,
            "wear_pct": 6 + i * 2 if ssd else None,
            "power_on_hours": 9000 + i * 1200,
            "read_errors": 0,
            "write_errors": 0,
        }
        if override and i == 0:
            pd.update(override)
        out.append(pd)
    return out


def _security_variety(
    hostname: str,
    software: list[dict[str, Any]],
    ports: list[dict[str, Any]],
    security: dict[str, Any],
    disks: list[dict[str, Any]],
) -> None:
    now = utcnow()
    for proto, port, address, process in _EXTRA_PORTS.get(hostname, []):
        ports.append({"proto": proto, "port": port, "address": address, "process": process})
    if hostname in _EXTRA_SOFTWARE:
        n, v, p = _EXTRA_SOFTWARE[hostname]
        installed = (now - timedelta(days=2 + int(_h(hostname, "swd") * 20))).strftime("%Y-%m-%d")
        software.append({"name": n, "version": v, "publisher": p, "installed_on": installed})
    if hostname in _DEFENDER_OFF:
        security["antivirus"]["enabled"] = False
    if hostname in _OTHER_AV:  # request 139: a PC with another antivirus (the device page notice)
        security["antivirus"]["name"] = _OTHER_AV[hostname]
    wu = security["windows_update"]
    if hostname in _MANY_UPDATES:
        wu["pending_count"] = _MANY_UPDATES[hostname]
    elif wu["pending_count"] and _h(hostname, "wu") < 0.8:
        # Most PCs with pending updates still installed something recently.
        wu["last_installed_at"] = (now - timedelta(days=3 + int(_h(hostname, "wud") * 18))).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    if hostname in _DISK_FREE_OVERRIDE and disks:
        disks[0]["free_gb"] = round(disks[0]["size_gb"] * _DISK_FREE_OVERRIDE[hostname], 1)


def _inventory(rng: random.Random, hostname: str, dtype: str, ip: str, gateway: str, serial: str) -> dict[str, Any]:
    now = utcnow()
    server = dtype in ("server", "rdp_server")
    manu, model, cpu, cores = SERVER_MODEL if server else rng.choice(PC_MODELS)
    ram = rng.choice([32, 64]) if server else rng.choice([8, 8, 16])
    size = rng.choice([476.9, 953.9]) if server else rng.choice([237.9, 476.9])
    free_ratio = 0.05 if rng.random() < 0.04 else rng.uniform(0.2, 0.7)
    disks = [{"name": "C:", "size_gb": size, "free_gb": round(size * free_ratio, 1), "media": "SSD"}]
    if server:
        disks.append(
            {"name": "E:", "size_gb": 931.5, "free_gb": round(931.5 * rng.uniform(0.3, 0.6), 1), "media": "HDD"}
        )
    if server:
        os_ = {
            "name": "Windows Server 2022 Standard",
            "version": "21H2",
            "build": f"20348.{rng.choice([2655, 2700, 2762])}",
        }
    elif rng.random() < 0.3:
        os_ = {"name": "Windows 11 Pro", "version": "23H2", "build": f"22631.{rng.choice([4037, 4169, 4249])}"}
    else:
        os_ = {"name": "Windows 10 Pro", "version": "22H2", "build": f"19045.{rng.choice([4780, 4842, 4894])}"}
    os_["install_date"] = (now - timedelta(days=rng.randrange(200, 1500))).strftime("%Y-%m-%dT00:00:00Z")
    os_["last_boot_at"] = None
    os_["windows_activation"] = demo_activation(hostname, server, os_["name"])  # no RNG draw
    prefix = 24
    ips = [
        {"interface": "Ethernet", "ip": ip, "prefix": prefix, "mac": _mac(rng), "gateway": gateway, "dhcp": not server}
    ]
    if server and dtype == "rdp_server" and rng.random() < 0.3:
        ips.append(
            {
                "interface": "Ethernet 2",
                "ip": ip.replace("192.168.72.", "192.168.10."),
                "prefix": 24,
                "mac": _mac(rng),
                "gateway": None,
                "dhcp": False,
            }
        )
    software = [
        {
            "name": n,
            "version": v,
            "publisher": p,
            "installed_on": (now - timedelta(days=rng.randrange(10, 400))).strftime("%Y-%m-%d"),
        }
        for n, v, p in BASE_SOFTWARE
    ]
    for n, v, p in EXTRA_SOFTWARE:
        chance = 0.06 if n == "AnyDesk" else 0.4
        if rng.random() < chance:
            software.append(
                {
                    "name": n,
                    "version": v,
                    "publisher": p,
                    "installed_on": (now - timedelta(days=rng.randrange(1, 60))).strftime("%Y-%m-%d"),
                }
            )
    ports = [
        {"proto": "tcp", "port": 135, "address": "0.0.0.0", "process": "svchost.exe"},
        {"proto": "udp", "port": 5353, "address": "0.0.0.0", "process": "svchost.exe"},
    ]
    if server or _h(hostname, "smb") < 0.12:  # file sharing turned on
        ports += [
            {"proto": "tcp", "port": 139, "address": ip, "process": "System"},
            {"proto": "tcp", "port": 445, "address": "0.0.0.0", "process": "System"},
        ]
    if server:
        ports += [
            {"proto": "tcp", "port": 3389, "address": "0.0.0.0", "process": "svchost.exe"},
            {"proto": "udp", "port": 3389, "address": "0.0.0.0", "process": "svchost.exe"},
        ]
    if any(s["name"] == "AnyDesk" for s in software):
        ports.append({"proto": "tcp", "port": 7070, "address": "0.0.0.0", "process": "AnyDesk.exe"})
    security = {
        "antivirus": {
            "name": "Microsoft Defender Antivirus",
            "enabled": rng.random() > 0.02,
            "up_to_date": rng.random() > 0.08,
        },
        "windows_update": {
            "pending_count": rng.choice([0, 0, 0, 1, 2, 5]),
            "last_installed_at": (now - timedelta(days=rng.randrange(1, 45))).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }
    _security_variety(hostname, software, ports, security, disks)
    return {
        "hardware": {
            "manufacturer": manu,
            "model": model,
            "cpu": cpu,
            "cpu_cores": cores,
            "ram_gb": ram,
            "disks": disks,
            "physical_disks": _demo_physical_disks(hostname, disks),
            "bios_serial": serial,
        },
        "os": os_,
        "ips": ips,
        "software": software,
        "open_ports": ports,
        "security": security,
    }


def seed_demo(db: Session) -> None:
    rng = random.Random(20260924)
    now = utcnow()

    branches: dict[str, Branch] = {}
    rooms: dict[tuple[str, str], Room] = {}
    for code, name, is_ho, room_defs in LAYOUT:
        b = Branch(name=name, code=code, is_head_office=is_ho)
        db.add(b)
        db.flush()
        branches[code] = b
        for rcode, rname, _count in room_defs:
            r = Room(branch_id=b.id, name=rname, code=rcode)
            db.add(r)
            db.flush()
            rooms[(code, rcode)] = r

    # Firewalls
    fw_defs = [
        ("HO-FGT-01", "fortigate", "FortiGate 40F", "192.168.10.1", "HO", "v7.2.8 build1639 (GA)"),
        (WARNING_FIREWALL_NAME, "sophos", "XGS 116", "192.168.10.2", "HO", "SFOS 20.0.1 MR-1"),
        ("BR1-FGT-01", "fortigate", "FortiGate 40F", "10.10.1.1", "BR1", "v7.2.8 build1639 (GA)"),
        ("BR2-SOPHOS-01", "sophos", "XGS 116", "10.10.2.1", "BR2", "SFOS 20.0.1 MR-1"),
    ]
    fws: dict[str, Firewall] = {}
    for name, brand, model, ip, bcode, firmware in fw_defs:
        fw = Firewall(name=name, brand=brand, model=model, mgmt_ip=ip, branch_id=branches[bcode].id, firmware=firmware)
        db.add(fw)
        db.flush()
        fws[name] = fw

    # Networks
    net_defs = [
        ("192.168.5.0/24", "HO office LAN", "firewall", "HO-FGT-01", "HO", None, "192.168.5.1", 5),
        ("192.168.72.0/24", "HO trading LAN", "firewall", "HO-FGT-01", "HO", ("HO", "SR"), "192.168.72.1", 72),
        ("192.168.10.0/24", "HO management", "manual", WARNING_FIREWALL_NAME, "HO", ("HO", "SR"), "192.168.10.1", 10),
        ("10.10.1.0/24", "Branch 1 LAN", "firewall", "BR1-FGT-01", "BR1", None, "10.10.1.1", None),
        ("10.10.2.0/24", "Branch 2 LAN", "firewall", "BR2-SOPHOS-01", "BR2", None, "10.10.2.1", None),
        ("10.10.3.0/24", "Branch 3 LAN", "agent", None, "BR3", None, "10.10.3.1", None),
    ]
    for cidr, name, source, fwname, bcode, room_key, gw, vlan in net_defs:
        db.add(
            Network(
                cidr=cidr,
                name=name,
                source=source,
                firewall_id=fws[fwname].id if fwname else None,
                branch_id=branches[bcode].id,
                room_id=rooms[room_key].id if room_key else None,
                gateway=gw,
                vlan=vlan,
                purpose=DEMO_NET_PURPOSE.get(cidr, "office"),
            )
        )

    # Lines
    line_defs = [
        (
            "Airtel Leased Line",
            "internet",
            "Airtel",
            "AIR/LL/004512",
            100,
            "HO",
            "203.0.113.9",
            [f"203.0.113.{i}" for i in range(10, 15)],
            "HO-FGT-01",
            "wan1",
            "1800-103-4444",
        ),
        (
            DEGRADED_LINE_NAME,
            "internet",
            "Jio",
            "JIO/ILL/88213",
            100,
            "HO",
            "198.51.100.19",
            [f"198.51.100.{i}" for i in range(20, 25)],
            "HO-FGT-01",
            "wan2",
            "1800-889-9999",
        ),
        (
            "Tata Leased Line",
            "internet",
            "Tata Communications",
            "TCL/ILL/55120",
            50,
            "HO",
            "192.0.2.29",
            [f"192.0.2.{i}" for i in range(30, 35)],
            WARNING_FIREWALL_NAME,
            "Port2",
            "1800-266-1800",
        ),
        ("BR1 Broadband", "broadband", "Airtel Xstream", None, 200, "BR1", None, [], "BR1-FGT-01", "wan1", "121"),
        (
            "BR2 Broadband",
            "broadband",
            "JioFiber",
            None,
            150,
            "BR2",
            None,
            [],
            "BR2-SOPHOS-01",
            "Port2",
            "1800-896-9999",
        ),
    ]
    for name, kind, isp, circuit, speed, bcode, gw, ips, fwname, port, phone in line_defs:
        db.add(
            Line(
                name=name,
                kind=kind,
                isp=isp,
                circuit_id=circuit,
                speed_mbps=speed,
                branch_id=branches[bcode].id,
                gateway_ip=gw,
                static_ips=ips,
                firewall_id=fws[fwname].id,
                firewall_port=port,
                support_phone=phone,
                last_state="degraded" if name == DEGRADED_LINE_NAME else "up",
                last_change_at=now - timedelta(hours=3 if name == DEGRADED_LINE_NAME else 24 * 9),
            )
        )
    # Trading lines: two members over Tata (primary) and Airtel (backup), plus a single BSE colo line.
    phones = {"Tata": "1800-266-1800", "Airtel": "1800-103-4444"}
    for n, (member, segs, provider, role, probe_ips) in enumerate(EXCHANGE_LINES, start=1):
        name = f"{member} {provider}"
        db.add(
            Line(
                name=name,
                kind="exchange",
                isp=provider,
                member=member,
                segments=segs,
                exchange=segs[0],
                circuit_id=f"{'TCL' if provider == 'Tata' else 'AIR'}/TRD/{4100 + n}",
                speed_mbps=10 if len(segs) > 1 else 4,
                branch_id=branches["HO"].id,
                static_ips=[],
                probe_ips=probe_ips,
                pair_role=role,
                support_phone=phones[provider],
                last_state="degraded" if name == DEGRADED_EXCHANGE_LINE else "up",
                last_change_at=now - timedelta(hours=2 if name == DEGRADED_EXCHANGE_LINE else 24 * 12),
            )
        )

    devices: list[Device] = []

    def add_device(
        hostname: str, dtype: str, room: Room | None, ip: str, gateway: str, state: str = "approved", agent: bool = True
    ) -> Device:
        serial = _serial(rng, "SGH" if dtype in ("server", "rdp_server") else "")
        d = Device(
            device_key=serial,
            serial=serial,
            hostname=hostname,
            type=dtype,
            state=state,
            room_id=room.id if room else None,
            discovered_by="agent" if agent else "manual",
            primary_ip=ip,
            approved_at=now - timedelta(days=30) if state == "approved" else None,
            created_at=now - timedelta(days=30) if state == "approved" else now - timedelta(hours=rng.randrange(1, 40)),
            last_seen_at=now - timedelta(minutes=rng.randrange(1, 600)),
        )
        if agent:
            inv = _inventory(rng, hostname, dtype, ip, gateway, serial)
            inv["hardware"]["chassis"] = _demo_chassis(hostname, dtype)  # no RNG draw
            for k, v in inv.items():
                setattr(d, k, v)
            d.agent_version = "7.0.4"
            d.mesh_node_id = "node//" + _serial(rng) + _serial(rng)
            d.zabbix_host_id = None
        else:
            d.ips = [{"interface": "mgmt", "ip": ip, "prefix": 24, "mac": _mac(rng), "gateway": gateway, "dhcp": False}]
        db.add(d)
        devices.append(d)
        return d

    # PCs
    for code, _name, is_ho, room_defs in LAYOUT:
        if not is_ho:
            continue
        host_n = 20
        for rcode, _rname, count in room_defs:
            for i in range(1, count + 1):
                add_device(
                    f"{code}-{rcode}-PC{i:02d}", "pc", rooms[(code, rcode)], f"192.168.5.{host_n}", "192.168.5.1"
                )
                host_n += 1
    agentless: list[Device] = []
    for k, (hostname, ip) in enumerate(branch_clients()):
        bcode, rcode = hostname.split("-")[:2]
        # add_device runs in full either way, so the random draws (and all other demo data) stay the same.
        d = add_device(hostname, "rdp_client", rooms[(bcode, rcode)], ip, f"{BRANCH_SUBNET[bcode]}.1")
        if demo_agentless(hostname):
            _make_rdp_only(d, ip, rdp_server_name(k % RDP_SERVER_COUNT + 1), now - timedelta(days=30))
            agentless.append(d)

    sr = rooms[("HO", "SR")]
    for n in range(1, RDP_SERVER_COUNT + 1):
        server = add_device(rdp_server_name(n), "rdp_server", sr, f"192.168.72.{10 + n}", "192.168.72.1")
        served = demo_serves_branch(n)
        if served:
            server.serves_branch_id = branches[served].id
    add_device("HO-SR-FS01", "server", sr, "192.168.72.5", "192.168.72.1")
    add_device("HO-SR-APP01", "server", sr, "192.168.72.6", "192.168.72.1")

    # Agentless (manual) devices
    add_device("HO-SR-SW01", "switch", sr, "192.168.10.11", "192.168.10.1", agent=False)
    add_device("HO-SR-SW02", "switch", sr, "192.168.10.12", "192.168.10.1", agent=False)
    add_device("BR1-R1-SW01", "switch", rooms[("BR1", "R1")], "10.10.1.2", "10.10.1.1", agent=False)
    add_device("BR2-R1-SW01", "switch", rooms[("BR2", "R1")], "10.10.2.2", "10.10.2.1", agent=False)
    add_device("HO-R1-PRN01", "printer", rooms[("HO", "R1")], "192.168.5.240", "192.168.5.1", agent=False)
    add_device("HO-R2-PRN01", "printer", rooms[("HO", "R2")], "192.168.5.241", "192.168.5.1", agent=False)
    add_device("BR1-R2-PRN01", "printer", rooms[("BR1", "R2")], "10.10.1.240", "10.10.1.1", agent=False)

    # Pending devices (agent installed, waiting for approval)
    pending = [
        ("HO-R2-PC26", "pc", "192.168.5.95"),
        ("BR1-R2-PC19", "rdp_client", "10.10.1.150"),
        ("BR3-R1-PC16", "rdp_client", "10.10.3.130"),
        ("HO-R3-PC16", "pc", "192.168.5.96"),
        ("DESKTOP-7GH2K1Q", "pc", "192.168.5.97"),
        ("LAPTOP-SALES04", "pc", "192.168.5.98"),
    ]
    for hostname, dtype, ip in pending:
        gw = ip.rsplit(".", 1)[0] + ".1"
        d = add_device(hostname, dtype, None, ip, gw, state="pending")
        _set_demo_guess(d, rdp_client_seen=dtype == "rdp_client")
        db.flush()
        db.add(
            Event(
                at=d.created_at,
                severity="info",
                kind="new_device",
                title=f"New device waiting for approval: {hostname}",
                device_id=d.id,
            )
        )

    # Unknown devices from the network scan (no agent)
    for ip, mac, kind in (
        ("192.168.5.201", "3C-52-82-1A-7F-02", "printer"),
        ("192.168.5.202", "B8-27-EB-44-10-9C", "linux"),
        ("10.10.2.180", "F4-8E-38-C2-11-AB", "unknown"),
    ):
        d = Device(
            device_key=f"SCAN-{mac}",
            serial=f"SCAN-{mac}",
            hostname=ip,
            type="unknown",
            state="pending",
            discovered_by="scan",
            primary_ip=ip,
            ips=[{"interface": "scan", "ip": ip, "prefix": 24, "mac": mac, "gateway": None, "dhcp": True}],
            hardware={"discovery": {"kind": kind}},
            created_at=now - timedelta(hours=rng.randrange(1, 30)),
            last_seen_at=now - timedelta(minutes=rng.randrange(1, 90)),
            notes="Found by network scan",
        )
        db.add(d)
        db.flush()
        db.add(
            Event(
                at=d.created_at,
                severity="info",
                kind="new_device",
                title=f"Unknown device found on the network: {ip}",
                device_id=d.id,
            )
        )

    db.flush()

    # RDP history (ended sessions over the last 7 days)
    by_name = {d.hostname: d for d in devices}
    clients = branch_clients()
    procs = ["Tally.exe", "chrome.exe", "EXCEL.EXE", "WINWORD.EXE", "explorer.exe"]
    for day in range(1, 8):
        for k, (client, ip) in enumerate(clients):
            if rng.random() < 0.15:
                continue
            server = by_name[rdp_server_name(k % RDP_SERVER_COUNT + 1)]
            logon = (now - timedelta(days=day)).replace(hour=3, minute=30, second=0) + timedelta(
                minutes=rng.randrange(0, 90)
            )
            ended = logon + timedelta(hours=rng.uniform(3, 9))
            db.add(
                RdpSession(
                    server_id=server.id,
                    session_id=rng.randrange(2, 250),
                    username=user_for(client),
                    state="disconnected",
                    client_name=client,
                    client_ip=ip,
                    client_device_id=by_name[client].id,
                    logon_at=logon,
                    idle_seconds=None,
                    ended_at=ended,
                    processes=[
                        {"name": p, "title": None, "cpu_pct": None, "mem_mb": None} for p in rng.sample(procs, 3)
                    ],
                    updated_at=ended,
                )
            )

    # Recent events
    sample_events = [
        (26, "warning", "device_offline", "BR2-R2-PC07 is offline", by_name["BR2-R2-PC07"].id, None, None),
        (25, "info", "device_online", "BR2-R2-PC07 is back online", by_name["BR2-R2-PC07"].id, None, None),
        (20, "critical", "line_down", "Jio Leased Line is down", None, "line2", None),
        (19, "info", "line_up", "Jio Leased Line is up again", None, "line2", None),
        (14, "warning", "firewall_health", f"{WARNING_FIREWALL_NAME} CPU above 80%", None, None, WARNING_FIREWALL_NAME),
        (
            9,
            "critical",
            "room_switch_suspect",
            "All 15 PCs in BR3-R1 Office are offline. Room switch down?",
            None,
            None,
            None,
        ),
        (8, "info", "device_online", "BR3-R1-PC01 is back online", by_name["BR3-R1-PC01"].id, None, None),
        (5, "warning", "device_offline", "HO-SR-RDP07 is offline", by_name["HO-SR-RDP07"].id, None, None),
        (4, "info", "device_online", "HO-SR-RDP07 is back online", by_name["HO-SR-RDP07"].id, None, None),
        (3, "warning", "line_down", "Jio Leased Line has high latency and packet loss", None, "line2", None),
    ]
    line2 = db.scalar(select(Line).where(Line.name == DEGRADED_LINE_NAME))
    for hours, sev, kind, title, dev_id, line_key, fw_key in sample_events:
        db.add(
            Event(
                at=now - timedelta(hours=hours),
                severity=sev,
                kind=kind,
                title=title,
                device_id=dev_id,
                line_id=line2.id if line_key and line2 else None,
                firewall_id=fws[fw_key].id if fw_key else None,
                room_id=rooms[("BR3", "R1")].id if kind == "room_switch_suspect" else None,
            )
        )
    member_b = db.scalar(select(Line).where(Line.name == "Member B Tata"))
    if member_b is not None:
        for hours, sev, kind, title in (
            (30, "warning", "exchange_on_backup", "Member B running on backup (Airtel)"),
            (29, "info", "exchange_restored", "Member B connectivity restored"),
        ):
            db.add(Event(at=now - timedelta(hours=hours), severity=sev, kind=kind, title=title, line_id=member_b.id))
    # The trading lines are pinged from a server on the trading network (the agent method).
    checker = by_name.get(DEMO_LINE_CHECKER)
    for ln in db.scalars(select(Line).where(Line.kind == "exchange")).all():
        ln.check_method = "agent"
        ln.check_device_id = checker.id if checker is not None else None
    if agentless:
        first = agentless[0]
        bcode, rcode = first.hostname.split("-")[:2]
        db.add(
            Event(
                at=now - timedelta(hours=2),
                severity="info",
                kind="new_device",
                title=f"New PC seen as an RDP client: {first.hostname} ({first.primary_ip})"
                f" in {branches[bcode].name} → {rooms[(bcode, rcode)].name}",
                device_id=first.id,
                room_id=first.room_id,
            )
        )
    # A shared PC and a trading-LAN PC (after every RNG draw, so the rest of the demo data stays the same).
    _add_trading_examples(db, rooms, now)
    # Subnets the demo agents report that no network covers yet (same rule as the Zabbix sync).
    db.flush()
    ensure_agent_networks(db)

    # Login history (last 14 days), the shared PC too (its own RDP users, reconnects and linked logons)
    shared = list(db.scalars(select(Device).where(Device.type == "shared_pc", Device.state == "approved")).all())
    logon_rows = demo_logon_rows(devices + shared, now)
    if logon_rows:
        db.execute(insert(LogonEvent), logon_rows)
    # Demo MeshCentral link (Phase 2): every agent device gets a node id the fake MeshCentral answers for, so remote
    # sessions, power, scripts and screenshots work in demo mode. After every RNG draw, so the rest stays the same.
    db.flush()
    for d in db.scalars(select(Device).where(Device.discovered_by == "agent", Device.mesh_node_id.is_not(None))):
        d.mesh_node_id = f"node//demo-{d.id}"
    _seed_control_library(db, now)
    # Phase 2b: an install code, a pending PC from Orbit Setup and a few PCs whose users agreed at install.
    seed_demo_setup(db, now)
    # Phase 2b, agent 0.2.4 data: monitors, printers, Wi-Fi, BitLocker, admins, screen lock, firewall on the agent
    # devices, and 30 days of work hours, app usage and PC events (app/demo_pc_data.py; no RNG draws).
    for d in db.scalars(select(Device).where(Device.discovered_by == "agent")):
        apply_pc_fields(d)
    db.flush()
    seed_pc_data(db, now)
    # Phase 3: restriction profiles (a small pilot enforces a few settings), assignments, reported states, drift
    # history, blocked USB drives and unlocks (app/restrictions.py; no RNG draws, no events).
    seed_restrictions_demo(db, now)
    # "Ask IT for USB access": two requests waiting for IT, one approved, one declined, one expired (no events).
    seed_usb_requests_demo(db, now)
    db.commit()


DEMO_SCRIPTS = [
    (
        "Show free disk space",
        "Lists every fixed disk with its size and free space.",
        "powershell",
        "Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' |\n"
        "    Select-Object DeviceID, @{n='Size GB'; e={[math]::Round($_.Size / 1GB, 1)}},"
        " @{n='Free GB'; e={[math]::Round($_.FreeSpace / 1GB, 1)}} |\n"
        "    Format-Table -AutoSize | Out-String -Width 120\n",
        60,
    ),
    ("Flush the DNS cache", "Clears the PC's DNS cache (ipconfig /flushdns).", "cmd", "ipconfig /flushdns\n", 30),
]


def _seed_control_library(db: Session, now: datetime) -> None:
    """Phase 2 demo: two harmless library scripts and one software package record (no file: demo installs are
    simulated by the stand-in MeshCentral). Kept when they exist already (a reseed with --force)."""
    import hashlib

    from .models import Script, SoftwarePackage

    have = set(db.scalars(select(Script.name)))
    for name, description, shell, body, timeout in DEMO_SCRIPTS:
        if name in have:
            continue
        db.add(
            Script(
                name=name,
                description=description,
                shell=shell,
                body=body,
                run_as="system",
                timeout_seconds=timeout,
                sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
                version=1,
                created_by="admin",
                created_at=now - timedelta(days=2),
                updated_by="admin",
                updated_at=now - timedelta(days=2),
            )
        )
    if db.scalar(select(SoftwarePackage.id).where(SoftwarePackage.name == "7-Zip")) is not None:
        return
    sha = hashlib.sha256(b"orbit demo package 7-Zip 24.08").hexdigest()
    db.add(
        SoftwarePackage(
            name="7-Zip",
            version="24.08",
            kind="msi",
            file_name="7z2408-x64.msi",
            stored_name=f"{sha}.msi",
            size_bytes=1_966_080,
            sha256=sha,
            install_args="/qn /norestart",
            detect_name="7-Zip 24",
            notes="Demo package: the file is not on this server.",
            created_by="admin",
            created_at=now - timedelta(days=1),
        )
    )


def is_empty(db: Session) -> bool:
    return (db.scalar(select(func.count()).select_from(Branch)) or 0) == 0


def wipe_inventory(db: Session) -> None:
    # Lines before devices: an exchange line points at its checker device. Enrollments and install codes point at
    # devices, rooms and branches (Phase 2b).
    setup_rows = (Enrollment, InstallCode)
    pc_rows = (UserActivityDay, AppUsageDay, DeviceEvent)  # agent 0.2.4 data, per device
    from .models import (
        RestrictionAssignment,
        RestrictionBlocked,
        RestrictionDeviceStatus,
        RestrictionEnforce,
        RestrictionException,
        RestrictionProfile,
        RestrictionRequest,
        RestrictionRequestToken,
        RestrictionState,
        RestrictionStateChange,
        RestrictionUnlock,
    )

    # Phase 3 restrictions: per device rows, and the assignments / profiles (the demo seed makes them again). USB access
    # requests first: an approved one points at its unlock.
    restriction_rows = (
        RestrictionRequest,
        RestrictionRequestToken,
        RestrictionState,
        RestrictionStateChange,
        RestrictionBlocked,
        RestrictionDeviceStatus,
        RestrictionUnlock,
        RestrictionEnforce,
        RestrictionException,
        RestrictionAssignment,
        RestrictionProfile,
    )
    for model in restriction_rows:
        db.execute(delete(model))
    for model in (*setup_rows, *pc_rows, LogonEvent, RdpSession, Event, Line, Device, Network, Firewall, Room, Branch):
        db.execute(delete(model))
    db.execute(delete(AuditLog).where(AuditLog.action.like("seed.%")))
    db.commit()


def main(argv: list[str] | None = None) -> int:
    from .config import get_settings
    from .db import make_engine, make_sessionmaker, run_migrations

    parser = argparse.ArgumentParser(description="Seed Orbit demo data")
    parser.add_argument("--force", action="store_true", help="wipe inventory tables and seed again")
    args = parser.parse_args(argv)
    settings = get_settings()
    run_migrations(settings.database_url)
    engine = make_engine(settings.database_url)
    with make_sessionmaker(engine)() as db:
        if not is_empty(db):
            if not args.force:
                print("Database already has data. Use --force to wipe inventory and seed again.")
                return 1
            wipe_inventory(db)
        seed_demo(db)
        print("Demo data seeded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
