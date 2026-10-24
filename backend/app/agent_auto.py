"""Automatic agent updates (T1b): a new Orbit agent version reaches every PC by itself, in stages, and stops itself
when something goes wrong.

Which version (one rule per platform):
- Windows: the version new installs get (Releases > "Use for new installs"; by default the newest release), once its
  signed update package is on the server. One version for everyone: new PCs and old PCs end up on the same one. With no
  installer zip on the server at all, the newest published version.
- Linux: the newest published Linux version (new Linux installs always get the newest Linux installer too).

Stages (one AgentAutoRun per version and platform, owning the AgentRollout rows it makes):
  pilot    the pilot devices: the ones picked in the settings, else the devices in rooms named "Lab" or "Test"
           (none of those: the first 5 online PCs that are not trading PCs; none at all: the run starts at 25 %)
  quarter  25 % of the platform's devices (a stable share: the same devices at every check, widened in place)
  all      every device of the platform
A stage moves on when its soak time (soak_hours) has passed since it started, at least min_successes of its devices
(all of them when there are fewer) run the version, and none of the run's devices failed on it. A failed PC tries
again by itself; when it then succeeds it no longer counts.
The run pauses itself when max_failures of its devices failed, or at once when a PC refused the package (a signature or
file check failed: every PC would refuse it). Fair pausing (request 142): a failure the PC itself caused (an install cut
off, an antivirus or a permission that blocked a file, a full disk: pc_side_reason) never counts; the run's page lists
it under "needs a look on the PC" with the reason (and the antivirus's name when the PC reported one). A pause raises
an Alerts-tab entry (rule agent.update_paused) that resolves itself when the run goes on. Resume (super admin, "confirm
it's you") accepts the failures seen so far.
"Next stage now" skips the wait (also accepting the failures seen so far). Turning automatic updates off stops a
running run: its rollouts are paused (PCs keep what they have); turning it on again goes on from there. A paused run
stays paused either way.

Manual rollouts win: rollouts are evaluated newest first and an automatic run's rollouts count from when the run started
(agent_updates.rollout_rank), so a manual rollout made after that decides for its devices at every stage. A newer
version's run replaces older decisions like any newer rollout.
Trading PCs get an update only outside market hours (agent_updates.market_hold, every rollout); an update never
restarts a PC (Install-Orbit.ps1 -Upgrade, MSI /norestart).
Runs every minute (auto_update_loop) and after every change on the page. Everything it does is in the audit log as
"Automatic updates".
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import agent_installer as ai
from . import agent_updates as au
from . import alerts
from .app_settings import DEFAULTS, get_setting, set_setting
from .config import Settings
from .market_hours import IST
from .models import AgentAutoRun, AgentRollout, AgentUpdateStatus, AgentVersion, AuditLog, Device, User
from .timeutil import as_utc, iso, utcnow

log = logging.getLogger("orbit.agent_auto")

SETTING = "agent.auto_update"
AUTO_USER = au.AUTO_USER
STAGES = ("pilot", "quarter", "all")
STAGE_LABELS = {"pilot": "Pilot devices", "quarter": "25 % of devices", "all": "All devices"}
QUARTER = 25
OPEN = ("running", "paused")
CHECK_SECONDS = 60.0
RECENT = timedelta(hours=24)  # a device that checked in within this counts as "checking in"
HISTORY_KEEP = 50
ALERT_RULE = "agent.update_paused"
# Rooms whose devices are the default pilot devices ("Lab", "Lab (test PCs)", "Test room", "IT test").
LAB_ROOM_RE = re.compile(r"\b(lab|test)", re.IGNORECASE)
SOAK_HOURS = (1, 336)  # 1 hour .. 14 days
MIN_SUCCESSES = (1, 50)
MAX_FAILURES = (1, 50)
MAX_PILOTS = 50

# One step at a time in this process: the minute loop and the page's buttons never change a run together.
_lock = threading.RLock()


# ---------------------------------------------------------------------------------------------- settings


@dataclass(frozen=True)
class AutoConfig:
    enabled: bool = False
    pilot_device_ids: tuple[int, ...] = ()
    soak_hours: int = 24
    min_successes: int = 2
    max_failures: int = 2

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "pilot_device_ids": list(self.pilot_device_ids),
            "soak_hours": self.soak_hours,
            "min_successes": self.min_successes,
            "max_failures": self.max_failures,
        }


def _clamp(value: Any, bounds: tuple[int, int], default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(n, bounds[0]), bounds[1])


def load_config(db: Session) -> AutoConfig:
    """The stored settings, every value checked (a damaged row gives the defaults, never an error)."""
    raw = get_setting(db, SETTING)
    raw = raw if isinstance(raw, dict) else {}
    base = DEFAULTS[SETTING]
    ids = raw.get("pilot_device_ids")
    good = (
        {i for i in ids if isinstance(i, int) and not isinstance(i, bool) and i > 0} if isinstance(ids, list) else set()
    )
    pilots = tuple(sorted(good))[:MAX_PILOTS]
    return AutoConfig(
        enabled=bool(raw.get("enabled", base["enabled"])),
        pilot_device_ids=pilots,
        soak_hours=_clamp(raw.get("soak_hours"), SOAK_HOURS, base["soak_hours"]),
        min_successes=_clamp(raw.get("min_successes"), MIN_SUCCESSES, base["min_successes"]),
        max_failures=_clamp(raw.get("max_failures"), MAX_FAILURES, base["max_failures"]),
    )


def save_config(db: Session, cfg: AutoConfig, user: User | None) -> None:
    set_setting(db, SETTING, cfg.as_dict(), user)


# ---------------------------------------------------------------------------------------------- which version


@dataclass(frozen=True)
class Target:
    version: AgentVersion | None
    why: str  # how the version was picked, or why there is none


def _usable(settings: Settings, v: AgentVersion | None) -> bool:
    return v is not None and not v.demo and au.files_present(au.package_dirs(settings), v)


def _newest(db: Session, platform: str) -> list[AgentVersion]:
    rows = [v for v in db.scalars(select(AgentVersion)) if (v.platform or au.WINDOWS) == platform]
    rows.sort(key=lambda v: au.parse_version(v.version) or (0, 0, 0), reverse=True)
    return rows


def target_for(db: Session, settings: Settings, platform: str) -> Target:
    """The version the automatic run of this platform rolls out (module docstring), or None with the reason."""
    if platform == au.LINUX:
        for v in _newest(db, au.LINUX):
            if _usable(settings, v):
                return Target(v, f"{v.version}: the newest published Linux version")
        return Target(None, "No Linux version with its package files is published yet")
    try:
        choice: ai.Choice | None = ai.chosen(db, settings)
    except OSError:
        choice = None
    if choice is not None and choice.file is not None:
        ver = choice.file.version
        v = au.find_version(db, ver, au.WINDOWS)
        if _usable(settings, v):
            how = "chosen under Releases" if choice.setting == ver else "the newest release"
            return Target(v, f"{ver}: the version new installs get ({how})")
        return Target(
            None,
            f"{ver} is the version new installs get, but its update package is not on the Orbit server. Upload its "
            "release bundle under Releases, or choose another version for new installs.",
        )
    for v in _newest(db, au.WINDOWS):
        if _usable(settings, v):
            return Target(v, f"{v.version}: the newest published version (no installer is on the server)")
    return Target(None, "No version with its package files is published yet")


# ---------------------------------------------------------------------------------------------- runs and rows


def current_run(db: Session, platform: str) -> AgentAutoRun | None:
    """The platform's newest run that is not replaced (running, paused, done or stopped)."""
    return db.scalars(
        select(AgentAutoRun)
        .where(AgentAutoRun.platform == platform, AgentAutoRun.status != "replaced")
        .order_by(AgentAutoRun.id.desc())
    ).first()


