"""In-dashboard alerts (table alerts). Anything that needs a person's eye is raised here with raise_alert() and
cleared with resolve_alert(); the Alerts tab lists them. Repeats of the same `key` while an alert is open or
acknowledged only bump its count. Rule on/off and severity overrides live in the app setting "alert_rules".
alerts_sync() (end of this file) turns existing data (device events, status) into alerts; other modules (placement,
USB) call raise_alert() themselves."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Alert, AppSetting
from .timeutil import utcnow

log = logging.getLogger("orbit.alerts")

SEVERITIES = ("info", "warning", "critical")  # low to high
_RANK = {s: i for i, s in enumerate(SEVERITIES)}


@dataclass(frozen=True)
class Rule:
    id: str
    label: str
    severity: str  # default severity
    group: str
    enabled: bool = True


RULES: list[Rule] = [
    Rule("usb.storage", "USB storage or phone plugged in", "warning", "USB"),
    Rule("usb.peripheral", "Other USB device plugged in", "info", "USB"),
    Rule("usb.offline_plug", "USB plugged in while Orbit was not watching", "warning", "USB"),
    Rule("usb.blocked", "USB device blocked by a restriction", "warning", "USB"),
    Rule("usb.request", "USB access requested", "warning", "USB"),
    Rule("device.pending", "New PC waiting in Pending", "info", "PC"),
    Rule("device.pending_flood", "Many new PCs from outside the office (more refused)", "warning", "PC"),
    Rule("restrictions.agent_silent", "Agent silent after a restriction change", "critical", "USB"),
    Rule("pc.bsod", "PC crashed (blue screen)", "warning", "PC"),
    Rule("pc.admin_added", "Local administrator added", "critical", "PC"),
    Rule("pc.offline", "Trading PC offline in market hours", "warning", "PC"),
    Rule("pc.antivirus_off", "Antivirus is off", "warning", "PC"),
    Rule("pc.av_orbit", "Antivirus acted on an Orbit file", "warning", "PC"),  # T11, app/orbit_av.py
    Rule("pc.risky_software", "Risky software installed", "warning", "PC"),
    Rule("pc.disk_health", "Disk health warning", "warning", "PC"),
    Rule("hardware.change", "Hardware changed (RAM or a disk removed...)", "warning", "PC"),
    Rule("server.offline", "Server or RDP server offline", "critical", "Network"),
    Rule("line.down", "Exchange line down or losing packets", "critical", "Network"),
    Rule("firewall.down", "Firewall down", "critical", "Network"),
    Rule("room.switch_down", "Room switch down?", "warning", "Network"),
    Rule("placement.moved", "PC moved to another room", "warning", "Placement"),
    Rule("placement.possible_move", "PC may have moved", "info", "Placement"),
    Rule("placement.role_misuse", "PC used in the wrong role", "critical", "Placement"),
    # "Orbit health" (request 117): is Orbit itself working on each PC? The Overview card counts this group
    # (routers/alerts.py /alerts/health); the health.* rules are app/orbit_health.py.
    Rule("health.monitoring_missing", "Online, monitoring agent missing", "warning", "Orbit health"),
    Rule("pc.remote_link", "Online but remote control broken", "warning", "Orbit health"),
    Rule("health.updater_silent", "PC Helper updater silent for over an hour", "warning", "Orbit health"),
    Rule("health.update_failed", "PC Helper update failed, refused or rolled back", "warning", "Orbit health"),
    # Request 142: online with remote control, but its updater never checked in (PRIYANSHU-IT); Repair PC Helper fixes
    # it (also by itself, app/monitoring_autofix.py). And an Orbit Doctor check that reached its 24-hour back-off.
    Rule("health.updater_never", "PC Helper never checked in", "warning", "Orbit health"),
    Rule("health.doctor_backoff", "Orbit Doctor could not repair something for a day", "warning", "Orbit health"),
    Rule("health.autofix_stuck", "Self-repair can't fix this PC", "warning", "Orbit health"),
    # Request 148: the Orbit server's CPU, RAM or disk, or a drive of the PC that runs it, is at a red level
    # (app/orbit_server.py; the Overview's "Orbit server" card).
    Rule("health.orbit_server", "Orbit server short of CPU, RAM or disk space", "critical", "Orbit health"),
    # T1b: the automatic agent update paused itself (failures, or a PC refused the package); app/agent_auto.py.
    Rule("agent.update_paused", "Automatic agent update paused itself", "warning", "Orbit health"),
    # 22 Oct 2026: a run whose pilot PCs have all been off for 6 hours (it would wait forever without a word).
    Rule("agent.update_pilot_off", "Automatic agent update waits on pilot PCs that are off", "warning", "Orbit health"),
    # T12: the PC's watchdog reports (routers/agent_watchdog.py): an Orbit service stopped, ended or disabled on a PC;
    # the PC Helper (tray) or the session helper ended again and again in one user's session.
    Rule("agent.service_stopped", "Orbit service stopped or disabled on a PC", "warning", "Orbit health"),
    Rule("agent.helper_ended", "PC Helper ended again and again", "warning", "Orbit health"),
    # Request 149: Orbit's own server errors pile up (app/server_errors.py; Admin > Server errors).
    Rule("health.server_errors", "Orbit server errors pile up", "warning", "Orbit health"),
    # Request 147 (app/agent_uninstall.py): PC Helper removed with Orbit's uninstaller (who and why), and an agent PC
    # the network still shows while its monitoring, remote control and updater are all silent (removed by hand?).
    Rule("agent.removed", "PC Helper removed from a PC", "critical", "Orbit health"),
    Rule("health.agent_missing", "PC Helper missing on a PC that is on the network", "warning", "Orbit health"),
]
HEALTH_GROUP = "Orbit health"
HEALTH_RULES = [r.id for r in RULES if r.group == HEALTH_GROUP]
RULE_BY_ID = {r.id: r for r in RULES}
SETTING_KEY = "alert_rules"  # AppSetting row: {rule id: {"enabled": bool, "severity": str}}
OPEN = ("open", "acked")


def _overrides(db: Session) -> dict[str, Any]:
    row = db.get(AppSetting, SETTING_KEY)
    value = row.value if row is not None else None
    return value if isinstance(value, dict) else {}


def rules_state(db: Session) -> list[dict[str, Any]]:
    """Every rule with its effective on/off and severity (defaults plus the stored overrides)."""
    ov = _overrides(db)
    out = []
    for r in RULES:
        o = ov.get(r.id) if isinstance(ov.get(r.id), dict) else {}
        sev = o.get("severity")
        out.append(
            {
                "id": r.id,
                "label": r.label,
                "group": r.group,
                "default_severity": r.severity,
                "severity": sev if sev in _RANK else r.severity,
                "enabled": bool(o["enabled"]) if "enabled" in o else r.enabled,
            }
        )
    return out


def save_rules(db: Session, changes: dict[str, dict[str, Any]], username: str) -> None:
    """Store on/off and severity changes ({rule id: {"enabled"?, "severity"?}}); unknown rules raise KeyError."""
    ov = dict(_overrides(db))
    for rid, ch in changes.items():
        if rid not in RULE_BY_ID:
            raise KeyError(rid)
        cur = dict(ov.get(rid) or {})
        if "enabled" in ch:
            cur["enabled"] = bool(ch["enabled"])
        if ch.get("severity") in _RANK:
            cur["severity"] = ch["severity"]
        ov[rid] = cur
    row = db.get(AppSetting, SETTING_KEY)
    if row is None:
        row = AppSetting(key=SETTING_KEY)
        db.add(row)
    row.value = ov
    row.updated_by = username
    row.updated_at = utcnow()
    db.flush()


def _rule_settings(db: Session, rule: str) -> tuple[bool, str]:
    r = RULE_BY_ID.get(rule)
    o = _overrides(db).get(rule)
    o = o if isinstance(o, dict) else {}
    enabled = bool(o["enabled"]) if "enabled" in o else (r.enabled if r else True)
    sev = o.get("severity")
    return enabled, sev if sev in _RANK else (r.severity if r else "warning")


def _notify_hook(alert: Alert) -> None:
    """Placeholder for Phase 5: send a NEW alert to Telegram / WhatsApp / email through n8n."""


def raise_alert(
    db: Session,
    *,
    rule: str,
    key: str,
    severity: str,
    title: str,
    summary: str | None = None,
    device_id: int | None = None,
    room_id: int | None = None,
    branch_id: int | None = None,
    line_id: int | None = None,
    firewall_id: int | None = None,
    detail: dict | None = None,
    at: datetime | None = None,
) -> Alert | None:
    """Open an alert, or bump the open/acked one with the same key. None when the rule is switched off."""
    enabled, _ = _rule_settings(db, rule)
    if not enabled:
        return None
    chosen = _overrides(db).get(rule)
    chosen = chosen.get("severity") if isinstance(chosen, dict) else None
    if chosen in _RANK:  # the severity picked in the Rules dialog wins over the caller's
        severity = chosen
    elif severity not in _RANK:
        severity = "warning"
    now = at or utcnow()
    existing = db.scalars(
        select(Alert).where(Alert.key == key, Alert.status.in_(OPEN)).order_by(Alert.id.desc())
    ).first()
    if existing is not None:
        existing.last_at = now
        existing.count = (existing.count or 1) + 1
        existing.title = title[:255]
        existing.summary = summary
        if detail is not None:
            existing.detail = detail
        if _RANK[severity] > _RANK.get(existing.severity, 0):
            existing.severity = severity
        db.flush()
        return existing
    alert = Alert(
        rule=rule,
        severity=severity,
        status="open",
        key=key[:160],
        title=title[:255],
        summary=summary,
        device_id=device_id,
        room_id=room_id,
        branch_id=branch_id,
        line_id=line_id,
        firewall_id=firewall_id,
        detail=detail or {},
        first_at=now,
        last_at=now,
        count=1,
    )
    db.add(alert)
    db.flush()
    try:
        _notify_hook(alert)
    except Exception:  # a notifier must never break the caller
        log.exception("alert notify hook failed")
    return alert


def resolve_alert(db: Session, *, key: str, reason: str | None = None, by: str | None = None) -> None:
    """Close the open/acked alert(s) with this key (e.g. the line is back up). No-op when there is none."""
    now = utcnow()
    for a in db.scalars(select(Alert).where(Alert.key == key, Alert.status.in_(OPEN))):
        a.status = "resolved"
        a.resolved_at = now
        a.resolved_by = by or "auto"
        a.resolve_reason = (reason or "Recovered")[:500]
    db.flush()


def is_muted(a: Alert, now: datetime | None = None) -> bool:
    from .timeutil import as_utc

    return a.muted_until is not None and as_utc(a.muted_until) > (now or utcnow())


def mute_until(hours: float) -> datetime:
    return utcnow() + timedelta(hours=hours)


# ---- Sources: turn existing data into alerts (alerts_sync, run by the live loop at most once a minute) ----------

WATERMARK_EVENTS = "alerts.device_event_id"  # AppSetting rows (plain ids, not in app_settings.DEFAULTS)
WATERMARK_BLOCKED = "alerts.blocked_id"
FIRST_RUN_LOOKBACK = timedelta(hours=24)  # the first run looks this far back; later runs go from the watermark
EVENT_MAX_AGE = timedelta(hours=24)  # older events (an agent's first 30-day upload) never raise an alert
EVENT_RESCAN = 500  # ids below the watermark that are looked at again (late commits)
EVENT_IDS_KEPT = 200  # processed event ids remembered per alert (detail["_ev"])
SYNC_EVERY = 60.0  # seconds
_last_sync = 0.0
# One sync at a time: the live loop's minute sync and an agent push's instant one (routers/live.py) never overlap.
_sync_lock = threading.Lock()
STORAGE_CLASSES = ("storage", "phone")


def _get_mark(db: Session, key: str) -> int | None:
    row = db.get(AppSetting, key)
    value = row.value if row is not None else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _set_mark(db: Session, key: str, value: int) -> None:
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value = value
    row.updated_by = "alerts"
    row.updated_at = utcnow()


def _usb_name(detail: dict[str, Any], title: str) -> str:
    name = str(detail.get("name") or "").strip()
    if not name:  # 0.2.4 rows: vendor + model
        name = " ".join(str(detail.get(k) or "").strip() for k in ("vendor", "model")).strip()
    return name or title or "USB device"


def _ist_date(at: datetime) -> str:
    from .market_hours import IST
    from .timeutil import as_utc

    return as_utc(at).astimezone(IST).date().isoformat()


def _event_alert(db: Session, ev: Any, d: Any) -> bool:
    """One DeviceEvent -> an alert (or nothing). `d` is its Device (may be None). The event id is remembered in the
    alert's detail["_ev"] (bounded), so scanning the same event twice never bumps a count twice. True = newly taken."""
    handled = False

    def go(**kw: Any) -> None:
        nonlocal handled
        last = db.scalars(select(Alert).where(Alert.key == kw["key"][:160]).order_by(Alert.id.desc())).first()
        seen = list((last.detail or {}).get("_ev") or []) if last is not None else []
        if ev.id in seen:
            return
        a = raise_alert(db, **kw)
        if a is not None:
            a.detail = {**(a.detail or {}), "_ev": [*seen, ev.id][-EVENT_IDS_KEPT:]}
            handled = True

    detail = ev.detail if isinstance(ev.detail, dict) else {}
    host = d.hostname if d is not None else f"device {ev.device_id}"
    where = {"device_id": ev.device_id, "room_id": d.room_id if d is not None else None}
    kind = ev.kind
    if kind in ("usb_connected", "usb_at_boot", "usb_unseen"):
        from .usb_events import is_hub

        name = _usb_name(detail, ev.title)
        cls = str(detail.get("class") or "storage")  # an old 0.2.4 row has no class: it was a drive
        if is_hub(detail, ev.title if not detail.get("name") and not detail.get("model") else None):
            return False  # O79: a hub or composite parent is part of the PC (Events tab only)
        ident = detail.get("serial") or (
            f"{detail['vid']}:{detail['pid']}" if detail.get("vid") and detail.get("pid") else None
        )
        key = f"usb:{ev.device_id}:{ident or name}:{_ist_date(ev.at)}"
        if kind == "usb_connected":
            storage = cls in STORAGE_CLASSES
            go(
                rule="usb.storage" if storage else "usb.peripheral",
                key=key,
                severity="warning" if storage else "info",
                title=f"USB {'storage' if storage else 'device'} plugged in: {name} on {host}",
                summary=ev.title,
                detail=detail,
                at=ev.at,
                **where,
            )
        elif kind == "usb_at_boot":
            from .usb_events import power_on_words, usb_at_boot_headline

            when = _ist_date(ev.at)
            go(
                rule="usb.offline_plug",
                key=key,
                severity="warning",
                title=f"{usb_at_boot_headline(detail)}: {name} on {host}",
                summary=f"Seen {power_on_words(detail)[1]} on {when}.",
                detail=detail,
                at=ev.at,
                **where,
            )
        else:
            go(
                rule="usb.offline_plug",
                key=key,
                severity="warning",
                title=f"A USB device was plugged in and removed on {host} while Orbit wasn't watching",
                summary=ev.title,
                detail=detail,
                at=ev.at,
                **where,
            )
    elif kind == "bsod":
        go(
            rule="pc.bsod",
            key=f"bsod:{ev.device_id}:{ev.key}",
            severity="warning",
            title=f"{host} crashed (blue screen)",
            summary=ev.title,
            detail=detail,
            at=ev.at,
            **where,
        )
    elif kind == "admin_added":
        name = str(detail.get("name") or "").strip()
        go(
            rule="pc.admin_added",
            key=f"admin_added:{ev.device_id}:{name or ev.key}",
            severity="critical",
            title=f"New local administrator on {host}" + (f": {name}" if name else ""),
            summary=ev.title,
            detail=detail,
            at=ev.at,
            **where,
        )
    elif kind == "hw_changed":
        what = str(detail.get("what") or "")
        if what != "monitor":  # monitors are info on the Events tab only
            sev = str(detail.get("severity") or "warning")
            go(
                rule="hardware.change",
                key=f"hw_changed:{ev.device_id}:{ev.key}",
                severity=sev if sev in ("warning", "critical") else "warning",
                title=f"Hardware changed on {host}: {ev.title}",
                summary=ev.title,
                detail=detail,
                at=ev.at,
                **where,
            )
    # usb_removed, admin_removed, app_crash, app_hang: no alert
    return handled


