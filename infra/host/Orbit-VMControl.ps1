#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit VM control. Runs as the local account 'orbitsvc' from the scheduled tasks in \Orbit\.

.DESCRIPTION
    Setup-OrbitHost.ps1 copies this file and OrbitVM.Common.ps1 to <VmRoot>\bin\ and registers:
      \Orbit\Orbit VM autostart     -Action Watchdog   (at startup + 2 min; runs forever)
      \Orbit\Orbit VM control       -Action Request    (on demand; the operator may run it)
      \Orbit\Orbit VM graceful stop -Action Shutdown   (on event 1074 = host shutdown/restart started)

    All VirtualBox state of orbitsvc lives in <VmRoot>\vbox-home (VBOX_USER_HOME), so the VM
    never depends on a human user's profile or session. Logging off an RDP session cannot kill it.

    Watchdog : keeps the autostart VM running. It restarts it after a crash, unless
               control\<vm>.manual-stop exists (the operator stopped it on purpose).
    Request  : handles every control\requests\request-*.json and writes control\results\result-<id>.json.
               The operator writes requests with Invoke-OrbitVMControl.ps1.
    Shutdown : ACPI power button to every running VM, waits up to 90 s, then saves the state
               of any VM that is still running. Best effort only (see docs/setup/01-admin-one-time.md).

    Log file: <VmRoot>\logs\vmcontrol.log
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('Watchdog', 'Request', 'Shutdown')][string]$Action,
    [string]$VmRoot
)

$ErrorActionPreference = 'Stop'
# Windows PowerShell 5.1 leaves $PSScriptRoot EMPTY while it evaluates param() defaults when the script
# is started with 'powershell.exe -File' (as the scheduled tasks do). So the default is set here instead.
$ScriptDir = $PSScriptRoot
if (-not $ScriptDir) { $ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $VmRoot) { $VmRoot = Split-Path -Parent $ScriptDir }
. (Join-Path $ScriptDir 'OrbitVM.Common.ps1')

$env:VBOX_USER_HOME = Join-Path $VmRoot 'vbox-home'
$ControlDir  = Join-Path $VmRoot 'control'
$RequestDir  = Join-Path $ControlDir 'requests'
$ResultDir   = Join-Path $ControlDir 'results'
$LogFile     = Join-Path $VmRoot 'logs\vmcontrol.log'
$VmNameRegex = '^orbit-(test|live)$'

foreach ($d in @($env:VBOX_USER_HOME, $ControlDir, $RequestDir, $ResultDir, (Join-Path $VmRoot 'logs'))) {
    if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
}

function Log([string]$m) { Write-OrbitLog -Path $LogFile -Message ("[$Action] " + $m) }

function Get-ManualStopFlag([string]$Name) { return (Join-Path $ControlDir "$Name.manual-stop") }

function Get-AutostartVm {
    $file = Join-Path $ControlDir 'autostart.txt'
    if (Test-Path -LiteralPath $file) {
        foreach ($line in (Get-Content -LiteralPath $file)) {
            $t = $line.Trim()
            if ($t -and -not $t.StartsWith('#') -and $t -match $VmNameRegex) { return $t }
        }
    }
    $registered = Get-OrbitVmList
    if ($registered -contains 'orbit-live') { return 'orbit-live' }
    if ($registered -contains 'orbit-test') { return 'orbit-test' }
    return $null
}

function Wait-VmState([string]$Name, [string[]]$States, [int]$TimeoutSec) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        $s = Get-OrbitVmState -Name $Name
        if ($States -contains $s) { return $s }
        Start-Sleep -Seconds 3
    }
    return (Get-OrbitVmState -Name $Name)
}