def run_rollouts(db: Session, run: AgentAutoRun) -> list[AgentRollout]:
    return list(db.scalars(select(AgentRollout).where(AgentRollout.auto_run_id == run.id).order_by(AgentRollout.id)))


def _stage_row(rows: Iterable[AgentRollout], stage: str) -> AgentRollout | None:
    want = "devices" if stage == "pilot" else "all"
    return next((r for r in rows if r.target == want), None)


def _note(run: AgentAutoRun, now: datetime, text: str) -> None:
    run.history = [*(run.history or []), {"at": iso(now), "text": text[:300]}][-HISTORY_KEEP:]
    run.updated_at = now


def _audit(db: Session, action: str, run: AgentAutoRun, detail: dict[str, Any], user: User | None = None) -> None:
    db.add(
        AuditLog(
            user_id=user.id if user else None,
            username=user.username if user else AUTO_USER,
            action=action,
            target_type="agent_auto_run",
            target_id=run.id,
            detail={"platform": run.platform, "version": run.version.version, "stage": run.stage, **detail},
            ip="",
        )
    )


def _add_rollout(
    db: Session, run: AgentAutoRun, v: AgentVersion, target: str, ids: list[int], percent: int, now: datetime
) -> AgentRollout:
    r = AgentRollout(
        version_id=v.id,
        kind="update",
        target=target,
        target_ids=ids,
        percent=percent,
        paused=run.status != "running",
        created_at=now,
        updated_at=now,
        created_by=AUTO_USER,
        auto_run_id=run.id,
    )
    db.add(r)
    db.flush()
    r.version, r.auto_run = v, run
    return r


def _set_rows_paused(db: Session, run: AgentAutoRun, paused: bool, now: datetime) -> None:
    for r in run_rollouts(db, run):
        if r.paused != paused:
            r.paused = paused
            r.updated_at = now


def _alert_key(run: AgentAutoRun) -> str:
    return f"agent_auto:{run.platform}:{run.id}"


AUTO_PILOTS = 5  # audit F8: without picked or Lab/Test pilots, this many online non-trading PCs go first


def trading_check(db: Session) -> Callable[[Device], bool]:
    """device -> a trading PC for the market-hours rules (power.on_trading_network, read once)."""
    from . import power
    from .net_purpose import load_index

    index = load_index(db)
    return lambda d: power.on_trading_network(d, index)


def pilot_devices(
    cfg: AutoConfig, devices: list[Device], is_trading: Callable[[Device], bool] | None = None
) -> tuple[list[Device], str]:
    """(pilot devices of this platform, how they were found: picked | lab | auto | none). Picked devices of another
    platform don't count; when none of the picked ones is of this platform, the Lab/Test rooms rule applies; with no
    Lab/Test devices either, the first AUTO_PILOTS online PCs that are not trading PCs (by id, so the same ones every
    time). none: not even those (the run then starts at 25 %)."""
    by_id = {d.id: d for d in devices}
    picked = [by_id[i] for i in cfg.pilot_device_ids if i in by_id]
    if picked:
        return picked, "picked"
    lab = [d for d in devices if d.room is not None and LAB_ROOM_RE.search(d.room.name or "")]
    if lab:
        return lab, "lab"
    trading = is_trading or (lambda _d: False)
    auto = [
        d
        for d in sorted(devices, key=lambda x: x.id)
        if d.state == "approved" and d.last_online_state == "online" and not trading(d)
    ][:AUTO_PILOTS]
    return (auto, "auto") if auto else ([], "none")


