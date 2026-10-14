"""Demo data for agent 0.2.4's PC data (Phase 2b), written by the demo seed. Deterministic: every value comes from
hashes of the host name and the day (providers.demo._h), never from the seed's random generator, so the rest of the
demo stays the same.

- `apply_pc_fields(device)`: monitors, keyboards / mice, printers, cable or Wi-Fi in Device.hardware; BitLocker,
  local admins, screen lock and Windows Firewall in Device.security.
- `seed_pc_data(db, now)`: 30 IST days of work hours and app usage (user_activity_days, app_usage_days) and PC events
  (USB drives, blue screens, app crashes / hangs, admin accounts added / removed) in device_events.

Office PCs follow the demo login history (app/demo_logons.py): the same user, Sundays off, the same absent days,
first activity just after the morning logon, a lunch break. Branch PCs mostly run Remote Desktop (mstsc); their users'
work shows on the RDP server they use. Only a few apps are kept on older days, so seeding stays fast (tests seed a
fresh database each time).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from .models import AppUsageDay, Device, DeviceEvent, Event, UserActivityDay
from .providers.demo import (
    DEMO_SHARED_PC,
    DEMO_TRADING_PC,
    RDP_SERVER_COUNT,
    _h,
    branch_clients,
    rdp_server_name,
    user_for,
)

DAYS = 30
IST = timedelta(hours=5, minutes=30)
# The PC the e2e test and the demo walk-through open: it has every kind of PC data.
SHOWCASE_PC = "HO-R1-PC01"
WIFI_PCS = frozenset({"HO-R2-PC04", "HO-R2-PC11", "HO-R3-PC08"})
EXTRA_ADMIN_PCS = {"HO-R2-PC07": "rahul.ho", "BR2-R2-PC11": "vikas.br2", SHOWCASE_PC: "support"}
# Wake readiness (orbit.power, app/wake.py): these PCs' cards have "Wake on Magic Packet" off / may not wake the PC
# (plus about one PC in ten by hash); Wi-Fi PCs can't be woken; laptops use Modern Standby.
WAKE_OFF_PCS = frozenset({"HO-R2-PC05", "HO-R3-PC02", "BR1-R1-PC03"})
WAKE_NOT_ARMED_PCS = frozenset({"HO-R2-PC09"})

# (process name, program description): what the agent's session helper reports.
EXCEL = ("excel", "Microsoft Excel")
WORD = ("winword", "Microsoft Word")
OUTLOOK = ("outlook", "Microsoft Outlook")
CHROME = ("chrome", "Google Chrome")
EDGE = ("msedge", "Microsoft Edge")
TALLY = ("tally", "TallyPrime")
WHATSAPP = ("whatsapp", "WhatsApp")
ACROBAT = ("acrord32", "Adobe Acrobat Reader")
EXPLORER = ("explorer", "Windows Explorer")
MSTSC = ("mstsc", "Remote Desktop Connection")
XTS = ("xts.tws", "XTS Trader Workstation")
NEST = ("nesttrader", "NEST Trader")
ODIN = ("odin", "ODIN Diet")
CODE = ("code", "Visual Studio Code")
POWERSHELL = ("powershell", "Windows PowerShell")
MMC = ("mmc", "Microsoft Management Console")
SSMS = ("ssms", "SQL Server Management Studio")

# Weighted app mixes per kind of work (weights add up to about 1).
MIX_ACCOUNTS = [
    (TALLY, 0.34),
    (EXCEL, 0.28),
    (CHROME, 0.12),
    (OUTLOOK, 0.08),
    (ACROBAT, 0.06),
    (WHATSAPP, 0.07),
    (EXPLORER, 0.05),
]
MIX_SALES = [
    (CHROME, 0.3),
    (EXCEL, 0.22),
    (OUTLOOK, 0.16),
    (WHATSAPP, 0.14),
    (WORD, 0.08),
    (XTS, 0.06),
    (EXPLORER, 0.04),
]
MIX_IT = [(CODE, 0.24), (CHROME, 0.22), (POWERSHELL, 0.14), (MSTSC, 0.14), (MMC, 0.1), (OUTLOOK, 0.1), (EXPLORER, 0.06)]
MIX_BRANCH_PC = [(MSTSC, 0.82), (CHROME, 0.1), (WHATSAPP, 0.05), (EXPLORER, 0.03)]
MIX_RDP_SESSION = [
    (TALLY, 0.3),
    (EXCEL, 0.26),
    (XTS, 0.14),
    (CHROME, 0.14),
    (OUTLOOK, 0.08),
    (ACROBAT, 0.05),
    (EXPLORER, 0.03),
]
MIX_DEALER = [(XTS, 0.42), (NEST, 0.2), (ODIN, 0.12), (EXCEL, 0.14), (CHROME, 0.08), (WHATSAPP, 0.04)]
MIX_SERVER_ADMIN = [(MMC, 0.4), (SSMS, 0.3), (POWERSHELL, 0.2), (EXPLORER, 0.1)]

MONITORS = [
    ("Dell", "DELL P2219H", 2019),
    ("HP", "HP 22es", 2018),
    ("LG", "22MK400", 2020),
    ("Samsung", "S22F350", 2019),
    ("Acer", "K202HQL", 2018),
    ("Dell", "DELL E2422H", 2022),
]
USB_DRIVES = [
    ("SanDisk", "Cruzer Blade", 32.0),
    ("HP", "v236w", 16.0),
    ("Kingston", "DataTraveler 3.0", 64.0),
    ("Seagate", "Expansion HDD", 1000.2),
    ("Samsung", "Flash Drive FIT", 128.3),
    ("SanDisk", "Ultra USB 3.0", 64.1),
]
STOP_CODES = [
    ("0x0000009F", "DRIVER_POWER_STATE_FAILURE"),
    ("0x0000001A", "MEMORY_MANAGEMENT"),
    ("0x00000133", "DPC_WATCHDOG_VIOLATION"),
    ("0x0000007E", "SYSTEM_THREAD_EXCEPTION_NOT_HANDLED"),
    ("0x00000124", "WHEA_UNCORRECTABLE_ERROR"),
]
CRASH_APPS = [
    (
        "EXCEL.EXE",
        "16.0.10417.20007",
        "mso20win32client.dll",
        "c0000005",
        r"C:\Program Files\Microsoft Office\root\Office16",
    ),
    ("chrome.exe", "129.0.6668.59", "chrome.dll", "c0000005", r"C:\Program Files\Google\Chrome\Application"),
    ("mstsc.exe", "10.0.19041.4355", "mstscax.dll", "c0000005", r"C:\Windows\system32"),
    ("XTS.TWS.exe", "1.160.7.964", "KERNELBASE.dll", "e0434352", r"C:\TWS_x64"),
    ("tally.exe", "5.0.0.0", "tally.exe", "c0000409", r"C:\Program Files\TallyPrime"),
    ("OUTLOOK.EXE", "16.0.10417.20007", "ntdll.dll", "c0000374", r"C:\Program Files\Microsoft Office\root\Office16"),
]
HANG_APPS = [
    ("EXCEL.EXE", "16.0.10417.20007", r"C:\Program Files\Microsoft Office\root\Office16"),
    ("tally.exe", "5.0.0.0", r"C:\Program Files\TallyPrime"),
    ("AnyDesk.exe", "8.1.0", r"C:\Program Files (x86)\AnyDesk"),
    ("chrome.exe", "129.0.6668.59", r"C:\Program Files\Google\Chrome\Application"),
]


def _pick(seq: list[Any], *key: object) -> Any:
    return seq[int(_h(*key) * len(seq)) % len(seq)]


def _room(hostname: str) -> str:
    parts = hostname.split("-")
    return "-".join(parts[:2]) if len(parts) >= 3 else ""


# ---- Hardware and security fields ------------------------------------------------------------------------------


def _hardware(d: Device) -> dict[str, Any]:
    h, t = d.hostname, d.type
    chassis = str((d.hardware or {}).get("chassis") or "")
    rack = t in ("server", "rdp_server")
    laptop = chassis == "laptop" or h.upper().startswith("LAPTOP-")
    if rack:
        monitors: list[dict[str, Any]] = []
    else:
        count = 4 if h == DEMO_TRADING_PC else 2 if (h == SHOWCASE_PC or _h(h, "dual") < 0.2) else 1
        if laptop:
            count = 0 if _h(h, "dock") < 0.5 else 1
        monitors = []
        for i in range(count):
            maker, model, year = _pick(MONITORS, h, "mon", i if h != DEMO_TRADING_PC else 0)
            serial = f"{maker[:2].upper()}{int(_h(h, 'mser', i) * 1e8):08d}"
            monitors.append({"manufacturer": maker, "model": model, "serial": serial, "year": year})
    keyboards = [] if rack else [{"name": "HID Keyboard Device"}]
    mice = [] if rack else [{"name": "HID-compliant mouse"}]
    if laptop:
        keyboards = [{"name": "Standard PS/2 Keyboard"}]
        mice = [{"name": "HID-compliant touch pad"}, {"name": "HID-compliant mouse"}]
    printers: list[dict[str, Any]] = []
    room = _room(h)
    if not rack and room:
        # The room's network printer (the "PRN01" devices in the demo layout).
        n = 240 + int(_h(room, "prn") * 10)
        subnet = "192.168.5" if room.startswith("HO") else "10.10.1" if room.startswith("BR1") else "10.10.2"
        printers.append(
            {
                "name": f"HP LaserJet Pro M404 ({room})",
                "driver": "HP LaserJet Pro M404-M405 PCL 6 (V3)",
                "port": f"IP_{subnet}.{n}",
                "network": True,
                "default": _h(h, "defprn") < 0.85,
                "shared": False,
            }
        )
        if "R1" in room and not room.startswith("HO-R3") and _h(h, "billing") < 0.4:
            # Billing and accounts desks print bills on a dot-matrix printer on USB.
            printers.append(
                {
                    "name": "TVS MSP 250 Star",
                    "driver": "TVS MSP 250 Star",
                    "port": "USB001",
                    "network": False,
                    "default": not printers[0]["default"],
                    "shared": _h(h, "share") < 0.15,
                }
            )
    wifi = h in WIFI_PCS or laptop
    link: dict[str, Any] = {"kind": "wifi" if wifi else "ethernet", "wifi": None}
    if wifi:
        signal = 45 + int(_h(h, "sig") * 50)
        five = _h(h, "band") < 0.6
        link["wifi"] = {
            "ssid": "Orbit-Office-5G" if five else "Orbit-Office",
            "signal_pct": signal,
            "band": "5 GHz" if five else "2.4 GHz",
            "rx_mbps": 433.3 if five else 144.4,
            "tx_mbps": 390.0 if five else 130.0,
        }
    out: dict[str, Any] = {
        "monitors": monitors,
        "peripherals": {"keyboards": keyboards, "mice": mice},
        "printers": printers,
        "network_link": link,
    }
    if (d.os or {}).get("family") != "linux":
        out["wake"] = _wake(d, wifi=wifi, laptop=laptop, rack=rack)
    return out


def _wake(d: Device, *, wifi: bool, laptop: bool, rack: bool) -> dict[str, Any]:
    """The orbit.power value (already cleaned) of a demo Windows PC or server."""
    h = d.hostname
    first = next((e for e in d.ips or [] if isinstance(e, dict) and e.get("ip")), None)
    nic = None
    if not wifi and first is not None:
        intel = _h(h, "nicmaker") < 0.4
        nic = {
            "name": first.get("interface") or "Ethernet",
            "description": "Intel(R) Ethernet Connection (7) I219-V" if intel else "Realtek PCIe GbE Family Controller",
            "mac": str(first.get("mac") or "").upper() or None,
            "ip": first.get("ip"),
            "prefix": first.get("prefix") or 24,
            "gateway": first.get("gateway"),
            "speed_mbps": 1000,
        }
    r = _h(h, "wol")
    magic = "off" if h in WAKE_OFF_PCS or (not rack and h != SHOWCASE_PC and r < 0.05) else "on"
    armed = not (h in WAKE_NOT_ARMED_PCS or (not rack and h != SHOWCASE_PC and 0.05 <= r < 0.08))
    hibernate = laptop or _h(h, "hib") < 0.1
    return {
        "link": "wifi" if wifi else "ethernet",
        "wired_present": not wifi or not laptop,
        "nic": nic,
        "wol": {
            "magic": magic if nic else "unknown",
            "shutdown": "on" if _h(h, "s5") < 0.7 else "off",
            "modern_standby": "on" if laptop else "not_supported",
        },
        "wake_armed": armed if nic else None,
        "magic_only": None,
        "sleep": {
            "s3": not laptop,
            "s0_low_power_idle": laptop,
            "hibernate": hibernate,
            "hybrid_sleep": False,
            "hibernate_after_s": 10800 if hibernate and not laptop else 0,
        },
        "fast_startup": hibernate,
        "last_sleep": None,
        "last_wake": None,
        "errors": [],
    }


def _security(d: Device) -> dict[str, Any]:
    h, t = d.hostname, d.type
    server = t in ("server", "rdp_server", "shared_pc")
    laptop = h.upper().startswith("LAPTOP-")
    on = laptop or h == SHOWCASE_PC or (not server and _h(h, "bl") < 0.35)
    volumes = [
        {
            "drive": "C:",
            "protection": "on" if on else "off",
            "status": "Fully encrypted" if on else "Fully decrypted",
            "method": "XTS-AES 128" if on else None,
        }
    ]
    if t in ("server", "rdp_server"):
        volumes.append({"drive": "E:", "protection": "off", "status": "Fully decrypted", "method": None})
    bitlocker = {"volumes": volumes, "system_drive": "on" if on else "off", "reason": None}
    if h == DEMO_SHARED_PC:  # Windows Server without the BitLocker feature, like the dev PC
        bitlocker = {"volumes": [], "system_drive": "off", "reason": "not_installed"}

    admins = [
        {"name": f"{h}\\Administrator", "kind": "user", "source": "local"},
        {"name": f"{h}\\itadmin", "kind": "user", "source": "local"},
    ]
    extra = EXTRA_ADMIN_PCS.get(h)
    if extra:
        admins.append({"name": f"{h}\\{extra}", "kind": "user", "source": "local"})
    elif not server and _h(h, "useradmin") < 0.12:
        admins.append({"name": f"{h}\\{user_for(h)}", "kind": "user", "source": "local"})
    if h == "HO-R3-PC04":
        admins.append({"name": "S-1-5-21-3623811015-3361044348-30300820-1013", "kind": "user", "source": "unknown"})

    r = _h(h, "lock")
    if server:
        screen = {
            "enabled": True,
            "timeout_seconds": 900,
            "source": "policy",
            "users_checked": None,
            "users_without_lock": None,
        }
    elif h == SHOWCASE_PC or r < 0.4:
        screen = {
            "enabled": True,
            "timeout_seconds": 600,
            "source": "policy",
            "users_checked": None,
            "users_without_lock": None,
        }
    elif r < 0.7:
        screen = {
            "enabled": True,
            "timeout_seconds": 300 + int(_h(h, "lt") * 3) * 300,
            "source": "user",
            "users_checked": 1,
            "users_without_lock": 0,
        }
    elif r < 0.88:
        screen = {
            "enabled": True,
            "timeout_seconds": 1800,
            "source": "user",
            "users_checked": 1,
            "users_without_lock": 0,
        }
    else:
        screen = {
            "enabled": False,
            "timeout_seconds": None,
            "source": "none",
            "users_checked": 1,
            "users_without_lock": 1,
        }

    if h == DEMO_SHARED_PC:
        firewall = {"domain": False, "private": False, "public": False, "active": ["public"]}
    elif _h(h, "fw") < 0.05:
        firewall = {"domain": True, "private": True, "public": False, "active": ["private"]}
    else:
        firewall = {"domain": True, "private": True, "public": True, "active": ["private"]}
    return {"bitlocker": bitlocker, "local_admins": admins, "screen_lock": screen, "firewall": firewall}


def apply_pc_fields(d: Device) -> None:
    """Add the agent 0.2.4 fields to an agent device's cached inventory (new dicts: JSON columns need that)."""
    if d.discovered_by != "agent" or not isinstance(d.hardware, dict) or "discovery" in d.hardware:
        return
    d.hardware = {**d.hardware, **_hardware(d)}
    if isinstance(d.security, dict):
        d.security = {**d.security, **_security(d)}


