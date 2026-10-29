"""Orbit Doctor reports (request 142, PC Helper 0.7.3): the Windows agent's orbit.doctor item
(agent/collectors/doctor.ps1, docs/orbit-doctor.md). Orbit Doctor is a SYSTEM task on the PC that checks PC Helper
every 5 minutes and repairs what broke (its files, the hosts line, its tasks, the monitoring service, remote control,
a cut-off install, the clock, WMI), with a back-off of 15 minutes, 1 hour, 4 hours and 24 hours per check.

clean() turns the raw JSON into Device.hardware["doctor"] (providers/zabbix.py map_inventory, next to the wake data):
  doctor        false = Orbit Doctor has not run yet on the PC
  version       the PC Helper version that wrote it
  last_run_at   when it last ran; last_result: ok | repaired | failed | reported | busy | ... (short words)
  checks        {check name: its last status}
  backoff       the checks waiting after a repair that did not work: check, fails (1-4+), next_at, detail
  repairs       the newest repairs (at, check, ok, detail); reported: what it only reported (a person disabled it)
  remote_stuck  remote control runs but stays disconnected after its two restarts ("Repair remote control")
Every value is clipped and checked here, so the stored dict always validates (schemas.OrbitDoctorOut).

backoff_alerts(): "Orbit Doctor could not repair something for a day" (rule health.doctor_backoff) for a check at its
24-hour step (DAY_STEP failures in a row). It closes by itself when the check works again.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from .timeutil import iso, parse_ts

KEY = "orbit.doctor"
DAY_STEP = 4  # fails in a row: 15 min, 1 h, 4 h, then the 24 h wait
MAX_CHECKS = 20
MAX_BACKOFF = 12
MAX_REPAIRS = 10
MAX_REPORTED = 5
MAX_WMI_HANGS = 5  # PC Helper 0.7.8 (O139) sends its newest 5
_WORD = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
CHECK_LABELS = {
    "data": "Orbit's data files",
    "files": "program files",
    "hosts": "the hosts line",
    "tasks": "scheduled tasks",
    "monitor": "the monitoring service",
    "remote": "remote control",
    "install": "an interrupted install",
    "clock": "the clock",
    "wmi": "WMI",
    "monitor_hung": "a frozen monitoring agent",  # PC Helper 0.7.9 (request 171)
}


def _text(value: Any, limit: int) -> str | None:
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    s = str(value).replace("\x00", "").strip()
    return s[:limit] or None


def _word(value: Any) -> str | None:
    s = _text(value, 32)
    s = s.lower() if s else None
    return s if s and _WORD.match(s) else None


def _ts(value: Any) -> str | None:
    t = parse_ts(value) if isinstance(value, str) else None
    return iso(t) if t is not None else None


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10_000 else 0


def _skew(value: Any) -> float | None:
    """A clock difference in seconds (+ = the PC is behind), within a day; None otherwise."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or abs(value) > 86_400:
        return None
    return round(float(value), 1)


def _list(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, dict):  # PowerShell's ConvertTo-Json writes a one-item array as the item alone
        return [raw]
    return [x for x in raw if isinstance(x, dict)] if isinstance(raw, list) else []