def sync_device_events(db: Session, now: datetime) -> int:
    """New device events -> alerts. Re-scans the last EVENT_RESCAN ids below the watermark, because on PostgreSQL a
    row can commit late with a lower id; alerts remember the event ids they took, so nothing counts twice. Events
    older than EVENT_MAX_AGE (a new agent's old history) stay on the device timeline only."""
    from .models import Device, DeviceEvent
    from .timeutil import as_utc

    mark = _get_mark(db, WATERMARK_EVENTS)
    q = select(DeviceEvent).order_by(DeviceEvent.id)
    if mark is not None:
        q = q.where(DeviceEvent.id > mark - EVENT_RESCAN)
    else:
        q = q.where(DeviceEvent.at > now - FIRST_RUN_LOOKBACK)
    rows = list(db.scalars(q.limit(500 + EVENT_RESCAN)))
    fresh = 0
    for ev in rows:
        new_id = mark is None or ev.id > mark
        handled = False
        if as_utc(ev.at) >= now - EVENT_MAX_AGE:
            try:
                with db.begin_nested():
                    handled = _event_alert(db, ev, db.get(Device, ev.device_id))
            except Exception:  # one bad row must not stop the rest
                log.exception("alert from device event %s failed", ev.id)
        fresh += 1 if (new_id or handled) else 0
    if rows:
        _set_mark(db, WATERMARK_EVENTS, max(rows[-1].id, mark or 0))
    elif mark is None:
        _set_mark(db, WATERMARK_EVENTS, db.scalar(select(func.max(DeviceEvent.id))) or 0)
    return fresh


