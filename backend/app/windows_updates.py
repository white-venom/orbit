"""Windows Update install (Phase 2b step L): install the pending updates on a group of PCs, as a job with a result per
PC. It never restarts a PC by itself.

Job kind "windows.update", one target per PC. On each PC a PowerShell script runs as SYSTEM through MeshCentral and
uses the Windows Update Agent (COM object Microsoft.Update.Session):
1. search "IsInstalled=0 and Type='Software' and IsHidden=0" (no drivers, nothing hidden by an admin);
2. leave out feature upgrades (a new Windows version: several GB and a long restart) and updates that need someone at
   the PC; with scope "security" also everything that isn't a security, critical or antivirus definition update;
3. accept the licence terms, download, install, and print one line per update plus a result line
   (ORBIT-WU|<installed|failed|skipped>|<KB>|<title>|<error>, ORBIT-WU-RESULT|<done|none|failed>|...).
Result per PC: every update installed -> ok; some failed -> failed "2 of 5 updates failed"; nothing to install ->
skipped "No pending updates". When Windows needs a restart the reason ends with RESTART_SUFFIX.

Guard rules (also on "Retry" from the Jobs page): a PC or server with an address on a trading network is refused while
a segment the office trades is open (the same market-hours rule and wording as power.py), unless a super admin forces
it. The job keeps a snapshot of the trading PCs and market sessions, so a PC that was off and comes back during
market hours is refused then too (updates.market_hours_guard = False turns the rule off).

"Restart after install": when a PC finished needing a restart, restart_followups() makes one power.restart job per
update job for those PCs through the power rules (a warning to the user, never forced: "never switch off", people on
an RDP server, trading PCs in market hours are refused). It runs from restart_followup_loop, every minute.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import exchange_lines as exl
from . import market_hours as mhours
from . import power
from .app_settings import get_setting
from .errors import ApiError, forbidden
from .jobs import Handler, JobContext, TargetOutcome, create_job, register
from .mesh import CommandResult
from .models import AuditLog, ControlJob, Device, Line, User
from .net_purpose import load_index
from .permissions import has_permission
from .providers.base import Provider
from .timeutil import as_utc, utcnow

log = logging.getLogger("orbit.windows_updates")

KIND = "windows.update"
UpdateScope = Literal["all", "security"]
INSTALL_TIMEOUT = 2 * 3600  # seconds: search + download + install on a slow PC
RESULT_PREFIX = "ORBIT-WU-RESULT|"
LINE_PREFIX = "ORBIT-WU|"
RESTART_SUFFIX = "a restart is needed to finish"
FORCE_DENIED = "Only a super admin can force a Windows Update install during market hours"
RESTART_NEEDS_POWER = "Restart after install needs the right to restart PCs (power.control)"
FOLLOWUP_WINDOW = timedelta(hours=1)  # a PC that finished longer ago than this is never restarted by the follow-up
FOLLOWUP_SECONDS = 60
GUARD_SETTING = "updates.market_hours_guard"

# Windows Update category ids (CategoryID, the same in every language).
SECURITY_CATEGORIES = {
    "0fa1201d-4330-4fa8-8ae9-b877473b6441": "Security Updates",
    "e6cf1350-c01b-414d-a61f-263d14d133b4": "Critical Updates",
    "e0789628-ce08-4437-be74-2495b842f43b": "Definition Updates",
}
UPGRADES_CATEGORY = "3689bdc8-b205-4af4-8d4b-a63924c5e9d5"

# Common Windows Update errors in plain English.
WU_ERRORS = {
    0x8024402C: "the PC can't reach Windows Update (no internet, or a proxy blocks it)",
    0x80072EE2: "the connection to Windows Update timed out",
    0x80072EFD: "the PC can't reach Windows Update",
    0x80072EE7: "the PC can't find the Windows Update server (DNS)",
    0x8024401C: "the connection to Windows Update timed out",
    0x80244022: "the Windows Update server is busy; try again later",
    0x80070422: "the Windows Update service is turned off on this PC",
    0x8024001E: "the Windows Update service stopped while working",
    0x8024002E: "Windows Update is turned off by a policy on this PC",
    0x80240016: "another install is already running on this PC",
    0x80070643: "an update's installer failed (often .NET or Defender); Windows retries it later",
    0x800F0922: "the update could not be installed (the system reserved partition may be full)",
    0x80070070: "the disk is full",
}

SCOPE_LABEL = {"all": "all pending updates", "security": "security, critical and antivirus definition updates only"}


# ---- market hours ------------------------------------------------------------------------------------------------


def market_sessions(db: Session) -> list[tuple[str, mhours.MarketHours]]:
    """The segments the office trades with their hours (a trading line's own hours, else the segment's default; every
    segment when no trading line is entered, so MCX's evening session counts). Same rule as power.market_open_now."""
    sessions: list[tuple[str, mhours.MarketHours]] = []
    for ln in db.scalars(select(Line).where(Line.kind == exl.KIND)):
        segs = exl.segments(ln) or ["other"]
        own = mhours.effective(segs, ln.market_hours) if ln.market_hours else None
        sessions.extend((s, own or mhours.default_for(s)) for s in segs)
    return sessions or [(s, mhours.default_for(s)) for s in exl.SEGMENTS]


def open_now(sessions: list[tuple[str, mhours.MarketHours]], now: datetime) -> tuple[list[str], str] | None:
    """The open segments and the latest close ("23:30"), or None when every segment is closed."""
    today = now.astimezone(mhours.IST).date()
    opened = [(s, mhours.close_on(mh, today)) for s, mh in sessions if mhours.is_open(mh, now)]
    if not opened:
        return None
    end = max(e for _, e in opened)
    names = {s for s, e in opened if e == end}
    return [s for s in [*exl.SEGMENTS, "other"] if s in names], end


def refusal_text(d_type: str, market: tuple[list[str], str]) -> str:
    segs, end = market
    what = "Trading server" if d_type in ("server", "rdp_server") else "Trading PC"
    return f"{what} during market hours ({', '.join(segs)} open until {end})"


def trading_ids(db: Session, devices: list[Device]) -> list[int]:
    index = load_index(db)
    return [d.id for d in devices if power.on_trading_network(d, index)]


def check_force(user: User | None, force: bool) -> None:
    if force and (user is None or user.role != "super_admin"):
        raise forbidden(FORCE_DENIED)


def guard_snapshot(db: Session, devices: list[Device]) -> dict[str, Any] | None:
    """What the handler needs to re-check the market-hours rule on the PC's turn: the trading devices and the market
    sessions. None when the rule is off."""
    if not get_setting(db, GUARD_SETTING):
        return None
    return {
        "trading_ids": trading_ids(db, devices),
        "sessions": [{"segment": s, **mh.as_dict()} for s, mh in market_sessions(db)],
    }


def refusals(
    db: Session, devices: list[Device], *, forced: bool, user: User | None, now: datetime | None = None
) -> dict[int, str]:
    """device id -> reason for the devices the market-hours rule refuses now. A super admin's force refuses nothing;
    anybody else's force is a 403."""
    check_force(user, forced)
    if forced or not get_setting(db, GUARD_SETTING):
        return {}
    market = open_now(market_sessions(db), now or utcnow())
    if market is None:
        return {}
    trading = set(trading_ids(db, devices))
    return {d.id: refusal_text(d.type, market) for d in devices if d.id in trading}


def _snapshot_refusal(ctx: JobContext, now: datetime) -> str | None:
    guard = ctx.params.get("guard")
    if ctx.forced or not isinstance(guard, dict) or ctx.device_id not in set(guard.get("trading_ids") or []):
        return None
    sessions: list[tuple[str, mhours.MarketHours]] = []
    for s in guard.get("sessions") or []:
        try:
            sessions.append((str(s.get("segment") or "other"), mhours.validate(s)))
        except (ValueError, TypeError, AttributeError):
            continue
    market = open_now(sessions, now) if sessions else None
    return refusal_text(ctx.device_type, market) if market else None


# ---- the script ----------------------------------------------------------------------------------------------------

UPDATE_TEMPLATE = r"""# Orbit: install pending Windows updates (as SYSTEM, through MeshCentral). Never restarts the PC.
$ErrorActionPreference = 'Stop'
$SecurityOnly = __SECURITY_ONLY__
$Wanted = @(__CATEGORIES__)
$Upgrades = '__UPGRADES__'

function Out-Line([string]$Text) { [Console]::Out.WriteLine($Text) }
function Clean([string]$Text) { return (($Text -replace '[\r\n|]+', ' ').Trim()) }
function Get-Kb($Update) {
    $ids = @($Update.KBArticleIDs | ForEach-Object { 'KB' + $_ })
    if ($ids.Count -gt 0) { return ($ids -join ',') }
    return '-'
}
function Get-Hex($Code) { return ('0x{0:X8}' -f ([int64]$Code -band 0xFFFFFFFF)) }

function Install-OrbitUpdates {
    $session = New-Object -ComObject Microsoft.Update.Session
    $session.ClientApplicationID = 'Orbit'
    $searcher = $session.CreateUpdateSearcher()
    $found = $searcher.Search("IsInstalled=0 and Type='Software' and IsHidden=0")
    $list = New-Object -ComObject Microsoft.Update.UpdateColl
    $left = 0
    foreach ($u in @($found.Updates)) {
        $cats = @($u.Categories | ForEach-Object { ([string]$_.CategoryID).ToLowerInvariant() })
        if ($cats -contains $Upgrades) { $left++; continue }
        if ($SecurityOnly -and @($cats | Where-Object { $Wanted -contains $_ }).Count -eq 0) { $left++; continue }
        if ($u.InstallationBehavior.CanRequestUserInput) {
            Out-Line ('ORBIT-WU|skipped|' + (Get-Kb $u) + '|' + (Clean $u.Title) + '|needs someone at the PC')
            $left++
            continue
        }
        if (-not $u.EulaAccepted) { $u.AcceptEula() }
        [void]$list.Add($u)
    }
    $reboot = [bool](New-Object -ComObject Microsoft.Update.SystemInfo).RebootRequired
    if ($list.Count -eq 0) { return 'none', 0, 0, $left, $reboot, '' }

    $downloader = $session.CreateUpdateDownloader()
    $downloader.Updates = $list
    [void]$downloader.Download()
    $ready = New-Object -ComObject Microsoft.Update.UpdateColl
    $failed = 0
    foreach ($u in @($list)) {
        if ($u.IsDownloaded) { [void]$ready.Add($u) }
        else {
            $failed++
            Out-Line ('ORBIT-WU|failed|' + (Get-Kb $u) + '|' + (Clean $u.Title) + '|download failed')
        }
    }
    $installed = 0
    if ($ready.Count -gt 0) {
        $installer = $session.CreateUpdateInstaller()
        $installer.Updates = $ready
        $res = $installer.Install()
        for ($i = 0; $i -lt $ready.Count; $i++) {
            $u = $ready.Item($i)
            $one = $res.GetUpdateResult($i)
            if ($one.ResultCode -eq 2 -or $one.ResultCode -eq 3) {
                $installed++
                Out-Line ('ORBIT-WU|installed|' + (Get-Kb $u) + '|' + (Clean $u.Title) + '|')
            } else {
                $failed++
                Out-Line ('ORBIT-WU|failed|' + (Get-Kb $u) + '|' + (Clean $u.Title) + '|' + (Get-Hex $one.HResult))
            }
        }
        if ($res.RebootRequired) { $reboot = $true }
    }
    return 'done', $installed, $failed, $left, $reboot, ''
}

try { $r = @(Install-OrbitUpdates) }
catch {
    $code = if ($_.Exception.HResult) { Get-Hex $_.Exception.HResult } else { '' }
    $r = @('failed', 0, 0, 0, $false, ($code + ' ' + (Clean $_.Exception.Message)).Trim())
}
$restart = if ($r[4]) { '1' } else { '0' }
Out-Line ('ORBIT-WU-RESULT|' + $r[0] + '|' + $r[1] + '|' + $r[2] + '|' + $r[3] + '|' + $restart + '|' + $r[5])
"""


def update_script(scope: UpdateScope) -> str:
    """The script for one PC. Nothing in it comes from a user: only the scope (a checked value) changes."""
    cats = ", ".join(f"'{c}'" for c in SECURITY_CATEGORIES)
    return (
        UPDATE_TEMPLATE.replace("__SECURITY_ONLY__", "$true" if scope == "security" else "$false")
        .replace("__CATEGORIES__", cats)
        .replace("__UPGRADES__", UPGRADES_CATEGORY)
    )


def _error_text(raw: str) -> str:
    """ "0x8024402C Some text" -> the plain-English reason (with the code)."""
    raw = raw.strip()
    head = raw.split(" ", 1)[0]
    try:
        code = int(head, 16) if head.lower().startswith("0x") else None
    except ValueError:
        code = None
    if code is not None and code in WU_ERRORS:
        return f"Windows Update error {head.upper().replace('0X', '0x')}: {WU_ERRORS[code]}"
    return f"Windows Update error: {raw}" if raw else "Windows Update failed"


def _int(text: str) -> int:
    return int(text) if text.strip().lstrip("-").isdigit() else 0


def outcome_of(result: CommandResult) -> TargetOutcome:
    """Reads the ORBIT-WU lines: ok / failed / skipped, a readable output (summary first, one line per update)."""
    lines = (result.output or "").splitlines()
    marker = next((ln.strip() for ln in reversed(lines) if ln.strip().startswith(RESULT_PREFIX)), None)
    if marker is None:
        if result.ok and (result.output or "").startswith("(demo) "):
            return TargetOutcome("ok", None, "(demo) Windows updates installed", result.exit_code)
        return TargetOutcome(
            "failed",
            (result.error or "The update script gave no result")[:255],
            result.output or None,
            result.exit_code,
        )
    parts = [*marker[len(RESULT_PREFIX) :].split("|", 5), "", "", "", "", "", ""][:6]
    status, error = parts[0], parts[5]
    installed, failed, left = _int(parts[1]), _int(parts[2]), _int(parts[3])
    restart = parts[4] == "1"
    detail: list[str] = []
    words = {"installed": "Installed", "failed": "Failed", "skipped": "Left out"}
    for ln in lines:
        s = ln.strip()
        if not s.startswith(LINE_PREFIX):
            continue
        _, what, kb, title, err = [*s.split("|", 4), "", "", "", ""][:5]
        extra = f" ({_update_error(err)})" if err else ""
        kb_text = "" if kb in ("", "-") else f"{kb} "
        detail.append(f"{words.get(what, what.title())}: {kb_text}{title}{extra}")
    restart_text = f"; {RESTART_SUFFIX}" if restart else ""
    if status == "failed":
        reason = _error_text(error)
        return TargetOutcome("failed", (reason + restart_text)[:255], "\n".join([reason, *detail]) or None)
    if status == "none" or installed + failed == 0:
        if restart:
            reason = f"No new updates, but {RESTART_SUFFIX}"
            return TargetOutcome("ok", reason, "\n".join([reason, *detail]))
        reason = "No pending updates" + (f" ({left} left out)" if left else "")
        return TargetOutcome("skipped", reason, "\n".join([reason, *detail]))
    noun = "update" if installed == 1 else "updates"
    summary = (
        f"Installed {installed} {noun}"
        + (f", {failed} failed" if failed else "")
        + (f", {left} left out" if left else "")
    )
    summary += f"; {RESTART_SUFFIX}" if restart else "; no restart needed"
    output = "\n".join([summary, *detail])
    if failed:
        total = installed + failed
        return TargetOutcome("failed", f"{failed} of {total} updates failed{restart_text}"[:255], output)
    return TargetOutcome("ok", f"Installed; {RESTART_SUFFIX}" if restart else None, output)


def _update_error(err: str) -> str:
    """One update's error: "0x80070643: an update's installer failed…", or the text as it came."""
    try:
        code = int(err, 16) if err.lower().startswith("0x") else None
    except ValueError:
        code = None
    return f"{err}: {WU_ERRORS[code]}" if code in WU_ERRORS else err


def needs_restart(reason: str | None) -> bool:
    return bool(reason) and str(reason).endswith(RESTART_SUFFIX)


def _run(ctx: JobContext) -> TargetOutcome:
    refusal = _snapshot_refusal(ctx, utcnow())
    if refusal:
        return TargetOutcome("refused", refusal)
    scope: UpdateScope = "security" if ctx.params.get("scope") == "security" else "all"
    result = ctx.mesh.run_command(
        ctx.node_id, update_script(scope), shell="powershell", as_user=False, timeout_seconds=INSTALL_TIMEOUT
    )
    return outcome_of(result)


def _retry_check(
    db: Session, job: ControlJob, devices: list[Device], user: User | None, *, provider: Provider | None = None
) -> dict[int, str]:
    """A retry re-checks the market-hours rule now (a force carries over only for a super admin)."""
    forced = bool(job.forced) and user is not None and user.role == "super_admin"
    return refusals(db, devices, forced=forced, user=user)


register(KIND, Handler(run=_run, timeout_seconds=INSTALL_TIMEOUT + 300, extra={"retry": _retry_check}))


# ---- starting a job ------------------------------------------------------------------------------------------------


def job_title(devices: list[Device], scope: UpdateScope, restart_after: bool) -> str:
    target = devices[0].hostname if len(devices) == 1 else f"{len(devices)} devices"
    what = "Windows security updates" if scope == "security" else "Windows updates"
    return f"{what} on {target}" + (" + restart" if restart_after else "")


def job_params(db: Session, devices: list[Device], scope: UpdateScope, restart_after: bool) -> dict[str, Any]:
    return {"scope": scope, "restart_after": restart_after, "guard": guard_snapshot(db, devices)}


def audit_detail(params: dict[str, Any]) -> dict[str, Any]:
    return {"scope": params.get("scope"), "restart_after": bool(params.get("restart_after"))}


def ensure_restart_right(user: User, restart_after: bool) -> None:
    if restart_after and not has_permission(user, "power.control"):
        raise ApiError(403, "forbidden", RESTART_NEEDS_POWER)


# ---- restart after install ---------------------------------------------------------------------------------------


def _covered(db: Session, job_id: int) -> set[int]:
    """Devices that already have a follow-up restart for this update job."""
    rows = db.scalars(
        select(ControlJob).where(
            ControlJob.kind == "power.restart", ControlJob.params["after_update_job"].as_integer() == job_id
        )
    ).all()
    return {t.device_id for j in rows for t in j.targets}


def restart_followups(db: Session, provider: Provider | None, now: datetime | None = None) -> list[int]:
    """One power.restart job per update job (restart_after) for its PCs that finished needing a restart in the last
    hour and have no follow-up yet. The power rules decide (never forced); every device is audited. Returns the new
    job ids."""
    now = now or utcnow()
    started: list[int] = []
    jobs = db.scalars(
        select(ControlJob).where(ControlJob.kind == KIND, ControlJob.created_at >= now - timedelta(days=2))
    ).all()
    for job in jobs:
        if not (job.params or {}).get("restart_after"):
            continue
        ready = [
            t
            for t in job.targets
            if t.status in ("ok", "failed")
            and needs_restart(t.reason)
            and t.finished_at is not None
            and now - as_utc(t.finished_at) <= FOLLOWUP_WINDOW
        ]
        if not ready:
            continue
        covered = _covered(db, job.id)
        devices = [t.device for t in ready if t.device_id not in covered]
        if not devices:
            continue
        creator = db.get(User, job.created_by_id) if job.created_by_id else None
        check = power.PowerCheck(db, devices, provider=provider, now=now)
        refused = {d.id: r for d in devices if (r := check.refusal(d, "restart"))}
        skipped = {d.id: s for d in devices if d.id not in refused and (s := check.state_skip(d, "restart"))}
        warn = power.default_warn_minutes(db)
        target = devices[0].hostname if len(devices) == 1 else f"{len(devices)} devices"
        new = create_job(
            db,
            kind="power.restart",
            title=f"Restart after Windows updates: {target}" + (f" ({warn} min warning)" if warn else ""),
            devices=devices,
            user=creator,
            created_by=job.created_by,
            params={"action": "restart", "warn_minutes": warn, "after_update_job": job.id},
            expires_in=power.ACTION_EXPIRES,
            refused=refused,
            skipped=skipped,
            commit=False,
        )
        for d in devices:
            detail: dict[str, Any] = {
                "target": {"id": d.id, "name": d.hostname},
                "result": "refused" if d.id in refused else "ok",
                "job_id": new.id,
                "after_update_job": job.id,
                "warn_minutes": warn,
            }
            if d.id in refused:
                detail["reason"] = refused[d.id]
            if d.id in skipped:
                detail["skipped"] = skipped[d.id]
            db.add(
                AuditLog(
                    user_id=job.created_by_id,
                    username=(job.created_by or "")[:64],
                    action="power.restart",
                    target_type="device",
                    target_id=d.id,
                    detail=detail,
                    ip="",
                )
            )
        db.commit()
        started.append(new.id)
        log.info("windows update job %s: restart job %s for %s devices", job.id, new.id, len(devices))
    return started


async def restart_followup_loop(
    factory: sessionmaker[Session], provider: Provider | None, stop: asyncio.Event, interval: float = FOLLOWUP_SECONDS
) -> None:
    """Every minute: the "restart after install" follow-ups of Windows Update jobs (restart_followups)."""

    def run_once() -> None:
        with factory() as db:
            try:
                restart_followups(db, provider)
            except Exception:
                db.rollback()
                raise

    while not stop.is_set():
        try:
            await asyncio.to_thread(run_once)
        except Exception:
            log.exception("windows update restart follow-up failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=max(5.0, interval))
