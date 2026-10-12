"""Power (req 21, 28): restart, shut down, sleep, wake-on-LAN and scheduled shutdown, with the guard rules
(users logged in on RDP hosts, trading PCs in market hours, "never switch off" devices).

Every action becomes a control job (app/jobs.py), one target per device:
- power.restart / power.shutdown: with a warning (warn_minutes > 0) Orbit runs `shutdown.exe /r|/s /t <seconds>` as
  SYSTEM, so Windows shows every logged-in user its own countdown with Orbit's message; without one, MeshCentral's
  power action switches the PC at once.
- power.sleep: MeshCentral's sleep action (no warning: nothing is lost).
- power.wake: MeshCentral asks other online agents in the same network to send the wake-on-LAN packet. It works only
  where the PC's BIOS and network card allow it; the job says "Wake-up sent" and the PC's state shows later.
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
from .app_settings import get_setting
from .config import Settings
from .errors import forbidden
from .jobs import HANDLERS, Handler, JobContext, JobRunner, TargetOutcome, clip, create_job, register
from .linux import is_linux
from .mesh import CommandResult
from .models import AuditLog, ControlJob, Device, Line, MeshNode, PowerSchedule, RdpSession, Room, User
from .net_purpose import NetIndex, device_ips, load_index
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

LABEL = {
    "restart": "Restart",
    "shutdown": "Shut down",
    "sleep": "Sleep",
    "wake": "Wake",
    "cancel": "Cancel pending restart or shutdown",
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


def _run_wake(ctx: JobContext) -> TargetOutcome:
    ctx.mesh.wake([ctx.node_id])
    return TargetOutcome("ok", output="Wake-up sent (the PC shows as online once it has started)")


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
register("power.wake", Handler(run=_run_wake, needs_online=False))
register("power.cancel", Handler(run=_run_cancel))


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

    def refusal(self, d: Device, action: str) -> str | None:
        """Why the guard rules refuse this action on this device (None: allowed, with the warning)."""
        if action not in GUARDED:
            return None
        if d.power_protect:
            return PROTECTED
        busy = busy_reason(d, self.presence.get(d.id, Presence()))
        if busy:
            return busy
        if self.market is not None and on_trading_network(d, self.index):
            segs, end = self.market
            what = "Trading server" if d.type in ("server", "rdp_server") else "Trading PC"
            return f"{what} during market hours ({', '.join(segs)} open until {end})"
        return None

    def online(self, d: Device) -> bool | None:
        """True / False when MeshCentral and the monitoring agree; None when unknown or they disagree."""
        node = self.mesh_online.get(d.mesh_node_id) if d.mesh_node_id else None
        if node is True:
            return True
        if node is False and d.last_online_state == "offline":
            return False
        return None

    def state_skip(self, d: Device, action: str) -> str | None:
        """Nothing to do: a PC that is off (except for wake), or one that is on (for wake)."""
        online = self.online(d)
        if action == "wake":
            return ALREADY_ON if online is True else None
        return IS_OFF if online is False else None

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


# The Jobs page's "Retry failed / expired" (routers/jobs.py): guarded kinds re-check their rules, and a retried
# power job expires as quickly as a new one (a PC that is off now must not switch later).
for _kind in ("power.restart", "power.shutdown", "power.sleep", "power.wake", "power.cancel"):
    HANDLERS[_kind].extra["retry"] = _retry_check if _kind.split(".", 1)[1] in GUARDED else True
    HANDLERS[_kind].extra["expires_in"] = ACTION_EXPIRES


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