function Start-OrbitVm([string]$Name) {
    $state = Get-OrbitVmState -Name $Name
    if ($state -eq 'notregistered') { throw "VM '$Name' is not registered for orbitsvc." }
    if (@('running', 'starting', 'restoring') -contains $state) { return "already $state" }
    $conf = @(Test-OrbitPortConflict -Name $Name)
    if ($conf.Count -gt 0) { throw ("Host port conflict, not starting '$Name': " + ($conf -join ', ')) }
    $out = Invoke-OrbitVBox -Arguments @('startvm', $Name, '--type', 'headless') -IgnoreExitCode
    if ($script:OrbitLastVBoxExit -ne 0 -and $state -eq 'saved') {
        # A saved state can be damaged if the host died while saving. Fall back to a cold boot.
        Log "startvm from saved state failed ($out). Discarding the saved state and cold booting '$Name'."
        Invoke-OrbitVBox -Arguments @('discardstate', $Name) -IgnoreExitCode | Out-Null
        $out = Invoke-OrbitVBox -Arguments @('startvm', $Name, '--type', 'headless')
    } elseif ($script:OrbitLastVBoxExit -ne 0) {
        throw "startvm '$Name' failed: $out"
    }
    return 'started'
}

function Stop-OrbitVm([string]$Name, [int]$TimeoutSec = 180) {
    $state = Get-OrbitVmState -Name $Name
    if (@('poweroff', 'aborted', 'saved', 'notregistered') -contains $state) { return "already $state" }
    Invoke-OrbitVBox -Arguments @('controlvm', $Name, 'acpipowerbutton') | Out-Null
    $s = Wait-VmState -Name $Name -States @('poweroff', 'aborted') -TimeoutSec $TimeoutSec
    if (@('poweroff', 'aborted') -notcontains $s) {
        throw "VM '$Name' did not power off within $TimeoutSec s (state: $s). Use action 'poweroff' to force it."
    }
    return 'stopped'
}

# ------------------------------------------------------------------ Watchdog
function Invoke-Watchdog {
    Log "Watchdog started (VBOX_USER_HOME=$($env:VBOX_USER_HOME))."
    try { $v = Assert-OrbitVBoxVersion; Log "VirtualBox $v" } catch { Log "WARNING: $($_.Exception.Message)" }
    $failures = 0
    while ($true) {
        try {
            $vm = Get-AutostartVm
            if ($vm) {
                $flag = Get-ManualStopFlag $vm
                $state = Get-OrbitVmState -Name $vm
                if (Test-Path -LiteralPath $flag) {
                    # Stopped on purpose by the operator. Do nothing.
                } elseif (@('poweroff', 'aborted', 'saved') -contains $state) {
                    Log "Autostart VM '$vm' is '$state'. Starting it."
                    $r = Start-OrbitVm -Name $vm
                    Log "Start result: $r"
                    $failures = 0
                }
            }
        } catch {
            $failures++
            Log "ERROR ($failures in a row): $($_.Exception.Message)"
        }
        if ($failures -ge 3) {
            Log 'Three failures in a row. Waiting 10 minutes before the next try.'
            Start-Sleep -Seconds 600
            $failures = 0
        } else {
            Start-Sleep -Seconds 60
        }
    }
}

