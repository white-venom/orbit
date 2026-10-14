"""Antivirus versus PC Helper (T11): the Windows agent's orbit.antivirus item (agent/collectors/antivirus.ps1).

clean() turns the raw JSON into Device.security["orbit_av"] (providers/zabbix.py map_inventory, next to orbit.security):
  exclusion          are Orbit's folders on Windows Security's allowed list: state yes | no | blocked (Tamper
                     Protection, or a policy that makes Defender ignore exclusions made on the PC) | off (switched off
                     at install) | no_defender (Defender not running) | unknown | unsafe (an excluded folder is no
                     longer safe); reason; the safe folders Orbit allowed, the ones missing now and the unsafe ones.
  defender           Microsoft Defender Antivirus: present, mode, real-time protection, Tamper Protection.
  other_av           other antivirus programs registered in Windows Security Center (name, enabled, up to date).
  detections         Defender events 1116 / 1117 of the last 30 days for a file inside Orbit's own folders: time,
                     threat, action, path (secrets in a command line masked).
  exclusion_changes  event 5007: an exclusion of an Orbit folder added or removed.
Every value is clipped and checked here, so the stored dict always validates (schemas.OrbitAvOut): a bad value would
otherwise empty the whole security card (views.py falls back to an empty SecurityOut).

sync_alerts() (called by alerts.sync_status) raises "Antivirus acted on an Orbit file on <PC>" for a detection of the
last QUIET_DAYS days, bumps it when a newer one arrives, never reopens one a person closed for the same detection, and
closes it by itself after QUIET_DAYS days without a new one."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .timeutil import iso, parse_ts

log = logging.getLogger("orbit.orbit_av")

KEY = "orbit.antivirus"
RULE = "pc.av_orbit"
GUIDE = "docs/setup/antivirus-allow-pc-helper.md"
QUIET_DAYS = 7
# unsafe: an excluded Orbit folder is no longer safe (a normal user owns it or can write into it or a subfolder, or it
# became a link); the next install or update takes it off the list.
EXCLUSION_STATES = ("yes", "no", "blocked", "off", "no_defender", "unknown", "unsafe")
REASONS = (
    "tamper_protection",
    "policy",
    "not_admin",
    "error",
    "hidden",
    "skipped",
    "not_tried",
    "removed",
    "users_can_write",
    "owner",
    "link",
    "unreadable",
    "drive_root",
    "system_folder",
    "top_folder",
    "user_folder",
    "unknown",
)
# The agent masks secrets in command lines; this does it again before anything is stored (defence in depth).
_SECRET_ARG = re.compile(
    r"(?i)((?:^|[\s\"'])[/-]{1,2}(?:code|install-?code|password|passwd|pwd|pass|token|secret|key|psk|apikey|api-key|auth|"
    r"authorization|credential)(?:[=:]|\s+))(\"[^\"]*\"|'[^']*'|\S+)"
)
_SECRET_AUTH = re.compile(r"(?i)(\bauthorization[\"']?\s*[:=]\s*[\"']?)(?:(?:bearer|basic|token)\s+)?[^\s\"',;]+")
_SECRET_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{6,}")
# code / password / token ... with = or : (also JSON "code":"X" and a bare "code: X"), any case.
_SECRET_KV = re.compile(
    r"(?i)([\"']?\b(?:install[_-]?code|code|password|passwd|pwd|token|secret|apikey|api[_-]?key|access[_-]?token)\b[\"']?\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;&\"'}]+)"
)


def mask_secrets(text: str | None) -> str | None:
    """'/code=K7P-4QX-M2' -> '/code=***' (also passwords, tokens, keys, JSON "code":"X", Authorization: Bearer X)."""
    if not text:
        return text
    t = _SECRET_ARG.sub(r"\1***", text)
    t = _SECRET_AUTH.sub(r"\1***", t)
    t = _SECRET_BEARER.sub("Bearer ***", t)
    return _SECRET_KV.sub(r"\1***", t)


EVENT_LOG_STATES = ("ok", "missing", "denied", "error")
MAX_DETECTIONS = 20
MAX_CHANGES = 10
MAX_PATHS = 8
MAX_PRODUCTS = 6


def _text(value: Any, limit: int) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    s = str(value).replace("\x00", "").strip()
    return s[:limit] or None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _ts(value: Any) -> str | None:
    t = parse_ts(value) if isinstance(value, str) else None
    return iso(t) if t is not None else None


def _paths(value: Any) -> list[str]:
    out: list[str] = []
    for p in value if isinstance(value, list) else []:
        s = _text(p, 260)
        if s and s not in out:
            out.append(s)
    return out[:MAX_PATHS]


def clean(raw: Any) -> dict[str, Any] | None:
    """The orbit.antivirus value (parsed JSON) as stored in Device.security["orbit_av"]; None when it isn't one."""
    if not isinstance(raw, dict):
        return None
    ex = raw.get("exclusion") if isinstance(raw.get("exclusion"), dict) else {}
    state = ex.get("state") if ex.get("state") in EXCLUSION_STATES else "unknown"
    reason = ex.get("reason") if ex.get("reason") in REASONS else None
    choice = ex.get("choice") if ex.get("choice") in ("on", "off") else None
    exclusion = {
        "state": state,
        "reason": reason,
        "paths": _paths(ex.get("paths")),
        "missing": _paths(ex.get("missing")),
        "unsafe": _paths(ex.get("unsafe")),
        "choice": choice,
        "set_at": _ts(ex.get("set_at")),
    }
    d = raw.get("defender")
    defender = (
        {
            "present": bool(d.get("present")),
            "mode": _text(d.get("mode"), 40),
            "real_time": _bool(d.get("real_time")),
            "tamper_protected": _bool(d.get("tamper_protected")),
        }
        if isinstance(d, dict)
        else None
    )
    products = []
    for p in raw.get("other_av") if isinstance(raw.get("other_av"), list) else []:
        name = _text(p.get("name"), 120) if isinstance(p, dict) else None
        if name:
            products.append(
                {"name": name, "enabled": bool(p.get("enabled")), "up_to_date": p.get("up_to_date") is not False}
            )
    detections = []
    for x in raw.get("detections") if isinstance(raw.get("detections"), list) else []:
        if not isinstance(x, dict):
            continue
        event_id = x.get("event_id") if x.get("event_id") in (1116, 1117) else 1116
        detections.append(
            {
                "at": _ts(x.get("at")),
                "event_id": event_id,
                "threat": _text(x.get("threat"), 120),
                "action": _text(x.get("action"), 40),
                "path": mask_secrets(_text(x.get("path"), 260)),
            }
        )
    changes = []
    for x in raw.get("exclusion_changes") if isinstance(raw.get("exclusion_changes"), list) else []:
        if isinstance(x, dict) and x.get("change") in ("added", "removed") and _text(x.get("path"), 260):
            changes.append({"at": _ts(x.get("at")), "change": x["change"], "path": _text(x.get("path"), 260)})
    return {
        "exclusion": exclusion,
        "defender": defender,
        "other_av": products[:MAX_PRODUCTS],
        "detections": detections[:MAX_DETECTIONS],
        "exclusion_changes": changes[:MAX_CHANGES],
        "events": raw.get("events") if raw.get("events") in EVENT_LOG_STATES else None,
        "collected_at": _ts(raw.get("collected_at")),
    }


