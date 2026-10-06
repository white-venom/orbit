"""Hardware change detector (requirement 22: alert when RAM or a disk is removed).

`record_changes(db, device, old, new)` is called by the Zabbix sync right before Device.hardware is overwritten with the
new orbit.inventory. It compares the two and writes `hw_changed` device events (the device Events tab, and alerts.py
turns them into "hardware.change" alerts). Nothing is stored apart from those events.

Rules:
- The first inventory of a device (no previous hardware) is never a change.
- A section that is missing or empty in the new inventory (older agent, a failed WMI query) is not "removed": it is
  skipped. A section missing in the old one is skipped too (nothing to compare with).
- Physical disks are matched by serial number, else by model + size; USB and removable disks are ignored (USB has its
  own events). Total RAM is compared in whole GB (the agent reports the total, not the single modules).
- CPU model, mainboard (BIOS serial, maker + model): a change is a warning. Monitors: info only.
- A change is written only when the next inventory shows it again (one odd reading, e.g. a WMI fallback, is not
  enough). The first sighting is kept as a small private marker `_hw_pending` inside the new hardware dict (it
  holds the confirmed baseline); a reading back to normal drops it.
- Each change gets a stable key (what changed + the IST day), so a value seen again never makes a second row.

Event detail: {"severity": "critical|warning|info", "what": "ram|disk|cpu|board|monitor", "removed": [...],
"added": [...], "ram_before_gb": n, "ram_after_gb": n}.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Device, DeviceEvent
from .timeutil import utcnow

KIND = "hw_changed"
PENDING = "_hw_pending"
_IST_OFFSET_SECONDS = 5 * 3600 + 1800


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _hw(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _size(gb: Any) -> str:
    try:
        n = float(gb)
    except (TypeError, ValueError):
        return ""
    return f"{n:.0f} GB" if n >= 1 else ""


def _is_removable(d: dict[str, Any]) -> bool:
    text = f"{d.get('model') or ''} {d.get('media') or ''}".lower()
    return "usb" in text or "removable" in text


def _disk_label(d: dict[str, Any]) -> str:
    model = _text(d.get("model")) or "Disk"
    size = _size(d.get("size_gb"))
    label = f"{model} {size}".strip() if size and size not in model else model
    serial = _text(d.get("serial"))
    return f"{label} (S/N {serial})" if serial else label


def _disk_id(d: dict[str, Any]) -> str:
    serial = _text(d.get("serial")).lower()
    if serial:
        return f"s:{serial}"
    return f"m:{_text(d.get('model')).lower()}|{round(float(d.get('size_gb') or 0))}"


def _disks(hw: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Fixed physical disks, or None when the section is missing or empty."""
    raw = hw.get("physical_disks")
    if not isinstance(raw, list) or not raw:
        return None
    out = [d for d in raw if isinstance(d, dict) and not _is_removable(d)]
    return out or None


def _day(at: datetime) -> str:
    from datetime import timedelta

    return (at + timedelta(seconds=_IST_OFFSET_SECONDS)).strftime("%Y%m%d")


