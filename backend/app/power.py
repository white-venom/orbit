"""Power (req 21, 28): restart, shut down, sleep, wake-on-LAN and scheduled shutdown, with the guard rules
(users logged in on RDP hosts, trading PCs in market hours, "never switch off" devices).

Every action becomes a control job (app/jobs.py), one target per device:
- power.restart / power.shutdown: with a warning (warn_minutes > 0) Orbit runs `shutdown.exe /r|/s /t <seconds>` as
  SYSTEM, so Windows shows every logged-in user its own countdown with Orbit's message; without one, MeshCentral's
  power action switches the PC at once.
- power.sleep: MeshCentral's sleep action (no warning: nothing is lost). A PC Orbit may not be able to wake again
  (app/wake.py readiness: not "yes") needs an extra confirm (routers/power.py).
- power.wake: MeshCentral asks other online agents in the same network to send the wake-on-LAN packet, and up to 3
  online Orbit PCs in the PC's subnet broadcast it too (app/wake.py wake_plan, kept in the job's params). Then the job
  waits up to 3 minutes for the PC to come back (_watch_wake): "Woke up" or "Didn't wake" with the likely reason.
  Right after a sleep or shutdown MeshCentral may still show the PC online: Wake isn't skipped as "Already on" then.
- power.fix_wake ("Fix wake settings", devices.manage): turns on the wired card's Wake on Magic Packet and "Allow this
  device to wake the computer" (optionally Fast Startup off, "Hibernate after" never) through a SYSTEM script; the
  card restarts a few seconds later (a short network drop), so trading PCs are refused in market hours.
- power.cancel: `shutdown.exe /a` stops a warned restart / shutdown that hasn't happened yet ("Nothing to cancel" is
  fine too).
- Linux devices (app/linux.py; JobContext.os_family): the warned restart / shutdown is `shutdown -r|-h +<minutes>
  "<message>"` in bash as root (logged-in users get the message, and systemd keeps the countdown), cancel is
  `shutdown -c`; at once, sleep and wake go through MeshCentral's Linux agent like on Windows.
A PC that is off is not switched later: manual and scheduled power jobs expire after 30 minutes (a PC that is off at
21:00 must not shut down the next morning).

Guard rules (restart, shutdown and sleep; wake and cancel are never refused). A device is refused, unless a super
admin forces the action (audited as forced), when:
1. it is marked "never switch off" (Device.power_protect);
2. users are logged in who aren't one person alone at the console: RDP servers and shared PCs with users, and any
   PC or server with a Remote Desktop session or two or more sessions. An RDP server or shared PC without fresh user
   data counts as busy;
3. it is a trading PC (an address in a trading network, net_purpose.py, or a device category "protected during
   market hours" such as the built-in "Trading", app/device_categories.py: Device.trading_pc)
   while a segment the office trades is open (market_hours.py; the segments of the trading lines, every segment
   while no trading line is entered). power.market_hours_guard = False switches this rule off.
Everyone else gets the warning first (power.warn_minutes, default 5; 0 = at once).

Power schedules (PowerSchedule) run once a day at their IST time (schedule_loop): the approved agent PCs and servers
of the target, minus the exclusions and the "never switch off" devices, with the guard rules (never forced) and,
with skip_if_user_active, devices where someone is logged in skipped.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shlex
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, joinedload, sessionmaker

from . import exchange_lines as exl
from . import market_hours as mhours
from . import wake
from .app_settings import get_setting
from .config import Settings
from .errors import forbidden
from .jobs import HANDLERS, Handler, JobContext, JobRunner, TargetOutcome, clip, create_job, register
from .linux import is_linux
from .mesh import CommandResult, MeshError
from .models import (
    AuditLog,
    ControlJob,
    ControlJobTarget,
    Device,
    Line,
    MeshNode,
    PowerSchedule,
    RdpSession,
    Room,
    User,
)
from .net_purpose import NetIndex, device_ips, load_index
from .permissions import has_permission
from .providers.base import Provider
from .timeutil import as_utc, utcnow

log = logging.getLogger("orbit.power")

ACTIONS = ("restart", "shutdown", "sleep", "wake", "cancel")
GUARDED = frozenset({"restart", "shutdown", "sleep"})
SCHEDULE_ACTIONS = ("shutdown", "restart")
DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")  # index = date.weekday()
TARGETS = ("all", "branches", "rooms", "devices")
# Devices that run the Orbit agent (and so can have a MeshCentral link) and can be switched off.
POWER_TYPES = ("pc", "rdp_client", "shared_pc", "server", "rdp_server")
MAX_WARN_MINUTES = 60
ACTION_EXPIRES = timedelta(minutes=30)
SCHEDULE_LATE = timedelta(minutes=5)  # a schedule runs at most this long after its time (never hours late)
SCHEDULE_CHECK_SECONDS = 30
COMMAND_TIMEOUT = 60
SENDER_TIMEOUT = 45  # one wake-up sender's script (it sends for about a second)
FIX_TIMEOUT = 120
# MeshCentral can show a PC online for a few minutes after it went to sleep (its connection isn't closed): within this
# time after a sleep or shutdown Orbit sent, Wake is not skipped as "Already on".
RECENT_OFF = timedelta(minutes=15)
OFF_KINDS = ("power.sleep", "power.shutdown")

LABEL = {
    "restart": "Restart",
    "shutdown": "Shut down",
    "sleep": "Sleep",
    "wake": "Wake",
    "cancel": "Cancel pending restart or shutdown",
    "fix_wake": "Fix wake settings",
}
HOST_LABEL = {"rdp_server": "RDP server", "shared_pc": "shared PC"}

PROTECTED = "Marked never switch off"
EXCLUDED = "Excluded in this schedule"
IS_OFF = "The PC is off"
ALREADY_ON = "Already on"
NO_MESH_LINK = "No remote-control link yet (the Orbit agent hasn't reported one)"
FORCE_DENIED = "Only a super admin can force a power action"

# shutdown.exe exit codes
ERROR_SHUTDOWN_IN_PROGRESS = 1115
ERROR_NO_SHUTDOWN_IN_PROGRESS = 1116
ERROR_SHUTDOWN_IS_SCHEDULED = 1190
_EXIT_RE = re.compile(r"ORBIT-EXIT\s+(-?\d+)")


# ---- the handlers (run in the job runner's threads; no database) -----------------------------------------------


def warn_message(action: str, minutes: int) -> str:
    verb = "restart" if action == "restart" else "shut down"
    unit = "minute" if minutes == 1 else "minutes"
    return f"IT will {verb} this PC in {minutes} {unit}. Save your work."


def warn_script(action: str, minutes: int) -> str:
    """PowerShell run as SYSTEM: Windows shows the countdown with the message to every logged-in user."""
    flag = "/r" if action == "restart" else "/s"
    return (
        f'shutdown.exe {flag} /t {minutes * 60} /d p:0:0 /c "{warn_message(action, minutes)}"\n'
        'Write-Output "ORBIT-EXIT $LASTEXITCODE"\n'
    )


CANCEL_SCRIPT = 'shutdown.exe /a\nWrite-Output "ORBIT-EXIT $LASTEXITCODE"\n'

# Linux (bash as root through MeshCentral's Linux agent). systemd keeps a pending shutdown in this file; the marker
# lines reuse shutdown.exe's codes, so one result rule serves both (1190 = one is already pending, 1116 = nothing to
# cancel). Without systemd, `shutdown` itself answers.
LINUX_PENDING_FILE = "/run/systemd/shutdown/scheduled"


def linux_warn_script(action: str, minutes: int) -> str:
    """bash run as root: `shutdown -r|-h +minutes "message"`; logged-in users get the message."""
    flag = "-r" if action == "restart" else "-h"
    return (
        "# Orbit: warned restart / shutdown of a Linux device\n"
        f'if [ -e {LINUX_PENDING_FILE} ]; then echo "ORBIT-EXIT {ERROR_SHUTDOWN_IS_SCHEDULED}"; exit 0; fi\n'
        f"shutdown {flag} +{minutes} {shlex.quote(warn_message(action, minutes))}\n"
        'echo "ORBIT-EXIT $?"\n'
    )


LINUX_CANCEL_SCRIPT = (
    "# Orbit: cancel a pending restart / shutdown of a Linux device\n"
    f"if [ -d /run/systemd/system ] && [ ! -e {LINUX_PENDING_FILE} ]; then "
    f'echo "ORBIT-EXIT {ERROR_NO_SHUTDOWN_IN_PROGRESS}"; exit 0; fi\n'
    "shutdown -c\n"
    'echo "ORBIT-EXIT $?"\n'
)


def warn_minutes_of(params: dict[str, Any]) -> int:
    try:
        return max(0, min(MAX_WARN_MINUTES, int(params.get("warn_minutes") or 0)))
    except (TypeError, ValueError):
        return 0


def _exit_code(result: CommandResult) -> int | None:
    """shutdown.exe's exit code from the script's marker line. No marker: 0 when the run worked (MeshCentral may
    send no output back), None when it failed."""
    m = _EXIT_RE.search(result.output or "")
    if m:
        return int(m.group(1))
    return 0 if result.ok else None


def _run_switch(ctx: JobContext) -> TargetOutcome:
    action = ctx.kind.removeprefix("power.")
    minutes = warn_minutes_of(ctx.params)
    if minutes == 0:
        ctx.mesh.power([ctx.node_id], "restart" if action == "restart" else "shutdown")
        return TargetOutcome("ok", output="Restart sent" if action == "restart" else "Shutdown sent")
    linux = ctx.os_family == "linux"
    if linux:
        result = ctx.mesh.run_command(
            ctx.node_id, linux_warn_script(action, minutes), shell="bash", timeout_seconds=COMMAND_TIMEOUT
        )
    else:
        result = ctx.mesh.run_command(ctx.node_id, warn_script(action, minutes), timeout_seconds=COMMAND_TIMEOUT)
    code = _exit_code(result)
    if code is None:
        return TargetOutcome("failed", result.error or "The PC did not run the shutdown command")
    if code == 0:
        what = "Restarting" if action == "restart" else "Shutting down"
        seen = "the logged-in users get a warning" if linux else "the logged-in users see a countdown"
        return TargetOutcome("ok", output=f"{what} in {minutes} min ({seen})", exit_code=0)
    if code in (ERROR_SHUTDOWN_IS_SCHEDULED, ERROR_SHUTDOWN_IN_PROGRESS):
        return TargetOutcome(
            "failed", "A restart or shutdown is already pending on this PC (cancel it first)", exit_code=code
        )
    system = "Linux" if linux else "Windows"
    return TargetOutcome(
        "failed",
        f"{system} refused the shutdown command (exit code {code})",
        output=clip(result.output),
        exit_code=code,
    )


def _run_sleep(ctx: JobContext) -> TargetOutcome:
    ctx.mesh.power([ctx.node_id], "sleep")
    return TargetOutcome("ok", output="Sleep sent")


WAKE_WAIT = f"Waiting up to {wake.WATCH_SECONDS // 60} minutes for the PC to come online"


def _run_wake(ctx: JobContext) -> TargetOutcome:
    """MeshCentral's wake-up, plus the magic packet from up to 3 online Orbit PCs in the PC's subnet (the job's params
    "wake" -> device id -> wake.wake_plan, made when the job was created). Then the target stays running and
    _watch_wake waits for the PC to come back. Fails only when nothing at all could send the wake-up."""
    plan = (ctx.params.get("wake") or {}).get(str(ctx.device_id)) or {}
    lines: list[str] = []
    mesh_ok = False
    try:
        ctx.mesh.wake([ctx.node_id])
        mesh_ok = True
        lines.append("MeshCentral sent the wake-up through its agents on that network")
    except MeshError as exc:
        lines.append(f"MeshCentral: {exc}")
    network = plan.get("network") if isinstance(plan.get("network"), str) else None
    macs = [m for m in plan.get("macs") or [] if isinstance(m, str)]
    targets = [t for t in plan.get("targets") or [] if isinstance(t, str)]
    senders = [s for s in plan.get("senders") or [] if isinstance(s, dict) and s.get("node_id")]
    sent_by: list[str] = []
    batched = plan.get("batched_with") if isinstance(plan.get("batched_with"), str) else None
    if not macs:
        lines.append("Orbit doesn't know this PC's network card (MAC) yet, so no other Orbit PC could send it")
    elif batched:
        via = ", ".join(str(v) for v in plan.get("via") or [])
        lines.append(f"Sent in one batch with {batched} by {via} on {network}")
    elif not senders:
        lines.append(
            f"No other Orbit PC in {network} was on to send it"
            if network
            else "Orbit doesn't know this PC's network, so no other Orbit PC could send it"
        )
    else:
        for s in senders[: wake.MAX_SENDERS]:
            name = str(s.get("hostname") or "another PC")[:64]
            try:
                script = wake.magic_script(macs, targets, s.get("bind"))
                res = ctx.mesh.run_command(str(s["node_id"]), script, timeout_seconds=SENDER_TIMEOUT)
            except (MeshError, ValueError) as exc:
                lines.append(f"{name} could not send it: {exc}")
                continue
            if wake.packets_sent(res.output) > 0:
                sent_by.append(name)
            else:
                lines.append(f"{name} could not send it: {res.error or 'no packet left the PC'}")
        if sent_by:
            batch = f" (for {plan['batch_size']} PCs)" if isinstance(plan.get("batch_size"), int) else ""
            lines.insert(1 if mesh_ok else 0, f"Sent by {', '.join(sent_by)} on {network}{batch}")
    if not mesh_ok and not sent_by and not batched:
        return TargetOutcome("failed", "Nothing could send the wake-up: " + "; ".join(lines), output="\n".join(lines))
    lines.append(WAKE_WAIT)
    return TargetOutcome("running", output="\n".join(lines))


def back_online_at(db: Session, d: Device, since: datetime) -> datetime | None:
    """When the PC came back after `since`: its MeshCentral agent connected again, or its monitoring agent reported."""
    if d.mesh_node_id:
        node = db.scalar(select(MeshNode).where(MeshNode.node_id == d.mesh_node_id))
        if node is not None and node.online and node.last_connect_at is not None:
            at = as_utc(node.last_connect_at)
            if at >= since - timedelta(seconds=5):
                return at
    if d.last_seen_at is not None and as_utc(d.last_seen_at) > since:
        return as_utc(d.last_seen_at)
    return None


def _with(output: str | None, line: str) -> str:
    base = (output or "").replace(WAKE_WAIT, "").rstrip()
    return f"{base}\n{line}" if base else line


def _watch_wake(db: Session, t: ControlJobTarget, now: datetime) -> TargetOutcome | None:
    """A running wake-up: "ok" once the PC is back, "failed" with the likely reason after WATCH_SECONDS, else None."""
    started = as_utc(t.started_at) if t.started_at is not None else now
    sent = max(started, as_utc(t.updated_at)) if t.updated_at is not None else started
    d = t.device
    back = back_online_at(db, d, started)
    if back is not None:
        plan = ((t.job.params or {}).get("wake") or {}).get(str(d.id)) or {}
        if plan.get("was_awake"):
            line = "It was already awake: monitoring saw it online when the wake-up was sent, so it never slept"
            return TargetOutcome("ok", output=_with(t.output, line))
        secs = max(0, int((back - started).total_seconds()))
        return TargetOutcome("ok", output=_with(t.output, f"Woke up: online again about {secs} s after the wake-up"))
    if now - sent < timedelta(seconds=wake.WATCH_SECONDS):
        return None
    r = wake.readiness(d, wake.PeerIndex(db))
    if r is None or r.state == "yes":
        why = (
            "its wake settings look right, so the BIOS may have wake-on-LAN off, the PC may be fully off or in "
            "hibernate, or the packet didn't reach its network"
        )
    else:
        why = r.reason
    reason = f"Didn't wake in {wake.WATCH_SECONDS // 60} minutes: {why}"
    return TargetOutcome("failed", reason[:255], output=_with(t.output, reason))


def _run_fix_wake(ctx: JobContext) -> TargetOutcome:
    """Fix wake settings: one SYSTEM script on the PC (app/wake.py FIX_SCRIPT); its answer line says what changed."""
    try:
        script = wake.fix_script(
            str(ctx.params.get("mac") or ""),
            fast_startup_off=bool(ctx.params.get("fast_startup_off")),
            hibernate_after_off=bool(ctx.params.get("hibernate_after_off")),
        )
    except ValueError:
        return TargetOutcome("failed", "Orbit doesn't know this PC's wired network card (its MAC) yet")
    result = ctx.mesh.run_command(ctx.node_id, script, timeout_seconds=FIX_TIMEOUT)
    fix = wake.parse_fix(result.output)
    if not fix.found:
        return TargetOutcome(
            "failed", result.error or "The PC did not report what it changed", output=clip(result.output)
        )
    text = wake.fix_summary(fix)
    if fix.failed:
        return TargetOutcome("failed", ("Could not change: " + "; ".join(fix.failed))[:255], output=text)
    return TargetOutcome("ok", output=text, exit_code=0)


def _run_cancel(ctx: JobContext) -> TargetOutcome:
    linux = ctx.os_family == "linux"
    if linux:
        result = ctx.mesh.run_command(ctx.node_id, LINUX_CANCEL_SCRIPT, shell="bash", timeout_seconds=COMMAND_TIMEOUT)
    else:
        result = ctx.mesh.run_command(ctx.node_id, CANCEL_SCRIPT, timeout_seconds=COMMAND_TIMEOUT)
    code = _exit_code(result)
    if code is None:
        return TargetOutcome("failed", result.error or "The PC did not run the cancel command")
    if code == 0:
        return TargetOutcome("ok", output="Pending restart or shutdown cancelled", exit_code=0)
    if code == ERROR_NO_SHUTDOWN_IN_PROGRESS:
        return TargetOutcome("ok", output="Nothing to cancel", exit_code=code)
    system = "Linux" if linux else "Windows"
    return TargetOutcome(
        "failed", f"{system} refused the cancel command (exit code {code})", output=clip(result.output), exit_code=code
    )


register("power.restart", Handler(run=_run_switch))
register("power.shutdown", Handler(run=_run_switch))
register("power.sleep", Handler(run=_run_sleep))
register(
    "power.wake",
    Handler(
        run=_run_wake,
        needs_online=False,
        timeout_seconds=wake.WATCH_SECONDS + 300,  # the senders' scripts, then the wait; the watch ends it first
        extra={"watch": _watch_wake},
    ),
)
register("power.cancel", Handler(run=_run_cancel))
register("power.fix_wake", Handler(run=_run_fix_wake, timeout_seconds=FIX_TIMEOUT + 60))


# ---- facts for the guard rules ---------------------------------------------------------------------------------


@dataclass
class Presence:
    """Who is logged in on one device now. count None: no fresh data (agent silent, device off)."""

    count: int | None = None
    remote: int = 0  # sessions opened from another machine (Remote Desktop, they carry a client name)
    users: list[str] = field(default_factory=list)
    remote_from: str | None = None  # the client PC of the first Remote Desktop session


def presence(db: Session, provider: Provider | None, devices: list[Device]) -> dict[int, Presence]:
    """Logged-in users per device: the agent's fresh orbit.users data, else the device's open RDP sessions."""
    live: dict[int, Any] = {}
    if provider is not None and devices:
        try:
            live = provider.users(devices)
        except Exception:  # the guard must still answer: unknown users make RDP hosts busy, PCs get the warning
            log.exception("reading logged-in users failed")
    missing = [d.id for d in devices if d.id not in live]
    rows: dict[int, list[RdpSession]] = {}
    for i in range(0, len(missing), 500):
        for r in db.scalars(
            select(RdpSession).where(RdpSession.server_id.in_(missing[i : i + 500]), RdpSession.ended_at.is_(None))
        ):
            rows.setdefault(r.server_id, []).append(r)
    out: dict[int, Presence] = {}
    for d in devices:
        sessions: list[tuple[str, str | None]]
        if d.id in live:
            sessions = [(u.username, u.client_name) for u in live[d.id].users]
        elif d.id in rows:
            sessions = [(r.username, r.client_name) for r in rows[d.id]]
        else:
            out[d.id] = Presence()
            continue
        remote = [(c or "").strip() for _, c in sessions if (c or "").strip()]
        out[d.id] = Presence(
            count=len(sessions),
            remote=len(remote),
            users=[u for u, _ in sessions],
            remote_from=remote[0] if remote else None,
        )
    return out


def busy_reason(d: Device, p: Presence) -> str | None:
    """Rule 2: users logged in who aren't one person alone at the console."""
    host = HOST_LABEL.get(d.type)
    if p.count is None:
        return f"No fresh data on who is logged in ({host})" if host else None
    if p.count == 0 or (p.count == 1 and p.remote == 0):
        return None
    base = "1 user is logged in" if p.count == 1 else f"{p.count} users are logged in"
    if host:
        return f"{base} ({host})"
    how = "SSH" if is_linux(d) else "Remote Desktop"  # a Linux device's remote sessions are SSH
    if p.remote == 1 and p.remote_from:
        return f"{base} ({how} from {p.remote_from})"
    if p.remote:
        return f"{base} ({p.remote} by {how})"
    return base