def clean(raw: Any) -> dict[str, Any] | None:
    """The orbit.doctor value (parsed JSON) as stored in Device.hardware["doctor"]; None when it isn't one."""
    if not isinstance(raw, dict) or "doctor" not in raw:
        return None
    checks: dict[str, str] = {}
    src = raw.get("checks") if isinstance(raw.get("checks"), dict) else {}
    for name, status in list(src.items())[:MAX_CHECKS]:
        n, s = _word(name), _word(status)
        if n:
            checks[n] = s or "unknown"
    backoff = []
    for b in _list(raw.get("backoff"))[:MAX_BACKOFF]:
        check = _word(b.get("check"))
        if check:
            backoff.append(
                {
                    "check": check,
                    "fails": _int(b.get("fails")),
                    "next_at": _ts(b.get("next_at")),
                    "detail": _text(b.get("detail"), 300),
                }
            )
    repairs = []
    for r in _list(raw.get("repairs"))[-MAX_REPAIRS:]:
        check = _word(r.get("check"))
        if check:
            repairs.append(
                {
                    "at": _ts(r.get("at")),
                    "check": check,
                    "ok": r.get("ok") is not False,
                    "detail": _text(r.get("detail"), 300),
                }
            )
    reported = []
    for r in _list(raw.get("reported"))[-MAX_REPORTED:]:
        check = _word(r.get("check"))
        if check:
            reported.append({"at": _ts(r.get("at")), "check": check, "detail": _text(r.get("detail"), 300)})
    # PC Helper 0.7.8 (O139): Windows (WMI) reads that did not answer in time ("root/cimv2:Win32_BIOS" in inventory).
    wmi_hangs = []
    for h in _list(raw.get("wmi_hangs"))[-MAX_WMI_HANGS:]:
        query = _text(h.get("query"), 200)
        if query:
            sec = h.get("seconds")
            wmi_hangs.append(
                {
                    "at": _ts(h.get("at")),
                    "collector": _word(h.get("collector")),
                    "query": query,
                    "seconds": round(float(sec), 1)
                    if isinstance(sec, (int, float)) and not isinstance(sec, bool) and 0 <= sec < 3600
                    else None,
                    "kind": "timeout" if _word(h.get("kind")) == "timeout" else "hung",
                }
            )
    return {
        "doctor": raw.get("doctor") is True,
        "version": _text(raw.get("version"), 32),
        "last_run_at": _ts(raw.get("last_run_at")),
        "last_result": _word(raw.get("last_result")),
        "checks": checks,
        "backoff": backoff,
        "repairs": list(reversed(repairs)),  # newest first
        "reported": list(reversed(reported)),
        "remote_stuck": raw.get("remote_stuck") is True,
        "wmi_hangs": list(reversed(wmi_hangs)),  # newest first
        "wmi_hangs_24h": _int(raw.get("wmi_hangs_24h")),
        # PC Helper 0.7.9 (request 171): frozen-monitor restarts and the PC clock against the Orbit server.
        "monitor_hung_24h": _int(raw.get("monitor_hung_24h")),
        "monitor_hung_last_at": _ts(raw.get("monitor_hung_last_at")),
        "clock_skew_seconds": _skew(raw.get("clock_skew_seconds")),
        "clock_fixed_at": _ts(raw.get("clock_fixed_at")),
        "checked_at": _ts(raw.get("checked_at")),
        "error": _text(raw.get("error"), 200),
    }


def of(device: Any) -> dict[str, Any] | None:
    hw = device.hardware if isinstance(getattr(device, "hardware", None), dict) else {}
    doc = hw.get("doctor")
    return doc if isinstance(doc, dict) else None


def label(check: str) -> str:
    return CHECK_LABELS.get(check, check)


def backoff_alerts(devices: list[Any], now: datetime) -> dict[str, dict[str, Any]]:
    """The health.doctor_backoff alerts wanted now: one per PC with a check at its 24-hour step."""
    want: dict[str, dict[str, Any]] = {}
    for d in devices:
        doc = of(d)
        if not doc:
            continue
        stuck = [b for b in doc.get("backoff") or [] if isinstance(b, dict) and _int(b.get("fails")) >= DAY_STEP]
        if not stuck:
            continue
        names = ", ".join(label(str(b.get("check"))) for b in stuck)
        first = stuck[0]
        why = f" Last error: {first.get('detail')}." if first.get("detail") else ""
        want[f"doctor_backoff:{d.id}"] = dict(
            severity="warning",
            title=f"Orbit Doctor could not repair {names} on {d.hostname}"[:255],
            summary=(
                f"Orbit Doctor on the PC tried to repair {names} {DAY_STEP} times and now waits a day before the next "
                f"try.{why} Use Repair PC Helper on its page, or look at C:\\ProgramData\\Orbit\\doctor\\doctor.log "
                "on the PC."
            )[:1000],
            detail={"checks": [b.get("check") for b in stuck], "last_run_at": doc.get("last_run_at")},
            device_id=d.id,
            room_id=d.room_id,
            at=now,
        )
    return want