def detect(old: Any, new: Any) -> list[dict[str, Any]]:
    """The changes between two Device.hardware values: [{what, severity, title, removed, added, ident, ...}]."""
    o, n = _hw(old), _hw(new)
    if not o or not n:
        return []
    changes: list[dict[str, Any]] = []

    # RAM (total, whole GB)
    ram_o, ram_n = float(o.get("ram_gb") or 0), float(n.get("ram_gb") or 0)
    if ram_o > 0 and ram_n > 0 and round(ram_o) != round(ram_n):
        before, after = round(ram_o), round(ram_n)
        down = after < before
        changes.append(
            {
                "what": "ram",
                "severity": "critical" if down else "info",
                "title": f"RAM {'removed' if down else 'added'}: {before} GB → {after} GB",
                "removed": [f"{before - after} GB"] if down else [],
                "added": [] if down else [f"{after - before} GB"],
                "ident": f"ram:{before}>{after}",
                "ram_before_gb": before,
                "ram_after_gb": after,
            }
        )

    # Physical disks
    do, dn = _disks(o), _disks(n)
    if do is not None and dn is not None:
        co, cn = Counter(_disk_id(d) for d in do), Counter(_disk_id(d) for d in dn)
        by_o, by_n = {_disk_id(d): d for d in do}, {_disk_id(d): d for d in dn}
        for ident in sorted((co - cn).keys()):
            d = by_o[ident]
            changes.append(
                {
                    "what": "disk",
                    "severity": "critical",
                    "title": f"Disk removed: {_disk_label(d)}",
                    "removed": [_disk_label(d)],
                    "added": [],
                    "ident": f"disk-:{ident}",
                }
            )
        for ident in sorted((cn - co).keys()):
            d = by_n[ident]
            changes.append(
                {
                    "what": "disk",
                    "severity": "warning",
                    "title": f"Disk added: {_disk_label(d)}",
                    "removed": [],
                    "added": [_disk_label(d)],
                    "ident": f"disk+:{ident}",
                }
            )

    # CPU
    cpu_o, cpu_n = _text(o.get("cpu")), _text(n.get("cpu"))
    if cpu_o and cpu_n and cpu_o.lower() != cpu_n.lower():
        changes.append(
            {
                "what": "cpu",
                "severity": "warning",
                "title": f"CPU changed: {cpu_o} → {cpu_n}",
                "removed": [cpu_o],
                "added": [cpu_n],
                "ident": f"cpu:{cpu_n.lower()}",
            }
        )

    # Mainboard / BIOS serial (placeholders such as "Default string" are not identities)
    def board(h: dict[str, Any]) -> tuple[str, str]:
        serial = _text(h.get("bios_serial"))
        if serial.lower() in ("", "default string", "to be filled by o.e.m.", "none", "n/a"):
            serial = ""
        make, model = _text(h.get("manufacturer")), _text(h.get("model"))
        return serial, (f"{make} {model}" if make and model else "")  # a partial inventory has no name

    (ser_o, name_o), (ser_n, name_n) = board(o), board(n)
    if (ser_o and ser_n and ser_o.lower() != ser_n.lower()) or (name_o and name_n and name_o.lower() != name_n.lower()):
        was, now = (name_o, name_n) if name_o.lower() != name_n.lower() else (ser_o, ser_n)
        changes.append(
            {
                "what": "board",
                "severity": "warning",
                "title": f"Mainboard changed: {was} → {now}",
                "removed": [f"{name_o} {ser_o}".strip()],
                "added": [f"{name_n} {ser_n}".strip()],
                "ident": f"board:{ser_n.lower()}|{name_n.lower()}",
            }
        )

    # Monitors (info only)
    mo, mn = o.get("monitors"), n.get("monitors")
    if isinstance(mo, list) and isinstance(mn, list) and mo and mn:

        def mid(m: dict[str, Any]) -> str:
            return _text(m.get("serial")).lower() or _text(f"{m.get('manufacturer')} {m.get('model')}").lower()

        def mlabel(m: dict[str, Any]) -> str:
            return _text(f"{m.get('manufacturer') or ''} {m.get('model') or ''}") or "Monitor"

        mo_d = {mid(m): m for m in mo if isinstance(m, dict) and mid(m)}
        mn_d = {mid(m): m for m in mn if isinstance(m, dict) and mid(m)}
        for ident in sorted(set(mo_d) - set(mn_d)):
            changes.append(
                {
                    "what": "monitor",
                    "severity": "info",
                    "title": f"Monitor removed: {mlabel(mo_d[ident])}",
                    "removed": [mlabel(mo_d[ident])],
                    "added": [],
                    "ident": f"mon-:{ident}",
                }
            )
        for ident in sorted(set(mn_d) - set(mo_d)):
            changes.append(
                {
                    "what": "monitor",
                    "severity": "info",
                    "title": f"Monitor added: {mlabel(mn_d[ident])}",
                    "removed": [],
                    "added": [mlabel(mn_d[ident])],
                    "ident": f"mon+:{ident}",
                }
            )
    return changes


def record_changes(db: Session, device: Device, old: Any, new: Any, now: datetime | None = None) -> int:
    """Write one hw_changed DeviceEvent per change seen on 2 inventories in a row (once per change and day).

    Sets or clears the `_hw_pending` marker on `new` (the caller stores `new` as Device.hardware). Returns how many
    events were written.
    """
    now = now or utcnow()
    if device.id is None:
        return 0
    pend = _hw(old).get(PENDING)
    pend = pend if isinstance(pend, dict) else {}
    base = pend.get("baseline")
    baseline = base if isinstance(base, dict) else old
    changes = detect(baseline, new)
    prev, done = set(pend.get("idents") or []), set(pend.get("done") or [])
    confirmed = [c for c in changes if c["ident"] in prev and c["ident"] not in done]
    if isinstance(new, dict):
        new.pop(PENDING, None)
        settled = done | {c["ident"] for c in confirmed}
        if any(c["ident"] not in settled for c in changes) and isinstance(baseline, dict):
            new[PENDING] = {
                "idents": [c["ident"] for c in changes],
                "done": sorted(settled & {c["ident"] for c in changes}),
                "baseline": {k: v for k, v in baseline.items() if k != PENDING},
            }
    written = 0
    for c in confirmed:
        key = "hw:" + hashlib.sha1(f"{c['ident']}:{_day(now)}".encode()).hexdigest()[:20]
        if db.scalar(select(DeviceEvent.id).where(DeviceEvent.device_id == device.id, DeviceEvent.key == key)):
            continue
        detail: dict[str, Any] = {
            "severity": c["severity"],
            "what": c["what"],
            "removed": c["removed"],
            "added": c["added"],
        }
        if "ram_before_gb" in c:
            detail["ram_before_gb"] = c["ram_before_gb"]
            detail["ram_after_gb"] = c["ram_after_gb"]
        db.add(
            DeviceEvent(
                device_id=device.id,
                at=now,
                kind=KIND,
                title=c["title"][:255],
                detail=detail,
                key=key,
                created_at=now,
            )
        )
        written += 1
    if written:
        db.flush()
    return written