def newest_detection(av: Any) -> tuple[datetime, dict[str, Any]] | None:
    """The newest detection with a time in a stored orbit_av dict: (its time, the detection)."""
    best: tuple[datetime, dict[str, Any]] | None = None
    rows = av.get("detections") if isinstance(av, dict) else None
    for x in rows if isinstance(rows, list) else []:
        t = parse_ts(x.get("at")) if isinstance(x, dict) else None
        if t is not None and (best is None or t > best[0]):
            best = (t, x)
    return best


def _alert_text(host: str, det: dict[str, Any], count: int) -> tuple[str, str]:
    threat = det.get("threat") or "a threat"
    action = (det.get("action") or "Detected").lower()
    path = det.get("path") or "an Orbit file"
    more = f" {count} actions in the last 30 days." if count > 1 else ""
    summary = (
        f"Windows Security: {threat}, {action}, on {path}.{more} Check it is Orbit's own file, then allow PC Helper "
        f"in the antivirus (guide: {GUIDE}) and report the false detection to the antivirus maker."
    )
    return f"Antivirus acted on an Orbit file on {host}", summary


def sync_alerts(db: Session, devices: list[Any], now: datetime) -> None:
    """The "Antivirus acted on an Orbit file" alerts for these (approved Windows agent) devices. Never raises."""
    from . import alerts as al
    from .models import Alert

    try:
        with db.begin_nested():
            quiet = timedelta(days=QUIET_DAYS)
            wanted: dict[str, tuple[Any, datetime, dict[str, Any], int]] = {}
            for d in devices:
                av = (d.security or {}).get("orbit_av") if isinstance(d.security, dict) else None
                hit = newest_detection(av)
                if hit is not None and now - hit[0] <= quiet:
                    count = sum(1 for x in av.get("detections") or [] if isinstance(x, dict) and x.get("at"))
                    wanted[f"av_orbit:{d.id}"] = (d, hit[0], hit[1], count)
            open_alerts = {
                a.key: a for a in db.scalars(select(Alert).where(Alert.rule == RULE, Alert.status.in_(al.OPEN)))
            }
            for key, (d, at, det, count) in wanted.items():
                mark = iso(at)
                cur = open_alerts.get(key)
                last = cur or db.scalars(select(Alert).where(Alert.key == key).order_by(Alert.id.desc())).first()
                seen = parse_ts((last.detail or {}).get("newest_at")) if last is not None else None
                if seen is not None and seen >= at:
                    continue  # nothing newer than the alert this key already had (open, or closed by a person)
                title, summary = _alert_text(d.hostname, det, count)
                al.raise_alert(
                    db,
                    rule=RULE,
                    key=key,
                    severity="warning",
                    title=title,
                    summary=summary,
                    device_id=d.id,
                    room_id=d.room_id,
                    detail={
                        "newest_at": mark,
                        "threat": det.get("threat"),
                        "action": det.get("action"),
                        "path": det.get("path"),
                        "detections": count,
                        "exclusion": ((d.security or {}).get("orbit_av") or {}).get("exclusion", {}).get("state"),
                        "guide": GUIDE,
                    },
                    at=at,
                )
            for key in open_alerts:
                if key not in wanted:
                    al.resolve_alert(db, key=key, reason=f"No antivirus action on Orbit files for {QUIET_DAYS} days")
    except Exception:
        log.exception("antivirus alerts sync failed")