def market_open_now(db: Session, now: datetime) -> tuple[list[str], str] | None:
    """The segments the office trades that are open now, and when the last of them closes ("23:30"); None when all
    are closed. A trading line's own market hours apply to each segment it carries, else the segment's default."""
    sessions: list[tuple[str, mhours.MarketHours]] = []
    for ln in db.scalars(select(Line).where(Line.kind == exl.KIND)):
        segs = exl.segments(ln) or ["other"]
        own = mhours.effective(segs, ln.market_hours) if ln.market_hours else None
        sessions.extend((s, own or mhours.default_for(s)) for s in segs)
    if not sessions:
        # No trading line entered yet: every segment, so a trading PC is safe until the MCX evening session ends.
        sessions = [(s, mhours.default_for(s)) for s in exl.SEGMENTS]
    today = now.astimezone(mhours.IST).date()
    open_now = [(s, mhours.close_on(mh, today)) for s, mh in sessions if mhours.is_open(mh, now)]
    if not open_now:
        return None
    end = max(e for _, e in open_now)
    names = {s for s, e in open_now if e == end}
    order = [*exl.SEGMENTS, "other"]
    return [s for s in order if s in names], end


def recently_off(db: Session, device_ids: list[int], now: datetime) -> set[int]:
    """Devices Orbit put to sleep or shut down in the last RECENT_OFF, with no successful wake-up since."""
    if not device_ids:
        return set()
    since = now - RECENT_OFF
    last: dict[int, tuple[datetime, str]] = {}
    for i in range(0, len(device_ids), 500):
        rows = db.execute(
            select(ControlJobTarget.device_id, ControlJobTarget.started_at, ControlJob.kind)
            .join(ControlJob, ControlJob.id == ControlJobTarget.job_id)
            .where(
                ControlJobTarget.device_id.in_(device_ids[i : i + 500]),
                ControlJob.kind.in_((*OFF_KINDS, "power.wake")),
                ControlJobTarget.status.in_(("ok", "running")),
                ControlJobTarget.started_at >= since,
            )
        ).all()
        for device_id, started_at, kind in rows:
            at = as_utc(started_at)
            if device_id not in last or at > last[device_id][0]:
                last[device_id] = (at, kind)
    return {did for did, (_at, kind) in last.items() if kind in OFF_KINDS}


