"""Scale data for Orbit's performance test: the real office size with 30 days of history.

It starts from the demo seed (app/seed.py: head office + 3 branches, 150 PCs, 20 RDP servers, 2 servers) and adds:
- 2 more branches (BR4, BR5) with 22 RDP-connected PCs, a switch and a printer each, and 3 more shared PCs;
- real-size inventories: about 100 installed programs and 40 listening ports per agent device (the demo has ~7 and ~5);
- 30 days of history for every device: logons (with screen locks, RDP reconnects and unlocks), ended RDP sessions,
  online/offline events, data used per card and day, sites per device and day (firewall logs), work hours, app usage
  (about a dozen apps per user and day) and PC events;
- control jobs (a night shutdown of every PC, screenshots, restarts, scripts, installs, messages, Windows updates) with
  their devices, the audit log those actions write, a second super admin and staff accounts, install codes and Orbit
  Setup enrollments.

Values come from a fixed random seed and host-name hashes, so two runs give the same rows (relative to the day they
run). The stored data-usage and site rows are read only when the provider is not "demo" (tests/load/scale_server.py).

Run it from the backend folder with ORBIT_DATABASE_URL set (README, "Load test"):

    .\\.venv\\Scripts\\python.exe -m tests.load.scale_seed --reset
    .\\.venv\\Scripts\\python.exe -m tests.load.scale_seed --reset --days 365   # a year of the never-pruned tables

--days N: logons, RDP sessions, events, data used (at most 400 days), sites (at most 90), jobs and the audit log get N
days (a year: about 1 minute and 420 MB of PostgreSQL); work hours and app usage stay 30 days.

Staff account for scoped checks: scale.staff / scale-staff-pass-1 (Branch 1 plus the head office's Accounts room).
"""

from __future__ import annotations

import argparse
import hashlib
import random
import sys
import time
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, insert, select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session, joinedload

from app import data_usage as du
from app import demo_logons, demo_pc_data
from app import site_usage as su
from app.agent_updates import seed_demo as seed_demo_agent_updates
from app.bootstrap import ensure_admin
from app.config import get_settings
from app.data_usage import NetLookup, _day_fraction, _demo_full_day, device_cards, ist_today
from app.db import Base, make_engine, make_sessionmaker, run_migrations
from app.market_hours import IST as IST_ZONE
from app.models import (
    AppUsageDay,
    AuditLog,
    Branch,
    ControlJob,
    ControlJobTarget,
    Device,
    DeviceDataUsage,
    DeviceEvent,
    Enrollment,
    Event,
    Firewall,
    InstallCode,
    Line,
    LogonEvent,
    Network,
    PowerSchedule,
    RdpSession,
    Room,
    SiteUsage,
    User,
    UserActivityDay,
)
from app.providers.demo import RDP_SERVER_COUNT, _h, branch_clients, rdp_server_name, user_for
from app.security import hash_password
from app.seed import _demo_chassis, _inventory, _serial, seed_demo
from app.site_usage import _demo_source_day

DAYS = 30
IST = demo_pc_data.IST
CHUNK = 5000
SCALE_MARK = "BR5"  # the last branch this script adds: its presence means the scale data is there

# (code, name, subnet, [(room code, room name, PCs)]): branch PCs that work on the head office RDP servers.
NEW_BRANCHES: list[tuple[str, str, str, list[tuple[str, str, int]]]] = [
    ("BR4", "Branch 4", "10.10.4", [("R1", "Dealing", 7), ("R2", "Back office", 6)]),
    ("BR5", "Branch 5", "10.10.5", [("R1", "Office", 9)]),
]
NEW_BRANCH_SERVERS = {"BR4": (14, 15), "BR5": (16, 17)}  # the RDP servers they use (and that serve them)
EXTRA_SHARED = [
    ("HO-R2-SPC02", ("HO", "R2"), "192.168.5.233"),
    ("HO-R3-SPC03", ("HO", "R3"), "192.168.5.234"),
    ("HO-R1-SPC04", ("HO", "R1"), "192.168.5.235"),
]
STAFF_USER = "scale.staff"
STAFF_PASSWORD = "scale-staff-pass-1"  # a throw-away test account on a local test database only
OTHER_STAFF = ["ravi.it", "meena.it", "arun.br1", "kavita.br2", "deepak.br3", "neha.ho", "amit.ho"]

