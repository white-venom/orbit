"""The Orbit server's own resource use (request 148): the Overview's "Orbit server" card.

Sources, all read without any new collector or mounted Docker socket:
- The Orbit VM (what the Docker host sees from inside the backend container): CPU from /proc/stat (the change since the
  last read, so about one minute), RAM from /proc/meminfo, disk from the root filesystem (statvfs).
- Database sizes: pg_database_size on the backend's own connection. The Zabbix database is closed to the orbit role
  (infra/postgres/init/01-create-dbs.sql), so it shows only when that role may connect (or is in pg_read_all_stats).
- The Windows host's drives: the disks the host's own PC Helper reported (Device.hardware["disks"]); the host is the
  device that has settings.firewall_source_ip as an address.
Not shown: RAM per container. The container stats need the Docker socket, which is never mounted into the backend.

Levels (amber / red): CPU over 85 / 95 %, RAM over 80 / 90 %, VM disk free under 20 / 10 %, host drive free under
30 / 15 GB. A red level raises an alert in the "Orbit health" group (health.orbit_server, orbit_health.sync_alerts).
The numbers are cached for CACHE_SECONDS.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .config import Settings, get_settings
from .models import Device
from .timeutil import iso, utcnow

log = logging.getLogger("orbit.server")

CACHE_SECONDS = 60
GB = 1024**3
MB = 1024**2

CPU_AMBER, CPU_RED = 85.0, 95.0
RAM_AMBER, RAM_RED = 80.0, 90.0
DISK_FREE_AMBER, DISK_FREE_RED = 20.0, 10.0  # percent free on the VM disk
DRIVE_AMBER_GB, DRIVE_RED_GB = 30.0, 15.0  # free GB on a host drive
RULE = "health.orbit_server"

_lock = threading.Lock()
_cache: tuple[float, dict[str, Any]] | None = None
_last_cpu: tuple[float, int, int] | None = None  # (taken at, total ticks, idle ticks)


def reset_cache() -> None:
    global _cache, _last_cpu
    with _lock:
        _cache = None
        _last_cpu = None


def level_high(value: float | None, amber: float, red: float) -> str:
    """A level for a value that is bad when high (CPU %, RAM %)."""
    if value is None:
        return "unknown"
    return "red" if value > red else "amber" if value > amber else "ok"


def level_low(value: float | None, amber: float, red: float) -> str:
    """A level for a value that is bad when low (free space)."""
    if value is None:
        return "unknown"
    return "red" if value < red else "amber" if value < amber else "ok"


def _worst(levels: list[str]) -> str:
    for lv in ("red", "amber"):
        if lv in levels:
            return lv
    return "ok" if "ok" in levels else "unknown"


# ------------------------------------------------------------------------------------------------ the VM


def _read_cpu_ticks() -> tuple[int, int] | None:
    try:
        with open("/proc/stat", encoding="ascii") as f:
            parts = f.readline().split()
        nums = [int(x) for x in parts[1:9]]
    except (OSError, ValueError):
        return None
    if parts[:1] != ["cpu"] or len(nums) < 5:
        return None
    return sum(nums), nums[3] + nums[4]  # idle + iowait


def _cpu_percent() -> float | None:
    """CPU use since the last read; the first read measures over a short moment."""
    global _last_cpu
    now = time.monotonic()
    cur = _read_cpu_ticks()
    if cur is None:
        return None
    prev = _last_cpu
    _last_cpu = (now, cur[0], cur[1])
    if prev is None or now - prev[0] > 600:
        time.sleep(0.3)
        again = _read_cpu_ticks()
        if again is None:
            return None
        prev, cur = (now, cur[0], cur[1]), again
        _last_cpu = (time.monotonic(), again[0], again[1])
    total, idle = cur[0] - prev[1], cur[1] - prev[2]
    if total <= 0:
        return None
    return round(max(0.0, min(100.0, 100.0 * (total - idle) / total)), 1)


def _read_meminfo() -> tuple[float, float] | None:
    """(used GB, total GB) of the VM."""
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            kb = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in f if ":" in line)}
    except (OSError, ValueError):
        return None
    total, avail = kb.get("MemTotal"), kb.get("MemAvailable")
    if not total or avail is None:
        return None
    return round((total - avail) * 1024 / GB, 2), round(total * 1024 / GB, 2)


def _vm_live() -> dict[str, Any]:
    cpu = _cpu_percent()
    mem = _read_meminfo()
    try:
        du = shutil.disk_usage("/")
        disk: tuple[float, float] | None = (round((du.total - du.free) / GB, 1), round(du.total / GB, 1))
    except OSError:
        disk = None
    return {
        "cpu_percent": cpu,
        "cpus": os.cpu_count(),
        "ram_used_gb": mem[0] if mem else None,
        "ram_total_gb": mem[1] if mem else None,
        "disk_used_gb": disk[0] if disk else None,
        "disk_total_gb": disk[1] if disk else None,
    }


# What a demo server shows (data_source "demo": the container is not the real Orbit VM).
_DEMO_VM = {
    "cpu_percent": 12.0,
    "cpus": 4,
    "ram_used_gb": 1.9,
    "ram_total_gb": 5.9,
    "disk_used_gb": 21.0,
    "disk_total_gb": 96.0,
}
_DEMO_DBS = [{"name": "Orbit", "size_mb": 21.0}, {"name": "Zabbix", "size_mb": 1024.0}]
_DEMO_DRIVES = [
    {"name": "C:", "free_gb": 182.0, "total_gb": 244.0},
    {"name": "E:", "free_gb": 141.0, "total_gb": 222.0},
]


def _vm_block(vm: dict[str, Any]) -> dict[str, Any]:
    ram_used, ram_total = vm["ram_used_gb"], vm["ram_total_gb"]
    disk_used, disk_total = vm["disk_used_gb"], vm["disk_total_gb"]
    ram_pct = round(100 * ram_used / ram_total, 1) if ram_used is not None and ram_total else None
    free_pct = round(100 * (disk_total - disk_used) / disk_total, 1) if disk_used is not None and disk_total else None
    cpu = vm["cpu_percent"]
    return {
        **vm,
        "ram_percent": ram_pct,
        "disk_free_percent": free_pct,
        "cpu_level": level_high(cpu, CPU_AMBER, CPU_RED),
        "ram_level": level_high(ram_pct, RAM_AMBER, RAM_RED),
        "disk_level": level_low(free_pct, DISK_FREE_AMBER, DISK_FREE_RED),
    }


# ------------------------------------------------------------------------------------------------ databases


def _databases(db: Session) -> list[dict[str, Any]]:
    """[{name, size_mb}] for the Orbit database and, when this role may read it, the Zabbix database."""
    try:
        if db.get_bind().dialect.name != "postgresql":
            return []
        with db.begin_nested():
            rows = db.execute(
                text(
                    "SELECT datname, CASE WHEN has_database_privilege(datname, 'CONNECT') "
                    "OR pg_has_role(current_user, 'pg_read_all_stats', 'member') "
                    "THEN pg_database_size(datname) END "
                    "FROM pg_database WHERE datname IN (current_database(), 'zabbix') ORDER BY datname"
                )
            ).all()
    except Exception:
        log.warning("database sizes not read", exc_info=True)
        return []
    names = {"zabbix": "Zabbix"}
    out = [
        {"name": names.get(str(n), "Orbit"), "size_mb": round(int(size) / MB, 1)}
        for n, size in rows
        if size is not None
    ]
    out.sort(key=lambda x: 0 if x["name"] == "Orbit" else 1)
    return out


# ------------------------------------------------------------------------------------------------ the host PC


def _host_device(db: Session, settings: Settings) -> Device | None:
    ip = (settings.firewall_source_ip or "").strip()
    if not ip:
        return None
    for d in db.scalars(select(Device).where(Device.state != "retired").order_by(Device.id)):
        addrs = {d.primary_ip} | {str(x.get("ip")) for x in d.ips or [] if isinstance(x, dict)}
        if ip in addrs:
            return d
    return None


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f >= 0 else None


def _host(db: Session, settings: Settings) -> dict[str, Any]:
    dev = _host_device(db, settings)
    drives: list[dict[str, Any]] = []
    if dev is not None and isinstance(dev.hardware, dict):
        for x in dev.hardware.get("disks") or []:
            if not isinstance(x, dict):
                continue
            name = str(x.get("name") or "").strip().rstrip("\\/")
            total, free = _num(x.get("size_gb")), _num(x.get("free_gb"))
            if name and total and free is not None:
                drives.append({"name": name, "free_gb": round(free, 1), "total_gb": round(total, 1)})
    elif settings.data_source == "demo":
        drives = [dict(x) for x in _DEMO_DRIVES]
    for dr in drives:
        dr["level"] = level_low(dr["free_gb"], DRIVE_AMBER_GB, DRIVE_RED_GB)
    drives.sort(key=lambda x: x["name"])
    return {
        "device_id": dev.id if dev is not None else None,
        "hostname": dev.hostname if dev is not None else None,
        "drives": drives,
    }


# ------------------------------------------------------------------------------------------------ the whole card


def snapshot(db: Session, settings: Settings | None = None, *, fresh: bool = False) -> dict[str, Any]:
    """The card's numbers, cached for CACHE_SECONDS (`fresh` skips the cache)."""
    global _cache
    settings = settings or get_settings()
    with _lock:
        if not fresh and _cache is not None and time.monotonic() - _cache[0] < CACHE_SECONDS:
            return _cache[1]
        demo = settings.data_source == "demo"
        data = {
            "as_of": iso(utcnow()),
            "vm": _vm_block(dict(_DEMO_VM) if demo else _vm_live()),
            "databases": [dict(x) for x in _DEMO_DBS] if demo else _databases(db),
            "host": _host(db, settings),
        }
        levels = [data["vm"]["cpu_level"], data["vm"]["ram_level"], data["vm"]["disk_level"]]
        levels += [d["level"] for d in data["host"]["drives"]]
        data["level"] = _worst(levels)
        _cache = (time.monotonic(), data)
        return data