def on_trading_network(d: Device, index: NetIndex) -> bool:
    """A trading PC for the market-hours rules (power, Windows updates, Phase 3's change window): its device category
    is "protected during market hours" (Device.trading_pc), or it has an address in a trading network. Every
    market-hours rule asks this one function."""
    if d.trading_pc:
        return True
    for ip in device_ips(d):
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            continue
        if index.purpose_of(ip) == "trading":
            return True
    return False


def _names(values: list[str], limit: int = 3) -> str:
    more = len(values) - limit
    return ", ".join(values[:limit]) + (f" and {more} more" if more > 0 else "")


class PowerCheck:
    """The guard rules for a set of devices at one moment. The facts (logged-in users, networks, market hours,
    MeshCentral online state) are read once."""

    def __init__(
        self, db: Session, devices: Iterable[Device], *, provider: Provider | None, now: datetime | None = None
    ) -> None:
        self.now = now or utcnow()
        self.devices = list(devices)
        self.presence = presence(db, provider, self.devices)
        self.index = load_index(db)
        self.market = market_open_now(db, self.now) if get_setting(db, "power.market_hours_guard") else None
        nodes = [d.mesh_node_id for d in self.devices if d.mesh_node_id]
        self.mesh_online: dict[str, bool] = {}
        for i in range(0, len(nodes), 500):
            for n in db.scalars(select(MeshNode).where(MeshNode.node_id.in_(nodes[i : i + 500]))):
                self.mesh_online[n.node_id] = n.online
        self.recent_off = recently_off(db, [d.id for d in self.devices], self.now)

    def market_refusal(self, d: Device) -> str | None:
        """Rule 3: a trading PC or server while the market is open."""
        if self.market is not None and on_trading_network(d, self.index):
            segs, end = self.market
            what = "Trading server" if d.type in ("server", "rdp_server") else "Trading PC"
            return f"{what} during market hours ({', '.join(segs)} open until {end})"
        return None

    def refusal(self, d: Device, action: str) -> str | None:
        """Why the guard rules refuse this action on this device (None: allowed, with the warning)."""
        if action not in GUARDED:
            return None
        if d.power_protect:
            return PROTECTED
        busy = busy_reason(d, self.presence.get(d.id, Presence()))
        if busy:
            return busy
        return self.market_refusal(d)

    def online(self, d: Device) -> bool | None:
        """True / False when MeshCentral and the monitoring agree; None when unknown or they disagree."""
        node = self.mesh_online.get(d.mesh_node_id) if d.mesh_node_id else None
        if node is True:
            return True
        if node is False and d.last_online_state == "offline":
            return False
        return None

    def state_skip(self, d: Device, action: str) -> str | None:
        """Nothing to do: a PC that is off (except for wake), or one that is on (for wake). A PC Orbit put to sleep or
        shut down in the last RECENT_OFF is never "Already on": MeshCentral may not have noticed yet. The same when the
        agent's latest power report says it went to sleep after its last sign of life, or monitoring says it's
        offline."""
        online = self.online(d)
        if action == "wake":
            if online is not True or d.id in self.recent_off:
                return None
            if wake.slept_after_last_sign(d) or d.last_online_state == "offline":
                return None
            return ALREADY_ON
        return IS_OFF if online is False else None

    def seen_awake(self, d: Device) -> bool:
        """Monitoring saw the PC online in the last 5 minutes and nothing says it slept since."""
        if d.last_online_state != "online" or d.last_seen_at is None or d.id in self.recent_off:
            return False
        return self.now - as_utc(d.last_seen_at) < timedelta(minutes=5) and not wake.slept_after_last_sign(d)

    def user_skip(self, d: Device) -> str | None:
        """Schedules with skip_if_user_active: someone is logged in (at the console too)."""
        p = self.presence.get(d.id)
        if p is None or not p.count:
            return None
        return f"Someone is logged in ({_names(p.users)})"