# Long-tail apps (process, product) on top of the demo mixes: a real day has about a dozen foreground apps.
EXTRA_APPS = [
    ("notepad", "Notepad"),
    ("calc", "Calculator"),
    ("mspaint", "Paint"),
    ("snippingtool", "Snipping Tool"),
    ("teams", "Microsoft Teams"),
    ("onedrive", "Microsoft OneDrive"),
    ("powerpnt", "Microsoft PowerPoint"),
    ("acrobat", "Adobe Acrobat"),
    ("anydesk", "AnyDesk"),
    ("winrar", "WinRAR"),
    ("7zfm", "7-Zip File Manager"),
    ("vlc", "VLC media player"),
    ("telegram", "Telegram Desktop"),
    ("zoom", "Zoom"),
    ("firefox", "Mozilla Firefox"),
    ("taskmgr", "Task Manager"),
    ("cmd", "Windows Command Processor"),
    ("control", "Control Panel"),
    ("systemsettings", "Settings"),
    ("photos", "Microsoft Photos"),
    ("odin", "ODIN Diet"),
    ("nesttrader", "NEST Trader"),
    ("busy", "BUSY Accounting"),
    ("marg", "Marg ERP"),
    ("tradingview", "TradingView"),
    ("keka", "Keka HR"),
    ("whatsapp", "WhatsApp"),
    ("excel", "Microsoft Excel"),
]
# Long-tail sites (domain, app, category) on top of the demo list.
EXTRA_SITES = [
    (f"{name}.{tld}", None, cat)
    for name, tld, cat in [
        ("akamaized", "net", "Content Delivery"),
        ("cloudfront", "net", "Content Delivery"),
        ("googleapis", "com", "Information Technology"),
        ("live", "com", "Web-based Email"),
        ("outlook", "com", "Web-based Email"),
        ("linkedin", "com", "Social Networking"),
        ("facebook", "com", "Social Networking"),
        ("instagram", "com", "Social Networking"),
        ("twitter", "com", "Social Networking"),
        ("zerodha", "com", "Finance and Banking"),
        ("icicibank", "com", "Finance and Banking"),
        ("hdfcbank", "com", "Finance and Banking"),
        ("sbi", "co.in", "Finance and Banking"),
        ("gst", "gov.in", "Government and Legal Organizations"),
        ("incometax", "gov.in", "Government and Legal Organizations"),
        ("sebi", "gov.in", "Government and Legal Organizations"),
        ("cdslindia", "com", "Finance and Banking"),
        ("nsdl", "co.in", "Finance and Banking"),
        ("economictimes", "com", "News and Media"),
        ("livemint", "com", "News and Media"),
        ("ndtv", "com", "News and Media"),
        ("hindustantimes", "com", "News and Media"),
        ("amazon", "in", "Shopping"),
        ("flipkart", "com", "Shopping"),
        ("wikipedia", "org", "Reference"),
        ("stackoverflow", "com", "Information Technology"),
        ("github", "com", "Information Technology"),
        ("adobe", "com", "Information Technology"),
        ("windowsupdate", "com", "Information Technology"),
        ("teamviewer", "com", "Remote Access"),
        ("dropbox", "com", "File Sharing and Storage"),
        ("wetransfer", "com", "File Sharing and Storage"),
        ("spotify", "com", "Streaming Media and Download"),
        ("hotstar", "com", "Streaming Media and Download"),
        ("zoom", "us", "Information Technology"),
        ("slack", "com", "Instant Messaging"),
    ]
]
# Real Windows PCs report 100-250 installed programs and 30-60 listening ports (the demo gives each about 7 and 5).
COMMON_SOFTWARE = [
    *(
        (f"Microsoft Visual C++ {y} Redistributable (x{a}) - {v}", v, "Microsoft Corporation")
        for y, v in (("2008", "9.0.30729"), ("2010", "10.0.40219"), ("2012", "11.0.61030"), ("2013", "12.0.40664"))
        for a in ("86", "64")
    ),
    *(
        (f"Microsoft Visual C++ 2015-2022 {kind} - x{a} 14.38.33135", "14.38.33135", "Microsoft Corporation")
        for kind in ("Redistributable", "Minimum Runtime", "Additional Runtime")
        for a in ("86", "64")
    ),
    ("Microsoft .NET Framework 4.8.1", "4.8.09032", "Microsoft Corporation"),
    ("Microsoft Windows Desktop Runtime - 6.0.25 (x64)", "6.0.25", "Microsoft Corporation"),
    ("Microsoft Windows Desktop Runtime - 8.0.8 (x64)", "8.0.8", "Microsoft Corporation"),
    ("Microsoft Edge", "129.0.2792.52", "Microsoft Corporation"),
    ("Microsoft Edge WebView2 Runtime", "129.0.2792.52", "Microsoft Corporation"),
    ("Microsoft Update Health Tools", "5.72.0.0", "Microsoft Corporation"),
    ("Windows PC Health Check", "3.7.2204", "Microsoft Corporation"),
    ("Microsoft OneDrive", "24.161.0811", "Microsoft Corporation"),
    ("Microsoft Teams Meeting Add-in for Microsoft Office", "1.24.18604", "Microsoft"),
    ("Microsoft 365 Apps for business - en-us", "16.0.17928.20156", "Microsoft Corporation"),
    ("Office 16 Click-to-Run Extensibility Component", "16.0.17928.20156", "Microsoft Corporation"),
    ("Office 16 Click-to-Run Licensing Component", "16.0.17928.20156", "Microsoft Corporation"),
    ("Intel(R) Management Engine Components", "2240.4.1.0", "Intel Corporation"),
    ("Intel(R) Graphics Driver", "31.0.101.4502", "Intel Corporation"),
    ("Intel(R) Chipset Device Software", "10.1.19376.8374", "Intel(R) Corporation"),
    ("Realtek High Definition Audio Driver", "6.0.9381.1", "Realtek Semiconductor Corp."),
    ("Realtek Ethernet Controller Driver", "10.68.815.2023", "Realtek"),
    ("Java 8 Update 421 (64-bit)", "8.0.4210.9", "Oracle Corporation"),
    ("Mozilla Firefox (x64 en-US)", "130.0.1", "Mozilla"),
    ("Mozilla Maintenance Service", "130.0.1", "Mozilla"),
    ("Notepad++ (64-bit x64)", "8.6.9", "Notepad++ Team"),
    ("WinRAR 7.01 (64-bit)", "7.01.0", "win.rar GmbH"),
    ("VLC media player", "3.0.21", "VideoLAN"),
    ("Zoom Workplace", "6.2.0", "Zoom Video Communications, Inc."),
    ("Microsoft Teams classic", "1.7.00.13456", "Microsoft Corporation"),
    ("Adobe Genuine Service", "8.4.0.36", "Adobe Inc."),
    ("Adobe Refresh Manager", "1.8.0", "Adobe Systems Incorporated"),
    ("Google Update Helper", "1.3.36.372", "Google LLC"),
    ("Windows Subsystem for Linux Update", "5.10.102.2", "Microsoft Corporation"),
    ("Microsoft GameInput", "10.1.22621.3036", "Microsoft Corporation"),
    ("Microsoft ODBC Driver 17 for SQL Server", "17.10.6.1", "Microsoft Corporation"),
    ("Microsoft Access database engine 2016 (English)", "16.0.5044.1000", "Microsoft Corporation"),
    ("Crystal Reports Basic Runtime for Visual Studio 2008", "10.5.0.0", "Business Objects"),
    ("XTS Trader Workstation", "1.160.7.964", "Symphony Fintech"),
    ("NEST Trader", "3.15.2", "Thomson Reuters"),
    ("ODIN Diet", "11.3.2.1", "63 moons technologies limited"),
    ("Tally.ERP 9", "6.6.3", "Tally Solutions Pvt. Ltd."),
    ("Epson Scan 2", "6.4.97.0", "Seiko Epson Corporation"),
    ("HP LaserJet Pro M404-M405 Basic Device Software", "48.4.4588", "HP Inc."),
    ("Canon LBP2900", "4.10", "Canon Inc."),
    ("Bonjour", "3.1.0.1", "Apple Inc."),
    ("Apple Mobile Device Support", "17.0.0.12", "Apple Inc."),
    ("Logitech Options", "10.24.3", "Logitech"),
    ("Synaptics Pointing Device Driver", "19.5.35.1", "Synaptics Incorporated"),
    ("Dell SupportAssist", "4.3.1.62133", "Dell Inc."),
    ("Dell Command | Update for Windows Universal", "5.4.0", "Dell Inc."),
    ("HP Support Assistant", "9.32.21.0", "HP Inc."),
    ("Lenovo Vantage Service", "4.1.30.0", "Lenovo Group Ltd."),
    ("Quick Heal Total Security", "23.0.0.13", "Quick Heal Technologies Ltd."),
    ("Microsoft Policy Platform", "68.1.1010.0", "Microsoft Corporation"),
    ("Microsoft Search in Bing", "2.0.2", "Microsoft Corporation"),
    ("Update for Windows 10 for x64-based Systems (KB5001716)", "8.94.0.0", "Microsoft Corporation"),
]
EXTRA_SOFTWARE_POOL = [
    (f"{maker} {product} {n}", f"{n}.{k}.0", maker)
    for k, (maker, product) in enumerate(
        [
            ("Microsoft", "SQL Server Management Studio"),
            ("Adobe", "Photoshop Elements"),
            ("CorelDRAW", "Graphics Suite"),
            ("Autodesk", "DWG TrueView"),
            ("Python", "Launcher"),
            ("Git", "for Windows"),
            ("PuTTY", "release"),
            ("FileZilla", "Client"),
            ("Wireshark", "x64"),
            ("Greenshot", "Screenshot"),
            ("PDF24", "Creator"),
            ("Foxit", "PDF Reader"),
            ("K-Lite", "Codec Pack"),
            ("Skype", "for Desktop"),
            ("Telegram", "Desktop"),
            ("WhatsApp", "Desktop"),
            ("Busy", "Accounting Software"),
            ("Marg", "ERP 9+"),
            ("eMudhra", "Token Driver"),
            ("ePass2003", "Token Manager"),
        ]
    )
    for n in (1, 2, 3, 4, 5, 6)
]
SCRIPT_OUTPUT = (
    "DeviceID Size GB Free GB\n-------- ------- -------\nC:         237.9   142.3\nD:         931.5   611.0\n"
    "Completed in 1.2 s on {host}.\n"
)


