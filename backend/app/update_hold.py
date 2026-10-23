"""Hold PC Helper updates on one PC (0.6.18, after WIN-LPVG9A2P1IB, 23 Oct 2026).

A held PC gets no automatic rollout, no "Install / update PC Helper" (Repair PC Helper, also the autofix's), and
"Update to latest" on its page warns and asks to confirm. A hold ends
- on a date ("until"), or
- when the PC restarts ("until its next restart": the boot time in its inventory, os.last_boot_at, changes), or
- when someone clears it.
The restart script's zombie side-step (routers/restart_services.py) sets "until its next restart" by itself: the fresh
monitor runs under another service name, and a PC Helper update would fight it.
Stored in the AppSetting HOLD_SETTING: {device id: {reason, until, boot, set_at, set_by}} (no migration).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from .models import AppSetting, Device
from .timeutil import as_utc, iso, parse_ts

HOLD_SETTING = "agent.update_hold"
BOOT_SLACK = 120.0  # seconds: a boot time that moves less than this is the same boot (inventory rounding)
SIDESTEP_WORDS = "started a fresh monitor under 'Zabbix Agent 2'"  # the restart script says this after the side-step
SIDESTEP_REASON = "Orbit Monitor was stuck and side-stepped"


def _all(db: Session) -> dict[str, dict[str, Any]]:
    row = db.get(AppSetting, HOLD_SETTING)
    value = row.value if row is not None else None
    if not isinstance(value, dict):
        return {}
    return {str(k): dict(v) for k, v in value.items() if isinstance(v, dict)}


def boot_of(d: Device) -> str | None:
    """The boot time the PC last reported (inventory), as text; None when unknown."""
    value = (d.os or {}).get("last_boot_at") if isinstance(d.os, dict) else None
    return str(value) if value else None


def _same_boot(a: str | None, b: str | None) -> bool:
    if a == b:
        return True
    ta, tb = parse_ts(a or ""), parse_ts(b or "")
    if ta is None or tb is None:
        return False
    return abs((as_utc(ta) - as_utc(tb)).total_seconds()) < BOOT_SLACK


def _live(entry: dict[str, Any], d: Device, now: datetime) -> bool:
    """Whether a stored hold still holds for this device now."""
    until = parse_ts(str(entry.get("until") or ""))
    if until is not None:
        return as_utc(until) > now
    if not entry.get("restart"):
        return True
    stored = entry.get("boot") or None
    current = boot_of(d)
    if stored is None:
        # No boot time was known when it was set: it ends when a boot time later than that moment shows up.
        set_at = parse_ts(str(entry.get("set_at") or ""))
        seen = parse_ts(current or "")
        return not (set_at is not None and seen is not None and as_utc(seen) > as_utc(set_at))
    return _same_boot(stored, current)


def get(db: Session, d: Device, now: datetime) -> dict[str, Any] | None:
    """The live hold for this device (reason, until, restart, set_by, set_at), or None."""
    entry = _all(db).get(str(d.id))
    return entry if entry is not None and _live(entry, d, now) else None


def hold_text(db: Session, d: Device, now: datetime) -> str | None:
    """ "held: <reason>" for lists and refusals, or None."""
    entry = get(db, d, now)
    if entry is None:
        return None
    reason = str(entry.get("reason") or "held by an admin")
    if entry.get("restart"):
        return f"held: {reason} (until the PC restarts)"
    until = parse_ts(str(entry.get("until") or ""))
    return f"held: {reason} (until {as_utc(until):%d %b %Y})" if until is not None else f"held: {reason}"


def set_hold(
    db: Session,
    d: Device,
    reason: str,
    by: str,
    now: datetime,
    until: datetime | None = None,
    until_restart: bool = False,
) -> dict[str, Any]:
    """Start (or replace) the hold on one device. Not committed. Either `until` or `until_restart`."""
    data = _all(db)
    entry: dict[str, Any] = {
        "reason": reason.strip()[:120] or "held by an admin",
        "until": iso(until) if until is not None and not until_restart else None,
        "restart": bool(until_restart),
        "boot": boot_of(d) if until_restart else None,
        "set_at": iso(now),
        "set_by": by[:64],
    }
    data[str(d.id)] = entry
    _write(db, data, d, now)
    return entry


def clear_hold(db: Session, d: Device, now: datetime) -> bool:
    data = _all(db)
    had = data.pop(str(d.id), None) is not None
    if had:
        _write(db, data, d, now)
    return had


def _write(db: Session, data: dict[str, dict[str, Any]], d: Device, now: datetime) -> None:
    keep: dict[str, dict[str, Any]] = {}  # entries of PCs that are gone or whose hold ended are dropped
    for k, v in data.items():
        dev = d if k == str(d.id) else db.get(Device, int(k)) if k.isdigit() else None
        if dev is not None and (k == str(d.id) or _live(v, dev, now)):
            keep[k] = v
    row = db.get(AppSetting, HOLD_SETTING)
    if row is None:
        row = AppSetting(key=HOLD_SETTING)
        db.add(row)
    row.value = keep
    row.updated_by = "update_hold"
    row.updated_at = now


def note_sidestep(db: Session, d: Device, said: str, by: str, now: datetime) -> bool:
    """After a restart script run: when the PC says it side-stepped a stuck monitor, hold its updates until its next
    restart. Not committed. Returns whether a hold was set."""
    if SIDESTEP_WORDS not in (said or ""):
        return False
    set_hold(db, d, SIDESTEP_REASON, by, now, until_restart=True)
    return True


def holds(db: Session, now: datetime) -> Any:
    """device -> "held: <reason>" or None, the data read once (for lists)."""
    data = _all(db)

    def of(d: Device) -> str | None:
        entry = data.get(str(d.id))
        if entry is None or not _live(entry, d, now):
            return None
        return hold_text(db, d, now)

    return of