def check_force(user: User | None, force: bool) -> None:
    """A staff user (or a schedule) can't force a power action: 403."""
    if force and (user is None or user.role != "super_admin"):
        raise forbidden(FORCE_DENIED)


def power_refusals(
    db: Session,
    devices: Iterable[Device],
    action: str,
    *,
    forced: bool,
    user: User | None,
    provider: Provider | None = None,
    now: datetime | None = None,
    check: PowerCheck | None = None,
) -> dict[int, str]:
    """device id -> plain-English reason for the devices the guard rules refuse. A super admin's force refuses
    nothing; anybody else's force is a 403. Wake and cancel are never refused."""
    check_force(user, forced)
    if forced or action not in GUARDED:
        return {}
    devices = list(devices)
    check = check or PowerCheck(db, devices, provider=provider, now=now)
    out: dict[int, str] = {}
    for d in devices:
        reason = check.refusal(d, action)
        if reason:
            out[d.id] = reason
    return out


def _retry_check(
    db: Session, job: Any, devices: list[Device], user: User | None, *, provider: Provider | None = None
) -> dict[int, str]:
    """Retry of a power job (Jobs page): the guard rules run again, because users may have logged in or the market
    may have opened since. A force carries over only for a super admin."""
    forced = bool(job.forced) and user is not None and user.role == "super_admin"
    return power_refusals(db, devices, job.kind.split(".", 1)[1], forced=forced, user=user, provider=provider)