def _hf(*parts: object) -> float:
    digest = hashlib.blake2b("|".join(str(p) for p in parts).encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2**64


def _midnight(day: date) -> datetime:
    return demo_pc_data._midnight(day)


def _working_days(today: date, days: int = DAYS) -> list[tuple[int, date]]:
    """(days back, IST day) of the last `days` days, oldest first, Sundays left out (the office is closed)."""
    out = []
    for back in range(days - 1, -1, -1):
        day = today - timedelta(days=back)
        if day.weekday() != 6:
            out.append((back, day))
    return out


def insert_ignore(db: Session, table: Any, rows: Sequence[dict[str, Any]]) -> None:
    """Bulk insert that skips rows a unique key already has (the demo seed wrote some of them)."""
    if not rows:
        return
    make = postgresql.insert if db.get_bind().dialect.name == "postgresql" else sqlite.insert
    for i in range(0, len(rows), CHUNK):
        db.execute(make(table).on_conflict_do_nothing(), list(rows[i : i + CHUNK]))


def insert_rows(db: Session, table: Any, rows: Sequence[dict[str, Any]]) -> None:
    for i in range(0, len(rows), CHUNK):
        db.execute(insert(table), list(rows[i : i + CHUNK]))


# ---- reset ------------------------------------------------------------------------------------------------------


def reset(db: Session) -> None:
    """Empty every table (the schema and the Alembic version stay)."""
    tables = [t.name for t in reversed(Base.metadata.sorted_tables)]
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " RESTART IDENTITY CASCADE"))
    else:
        for t in reversed(Base.metadata.sorted_tables):
            db.execute(t.delete())
    db.commit()


# ---- devices ----------------------------------------------------------------------------------------------------


def _device(
    db: Session,
    rng: random.Random,
    now: datetime,
    hostname: str,
    dtype: str,
    room: Room,
    ip: str,
    gateway: str,
    agent: bool = True,
) -> Device:
    serial = _serial(rng, "SCL")
    d = Device(
        device_key=serial,
        serial=serial,
        hostname=hostname,
        type=dtype,
        state="approved",
        room_id=room.id,
        discovered_by="agent" if agent else "manual",
        primary_ip=ip,
        approved_at=now - timedelta(days=DAYS),
        created_at=now - timedelta(days=DAYS),
        last_seen_at=now - timedelta(minutes=rng.randrange(1, 300)),
    )
    if agent:
        inv = _inventory(rng, hostname, dtype, ip, gateway, serial)
        inv["hardware"]["chassis"] = _demo_chassis(hostname, dtype)
        for k, v in inv.items():
            setattr(d, k, v)
        d.agent_version = "0.2.5"
    else:
        d.ips = [{"interface": "mgmt", "ip": ip, "prefix": 24, "mac": "", "gateway": gateway, "dhcp": False}]
    db.add(d)
    return d


def add_devices(db: Session, rng: random.Random, now: datetime) -> tuple[list[Device], list[tuple[Device, Device]]]:
    """The new branches' PCs, switches and printers and the extra shared PCs. Returns (new devices, (branch PC,
    RDP server it uses))."""
    rooms = {(r.branch.code, r.code): r for r in db.scalars(select(Room).options(joinedload(Room.branch))).all()}
    servers = {d.hostname: d for d in db.scalars(select(Device).where(Device.type == "rdp_server")).all()}
    new: list[Device] = []
    pairs: list[tuple[Device, Device]] = []
    for code, name, subnet, room_defs in NEW_BRANCHES:
        b = Branch(name=name, code=code, is_head_office=False, created_at=now - timedelta(days=DAYS))
        db.add(b)
        db.flush()
        db.add(
            Network(
                cidr=f"{subnet}.0/24",
                name=f"{name} LAN",
                source="manual",
                branch_id=b.id,
                gateway=f"{subnet}.1",
                purpose="branch",
            )
        )
        uses = [servers[rdp_server_name(n)] for n in NEW_BRANCH_SERVERS[code]]
        for s in uses:
            s.serves_branch_id = b.id
        host_n = 100
        for rcode, rname, count in room_defs:
            r = Room(branch_id=b.id, name=rname, code=rcode)
            db.add(r)
            db.flush()
            rooms[(code, rcode)] = r
            for i in range(1, count + 1):
                d = _device(
                    db, rng, now, f"{code}-{rcode}-PC{i:02d}", "rdp_client", r, f"{subnet}.{host_n}", f"{subnet}.1"
                )
                new.append(d)
                pairs.append((d, uses[(host_n - 100) % len(uses)]))
                host_n += 1
        first = rooms[(code, room_defs[0][0])]
        new.append(_device(db, rng, now, f"{code}-R1-SW01", "switch", first, f"{subnet}.2", f"{subnet}.1", agent=False))
        new.append(
            _device(db, rng, now, f"{code}-R1-PRN01", "printer", first, f"{subnet}.240", f"{subnet}.1", agent=False)
        )
    for hostname, room_key, ip in EXTRA_SHARED:
        d = _device(db, rng, now, hostname, "shared_pc", rooms[room_key], ip, "192.168.5.1")
        trading_ip = ip.replace("192.168.5.", "192.168.72.")
        d.ips = [
            *(d.ips or []),
            {"interface": "Ethernet 2", "ip": trading_ip, "prefix": 24, "mac": "", "gateway": None, "dhcp": False},
        ]
        d.os = {**(d.os or {}), "name": "Windows Server 2022 Standard", "version": "21H2", "build": "20348.2762"}
        new.append(d)
    db.flush()
    for d in new:
        if d.discovered_by == "agent":
            d.mesh_node_id = f"node//demo-{d.id}"
            demo_pc_data.apply_pc_fields(d)
        db.add(
            Event(
                at=d.created_at,
                severity="info",
                kind="new_device",
                title=f"New device waiting for approval: {d.hostname}",
                device_id=d.id,
            )
        )
    db.flush()
    return new, pairs