def sync_blocked(db: Session, now: datetime) -> int:
    """Phase 3: USB drives the agent blocked (restriction_blocked rows that were really blocked, not `would`)."""
    from .models import Device, RestrictionBlocked
    from .timeutil import as_utc

    mark = _get_mark(db, WATERMARK_BLOCKED)
    q = select(RestrictionBlocked).where(RestrictionBlocked.would.is_(False)).order_by(RestrictionBlocked.id)
    if mark is not None:
        q = q.where(RestrictionBlocked.id > mark)
    else:
        q = q.where(RestrictionBlocked.at > now - FIRST_RUN_LOOKBACK)
    rows = list(db.scalars(q.limit(500)))
    for b in rows:
        if as_utc(b.at) < now - EVENT_MAX_AGE:
            continue
        d = db.get(Device, b.device_id)
        host = d.hostname if d is not None else f"device {b.device_id}"
        raise_alert(
            db,
            rule="usb.blocked",
            key=f"usb_blocked:{b.device_id}:{b.setting}:{b.what}:{_ist_date(b.at)}",
            severity="warning",
            title=f"Blocked on {host}: {b.what}",
            summary=f"The {b.setting.replace('_', ' ')} restriction blocked it.",
            device_id=b.device_id,
            room_id=d.room_id if d is not None else None,
            detail={"setting": b.setting, "what": b.what},
            at=b.at,
        )
    if rows:
        _set_mark(db, WATERMARK_BLOCKED, rows[-1].id)
    elif mark is None:
        _set_mark(db, WATERMARK_BLOCKED, db.scalar(select(func.max(RestrictionBlocked.id))) or 0)
    return len(rows)