# ------------------------------------------------------------------ Requests
function Invoke-OneRequest($req) {
    $vm = [string]$req.vm
    $act = [string]$req.action
    $needsVm = @('start', 'stop', 'poweroff', 'register', 'unregister', 'setautostart', 'setports', 'addports', 'delport', 'export')
    if ($needsVm -contains $act -and $vm -notmatch $VmNameRegex) { throw "Invalid VM name '$vm'." }

    switch ($act) {
        'status' {
            $lines = @()
            foreach ($n in (Get-OrbitVmList)) {
                $info = Get-OrbitVmInfo -Name $n
                $ports = (Get-OrbitVmHostPorts -Info $info | Sort-Object HostPort | ForEach-Object { '{0}:{1}/{2}' -f $_.Rule, $_.HostPort, $_.Proto }) -join ' '
                $flag = ''
                if (Test-Path -LiteralPath (Get-ManualStopFlag $n)) { $flag = ' [manual-stop]' }
                $lines += ('{0}: {1}{2}  cpus={3} ram={4}MB  ports: {5}' -f $n, $info['VMState'], $flag, $info['cpus'], $info['memory'], $ports)
            }
            if ($lines.Count -eq 0) { $lines = @('No VMs registered for orbitsvc.') }
            $lines += ('Autostart VM: ' + (Get-AutostartVm))
            return ($lines -join "`n")
        }
        'start' {
            Remove-Item -LiteralPath (Get-ManualStopFlag $vm) -Force -ErrorAction SilentlyContinue
            return (Start-OrbitVm -Name $vm)
        }
        'stop' {
            Set-Content -LiteralPath (Get-ManualStopFlag $vm) -Value ("stopped by " + $req.requestedBy + " at " + (Get-Date -Format s))
            $t = 180
            if ($req.PSObject.Properties['timeoutSec'] -and $req.timeoutSec) { $t = [int]$req.timeoutSec }
            return (Stop-OrbitVm -Name $vm -TimeoutSec $t)
        }
        'poweroff' {
            Set-Content -LiteralPath (Get-ManualStopFlag $vm) -Value ("powered off by " + $req.requestedBy + " at " + (Get-Date -Format s))
            Invoke-OrbitVBox -Arguments @('controlvm', $vm, 'poweroff') -IgnoreExitCode | Out-Null
            return (Wait-VmState -Name $vm -States @('poweroff', 'aborted') -TimeoutSec 60)
        }
        'register' {
            if ((Get-OrbitVmList) -contains $vm) { return 'already registered' }
            $vbox = Join-Path $VmRoot "VMs\$vm\$vm.vbox"
            if (-not (Test-Path -LiteralPath $vbox)) { throw "Not found: $vbox" }
            Invoke-OrbitVBox -Arguments @('registervm', $vbox) | Out-Null
            return 'registered'
        }
        'unregister' {
            $s = Get-OrbitVmState -Name $vm
            if ($s -eq 'notregistered') { return 'not registered' }
            if (@('poweroff', 'aborted') -notcontains $s) { throw "VM '$vm' is '$s'. Stop it first." }
            Invoke-OrbitVBox -Arguments @('unregistervm', $vm) | Out-Null   # files are kept
            return 'unregistered (files kept)'
        }
        'setautostart' {
            $file = Join-Path $ControlDir 'autostart.txt'
            Set-Content -LiteralPath $file -Value @('# VM that the watchdog keeps running. One of: orbit-test, orbit-live', $vm)
            return "autostart VM is now $vm"
        }
        'setports' {
            $s = Get-OrbitVmState -Name $vm
            if (@('poweroff', 'aborted') -notcontains $s) { throw "VM '$vm' is '$s'. Stop it first." }
            $ps = [string]$req.portSet
            if (@('Main', 'Alt') -notcontains $ps) { throw "portSet must be Main or Alt." }
            Set-OrbitNatRules -Name $vm -PortSet $ps
            return "NAT rules of $vm set to $ps"
        }
        'addports' {
            # Adds the port set's rules that the VM lacks (e.g. "outside", 2026-10-06) while it runs: no restart.
            $s = Get-OrbitVmState -Name $vm
            if ($s -ne 'running') { throw "VM '$vm' is '$s'. 'addports' works on a running VM; use 'setports' on a stopped one." }
            $ps = [string]$req.portSet
            if (@('Main', 'Alt') -notcontains $ps) { throw "portSet must be Main or Alt." }
            $added = @(Add-OrbitNatRulesLive -Name $vm -PortSet $ps)
            if ($added.Count -eq 0) { return "$vm already has every $ps rule" }
            return ("added to {0} ({1}): {2}" -f $vm, $ps, ($added -join ', '))
        }
        'delport' {
            # Undo for PCs on other networks: removes the "outside" rule while the VM runs. Office rules never go.
            $s = Get-OrbitVmState -Name $vm
            if ($s -ne 'running') { throw "VM '$vm' is '$s'. 'delport' works on a running VM." }
            $rule = [string]$req.rule
            if ($rule -ne 'outside') { throw "Only the 'outside' rule can be removed this way." }
            if (Remove-OrbitNatRuleLive -Name $vm -Rule $rule) { return "removed rule '$rule' from $vm" }
            return "$vm has no '$rule' rule"
        }
        'export' {
            $s = Get-OrbitVmState -Name $vm
            if (@('poweroff', 'aborted') -notcontains $s) { throw "VM '$vm' is '$s'. Stop it first (export needs a powered-off VM)." }
            $dir = Join-Path $VmRoot 'export'
            if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
            $ova = Join-Path $dir ('{0}-{1}.ova' -f $vm, (Get-Date -Format 'yyyyMMdd-HHmm'))
            Invoke-OrbitVBox -Arguments @('export', $vm, "--output=$ova", '--options=manifest') | Out-Null
            return "exported to $ova"
        }
        default { throw "Unknown action '$act'." }
    }
}