def realistic_inventory(db: Session) -> None:
    """Real-size program lists (about 100) and listening ports (about 45) on every agent device; the demo's own
    entries (TeamViewer, open RDP and so on) stay."""
    for d in db.scalars(select(Device).where(Device.discovered_by == "agent")).all():
        if not isinstance(d.software, list):
            continue
        h = d.hostname
        have = {s.get("name") for s in d.software if isinstance(s, dict)}
        picks = [x for x in COMMON_SOFTWARE if _hf(h, x[0]) < 0.85]
        picks += [x for x in EXTRA_SOFTWARE_POOL if _hf(h, x[0]) < 0.35]
        installed = (d.created_at - timedelta(days=int(_hf(h, "inst") * 300))).strftime("%Y-%m-%d")
        d.software = [
            *d.software,
            *(
                {"name": n, "version": v, "publisher": p, "installed_on": installed}
                for n, v, p in picks
                if n not in have
            ),
        ]
        tcp = [(5040, "svchost.exe"), (7680, "svchost.exe"), *((49664 + i, "svchost.exe") for i in range(6))]
        udp = [123, 500, 4500, 5050, 5353, 5355, 1900]
        d.open_ports = [
            *(d.open_ports or []),
            *({"proto": "tcp", "port": p, "address": a, "process": proc} for p, proc in tcp for a in ("0.0.0.0", "::")),
            *(
                {"proto": "udp", "port": p, "address": a, "process": "svchost.exe"}
                for p in udp
                for a in ("0.0.0.0", "::")
            ),
            *(
                {
                    "proto": "udp",
                    "port": 50000 + int(_hf(h, "eph", k) * 15000),
                    "address": "127.0.0.1",
                    "process": "chrome.exe",
                }
                for k in range(8)
            ),
        ]
    db.flush()


# ---- logons -----------------------------------------------------------------------------------------------------


def _screen_locks(d: Device, key: str, midnight: datetime) -> list[dict[str, Any]]:
    """Two more lock / unlock pairs on a normal day (a tea break, a meeting)."""
    h = d.hostname
    if _h(h, "absent", key) < 0.08:
        return []
    lid = demo_logons._logon_id(h, key)
    user = user_for(h)
    out = []
    for n, start in enumerate((10 * 60 + 30, 15 * 60 + 30)):
        if _hf(h, "brk", key, n) < 0.3:
            continue
        lock = demo_logons._at(midnight, (h, "brk", key, n), start, 90)
        unlock = lock + timedelta(minutes=3 + int(_hf(h, "brkd", key, n) * 20), seconds=int(_hf(h, "brks", n) * 60))
        out.append(demo_logons._row(d, lock, "lock", user, logon_id=lid))
        out.append(demo_logons._row(d, unlock, "unlock", user, logon_id=lid))
    return out


def _reconnects(server: Device, client: str, ip: str, key: str, midnight: datetime) -> list[dict[str, Any]]:
    """RDP reconnects (a check logon ended within a second; now and then two within a minute) and an unlock of the
    session after lunch (logon type 7 with the client's address)."""
    if _h(client, "absent", key) < 0.08:
        return []
    user = user_for(client)
    src = {"source_ip": ip, "source_host": client, "domain": server.hostname}
    out: list[dict[str, Any]] = []
    if _hf(client, "recon", key) < 0.45:
        at = demo_logons._at(midnight, (client, "recon", key), 12 * 60, 240)
        for n in range(2 if _hf(client, "recon2", key) < 0.3 else 1):
            t = at + timedelta(seconds=25 * n)
            lid = demo_logons._logon_id(client, "recon", key, n)
            out.append(demo_logons._row(server, t, "logon", user, logon_type=10, logon_id=lid, **src))
            out.append(
                demo_logons._row(server, t + timedelta(seconds=1), "logoff", user, logon_type=10, logon_id=lid, **src)
            )
    if _hf(client, "unl", key) < 0.5:
        at = demo_logons._at(midnight, (client, "unl", key), 14 * 60, 60)
        lid = demo_logons._logon_id(client, "unl", key)
        out.append(demo_logons._row(server, at, "logon", user, logon_type=7, logon_id=lid, **src))
    return out


def _rdp_pairs(by_name: dict[str, Device], new_pairs: list[tuple[Device, Device]]) -> list[tuple[str, str, Device]]:
    """(client name, client IP, RDP server) for every branch PC: the demo layout's and the new branches'."""
    out = []
    for k, (client, ip) in enumerate(branch_clients()):
        server = by_name.get(rdp_server_name(k % RDP_SERVER_COUNT + 1))
        if server is not None:
            out.append((client, ip, server))
    out.extend((c.hostname, str(c.primary_ip), s) for c, s in new_pairs)
    return out


def logon_rows(
    devices: list[Device],
    pairs: list[tuple[str, str, Device]],
    new_pairs: list[tuple[Device, Device]],
    now: datetime,
    days: int,
) -> list[dict[str, Any]]:
    # The demo's own rules over all the days (its last 14 days are already stored and are skipped on insert).
    rows = demo_logons.demo_logon_rows(devices, now, days=days)
    today = (now + IST).date()
    office = [d for d in devices if d.type in ("pc", "rdp_client") and d.discovered_by == "agent"]
    for _back, day in _working_days(today, days):
        key = day.isoformat()
        midnight = _midnight(day)
        for d in office:
            rows.extend(_screen_locks(d, key, midnight))
        for client, server in new_pairs:
            rows.extend(demo_logons._rdp_day(server, client.hostname, str(client.primary_ip), key, midnight))
        for client_name, ip, server in pairs:
            rows.extend(_reconnects(server, client_name, ip, key, midnight))
    return [r for r in rows if r["at"] <= now]


# ---- RDP session history ------------------------------------------------------------------------------------------

PROCS = [
    ("Tally.exe", "TallyPrime - Gateway of Tally"),
    ("chrome.exe", "GST Portal - Google Chrome"),
    ("EXCEL.EXE", "Stock Report.xlsx - Excel"),
    ("WINWORD.EXE", "Quotation.docx - Word"),
    ("explorer.exe", None),
    ("XTS.TWS.exe", "XTS Trader Workstation"),
    ("OUTLOOK.EXE", "Inbox - Outlook"),
]


def _session(
    server: Device, client: Device | None, name: str, ip: str, logon: datetime, ended: datetime, n: int
) -> dict[str, Any]:
    rng = random.Random(f"{name}|{logon.isoformat()}|{n}")
    return {
        "server_id": server.id,
        "session_id": 2 + int(_hf(name, logon.date(), n, "sid") * 250),
        "username": user_for(name),
        "state": "disconnected",
        "client_name": name,
        "client_ip": ip,
        "client_device_id": client.id if client is not None else None,
        "logon_at": logon,
        "idle_seconds": None,
        "ended_at": ended,
        "processes": [
            {"name": p, "title": t, "cpu_pct": None, "mem_mb": round(rng.uniform(60, 900), 1)}
            for p, t in rng.sample(PROCS, rng.randint(3, 5))
        ],
        "updated_at": ended,
    }