def fix_wake_refusal(d: Device, check: PowerCheck) -> str | None:
    """Fix wake settings restarts the network card (a few seconds without network): refused on a trading PC or server
    while the market is open (the market-hours rule; power.market_hours_guard switches it off too). Never forced."""
    why = check.market_refusal(d)
    return f"{why}: changing its network card drops the network for a few seconds" if why else None


def fix_wake_users(d: Device, p: Presence) -> str | None:
    """Fix wake settings restarts the network card, which drops the sessions of everyone signed in (RDP users on a
    server or shared PC included): the sentence the caller must tick (None: nobody is signed in)."""
    if p.count is None:
        host = HOST_LABEL.get(d.type)
        return (
            f"Orbit has no fresh data on who is signed in ({host}); their sessions may drop for a few seconds"
            if host
            else None
        )
    if p.count == 0:
        return None
    who = "1 person is signed in" if p.count == 1 else f"{p.count} people are signed in"
    return f"{who}; their session will drop for a few seconds"


def _retry_fix(
    db: Session, job: Any, devices: list[Device], user: User | None, *, provider: Provider | None = None
) -> dict[int, str]:
    """Retry of "Fix wake settings": the right to change devices (devices.manage), the market-hours rule again, and
    nobody signed in (the tick for signed-in users is only given on the device page)."""
    if user is None or not has_permission(user, "devices.manage"):
        raise forbidden("Missing permission: devices.manage")
    check = PowerCheck(db, devices, provider=provider)
    out: dict[int, str] = {}
    for d in devices:
        why = fix_wake_refusal(d, check) or fix_wake_users(d, check.presence.get(d.id, Presence()))
        if why:
            out[d.id] = why
    return out