def _start_run(
    db: Session, platform: str, v: AgentVersion, cfg: AutoConfig, now: datetime, user: User | None = None
) -> AgentAutoRun:
    pilots, source = pilot_devices(cfg, au.platform_devices(db, platform), trading_check(db))
    run = AgentAutoRun(
        platform=platform,
        version_id=v.id,
        stage="pilot" if pilots else "quarter",
        status="running",
        started_at=now,
        stage_started_at=now,
        updated_at=now,
        accepted_failures=[],
        history=[],
    )
    db.add(run)
    db.flush()
    run.version = v
    if pilots:
        _add_rollout(db, run, v, "devices", sorted(d.id for d in pilots), 100, now)
        how = {"picked": "picked", "lab": "in the Lab/Test rooms"}.get(source, "online PCs that are not trading PCs")
        _note(run, now, f"Started: {v.version} goes to {len(pilots)} pilot device(s) ({how}) first")
    else:
        _add_rollout(db, run, v, "all", [], QUARTER, now)
        _note(run, now, f"Started: {v.version} goes to 25 % of devices first (no pilot devices)")
    _audit(db, "agent_update.auto_start", run, {"pilots": len(pilots)}, user)
    log.info("automatic update: %s %s started at stage %s", platform, v.version, run.stage)
    return run


def _advance(db: Session, run: AgentAutoRun, now: datetime, why: str, user: User | None = None) -> None:
    rows = run_rollouts(db, run)
    before = run.stage
    if run.stage == "pilot":
        row = _stage_row(rows, "quarter")
        if row is None:
            _add_rollout(db, run, run.version, "all", [], QUARTER, now)
        else:
            row.percent, row.updated_at = QUARTER, now
        run.stage = "quarter"
    elif run.stage == "quarter":
        row = _stage_row(rows, "all")
        if row is None:
            _add_rollout(db, run, run.version, "all", [], 100, now)
        else:
            row.percent, row.updated_at = 100, now
        run.stage = "all"
    else:
        return
    run.stage_started_at = now
    _note(run, now, f"{STAGE_LABELS[run.stage]}: {why}")
    _audit(db, "agent_update.auto_stage", run, {"from": before, "to": run.stage, "why": why}, user)
    log.info("automatic update: %s %s now at stage %s (%s)", run.platform, run.version.version, run.stage, why)


def _pause(db: Session, run: AgentAutoRun, now: datetime, reason: str, user: User | None = None) -> None:
    run.status = "paused"
    run.paused_at = now
    run.paused_by = user.username if user else AUTO_USER
    run.pause_reason = reason[:500]
    _set_rows_paused(db, run, True, now)
    _note(run, now, f"Paused{'' if user else ' by itself'}: {reason}")
    _audit(db, "agent_update.auto_pause", run, {"reason": reason[:300]}, user)
    if user is None:
        alerts.raise_alert(
            db,
            rule=ALERT_RULE,
            key=_alert_key(run),
            severity="warning",
            title=f"Automatic update to {run.version.version} paused itself ({_platform_word(run.platform)})"[:255],
            summary=f"{reason} Check the PCs, then Resume it on Admin > Agent updates.",
            detail={"platform": run.platform, "version": run.version.version, "stage": run.stage},
            at=now,
        )


def _platform_word(platform: str) -> str:
    return "Linux" if platform == au.LINUX else "Windows"


def _resolve_alert(db: Session, run: AgentAutoRun, reason: str, by: str | None) -> None:
    alerts.resolve_alert(db, key=_alert_key(run), reason=reason, by=by)


# ---------------------------------------------------------------------------------------------- stage numbers


@dataclass
class RunStats:
    stage_total: int = 0  # devices the current stage decides for
    stage_updated: int = 0  # ... that run the version (or newer)
    stage_waiting: int = 0  # ... that checked in within RECENT and don't run it yet
    stage_not_checking: int = 0  # ... with no check-in within RECENT
    stage_online: int = 0  # ... that checked in within RECENT (updated or not)
    run_total: int = 0  # every device a rollout of this run decides for
    run_updated: int = 0
    run_pending: int = 0  # ... of run_total, PCs still in Pending (updated too, but not in the sidebar's device list)
    failed: list[tuple[int, str]] = field(default_factory=list)  # (device id, hostname), not accepted
    rejected: list[tuple[int, str]] = field(default_factory=list)  # a subset of failed: refused the package
    # Request 142, fair pausing: failures the PC itself caused (an interrupted install, an antivirus or a permission
    # that blocked a file, a full disk) are not counted in `failed`; (device id, hostname, reason in words).
    needs_look: list[tuple[int, str, str]] = field(default_factory=list)
    # Failures with no known PC-side cause: (device id, hostname, error key, error text). _group_failures sorts them:
    # alone -> needs_look (logged, skipped); the same error on SAME_ERROR_HOLD+ PCs -> failed (a bad release).
    unexplained: list[tuple[int, str, str, str]] = field(default_factory=list)
    pilot_off: list[tuple[int, str]] = field(default_factory=list)  # pilots skipped: off for PILOT_OFF_AFTER or more
    pilot_own: list[tuple[int, str, str]] = field(default_factory=list)  # pilots skipped: the PC's own trouble
    pilot_total: int = 0
    has_pilot: bool = False  # the run began with a pilot stage (else it started at 25 %)


# What the PC reported (AgentUpdateStatus.error) when the failure was the PC's own, not the package's.
_INTERRUPTED = re.compile(r"(?i)\binterrupted\b")
_BLOCKED = re.compile(
    r"(?i)access to the path .{0,260}? is denied|access is denied|unauthorizedaccess|virus|unwanted software|"
    r"quarantin|being used by another process|blocked orbit.s files"
)
_DISK_FULL = re.compile(r"(?i)not enough space|disk is full|0x80070070")