def rdp_session_rows(
    by_name: dict[str, Device], pairs: list[tuple[str, str, Device]], new_names: set[str], now: datetime, days: int
) -> list[dict[str, Any]]:
    """Ended sessions: the demo stored days 1-7 for its branch PCs, so they get the older days; new PCs get them all.
    Now and then a second session in the afternoon (the user logged off at lunch)."""
    rows: list[dict[str, Any]] = []
    for back in range(1, days):
        base = (now - timedelta(days=back)).replace(hour=3, minute=30, second=0)
        if (base + IST).weekday() == 6:
            continue
        for name, ip, server in pairs:
            if name not in new_names and back <= 7:
                continue
            if _hf(name, "away", back) < 0.12:
                continue
            client = by_name.get(name)
            logon = base + timedelta(minutes=int(_hf(name, "in", back) * 90))
            if _hf(name, "split", back) < 0.3:
                lunch = logon + timedelta(hours=3 + _hf(name, "l1", back) * 1.5)
                back_in = lunch + timedelta(minutes=30 + int(_hf(name, "l2", back) * 40))
                rows.append(_session(server, client, name, ip, logon, lunch, 1))
                end = back_in + timedelta(hours=3 + _hf(name, "l3", back) * 2)
                rows.append(_session(server, client, name, ip, back_in, end, 2))
            else:
                end = logon + timedelta(hours=6 + _hf(name, "len", back) * 3)
                rows.append(_session(server, client, name, ip, logon, end, 1))
    # Shared PCs: a colleague works on each over Remote Desktop every day.
    helper = by_name.get("HO-R3-PC02")
    for d in by_name.values():
        if d.type != "shared_pc" or d.state != "approved" or helper is None:
            continue
        for back in range(1, days):
            base = (now - timedelta(days=back)).replace(hour=4, minute=0, second=0)
            if (base + IST).weekday() == 6:
                continue
            logon = base + timedelta(minutes=int(_hf(d.hostname, "rdp", back) * 40))
            row = _session(d, helper, helper.hostname, str(helper.primary_ip), logon, logon + timedelta(hours=7), 1)
            row["username"] = "pankaj.ho"
            rows.append(row)
    return [r for r in rows if r["ended_at"] <= now]


# ---- events -----------------------------------------------------------------------------------------------------


def event_rows(
    devices: list[Device], lines: list[Line], firewalls: list[Firewall], now: datetime, history: int
) -> list[dict[str, Any]]:
    """PCs go off in the evening and come back in the morning (Saturday evening to Monday morning over the weekend);
    RDP servers restart now and then; lines, firewalls and rooms have a few incidents."""
    today = (now + IST).date()
    days = _working_days(today, history)
    out: list[dict[str, Any]] = []

    def add(at: datetime, severity: str, kind: str, title: str, **ids: Any) -> None:
        if at <= now:
            out.append(
                {
                    "at": at,
                    "severity": severity,
                    "kind": kind,
                    "title": title[:255],
                    "device_id": ids.get("device_id"),
                    "line_id": ids.get("line_id"),
                    "firewall_id": ids.get("firewall_id"),
                    "room_id": ids.get("room_id"),
                }
            )

    pcs = [
        d for d in devices if d.state == "approved" and d.discovered_by == "agent" and d.type in ("pc", "rdp_client")
    ]
    for d in pcs:
        h = d.hostname
        for i, (_back, day) in enumerate(days):
            key = day.isoformat()
            start = 14 * 60 if day.weekday() == 5 else 18 * 60 + 30
            off = demo_logons._at(_midnight(day), (h, "off", key), start, 120)
            add(off, "warning", "device_offline", f"{h} is offline", device_id=d.id, room_id=d.room_id)
            if i + 1 < len(days):
                nxt = days[i + 1][1]
                on = demo_logons._at(_midnight(nxt), (h, "on", nxt.isoformat()), 9 * 60, 50)
                add(on, "info", "device_online", f"{h} is back online", device_id=d.id, room_id=d.room_id)
    servers = [d for d in devices if d.state == "approved" and d.type in ("rdp_server", "server")]
    for d in servers:
        for _back, day in days:
            if _hf(d.hostname, "reboot", day) < 0.08:
                at = _midnight(day) + timedelta(hours=22, minutes=int(_hf(d.hostname, "rbm", day) * 50))
                add(at, "warning", "device_offline", f"{d.hostname} is offline", device_id=d.id, room_id=d.room_id)
                back_at = at + timedelta(minutes=4 + int(_hf(d.hostname, "rbd", day) * 8))
                add(back_at, "info", "device_online", f"{d.hostname} is back online", device_id=d.id, room_id=d.room_id)
    for ln in lines:
        for _back, day in days:
            if _hf(ln.name, "down", day) >= 0.12:
                continue
            at = _midnight(day) + timedelta(hours=10, minutes=int(_hf(ln.name, "dm", day) * 420))
            if ln.kind == "exchange":
                member = ln.member or ln.name
                add(at, "warning", "exchange_on_backup", f"{member} running on backup", line_id=ln.id)
                add(
                    at + timedelta(minutes=12),
                    "info",
                    "exchange_restored",
                    f"{member} connectivity restored",
                    line_id=ln.id,
                )
            else:
                add(at, "critical", "line_down", f"{ln.name} is down", line_id=ln.id)
                add(at + timedelta(minutes=9), "info", "line_up", f"{ln.name} is up again", line_id=ln.id)
    for fw in firewalls:
        for _back, day in days:
            if _hf(fw.name, "cpu", day) < 0.1:
                at = _midnight(day) + timedelta(hours=11, minutes=int(_hf(fw.name, "cm", day) * 300))
                add(at, "warning", "firewall_health", f"{fw.name} CPU above 80%", firewall_id=fw.id)
    rooms = sorted({d.room_id for d in pcs if d.room_id is not None})
    for n, room_id in enumerate(rooms[:4]):
        at = now - timedelta(days=3 + 6 * n, hours=2)
        add(at, "critical", "room_switch_suspect", "All PCs in a room are offline. Room switch down?", room_id=room_id)
    return out


# ---- data used per card and per site ------------------------------------------------------------------------------

FIREWALL_FOR_SUBNET = {"192.168.5": "HO-FGT-01", "10.10.1": "BR1-FGT-01", "10.10.2": "BR2-SOPHOS-01"}