# ---- Work hours and app usage -------------------------------------------------------------------------------------


def _midnight(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC) - IST


def _at(midnight: datetime, key: tuple[object, ...], start_min: int, span_min: int) -> datetime:
    # Same formula as demo_logons._at, so the first activity follows the demo logon.
    minutes = start_min + int(_h(*key, "m") * span_min)
    return midnight + timedelta(minutes=minutes, seconds=int(_h(*key, "s") * 60))


def _mix_for(d: Device) -> list[tuple[tuple[str, str], float]]:
    h = d.hostname
    if h == DEMO_TRADING_PC:
        return MIX_DEALER
    if d.type == "rdp_client":
        return MIX_BRANCH_PC
    if h.startswith("HO-R1"):
        return MIX_ACCOUNTS
    if h.startswith("HO-R3"):
        return MIX_IT
    return MIX_SALES


def _user_day(
    key: str,
    user: str,
    day: date,
    start: datetime,
    end: datetime,
    now: datetime,
    mix: list[tuple[tuple[str, str], float]],
    app_limit: int,
    lunch: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """One user's day from `start` to `end` (cut at now for today): the activity row and the top app rows."""
    if start >= now:
        return None
    last = min(end, now - timedelta(minutes=2))
    if last <= start:
        return None
    span = (last - start).total_seconds()
    idle_share = 0.12 + 0.12 * _h(key, user, day, "idle")
    lunch_s = (1800 + _h(key, user, day, "lunch") * 1800) if lunch and span > 5 * 3600 else 0.0
    idle = int(span * idle_share + lunch_s)
    active = max(0, int(span) - idle)
    row = {
        "day": day,
        "username": user,
        "first_active_at": start,
        "last_active_at": last,
        "active_seconds": min(active, 86400),
        "idle_seconds": min(idle, 86400),
    }
    weights = [(app, w * (0.6 + 0.8 * _h(key, user, day, app[0]))) for app, w in mix]
    total = sum(w for _, w in weights) or 1.0
    apps = sorted(
        ({"app": app[0], "app_title": app[1], "seconds": int(active * w / total)} for app, w in weights),
        key=lambda a: -int(a["seconds"]),
    )[:app_limit]
    return row, [{**a, "day": day, "username": user} for a in apps if int(a["seconds"]) > 0]


def _activity_rows(devices: list[Device], now: datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_name = {d.hostname: d for d in devices}
    today = (now + IST).date()
    acts: list[dict[str, Any]] = []
    apps: list[dict[str, Any]] = []
    seen: set[tuple[int, date, str]] = set()

    def add(device: Device, result: tuple[dict[str, Any], list[dict[str, Any]]] | None) -> None:
        if result is None:
            return
        row, app_rows = result
        # Two demo branch PCs can get the same made-up user name: one Windows account per server and day.
        slot = (device.id, row["day"], row["username"].lower())
        if slot in seen:
            return
        seen.add(slot)
        acts.append({**row, "device_id": device.id, "updated_at": now})
        apps.extend({**a, "device_id": device.id, "updated_at": now} for a in app_rows)

    clients = branch_clients()
    for back in range(DAYS - 1, -1, -1):
        day = today - timedelta(days=back)
        if day.weekday() == 6:  # Sunday: office closed
            continue
        midnight = _midnight(day)
        saturday = day.weekday() == 5
        app_limit = 6 if back < 7 else 2  # fewer apps on older days keeps the seed fast
        key = day.isoformat()
        for d in devices:
            h = d.hostname
            if d.type in ("pc", "rdp_client"):
                if _h(h, "absent", key) < 0.08 or (saturday and _h(h, "sat") >= 0.35):
                    continue
                start = _at(midnight, (h, "in", key), 9 * 60, 60) + timedelta(minutes=1)
                if saturday:
                    end = start + timedelta(hours=4, minutes=int(_h(h, "satlen", key) * 60))
                else:
                    end = _at(midnight, (h, "out", key), 18 * 60, 90) - timedelta(minutes=3)
                add(d, _user_day(h, user_for(h), day, start, end, now, _mix_for(d), app_limit, True))
            elif d.type == "shared_pc" and not saturday:
                start = _at(midnight, (h, "in", key), 9 * 60, 30) + timedelta(minutes=1)
                end = _at(midnight, (h, "out", key), 18 * 60, 90)
                add(d, _user_day(h, user_for(h), day, start, end, now, MIX_ACCOUNTS, app_limit, True))
                rdp_start = _at(midnight, (h, "rdp", key), 9 * 60 + 30, 30)
                add(d, _user_day(h, "pankaj.ho", day, rdp_start, end, now, MIX_SALES, app_limit, True))
            elif d.type == "server" and _h(h, "admin", key) < 0.3:
                start = _at(midnight, (h, "adm", key), 11 * 60, 300)
                end = start + timedelta(minutes=20 + int(_h(h, "admd", key) * 70))
                add(d, _user_day(h, "administrator", day, start, end, now, MIX_SERVER_ADMIN, 3, False))
        # RDP servers: the branch PCs' users work in their sessions there.
        if saturday:
            continue
        for k, (client, _ip) in enumerate(clients):
            server = by_name.get(rdp_server_name(k % RDP_SERVER_COUNT + 1))
            if server is None or _h(client, "absent", key) < 0.08:
                continue
            start = _at(midnight, (client, "rdp", key), 9 * 60 + 15, 60) + timedelta(minutes=1)
            end = _at(midnight, (client, "rdpout", key), 17 * 60 + 45, 75) - timedelta(minutes=2)
            add(server, _user_day(client, user_for(client), day, start, end, now, MIX_RDP_SESSION, app_limit, True))
    return acts, apps


# ---- Events ---------------------------------------------------------------------------------------------------------


def _event(
    device: Device, at: datetime, kind: str, title: str, detail: dict[str, Any], key: str, now: datetime
) -> dict[str, Any]:
    return {
        "device_id": device.id,
        "at": at,
        "kind": kind,
        "title": title[:255],
        "detail": detail,
        "key": key,
        "created_at": now,
    }


def _event_rows(devices: list[Device], now: datetime) -> tuple[list[dict[str, Any]], list[Event]]:
    today = (now + IST).date()
    rows: list[dict[str, Any]] = []
    feed: list[Event] = []

    def workday(back: int) -> int:
        # Sundays have no events: the showcase PC's fixed days move one day further back then (else the demo lacks
        # its crash or blue screen on the days those dates fall on a Sunday).
        return back + 1 if (today - timedelta(days=back)).weekday() == 6 else back

    crash_day, bsod_day = workday(2), workday(12)
    for d in devices:
        h = d.hostname
        showcase = h == SHOWCASE_PC
        pcs = d.type in ("pc", "rdp_client", "shared_pc")
        for back in range(DAYS - 1, -1, -1):
            day = today - timedelta(days=back)
            if day.weekday() == 6:
                continue
            key = day.isoformat()
            midnight = _midnight(day)
            # USB drives: a few desks copy files now and then (the showcase PC twice).
            usb = pcs and ((_h(h, "usbpc") < 0.12 and _h(h, "usb", key) < 0.12) or (showcase and back in (1, 6)))
            if usb:
                at = _at(midnight, (h, "usbat", key), 10 * 60, 420)
                vendor, model, size = _pick(USB_DRIVES, h, "usbdev", key)
                serial = f"{int(_h(h, 'usbser', vendor) * 1e14):014d}"
                rows.append(
                    _event(
                        d,
                        at,
                        "usb_connected",
                        f"USB drive connected: {vendor} {model} ({size} GB)",
                        {
                            "vendor": vendor,
                            "model": model,
                            "serial": serial,
                            "size_gb": size,
                            "source": "partition_log",
                        },
                        f"usb:{h}:{key}",
                        now,
                    )
                )
            # App crashes and hangs.
            if (pcs or d.type == "rdp_server") and (
                (_h(h, "crashy") < 0.2 and _h(h, "crash", key) < 0.1) or (showcase and back == crash_day)
            ):
                at = _at(midnight, (h, "crashat", key), 9 * 60 + 30, 480)
                app, ver, module, code, path = _pick(CRASH_APPS, h, "crashapp", key)
                rows.append(
                    _event(
                        d,
                        at,
                        "app_crash",
                        f"{app} crashed",
                        {
                            "app": app,
                            "version": ver,
                            "module": module,
                            "exception_code": code,
                            "path": f"{path}\\{app}",
                        },
                        f"app_crash:{h}:{key}",
                        now,
                    )
                )
            if pcs and _h(h, "hangy") < 0.12 and _h(h, "hang", key) < 0.08:
                at = _at(midnight, (h, "hangat", key), 9 * 60 + 30, 480)
                app, ver, path = _pick(HANG_APPS, h, "hangapp", key)
                rows.append(
                    _event(
                        d,
                        at,
                        "app_hang",
                        f"{app} stopped responding",
                        {"app": app, "version": ver, "path": f"{path}\\{app}"},
                        f"app_hang:{h}:{key}",
                        now,
                    )
                )
            # Blue screens: rare.
            if (pcs and _h(h, "bsodpc") < 0.04 and _h(h, "bsod", key) < 0.05) or (showcase and back == bsod_day):
                at = _at(midnight, (h, "bsodat", key), 10 * 60, 400)
                code, name = _pick(STOP_CODES, h, "stop", key)
                rows.append(
                    _event(
                        d,
                        at,
                        "bsod",
                        f"Blue screen: stop code {code} ({name})",
                        {
                            "code": code,
                            "name": name,
                            "parameters": f"{code.lower()} (0x0000000000000003, ...)",
                            "dump_file": r"C:\Windows\MEMORY.DMP",
                        },
                        f"bsod:{h}:{key}",
                        now,
                    )
                )
        extra = EXTRA_ADMIN_PCS.get(h)
        if extra:
            # An admin account added a few days ago (what the backend's admin comparison records).
            at = now - timedelta(days=3 + int(_h(h, "admday") * 4), hours=int(_h(h, "admhr") * 5))
            name = f"{h}\\{extra}"
            rows.append(
                _event(
                    d,
                    at,
                    "admin_added",
                    f"New admin account: {name}",
                    {"name": name, "kind": "user", "source": "local"},
                    f"admin_added:{h}:{extra}",
                    now,
                )
            )
            feed.append(
                Event(
                    at=at,
                    severity="warning",
                    kind="admin_added",
                    title=f"New admin account on {h}: {name}",
                    device_id=d.id,
                )
            )
        if showcase:
            at = now - timedelta(days=9, hours=2)
            name = f"{h}\\temp.install"
            rows.append(
                _event(
                    d,
                    at - timedelta(days=1),
                    "admin_added",
                    f"New admin account: {name}",
                    {"name": name, "kind": "user", "source": "local"},
                    f"admin_added:{h}:temp",
                    now,
                )
            )
            rows.append(
                _event(
                    d,
                    at,
                    "admin_removed",
                    f"Admin account removed: {name}",
                    {"name": name},
                    f"admin_removed:{h}:temp",
                    now,
                )
            )
    return [r for r in rows if r["at"] <= now], feed


def seed_pc_data(db: Session, now: datetime) -> None:
    """30 days of work hours, app usage and PC events for the approved agent devices (bulk inserts)."""
    devices = list(
        db.scalars(
            select(Device).where(Device.discovered_by == "agent", Device.state == "approved").order_by(Device.id)
        ).all()
    )
    if not devices:
        return
    acts, apps = _activity_rows(devices, now)
    events, feed = _event_rows(devices, now)
    # Core inserts (executemany): about twice as fast as ORM bulk inserts for these many small rows.
    for table, rows in (
        (UserActivityDay.__table__, acts),
        (AppUsageDay.__table__, apps),
        (DeviceEvent.__table__, events),
    ):
        if rows:
            db.execute(insert(table), rows)
    db.add_all(feed)
