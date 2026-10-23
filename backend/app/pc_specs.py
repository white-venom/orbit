"""The Devices list's "PC specs" column (request 161): one short line from the stored inventory, plus the full
details for the hover. Pure functions of Device.hardware / Device.os, so a missing field just drops its part."""

from __future__ import annotations

import re
from typing import Any

# Disk sizes are reported in GiB (237.9 for a "256 GB" disk): snap the decimal size to the size on the box.
_COMMON_GB = (120, 128, 240, 250, 256, 320, 480, 500, 512, 640, 750, 960, 1000, 1024, 2000, 3000, 4000, 6000, 8000)
_GIB = 1.0737


def cpu_short(cpu: Any) -> str | None:
    """"Intel(R) Core(TM) i5-10400 CPU @ 2.90GHz" -> "Core i5-10400"; "AMD Ryzen 5 5600G with Radeon Graphics" ->
    "Ryzen 5 5600G"; "Intel(R) Xeon(R) CPU E5-2650 v4 @ 2.20GHz" -> "Xeon E5-2650 v4"."""
    c = str(cpu or "").replace("\x00", "").strip()
    if not c:
        return None
    c = re.sub(r"\((R|TM|C)\)", "", c, flags=re.I)
    c = re.sub(r"@.*$", "", c)
    c = re.sub(r"\s+with\s+Radeon.*$", "", c, flags=re.I)
    c = re.sub(r"^\d{1,2}(st|nd|rd|th) Gen\s+", "", c, flags=re.I)
    c = re.sub(r"\b(Intel|AMD|CPU|Processor)\b", "", c, flags=re.I)
    c = re.sub(r"\b\d+-Core\b", "", c, flags=re.I)
    c = re.sub(r"\s+", " ", c).strip()
    return c[:40] or str(cpu).strip()[:40]


def ram_label(ram_gb: Any) -> str | None:
    try:
        v = float(ram_gb)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    # 7.8 GB usable on an 8 GB box: show the size on the box.
    n = round(v) if v >= 1.5 else round(v, 1)
    return f"{n:g} GB"


def disk_size_label(size_gb: Any) -> str | None:
    try:
        v = float(size_gb)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    dec = v * _GIB
    near = min(_COMMON_GB, key=lambda s: abs(s - dec))
    n = near if abs(near - dec) / near <= 0.06 else round(dec)
    if n == 1024:
        n = 1000
    return f"{n / 1000:g} TB" if n >= 1000 else f"{n} GB"


def _media(value: Any) -> str | None:
    m = str(value or "").lower()
    if "ssd" in m or "nvme" in m:
        return "SSD"
    if "hdd" in m:
        return "HDD"
    return None


def os_short(name: Any) -> str | None:
    n = str(name or "").replace("\x00", "").strip()
    if not n:
        return None
    n = re.sub(r"^Microsoft\s+", "", n, flags=re.I)
    if re.match(r"(?i)windows server", n):
        n = re.sub(r"\s+(Standard|Datacenter|Essentials|Foundation|Evaluation)\b.*$", "", n, flags=re.I)
    else:
        n = re.sub(r"\s+(Single Language|N)$", "", n, flags=re.I)
    m = re.match(r"(?i)(ubuntu|debian|centos|rocky linux|almalinux)\s+(\d+(?:\.\d+)?)", n)
    if m:
        return f"{m.group(1).title() if m.group(1).islower() else m.group(1)} {m.group(2)}"
    return n[:40]


def _disks(hw: dict[str, Any]) -> list[dict[str, Any]]:
    """Physical disks when reported (they know SSD or HDD), else the logical ones."""
    for key in ("physical_disks", "disks"):
        rows = [x for x in hw.get(key) or [] if isinstance(x, dict) and disk_size_label(x.get("size_gb"))]
        if rows:
            return rows
    return []


def build(hardware: Any, os_info: Any, machine: str | None = None) -> dict[str, Any] | None:
    """{"line": "Core i5-10400 · 8 GB RAM · 256 GB SSD · Windows 10 Pro", "details": [...]}, or None when nothing is known."""
    hw = hardware if isinstance(hardware, dict) else {}
    os_ = os_info if isinstance(os_info, dict) else {}
    parts: list[str] = []
    details: list[str] = []

    cpu = cpu_short(hw.get("cpu"))
    if cpu:
        parts.append(cpu)
        cores = hw.get("cpu_cores")
        full = str(hw.get("cpu") or "").strip()
        extra = f" ({cores} cores)" if isinstance(cores, int) and not isinstance(cores, bool) and cores > 0 else ""
        details.append(f"Processor: {full or cpu}{extra}")
    ram = ram_label(hw.get("ram_gb"))
    if ram:
        parts.append(f"{ram} RAM")
        details.append(f"Memory: {ram} (modules not reported)")
    disks = _disks(hw)
    if disks:
        main = max(disks, key=lambda x: float(x.get("size_gb") or 0))
        size = disk_size_label(main.get("size_gb"))
        media = _media(main.get("media"))
        parts.append(f"{size} {media}" if media else str(size))
        for x in disks:
            label = f"{disk_size_label(x.get('size_gb'))}{' ' + m if (m := _media(x.get('media'))) else ''}"
            name = str(x.get("model") or x.get("name") or "").strip()
            details.append(f"Disk: {label}{f' ({name})' if name else ''}")
    osn = os_short(os_.get("name"))
    if osn:
        parts.append(osn)
        ver = " ".join(str(os_[k]) for k in ("version", "build") if os_.get(k))
        details.append(f"System: {os_.get('name')}{f' {ver}' if ver else ''}")
    if machine:
        details.insert(0, f"Machine: {machine}")
    if not parts:
        return None
    return {"line": " · ".join(parts), "details": details}
