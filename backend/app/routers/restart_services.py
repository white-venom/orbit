"""POST /devices/{id}/agent/restart-services (request 116): "Restart Orbit services" on a PC page, through MeshCentral
(as SYSTEM), the steps the lead ran by hand on SERVER and WIN-OBU4J742GQC on 15 Oct:

1. stop the WMI provider host (WmiPrvSE; Windows starts it again at the next WMI query): a hung one stalls the
   PC Helper's checks and the monitoring items that use WMI;
2. restart Orbit Monitor (service OrbitMonitor, or "Zabbix Agent 2" on older installs);
3. restart Orbit Remote (service key "Mesh Agent") 15 seconds later from a one-time SYSTEM task, so this command's
   own answer gets back through MeshCentral first. Its remote-control connection drops for about half a minute.
4. a monitor that is stuck for good (its process can't be ended and holds its buffer file, WIN-LPVG9A2P1IB 22 Oct):
   the side-step. The config gets its own buffer, control socket and log file (the old config is kept as
   *.before-sidestep), OrbitMonitor is disabled and a fresh monitor starts as the service "Zabbix Agent 2". The PC
   isn't restarted. Orbit then holds PC Helper updates on that PC until its next restart (app/update_hold.py).

Windows PCs with remote control online only; devices.manage + remote.control + "Confirm it's you"; audited as
agent.restart_services with what the PC said; at most once every 2 minutes per PC. Trading PCs wait for the market
close, by the same rule as agent updates (agent_updates.market_hold), since this restarts the same services."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from .. import update_hold
from ..agent_updates import market_hold
from ..control import record_control, require_device_control
from ..deps import DbDep, ScopeDep, UserDep
from ..errors import ApiError, forbidden
from ..linux import is_linux
from ..mesh import MeshError
from ..permissions import has_permission
from ..remote import mesh_link
from ..timeutil import utcnow

router = APIRouter(tags=["agent-updates"])

ACTION = "agent.restart_services"
LIMIT = (1, 120.0)  # per PC: once every 2 minutes
MARK = "ORBIT-RESTART|"
SCRIPT = r"""# Orbit: restart Orbit's services on this PC (as SYSTEM, through MeshCentral). Request 116.
$ErrorActionPreference = 'Continue'
$done = @()
$wmi = @(Get-Process -Name WmiPrvSE -ErrorAction SilentlyContinue)
foreach ($p in $wmi) { try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch {} }
$done += ('WMI helper stopped (' + $wmi.Count + ')')
# Which service runs Orbit's monitoring agent, as PC Helper picks it (ServiceGuard Get-OrbitMonitorService):
# OrbitMonitor, except a disabled OrbitMonitor next to a "Zabbix Agent 2" that isn't disabled (a rolled-back rename).
$om = Get-Service -Name 'OrbitMonitor' -ErrorAction SilentlyContinue
$zl = Get-Service -Name 'Zabbix Agent 2' -ErrorAction SilentlyContinue
$mon = $null
if ($om) {
    $mon = 'OrbitMonitor'
    if ($om.StartType -eq 'Disabled' -and $zl -and $zl.StartType -ne 'Disabled') { $mon = 'Zabbix Agent 2' }
} elseif ($zl) { $mon = 'Zabbix Agent 2' }
if ($null -eq $mon) {
    $done += 'Orbit Monitor not restarted: no monitoring service on this PC (run Orbit Setup again)'
} else {
    # An interrupted update can leave it disabled (request 140): it starts automatically again, but only when the
    # other monitoring service isn't running (never two agents sending at once).
    $other = if ($mon -eq 'OrbitMonitor') { $zl } else { $om }
    try {
        $otherRuns = [bool]($other -and $other.Status -eq 'Running')
        if ((Get-Service -Name $mon -ErrorAction Stop).StartType -eq 'Disabled' -and -not $otherRuns) {
            Set-Service -Name $mon -StartupType Automatic -ErrorAction Stop
            $done += ('Orbit Monitor set to start automatically again (' + $mon + ')')
        }
    } catch {}
    try { Restart-Service -Name $mon -Force -ErrorAction Stop; $done += ('Orbit Monitor restarted (' + $mon + ')') }
    catch {
        # A hung service that won't stop (WIN-LPVG9A2P1IB, 22 Oct 2026): end its own process, but only when that
        # process is the Zabbix agent itself (zabbix_agent2 / OrbitMonitor), then start the service again.
        $why = $_.Exception.Message
        $fixed = $false
        try {
            $q = (& sc.exe queryex $mon) -join ' '
            $m = [regex]::Match($q, '\bPID\s*:\s*(\d+)')
            if ($m.Success -and [int]$m.Groups[1].Value -gt 0) {
                $proc = Get-Process -Id ([int]$m.Groups[1].Value) -ErrorAction Stop
                if (@('zabbix_agent2', 'OrbitMonitor') -contains [string]$proc.ProcessName) {
                    Stop-Process -Id $proc.Id -Force -ErrorAction Stop
                    Start-Sleep -Seconds 3
                    # A zombie (22 Oct, WIN-LPVG9A2P1IB) survives Stop-Process and keeps its buffer file locked.
                    if (Get-Process -Id $proc.Id -ErrorAction SilentlyContinue) {
                        throw 'the process is still there after it was ended'
                    }
                    Start-Service -Name $mon -ErrorAction Stop
                    $fixed = $true
                    $done += ('Orbit Monitor was hung: its process was ended and it started again (' + $mon + ')')
                }
            }
        } catch { $why = $why + ' / ' + $_.Exception.Message }
        # The side-step (23 Oct): the old monitor is stuck for good (it cannot be ended and holds its buffer file), so a
        # fresh monitor starts under the service "Zabbix Agent 2" with its own buffer, control socket and log file, as
        # the lead did by hand. Only this; the PC is never restarted, the stuck process goes at the next restart.
        if (-not $fixed) {
            $left = @(Get-Process -Name 'OrbitMonitor', 'zabbix_agent2' -ErrorAction SilentlyContinue)
            $monNow = Get-Service -Name $mon -ErrorAction SilentlyContinue
            $dead = $left.Count -gt 0 -and $monNow -and $monNow.Status -ne 'Running'
            $stuck = $dead -or ($why -match 'another process')
            if ($stuck) {
                $stepped = $false
                $disabledOld = $false
                try {
                    $svc = Get-CimInstance -ClassName Win32_Service -Filter ("Name='" + $mon + "'") -ErrorAction Stop
                    $path = [string]$svc.PathName
                    $em = [regex]::Match($path, '^\s*"([^"]+\.exe)"')
                    if (-not $em.Success) { $em = [regex]::Match($path, '^\s*(\S+\.exe)') }
                    $cm = [regex]::Match($path, '-c\s+"?([^"]+?\.conf)"?')
                    if (-not $em.Success -or -not $cm.Success) { throw 'the monitor service path is not readable' }
                    $dir = Split-Path -Parent $em.Groups[1].Value
                    $agent = Join-Path $dir 'zabbix_agent2.exe'
                    $conf = $cm.Groups[1].Value
                    if (-not (Test-Path -LiteralPath $agent)) { throw 'zabbix_agent2.exe is missing here' }
                    if (-not (Test-Path -LiteralPath $conf)) { throw 'the monitor config file is missing' }
                    $text = [IO.File]::ReadAllText($conf)
                    if ($text -match 'zabbix_agent2\.buffer2\.db') { throw 'the side-step was already done on this PC' }
                    Copy-Item -LiteralPath $conf -Destination ($conf + '.before-sidestep') -Force
                    $names = @{
                        'PersistentBufferFile' = 'C:\ProgramData\Orbit\zabbix_agent2.buffer2.db'
                        'ControlSocket' = '\\.\pipe\orbit-agent2.sock'
                        'LogFile' = (Join-Path $dir 'zabbix_agent2b.log')
                    }
                    foreach ($k in $names.Keys) {
                        $line = $k + '=' + $names[$k]
                        $re = '(?m)^[ \t]*' + $k + '[ \t]*=.*$'
                        $rep = $line.Replace('$', '$$')
                        if ([regex]::IsMatch($text, $re)) { $text = [regex]::Replace($text, $re, $rep) }
                        else { $text = $text.TrimEnd() + "`r`n" + $line + "`r`n" }
                    }
                    [IO.File]::WriteAllText($conf, $text, (New-Object System.Text.UTF8Encoding($false)))
                    if ($mon -eq 'OrbitMonitor') {
                        & sc.exe config OrbitMonitor start= disabled | Out-Null
                        $disabledOld = $true
                    }
                    if (-not (Get-Service -Name 'Zabbix Agent 2' -ErrorAction SilentlyContinue)) {
                        $bin = '\"' + $agent + '\" -c \"' + $conf + '\" -f=false'
                        & sc.exe create 'Zabbix Agent 2' binPath= $bin start= auto DisplayName= 'Zabbix Agent 2' |
                            Out-Null
                    } else {
                        & sc.exe config 'Zabbix Agent 2' start= auto | Out-Null
                    }
                    Start-Service -Name 'Zabbix Agent 2' -ErrorAction Stop
                    $stepped = $true
                } catch { $why = $why + ' / side-step: ' + $_.Exception.Message }
                if ($stepped) {
                    $fixed = $true
                    $done += ('Orbit Monitor was stuck and couldn''t be ended: ' +
                        'started a fresh monitor under ''Zabbix Agent 2'' (no restart needed); ' +
                        'the stuck one goes away at the next restart')
                } elseif ($disabledOld) {
                    & sc.exe config OrbitMonitor start= auto | Out-Null
                }
            }
        }
        if (-not $fixed) { $done += ('Orbit Monitor not restarted: ' + $why) }
    }
}
try {
    $arg = '-NoProfile -NonInteractive -Command "Restart-Service -Name ''Mesh Agent'' -Force"'
    $a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg
    $t = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddSeconds(15))
    $p = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $reg = @{ TaskPath = '\Orbit\'; TaskName = 'Orbit Remote restart'; Action = $a; Trigger = $t; Principal = $p }
    Register-ScheduledTask @reg -Force | Out-Null
    $done += 'Orbit Remote restarts in 15 seconds'
} catch { $done += ('Orbit Remote restart not scheduled: ' + $_.Exception.Message) }
[Console]::Out.WriteLine('ORBIT-RESTART|' + ($done -join '; '))
"""


# Request 170 (the quick monitor restart, app/monitoring_autofix.quick_once): the same steps without Orbit Remote's
# restart, so a remote session open on the PC is never cut while Orbit brings its monitoring back.
_REMOTE_STEP = "try {\n    $arg = '-NoProfile -NonInteractive -Command \"Restart-Service -Name ''Mesh Agent'' -Force\"'"
MONITOR_SCRIPT = (
    SCRIPT[: SCRIPT.index(_REMOTE_STEP)] + "[Console]::Out.WriteLine('ORBIT-RESTART|' + ($done -join '; '))\n"
)


class RestartOut(BaseModel):
    ok: bool
    message: str  # what the PC did, in plain words


def parse(result: Any) -> tuple[bool, str]:
    line = next((ln for ln in (result.output or "").splitlines() if ln.startswith(MARK)), "")
    said = line[len(MARK) :].strip()
    if (result.output or "").startswith("(demo) "):
        return True, "(demo) Orbit services restarted"
    return bool(result.ok and said and " not " not in said), said


@router.post("/devices/{device_id}/agent/restart-services", response_model=RestartOut)
def restart_services(device_id: int, request: Request, db: DbDep, user: UserDep, scope: ScopeDep) -> RestartOut:
    if not has_permission(user, "devices.manage"):
        record_control(
            db, request, user, ACTION, None, "refused", "missing_permission:devices.manage", device_id=device_id
        )
        raise forbidden("Missing permission: devices.manage")
    d = require_device_control("remote.control", ACTION)(device_id, request, db, user, scope).device

    def refuse(status: int, code: str, message: str) -> ApiError:
        record_control(db, request, user, ACTION, d, "refused", code)
        return ApiError(status, code, message)

    if is_linux(d):
        raise refuse(409, "not_windows", "Restart Orbit services is for Windows PCs")
    link = mesh_link(db, d)
    if not link.linked or not d.mesh_node_id:
        raise refuse(409, "no_mesh_link", link.reason or "This device has no remote-control link")
    if link.online is False:
        raise refuse(409, "device_offline", "The PC is off or its remote control isn't connected")
    hold = market_hold(db, d, utcnow())
    if hold:
        raise refuse(409, "market_hours", hold.replace("it updates after", "restart its Orbit services after"))
    if request.app.state.agent_limiter.hit(f"restart-services:{d.id}", *LIMIT):
        raise refuse(429, "too_many_requests", "Restarted a moment ago: give the PC two minutes")
    try:
        result = request.app.state.mesh.run_command(d.mesh_node_id, SCRIPT, shell="powershell", timeout_seconds=60)
    except MeshError as exc:
        record_control(db, request, user, ACTION, d, "failed", str(exc)[:200])
        raise ApiError(502, "mesh_error", str(exc)) from exc
    ok, said = parse(result)
    detail = {"output": said[:500] or None}
    if update_hold.note_sidestep(db, d, said, user.username, utcnow()):  # PC Helper updates wait for its next restart
        db.commit()
        detail["updates_held_until_restart"] = True
    if not said and not ok:
        said = result.error or "The PC gave no answer"
    record_control(db, request, user, ACTION, d, "ok" if ok else "failed", None if ok else said[:200], detail=detail)
    return RestartOut(ok=ok, message=said)