def _reconcile(db: Session, rule: str, wanted: dict[str, dict[str, Any]], reason: str = "Recovered") -> None:
    """Status alerts: open one for each wanted key that has none (no count bump on every pass) and resolve the open
    ones of this rule that are no longer wanted. `wanted` = {key: raise_alert keyword arguments}."""
    open_keys = {
        k: s
        for k, s in db.execute(select(Alert.key, Alert.status).where(Alert.rule == rule, Alert.status.in_(OPEN))).all()
    }
    for key, kw in wanted.items():
        if key not in open_keys:
            raise_alert(db, rule=rule, key=key, **kw)
    for key in open_keys:
        if key not in wanted:
            resolve_alert(db, key=key, reason=reason)


def sync_status(db: Session, now: datetime, provider: Any = None) -> None:
    """Alerts that follow the current state and close themselves when it recovers."""
    from . import disk_health as dh
    from . import exchange_lines as exl
    from . import market_hours as mh
    from . import risk
    from .linux import is_linux
    from .models import Device, Firewall, Line
    from .rdp_clients import is_rdp_only

    devices = list(db.scalars(select(Device).where(Device.state == "approved")))
    agent = [
        d
        for d in devices
        if d.type in risk.AGENT_TYPES and d.discovered_by not in ("rdp", "scan", "manual") and not is_rdp_only(d)
    ]
    market_open = mh.is_open(mh.default_for("NSE"), now)

    off_server: dict[str, dict[str, Any]] = {}
    off_pc: dict[str, dict[str, Any]] = {}
    for d in devices:
        if d.last_online_state != "offline" or is_rdp_only(d):
            continue
        base = {"device_id": d.id, "room_id": d.room_id, "detail": {"type": d.type}}
        if d.type in risk.SERVER_TYPES:
            off_server[f"offline:{d.id}"] = dict(
                severity="critical", title=f"{d.hostname} is offline", summary="No data from this server.", **base
            )
        elif d.type in ("pc", "shared_pc", "rdp_client") and (d.trading_pc or d.power_protect) and market_open:
            off_pc[f"offline:{d.id}"] = dict(
                severity="warning",
                title=f"{d.hostname} is offline in market hours",
                summary="A trading or protected PC has stopped sending data.",
                **base,
            )
    _reconcile(db, "server.offline", off_server)
    _reconcile(db, "pc.offline", off_pc)

    # Lines: down always; an exchange line also when degraded (loss or latency) inside its market hours.
    line_want: dict[str, dict[str, Any]] = {}
    for ln in db.scalars(select(Line)):
        st = ln.last_state
        bad = st == "down"
        if st == "degraded" and exl.is_exchange(ln):
            bad = mh.is_open(mh.effective(ln.segments or ln.exchange, ln.market_hours), now)
        if bad:
            line_want[f"line:{ln.id}"] = dict(
                severity="critical",
                title=f"{ln.name} is {'down' if st == 'down' else 'losing packets or slow'}",
                summary=f"{ln.isp or 'Line'}" + (f", {ln.member}" if ln.member else ""),
                line_id=ln.id,
                branch_id=ln.branch_id,
                detail={"state": st, "kind": ln.kind},
            )
    _reconcile(db, "line.down", line_want)

    fw_want: dict[str, dict[str, Any]] = {}
    if provider is not None:
        try:
            fws = list(db.scalars(select(Firewall)))
            live = provider.firewall_live(fws, list(db.scalars(select(Line)))) if fws else {}
            for fw in fws:
                lv = live.get(fw.id)
                if lv is not None and lv.online == "offline":
                    fw_want[f"firewall:{fw.id}"] = dict(
                        severity="critical",
                        title=f"Firewall {fw.name} is down",
                        summary=f"{fw.brand} {fw.mgmt_ip}",
                        firewall_id=fw.id,
                        branch_id=fw.branch_id,
                        detail={"mgmt_ip": fw.mgmt_ip},
                    )
            _reconcile(db, "firewall.down", fw_want)
        except Exception:  # keep the old alerts when the provider is unreachable
            log.warning("firewall alert check skipped", exc_info=True)

    # Room switch: three or more PCs in a room, every one of them offline.
    by_room: dict[int, list[str | None]] = {}
    for d in devices:
        if d.room_id and d.type in ("pc", "shared_pc", "rdp_client") and not is_rdp_only(d):
            by_room.setdefault(d.room_id, []).append(d.last_online_state)
    switch_want: dict[str, dict[str, Any]] = {}
    for room_id, states in by_room.items():
        if len(states) >= 3 and all(s == "offline" for s in states):
            switch_want[f"room_switch:{room_id}"] = dict(
                severity="warning",
                title=f"All {len(states)} PCs in one room are offline. Room switch down?",
                room_id=room_id,
                detail={"pcs": len(states)},
            )
    _reconcile(db, "room.switch_down", switch_want)

    disk_want: dict[str, dict[str, Any]] = {}
    av_want: dict[str, dict[str, Any]] = {}
    sw_want: dict[str, dict[str, Any]] = {}
    for d in agent:
        linux = is_linux(d)
        if dh.has_disk_health(d.hardware) and dh.device_state(d.hardware) in ("warning", "critical"):
            reasons = dh.device_reasons(d.hardware)
            disk_want[f"disk:{d.id}"] = dict(
                severity="warning",
                title=f"Disk health warning on {d.hostname}",
                summary="; ".join(reasons[:3]) or None,
                device_id=d.id,
                room_id=d.room_id,
                detail={"reasons": reasons[:6]},
            )
        if not linux and risk.antivirus_state(d.security) == "off":
            av_want[f"antivirus:{d.id}"] = dict(
                severity="warning",
                title=f"Antivirus is off on {d.hostname}",
                device_id=d.id,
                room_id=d.room_id,
            )
        for s in risk.risky_software(d.software):
            sw_want[f"software:{d.id}:{s['rule']}"] = dict(
                severity="warning",
                title=f"{s['rule']} installed on {d.hostname}",
                summary=s["reason"],
                device_id=d.id,
                room_id=d.room_id,
                detail={"program": s["name"], "version": s["version"], "category": s["category"]},
            )
    _reconcile(db, "pc.disk_health", disk_want)
    _reconcile(db, "pc.antivirus_off", av_want)
    _reconcile(db, "pc.risky_software", sw_want, reason="Removed")
    # T11: antivirus acted on an Orbit file (orbit.antivirus detections); closes itself after 7 quiet days.
    from . import orbit_av

    orbit_av.sync_alerts(db, [d for d in agent if not is_linux(d)], now)
    _remote_link_alerts(db, agent, now)
    # Request 117: monitoring agent missing, PC Helper updater silent, update failed / refused / stuck.
    from . import orbit_health

    orbit_health.sync_alerts(db, agent, now, provider)

    # Phase 3: an agent that went silent after a restriction change (RestrictionDeviceStatus.silent_at).
    from .models import RestrictionDeviceStatus

    silent_want: dict[str, dict[str, Any]] = {}
    by_id = {d.id: d for d in devices}
    for st in db.scalars(select(RestrictionDeviceStatus).where(RestrictionDeviceStatus.silent_at.is_not(None))):
        d = by_id.get(st.device_id)
        if d is None:
            continue
        silent_want[f"agent_silent:{st.device_id}"] = dict(
            severity="critical",
            title=f"{d.hostname}: agent went silent after a restriction change",
            summary="The PC stopped reporting after a drift or a block. Check it.",
            device_id=d.id,
            room_id=d.room_id,
            at=st.silent_at,
        )
    _reconcile(db, "restrictions.agent_silent", silent_want)

    # Phase 3: PC users asking IT for USB access (open until answered or expired), and new PCs waiting in Pending.
    from .models import RestrictionRequest

    req_want: dict[str, dict[str, Any]] = {}
    for rq in db.scalars(
        select(RestrictionRequest).where(RestrictionRequest.state == "pending", RestrictionRequest.expires_at > now)
    ):
        d = by_id.get(rq.device_id) or db.get(Device, rq.device_id)
        host = d.hostname if d is not None else f"device {rq.device_id}"
        req_want[f"usb_request:{rq.id}"] = dict(
            severity="warning",
            title=f"{rq.username} asked for USB access on {host}",
            summary=f"{rq.minutes} min. Reason: {rq.reason}",
            device_id=rq.device_id,
            room_id=d.room_id if d is not None else None,
            detail={"user": rq.username, "minutes": rq.minutes, "reason": rq.reason},
            at=rq.created_at,
        )
    _reconcile(db, "usb.request", req_want, reason="Answered or expired")

    pending_want: dict[str, dict[str, Any]] = {}
    for d in db.scalars(select(Device).where(Device.state == "pending")):
        pending_want[f"pending:{d.id}"] = dict(
            severity="info",
            title=f"New PC waiting in Pending: {d.hostname}",
            summary="Approve it and give it a room.",
            device_id=d.id,
            room_id=d.room_id,
        )
    _reconcile(db, "device.pending", pending_want, reason="Approved or removed")