def antivirus_name(d: Device) -> str | None:
    """The antivirus the PC's own report names: another antivirus that is on (orbit.antivirus), else Windows
    Security Center's active one (orbit.security)."""
    sec = d.security if isinstance(d.security, dict) else {}
    av = sec.get("orbit_av") if isinstance(sec.get("orbit_av"), dict) else {}
    for p in av.get("other_av") or []:
        if isinstance(p, dict) and p.get("enabled") and p.get("name"):
            return str(p["name"])[:60]
    main = sec.get("antivirus")
    if isinstance(main, dict) and main.get("name"):
        return str(main["name"])[:60]
    return None


def pc_side_reason(error: str | None, d: Device) -> str | None:
    """The plain reason when a failed update was caused by the PC itself (then it never pauses the run), else None."""
    text = (error or "").strip()
    if not text:
        return None
    if _DISK_FULL.search(text):
        return "the PC's disk is full: free some space on it"
    if _BLOCKED.search(text):
        name = antivirus_name(d)
        by = f"the antivirus ({name}) or a permission" if name else "an antivirus or a permission"
        return f"{by} blocked a file of the update: allow PC Helper in it, then the PC tries again by itself"
    if _INTERRUPTED.search(text):
        return "the install was cut off on the PC (switched off or restarted during it); it tries again by itself"
    return None


IDENTITY_RESET_REASON = "this PC's update identity needs a reset on the Agent updates page"
PILOT_OFF_AFTER = timedelta(hours=6)  # a pilot with no check-in for this long is "off" and never holds the stage


def _skip_pilot(st: RunStats, d: Device, s: AgentUpdateStatus | None, now: datetime) -> bool:
    """A pilot that has not updated and must not hold the pilot stage: off (no check-in for PILOT_OFF_AFTER) or stuck
    for a reason the PC caused (identity mismatch, antivirus block, full disk). Recorded in st.pilot_off /
    st.pilot_own (and st.needs_look). False: it holds the stage like before."""
    last = as_utc(s.last_check_at) if s is not None and s.last_check_at is not None else None
    mismatch = (
        s is not None
        and s.identity_mismatch_at is not None
        and (last is None or as_utc(s.identity_mismatch_at) >= last)
    )
    own = pc_side_reason(s.error, d) if s is not None and s.status == "failed" and s.error else None
    if mismatch:
        own = IDENTITY_RESET_REASON
    if own is not None:
        st.pilot_own.append((d.id, d.hostname, own))
        if not any(x[0] == d.id for x in st.needs_look):
            st.needs_look.append((d.id, d.hostname, own))
        return True
    if last is None or now - last >= PILOT_OFF_AFTER:
        st.pilot_off.append((d.id, d.hostname))
        return True
    return False


def pilot_summary(run: AgentAutoRun, st: RunStats) -> str | None:
    """'Pilot: 1 updated, 4 off (skipped), 1 needs a look: <reason>' (None outside the pilot stage)."""
    if run.stage != "pilot" or not st.has_pilot:
        return None
    parts = [f"{st.stage_updated} updated"]
    if st.pilot_off:
        parts.append(f"{len(st.pilot_off)} off (skipped)")
    holding = st.stage_total - st.stage_updated - len(st.pilot_off) - len(st.pilot_own)
    if holding > 0:
        parts.append(f"{holding} still to update")
    if st.pilot_own:
        parts.append(f"{len(st.pilot_own)} needs a look: {st.pilot_own[0][2]}" + (" (and more)" if len(st.pilot_own) > 1 else ""))
    return "Pilot: " + ", ".join(parts)


def run_stats(db: Session, run: AgentAutoRun, now: datetime) -> RunStats:
    devices = au.platform_devices(db, run.platform)
    ids = [d.id for d in devices]
    rollouts = au.load_rollouts(db)
    reported = au.reported_versions(db, ids)
    status = (
        {s.device_id: s for s in db.scalars(select(AgentUpdateStatus).where(AgentUpdateStatus.device_id.in_(ids)))}
        if ids
        else {}
    )
    rows = [r for r in rollouts if r.auto_run_id == run.id]
    stage = _stage_row(rows, run.stage)
    pilot = _stage_row(rows, "pilot")
    target = run.version.version
    accepted = set(run.accepted_failures or [])
    st = RunStats(has_pilot=pilot is not None)
    for d in devices:
        g = au.governing_rollout(rollouts, d, run.platform)
        if g is None or g.auto_run_id != run.id:
            continue  # a manual rollout (or another run) decides for this device
        current = au.agent_version_of(d, reported.get(d.id))
        on = current is not None and au.parse_version(current) is not None and au.compare_versions(current, target) >= 0
        s = status.get(d.id)
        st.run_total += 1
        st.run_updated += on
        st.run_pending += d.state == "pending"
        if pilot is not None and g.id == pilot.id:
            st.pilot_total += 1
        failed = s is not None and not on and s.target_version == target and s.status in ("failed", "rejected")
        if s is not None and failed and d.id not in accepted:
            own = pc_side_reason(s.error, d) if s.status == "failed" else None
            if own is not None:
                st.needs_look.append((d.id, d.hostname, own))
            elif s.status == "rejected":
                st.failed.append((d.id, d.hostname))
                st.rejected.append((d.id, d.hostname))
            else:
                # The user (23 Oct 2026): "if one PC has an issue, skip it, log it and go on; why stop?". A failure
                # counts toward a pause only when other PCs fail the same way (a bad release); see _group_failures.
                st.unexplained.append((d.id, d.hostname, error_key(s.error), (s.error or "").strip()))
        in_stage = run.stage == "all" or (stage is not None and g.id == stage.id)
        if not in_stage:
            continue
        st.stage_total += 1
        recent = s is not None and s.last_check_at is not None and now - as_utc(s.last_check_at) <= RECENT
        st.stage_online += recent
        if on:
            st.stage_updated += 1
        elif run.stage == "pilot" and _skip_pilot(st, d, s, now):
            pass  # skipped: counted in st.pilot_off / st.pilot_own, never holds the stage
        elif recent:
            st.stage_waiting += 1
        else:
            st.stage_not_checking += 1
    _group_failures(st)
    return st


