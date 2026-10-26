#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit service names and the service watchdog (T12): Orbit-named services that start again when someone stops them.

.DESCRIPTION
    Functions only. Windows PowerShell 5.1, no modules. Dot-sourced by:
      - installer\Install-Orbit.ps1: Install-OrbitMonitorService (Zabbix Agent 2 runs as the service "OrbitMonitor",
        display name "Orbit Monitor", from a renamed copy of its signed exe) and Set-OrbitMeshNames (the MeshCentral
        agent's service is shown as "Orbit Remote"), both with restart-on-failure actions;
      - updater\OrbitLive.ps1 (every minute) and updater\updater.ps1 (every run, a backup): Invoke-OrbitServiceGuard.

    Names on a PC after this (Task Manager):
      Processes tab  "zabbix_agent2.exe" (the Zabbix binary's own FileDescription; changing it breaks Zabbix's
                     signature) with the service "Orbit Monitor" under it; "Orbit Remote" for the MeshCentral agent once
                     MeshCentral serves agents with Orbit's file info (infra/meshcentral/config.json agentFileInfo);
                     "Orbit PC Helper" (tray); "Windows PowerShell" for Orbit's scripts.
      Details tab    OrbitMonitor.exe, MeshAgent.exe, Orbit.exe, powershell.exe.
      Services tab   OrbitMonitor "Orbit Monitor"; Mesh Agent "Orbit Remote" (the service key stays "Mesh Agent": a new
                     key would make MeshCentral's own reinstall add a second agent next to it).

    The watchdog (Invoke-OrbitServiceGuard), as SYSTEM:
      - an Orbit service whose start type is Automatic and that was found stopped at two looks 60 to 90 s apart is
        started again; never in the first 5 minutes after Windows started, and never while Orbit's updater or installer
        runs (they stop and start these services on purpose, also for the Zabbix MSI and "Repair remote control");
      - a Manual one is left alone; a Disabled one is left alone (a Windows administrator decided that) and reported;
      - 7040 events Orbit caused itself (the rename, its way back) are never reported (Add-OrbitOwnChange);
      - Windows' own records are read for what happened in between: event 7031/7034 (the service ended unexpectedly:
        ended in Task Manager or crashed; Windows starts it again after 5 s by the recovery actions) and 7040 (its start
        type was changed, with the account that did it);
      - everything is queued in C:\ProgramData\Orbit\watchdog.json (SYSTEM and Administrators only) and sent to Orbit
        (POST /api/agent/watchdog, the updater's identity), which raises an entry on the Alerts tab. A queue that could
        not be sent is kept (at most 50 events) and sent later.
    Nobody is locked out: the services keep Windows' default permissions (Administrators may stop, disable or remove
    them); Orbit only puts them back when they are merely stopped.
#>

$script:OrbitMonitorName = 'OrbitMonitor'
$script:OrbitMonitorDisplay = 'Orbit Monitor'
$script:OrbitMonitorDescription = "Orbit: sends this PC's health to IT. Don't stop it."
$script:OrbitMonitorExe = 'OrbitMonitor.exe'
$script:ZabbixLegacyName = 'Zabbix Agent 2'
$script:ZabbixExeName = 'zabbix_agent2.exe'
$script:OrbitMeshName = 'Mesh Agent'
$script:OrbitMeshDisplay = 'Orbit Remote'
$script:OrbitMeshDescription = "Orbit: lets IT help you on this PC (remote screen, files). Don't stop it."
$script:OrbitMeshServerHost = 'mesh.orbit'
# Restart after 5 s, 10 s, then 60 s; the count starts again after a day without failures.
$script:OrbitRecoveryActions = 'restart/5000/restart/10000/restart/60000'
$script:OrbitRecoveryReset = 86400
$script:WatchdogStateName = 'watchdog.json'
$script:WatchdogMaxQueue = 50
$script:WatchdogFirstLook = 15   # minutes of event log looked at on the first run
$script:WatchdogDisabledEvery = 24   # hours between two reports of the same disabled service
$script:WatchdogSecondLook = 60      # seconds: a service must be stopped at two looks at least this far apart ...
$script:WatchdogLookMax = 90         # ... and at most this far (else the older look is stale and counts as the first)
$script:WatchdogBootGrace = 300      # seconds after Windows started when the watchdog does nothing

# ---------------------------------------------------------------- small system wrappers (tests replace them)
function ConvertTo-OrbitArg {
    # One argument quoted by the Windows command-line rules (the C runtime's argv): wrapped in quotes when it has a space
    # or a quote, inner quotes escaped, backslashes before them doubled. PowerShell 5.1's own native call does not escape
    # inner quotes, which would break sc.exe's binPath= "\"C:\...\OrbitMonitor.exe\" -c \"...\"".
    param([string]$A)
    if ($A -and $A -notmatch '[\s"]') { return $A }
    $sb = New-Object Text.StringBuilder
    [void]$sb.Append('"')
    $bs = 0
    foreach ($ch in $A.ToCharArray()) {
        if ($ch -eq [char]'\') { $bs++; continue }
        if ($ch -eq [char]'"') { [void]$sb.Append(('\' * (2 * $bs + 1)) + '"'); $bs = 0; continue }
        if ($bs) { [void]$sb.Append('\' * $bs); $bs = 0 }
        [void]$sb.Append($ch)
    }
    [void]$sb.Append(('\' * (2 * $bs)) + '"')
    return $sb.ToString()
}

function Invoke-OrbitSc {
    # sc.exe with these arguments: @{ Code; Out }. Tests replace it.
    param([string[]]$ArgList)
    $psi = New-Object Diagnostics.ProcessStartInfo (Join-Path $env:SystemRoot 'System32\sc.exe'), ((@($ArgList) | ForEach-Object { ConvertTo-OrbitArg $_ }) -join ' ')
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $p = [Diagnostics.Process]::Start($psi)
    $o = $p.StandardOutput.ReadToEndAsync(); $e = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit(30000)) { try { $p.Kill() } catch { }; return @{ Code = -1; Out = 'sc.exe did not finish in 30 s' } }
    [void]$o.Wait(2000); [void]$e.Wait(2000)
    return @{ Code = $p.ExitCode; Out = (([string]$o.Result + ' ' + [string]$e.Result) -replace '\s+', ' ').Trim() }
}

function Get-OrbitServiceState {
    # @{ Name; Exists; Status (Running | Stopped | ...); StartType (auto | manual | disabled | ...); Display; Image } from
    # the registry and the service manager. Tests replace it.
    param([string]$Name)
    $out = @{ Name = $Name; Exists = $false; Status = $null; StartType = $null; Display = $null; Image = $null }
    $key = $null
    try { $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("SYSTEM\CurrentControlSet\Services\$Name") } catch { }
    if (-not $key) { return $out }
    try {
        $out.Exists = $true
        $out.Image = [Environment]::ExpandEnvironmentVariables([string]$key.GetValue('ImagePath', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames))
        $out.Display = [string]$key.GetValue('DisplayName', '')
        $out.StartType = switch ([string]$key.GetValue('Start', '')) { '2' { 'auto' } '3' { 'manual' } '4' { 'disabled' } default { 'other' } }
    } finally { $key.Close() }
    try { $out.Status = [string](Get-Service -Name $Name -ErrorAction Stop).Status } catch { $out.Status = 'Unknown' }
    return $out
}

function Start-OrbitService {
    # Starts a service and waits up to -Seconds for Running; $true when it runs. Tests replace it.
    param([string]$Name, [int]$Seconds = 30)
    try {
        $svc = Get-Service -Name $Name -ErrorAction Stop
        if ([string]$svc.Status -ne 'Running') {
            if ([string]$svc.Status -ne 'StartPending') { Start-Service -Name $Name -ErrorAction Stop }
            $svc.WaitForStatus('Running', [TimeSpan]::FromSeconds($Seconds))
        }
        return $true
    } catch { return $false }
}

function Stop-OrbitService {
    # Stops a service and waits up to -Seconds for Stopped; $true when it is stopped. Tests replace it.
    # A monitoring service that hangs and won't stop (WIN-LPVG9A2P1IB, 22 Oct 2026: every upgrade then failed) gets
    # its own process ended after the wait, only when that process is the Zabbix agent (Stop-OrbitHungService).
    param([string]$Name, [int]$Seconds = 30)
    try {
        $svc = Get-Service -Name $Name -ErrorAction Stop
        if ([string]$svc.Status -eq 'Stopped') { return $true }
        if ([string]$svc.Status -ne 'StopPending') { Stop-Service -Name $Name -Force -ErrorAction SilentlyContinue }
        $svc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds($Seconds))
        return $true
    } catch {
        if ($Name -in @($script:OrbitMonitorName, $script:ZabbixLegacyName)) { return (Stop-OrbitHungService -Name $Name) }
        return $false
    }
}

function Get-OrbitServicePid {
    # The process id in `sc.exe queryex` output ("PID : 1234"); 0 when there is none. (sc.exe, not CIM: CIM can hang
    # together with a hung WMI.)
    param([string]$QueryText)
    $m = [regex]::Match([string]$QueryText, '\bPID\s*:\s*(\d+)')  # Invoke-OrbitSc puts sc's output on one line
    if ($m.Success) { return [int]$m.Groups[1].Value }
    return 0
}

function Stop-OrbitHungService {
    # Ends the process of a hung monitoring service, but only when that process is the Zabbix agent itself
    # (zabbix_agent2 / OrbitMonitor); $true when the service is stopped afterwards. Never anything else.
    param([string]$Name)
    try {
        $q = Invoke-OrbitSc @('queryex', $Name)
        $procId = Get-OrbitServicePid -QueryText $q.Out
        if ($procId -le 0) { return $false }
        $p = Get-Process -Id $procId -ErrorAction Stop
        if (@('zabbix_agent2', 'OrbitMonitor') -notcontains [string]$p.ProcessName) { return $false }
        Stop-Process -Id $procId -Force -ErrorAction Stop
        $until = (Get-Date).AddSeconds(15)
        do {
            Start-Sleep -Seconds 1
            if ([string](Get-Service -Name $Name -ErrorAction Stop).Status -eq 'Stopped') { return $true }
        } while ((Get-Date) -lt $until)
        return $false
    } catch { return $false }
}

function Wait-OrbitServiceSettled {
    # Waits up to -Seconds while the service is in a *Pending state (right after the MSI it is often START_PENDING, and
    # Windows refuses to stop it then). Returns the status it settled on. Tests replace it.
    param([string]$Name, [int]$Seconds = 60)
    $until = (Get-Date).AddSeconds($Seconds)
    $st = 'Missing'
    do {
        try { $st = [string](Get-Service -Name $Name -ErrorAction Stop).Status } catch { return 'Missing' }
        if ($st -notlike '*Pending') { return $st }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $until)
    return $st
}

function Start-OrbitServiceGuarded {
    # The watchdog's start: started | running (it already ran: Windows error 1056) | shutdown (Windows is shutting down:
    # 1115) | failed. Only "failed" is worth an alert. Tests replace it.
    param([string]$Name, [int]$Seconds = 30)
    try {
        Start-Service -Name $Name -ErrorAction Stop
        (Get-Service -Name $Name -ErrorAction Stop).WaitForStatus('Running', [TimeSpan]::FromSeconds($Seconds))
        return 'started'
    } catch {
        $e = $_.Exception
        while ($e) {
            if ($e -is [ComponentModel.Win32Exception]) {
                if ($e.NativeErrorCode -eq 1056) { return 'running' }
                if ($e.NativeErrorCode -eq 1115) { return 'shutdown' }
            }
            $e = $e.InnerException
        }
        try { if ([string](Get-Service -Name $Name -ErrorAction Stop).Status -eq 'Running') { return 'running' } } catch { }
        return 'failed'
    }
}

function Get-OrbitUptimeSeconds {
    # Seconds since Windows started (the performance counter starts at boot). Tests replace it.
    return [double]([Diagnostics.Stopwatch]::GetTimestamp() / [Diagnostics.Stopwatch]::Frequency)
}

function Test-OrbitAgentBusy {
    # $true while Orbit's updater (also its "Repair remote control" and the installer it runs, the Zabbix MSI included)
    # or the Orbit installer run by hand is at work: they stop and start these services on purpose. Tests replace it.
    try {
        # Agent 0.7.8: with a hard time limit when OrbitCommon is loaded (Orbit Live, the updater), so a hung WMI can't
        # freeze the watchdog; the installer (no OrbitCommon) asks as before.
        $f = "Name='powershell.exe'"
        $rows = if (Get-Command Get-OrbitCim -CommandType Function -ErrorAction SilentlyContinue) { @(Get-OrbitCim -ClassName Win32_Process -Filter $f -TimeoutSec 15) }
                else { @(Get-CimInstance -ClassName Win32_Process -Filter $f -OperationTimeoutSec 15 -ErrorAction Stop) }
        $p = @($rows | Where-Object { $_.CommandLine -match '(?i)\\updater\.ps1|Install-Orbit\.ps1' })
        return ($p.Count -gt 0)
    } catch { return $false }
}

function ConvertTo-OrbitGuardUtc {
    param($Value)
    if ($Value -is [datetime]) { return $Value.ToUniversalTime() }
    try { return [datetime]::Parse([string]$Value, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal) } catch { return [datetime]::MinValue }
}

function Add-OrbitOwnChange {
    # Audit F5: notes that Orbit itself changed this service's start type now, so the watchdog never reports Windows'
    # event 7040 for it as someone else's doing. Never throws.
    param([string]$DataDir, [string]$Display, [datetime]$AtUtc = [datetime]::UtcNow)
    if (-not $DataDir -or -not $Display -or -not (Test-Path -LiteralPath $DataDir)) { return }
    try {
        $state = Read-OrbitWatchdogState -DataDir $DataDir
        $keep = @($state.Own | Where-Object { $_ -and ($AtUtc - (ConvertTo-OrbitGuardUtc $_.at)).TotalHours -lt 24 })
        $state.Own = @(@($keep) + @([pscustomobject]@{ display = $Display; at = $AtUtc.ToString('o') }) | Select-Object -Last 40)
        Save-OrbitWatchdogState -DataDir $DataDir -State $state
    } catch { }
}

function Test-OrbitOwnChange {
    # $true when Orbit itself changed this service's start type within -60 s / +180 s of the event (audit F5).
    param($Own, [string]$Display, [datetime]$AtUtc)
    foreach ($o in @($Own)) {
        if (-not $o -or [string]$o.display -ne $Display) { continue }
        $d = ($AtUtc - (ConvertTo-OrbitGuardUtc $o.at)).TotalSeconds
        if ($d -ge -60 -and $d -le 180) { return $true }
    }
    return $false
}

function Test-OrbitServiceStaysUp {
    # Running now and still running -Seconds later (a service that starts and dies at once is not "up"). Tests replace it.
    param([string]$Name, [int]$Seconds = 8)
    if (-not (Start-OrbitService -Name $Name -Seconds 30)) { return $false }
    Start-Sleep -Seconds $Seconds
    try { return ([string](Get-Service -Name $Name -ErrorAction Stop).Status -eq 'Running') } catch { return $false }
}

function Get-OrbitFileHash {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
}

# ---------------------------------------------------------------- names
function Get-OrbitMonitorService {
    # The service that runs Orbit's Zabbix agent now: OrbitMonitor, else the old "Zabbix Agent 2", else $null.
    foreach ($n in @($script:OrbitMonitorName, $script:ZabbixLegacyName)) {
        $s = Get-OrbitServiceState -Name $n
        if ($s.Exists) {
            # A disabled OrbitMonitor next to a working "Zabbix Agent 2" (a rename that rolled back): the old one runs it.
            if ($n -eq $script:OrbitMonitorName -and $s.StartType -eq 'disabled') {
                $legacy = Get-OrbitServiceState -Name $script:ZabbixLegacyName
                if ($legacy.Exists -and $legacy.StartType -ne 'disabled') { return $legacy }
            }
            return $s
        }
    }
    return $null
}

function Get-OrbitServiceCommand {
    # The command line the Zabbix MSI gives its own service (-f=false = run as a service), with the renamed exe.
    param([string]$Exe, [string]$Conf)
    return ('"{0}" -c "{1}" -f=false' -f $Exe, $Conf)
}

function Set-OrbitServiceRecovery {
    # Restart after 5 s / 10 s / 60 s, reset after a day, also after a non-crash failure (an error exit). $true = set.
    param([string]$Name)
    $a = Invoke-OrbitSc @('failure', $Name, "reset=", "$script:OrbitRecoveryReset", 'actions=', $script:OrbitRecoveryActions)
    $b = Invoke-OrbitSc @('failureflag', $Name, '1')
    return ($a.Code -eq 0 -and $b.Code -eq 0)
}

function Install-OrbitMonitorService {
    # Zabbix Agent 2 as the service OrbitMonitor ("Orbit Monitor") from OrbitMonitor.exe, a byte-for-byte copy of the
    # signed zabbix_agent2.exe next to it (Authenticode signs the content, not the name, so the copy stays signed).
    # From the old "Zabbix Agent 2" service: the old one is stopped and disabled (kept as the way back), the new one
    # started; only when it runs and still runs a few seconds later is the old one deleted. Otherwise everything goes
    # back: the new service is removed and "Zabbix Agent 2" runs again, so the PC is never left unmonitored.
    # -Restart: the config changed (restart a running OrbitMonitor). Returns renamed | updated | started | rolled_back |
    # no_agent. Throws only when neither service can be made to run.
    param([Parameter(Mandatory = $true)][string]$ZabbixDir, [Parameter(Mandatory = $true)][string]$ConfPath,
        [switch]$Restart, [scriptblock]$Log = { param($m, $l) }, [string]$DataDir)
    $src = Join-Path $ZabbixDir $script:ZabbixExeName
    $dst = Join-Path $ZabbixDir $script:OrbitMonitorExe
    $name = $script:OrbitMonitorName
    if (-not (Test-Path -LiteralPath $src -PathType Leaf)) { & $Log "Orbit Monitor: no $src; nothing to set up" 'WARN'; return 'no_agent' }
    $new = Get-OrbitServiceState -Name $name
    $old = Get-OrbitServiceState -Name $script:ZabbixLegacyName
    $created = $false
    $copied = $false
    # 1. The exe copy (same bytes as the signed original).
    $srcHash = Get-OrbitFileHash $src
    if ((Get-OrbitFileHash $dst) -ne $srcHash) {
        if ($new.Exists -and $new.Status -ne 'Stopped') { [void](Stop-OrbitService -Name $name) }
        Copy-Item -LiteralPath $src -Destination $dst -Force
        $copied = $true
        if ((Get-OrbitFileHash $dst) -ne $srcHash) { throw "Orbit Monitor: $dst is not an exact copy of $src" }
    }
    # 2. The service.
    $cmd = Get-OrbitServiceCommand -Exe $dst -Conf $ConfPath
    if (-not $new.Exists) {
        $r = Invoke-OrbitSc @('create', $name, 'binPath=', $cmd, 'start=', 'auto', 'DisplayName=', $script:OrbitMonitorDisplay, 'obj=', 'LocalSystem')
        if ($r.Code -ne 0) { throw "Orbit Monitor: the service could not be created (sc.exe $($r.Code): $($r.Out))" }
        $created = $true
    } else {
        $r = Invoke-OrbitSc @('config', $name, 'binPath=', $cmd, 'start=', 'auto', 'DisplayName=', $script:OrbitMonitorDisplay)
        if ($r.Code -ne 0) { & $Log "Orbit Monitor: sc.exe config failed ($($r.Code)): $($r.Out)" 'WARN' }
    }
    [void](Invoke-OrbitSc @('description', $name, $script:OrbitMonitorDescription))
    if (-not (Set-OrbitServiceRecovery -Name $name)) { & $Log 'Orbit Monitor: the restart-on-failure actions could not be set' 'WARN' }

    # 3. Switch over from the old service, with the way back.
    if ($old.Exists) {
        # Audit F3: right after the MSI the old service is often START_PENDING, when Windows refuses to stop it. Let it
        # settle (up to 60 s) and stop it; if it still runs, nothing is switched: never two agents, never a running
        # service deleted. "Zabbix Agent 2" stays as it is and the next install tries again.
        [void](Wait-OrbitServiceSettled -Name $script:ZabbixLegacyName -Seconds 60)
        $stopped = Stop-OrbitService -Name $script:ZabbixLegacyName -Seconds 60
        if (-not $stopped -or (Get-OrbitServiceState -Name $script:ZabbixLegacyName).Status -ne 'Stopped') {
            Disable-OrbitMonitorCopy -Created:$created -Copied:$copied -Dst $dst -DataDir $DataDir
            [void](Start-OrbitService -Name $script:ZabbixLegacyName)
            & $Log 'Orbit Monitor: "Zabbix Agent 2" would not stop, so nothing was switched; it keeps running under its old name (the next install tries again)' 'WARN'
            return 'kept_old'
        }
        [void](Invoke-OrbitSc @('config', $script:ZabbixLegacyName, 'start=', 'disabled'))
        Add-OrbitOwnChange -DataDir $DataDir -Display $old.Display
        if (Test-OrbitServiceStaysUp -Name $name) {
            $d = Invoke-OrbitSc @('delete', $script:ZabbixLegacyName)
            if ($d.Code -ne 0) { & $Log "Orbit Monitor: the old service ""Zabbix Agent 2"" could not be removed (sc.exe $($d.Code)); it stays disabled" 'WARN' }
            & $Log 'Zabbix Agent 2 restarted as the service OrbitMonitor ("Orbit Monitor"); the old service "Zabbix Agent 2" was removed'
            return 'renamed'
        }
        # The way back: Zabbix Agent 2 as before; OrbitMonitor removed (this run made it) or disabled (audit F4: never
        # left Automatic, or the watchdog would keep starting it next to the old one).
        Disable-OrbitMonitorCopy -Created:$created -Copied:$copied -Dst $dst -DataDir $DataDir
        [void](Invoke-OrbitSc @('config', $script:ZabbixLegacyName, 'start=', 'auto'))
        Add-OrbitOwnChange -DataDir $DataDir -Display $old.Display
        if (-not (Start-OrbitService -Name $script:ZabbixLegacyName)) { throw 'Orbit Monitor did not start, and Zabbix Agent 2 did not start again either' }
        & $Log 'Orbit Monitor did not stay running: Zabbix Agent 2 runs as before under its old name (rolled back)' 'WARN'
        return 'rolled_back'
    }
    if ($Restart -or $copied -or $new.Status -ne 'Running') {
        [void](Stop-OrbitService -Name $name)
        if (-not (Start-OrbitService -Name $name)) { throw 'Orbit Monitor (Zabbix Agent 2) did not start' }
        & $Log 'Zabbix Agent 2 restarted as Orbit Monitor'
        return $(if ($created) { 'started' } else { 'updated' })
    }
    return 'updated'
}

function Disable-OrbitMonitorCopy {
    # OrbitMonitor out of the way after a switch that did not happen: deleted with its exe copy when this run made it,
    # else set to Disabled (it existed before, e.g. a Zabbix MSI upgrade brought "Zabbix Agent 2" back).
    param([switch]$Created, [switch]$Copied, [string]$Dst, [string]$DataDir)
    $name = $script:OrbitMonitorName
    [void](Stop-OrbitService -Name $name)
    if ($Created) {
        [void](Invoke-OrbitSc @('delete', $name))
        if ($Copied) { try { Remove-Item -LiteralPath $Dst -Force -ErrorAction Stop } catch { } }
    } else {
        [void](Invoke-OrbitSc @('config', $name, 'start=', 'disabled'))
        Add-OrbitOwnChange -DataDir $DataDir -Display $script:OrbitMonitorDisplay
    }
}

function Remove-OrbitMonitorService {
    # Uninstall: stop and remove OrbitMonitor and its exe copy (before the Zabbix MSI is removed). Returns $true when
    # there was one.
    param([string]$ZabbixDir, [scriptblock]$Log = { param($m, $l) })
    $s = Get-OrbitServiceState -Name $script:OrbitMonitorName
    if (-not $s.Exists) { return $false }
    [void](Stop-OrbitService -Name $script:OrbitMonitorName)
    $r = Invoke-OrbitSc @('delete', $script:OrbitMonitorName)
    if ($ZabbixDir) {
        $exe = Join-Path $ZabbixDir $script:OrbitMonitorExe
        for ($i = 0; $i -lt 5 -and (Test-Path -LiteralPath $exe); $i++) {
            try { Remove-Item -LiteralPath $exe -Force -ErrorAction Stop } catch { Start-Sleep -Seconds 1 }
        }
    }
    & $Log "Orbit Monitor service removed (sc.exe $($r.Code))"
    return $true
}

function Set-OrbitMeshNames {
    # The MeshCentral agent's service shown as "Orbit Remote" with Orbit's description and restart actions, only when it
    # is Orbit's own (its .msh names mesh.orbit; another tool's MeshCentral agent is never touched). The service key
    # stays "Mesh Agent". Idempotent. Returns set | same | not_ours | missing.
    param([scriptblock]$Log = { param($m, $l) }, [string]$ServerHost)
    $s = Get-OrbitServiceState -Name $script:OrbitMeshName
    if (-not $s.Exists) { return 'missing' }
    if (-not $PSBoundParameters.ContainsKey('ServerHost')) {
        $ServerHost = $null
        if (Get-Command Read-OrbitMeshSettings -ErrorAction SilentlyContinue) {
            $exe = $null
            if ($s.Image -match '^\s*"([^"]+?\.exe)"' -or $s.Image -match '^\s*([^"]+?\.exe)(\s|$)') { $exe = $Matches[1] }
            if ($exe) { $ServerHost = (Read-OrbitMeshSettings -Path ([IO.Path]::ChangeExtension($exe, '.msh'))).ServerHost }
        }
    }
    if ($ServerHost -ne $script:OrbitMeshServerHost) { return 'not_ours' }
    if ($s.Display -eq $script:OrbitMeshDisplay) { return 'same' }
    [void](Invoke-OrbitSc @('config', $script:OrbitMeshName, 'DisplayName=', $script:OrbitMeshDisplay))
    [void](Invoke-OrbitSc @('description', $script:OrbitMeshName, $script:OrbitMeshDescription))
    [void](Set-OrbitServiceRecovery -Name $script:OrbitMeshName)
    & $Log 'MeshCentral agent: its service is shown as "Orbit Remote" now (the service name stays "Mesh Agent")'
    return 'set'
}

# ---------------------------------------------------------------- the watchdog
function Read-OrbitWatchdogState {
    param([string]$DataDir)
    # Queue: events for Orbit; EventsSince: the last look at the event log; Disabled: what -> last report; Stopped:
    # what -> when it was first seen stopped (the two-look rule); Own: Orbit's own start-type changes (audit F5).
    $s = @{ Queue = @(); EventsSince = $null; Disabled = @{}; Stopped = @{}; Own = @() }
    try {
        $f = Join-Path $DataDir $script:WatchdogStateName
        if (-not (Test-Path -LiteralPath $f)) { return $s }
        $o = [IO.File]::ReadAllText($f) | ConvertFrom-Json
        if ($o.PSObject.Properties['queue']) { $s.Queue = @($o.queue | Where-Object { $null -ne $_ }) }
        if ($o.PSObject.Properties['events_since']) { $s.EventsSince = [string]$o.events_since }
        if ($o.PSObject.Properties['disabled'] -and $o.disabled) { foreach ($p in $o.disabled.PSObject.Properties) { $s.Disabled[$p.Name] = [string]$p.Value } }
        if ($o.PSObject.Properties['stopped'] -and $o.stopped) { foreach ($p in $o.stopped.PSObject.Properties) { $s.Stopped[$p.Name] = [string]$p.Value } }
        if ($o.PSObject.Properties['own']) { $s.Own = @($o.own | Where-Object { $null -ne $_ }) }
    } catch { }
    return $s
}

function Save-OrbitWatchdogState {
    param([string]$DataDir, [hashtable]$State)
    try {
        $q = @($State.Queue | Select-Object -Last $script:WatchdogMaxQueue)
        $stopped = if ($State.ContainsKey('Stopped') -and $State.Stopped) { $State.Stopped } else { @{} }
        $own = if ($State.ContainsKey('Own')) { @($State.Own) } else { @() }
        $doc = [ordered]@{ queue = $q; events_since = $State.EventsSince; disabled = $State.Disabled; stopped = $stopped; own = $own }
        [IO.File]::WriteAllText((Join-Path $DataDir $script:WatchdogStateName), (ConvertTo-Json -InputObject $doc -Depth 6 -Compress), (New-Object Text.UTF8Encoding($false)))
    } catch { }
}

function New-OrbitWatchdogEvent {
    # One event for Orbit: kind service_restarted | service_down (stopped and would not start) | service_killed |
    # service_disabled | app_restarted; what monitor | remote | tray | helper.
    param([string]$Kind, [string]$What, [datetime]$AtUtc, [string]$User, [int]$Count = 0, [string]$Detail)
    $e = [ordered]@{ kind = $Kind; what = $What; at = $AtUtc.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture) }
    if ($User) { $e.user = $User.Substring(0, [Math]::Min(120, $User.Length)) }
    if ($Count -gt 0) { $e.count = $Count }
    if ($Detail) { $e.detail = $Detail.Substring(0, [Math]::Min(300, $Detail.Length)) }
    return [pscustomobject]$e
}

function Get-OrbitServiceEvents {
    # Windows' System log since -SinceUtc: 7031 / 7034 (a service ended unexpectedly) and 7040 (its start type changed),
    # as @{ Id; TimeUtc; Display; Param2; Param3; Sid }. At most 100. Tests replace it.
    param([datetime]$SinceUtc)
    $out = New-Object System.Collections.ArrayList
    try {
        $f = @{ LogName = 'System'; Id = @(7031, 7034, 7040); StartTime = $SinceUtc.ToLocalTime() }
        foreach ($e in @(Get-WinEvent -FilterHashtable $f -MaxEvents 100 -ErrorAction Stop)) {
            $p = @($e.Properties | ForEach-Object { [string]$_.Value })
            [void]$out.Add(@{ Id = [int]$e.Id; TimeUtc = $e.TimeCreated.ToUniversalTime(); Display = $(if ($p.Count -gt 0) { $p[0] } else { '' })
                Param2 = $(if ($p.Count -gt 1) { $p[1] } else { '' }); Param3 = $(if ($p.Count -gt 2) { $p[2] } else { '' })
                Sid = $(if ($e.UserId) { $e.UserId.Value } else { $null }) })
        }
    } catch { }   # no matching events is an error in Get-WinEvent too
    return @($out)
}

function Resolve-OrbitAccount {
    # "DOMAIN\user" of a SID, else the SID. Tests replace it.
    param([string]$Sid)
    if (-not $Sid) { return $null }
    try { return (New-Object Security.Principal.SecurityIdentifier($Sid)).Translate([Security.Principal.NTAccount]).Value } catch { return $Sid }
}

function Invoke-OrbitServiceGuard {
    # One watchdog check (see the top of this file). Returns @{ Lines; Events (new ones) }. Never throws. A lock file
    # keeps Orbit Live and the updater from checking at the same moment.
    # -FromUpdater: the updater's own call (it is the busy process itself, and it runs no install at that point).
    param([Parameter(Mandatory = $true)][string]$DataDir, [datetime]$NowUtc = [datetime]::UtcNow, [switch]$FromUpdater)
    $lines = New-Object System.Collections.Generic.List[string]
    $new = New-Object System.Collections.ArrayList
    # Audit F6: nothing in the first 5 minutes after Windows started (services are still starting).
    if ((Get-OrbitUptimeSeconds) -lt $script:WatchdogBootGrace) { return @{ Lines = @(); Events = @() } }
    $lock = $null
    try { $lock = [IO.File]::Open((Join-Path $DataDir 'watchdog.lock'), 'OpenOrCreate', 'ReadWrite', 'None') } catch { return @{ Lines = @(); Events = @() } }
    try {
        $state = Read-OrbitWatchdogState -DataDir $DataDir
        $watch = @()
        $mon = Get-OrbitMonitorService
        if ($mon) { $watch += @{ What = 'monitor'; State = $mon; Label = $script:OrbitMonitorDisplay } }
        $mesh = Get-OrbitServiceState -Name $script:OrbitMeshName
        if ($mesh.Exists -and $mesh.Display -eq $script:OrbitMeshDisplay) { $watch += @{ What = 'remote'; State = $mesh; Label = $script:OrbitMeshDisplay } }
        # What Windows recorded since the last look (only Orbit's services, by their display names).
        $since = $null
        if ($state.EventsSince) { try { $since = [datetime]::Parse($state.EventsSince, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal) } catch { } }
        if ($null -eq $since -or $since -gt $NowUtc -or ($NowUtc - $since).TotalDays -gt 2) { $since = $NowUtc.AddMinutes(-$script:WatchdogFirstLook) }
        $names = @{ $script:OrbitMonitorDisplay = 'monitor'; $script:ZabbixLegacyName = 'monitor'; $script:OrbitMeshDisplay = 'remote' }
        foreach ($e in @(Get-OrbitServiceEvents -SinceUtc $since)) {
            if ($e.TimeUtc -le $since) { continue }
            $what = $names[[string]$e.Display]
            if (-not $what) { continue }
            if ($e.Id -eq 7031 -or $e.Id -eq 7034) {
                [void]$new.Add((New-OrbitWatchdogEvent -Kind 'service_killed' -What $what -AtUtc $e.TimeUtc -Detail ('{0} ended unexpectedly (ended in Task Manager, or it crashed); Windows starts it again by itself' -f $e.Display)))
            } elseif ($e.Id -eq 7040 -and ([string]$e.Param3) -match 'disabled') {
                if (Test-OrbitOwnChange -Own $state.Own -Display ([string]$e.Display) -AtUtc $e.TimeUtc) { continue }   # Orbit's own change (F5)
                $who = Resolve-OrbitAccount $e.Sid
                [void]$new.Add((New-OrbitWatchdogEvent -Kind 'service_disabled' -What $what -AtUtc $e.TimeUtc -User $who -Detail ('{0}: start type changed from {1} to {2}' -f $e.Display, $e.Param2, $e.Param3)))
                $state.Disabled[$what] = $NowUtc.ToString('o')
            }
        }
        $state.EventsSince = $NowUtc.ToString('o')
        foreach ($w in $watch) {
            $s = $w.State
            if ($s.StartType -eq 'disabled') {
                $last = $null
                if ($state.Disabled.ContainsKey($w.What)) { try { $last = [datetime]::Parse($state.Disabled[$w.What], [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal) } catch { } }
                if ($null -eq $last -or ($NowUtc - $last).TotalHours -ge $script:WatchdogDisabledEvery) {
                    [void]$new.Add((New-OrbitWatchdogEvent -Kind 'service_disabled' -What $w.What -AtUtc $NowUtc -Detail ('{0} is disabled; Orbit does not turn it back on (a Windows administrator did this)' -f $w.Label)))
                    $state.Disabled[$w.What] = $NowUtc.ToString('o')
                    $lines.Add(('watchdog: {0} ({1}) is disabled; left as it is and reported' -f $w.Label, $s.Name))
                }
                continue
            }
            if ($state.Disabled.ContainsKey($w.What)) { $state.Disabled.Remove($w.What) }   # enabled again
            # Only an Automatic service is put back (a Manual one is an administrator's choice too), and only when it
            # was stopped at two looks 60 to 90 s apart (audit F6: a stop/start of Windows, MeshCentral's own
            # self-update or a short restart is never caught).
            if ($s.StartType -ne 'auto' -or $s.Status -ne 'Stopped') { $state.Stopped.Remove($w.What); continue }
            $first = if ($state.Stopped.ContainsKey($w.What)) { ConvertTo-OrbitGuardUtc $state.Stopped[$w.What] } else { [datetime]::MinValue }
            $age = ($NowUtc - $first).TotalSeconds
            if ($first -eq [datetime]::MinValue -or $age -lt 0 -or $age -gt $script:WatchdogLookMax) { $state.Stopped[$w.What] = $NowUtc.ToString('o'); continue }
            if ($age -lt $script:WatchdogSecondLook) { continue }
            if (-not $FromUpdater -and (Test-OrbitAgentBusy)) { continue }   # Orbit's updater / installer at work
            $state.Stopped.Remove($w.What)
            $res = Start-OrbitServiceGuarded -Name $s.Name
            if ($res -eq 'running' -or $res -eq 'shutdown') { continue }   # 1056 / 1115: nothing to report
            $ok = $res -eq 'started'
            $text = if ($ok) { 'was stopped; started it again' } else { 'is stopped and did not start' }
            $lines.Add(('watchdog: {0} ({1}) {2}' -f $w.Label, $s.Name, $text))
            $kind = if ($ok) { 'service_restarted' } else { 'service_down' }
            [void]$new.Add((New-OrbitWatchdogEvent -Kind $kind -What $w.What -AtUtc $NowUtc -Detail ('{0} {1}' -f $w.Label, $text)))
        }
        $state.Queue = @($state.Queue) + @($new)
        Save-OrbitWatchdogState -DataDir $DataDir -State $state
    } catch {
        $lines.Add("watchdog failed: $($_.Exception.Message)")
    } finally { $lock.Dispose() }
    return @{ Lines = @($lines); Events = @($new) }
}

function Add-OrbitWatchdogEvents {
    # Queues events made elsewhere (the session guard's "PC Helper started again"). Never throws.
    param([Parameter(Mandatory = $true)][string]$DataDir, [object[]]$Events)
    if (@($Events).Count -eq 0) { return }
    $lock = $null
    for ($i = 0; $i -lt 10 -and -not $lock; $i++) {
        try { $lock = [IO.File]::Open((Join-Path $DataDir 'watchdog.lock'), 'OpenOrCreate', 'ReadWrite', 'None') } catch { Start-Sleep -Milliseconds 200 }
    }
    if (-not $lock) { return }
    try {
        $state = Read-OrbitWatchdogState -DataDir $DataDir
        $state.Queue = @($state.Queue) + @($Events)
        Save-OrbitWatchdogState -DataDir $DataDir -State $state
    } finally { $lock.Dispose() }
}

function New-OrbitWatchdogBody {
    # The report: UTF-8 JSON {device_key, events}.
    param([string]$DeviceKey, [object[]]$Events)
    $doc = [ordered]@{ device_key = $DeviceKey; events = @($Events) }
    return , ((New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json -InputObject $doc -Depth 5 -Compress)))
}

function Send-OrbitWatchdogQueue {
    # Sends the queued events with -Send { param([byte[]]$Body) -> HTTP status (0 = no answer) } and empties the queue
    # when Orbit took them (204). Returns sent | empty | failed | busy.
    param([Parameter(Mandatory = $true)][string]$DataDir, [Parameter(Mandatory = $true)][string]$DeviceKey, [Parameter(Mandatory = $true)][scriptblock]$Send)
    $lock = $null
    try { $lock = [IO.File]::Open((Join-Path $DataDir 'watchdog.lock'), 'OpenOrCreate', 'ReadWrite', 'None') } catch { return 'busy' }
    try {
        $state = Read-OrbitWatchdogState -DataDir $DataDir
        $q = @($state.Queue | Select-Object -Last $script:WatchdogMaxQueue)
        if ($q.Count -eq 0) { return 'empty' }
        $status = 0
        try { $status = [int](& $Send (New-OrbitWatchdogBody -DeviceKey $DeviceKey -Events $q)) } catch { $status = 0 }
        if ($status -eq 204 -or $status -eq 200) {
            $state.Queue = @()
            Save-OrbitWatchdogState -DataDir $DataDir -State $state
            return 'sent'
        }
        if ($status -eq 422) {   # a queue Orbit can't read is dropped, not sent forever
            $state.Queue = @()
            Save-OrbitWatchdogState -DataDir $DataDir -State $state
        }
        return 'failed'
    } finally { $lock.Dispose() }
}

# ---------------------------------------------------------------- the monitor side-step (23 Oct 2026)
# WIN-LPVG9A2P1IB: the old OrbitMonitor process became a zombie (taskkill said "no running instance" but it stayed listed),
# kept zabbix_agent2.buffer.db open and the service stayed STOP_PENDING, so every update failed. Nothing but a restart
# ends such a process, and a restart is not allowed in office hours. The side-step: the config gets its own buffer file,
# control socket and log file, OrbitMonitor is disabled and a fresh agent runs as the service "Zabbix Agent 2". A marker
# (C:\ProgramData\Orbit\monitor-sidestep.json) records it; after the next restart the normal setup comes back
# (Restore-OrbitMonitorSidestep). Same logic as the server's "Restart Orbit services" script (restart_services.py).
$script:SidestepFileName = 'monitor-sidestep.json'
$script:SidestepBufferName = 'zabbix_agent2.buffer2.db'

function Get-OrbitSidestepFile { param([string]$DataDir) return (Join-Path $DataDir $script:SidestepFileName) }

function Get-OrbitBootUtc {
    # When Windows started. Tests replace it.
    return [datetime]::UtcNow.AddSeconds(-(Get-OrbitUptimeSeconds))
}

function Get-OrbitMonitorProcesses {
    # The Zabbix agent processes (OrbitMonitor / zabbix_agent2) that exist now. Tests replace it.
    return @(Get-Process -Name 'OrbitMonitor', 'zabbix_agent2' -ErrorAction SilentlyContinue)
}

function Get-OrbitSidestepValues {
    param([string]$Dir, [string]$DataDir)
    return [ordered]@{
        'PersistentBufferFile' = (Join-Path $DataDir $script:SidestepBufferName)
        'ControlSocket' = '\\.\pipe\orbit-agent2.sock'
        'LogFile' = (Join-Path $Dir 'zabbix_agent2b.log')
    }
}

function Set-OrbitConfKeys {
    # Sets "Key=value" lines in config text (replaced when there, else added).
    param([string]$Text, $Values)
    foreach ($k in $Values.Keys) {
        $line = $k + '=' + $Values[$k]
        $re = '(?m)^[ \t]*' + [regex]::Escape($k) + '[ \t]*=.*$'
        if ([regex]::IsMatch($Text, $re)) { $Text = [regex]::Replace($Text, $re, $line.Replace('$', '$$')) }
        else { $Text = $Text.TrimEnd() + "`r`n" + $line + "`r`n" }
    }
    return $Text
}

function Read-OrbitSidestep {
    # The marker as an object, or $null.
    param([string]$DataDir)
    try { return ([IO.File]::ReadAllText((Get-OrbitSidestepFile $DataDir)) | ConvertFrom-Json) } catch { return $null }
}

function Test-OrbitMonitorStuck {
    # $true when the monitor can't be made to run in the normal way: its service is STOP_PENDING / START_PENDING or not
    # running while an agent process is still there, or starting it failed because the buffer file is in use.
    param($State, [string]$StartError)
    if ($StartError -match '(?i)another process|being used|buffer\.db') { return $true }
    if (-not $State) { return $false }
    $procs = @(Get-OrbitMonitorProcesses)
    if ($procs.Count -eq 0) { return $false }
    return ([string]$State.Status -ne 'Running')
}

function Invoke-OrbitMonitorSidestep {
    # Returns done | already | no_agent | no_alternative | failed. Never throws. The PC is never restarted.
    param([string]$ZabbixDir, [string]$ConfPath, [string]$DataDir, [string]$Reason, [string]$StuckName = 'OrbitMonitor', [scriptblock]$Log = { param($m, $l) })
    try {
        if (Test-Path -LiteralPath (Get-OrbitSidestepFile $DataDir)) { return 'already' }
        if ($StuckName -eq $script:ZabbixLegacyName) { & $Log 'Orbit Monitor side-step: the stuck service is "Zabbix Agent 2" itself; no second service to use' 'WARN'; return 'no_alternative' }
        $agent = Join-Path $ZabbixDir $script:ZabbixExeName
        if (-not (Test-Path -LiteralPath $agent -PathType Leaf)) { & $Log "Orbit Monitor side-step: $agent is missing" 'WARN'; return 'no_agent' }
        if (-not (Test-Path -LiteralPath $ConfPath -PathType Leaf)) { & $Log "Orbit Monitor side-step: $ConfPath is missing" 'WARN'; return 'no_agent' }
        $mon = Get-OrbitServiceState -Name $script:OrbitMonitorName
        $legacy = Get-OrbitServiceState -Name $script:ZabbixLegacyName
        $createdLegacy = -not $legacy.Exists
        $text = [IO.File]::ReadAllText($ConfPath)
        $backup = $ConfPath + '.before-sidestep'
        if (-not (Test-Path -LiteralPath $backup)) { Copy-Item -LiteralPath $ConfPath -Destination $backup -Force }
        [IO.File]::WriteAllText($ConfPath, (Set-OrbitConfKeys -Text $text -Values (Get-OrbitSidestepValues -Dir $ZabbixDir -DataDir $DataDir)), (New-Object Text.UTF8Encoding($false)))
        $disabledMon = $false
        if ($mon.Exists) {
            [void](Invoke-OrbitSc @('config', $script:OrbitMonitorName, 'start=', 'disabled'))
            Add-OrbitOwnChange -DataDir $DataDir -Display $mon.Display
            $disabledMon = $true
        }
        $cmd = Get-OrbitServiceCommand -Exe $agent -Conf $ConfPath
        if ($createdLegacy) {
            $r = Invoke-OrbitSc @('create', $script:ZabbixLegacyName, 'binPath=', $cmd, 'start=', 'auto', 'DisplayName=', $script:ZabbixLegacyName)
        } else {
            $r = Invoke-OrbitSc @('config', $script:ZabbixLegacyName, 'binPath=', $cmd, 'start=', 'auto')
        }
        $ok = ($r.Code -eq 0)
        if ($ok) { [void](Set-OrbitServiceRecovery -Name $script:ZabbixLegacyName); $ok = Start-OrbitService -Name $script:ZabbixLegacyName }
        if (-not $ok) {
            # Back as it was: the fresh service goes, the old one is enabled again, the config is the old one.
            [void](Stop-OrbitService -Name $script:ZabbixLegacyName)
            if ($createdLegacy) { [void](Invoke-OrbitSc @('delete', $script:ZabbixLegacyName)) } else { [void](Invoke-OrbitSc @('config', $script:ZabbixLegacyName, 'start=', 'disabled')) }
            if ($disabledMon) { [void](Invoke-OrbitSc @('config', $script:OrbitMonitorName, 'start=', 'auto')); Add-OrbitOwnChange -DataDir $DataDir -Display $mon.Display }
            [IO.File]::WriteAllText($ConfPath, $text, (New-Object Text.UTF8Encoding($false)))
            & $Log "Orbit Monitor side-step: the fresh monitor did not start ($($r.Out)); everything is back as it was" 'WARN'
            return 'failed'
        }
        $marker = [ordered]@{
            at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
            boot_utc = (Get-OrbitBootUtc).ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
            reason = $(if ($Reason) { $Reason.Substring(0, [Math]::Min(300, $Reason.Length)) } else { '' })
            dir = $ZabbixDir; conf = $ConfPath; stuck = $StuckName; legacy_created = $createdLegacy; monitor_disabled = $disabledMon
            restore_failed_boot = $null
        }
        [IO.File]::WriteAllText((Get-OrbitSidestepFile $DataDir), ($marker | ConvertTo-Json), (New-Object Text.UTF8Encoding($false)))
        & $Log "Orbit Monitor side-step: the monitor was stuck ($Reason); a fresh one runs as 'Zabbix Agent 2' with its own buffer file (no restart needed; the normal setup comes back after the next restart)" 'WARN'
        return 'done'
    } catch {
        & $Log "Orbit Monitor side-step failed: $($_.Exception.Message)" 'WARN'
        return 'failed'
    }
}

function Test-OrbitSidestepOver {
    # $true when a side-step is on and Windows has started again since (the stuck process is gone then), and the last
    # try to go back did not already fail in this same boot.
    param([string]$DataDir)
    $m = Read-OrbitSidestep -DataDir $DataDir
    if (-not $m) { return $false }
    $boot = Get-OrbitBootUtc
    $was = ConvertTo-OrbitGuardUtc $m.boot_utc
    if (($boot - $was).TotalSeconds -lt 120) { return $false }
    if ($m.restore_failed_boot) {
        $f = ConvertTo-OrbitGuardUtc $m.restore_failed_boot
        if ([math]::Abs(($boot - $f).TotalSeconds) -lt 120) { return $false }
    }
    return $true
}

function Restore-OrbitMonitorSidestep {
    # Undoes the side-step: the fresh service goes, OrbitMonitor runs again with the normal file names, the marker goes.
    # -KeepConf: the caller (the installer) writes a fresh config itself. Returns restored | none | failed. Never throws.
    param([string]$DataDir, [switch]$KeepConf, [scriptblock]$Log = { param($m, $l) })
    try {
        $m = Read-OrbitSidestep -DataDir $DataDir
        if (-not $m) { return 'none' }
        $legacyName = $script:ZabbixLegacyName
        [void](Stop-OrbitService -Name $legacyName)
        [void](Invoke-OrbitSc @('config', $legacyName, 'start=', 'disabled'))
        $mon = Get-OrbitServiceState -Name $script:OrbitMonitorName
        $conf = [string]$m.conf
        if (-not $KeepConf -and $conf -and (Test-Path -LiteralPath $conf)) {
            $bk = $conf + '.before-sidestep'
            if (Test-Path -LiteralPath $bk) { Copy-Item -LiteralPath $bk -Destination $conf -Force }
        }
        if ($mon.Exists) {
            [void](Invoke-OrbitSc @('config', $script:OrbitMonitorName, 'start=', 'auto'))
            Add-OrbitOwnChange -DataDir $DataDir -Display $mon.Display
            if (-not (Start-OrbitService -Name $script:OrbitMonitorName)) {
                # The way back did not work: the side-step stays on, and is not tried again in this boot.
                [void](Invoke-OrbitSc @('config', $script:OrbitMonitorName, 'start=', 'disabled'))
                [void](Invoke-OrbitSc @('config', $legacyName, 'start=', 'auto'))
                [void](Start-OrbitService -Name $legacyName)
                $m.restore_failed_boot = (Get-OrbitBootUtc).ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
                [IO.File]::WriteAllText((Get-OrbitSidestepFile $DataDir), ($m | ConvertTo-Json), (New-Object Text.UTF8Encoding($false)))
                & $Log 'Orbit Monitor side-step: OrbitMonitor did not start after the restart; the side-step stays on' 'WARN'
                return 'failed'
            }
            if ($m.legacy_created) { [void](Invoke-OrbitSc @('delete', $legacyName)) }
        } else {
            # No OrbitMonitor service to go back to: "Zabbix Agent 2" keeps running, with the normal config.
            [void](Invoke-OrbitSc @('config', $legacyName, 'start=', 'auto'))
            [void](Start-OrbitService -Name $legacyName)
        }
        try { Remove-Item -LiteralPath (Join-Path $DataDir $script:SidestepBufferName) -Force -ErrorAction Stop } catch { }
        Remove-Item -LiteralPath (Get-OrbitSidestepFile $DataDir) -Force -ErrorAction SilentlyContinue
        & $Log 'Orbit Monitor side-step undone: OrbitMonitor runs again with the normal file names' 'INFO'
        return 'restored'
    } catch {
        & $Log "Orbit Monitor side-step could not be undone: $($_.Exception.Message)" 'WARN'
        return 'failed'
    }
}

# ---------------------------------------------------------------- a side-step without a marker (agent 0.7.8, O126)
# WIN-LPVG9A2P1IB, 24 Oct 2026: the 0.7.7 update failed and rolled back. A side-step had been made by hand (and the
# server's "Restart Orbit services" makes one the same way): "Zabbix Agent 2" ran with the side-step's own names
# (zabbix_agent2.buffer2.db, \\.\pipe\orbit-agent2.sock, zabbix_agent2b.log), OrbitMonitor was disabled, and there was no
# monitor-sidestep.json. The installer then wrote the normal config, stopped the working monitor and kept retrying the
# stuck OrbitMonitor. Now such a side-step is found and adopted: the marker is written, so the normal side-step rules
# apply (keep it until Windows has restarted, then go back to OrbitMonitor).
$script:SidestepNamesRe = '(?i)zabbix_agent2\.buffer2\.db|orbit-agent2|zabbix_agent2b'

function Get-OrbitServiceImageParts {
    # The exe and the -c config of a service command line: @{ Exe; Conf } (either $null when not readable).
    param([string]$Image)
    $exe = $null; $conf = $null
    $m = [regex]::Match([string]$Image, '^\s*"([^"]+\.exe)"')
    if (-not $m.Success) { $m = [regex]::Match([string]$Image, '^\s*(\S+\.exe)') }
    if ($m.Success) { $exe = $m.Groups[1].Value }
    $c = [regex]::Match([string]$Image, '(?i)-c\s+"?([^"]+?\.conf)"?(\s|$)')
    if ($c.Success) { $conf = $c.Groups[1].Value }
    return @{ Exe = $exe; Conf = $conf }
}

function Find-OrbitHandSidestep {
    # A side-step that is running without Orbit's marker: "Zabbix Agent 2" exists and is not disabled, OrbitMonitor is
    # missing, disabled or not running, and the side-step's names are in the config "Zabbix Agent 2" reads (or in its
    # program name), or its own buffer file is there. Returns @{ Conf; Exe; Signs } or $null. Never throws.
    param([string]$DataDir, [string]$ConfPath)
    try {
        if (Read-OrbitSidestep -DataDir $DataDir) { return $null }
        $legacy = Get-OrbitServiceState -Name $script:ZabbixLegacyName
        if (-not $legacy.Exists -or $legacy.StartType -eq 'disabled') { return $null }
        $mon = Get-OrbitServiceState -Name $script:OrbitMonitorName
        if ($mon.Exists -and $mon.StartType -ne 'disabled' -and [string]$mon.Status -eq 'Running') { return $null }
        $parts = Get-OrbitServiceImageParts -Image $legacy.Image
        $conf = if ($parts.Conf) { $parts.Conf } else { $ConfPath }
        $signs = @()
        if ($conf -and (Test-Path -LiteralPath $conf -PathType Leaf)) {
            $text = [IO.File]::ReadAllText($conf)
            foreach ($l in ($text -split "`r?`n")) {
                if ($l -match '^\s*(PersistentBufferFile|ControlSocket|LogFile)\s*=' -and $l -match $script:SidestepNamesRe) { $signs += ('config: ' + $l.Trim()) }
            }
        }
        if ($parts.Exe -and ([IO.Path]::GetFileName($parts.Exe) -match $script:SidestepNamesRe)) { $signs += ('program: ' + $parts.Exe) }
        if ($DataDir -and (Test-Path -LiteralPath (Join-Path $DataDir $script:SidestepBufferName))) { $signs += ('buffer file: ' + $script:SidestepBufferName) }
        if ($signs.Count -eq 0) { return $null }
        return @{ Conf = $conf; Exe = $parts.Exe; Signs = $signs; Legacy = $legacy; Monitor = $mon }
    } catch { return $null }
}

function Register-OrbitHandSidestep {
    # Adopts a side-step made without the marker (Find-OrbitHandSidestep). Returns none | adopted | failed. Never throws.
    # - The marker is written, so the installer keeps the side-step's names in the config it writes and leaves
    #   OrbitMonitor alone, and Orbit Doctor / the next install go back to OrbitMonitor after a restart of Windows.
    # - A stuck monitor process still there (an OrbitMonitor / zabbix_agent2 process that is not "Zabbix Agent 2"'s own):
    #   it stays on until Windows has restarted. None: the stuck process is already gone, so the marker is dated before
    #   this boot and the caller's normal rule takes it back to OrbitMonitor now (and keeps the side-step if that fails).
    # - "Zabbix Agent 2" is pointed at the normal program and -ConfPath when it ran another copy or another config (the
    #   installer writes that config with the side-step's names); OrbitMonitor is set to disabled if it was not.
    param([string]$ZabbixDir, [string]$ConfPath, [string]$DataDir, [scriptblock]$Log = { param($m, $l) })
    try {
        $f = Find-OrbitHandSidestep -DataDir $DataDir -ConfPath $ConfPath
        if (-not $f) { return 'none' }
        & $Log ("Orbit Monitor: found a side-step made without Orbit's marker ('Zabbix Agent 2' runs the monitor; " + ($f.Signs -join '; ') + "); adopting it") 'WARN'
        $legacyPid = Get-OrbitServicePid -QueryText ((Invoke-OrbitSc @('queryex', $script:ZabbixLegacyName)).Out)
        $stray = @(Get-OrbitMonitorProcesses | Where-Object { [int]$_.Id -ne $legacyPid })
        $boot = Get-OrbitBootUtc
        $bootFor = if ($stray.Count -gt 0) { $boot } else { $boot.AddDays(-1) }
        # The normal program and config, when it ran something else.
        $std = Join-Path $ZabbixDir $script:ZabbixExeName
        $repointed = $false
        $sameConf = ($f.Conf -and $ConfPath -and ([IO.Path]::GetFullPath($f.Conf) -ieq [IO.Path]::GetFullPath($ConfPath)))
        $sameExe = ($f.Exe -and ([IO.Path]::GetFullPath($f.Exe) -ieq [IO.Path]::GetFullPath($std)))
        if ((-not $sameConf -or -not $sameExe) -and (Test-Path -LiteralPath $std -PathType Leaf)) {
            $r = Invoke-OrbitSc @('config', $script:ZabbixLegacyName, 'binPath=', (Get-OrbitServiceCommand -Exe $std -Conf $ConfPath))
            if ($r.Code -eq 0) { $repointed = $true; & $Log "Orbit Monitor: 'Zabbix Agent 2' now runs $std with $ConfPath (was: $($f.Legacy.Image))" 'INFO' }
            else { & $Log "Orbit Monitor: 'Zabbix Agent 2' could not be pointed at the normal config (sc.exe $($r.Code)); it keeps its own" 'WARN' }
        }
        $disabledMon = $false
        if ($f.Monitor.Exists -and $f.Monitor.StartType -ne 'disabled') {
            [void](Invoke-OrbitSc @('config', $script:OrbitMonitorName, 'start=', 'disabled'))
            Add-OrbitOwnChange -DataDir $DataDir -Display $f.Monitor.Display
            $disabledMon = $true
        }
        $marker = [ordered]@{
            at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
            boot_utc = $bootFor.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
            reason = ('found without a marker: ' + ($f.Signs -join '; ')).Substring(0, [Math]::Min(300, ('found without a marker: ' + ($f.Signs -join '; ')).Length))
            dir = $ZabbixDir; conf = $ConfPath; stuck = $script:OrbitMonitorName
            # The normal setup has OrbitMonitor only: "Zabbix Agent 2" goes once OrbitMonitor runs again.
            legacy_created = [bool]$f.Monitor.Exists; monitor_disabled = ($disabledMon -or [bool]$f.Monitor.Exists)
            restore_failed_boot = $null; adopted = $true; stuck_process = ($stray.Count -gt 0); repointed = $repointed
            hand_image = [string]$f.Legacy.Image
        }
        [IO.File]::WriteAllText((Get-OrbitSidestepFile $DataDir), ($marker | ConvertTo-Json), (New-Object Text.UTF8Encoding($false)))
        if ($stray.Count -gt 0) {
            & $Log "Orbit Monitor: side-step adopted; the stuck monitor process ($(@($stray | ForEach-Object { $_.Id }) -join ', ')) is still there, so it stays on until Windows restarts" 'WARN'
        } else {
            & $Log 'Orbit Monitor: side-step adopted; no stuck monitor process is left, so the normal setup (OrbitMonitor) comes back now' 'INFO'
        }
        return 'adopted'
    } catch {
        & $Log "Orbit Monitor: a side-step without a marker could not be adopted: $($_.Exception.Message); the running monitor is left as it is" 'WARN'
        return 'failed'
    }
}