REMOTE_SINCE = "alerts.remote_link_since"  # AppSetting row: {device id: when its link was first seen broken}
REMOTE_BROKEN_FOR = timedelta(hours=1)
# Many links broken at once is one MeshCentral problem (its port-forward, its certificate...), not N PC problems: one
# summary alert instead of one per PC when at least this share of the linked devices (and at least this many) is due.
REMOTE_FLEET_SHARE = 0.2
REMOTE_FLEET_MIN = 10
REMOTE_FLEET_KEY = "remote_link:fleet"


def _remote_link_alerts(db: Session, devices: list[Any], now: datetime) -> None:
    """The rule pc.remote_link, inside its own savepoint: one failing device row must not stop the other rules."""
    try:
        with db.begin_nested():
            _remote_link_alerts_inner(db, devices, now)
    except Exception:
        log.exception("remote-control link alerts skipped")


def _remote_link_alerts_inner(db: Session, devices: list[Any], now: datetime) -> None:
    """Remote control broken on an approved agent device for over an hour (app/remote_link.py); resolved by itself
    when it works again. When it started is kept in REMOTE_SINCE (a short blip never raises an alert). Devices
    installed without MeshCentral on purpose and Linux devices without it are not broken (no alert). When many break
    at once: one "MeshCentral link down for N PCs" alert instead of one per PC."""
    from .remote_link import link_states
    from .timeutil import as_utc, iso, parse_ts

    row = db.get(AppSetting, REMOTE_SINCE)
    old = row.value if row is not None and isinstance(row.value, dict) else {}
    since: dict[str, str] = {}
    due: dict[str, dict[str, Any]] = {}
    links = link_states(db, devices) if devices else {}  # MeshCentral's list is judged by the real clock
    linked = sum(1 for d in devices if d.mesh_node_id)
    for d in devices:
        link = links.get(d.id)
        if link is None or not link.broken:
            continue
        first = parse_ts(str(old.get(str(d.id)) or "")) or now
        since[str(d.id)] = iso(first)
        if now - as_utc(first) < REMOTE_BROKEN_FOR:
            continue
        av = {"yes": " (antivirus)", "likely": " (probably an antivirus)"}.get(link.antivirus, "")
        due[f"remote_link:{d.id}"] = dict(
            severity="warning",
            title=f"Remote control broken on {d.hostname}{av}"[:255],
            summary=" ".join(x for x in (link.reason, link.fix) if x)[:1000] or None,
            device_id=d.id,
            room_id=d.room_id,
            detail={"state": link.state, "antivirus": link.antivirus},
            at=first,
        )
    if since != old:
        if row is None:
            row = AppSetting(key=REMOTE_SINCE)
            db.add(row)
        row.value = since
        row.updated_by = "alerts"
        row.updated_at = now
    open_keys = set(db.scalars(select(Alert.key).where(Alert.rule == "pc.remote_link", Alert.status.in_(OPEN))))
    if len(due) >= max(REMOTE_FLEET_MIN, REMOTE_FLEET_SHARE * linked):
        # One summary; per-PC alerts already open stay as they are, no new ones.
        want = {k: v for k, v in due.items() if k in open_keys}
        want[REMOTE_FLEET_KEY] = dict(
            severity="critical",
            title=f"MeshCentral link down for {len(due)} PCs",
            summary="Remote control is broken on many PCs at once: check MeshCentral, its port-forward and its "
            "certificate before the single PCs.",
            detail={"devices": len(due), "linked": linked},
        )
    else:
        want = due
    # A device that left the list (retired, no longer approved) gets its own reason, not "works again".
    present = {f"remote_link:{d.id}" for d in devices}
    for key in open_keys - set(want) - present - {REMOTE_FLEET_KEY}:
        resolve_alert(db, key=key, reason="The device was retired or is no longer approved")
    _reconcile(db, "pc.remote_link", want, reason="Remote control works again")