def red_problems(data: dict[str, Any]) -> dict[str, str]:
    """{alert key suffix: sentence} for every red level of a snapshot."""
    vm, out = data["vm"], {}
    if vm["cpu_level"] == "red":
        out["cpu"] = f"The Orbit server's CPU is at {vm['cpu_percent']:.0f} %."
    if vm["ram_level"] == "red":
        out["ram"] = (
            f"The Orbit server has used {vm['ram_used_gb']:.1f} of {vm['ram_total_gb']:.1f} GB of its RAM "
            f"({vm['ram_percent']:.0f} %)."
        )
    if vm["disk_level"] == "red":
        out["disk"] = (
            f"The Orbit server's disk is nearly full: {vm['disk_used_gb']:.0f} of {vm['disk_total_gb']:.0f} GB used."
        )
    for dr in data["host"]["drives"]:
        if dr["level"] == "red":
            out[f"drive_{dr['name'].lower().rstrip(':')}"] = (
                f"Drive {dr['name']} of the PC that runs Orbit has {dr['free_gb']:.0f} GB free of {dr['total_gb']:.0f} GB."
            )
    return out


def sync_alerts(db: Session, settings: Settings | None = None) -> None:
    """One critical alert per red level, closed when the level recovers (called by orbit_health.sync_alerts)."""
    from .alerts import _reconcile

    want: dict[str, Any] = {}
    for suffix, sentence in red_problems(snapshot(db, settings)).items():
        want[f"orbit_server:{suffix}"] = dict(
            severity="critical",
            title="The Orbit server is running out of " + {"cpu": "CPU", "ram": "RAM", "disk": "disk space"}.get(
                suffix, "disk space on its PC"
            ),
            summary=sentence + " Look at it soon, before Orbit slows down or stops.",
            detail={"part": suffix},
        )
    _reconcile(db, RULE, want, reason="The Orbit server has enough resources again")