def plan_wake(devices: list[Device], check: PowerCheck, peers: wake.PeerIndex) -> dict[int, dict[str, Any]]:
    """The wake plans of these PCs (wake.wake_plans) and, for each, whether monitoring saw it awake just now."""
    plans = wake.wake_plans(devices, peers)
    for d in devices:
        plans[d.id]["was_awake"] = check.seen_awake(d)
    return plans


def _retry_wake_params(db: Session, job: Any, devices: list[Device]) -> dict[str, Any]:
    """Retry of a Wake: the senders are chosen again (who is online has changed since the first try)."""
    check = PowerCheck(db, devices, provider=None)
    plans = plan_wake(devices, check, wake.PeerIndex(db))
    return {"wake": {str(i): p for i, p in plans.items()}}


# The Jobs page's "Retry failed / expired" (routers/jobs.py): guarded kinds re-check their rules, and a retried
# power job expires as quickly as a new one (a PC that is off now must not switch later).
for _kind in ("power.restart", "power.shutdown", "power.sleep", "power.wake", "power.cancel"):
    HANDLERS[_kind].extra["retry"] = _retry_check if _kind.split(".", 1)[1] in GUARDED else True
    HANDLERS[_kind].extra["expires_in"] = ACTION_EXPIRES
HANDLERS["power.wake"].extra["retry_params"] = _retry_wake_params
HANDLERS["power.fix_wake"].extra["retry"] = _retry_fix
HANDLERS["power.fix_wake"].extra["expires_in"] = ACTION_EXPIRES