def close_usb_hub_alerts(db: Session, now: datetime) -> int:
    """O79: close the open "USB device plugged in" alerts of hubs and composite parents (raised before the rule skipped
    them, or by an older agent without a device class). Runs at every evaluation, so none stays open. Judged by the
    device's own name in the alert detail, never by the alert title (it carries the PC's name). Returns how many were
    closed."""
    from .usb_events import HUB_CLEANUP_REASON, is_hub

    n = 0
    rules = ("usb.peripheral", "usb.offline_plug")
    for a in db.scalars(select(Alert).where(Alert.rule.in_(rules), Alert.status.in_(OPEN))):
        detail = a.detail if isinstance(a.detail, dict) else {}
        if is_hub(detail):
            a.status, a.resolved_at, a.resolved_by = "resolved", now, "auto"
            a.resolve_reason = HUB_CLEANUP_REASON
            n += 1
    db.flush()
    if n:
        log.info("closed %d open USB hub alerts (O79)", n)
    return n


def alerts_sync(db: Session, provider: Any = None, now: datetime | None = None) -> None:
    """Run every source once. Idempotent: events go by a watermark, status alerts by their open/closed state."""
    now = now or utcnow()
    try:
        with db.begin_nested():
            close_usb_hub_alerts(db, now)
    except Exception:
        log.exception("USB hub clean-up failed")
    for step in (sync_device_events, sync_blocked):
        try:
            step(db, now)
        except Exception:
            log.exception("alert source %s failed", step.__name__)
    try:
        sync_status(db, now, provider)
    except Exception:
        log.exception("alert status sync failed")
    db.flush()


def maybe_sync(db: Session, provider: Any = None, force: bool = False) -> bool:
    """alerts_sync at most once every SYNC_EVERY seconds (called by the live loop). Commits; never raises."""
    import time

    global _last_sync
    if not force and time.monotonic() - _last_sync < SYNC_EVERY:
        return False
    if not _sync_lock.acquire(blocking=False):
        return False  # an agent push's instant sync runs now; the next minute's sync follows
    try:
        _last_sync = time.monotonic()
        alerts_sync(db, provider)
        db.commit()
        return True
    except Exception:
        db.rollback()
        log.exception("alerts sync failed")
        return False
    finally:
        _sync_lock.release()


def sync_device_events_now(db: Session) -> bool:
    """New device events -> alerts at once (an agent push brought new USB events, routers/live.py), without waiting
    for the live loop's next minute. Skipped while another sync runs (that one or the next takes them). Commits;
    never raises."""
    if not _sync_lock.acquire(blocking=False):
        return False
    try:
        sync_device_events(db, utcnow())
        db.commit()
        return True
    except Exception:
        db.rollback()
        log.exception("instant alerts sync failed")
        return False
    finally:
        _sync_lock.release()
