"""POST /devices/{id}/agent/restart-services (request 116): "Restart Orbit services" on a PC page, through MeshCentral
(as SYSTEM), the steps the lead ran by hand on SERVER and WIN-OBU4J742GQC on 15 Oct:

1. stop the WMI provider host (WmiPrvSE; Windows starts it again at the next WMI query): a hung one stalls the
   PC Helper's checks and the monitoring items that use WMI;
2. restart Orbit Monitor (service OrbitMonitor, or "Zabbix Agent 2" on older installs);
3. restart Orbit Remote (service key "Mesh Agent") 15 seconds later from a one-time SYSTEM task, so this command's
   own answer gets back through MeshCentral first. Its remote-control connection drops for about half a minute.

Windows PCs with remote control online only; devices.manage + remote.control + "Confirm it's you"; audited as
agent.restart_services with what the PC said; at most once every 2 minutes per PC. Trading PCs wait for the market
close, by the same rule as agent updates (agent_updates.market_hold), since this restarts the same services."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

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
                    Start-Service -Name $mon -ErrorAction Stop
                    $fixed = $true
                    $done += ('Orbit Monitor was hung: its process was ended and it started again (' + $mon + ')')
                }
            }
        } catch { $why = $why + ' / ' + $_.Exception.Message }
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
    if not said and not ok:
        said = result.error or "The PC gave no answer"
    record_control(db, request, user, ACTION, d, "ok" if ok else "failed", None if ok else said[:200], detail=detail)
    return RestartOut(ok=ok, message=said)