def default_warn_minutes(db: Session) -> int:
    try:
        return max(0, min(MAX_WARN_MINUTES, int(get_setting(db, "power.warn_minutes") or 0)))
    except (TypeError, ValueError):
        return 0


def job_title(action: str, devices: list[Device], warn: int) -> str:
    target = devices[0].hostname if len(devices) == 1 else f"{len(devices)} devices"
    if action in ("restart", "shutdown") and warn > 0:
        return f"{LABEL[action]} {target} ({warn} min warning)"
    if action == "cancel":
        return f"Cancel pending restart or shutdown on {target}"
    return f"{LABEL[action]} {target}"


# ---- schedules ---------------------------------------------------------------------------------------------------


def day_key(day: date) -> str:
    return DAY_KEYS[day.weekday()]


def slot_on(s: PowerSchedule, day: date) -> datetime | None:
    """The schedule's time on that IST day (aware), or None when it doesn't run that weekday."""
    if day_key(day) not in (s.days or []):
        return None
    try:
        t = mhours.parse_hhmm(s.time_ist)
    except ValueError:
        return None
    return datetime.combine(day, t, mhours.IST)


def ran_on(s: PowerSchedule, day: date) -> bool:
    return s.last_run_at is not None and as_utc(s.last_run_at).astimezone(mhours.IST).date() >= day


def due_slot(s: PowerSchedule, now: datetime) -> datetime | None:
    """The slot to run now: enabled, today's (or, just after midnight, yesterday's) time passed less than 5 minutes
    ago, not run that day, and the schedule wasn't saved after that time (a schedule saved at 21:02 for 21:00 starts
    the next day). Restarts are fine; a missed run is never made up hours late."""
    if not s.enabled:
        return None
    today = now.astimezone(mhours.IST).date()
    for day in (today, today - timedelta(days=1)):
        slot = slot_on(s, day)
        if slot is None or not (slot <= now < slot + SCHEDULE_LATE):
            continue
        if ran_on(s, day) or (s.updated_at is not None and as_utc(s.updated_at) > slot):
            return None
        return slot
    return None


def next_run(s: PowerSchedule, now: datetime) -> datetime | None:
    """When the schedule runs next (None: disabled or no days)."""
    if not s.enabled:
        return None
    today = now.astimezone(mhours.IST).date()
    for offset in range(-1, 8):
        day = today + timedelta(days=offset)
        slot = slot_on(s, day)
        if slot is None or ran_on(s, day) or slot + SCHEDULE_LATE <= now:
            continue
        if slot <= now and s.updated_at is not None and as_utc(s.updated_at) > slot:
            continue
        return slot
    return None


def schedule_devices(db: Session, s: PowerSchedule) -> tuple[list[Device], list[tuple[Device, str]]]:
    """(devices the schedule switches, devices left out with the reason). Approved agent PCs and servers of the
    target; exclusions and "never switch off" devices are left out."""
    q = (
        select(Device)
        .options(joinedload(Device.room).joinedload(Room.branch))
        .where(Device.state == "approved", Device.type.in_(POWER_TYPES), Device.discovered_by == "agent")
    )
    ids = [int(i) for i in (s.target_ids or [])]
    if s.target == "branches":
        q = q.where(Device.room_id.in_(select(Room.id).where(Room.branch_id.in_(ids))))
    elif s.target == "rooms":
        q = q.where(Device.room_id.in_(ids))
    elif s.target == "devices":
        q = q.where(Device.id.in_(ids))
    elif s.target != "all":
        return [], []
    excluded = {int(i) for i in (s.exclude_device_ids or [])}
    included: list[Device] = []
    left_out: list[tuple[Device, str]] = []
    for d in sorted(db.scalars(q).unique().all(), key=lambda x: (x.hostname.lower(), x.id)):
        if d.id in excluded:
            left_out.append((d, EXCLUDED))
        elif d.power_protect:
            left_out.append((d, PROTECTED))
        else:
            included.append(d)
    return included, left_out