SAME_ERROR_HOLD = 2  # this many PCs failing the same way hold a stage back (a likely bad release)
SAME_ERROR_PAUSE = 3  # ... and this many pause the run


def error_key(error: str | None) -> str:
    """The error without what differs per PC (versions, line numbers, paths, numbers), so the same failure on several
    PCs groups together."""
    t = (error or "").lower()
    t = re.sub(r"\(installed now [^)]*\)", "", t)
    t = re.sub(r"\(line \d+\)", "", t)
    t = re.sub(r"[a-z]:\\[^\s'\"]*", "<path>", t)
    t = re.sub(r"\d+", "#", t)
    return re.sub(r"\s+", " ", t).strip()[:160] or "(no error text)"


def _group_failures(st: RunStats) -> None:
    """A failure seen on one PC is that PC's own trouble: logged under "needs a look", never holding or pausing the run.
    The same error on SAME_ERROR_HOLD or more PCs counts as failed (it holds the stage; SAME_ERROR_PAUSE pauses)."""
    groups: dict[str, list[tuple[int, str, str, str]]] = {}
    for row in st.unexplained:
        groups.setdefault(row[2], []).append(row)
    for rows in groups.values():
        if len(rows) >= SAME_ERROR_HOLD:
            st.failed.extend((i, h) for i, h, _k, _e in rows)
        else:
            for i, h, _k, e in rows:
                st.needs_look.append((i, h, f"the update failed on this PC only: {e[:200] or 'no error text'}"))


def same_error_count(st: RunStats) -> int:
    counts: dict[str, int] = {}
    for _i, _h, k, _e in st.unexplained:
        counts[k] = counts.get(k, 0) + 1
    return max(counts.values(), default=0)


def _names(pairs: list[tuple[int, str]], limit: int = 3) -> str:
    names = [h for _, h in pairs]
    more = len(names) - limit
    return ", ".join(names[:limit]) + (f" and {more} more" if more > 0 else "")


def ist_text(when: datetime) -> str:
    return as_utc(when).astimezone(IST).strftime("%d %b %H:%M IST").lstrip("0")