function Invoke-Requests {
    try { Assert-OrbitVBoxVersion | Out-Null } catch { Log "WARNING: $($_.Exception.Message)" }
    # Loop until the folder is empty, so requests written while we work are handled too.
    for ($round = 0; $round -lt 20; $round++) {
        $files = @(Get-ChildItem -LiteralPath $RequestDir -Filter 'request-*.json' -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime)
        if ($files.Count -eq 0) { break }
        foreach ($f in $files) {
            $work = $f.FullName + '.processing'
            try { Move-Item -LiteralPath $f.FullName -Destination $work -Force } catch { continue }
            $id = 'unknown'
            $result = [ordered]@{ id = $id; ok = $false; action = ''; vm = ''; message = ''; finishedAt = '' }
            try {
                $req = Get-Content -LiteralPath $work -Raw | ConvertFrom-Json
                if ($req.id -notmatch '^[A-Za-z0-9-]{1,64}$') { throw 'Invalid request id.' }
                $id = [string]$req.id
                $result.id = $id; $result.action = [string]$req.action; $result.vm = [string]$req.vm
                Log "Request $id : $($req.action) $($req.vm) (by $($req.requestedBy))"
                $result.message = [string](Invoke-OneRequest $req)
                $result.ok = $true
                Log "Request $id OK: $($result.message)"
            } catch {
                $result.message = $_.Exception.Message
                Log "Request $id FAILED: $($result.message)"
            }
            $result.finishedAt = (Get-Date -Format s)
            $out = Join-Path $ResultDir ("result-{0}.json" -f $id)
            ($result | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $out -Encoding UTF8
            Remove-Item -LiteralPath $work -Force -ErrorAction SilentlyContinue
        }
    }
    # Old results are useless after a week.
    Get-ChildItem -LiteralPath $ResultDir -Filter 'result-*.json' -File -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-7) } | Remove-Item -Force -ErrorAction SilentlyContinue
}

# ------------------------------------------------------------------ Shutdown
function Invoke-Shutdown {
    $running = @(Get-OrbitVmList -Running)
    if ($running.Count -eq 0) { Log 'Host shutdown: no running VMs.'; return }
    Log ("Host shutdown: ACPI power button to " + ($running -join ', '))
    foreach ($vm in $running) { Invoke-OrbitVBox -Arguments @('controlvm', $vm, 'acpipowerbutton') -IgnoreExitCode | Out-Null }
    $deadline = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $deadline -and @(Get-OrbitVmList -Running).Count -gt 0) { Start-Sleep -Seconds 3 }
    foreach ($vm in @(Get-OrbitVmList -Running)) {
        Log "VM '$vm' still running after 90 s. Saving its state."
        Invoke-OrbitVBox -Arguments @('controlvm', $vm, 'savestate') -IgnoreExitCode | Out-Null
    }
    Log 'Host shutdown handling finished.'
}

switch ($Action) {
    'Watchdog' { Invoke-Watchdog }
    'Request'  { Invoke-Requests }
    'Shutdown' { Invoke-Shutdown }
}