@dataclass
class SchedulePlan:
    devices: list[Device]  # every device of the job (refused and skipped ones too)
    refused: dict[int, str]
    skipped: dict[int, str]
    left_out: list[tuple[Device, str]]
    as_of: datetime

    @property
    def switched(self) -> list[Device]:
        return [d for d in self.devices if d.id not in self.refused and d.id not in self.skipped]


def plan_schedule(
    db: Session, s: PowerSchedule, provider: Provider | None, now: datetime | None = None
) -> SchedulePlan:
    """What the schedule does now: the guard rules (never forced), then devices that are off, have no
    remote-control link, or (skip_if_user_active) have someone logged in are skipped."""
    devices, left_out = schedule_devices(db, s)
    check = PowerCheck(db, devices, provider=provider, now=now)
    refused: dict[int, str] = {}
    skipped: dict[int, str] = {}
    for d in devices:
        reason = check.refusal(d, s.action)
        if reason:
            refused[d.id] = reason
            continue
        skip = check.state_skip(d, s.action) or (None if d.mesh_node_id else NO_MESH_LINK)
        if skip is None and s.skip_if_user_active:
            skip = check.user_skip(d)
        if skip:
            skipped[d.id] = skip
    return SchedulePlan(devices, refused, skipped, left_out, check.now)


def schedule_title(s: PowerSchedule, count: int, manual: bool = False) -> str:
    verb = "Restart" if s.action == "restart" else "Shut down"
    what = "1 device" if count == 1 else f"{count} devices"
    return f"{s.name}: {verb} {what}" + (" (run now)" if manual else "")


def start_schedule(
    db: Session,
    s: PowerSchedule,
    plan: SchedulePlan,
    *,
    user: User | None,
    manual: bool = False,
) -> ControlJob:
    """The control job of one schedule run (not committed)."""
    return create_job(
        db,
        kind=f"power.{s.action}",
        title=schedule_title(s, len(plan.devices), manual),
        devices=plan.devices,
        user=user,
        created_by=None if user is not None else f"Schedule: {s.name}",
        params={"action": s.action, "warn_minutes": max(0, min(MAX_WARN_MINUTES, s.warn_minutes or 0))},
        expires_in=ACTION_EXPIRES,
        schedule_id=s.id,
        refused=plan.refused,
        skipped=plan.skipped,
        commit=False,
    )


def run_due_schedules(db: Session, provider: Provider | None, now: datetime | None = None) -> list[int]:
    """Starts every schedule that is due now. Returns the new job ids. Each run is claimed with one UPDATE (the
    day's run is taken only once, also with several workers), then its job is made."""
    now = now or utcnow()
    started: list[int] = []
    for s in db.scalars(select(PowerSchedule).where(PowerSchedule.enabled.is_(True)).order_by(PowerSchedule.id)).all():
        slot = due_slot(s, now)
        if slot is None:
            continue
        day_start = datetime.combine(slot.astimezone(mhours.IST).date(), datetime.min.time(), mhours.IST)
        claimed = db.execute(
            update(PowerSchedule)
            .where(
                PowerSchedule.id == s.id,
                or_(PowerSchedule.last_run_at.is_(None), PowerSchedule.last_run_at < day_start),
            )
            .values(last_run_at=now)
            .execution_options(synchronize_session=False)
        )
        db.commit()
        if getattr(claimed, "rowcount", 0) != 1:
            continue
        db.refresh(s)
        try:
            plan = plan_schedule(db, s, provider, now)
            job = start_schedule(db, s, plan, user=None)
            db.add(
                AuditLog(
                    user_id=None,
                    username=f"Schedule: {s.name}"[:64],
                    action="power.schedule_run",
                    target_type="power_schedule",
                    target_id=s.id,
                    detail={
                        "job_id": job.id,
                        "action": s.action,
                        "devices": len(plan.devices),
                        "switched": len(plan.switched),
                        "refused": len(plan.refused),
                        "skipped": len(plan.skipped),
                        "left_out": len(plan.left_out),
                    },
                    ip="",
                )
            )
            db.commit()
            started.append(job.id)
            log.info("power schedule %s (%s) started job %s", s.id, s.name, job.id)
        except Exception:
            db.rollback()
            log.exception("power schedule %s failed to start", s.id)
    return started


async def schedule_loop(
    factory: sessionmaker[Session],
    runner: JobRunner,
    settings: Settings,
    stop: asyncio.Event,
    provider: Provider | None = None,
) -> None:
    """Checks the power schedules every 30 seconds and makes a control job when one is due (the job runner then
    runs it). `provider` gives the logged-in users; without it one is built from the settings when first needed."""
    cache: dict[str, Provider] = {}

    def get_provider() -> Provider:
        if provider is not None:
            return provider
        if "p" not in cache:
            from .providers import build_provider

            cache["p"] = build_provider(settings)
        return cache["p"]

    def run_once() -> None:
        with factory() as db:
            now = utcnow()
            due = [
                s for s in db.scalars(select(PowerSchedule).where(PowerSchedule.enabled.is_(True))) if due_slot(s, now)
            ]
            if due:
                run_due_schedules(db, get_provider(), now)

    while not stop.is_set():
        try:
            await asyncio.to_thread(run_once)
        except Exception:
            log.exception("power schedule round failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=SCHEDULE_CHECK_SECONDS)
