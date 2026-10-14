#Requires -Version 5.1
<#
.SYNOPSIS
    Operator front-end: ask the 'orbitsvc' account to start/stop/check the Orbit VM. No admin needed.

.DESCRIPTION
    The VM runs under the local account 'orbitsvc' (see Setup-OrbitHost.ps1). A normal user cannot
    run VBoxManage as that account, so this script:
      1. writes <VmRoot>\control\requests\request-<id>.json
      2. runs the scheduled task \Orbit\Orbit VM control (the operator was given the right to run it)
      3. waits for <VmRoot>\control\results\result-<id>.json and prints it.

.EXAMPLE
    .\Invoke-OrbitVMControl.ps1 -Action status
    .\Invoke-OrbitVMControl.ps1 -Action stop  -Name orbit-test
    .\Invoke-OrbitVMControl.ps1 -Action start -Name orbit-test
    .\Invoke-OrbitVMControl.ps1 -Action setports -Name orbit-test -PortSet Alt
    .\Invoke-OrbitVMControl.ps1 -Action addports -Name orbit-test -PortSet Main
    (adds the rules the running VM lacks, e.g. "outside" host 8444, without a restart)
    .\Invoke-OrbitVMControl.ps1 -Action delport -Name orbit-test -Rule outside
    (undo for PCs on other networks: removes that rule from the running VM)
    .\Invoke-OrbitVMControl.ps1 -Action export -Name orbit-live -TimeoutSec 7200
    .\Invoke-OrbitVMControl.ps1 -Action door-on -Name orbit-test -PortSet Main
    (the outside door: the VM's "outside" rule on 127.0.0.1:18444 only, and the door guard on port 8444; it stays on
     after a host restart. docs/setup/outside-door-safety.md)
    .\Invoke-OrbitVMControl.ps1 -Action door-off      (closes port 8444: outside PCs go offline, office PCs untouched)
    .\Invoke-OrbitVMControl.ps1 -Action door-status
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('status', 'start', 'stop', 'poweroff', 'register', 'unregister', 'setautostart', 'setports', 'addports', 'delport', 'export', 'door-on', 'door-off', 'door-status')]
    [string]$Action,
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name,
    [ValidateSet('Main', 'Alt')][string]$PortSet,
    [ValidateSet('outside')][string]$Rule,
    [int]$TimeoutSec = 0,          # 0 = default per action (status 60 s, start 180 s, stop 240 s, export 7200 s)
    [int]$PickupTimeoutSec = 60,   # fail fast if orbitsvc has not picked the request up by then
    [string]$VmRoot = 'E:\Orbit-VM',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

if ($TimeoutSec -le 0) {
    $TimeoutSec = switch ($Action) {
        'start'    { 180 }
        'stop'     { 240 }
        'poweroff' { 120 }
        'export'   { 7200 }
        default    { 60 }
    }
}

if (@('status', 'door-off', 'door-status') -notcontains $Action -and -not $Name) { throw "-Name is required for action '$Action'." }
if (@('setports', 'addports', 'door-on') -contains $Action -and -not $PortSet) { throw "-PortSet (Main or Alt) is required for '$Action'." }
if ($Action -eq 'delport' -and -not $Rule) { throw "-Rule outside is required for 'delport'." }

$requestDir = Join-Path $VmRoot 'control\requests'
$resultDir  = Join-Path $VmRoot 'control\results'
if (-not $DryRun -and -not (Test-Path -LiteralPath $requestDir)) {
    throw "$requestDir not found. Has an admin run Setup-OrbitHost.ps1?"
}

$id = [guid]::NewGuid().ToString('N')
$req = [ordered]@{
    id          = $id
    action      = $Action
    vm          = $Name
    portSet     = $PortSet
    rule        = $Rule
    timeoutSec  = [Math]::Max(60, $TimeoutSec - 30)
    requestedBy = $env:USERNAME
    requestedAt = (Get-Date -Format s)
}
$json = $req | ConvertTo-Json

if ($DryRun) {
    Write-Host "[DRY-RUN] would write $requestDir\request-$id.json :" -ForegroundColor Cyan
    Write-Host $json
    Write-Host "[DRY-RUN] would run scheduled task '\Orbit\Orbit VM control' and wait up to $TimeoutSec s." -ForegroundColor Cyan
    return
}

# Write atomically: temp name first, then rename (the task only picks up request-*.json).
$tmp = Join-Path $requestDir ("tmp-$id.part")
$final = Join-Path $requestDir ("request-$id.json")
Set-Content -LiteralPath $tmp -Value $json -Encoding UTF8
Move-Item -LiteralPath $tmp -Destination $final

$started = $false
try {
    Start-ScheduledTask -TaskPath '\Orbit\' -TaskName 'Orbit VM control'
    $started = $true
} catch {
    & schtasks.exe /Run /TN '\Orbit\Orbit VM control' | Out-Null
    if ($LASTEXITCODE -eq 0) { $started = $true }
}
if (-not $started) {
    Remove-Item -LiteralPath $final -Force -ErrorAction SilentlyContinue
    throw "Could not run the task '\Orbit\Orbit VM control'. Ask the admin to re-run Setup-OrbitHost.ps1 with -OperatorUser $env:USERNAME."
}

Write-Host "Request $id ($Action $Name) sent. Waiting for orbitsvc..." -ForegroundColor Gray
$resultFile = Join-Path $resultDir ("result-$id.json")
$sentAt = Get-Date
$deadline = $sentAt.AddSeconds($TimeoutSec)
$pickupDeadline = $sentAt.AddSeconds([Math]::Min($PickupTimeoutSec, $TimeoutSec))
while ((Get-Date) -lt $deadline) {
    # The task renames request-<id>.json to *.processing when it starts on it. If the file is still there
    # after the pickup timeout, the task is not running the script (bad install, crash at start, ...).
    if ((Get-Date) -gt $pickupDeadline -and (Test-Path -LiteralPath $final) -and -not (Test-Path -LiteralPath $resultFile)) {
        $lastResult = ''
        try {
            $ti = Get-ScheduledTaskInfo -TaskPath '\Orbit\' -TaskName 'Orbit VM control' -ErrorAction Stop
            $lastResult = (' Task last run {0}, last result 0x{1:X}.' -f $ti.LastRunTime, $ti.LastTaskResult)
        } catch { }
        Remove-Item -LiteralPath $final -Force -ErrorAction SilentlyContinue
        throw ("orbitsvc did not pick up request $id within $PickupTimeoutSec s; the request was removed." + $lastResult +
               " Check $VmRoot\logs\vmcontrol.log. If the log is empty, the control script failed before logging (compare $VmRoot\bin with infra\host).")
    }
    if (Test-Path -LiteralPath $resultFile) {
        Start-Sleep -Milliseconds 300
        $res = Get-Content -LiteralPath $resultFile -Raw | ConvertFrom-Json
        if ($res.ok) {
            Write-Host ("OK: " + $res.message) -ForegroundColor Green
        } else {
            Write-Host ("FAILED: " + $res.message) -ForegroundColor Red
        }
        return $res
    }
    Start-Sleep -Seconds 2
}
Remove-Item -LiteralPath $final -Force -ErrorAction SilentlyContinue
throw "No answer within $TimeoutSec s (the task may still be working; use -TimeoutSec for long actions). Check $VmRoot\logs\vmcontrol.log"