def usage_rows(
    db: Session, devices: list[Device], now: datetime, days: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """device_data_usage rows (the demo numbers, stored; kept 400 days) and site_usage rows built from them (kept 90
    days)."""
    nets = NetLookup.load(db)
    today = ist_today(now)
    local = now.astimezone(IST_ZONE)
    hour = local.hour + local.minute / 60.0
    cards: list[dict[str, Any]] = []
    sites: list[dict[str, Any]] = []
    card_days = min(days, du.KEEP_DAYS)
    first = today - timedelta(days=card_days - 1)
    first_site = today - timedelta(days=min(days, su.KEEP_DAYS) - 1)
    for d in devices:
        if d.discovered_by != "agent" or d.state != "approved" or d.type not in du.AGENT_USAGE_TYPES:
            continue
        for card in device_cards(d):
            ip = str(card.get("ip") or "")
            if not ip or ":" in ip:
                continue
            info = nets.find(ip)
            purpose = info.purpose if info else "office"
            label = str(card.get("interface"))
            for i in range(card_days):
                day = first + timedelta(days=i)
                rx, tx = _demo_full_day(d.hostname, d.type, label, purpose, day)
                if day == today:
                    f = _day_fraction(hour, purpose)
                    rx, tx = int(rx * f), int(tx * f)
                cards.append(
                    {
                        "device_id": d.id,
                        "day": day,
                        "interface": label,
                        "ip": ip,
                        "cidr": info.cidr if info else None,
                        "purpose": info.purpose if info else None,
                        "rx_bytes": rx,
                        "tx_bytes": tx,
                        "updated_at": now,
                    }
                )
                if purpose in ("trading", "management") or rx < 50_000_000 or day < first_site:
                    continue  # no internet on the trading LAN; a PC that was off sends nothing worth a row
                budget = rx * 0.7
                fw = FIREWALL_FOR_SUBNET.get(ip.rsplit(".", 1)[0], "HO-FGT-01")
                picks = list(_demo_source_day(f"{d.id}:{label}", day, budget))
                tail = int(15 + _hf(d.hostname, day, "tail") * 15)
                for k in range(tail):
                    site, app, cat = EXTRA_SITES[int(_hf(d.hostname, day, "site", k) * len(EXTRA_SITES))]
                    rxs = int(budget * (0.002 + 0.01 * _hf(d.hostname, day, site)))
                    picks.append((site, app, cat, rxs, int(rxs * 0.1), max(1, rxs // 900_000)))
                seen: set[str] = set()
                for site, app, cat, srx, stx, n in picks:
                    if site in seen:
                        continue
                    seen.add(site)
                    sites.append(
                        {
                            "day": day,
                            "device_id": d.id,
                            "src_ip": ip,
                            "site": site,
                            "app": app,
                            "category": cat,
                            "firewall": fw,
                            "rx_bytes": srx,
                            "tx_bytes": stx,
                            "sessions": n,
                            "updated_at": now,
                        }
                    )
    # Phones and laptops on the office Wi-Fi without the agent.
    for k in range(12):
        ip = f"192.168.5.{180 + k}"
        for i in range((today - first_site).days + 1):
            day = first_site + timedelta(days=i)
            for site, app, cat in EXTRA_SITES[k : k + 6]:
                rx = int(2e8 + _hf(ip, day, site) * 8e8)
                sites.append(
                    {
                        "day": day,
                        "device_id": 0,
                        "src_ip": ip,
                        "site": site,
                        "app": app,
                        "category": cat,
                        "firewall": "HO-FGT-01",
                        "rx_bytes": rx,
                        "tx_bytes": rx // 20,
                        "sessions": max(1, rx // 2_000_000),
                        "updated_at": now,
                    }
                )
    return cards, sites


# ---- work hours, app usage, PC events --------------------------------------------------------------------------


def activity_rows(
    new_devices: list[Device], new_pairs: list[tuple[Device, Device]], now: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The new PCs' own days (demo rules), and their users' days in their sessions on the RDP servers."""
    acts, apps = demo_pc_data._activity_rows([d for d in new_devices if d.discovered_by == "agent"], now)
    today = (now + IST).date()
    for back, day in _working_days(today):
        if day.weekday() == 5:
            continue
        key = day.isoformat()
        midnight = _midnight(day)
        limit = 6 if back < 7 else 2
        for client, server in new_pairs:
            h = client.hostname
            if _h(h, "absent", key) < 0.08:
                continue
            start = demo_pc_data._at(midnight, (h, "rdp", key), 9 * 60 + 15, 60) + timedelta(minutes=1)
            end = demo_pc_data._at(midnight, (h, "rdpout", key), 17 * 60 + 45, 75) - timedelta(minutes=2)
            result = demo_pc_data._user_day(
                h, user_for(h), day, start, end, now, demo_pc_data.MIX_RDP_SESSION, limit, True
            )
            if result is None:
                continue
            row, app_rows = result
            acts.append({**row, "device_id": server.id, "updated_at": now})
            apps.extend({**a, "device_id": server.id, "updated_at": now} for a in app_rows)
    return acts, apps


def extra_app_rows(db: Session, now: datetime) -> list[dict[str, Any]]:
    """Long-tail apps for every stored user-day, so a day has about a dozen apps like a real one."""
    out: list[dict[str, Any]] = []
    for device_id, day, username, active in db.execute(
        select(UserActivityDay.device_id, UserActivityDay.day, UserActivityDay.username, UserActivityDay.active_seconds)
    ).tuples():
        n = 5 + int(_hf(device_id, day, username, "n") * 8)
        for k in range(n):
            app, title = EXTRA_APPS[int(_hf(device_id, day, username, k) * len(EXTRA_APPS))]
            seconds = int((active or 0) * (0.004 + 0.03 * _hf(device_id, day, username, app)))
            if seconds <= 0:
                continue
            out.append(
                {
                    "device_id": device_id,
                    "day": day,
                    "username": username,
                    "app": app,
                    "app_title": title,
                    "seconds": seconds,
                    "updated_at": now,
                }
            )
    return out


# ---- users, control jobs, audit log, install codes ----------------------------------------------------------------


def add_users(db: Session, now: datetime) -> list[User]:
    rooms = {(r.branch.code, r.code): r for r in db.scalars(select(Room).options(joinedload(Room.branch))).all()}
    br1 = db.scalar(select(Branch).where(Branch.code == "BR1"))
    pw = hash_password(STAFF_PASSWORD)
    users = [
        User(
            username="admin2",
            full_name="Second Admin",
            designation="IT Head",
            role="super_admin",
            password_hash=pw,
            permissions=[],
            scope={"all": True, "branch_ids": [], "room_ids": []},
            created_at=now - timedelta(days=DAYS),
        ),
        User(
            username=STAFF_USER,
            full_name="Scale Staff",
            designation="Branch IT",
            role="staff",
            password_hash=pw,
            permissions=[
                "devices.view",
                "rdp.view",
                "lines.view",
                "firewalls.view",
                "networks.view",
                "power.control",
                "scripts.run",
                "remote.screenshot",
                "messages.send",
                "reports.work_hours",
                "reports.app_usage",
                "reports.compliance",
            ],
            scope={"all": False, "branch_ids": [br1.id] if br1 else [], "room_ids": [rooms[("HO", "R1")].id]},
            created_at=now - timedelta(days=DAYS),
        ),
    ]
    for name in OTHER_STAFF:
        users.append(
            User(
                username=name,
                full_name=name.split(".")[0].title(),
                designation="IT Staff",
                role="staff",
                password_hash=pw,
                permissions=["devices.view", "rdp.view", "power.control", "remote.screenshot", "scripts.run"],
                scope={"all": True, "branch_ids": [], "room_ids": []},
                created_at=now - timedelta(days=DAYS),
            )
        )
    db.add_all(users)
    db.flush()
    return list(db.scalars(select(User).order_by(User.id)).all())


def _job_targets(
    rng: random.Random, devices: list[Device], kind: str, at: datetime, ok_share: float = 0.9
) -> list[dict[str, Any]]:
    out = []
    for d in devices:
        r = rng.random()
        status, reason, output, code = "ok", None, None, 0
        if r > ok_share + (1 - ok_share) * 0.6:
            status, reason, code = "failed", "The PC did not answer", None
        elif r > ok_share:
            status, reason, code = "expired", "The PC was off and did not come back in time", None
        if kind == "script.run" and status == "ok":
            output = SCRIPT_OUTPUT.format(host=d.hostname) * rng.randint(1, 6)
        start = at + timedelta(seconds=rng.randint(1, 30))
        out.append(
            {
                "device_id": d.id,
                "status": status,
                "reason": reason,
                "output": output,
                "exit_code": code,
                "attempts": 1,
                "token_hash": None,
                "started_at": start,
                "finished_at": start + timedelta(seconds=rng.randint(2, 600)),
                "updated_at": start + timedelta(seconds=rng.randint(2, 600)),
            }
        )
    return out


def control_rows(db: Session, rng: random.Random, users: list[User], now: datetime, days: int) -> None:
    """Jobs with their devices (about 3,000 a month), and the audit entries they write (one per device and action)."""
    agents = list(
        db.scalars(
            select(Device)
            .where(
                Device.state == "approved",
                Device.discovered_by == "agent",
                Device.type.in_(("pc", "server", "rdp_server", "shared_pc", "rdp_client")),
            )
            .order_by(Device.id)
        ).all()
    )
    pcs = [d for d in agents if d.type in ("pc", "rdp_client", "shared_pc")]
    pc_rooms = sorted({d.room_id for d in pcs if d.room_id is not None})
    schedule = PowerSchedule(
        name="Night shutdown",
        action="shutdown",
        time_ist="21:00",
        days=["mon", "tue", "wed", "thu", "fri", "sat"],
        target="rooms",
        target_ids=pc_rooms,
        warn_minutes=5,
        created_by="admin",
        created_at=now - timedelta(days=days),
        updated_at=now - timedelta(days=days),
    )
    db.add(schedule)
    db.flush()
    people = [u for u in users if u.username != STAFF_USER] or users
    today = (now + IST).date()
    work_days = _working_days(today, days)
    plan: list[tuple[ControlJob, list[dict[str, Any]], User | None]] = []

    def job(
        kind: str,
        title: str,
        params: dict[str, Any],
        at: datetime,
        devs: list[Device],
        who: User | None,
        ok_share: float = 0.9,
    ) -> None:
        j = ControlJob(
            kind=kind,
            title=title,
            params=params,
            status="cancelled" if rng.random() < 0.02 else "done",
            created_by_id=who.id if who else None,
            created_by=who.username if who else f"schedule: {schedule.name}",
            schedule_id=None if who else schedule.id,
            created_at=at,
            started_at=at + timedelta(seconds=2),
            finished_at=at + timedelta(minutes=rng.randint(1, 15)),
            expires_at=at + timedelta(minutes=30 if kind.startswith("power.") else 1440),
        )
        plan.append((j, _job_targets(rng, devs, kind, at, ok_share), who))

    for _back, day in work_days[:-1]:
        at = _midnight(day) + timedelta(hours=21)
        job("power.shutdown", f"Scheduled shutdown: {schedule.name}", {"schedule": schedule.name}, at, pcs, None, 0.7)

    def office_time() -> datetime:
        _back, day = rng.choice(work_days)
        t = _midnight(day) + timedelta(hours=9, minutes=rng.randint(0, 600))
        return min(t, now - timedelta(minutes=5))

    def some(n_max: int, pool: list[Device]) -> list[Device]:
        n = 1 if rng.random() < 0.6 else rng.randint(2, max(2, n_max))
        return rng.sample(pool, min(n, len(pool)))

    def per_month(n: int) -> int:
        return max(1, round(n * days / 30))

    for _ in range(per_month(1800)):
        d = rng.choice(pcs)
        job("screenshot", f"Screenshot: {d.hostname}", {}, office_time(), [d], rng.choice(people), 0.95)
    for _ in range(per_month(300)):
        devs = some(4, agents)
        job("power.restart", f"Restart {len(devs)} devices", {"force": False}, office_time(), devs, rng.choice(people))
    script_params = {"script_id": 1, "name": "Show free disk space", "sha256": "0" * 64, "run_as": "system"}
    for _ in range(per_month(500)):
        devs = some(40, pcs)
        job("script.run", "Run: Show free disk space", script_params, office_time(), devs, rng.choice(people))
    for _ in range(per_month(60)):
        devs = rng.sample(pcs, rng.randint(5, 120))
        params = {"package_id": 1, "name": "7-Zip", "version": "24.08"}
        job("software.install", "Install 7-Zip 24.08", params, office_time(), devs, rng.choice(people), 0.85)
    for _ in range(per_month(300)):
        devs = some(120, pcs)
        params = {"title": "IT notice", "text": "Please save your work: the PC restarts at 9 pm today."}
        job("message", "Message: IT notice", params, office_time(), devs, rng.choice(people))
    for _ in range(per_month(100)):
        devs = some(40, agents)
        job("windows.update", "Install Windows updates", {"restart": "never"}, office_time(), devs, rng.choice(people))

    db.add_all([j for j, _t, _w in plan])
    db.flush()
    targets: list[dict[str, Any]] = []
    audit: list[dict[str, Any]] = []
    host = {d.id: d.hostname for d in agents}
    for j, ts, who in plan:
        for t in ts:
            targets.append({**t, "job_id": j.id})
            if who is None:
                continue
            audit.append(
                {
                    "at": j.created_at,
                    "user_id": who.id,
                    "username": who.username,
                    "action": "remote.screenshot" if j.kind == "screenshot" else j.kind,
                    "target_type": "device",
                    "target_id": t["device_id"],
                    "detail": {
                        "target": {"id": t["device_id"], "name": host.get(t["device_id"])},
                        "result": "ok",
                        "job_id": j.id,
                    },
                    "ip": "192.168.5.67",
                }
            )
        if who is None:
            audit.append(
                {
                    "at": j.created_at,
                    "user_id": None,
                    "username": "schedule",
                    "action": "power.schedule_run",
                    "target_type": "power_schedule",
                    "target_id": schedule.id,
                    "detail": {"job_id": j.id, "devices": len(ts)},
                    "ip": "",
                }
            )
    insert_rows(db, ControlJobTarget.__table__, targets)
    audit.extend(_session_audit(rng, users, pcs, work_days, now))
    insert_rows(db, AuditLog.__table__, audit)


def _session_audit(
    rng: random.Random, users: list[User], pcs: list[Device], work_days: list[tuple[int, date]], now: datetime
) -> list[dict[str, Any]]:
    """Logins, logouts, step-ups, remote sessions and other writes on every working day."""
    out: list[dict[str, Any]] = []

    def add(at: datetime, who: User, action: str, ttype: str | None, tid: int | None, detail: dict[str, Any]) -> None:
        if at <= now:
            out.append(
                {
                    "at": at,
                    "user_id": who.id,
                    "username": who.username,
                    "action": action,
                    "target_type": ttype,
                    "target_id": tid,
                    "detail": detail,
                    "ip": f"192.168.5.{60 + who.id}",
                }
            )

    for _back, day in work_days:
        midnight = _midnight(day)
        for who in users:
            for _ in range(rng.randint(1, 4)):
                t = midnight + timedelta(hours=9, minutes=rng.randint(0, 600))
                add(t, who, "auth.login", "user", who.id, {})
                add(t + timedelta(minutes=rng.randint(1, 30)), who, "auth.step_up", "user", who.id, {})
                add(t + timedelta(hours=rng.randint(1, 8)), who, "auth.logout", "user", who.id, {})
            if rng.random() < 0.2:
                t = midnight + timedelta(hours=9, minutes=rng.randint(0, 600))
                add(t, who, "auth.login_failed", None, None, {"username": who.username})
        for _ in range(80):
            who = rng.choice(users)
            d = rng.choice(pcs)
            t = midnight + timedelta(hours=9, minutes=rng.randint(0, 600))
            add(t, who, "remote.session", "device", d.id, {"target": {"id": d.id, "name": d.hostname}, "mode": "view"})
            add(t + timedelta(minutes=1), who, "remote.screenshot_view", "device", d.id, {"screenshot_id": 1})
        for _ in range(12):
            who = rng.choice(users)
            d = rng.choice(pcs)
            t = midnight + timedelta(hours=10, minutes=rng.randint(0, 480))
            add(t, who, "device.update", "device", d.id, {"alias": f"Desk {d.id}"})
        for _ in range(3):
            who = rng.choice(users)
            t = midnight + timedelta(hours=11, minutes=rng.randint(0, 300))
            add(t, who, "report.work_hours_download", None, None, {"from": day.isoformat(), "rows": 180})
    return out


def setup_rows(db: Session, rng: random.Random, devices: list[Device], users: list[User], now: datetime) -> None:
    """Install codes made over 30 days, and an Orbit Setup enrollment for most agent PCs."""
    rooms = list(db.scalars(select(Room)).all())
    admins = [u for u in users if u.role == "super_admin"]
    for n in range(40):
        made = now - timedelta(days=rng.uniform(0, DAYS))
        room = rng.choice(rooms)
        uses = rng.randint(0, 20)
        db.add(
            InstallCode(
                code_hash=hashlib.sha256(f"scale-code-{n}".encode()).hexdigest(),
                hint=f"{n:04d}"[-4:],
                label=f"PCs for {room.name}",
                branch_id=room.branch_id,
                room_id=room.id,
                max_uses=max(uses, 20),
                uses=uses,
                expires_at=made + timedelta(days=7),
                revoked=rng.random() < 0.1,
                created_by=rng.choice(admins).username,
                created_at=made,
                last_used_at=made + timedelta(hours=2) if uses else None,
            )
        )
    have = set(db.scalars(select(Enrollment.device_key)).all())
    for d in devices:
        if d.discovered_by != "agent" or d.state != "approved" or d.device_key in have:
            continue
        if d.type not in ("pc", "rdp_client", "shared_pc") or rng.random() < 0.15:
            continue
        at = now - timedelta(days=rng.uniform(1, DAYS))
        db.add(
            Enrollment(
                device_key=d.device_key,
                device_id=d.id,
                hostname=d.hostname,
                alias=f"Desk {d.hostname[-2:]}",
                branch_id=d.room.branch_id if d.room else None,
                room_id=d.room_id,
                assigned_user=user_for(d.hostname).split(".")[0].title(),
                department=d.room.name if d.room else None,
                asset_tag=f"AST-{d.id:05d}",
                consent_at=at,
                consent_by=user_for(d.hostname).split(".")[0].title(),
                consent_version="1",
                source="setup",
                created_at=at,
                updated_at=at,
            )
        )


# ---- main -------------------------------------------------------------------------------------------------------


def build(db: Session, now: datetime, days: int = DAYS) -> None:
    """The scale data on top of the demo seed. `days`: history of logons, RDP sessions, events, data used, sites (at
    most 90 days, their retention), jobs and the audit log; work hours and app usage stay 30 days (the demo's)."""
    rng = random.Random(20261001)
    stage = time.perf_counter()

    def done(what: str) -> None:
        nonlocal stage
        db.commit()
        print(f"  {what}: {time.perf_counter() - stage:.1f} s", flush=True)
        stage = time.perf_counter()

    new, new_pairs = add_devices(db, rng, now)
    realistic_inventory(db)
    done(f"{len(new)} new devices, 2 branches; real-size program and port lists")
    devices = list(db.scalars(select(Device).where(Device.state != "retired").order_by(Device.id)).all())
    by_name = {d.hostname: d for d in devices}
    pairs = _rdp_pairs(by_name, new_pairs)

    insert_ignore(db, LogonEvent.__table__, logon_rows(devices, pairs, new_pairs, now, days))
    done("logons")
    new_names = {c.hostname for c, _ in new_pairs}
    insert_rows(db, RdpSession.__table__, rdp_session_rows(by_name, pairs, new_names, now, days))
    done("RDP session history")
    lines = list(db.scalars(select(Line)).all())
    firewalls = list(db.scalars(select(Firewall)).all())
    insert_rows(db, Event.__table__, event_rows(devices, lines, firewalls, now, days))
    done("events")
    cards, sites = usage_rows(db, devices, now, days)
    insert_rows(db, DeviceDataUsage.__table__, cards)
    insert_ignore(db, SiteUsage.__table__, sites)
    done("data used per card and per site")
    acts, apps = activity_rows(new, new_pairs, now)
    insert_ignore(db, UserActivityDay.__table__, acts)
    insert_ignore(db, AppUsageDay.__table__, apps)
    db.flush()
    insert_ignore(db, AppUsageDay.__table__, extra_app_rows(db, now))
    events, feed = demo_pc_data._event_rows([d for d in new if d.discovered_by == "agent"], now)
    insert_ignore(db, DeviceEvent.__table__, events)
    db.add_all(feed)
    done("work hours, app usage, PC events")
    users = add_users(db, now)
    control_rows(db, rng, users, now, days)
    done("control jobs and audit log")
    setup_rows(db, rng, devices, users, now)
    done("install codes and enrollments")


TABLES = (
    Branch,
    Room,
    Device,
    Network,
    User,
    LogonEvent,
    RdpSession,
    Event,
    DeviceDataUsage,
    SiteUsage,
    UserActivityDay,
    AppUsageDay,
    DeviceEvent,
    ControlJob,
    ControlJobTarget,
    AuditLog,
    InstallCode,
    Enrollment,
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Orbit scale test data (the office size, 30 days of history)")
    ap.add_argument("--reset", action="store_true", help="empty every table first (then the demo seed runs again)")
    ap.add_argument("--days", type=int, default=DAYS, help="days of history for the tables that are never pruned")
    args = ap.parse_args(argv)
    settings = get_settings()
    run_migrations(settings.database_url)
    engine = make_engine(settings.database_url)
    started = time.perf_counter()
    with make_sessionmaker(engine)() as db:
        if args.reset:
            reset(db)
        elif db.scalar(select(func.count()).select_from(Branch)):
            print("The database has data. Use --reset to empty it and build the scale data again.")
            return 1
        ensure_admin(db, settings)
        print("Demo seed...", flush=True)
        seed_demo(db)
        seed_demo_agent_updates(db)
        db.commit()
        print("Scale data...", flush=True)
        build(db, datetime.now(UTC).replace(microsecond=0), max(DAYS, args.days))
        if db.get_bind().dialect.name == "postgresql":
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(text("ANALYZE"))
        print(f"\nDone in {time.perf_counter() - started:.0f} s. Rows per table:")
        for model in TABLES:
            n = db.scalar(select(func.count()).select_from(model)) or 0
            print(f"  {model.__tablename__:<22}{n:>9,}")
        approved = db.execute(
            select(Device.type, func.count()).where(Device.state == "approved").group_by(Device.type)
        ).all()
        print("  approved devices by type: " + ", ".join(f"{t} {n}" for t, n in sorted(approved)))
    engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