def needed_successes(stage: str, st: RunStats, cfg: AutoConfig) -> int:
    """Devices of the stage that must run the version before it moves on: min_successes (all of them when there are
    fewer); at 25 % also at least half of the stage's devices that check in (PCs that are off don't hold it up)."""
    needed = min(cfg.min_successes, st.stage_total)
    if stage == "pilot":
        # Pilots that are off, or stuck for a reason of their own PC, are skipped; one real success is always needed.
        needed = max(1, min(cfg.min_successes, st.stage_total - len(st.pilot_off) - len(st.pilot_own)))
    if stage == "quarter":
        checking = st.stage_updated + st.stage_waiting
        needed = max(needed, (checking + 1) // 2)
    return needed


PILOT_OFF_RULE = "agent.update_pilot_off"


def pilots_stuck(run: AgentAutoRun, st: RunStats, cfg: AutoConfig, now: datetime) -> bool:
    """The pilot stage can't move: too few pilots run the version, and every other pilot device has been off (or its
    updater silent) for PILOT_OFF_AFTER since the stage began. Seen 19-22 Oct 2026, when the pilot list named lab
    VMs that were switched off and the run waited for days without a word."""
    return (
        run.stage == "pilot"
        and st.stage_total > 0
        and st.stage_updated < needed_successes(run.stage, st, cfg)
        and st.stage_waiting == 0
        and len(st.pilot_off) > 0
        and now - as_utc(run.stage_started_at) >= PILOT_OFF_AFTER
    )


NO_PILOT_ONLINE = "No pilot PC is online: turn one on or change the pilot list"


def _stuck_text(run: AgentAutoRun, st: RunStats) -> str:
    ver = run.version.version
    if len(st.pilot_off) >= st.stage_total:  # O68: not one pilot PC is online
        return (
            f"{NO_PILOT_ONLINE} (Admin > Agent updates > Automatic updates). "
            f"{len(st.pilot_off)} of {st.stage_total} pilot device(s) are off or not checking in, "
            f"so {ver} can't go on to the next stage."
        )
    return (
        f"{len(st.pilot_off)} of {st.stage_total} pilot device(s) are off or not checking in "
        f"({st.stage_updated} run {ver}), so the pilot stage can't finish: pick online PCs that are not trading PCs "
        "as pilot devices under Automatic updates, or 'Next stage now' goes on anyway."
    )


def _pilot_off_wanted(run: AgentAutoRun, st: RunStats, cfg: AutoConfig, now: datetime) -> dict[str, dict[str, Any]]:
    """The Orbit health alert for a run stuck on pilot PCs that are off ({} when not stuck)."""
    if not pilots_stuck(run, st, cfg, now):
        return {}
    ver = run.version.version
    title = (
        f"{NO_PILOT_ONLINE} (automatic update to {ver}, {_platform_word(run.platform)})"
        if len(st.pilot_off) >= st.stage_total
        else f"Automatic update to {ver} waits on pilot PCs that are off ({_platform_word(run.platform)})"
    )
    return {
        f"auto_pilot_off:{run.id}": dict(
            severity="warning",
            title=title[:255],
            summary=f"Since {ist_text(run.stage_started_at)}: {_stuck_text(run, st)} (Admin > Agent updates.)",
            detail={"platform": run.platform, "version": ver, "pilot_devices": st.stage_total},
            at=now,
        )
    }


@dataclass(frozen=True)
class NextStep:
    ready: bool
    why: str
    at: datetime | None  # when the soak time ends (None: not waiting for it)


def next_step(run: AgentAutoRun, st: RunStats, cfg: AutoConfig, now: datetime) -> NextStep:
    """Whether the run may move to the next stage now, and in words why not (with the soak end when it waits for it)."""
    ver = run.version.version
    if run.status == "paused":
        return NextStep(False, f"Paused: {run.pause_reason or 'by a super admin'}", None)
    if run.status == "stopped":
        return NextStep(False, "Stopped: automatic updates are off", None)
    if run.status == "done":
        return NextStep(False, f"Done: every device that checks in runs {ver}", None)
    if run.stage == "all":
        left = st.stage_waiting + st.stage_not_checking
        off = (
            f" ({st.stage_not_checking} not checking in: they update at their next start)"
            if st.stage_not_checking
            else ""
        )
        return NextStep(False, f"Last stage: {left} of {st.stage_total} devices still to update{off}", None)
    soak_end = as_utc(run.stage_started_at) + timedelta(hours=cfg.soak_hours)
    at = soak_end if soak_end > now else None
    label = "pilot devices" if run.stage == "pilot" else "devices of this stage"
    if st.failed:
        return NextStep(
            False,
            f"{len(st.failed)} device(s) failed on {ver} ({_names(st.failed)}): a stage moves on only without "
            "failures. A failed PC tries again by itself; 'Next stage now' goes on anyway.",
            at,
        )
    needed = needed_successes(run.stage, st, cfg)
    if pilots_stuck(run, st, cfg, now):
        return NextStep(False, _stuck_text(run, st), at)
    if st.stage_updated < needed:
        return NextStep(
            False, f"Waiting for {needed} {label} to run {ver} ({st.stage_updated} of {st.stage_total} so far)", at
        )
    if run.stage == "pilot" and st.stage_waiting > 0:  # an online pilot has not updated yet: every online one must
        return NextStep(
            False, f"Waiting for {st.stage_waiting} online pilot device(s) to run {ver} ({st.stage_updated} so far)", at
        )
    if at is not None:
        nxt = STAGE_LABELS["quarter" if run.stage == "pilot" else "all"]
        return NextStep(False, f"Soak time: {nxt.lower()} at {ist_text(at)} if nothing fails", at)
    return NextStep(True, f"{st.stage_updated} of {st.stage_total} {label} run {ver}, none failed", None)


# ---------------------------------------------------------------------------------------------- the step


def step(db: Session, settings: Settings, now: datetime | None = None) -> None:
    """One look at both platforms: start, replace, pause, move on or finish runs. Commits inside the lock, so the
    minute loop and a settings save at the same moment never both start a run (audit F8)."""
    now = now or utcnow()
    with _lock:
        cfg = load_config(db)
        wanted: dict[str, dict[str, Any]] = {}
        all_ok = True
        for platform in au.PLATFORMS:
            try:
                with db.begin_nested():
                    wanted.update(_step_platform(db, settings, cfg, platform, now) or {})
            except Exception:  # one platform's trouble never stops the other
                all_ok = False
                log.exception("automatic update step failed for %s", platform)
        if all_ok:  # after a failed platform its alert is left as it is (never closed by mistake)
            try:
                with db.begin_nested():
                    alerts._reconcile(db, PILOT_OFF_RULE, wanted, reason="A pilot PC checks in, or the run moved on")
            except Exception:
                log.exception("pilot-off alert skipped")
        db.commit()


def _step_platform(
    db: Session, settings: Settings, cfg: AutoConfig, platform: str, now: datetime
) -> dict[str, dict[str, Any]] | None:
    """One platform's step; returns the pilot-off alert this run wants (None or {} when none)."""
    run = current_run(db, platform)
    if not cfg.enabled:
        # A paused run stays paused (its rollouts are paused already): turning automatic updates off and on again
        # never skips a pause.
        if run is not None and run.status == "running":
            _stop(db, run, now)
        return
    target = target_for(db, settings, platform)
    if target.version is None:
        return
    if run is None or run.version_id != target.version.id:
        if run is not None:
            run.status = "replaced"
            run.finished_at = run.finished_at or now
            # Audit F2: its rollouts stop offering its version at once (paused rollouts still decide for their PCs,
            # which then wait for the new run instead of getting the old version).
            _set_rows_paused(db, run, True, now)
            _note(run, now, f"Replaced by the automatic update to {target.version.version}")
            _resolve_alert(db, run, f"Replaced by {target.version.version}", AUTO_USER)
        _start_run(db, platform, target.version, cfg, now)
        return
    if run.status == "stopped":
        run.status = "running"
        _set_rows_paused(db, run, False, now)
        _note(run, now, "Going on: automatic updates are on again")
        _audit(db, "agent_update.auto_resume", run, {"why": "automatic updates on again"})
    if run.status != "running":
        return
    st = run_stats(db, run, now)
    if st.rejected:
        _pause(
            db,
            run,
            now,
            f"{_names(st.rejected)} refused the package of {run.version.version} (a signature or file check failed); "
            "nothing was installed there.",
        )
        return
    if same_error_count(st) >= max(SAME_ERROR_PAUSE, cfg.max_failures):
        _pause(
            db,
            run,
            now,
            f"{len(st.failed)} devices failed to install {run.version.version} the same way ({_names(st.failed)}): "
            "that looks like a problem with this version, not with one PC.",
        )
        return
    if run.stage == "all":
        if st.stage_waiting == 0 and not st.failed and st.stage_total > st.stage_not_checking:
            run.status = "done"
            run.finished_at = now
            _note(run, now, f"Done: every device that checks in runs {run.version.version}")
            _audit(db, "agent_update.auto_done", run, {"devices": st.stage_total})
        return
    ns = next_step(run, st, cfg, now)
    if ns.ready:
        _advance(db, run, now, ns.why)
        return None
    return _pilot_off_wanted(run, st, cfg, now)


def _stop(db: Session, run: AgentAutoRun, now: datetime, user: User | None = None) -> None:
    run.status = "stopped"
    _set_rows_paused(db, run, True, now)
    _note(run, now, "Stopped: automatic updates were turned off (PCs keep what they have)")
    _audit(db, "agent_update.auto_stop", run, {}, user)
    _resolve_alert(db, run, "Automatic updates turned off", user.username if user else AUTO_USER)


# ---------------------------------------------------------------------------------------------- page actions


class AutoError(Exception):
    def __init__(self, code: str, detail: str, status: int = 409) -> None:
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, status


def _open_run(db: Session, platform: str) -> AgentAutoRun:
    run = current_run(db, platform)
    if run is None or run.status in ("replaced",):
        raise AutoError("no_automatic_run", f"No automatic {_platform_word(platform)} update is running", 404)
    return run


def pause_run(db: Session, platform: str, user: User, now: datetime | None = None) -> AgentAutoRun:
    now = now or utcnow()
    with _lock:
        run = _open_run(db, platform)
        if run.status != "running":
            raise AutoError("not_running", "Only a running automatic update can be paused")
        _pause(db, run, now, f"by {user.username}", user)
        db.commit()
        return run


def resume_run(db: Session, settings: Settings, platform: str, user: User, now: datetime | None = None) -> AgentAutoRun:
    """Goes on after a pause. The failures seen so far are accepted (they no longer pause or block the run); after a
    pause the run made by itself, the stage's soak time starts again."""
    now = now or utcnow()
    with _lock:
        run = _open_run(db, platform)
        if run.status != "paused":
            raise AutoError("not_paused", "This automatic update is not paused")
        if not load_config(db).enabled:
            raise AutoError("automatic_off", "Turn automatic updates on first")
        st = run_stats(db, run, now)
        accepted = sorted({*(run.accepted_failures or []), *(i for i, _ in st.failed)})
        by_itself = run.paused_by == AUTO_USER
        run.status = "running"
        run.accepted_failures = accepted
        run.paused_at = run.paused_by = run.pause_reason = None
        if by_itself:
            run.stage_started_at = now
        _set_rows_paused(db, run, False, now)
        extra = f"; {len(st.failed)} failure(s) accepted" if st.failed else ""
        _note(run, now, f"Resumed by {user.username}{extra}" + ("; the soak time starts again" if by_itself else ""))
        _audit(db, "agent_update.auto_resume", run, {"accepted": [i for i, _ in st.failed]}, user)
        _resolve_alert(db, run, f"Resumed by {user.username}", user.username)
        db.commit()
        return run


def advance_run(db: Session, platform: str, user: User, now: datetime | None = None) -> AgentAutoRun:
    """ "Next stage now": skips the soak time and the success count (and accepts the failures seen so far)."""
    now = now or utcnow()
    with _lock:
        run = _open_run(db, platform)
        if run.status != "running":
            raise AutoError("not_running", "Resume the automatic update first")
        if run.stage == "all":
            raise AutoError("last_stage", "This automatic update is already at its last stage (all devices)")
        st = run_stats(db, run, now)
        if st.failed:
            run.accepted_failures = sorted({*(run.accepted_failures or []), *(i for i, _ in st.failed)})
        _advance(db, run, now, f"moved on by {user.username}", user)
        db.commit()
        return run


def settings_changed(db: Session, settings: Settings, before: AutoConfig, after: AutoConfig, user: User) -> None:
    """After new settings were saved: turning off stops the open run now; turning on starts (or continues) at once.
    New pilot devices apply to the next run (a running pilot stage keeps its devices)."""
    now = utcnow()
    with _lock:
        for platform in au.PLATFORMS:
            run = current_run(db, platform)
            if before.enabled and not after.enabled and run is not None and run.status == "running":
                _stop(db, run, now, user)
        db.commit()
    if after.enabled:
        step(db, settings, now)


# ---------------------------------------------------------------------------------------------- roll out an upload
# Request 142: an upload never changes what PCs get by itself (routers/agent_updates.py keeps new installs on the
# version they had). The super admin then picks "Upload only" (nothing more happens) or "Roll out to all PCs": this
# sets the version new installs get, so the automatic run takes it (pilot -> 25 % -> all, pausing by itself).


@dataclass(frozen=True)
class RollOutPreview:
    version: str
    pcs: int  # Windows agent devices that don't run this version (or newer) yet
    trading_pcs: int  # ... of them trading PCs: they wait for the market close
    pilots: int  # the pilot devices the run starts with (0 = it starts at 25 %)
    pilot_source: str  # picked | lab | auto | none
    automatic_on: bool  # automatic updates are on now (else "Roll out" turns them on)
    max_failures: int
    soak_hours: int
    new_installs_version: str | None  # what new installs get now
    ready: bool  # the version has its installer zip and its update package on the server
    why_not: str | None


def rollout_preview(db: Session, settings: Settings, version: str) -> RollOutPreview:
    """What "Roll out to all PCs" would do for this Windows version, in numbers for the confirm dialog."""
    cfg = load_config(db)
    devices = au.platform_devices(db, au.WINDOWS)
    reported = au.reported_versions(db, [d.id for d in devices])
    is_trading = trading_check(db)
    behind = [
        d
        for d in devices
        if (cur := au.agent_version_of(d, reported.get(d.id))) is None
        or au.parse_version(cur) is None
        or au.compare_versions(cur, version) < 0
    ]
    pilots, source = pilot_devices(cfg, devices, is_trading)
    try:
        choice = ai.chosen(db, settings)
        installer = ai.by_version(ai.installer_dirs(settings), version)
    except OSError:
        choice, installer = None, None
    v = au.find_version(db, version, au.WINDOWS)
    why: str | None = None
    if installer is None:
        why = f"There is no installer zip {version} on the Orbit server."
    elif not _usable(settings, v):
        why = f"The update package of {version} is not on the Orbit server: upload its release bundle again."
    return RollOutPreview(
        version=version,
        pcs=len(behind),
        trading_pcs=sum(1 for d in behind if is_trading(d)),
        pilots=len(pilots),
        pilot_source=source,
        automatic_on=cfg.enabled,
        max_failures=cfg.max_failures,
        soak_hours=cfg.soak_hours,
        new_installs_version=choice.file.version if choice is not None and choice.file is not None else None,
        ready=why is None,
        why_not=why,
    )


def roll_out(db: Session, settings: Settings, version: str, user: User) -> RollOutPreview:
    """ "Roll out to all PCs": new installs get `version`, automatic updates are on (turned on when off), and the run
    starts now. The caller has checked super admin + "confirm it's you" and audits. Raises AutoError when the version
    can't be rolled out."""
    pv = rollout_preview(db, settings, version)
    if not pv.ready:
        raise AutoError("not_ready", pv.why_not or f"{version} can't be rolled out", 409)
    set_setting(db, ai.INSTALLER_VERSION_KEY, version, user)
    before = load_config(db)
    if not before.enabled:
        after = AutoConfig(
            enabled=True,
            pilot_device_ids=before.pilot_device_ids,
            soak_hours=before.soak_hours,
            min_successes=before.min_successes,
            max_failures=before.max_failures,
        )
        save_config(db, after, user)
    db.commit()
    step(db, settings)
    return pv


# ---------------------------------------------------------------------------------------------- the page


@dataclass
class StageView:
    key: str
    label: str
    state: str  # done | current | next | skipped
    devices: int | None = None
    updated: int | None = None


@dataclass
class RunView:
    id: int
    version: str
    stage: str
    status: str
    started_at: datetime
    stage_started_at: datetime
    finished_at: datetime | None
    paused_at: datetime | None
    paused_by: str | None
    pause_reason: str | None
    why: str
    next_step_at: datetime | None
    stages: list[StageView]
    devices: int
    updated: int
    failed: list[str]
    accepted_failures: int
    history: list[dict[str, Any]]
    needs_look: list[dict[str, str]] = field(default_factory=list)  # {hostname, reason}: the PC's own trouble
    pending: int = 0  # of `devices`: PCs still waiting in Pending
    pilot_summary: str | None = None  # "Pilot: 1 updated, 4 off (skipped), 1 needs a look: ..."


@dataclass
class PlatformView:
    platform: str
    target_version: str | None
    target_why: str
    pilots: list[str]  # hostnames
    pilot_source: str  # picked | lab | auto | none
    run: RunView | None


def _stages(run: AgentAutoRun, st: RunStats) -> list[StageView]:
    order = STAGES.index(run.stage)
    out: list[StageView] = []
    for i, key in enumerate(STAGES):
        if key == "pilot" and not st.has_pilot:
            state = "skipped"
        elif run.status == "done" or i < order:
            state = "done"
        elif i == order:
            state = "current"
        else:
            state = "next"
        v = StageView(key=key, label=STAGE_LABELS[key], state=state)
        if state == "current":
            v.devices, v.updated = st.stage_total, st.stage_updated
        elif key == "pilot" and state == "done":
            v.devices = st.pilot_total
        out.append(v)
    return out


def view(db: Session, settings: Settings, now: datetime | None = None) -> tuple[AutoConfig, list[PlatformView]]:
    now = now or utcnow()
    cfg = load_config(db)
    out: list[PlatformView] = []
    for platform in au.PLATFORMS:
        devices = au.platform_devices(db, platform)
        pilots, source = pilot_devices(cfg, devices, trading_check(db))
        target = target_for(db, settings, platform)
        run = current_run(db, platform)
        rv: RunView | None = None
        if run is not None:
            st = run_stats(db, run, now)
            ns = next_step(run, st, cfg, now)
            rv = RunView(
                id=run.id,
                version=run.version.version,
                stage=run.stage,
                status=run.status,
                started_at=run.started_at,
                stage_started_at=run.stage_started_at,
                finished_at=run.finished_at,
                paused_at=run.paused_at,
                paused_by=run.paused_by,
                pause_reason=run.pause_reason,
                why=ns.why,
                next_step_at=ns.at,
                stages=_stages(run, st),
                devices=st.run_total,
                updated=st.run_updated,
                pending=st.run_pending,
                pilot_summary=pilot_summary(run, st),
                failed=[h for _, h in st.failed],
                accepted_failures=len(run.accepted_failures or []),
                history=list(reversed((run.history or [])[-10:])),
                needs_look=[{"hostname": h, "reason": why} for _, h, why in st.needs_look],
            )
        # A platform with no device and no run says nothing (no Linux agents yet).
        if not devices and run is None and platform == au.LINUX:
            continue
        out.append(
            PlatformView(
                platform=platform,
                target_version=target.version.version if target.version else None,
                target_why=target.why,
                pilots=sorted(d.hostname for d in pilots),
                pilot_source=source,
                run=rv,
            )
        )
    return cfg, out


# ---------------------------------------------------------------------------------------------- the loop


async def auto_update_loop(
    factory: sessionmaker[Session], settings: Settings, stop: asyncio.Event, check_seconds: float = CHECK_SECONDS
) -> None:
    """step() every minute in a worker thread. Never raises."""

    def once() -> None:
        with factory() as db:
            step(db, settings)
            db.commit()

    while not stop.is_set():
        try:
            await asyncio.to_thread(once)
        except Exception:
            log.exception("automatic update loop crashed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=check_seconds)
