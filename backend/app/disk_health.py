"""Disk health (req 28): the physical disks' health, predictive failure and wear, from the agent inventory.

The agent (0.2.3+) adds a `physical_disks` list to `orbit.inventory`, each disk with `health`
(MSFT_PhysicalDisk.HealthStatus: healthy / warning / unhealthy / unknown), `operational_status` (text),
`predict_failure` (SMART, root\\wmi) and, when readable as SYSTEM, reliability counters (temperature, wear,
power-on hours, uncorrected read/write errors).

The Linux agent sends the same fields from `smartctl` (the disk's own SMART self-check: `health` healthy / unhealthy,
`operational_status` "OK" / "Predictive Failure"), so the reasons name who judged the disk: "Windows" on Windows (and
when the OS is not known yet), "SMART" on Linux (`os_family`, from app/linux.py).

This turns them into a plain state per disk and per device (ok / warning / critical / unknown) with short reasons.
The low-free-space check stays in risk.py (Security), so it is not repeated here.
"""

from __future__ import annotations

from typing import Any

# Thresholds. Kept as named constants so they are easy to find and change.
WEAR_WARNING_PCT = 80  # SSD estimated wear-out
WEAR_CRITICAL_PCT = 90
TEMP_WARNING_C = 60  # disk temperature
TEMP_CRITICAL_C = 70

# States, worst first for comparisons.
_ORDER = {"critical": 0, "warning": 1, "unknown": 2, "ok": 3}


def _num(value: Any) -> float | None:
    try:
        if value is None or isinstance(value, bool):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    n = _num(value)
    return int(n) if n is not None else None


def _worst(states: list[str]) -> str:
    if not states:
        return "unknown"
    return min(states, key=lambda s: _ORDER.get(s, 2))


def reported_by(os_family: str | None = None) -> str:
    """Who judged the disk, for the reason texts: SMART on Linux (smartctl), else Windows."""
    return "SMART" if os_family == "linux" else "Windows"


def disk_state(disk: dict[str, Any], os_family: str | None = None) -> tuple[str, list[str]]:
    """(state, reasons) for one physical disk dict from the agent (os_family: windows / linux / None)."""
    reasons: list[tuple[str, str]] = []  # (severity, text)
    by = reported_by(os_family)
    health = str(disk.get("health") or "unknown").lower()
    op = str(disk.get("operational_status") or "").lower()
    predict = disk.get("predict_failure")

    if health == "unhealthy":
        reasons.append(("critical", f"{by} reports this disk as unhealthy"))
    if predict is True:
        reasons.append(("critical", "The disk predicts a failure: back it up and replace it"))
    if "predictive failure" in op or "failed media" in op or "device hardware error" in op:
        reasons.append(("critical", f"{by} reports the disk as {disk.get('operational_status')}"))
    if health == "warning":
        reasons.append(("warning", f"{by} reports a warning for this disk"))
    if op and ("degraded" in op or "threshold exceeded" in op or "abnormal latency" in op):
        reasons.append(("warning", f"{by} reports the disk as {disk.get('operational_status')}"))

    wear = _int(disk.get("wear_pct"))
    if wear is not None:
        if wear >= WEAR_CRITICAL_PCT:
            reasons.append(("critical", f"Wear {wear} %"))
        elif wear >= WEAR_WARNING_PCT:
            reasons.append(("warning", f"Wear {wear} %"))

    temp = _int(disk.get("temperature_c"))
    if temp is not None:
        if temp >= TEMP_CRITICAL_C:
            reasons.append(("critical", f"Temperature {temp} °C"))
        elif temp >= TEMP_WARNING_C:
            reasons.append(("warning", f"Temperature {temp} °C"))

    re = _int(disk.get("read_errors"))
    we = _int(disk.get("write_errors"))
    if re:
        reasons.append(("warning", f"{re} uncorrected read errors"))
    if we:
        reasons.append(("warning", f"{we} uncorrected write errors"))

    if any(s == "critical" for s, _ in reasons):
        state = "critical"
    elif any(s == "warning" for s, _ in reasons):
        state = "warning"
    elif health == "healthy":
        state = "ok"
    else:
        state = "unknown"
    return state, [text for _, text in reasons]


def _physical_disks(hardware: Any) -> list[dict[str, Any]]:
    if not isinstance(hardware, dict):
        return []
    disks = hardware.get("physical_disks")
    return [d for d in disks if isinstance(d, dict)] if isinstance(disks, list) else []


def has_disk_health(hardware: Any) -> bool:
    """True when the agent reported health for at least one disk (agent 0.2.3+)."""
    return any("health" in d for d in _physical_disks(hardware))


def disk_reports(hardware: Any, os_family: str | None = None) -> list[dict[str, Any]]:
    """Per-disk report dicts (model, size, media, health, state, reasons, some counters)."""
    out: list[dict[str, Any]] = []
    for d in _physical_disks(hardware):
        state, reasons = disk_state(d, os_family)
        out.append(
            {
                "model": d.get("model") or None,
                "serial": d.get("serial") or None,
                "size_gb": _num(d.get("size_gb")),
                "media": str(d.get("media") or "unknown"),
                "health": str(d.get("health") or "unknown"),
                "state": state,
                "temperature_c": _int(d.get("temperature_c")),
                "wear_pct": _int(d.get("wear_pct")),
                "power_on_hours": _int(d.get("power_on_hours")),
                "reasons": reasons,
            }
        )
    return out


def device_state(hardware: Any) -> str:
    """The worst disk state for a device, or "unknown" when there is no disk-health data yet."""
    if not has_disk_health(hardware):
        return "unknown"
    return _worst([r["state"] for r in disk_reports(hardware)])


def device_reasons(hardware: Any, os_family: str | None = None) -> list[str]:
    """All warning/critical reasons across a device's disks (deduplicated, order kept)."""
    seen: list[str] = []
    for r in disk_reports(hardware, os_family):
        for text in r["reasons"]:
            if text not in seen:
                seen.append(text)
    return seen
