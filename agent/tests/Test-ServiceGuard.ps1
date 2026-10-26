#Requires -Version 5.1
<#
.SYNOPSIS
    Tests updater\ServiceGuard.ps1 (T12): the rename of Zabbix Agent 2 to the service OrbitMonitor with its way back,
    the "Orbit Remote" name of Orbit's MeshCentral agent, restart actions, the service watchdog and its report queue,
    and how the installer, the updater and Orbit Live use them. No admin rights; no real service is touched.

.DESCRIPTION
    Every service call goes to a fake service table (sc.exe, start, stop, the System log are replaced). Real files only in
    a %TEMP% folder (the exe copy and its hash, the state file, the lock file).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-ServiceGuard.ps1
#>
[CmdletBinding()]
param([switch]$Keep)

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Guard = Join-Path $Agent 'updater\ServiceGuard.ps1'
$Installer = Join-Path $Agent 'installer\Install-Orbit.ps1'
$Updater = Join-Path $Agent 'updater\updater.ps1'
$Live = Join-Path $Agent 'updater\OrbitLive.ps1'
$Root = Join-Path $env:TEMP ('orbit-svcguard-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

try {
    # ------------------------------------------------------------ 1. parser
    $bad = @()
    foreach ($f in @($Guard, $Installer, $Updater, $Live, $PSCommandPath)) {
        $errs = $null; $tok = $null
        [void][Management.Automation.Language.Parser]::ParseFile($f, [ref]$tok, [ref]$errs)
        if ($errs -and @($errs).Count) { $bad += ('{0}: {1}' -f (Split-Path -Leaf $f), @($errs)[0].Message) }
    }
    Add-Result 'changed scripts parse' ($bad.Count -eq 0) ($bad -join '; ')

    . $Guard

    # ------------------------------------------------------------ 1b. sc.exe arguments (the real quoting, read-only sc.exe)
    $echoExe = Join-Path $Root 'argv-echo.exe'
    Add-Type -TypeDefinition 'public static class ArgvEcho { public static void Main(string[] a) { foreach (string s in a) System.Console.WriteLine("[" + s + "]"); } }' -OutputAssembly $echoExe -OutputType ConsoleApplication
    $want = @('create', 'OrbitMonitor', 'binPath=', '"C:\Program Files\Zabbix Agent 2\OrbitMonitor.exe" -c "C:\Program Files\Zabbix Agent 2\zabbix_agent2.conf" -f=false', 'DisplayName=', 'Orbit Monitor', 'C:\dir\', "it's")
    $psi = New-Object Diagnostics.ProcessStartInfo $echoExe, ((@($want) | ForEach-Object { ConvertTo-OrbitArg $_ }) -join ' ')
    $psi.UseShellExecute = $false; $psi.RedirectStandardOutput = $true; $psi.CreateNoWindow = $true
    $p = [Diagnostics.Process]::Start($psi); $echo = $p.StandardOutput.ReadToEnd(); $p.WaitForExit()
    $got = @($echo -split "`r?`n" | Where-Object { $_ } | ForEach-Object { $_.Substring(1, $_.Length - 2) })
    Add-Result 'sc.exe arguments: the binPath with its inner quotes reaches the program exactly (PS 5.1 alone would break it)' ((@($got) -join '|') -eq (@($want) -join '|')) ($got -join ' | ')
    $q = Invoke-OrbitSc @('qc', 'Schedule')
    Add-Result 'sc.exe runs (read-only query of the Task Scheduler service)' ($q.Code -eq 0 -and $q.Out -match 'SERVICE_NAME: Schedule') $q.Out
    # A hung monitoring service (22 Oct 2026): its PID comes from sc.exe queryex, and only the Zabbix agent's own process
    # is ever ended. Task Scheduler runs in svchost: Stop-OrbitHungService must refuse it and end nothing.
    Add-Result 'sc queryex: the PID is read; no PID line = 0' ((Get-OrbitServicePid -QueryText "SERVICE_NAME: x`r`n        PID                : 4321`r`n") -eq 4321 -and (Get-OrbitServicePid -QueryText 'STATE : 1 STOPPED') -eq 0)
    $sched = Get-OrbitServicePid -QueryText (Invoke-OrbitSc @('queryex', 'Schedule')).Out
    Add-Result 'hung-service stop refuses a process that is not the Zabbix agent (svchost of Task Scheduler stays running)' ((-not (Stop-OrbitHungService -Name 'Schedule')) -and $sched -gt 0 -and $null -ne (Get-Process -Id $sched -ErrorAction SilentlyContinue)) "pid $sched"

    # ------------------------------------------------------------ 2. the fake service manager
    $script:Svc = @{}
    $script:Calls = New-Object System.Collections.Generic.List[string]
    $script:StaysUp = $true
    $script:StartWorks = @{}
    function New-Svc([string]$Name, [string]$Status = 'Running', [string]$Start = 'auto', [string]$Display = $Name, [string]$Image = '') {
        $script:Svc[$Name] = @{ Name = $Name; Exists = $true; Status = $Status; StartType = $Start; Display = $Display; Image = $Image }
    }
    function Get-OrbitServiceState { param([string]$Name)
        if ($script:Svc.ContainsKey($Name)) { return $script:Svc[$Name].Clone() }
        return @{ Name = $Name; Exists = $false; Status = $null; StartType = $null; Display = $null; Image = $null }
    }
    function Invoke-OrbitSc { param([string[]]$ArgList)
        $script:Calls.Add(($ArgList -join ' '))
        $verb = $ArgList[0]; $name = $ArgList[1]
        $opts = @{}; for ($i = 2; $i + 1 -lt $ArgList.Count; $i += 2) { $opts[$ArgList[$i].TrimEnd('=')] = $ArgList[$i + 1] }
        switch ($verb) {
            'create' { New-Svc $name 'Stopped' $opts['start'] $opts['DisplayName'] $opts['binPath'] }
            'config' {
                if (-not $script:Svc.ContainsKey($name)) { return @{ Code = 1060; Out = 'does not exist' } }
                if ($opts.ContainsKey('start')) { $script:Svc[$name].StartType = $opts['start'] }
                if ($opts.ContainsKey('DisplayName')) { $script:Svc[$name].Display = $opts['DisplayName'] }
                if ($opts.ContainsKey('binPath')) { $script:Svc[$name].Image = $opts['binPath'] }
            }
            'delete' { if ($script:Svc.ContainsKey($name)) { $script:Svc.Remove($name) } else { return @{ Code = 1060; Out = 'does not exist' } } }
        }
        return @{ Code = 0; Out = '[SC] SUCCESS' }
    }
    function Start-OrbitService { param([string]$Name, [int]$Seconds = 30)
        $script:Calls.Add("start $Name")
        if (-not $script:Svc.ContainsKey($Name) -or $script:Svc[$Name].StartType -eq 'disabled') { return $false }
        if ($script:StartWorks.ContainsKey($Name) -and -not $script:StartWorks[$Name]) { return $false }
        $script:Svc[$Name].Status = 'Running'; return $true
    }
    $script:WontStop = @{}
    function Stop-OrbitService { param([string]$Name, [int]$Seconds = 30)
        $script:Calls.Add("stop $Name")
        if ($script:WontStop.ContainsKey($Name)) { return $false }
        if ($script:Svc.ContainsKey($Name)) { $script:Svc[$Name].Status = 'Stopped' }
        return $true
    }
    function Wait-OrbitServiceSettled { param([string]$Name, [int]$Seconds = 60)
        $script:Calls.Add("settle $Name")
        if ($script:Svc.ContainsKey($Name) -and $script:Svc[$Name].Status -eq 'StartPending' -and -not $script:WontStop.ContainsKey($Name)) { $script:Svc[$Name].Status = 'Running' }
        if ($script:Svc.ContainsKey($Name)) { return $script:Svc[$Name].Status } else { return 'Missing' }
    }
    $script:GuardStart = @{}   # name -> started | running | shutdown | failed (default started)
    function Start-OrbitServiceGuarded { param([string]$Name, [int]$Seconds = 30)
        $script:Calls.Add("guardstart $Name")
        $r = if ($script:GuardStart.ContainsKey($Name)) { $script:GuardStart[$Name] } else { 'started' }
        if ($r -eq 'started' -or $r -eq 'running') { $script:Svc[$Name].Status = 'Running' }
        return $r
    }
    $script:Uptime = 3600
    function Get-OrbitUptimeSeconds { return $script:Uptime }
    $script:Busy = $false
    function Test-OrbitAgentBusy { return $script:Busy }
    function Test-OrbitServiceStaysUp { param([string]$Name, [int]$Seconds = 8)
        $script:Calls.Add("staysup $Name")
        if (-not (Start-OrbitService -Name $Name)) { return $false }
        if (-not $script:StaysUp) { $script:Svc[$Name].Status = 'Stopped'; return $false }
        return $true
    }
    $script:FakeEvents = @()
    function Get-OrbitServiceEvents { param([datetime]$SinceUtc) return @($script:FakeEvents) }
    function Resolve-OrbitAccount { param([string]$Sid) if ($Sid) { return 'OFFICE\amit' } return $null }
    $logLines = New-Object System.Collections.Generic.List[string]
    $log = { param($m, $l) $logLines.Add(('{0}|{1}' -f $(if ($l) { $l } else { 'INFO' }), $m)) }

    $zdir = Join-Path $Root 'Zabbix Agent 2'
    New-Item -ItemType Directory -Path $zdir | Out-Null
    $zexe = Join-Path $zdir 'zabbix_agent2.exe'
    $conf = Join-Path $zdir 'zabbix_agent2.conf'
    [IO.File]::WriteAllText($zexe, 'signed zabbix agent 7.0.31')
    [IO.File]::WriteAllText($conf, 'Hostname=x')
    $monExe = Join-Path $zdir 'OrbitMonitor.exe'
    $wantCmd = '"{0}" -c "{1}" -f=false' -f $monExe, $conf

    # ------------------------------------------------------------ 3. the rename with its way back
    New-Svc 'Zabbix Agent 2' 'Running' 'auto' 'Zabbix Agent 2' ('"{0}" -c "{1}" -f=false' -f $zexe, $conf)
    $r = Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Restart -Log $log
    $m = $script:Svc['OrbitMonitor']
    Add-Result 'rename: OrbitMonitor ("Orbit Monitor") runs a byte-for-byte copy with the MSI''s command line; the old service is removed' (
        $r -eq 'renamed' -and $m -and $m.Display -eq 'Orbit Monitor' -and $m.Image -eq $wantCmd -and $m.StartType -eq 'auto' -and $m.Status -eq 'Running' -and
        -not $script:Svc.ContainsKey('Zabbix Agent 2') -and (Get-FileHash $monExe).Hash -eq (Get-FileHash $zexe).Hash) "$r $($m.Image)"
    $callText = $script:Calls -join ' / '
    Add-Result 'rename: description, restart after 5 s / 10 s / 60 s (reset after a day), also after an error exit' (
        $callText -match "description OrbitMonitor Orbit: sends this PC's health to IT\. Don't stop it\." -and
        $callText -match 'failure OrbitMonitor reset= 86400 actions= restart/5000/restart/10000/restart/60000' -and $callText -match 'failureflag OrbitMonitor 1') $callText
    $iStop = $script:Calls.IndexOf('stop Zabbix Agent 2'); $iDis = $script:Calls.IndexOf('config Zabbix Agent 2 start= disabled'); $iUp = $script:Calls.IndexOf('staysup OrbitMonitor'); $iDel = $script:Calls.IndexOf('delete Zabbix Agent 2')
    Add-Result 'rename: the old one is stopped and disabled first, deleted only after the new one stays up (never two agents at once)' ($iStop -ge 0 -and $iStop -lt $iDis -and $iDis -lt $iUp -and $iUp -lt $iDel) "$iStop $iDis $iUp $iDel"
    Add-Result 'rename: the log line Orbit Setup''s progress bar looks for ("Zabbix Agent 2 restarted")' (@($logLines | Where-Object { $_ -match '^INFO\|Zabbix Agent 2 restarted as the service OrbitMonitor' }).Count -eq 1) ($logLines -join ' / ')

    # Way back: OrbitMonitor does not stay up -> removed, Zabbix Agent 2 as before.
    $script:Svc = @{}; $script:Calls.Clear(); $logLines.Clear(); Remove-Item $monExe -Force
    New-Svc 'Zabbix Agent 2' 'Running' 'auto' 'Zabbix Agent 2'
    $script:StaysUp = $false
    $r = Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Restart -Log $log
    $z = $script:Svc['Zabbix Agent 2']
    Add-Result 'way back: the new service and its exe copy are removed; Zabbix Agent 2 is automatic and running again' (
        $r -eq 'rolled_back' -and -not $script:Svc.ContainsKey('OrbitMonitor') -and -not (Test-Path $monExe) -and $z.StartType -eq 'auto' -and $z.Status -eq 'Running' -and
        @($logLines | Where-Object { $_ -match '^WARN\|Orbit Monitor did not stay running.*rolled back' }).Count -eq 1) "$r $($z.StartType) $($z.Status)"
    $script:Svc = @{}; $script:Calls.Clear()
    New-Svc 'Zabbix Agent 2' 'Running' 'auto' 'Zabbix Agent 2'
    $script:StartWorks = @{ 'Zabbix Agent 2' = $false }
    $threw = $false
    try { [void](Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Log $log) } catch { $threw = $_.Exception.Message -match 'did not start again either' }
    Add-Result 'way back fails too: a clear error (the installer then reports it; never silent)' $threw
    $script:StartWorks = @{}; $script:StaysUp = $true

    # Already renamed: nothing to do, or a restart for a new config, or a new exe after a Zabbix MSI upgrade.
    $script:Svc = @{}; $script:Calls.Clear()
    [void](Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Log $log)   # fresh: no old service
    $fresh = $script:Svc['OrbitMonitor']
    $script:Calls.Clear()
    $r1 = Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Log $log
    $quiet = @($script:Calls | Where-Object { $_ -match '^(stop|start) ' }).Count -eq 0
    $script:Calls.Clear()
    $r2 = Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Restart -Log $log
    $restarted = ($script:Calls -join ' / ') -match 'stop OrbitMonitor / start OrbitMonitor'
    [IO.File]::WriteAllText($zexe, 'signed zabbix agent 7.0.32')   # the MSI put a newer one
    $script:Calls.Clear()
    $r3 = Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Log $log
    $copiedNew = (Get-FileHash $monExe).Hash -eq (Get-FileHash $zexe).Hash -and $script:Calls[0] -eq 'stop OrbitMonitor'
    Add-Result 'fresh install: created and started; then unchanged = untouched; -Restart restarts; a new Zabbix exe is copied (service stopped first) and started' (
        $fresh.Status -eq 'Running' -and $r1 -eq 'updated' -and $quiet -and $r2 -eq 'updated' -and $restarted -and $r3 -eq 'updated' -and $copiedNew -and $script:Svc['OrbitMonitor'].Status -eq 'Running') "$r1 $r2 $r3"
    Remove-Item $zexe -Force
    Add-Result 'no Zabbix agent at all: nothing set up' ((Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Log $log) -eq 'no_agent')
    [IO.File]::WriteAllText($zexe, 'signed zabbix agent 7.0.32')

    # Uninstall.
    $script:Calls.Clear()
    $gone = Remove-OrbitMonitorService -ZabbixDir $zdir -Log $log
    Add-Result 'uninstall: OrbitMonitor stopped, deleted, its exe copy removed (the MSI removes the rest)' ($gone -and -not $script:Svc.ContainsKey('OrbitMonitor') -and -not (Test-Path $monExe) -and ($script:Calls -join ' / ') -match 'stop OrbitMonitor / delete OrbitMonitor')
    Add-Result 'uninstall: nothing to remove -> $false' (-not (Remove-OrbitMonitorService -ZabbixDir $zdir))

    # ------------------------------------------------------------ 4. the MeshCentral agent's Orbit name
    $script:Svc = @{}; $script:Calls.Clear()
    Add-Result 'mesh: no agent -> missing' ((Set-OrbitMeshNames -ServerHost 'mesh.orbit') -eq 'missing')
    New-Svc 'Mesh Agent' 'Running' 'auto' 'Mesh Agent' '"C:\Program Files\Mesh Agent\MeshAgent.exe"'
    $other = Set-OrbitMeshNames -ServerHost 'rmm.example.com'
    Add-Result 'mesh: another tool''s MeshCentral agent is never renamed' ($other -eq 'not_ours' -and $script:Calls.Count -eq 0 -and $script:Svc['Mesh Agent'].Display -eq 'Mesh Agent')
    $set = Set-OrbitMeshNames -ServerHost 'mesh.orbit' -Log $log
    $callText = $script:Calls -join ' / '
    Add-Result 'mesh: Orbit''s agent is shown as "Orbit Remote" (service name kept), with description and restart actions' (
        $set -eq 'set' -and $script:Svc['Mesh Agent'].Display -eq 'Orbit Remote' -and $script:Svc.ContainsKey('Mesh Agent') -and $callText -match 'description Mesh Agent Orbit: lets IT help you' -and $callText -match 'failure Mesh Agent reset= 86400') $callText
    $script:Calls.Clear()
    Add-Result 'mesh: already named -> nothing changed' ((Set-OrbitMeshNames -ServerHost 'mesh.orbit') -eq 'same' -and $script:Calls.Count -eq 0)

    # ------------------------------------------------------------ 5. the watchdog
    $data = Join-Path $Root 'data'
    New-Item -ItemType Directory -Path $data | Out-Null
    $t0 = [datetime]::SpecifyKind([datetime]'2026-10-13 06:00:00', 'Utc')
    $script:Svc = @{}
    New-Svc 'OrbitMonitor' 'Stopped' 'auto' 'Orbit Monitor'
    New-Svc 'Mesh Agent' 'Running' 'auto' 'Orbit Remote'
    # Audit F6: the first look only notes the stop; the second look 60-90 s later acts.
    $g = Invoke-OrbitServiceGuard -DataDir $data -NowUtc $t0
    Add-Result 'watchdog (F6): the first look at a stopped service only notes it; nothing is started' (
        $script:Svc['OrbitMonitor'].Status -eq 'Stopped' -and @($g.Events).Count -eq 0)
    $g = Invoke-OrbitServiceGuard -DataDir $data -NowUtc $t0.AddSeconds(70)
    Add-Result 'watchdog: a service stopped at two looks 70 s apart is started again and reported' (
        $script:Svc['OrbitMonitor'].Status -eq 'Running' -and @($g.Events).Count -eq 1 -and $g.Events[0].kind -eq 'service_restarted' -and $g.Events[0].what -eq 'monitor' -and
        ($g.Lines -join '') -match 'Orbit Monitor \(OrbitMonitor\) was stopped; started it again') (($g.Lines) -join ' / ')
    $script:Svc['Mesh Agent'].Status = 'Stopped'
    $script:GuardStart['Mesh Agent'] = 'failed'
    [void](Invoke-OrbitServiceGuard -DataDir $data -NowUtc $t0.AddMinutes(2))
    $g = Invoke-OrbitServiceGuard -DataDir $data -NowUtc $t0.AddSeconds(190)
    Add-Result 'watchdog: one that does not start is reported as down' (@($g.Events).Count -eq 1 -and $g.Events[0].kind -eq 'service_down' -and $g.Events[0].what -eq 'remote')
    $script:GuardStart = @{}
    $script:Svc['Mesh Agent'].Status = 'Running'
    $script:Svc['OrbitMonitor'].StartType = 'disabled'; $script:Svc['OrbitMonitor'].Status = 'Stopped'
    $script:Calls.Clear()
    $g1 = Invoke-OrbitServiceGuard -DataDir $data -NowUtc $t0.AddMinutes(4)
    $g2 = Invoke-OrbitServiceGuard -DataDir $data -NowUtc $t0.AddMinutes(5)
    Add-Result 'watchdog: a disabled service is left alone (an administrator did it), reported once a day' (
        @($script:Calls | Where-Object { $_ -match '^guardstart ' }).Count -eq 0 -and @($g1.Events).Count -eq 1 -and $g1.Events[0].kind -eq 'service_disabled' -and @($g2.Events).Count -eq 0)
    $script:Svc['OrbitMonitor'].StartType = 'auto'; $script:Svc['OrbitMonitor'].Status = 'Running'
    $script:FakeEvents = @(
        @{ Id = 7031; TimeUtc = $t0.AddMinutes(5).AddSeconds(30); Display = 'Orbit Monitor'; Param2 = '1'; Param3 = ''; Sid = $null }
        @{ Id = 7040; TimeUtc = $t0.AddMinutes(5).AddSeconds(40); Display = 'Orbit Remote'; Param2 = 'auto start'; Param3 = 'disabled'; Sid = 'S-1-5-21-1-2-3-1001' }
        @{ Id = 7031; TimeUtc = $t0.AddMinutes(5).AddSeconds(45); Display = 'Print Spooler'; Param2 = '1'; Param3 = ''; Sid = $null }
        @{ Id = 7031; TimeUtc = $t0.AddMinutes(1); Display = 'Orbit Monitor'; Param2 = '1'; Param3 = ''; Sid = $null }   # before the last look
    )
    $g = Invoke-OrbitServiceGuard -DataDir $data -NowUtc $t0.AddMinutes(6)
    $kinds = @($g.Events | ForEach-Object { '{0}:{1}:{2}' -f $_.kind, $_.what, $(if ($_.PSObject.Properties['user']) { $_.user } else { '' }) }) -join ' '
    Add-Result 'watchdog: Windows'' records since the last look: ended unexpectedly (7031) and disabled by whom (7040); other services and old records ignored' (
        $kinds -match 'service_killed:monitor:' -and $kinds -match 'service_disabled:remote:OFFICE\\amit' -and @($g.Events).Count -eq 2) $kinds
    $script:FakeEvents = @()
    $lock = [IO.File]::Open((Join-Path $data 'watchdog.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    $script:Svc['OrbitMonitor'].Status = 'Stopped'
    $busy = Invoke-OrbitServiceGuard -DataDir $data -NowUtc $t0.AddMinutes(7)
    $lock.Dispose()
    Add-Result 'watchdog: while the installer holds the lock it does nothing (never starts what an install stopped)' (@($busy.Events).Count -eq 0 -and $script:Svc['OrbitMonitor'].Status -eq 'Stopped')
    $script:Svc = @{}
    New-Svc 'Mesh Agent' 'Stopped' 'auto' 'Mesh Agent'   # not (yet) named Orbit Remote: maybe another tool's
    New-Svc 'Zabbix Agent 2' 'Running' 'auto' 'Zabbix Agent 2'   # the rename rolled back: the old name is watched
    $g = Invoke-OrbitServiceGuard -DataDir $data -NowUtc $t0.AddMinutes(8)
    Add-Result 'watchdog: a MeshCentral agent not named "Orbit Remote" is not touched; the old Zabbix service is watched when the rename rolled back' (
        $script:Svc['Mesh Agent'].Status -eq 'Stopped' -and @($g.Events).Count -eq 0)

    # ------------------------------------------------------------ 5b. the audit fixes F3 to F6
    # F6: boot grace, busy updater/installer, a stale first look.
    $d2 = Join-Path $Root 'data2'
    New-Item -ItemType Directory -Path $d2 | Out-Null
    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Stopped' 'auto' 'Orbit Monitor'
    $script:Uptime = 100
    [void](Invoke-OrbitServiceGuard -DataDir $d2 -NowUtc $t0)
    $gBoot = Invoke-OrbitServiceGuard -DataDir $d2 -NowUtc $t0.AddSeconds(70)
    $script:Uptime = 3600
    Add-Result 'watchdog (F6): nothing in the first 5 minutes after Windows started' (@($gBoot.Events).Count -eq 0 -and $script:Svc['OrbitMonitor'].Status -eq 'Stopped')
    [void](Invoke-OrbitServiceGuard -DataDir $d2 -NowUtc $t0.AddMinutes(1))
    $gStale = Invoke-OrbitServiceGuard -DataDir $d2 -NowUtc $t0.AddMinutes(5)   # 4 min after the first look: stale, counts as a new first look
    Add-Result 'watchdog (F6): two looks too far apart do not count (the older one is stale)' (@($gStale.Events).Count -eq 0 -and $script:Svc['OrbitMonitor'].Status -eq 'Stopped')
    $script:Busy = $true
    $gBusy = Invoke-OrbitServiceGuard -DataDir $d2 -NowUtc $t0.AddMinutes(5).AddSeconds(70)
    $script:Busy = $false
    Add-Result 'watchdog (F6): while Orbit''s updater or installer runs it starts nothing' (@($gBusy.Events).Count -eq 0 -and $script:Svc['OrbitMonitor'].Status -eq 'Stopped')

    # F5: Orbit's own start-type change (the rename) is never reported as someone else's doing.
    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Running' 'auto' 'Orbit Monitor'
    $own = [datetime]::SpecifyKind([datetime]'2026-10-13 09:00:00', 'Utc')
    Add-OrbitOwnChange -DataDir $d2 -Display 'Zabbix Agent 2' -AtUtc $own
    $script:FakeEvents = @(
        @{ Id = 7040; TimeUtc = $own.AddSeconds(2); Display = 'Zabbix Agent 2'; Param2 = 'auto start'; Param3 = 'disabled'; Sid = 'S-1-5-18' }   # Orbit's own
        @{ Id = 7040; TimeUtc = $own.AddMinutes(10); Display = 'Zabbix Agent 2'; Param2 = 'auto start'; Param3 = 'disabled'; Sid = 'S-1-5-21-1-2-3-1001' }   # a person, later
    )
    $gOwn = Invoke-OrbitServiceGuard -DataDir $d2 -NowUtc $own.AddMinutes(11)
    $script:FakeEvents = @()
    Add-Result 'watchdog (F5): the 7040 event of Orbit''s own rename is skipped; a later one by a person is reported' (
        @($gOwn.Events).Count -eq 1 -and $gOwn.Events[0].kind -eq 'service_disabled' -and $gOwn.Events[0].user -eq 'OFFICE\amit') (@($gOwn.Events | ForEach-Object { $_.kind }) -join ',')

    # F4: a rollback with an OrbitMonitor that existed before leaves it Disabled, never Automatic.
    $script:Svc = @{}; $script:Calls.Clear(); $logLines.Clear()
    New-Svc 'Zabbix Agent 2' 'Running' 'auto' 'Zabbix Agent 2'
    New-Svc 'OrbitMonitor' 'Stopped' 'auto' 'Orbit Monitor'
    [IO.File]::WriteAllText($monExe, 'signed zabbix agent 7.0.32')
    $script:StaysUp = $false
    $r = Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Restart -Log $log -DataDir $d2
    $script:StaysUp = $true
    Add-Result 'way back (F4): an OrbitMonitor that existed before stays Disabled (not Automatic); Zabbix Agent 2 runs as before' (
        $r -eq 'rolled_back' -and $script:Svc.ContainsKey('OrbitMonitor') -and $script:Svc['OrbitMonitor'].StartType -eq 'disabled' -and
        $script:Svc['Zabbix Agent 2'].StartType -eq 'auto' -and $script:Svc['Zabbix Agent 2'].Status -eq 'Running') "$r $($script:Svc['OrbitMonitor'].StartType)"

    # F3: the old service is START_PENDING at first -> it settles and the rename goes through; one that never stops -> nothing is switched.
    $script:Svc = @{}; $script:Calls.Clear(); $logLines.Clear(); Remove-Item $monExe -Force -ErrorAction SilentlyContinue
    New-Svc 'Zabbix Agent 2' 'StartPending' 'auto' 'Zabbix Agent 2'
    $r = Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Restart -Log $log -DataDir $d2
    $iSettle = $script:Calls.IndexOf('settle Zabbix Agent 2'); $iStop = $script:Calls.IndexOf('stop Zabbix Agent 2'); $iDis = $script:Calls.IndexOf('config Zabbix Agent 2 start= disabled')
    Add-Result 'rename (F3): a START_PENDING old service is waited for, then stopped, before anything is switched' (
        $r -eq 'renamed' -and $iSettle -ge 0 -and $iSettle -lt $iStop -and $iStop -lt $iDis -and -not $script:Svc.ContainsKey('Zabbix Agent 2')) "$r $iSettle $iStop $iDis"
    $script:Svc = @{}; $script:Calls.Clear(); $logLines.Clear(); Remove-Item $monExe -Force -ErrorAction SilentlyContinue
    New-Svc 'Zabbix Agent 2' 'StartPending' 'auto' 'Zabbix Agent 2'
    $script:WontStop = @{ 'Zabbix Agent 2' = $true }
    $r = Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $conf -Restart -Log $log -DataDir $d2
    $script:WontStop = @{}
    $ct = $script:Calls -join ' / '
    Add-Result 'rename (F3): an old service that will not stop is kept as it is (not disabled, not deleted, OrbitMonitor not started, logged)' (
        $r -eq 'kept_old' -and $script:Svc.ContainsKey('Zabbix Agent 2') -and $script:Svc['Zabbix Agent 2'].StartType -eq 'auto' -and -not $script:Svc.ContainsKey('OrbitMonitor') -and
        $ct -notmatch 'delete Zabbix Agent 2' -and $ct -notmatch 'start OrbitMonitor' -and @($logLines | Where-Object { $_ -match '^WARN\|.*would not stop' }).Count -eq 1) $ct

    # ------------------------------------------------------------ 6. the report queue
    $queued = (Read-OrbitWatchdogState -DataDir $data).Queue
    Add-Result 'queue: the events wait in watchdog.json until sent' (@($queued).Count -eq 5) "$(@($queued).Count)"
    Add-OrbitWatchdogEvents -DataDir $data -Events @((New-OrbitWatchdogEvent -Kind 'app_restarted' -What 'tray' -AtUtc $t0 -User 'OFFICE\lata' -Count 3))
    $script:Sent = $null
    $s = Send-OrbitWatchdogQueue -DataDir $data -DeviceKey 'KEY 1' -Send { param([byte[]]$Body) $script:Sent = (New-Object Text.UTF8Encoding($false)).GetString($Body); 500 }
    $kept = @((Read-OrbitWatchdogState -DataDir $data).Queue).Count
    $doc = $script:Sent | ConvertFrom-Json
    Add-Result 'queue: Orbit did not take it -> kept for later; the body is {device_key, events: [...]}' ($s -eq 'failed' -and $kept -eq 6 -and $doc.device_key -eq 'KEY 1' -and @($doc.events).Count -eq 6 -and $doc.events[5].user -eq 'OFFICE\lata' -and $doc.events[5].count -eq 3) "$s $kept"
    $s = Send-OrbitWatchdogQueue -DataDir $data -DeviceKey 'KEY 1' -Send { param([byte[]]$Body) 204 }
    Add-Result 'queue: 204 -> emptied; an empty queue sends nothing' ($s -eq 'sent' -and @((Read-OrbitWatchdogState -DataDir $data).Queue).Count -eq 0 -and (Send-OrbitWatchdogQueue -DataDir $data -DeviceKey 'K' -Send { throw 'called' }) -eq 'empty')
    Add-OrbitWatchdogEvents -DataDir $data -Events @((New-OrbitWatchdogEvent -Kind 'service_killed' -What 'monitor' -AtUtc $t0))
    $one = $null
    [void](Send-OrbitWatchdogQueue -DataDir $data -DeviceKey 'K' -Send { param([byte[]]$Body) $script:One = (New-Object Text.UTF8Encoding($false)).GetString($Body); 422 })
    Add-Result 'queue: one event is still a list; a queue Orbit refuses as invalid (422) is dropped, not sent forever' ($script:One -match '"events":\[\{' -and @((Read-OrbitWatchdogState -DataDir $data).Queue).Count -eq 0) $script:One
    $many = @(1..70 | ForEach-Object { New-OrbitWatchdogEvent -Kind 'service_killed' -What 'monitor' -AtUtc $t0 })
    Add-OrbitWatchdogEvents -DataDir $data -Events $many
    Add-Result 'queue: at most 50 kept (the newest)' (@((Read-OrbitWatchdogState -DataDir $data).Queue).Count -eq 50)

    # ------------------------------------------------------------ 7. how the installer, the updater and Orbit Live use it
    $inst = [IO.File]::ReadAllText($Installer)
    $fnZ = [regex]::Match($inst, '(?s)function Install-ZabbixAgent \{.*?\n\}').Value
    $fnU = [regex]::Match($inst, '(?s)function Invoke-Uninstall \{.*?\n\}').Value
    Add-Result 'installer: the rename runs while the watchdog is paused; the old service only when the rename did not happen' (
        $inst -match 'Invoke-OrbitWatchdogPaused \{ Install-ZabbixAgent ' -and $fnZ -match 'Install-OrbitMonitorService' -and $fnZ -match "rolled_back / kept_old .*failed: the MSI's own service runs it")
    Add-Result 'installer: an MSI upgrade stops OrbitMonitor first; uninstall removes OrbitMonitor before the MSI' (
        $fnZ -match "Stop-OrbitService -Name 'OrbitMonitor'" -and $fnU.IndexOf('Remove-OrbitMonitorService') -gt 0 -and $fnU.IndexOf('Remove-OrbitMonitorService') -lt $fnU.IndexOf("msiexec.exe"))
    Add-Result 'installer: the MeshCentral agent gets its Orbit name after it is installed (not with -SkipMesh); ServiceGuard and MeshAgentStatus are loaded' (
        $inst -match '(?s)Install-MeshAgent -ServerIp \$picked.*?if \(-not \$SkipMesh -and \(Get-Command Set-OrbitMeshNames' -and $inst -match "updater\\ServiceGuard\.ps1" -and $inst -match "collectors\\MeshAgentStatus\.ps1")
    $unit = @'
param($Updater, $Guard, $Root)
$ErrorActionPreference = 'Stop'
$pd = Join-Path $Root 'upd'
New-Item -ItemType Directory -Path $pd -Force | Out-Null
. $Updater -DataDir $pd -ProgramDir $pd
function Get-OrbitServiceState { param([string]$Name) if ($Name -eq 'OrbitMonitor') { return @{ Name = $Name; Exists = $true; Status = 'Stopped'; StartType = 'auto'; Display = 'Orbit Monitor'; Image = '' } }; return @{ Name = $Name; Exists = $false } }
function Start-OrbitService { param([string]$Name) $script:Started = $Name; return $true }
function Get-OrbitServiceEvents { param([datetime]$SinceUtc) return @() }
function Set-OrbitMeshNames { param($Log) return 'same' }
function Get-OrbitUptimeSeconds { return 3600 }
function Start-OrbitServiceGuarded { param([string]$Name, [int]$Seconds = 30) $script:Started = $Name; return 'started' }
# The first look was 70 s ago (the two-look rule): this run is the second.
$seed = '{"queue":[],"events_since":null,"disabled":{},"stopped":{"monitor":"' + [datetime]::UtcNow.AddSeconds(-70).ToString('o') + '"},"own":[]}'
[IO.File]::WriteAllText((Join-Path $pd 'watchdog.json'), $seed)
$script:DeviceKey = 'KEY 9'
$script:Body = $null
Invoke-OrbitUpdaterWatchdog -Send { param([byte[]]$Body) $script:Body = (New-Object Text.UTF8Encoding($false)).GetString($Body); 204 }
$doc = $script:Body | ConvertFrom-Json
if ($script:Started -eq 'OrbitMonitor' -and $doc.device_key -eq 'KEY 9' -and $doc.events[0].kind -eq 'service_restarted') { 'PASS|updater: its run starts a stopped Orbit service and sends the report|' } else { "FAIL|updater watchdog|$($script:Body)" }
$log = [IO.File]::ReadAllText((Join-Path $pd 'update.log'))
if ($log -match 'watchdog: Orbit Monitor \(OrbitMonitor\) was stopped; started it again') { 'PASS|updater: the watchdog line is in update.log|' } else { "FAIL|updater log|$log" }
function Get-OrbitMonitorService { return @{ Name = 'OrbitMonitor'; Exists = $true } }
$script:Restarted = $null
function Restart-Service { param([string]$Name, [switch]$Force) $script:Restarted = $Name }
function Get-Service { param([string]$Name) return [pscustomobject]@{ Name = $Name; Status = 'Running' } }
[void](Restart-OrbitZabbixService)
if ($script:Restarted -eq 'OrbitMonitor') { 'PASS|updater: the stale-data restart goes to OrbitMonitor after the rename|' } else { "FAIL|updater restart|$($script:Restarted)" }
'@
    $unitFile = Join-Path $Root 'unit.ps1'
    [IO.File]::WriteAllText($unitFile, $unit, (New-Object Text.UTF8Encoding($true)))
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $unitFile $Updater $Guard $Root 2>&1 } finally { $ErrorActionPreference = $old }
    $n = 0
    foreach ($l in @($out | ForEach-Object { "$_" })) {
        $p = $l.Trim() -split '\|', 3
        if ($p.Count -eq 3 -and ($p[0] -eq 'PASS' -or $p[0] -eq 'FAIL')) { Add-Result $p[1] ($p[0] -eq 'PASS') $p[2]; $n++ }
    }
    if ($n -lt 3) { Add-Result 'updater checks ran to the end' $false (@($out) -join ' / ') }
    $liveText = [IO.File]::ReadAllText($Live)
    Add-Result 'Orbit Live: the service watchdog every minute; PC Helper restarts queued as app_restarted; reports to /api/agent/watchdog' (
        $liveText -match 'Invoke-LiveServiceGuard -NowUtc \$now' -and $liveText -match "New-OrbitWatchdogEvent -Kind 'app_restarted'" -and $liveText -match "\`$script:WatchdogPath = '/api/agent/watchdog'")

    # ------------------------------------------------------------ 7b. agent 0.7.4: the monitor side-step (23 Oct 2026)
    $sdDir = Join-Path $Root 'sidestep'; New-Item -ItemType Directory -Path $sdDir -Force | Out-Null
    $sdData = Join-Path $sdDir 'data'; New-Item -ItemType Directory -Path $sdData -Force | Out-Null
    $sdZ = Join-Path $sdDir 'Zabbix Agent 2'; New-Item -ItemType Directory -Path $sdZ -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $sdZ 'zabbix_agent2.exe'), 'agent'); [IO.File]::WriteAllText((Join-Path $sdZ 'OrbitMonitor.exe'), 'agent')
    $sdConf = Join-Path $sdZ 'zabbix_agent2.conf'
    $sdOrig = "Hostname=x`r`nPersistentBufferFile=C:\ProgramData\Orbit\zabbix_agent2.buffer.db`r`nLogFile=$sdZ\zabbix_agent2.log`r`n"
    function Reset-SideStep { $script:Svc = @{}; $script:Calls.Clear(); $script:StartWorks = @{}; $script:WontStop = @{}
        Remove-Item -Path (Join-Path $sdData '*') -Force -ErrorAction SilentlyContinue; Remove-Item -LiteralPath ($sdConf + '.before-sidestep') -Force -ErrorAction SilentlyContinue
        [IO.File]::WriteAllText($sdConf, $sdOrig)
        New-Svc 'OrbitMonitor' 'StopPending' 'auto' 'Orbit Monitor' ('"{0}\OrbitMonitor.exe" -c "{1}" -f=false' -f $sdZ, $sdConf) }
    $script:FakeProcs = @([pscustomobject]@{ Id = 3524; ProcessName = 'OrbitMonitor' })
    function Get-OrbitMonitorProcesses { return @($script:FakeProcs) }
    $script:Boot = [datetime]::UtcNow.AddHours(-30)
    function Get-OrbitBootUtc { return $script:Boot }
    Reset-SideStep
    Add-Result 'side-step: STOP_PENDING with the process still there counts as stuck; running or no process does not' (
        (Test-OrbitMonitorStuck -State $script:Svc['OrbitMonitor']) -and -not (Test-OrbitMonitorStuck -State @{ Status = 'Running' }) -and (Test-OrbitMonitorStuck -State $null -StartError 'cannot prepare result cache: being used by another process')) 
    $r1 = Invoke-OrbitMonitorSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Reason 'unkillable process 3524' -Log $log
    $cx = [IO.File]::ReadAllText($sdConf); $mk = Read-OrbitSidestep -DataDir $sdData
    Add-Result 'side-step: a stuck OrbitMonitor gets a fresh "Zabbix Agent 2" with its own buffer, socket and log; OrbitMonitor disabled; marker written' (
        $r1 -eq 'done' -and $cx -match 'zabbix_agent2\.buffer2\.db' -and $cx -match 'orbit-agent2\.sock' -and $cx -match 'zabbix_agent2b\.log' -and (Test-Path ($sdConf + '.before-sidestep')) -and
        $script:Svc['OrbitMonitor'].StartType -eq 'disabled' -and $script:Svc['Zabbix Agent 2'].Status -eq 'Running' -and $script:Svc['Zabbix Agent 2'].StartType -eq 'auto' -and
        $mk -and $mk.reason -match '3524' -and $mk.legacy_created -eq $true) ($r1 + ' ' + ($script:Calls -join ' / '))
    $before = $script:Calls.Count
    $r2 = Invoke-OrbitMonitorSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Reason 'again' -Log $log
    Add-Result 'side-step: done once, never twice (the marker answers "already" and nothing is touched)' ($r2 -eq 'already' -and $script:Calls.Count -eq $before)
    Reset-SideStep
    $r1 = Invoke-OrbitMonitorSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Reason 'x' -Log $log
    $script:Boot = [datetime]::UtcNow.AddHours(-30)   # same boot as the marker
    $same = Test-OrbitSidestepOver -DataDir $sdData
    $script:Boot = [datetime]::UtcNow.AddMinutes(-10)  # Windows restarted since
    $over = Test-OrbitSidestepOver -DataDir $sdData
    $script:FakeProcs = @()
    $rr = Restore-OrbitMonitorSidestep -DataDir $sdData -Log $log
    Add-Result 'side-step: after a restart of Windows the normal setup comes back (OrbitMonitor runs, extra service and marker gone, config restored)' (
        $r1 -eq 'done' -and -not $same -and $over -and $rr -eq 'restored' -and $script:Svc['OrbitMonitor'].Status -eq 'Running' -and $script:Svc['OrbitMonitor'].StartType -eq 'auto' -and
        -not $script:Svc.ContainsKey('Zabbix Agent 2') -and -not (Test-Path (Get-OrbitSidestepFile $sdData)) -and ([IO.File]::ReadAllText($sdConf) -eq $sdOrig)) ("$rr same=$same over=$over st=$($script:Svc['OrbitMonitor'].Status)/$($script:Svc['OrbitMonitor'].StartType) leg=$($script:Svc.ContainsKey('Zabbix Agent 2')) mk=$(Test-Path (Get-OrbitSidestepFile $sdData)) conf=$([IO.File]::ReadAllText($sdConf) -eq $sdOrig)")
    # the way back fails: the side-step stays on and is not tried again in the same boot
    $script:FakeProcs = @([pscustomobject]@{ Id = 3524; ProcessName = 'OrbitMonitor' }); $script:Boot = [datetime]::UtcNow.AddHours(-30)
    Reset-SideStep
    [void](Invoke-OrbitMonitorSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Reason 'x' -Log $log)
    $script:Boot = [datetime]::UtcNow.AddMinutes(-10); $script:StartWorks['OrbitMonitor'] = $false
    $rf = Restore-OrbitMonitorSidestep -DataDir $sdData -Log $log
    Add-Result 'side-step: if OrbitMonitor will not start after the restart, the side-step stays on and is not retried in that boot' (
        $rf -eq 'failed' -and (Test-Path (Get-OrbitSidestepFile $sdData)) -and -not (Test-OrbitSidestepOver -DataDir $sdData) -and $script:Svc['Zabbix Agent 2'].Status -eq 'Running')
    # the fresh monitor does not start: everything back as it was, no marker
    $script:Boot = [datetime]::UtcNow.AddHours(-30); $script:FakeProcs = @([pscustomobject]@{ Id = 3524; ProcessName = 'OrbitMonitor' })
    Reset-SideStep; $script:StartWorks['Zabbix Agent 2'] = $false
    $r3 = Invoke-OrbitMonitorSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Reason 'x' -Log $log
    Add-Result 'side-step: when the fresh monitor does not start either, the config, OrbitMonitor and the service list are back as before, no marker' (
        $r3 -eq 'failed' -and ([IO.File]::ReadAllText($sdConf) -eq $sdOrig) -and $script:Svc['OrbitMonitor'].StartType -eq 'auto' -and -not $script:Svc.ContainsKey('Zabbix Agent 2') -and -not (Test-Path (Get-OrbitSidestepFile $sdData))) "$r3 conf=$([IO.File]::ReadAllText($sdConf) -eq $sdOrig) st=$($script:Svc['OrbitMonitor'].StartType) leg=$($script:Svc.ContainsKey('Zabbix Agent 2')) mk=$(Test-Path (Get-OrbitSidestepFile $sdData))"
    $inst74 = [IO.File]::ReadAllText($Installer)
    Add-Result 'installer: the monitoring fallback ends a STOP_PENDING process, side-steps when the start fails, and a side-step keeps the update going and is undone after a restart' (
        $inst74 -match 'Invoke-OrbitMonitorSidestepStep -Why' -and $inst74 -match 'Restore-OrbitMonitorSidestep -DataDir' -and $inst74 -match 'not \$sidestepOn' -and $inst74 -match "StopPending'\) \{ \[void\]\(Stop-OrbitService")
    # ------------------------------------------------------------ 7c. agent 0.7.8 (O126): a side-step made without the marker
    $sdSide = "Hostname=x`r`nPersistentBufferFile=C:\ProgramData\Orbit\zabbix_agent2.buffer2.db`r`nControlSocket=\\.\pipe\orbit-agent2.sock`r`nLogFile=$sdZ\zabbix_agent2b.log`r`n"
    function Reset-HandSideStep([string]$ConfText = $sdSide, [string]$Image = ('"{0}\zabbix_agent2.exe" -c "{1}" -f=false' -f $sdZ, $sdConf)) {
        $script:Svc = @{}; $script:Calls.Clear(); $script:StartWorks = @{}; $script:WontStop = @{}
        Remove-Item -Path (Join-Path $sdData '*') -Force -ErrorAction SilentlyContinue
        [IO.File]::WriteAllText($sdConf, $ConfText); [IO.File]::WriteAllText(($sdConf + '.before-sidestep'), $sdOrig)
        New-Svc 'OrbitMonitor' 'StopPending' 'disabled' 'Orbit Monitor' ('"{0}\OrbitMonitor.exe" -c "{1}" -f=false' -f $sdZ, $sdConf)
        New-Svc 'Zabbix Agent 2' 'Running' 'auto' 'Zabbix Agent 2' $Image
        $script:Boot = [datetime]::UtcNow.AddHours(-30)
    }
    # (a) the stuck process is still there: adopted and kept until Windows restarts; the running monitor is not touched
    $script:FakeProcs = @([pscustomobject]@{ Id = 3524; ProcessName = 'OrbitMonitor' })
    Reset-HandSideStep
    $found = Find-OrbitHandSidestep -DataDir $sdData -ConfPath $sdConf
    $ha = Register-OrbitHandSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Log $log
    $mk = Read-OrbitSidestep -DataDir $sdData
    Add-Result 'hand-made side-step (no marker, stuck process left): found, adopted with a marker, kept until a restart; "Zabbix Agent 2" keeps running untouched' (
        $found -and @($found.Signs).Count -ge 3 -and $ha -eq 'adopted' -and $mk -and $mk.adopted -eq $true -and $mk.stuck_process -eq $true -and $mk.legacy_created -eq $true -and
        -not (Test-OrbitSidestepOver -DataDir $sdData) -and $script:Svc['Zabbix Agent 2'].Status -eq 'Running' -and $script:Svc['OrbitMonitor'].StartType -eq 'disabled' -and
        -not (@($script:Calls) -match '^(stop|config Zabbix Agent 2)')) ("$ha calls=" + ($script:Calls -join ' / '))
    Add-Result 'hand-made side-step: adopted once (the marker is there now, nothing found again)' ($null -eq (Find-OrbitHandSidestep -DataDir $sdData -ConfPath $sdConf) -and (Register-OrbitHandSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Log $log) -eq 'none')
    # after a restart of Windows the normal rule takes it back
    $script:Boot = [datetime]::UtcNow.AddMinutes(-10); $script:FakeProcs = @()
    $rr = $null; if (Test-OrbitSidestepOver -DataDir $sdData) { $rr = Restore-OrbitMonitorSidestep -DataDir $sdData -Log $log }
    Add-Result 'hand-made side-step: after a restart of Windows OrbitMonitor runs again, "Zabbix Agent 2" and the marker are gone, the config is the normal one' (
        $rr -eq 'restored' -and $script:Svc['OrbitMonitor'].Status -eq 'Running' -and $script:Svc['OrbitMonitor'].StartType -eq 'auto' -and -not $script:Svc.ContainsKey('Zabbix Agent 2') -and
        -not (Test-Path (Get-OrbitSidestepFile $sdData)) -and ([IO.File]::ReadAllText($sdConf) -eq $sdOrig)) "$rr"
    # (b) the stuck process is already gone: adopted and dated before this boot, so the normal setup comes back now
    $script:FakeProcs = @()
    Reset-HandSideStep
    $hb = Register-OrbitHandSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Log $log
    $overB = Test-OrbitSidestepOver -DataDir $sdData
    $rb = Restore-OrbitMonitorSidestep -DataDir $sdData -Log $log
    Add-Result 'hand-made side-step with no stuck process left: adopted and converted back to OrbitMonitor at once' (
        $hb -eq 'adopted' -and $overB -and $rb -eq 'restored' -and $script:Svc['OrbitMonitor'].Status -eq 'Running' -and -not $script:Svc.ContainsKey('Zabbix Agent 2')) "$hb over=$overB $rb"
    # (b2) ... and if OrbitMonitor still won't start, the side-step stays on and "Zabbix Agent 2" runs again
    Reset-HandSideStep; $script:StartWorks['OrbitMonitor'] = $false
    [void](Register-OrbitHandSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Log $log)
    $rf2 = Restore-OrbitMonitorSidestep -DataDir $sdData -Log $log
    Add-Result 'hand-made side-step: when OrbitMonitor will not start, the side-step stays on and "Zabbix Agent 2" runs again (monitoring never left off)' (
        $rf2 -eq 'failed' -and $script:Svc['Zabbix Agent 2'].Status -eq 'Running' -and $script:Svc['Zabbix Agent 2'].StartType -eq 'auto' -and (Test-Path (Get-OrbitSidestepFile $sdData))) "$rf2"
    # (c) another copy and another config (zabbix_agent2b.exe / zabbix_agent2b.conf): pointed at the normal program and config
    $script:FakeProcs = @([pscustomobject]@{ Id = 3524; ProcessName = 'OrbitMonitor' })
    $altConf = Join-Path $sdZ 'zabbix_agent2b.conf'; [IO.File]::WriteAllText($altConf, $sdSide)
    Reset-HandSideStep -ConfText $sdOrig -Image ('"{0}\zabbix_agent2b.exe" -c "{1}" -f=false' -f $sdZ, $altConf)
    $hc = Register-OrbitHandSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Log $log
    $img = [string]$script:Svc['Zabbix Agent 2'].Image
    Add-Result 'hand-made side-step on its own copy and config: adopted, "Zabbix Agent 2" pointed at zabbix_agent2.exe and the normal config (the installer writes the side-step names into it)' (
        $hc -eq 'adopted' -and $img -match [regex]::Escape("$sdZ\zabbix_agent2.exe") -and $img -match [regex]::Escape($sdConf) -and (Read-OrbitSidestep -DataDir $sdData).repointed -eq $true) "$hc $img"
    # (d) not a side-step: a rename that rolled back ("Zabbix Agent 2" with the normal names) is left to the normal setup
    Reset-HandSideStep -ConfText $sdOrig
    $hd = Register-OrbitHandSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Log $log
    Add-Result 'no side-step names (a rename that rolled back): nothing adopted, no marker, nothing changed' ($hd -eq 'none' -and -not (Test-Path (Get-OrbitSidestepFile $sdData)) -and $script:Calls.Count -eq 0) "$hd"
    # (e) OrbitMonitor itself runs: never a side-step
    Reset-HandSideStep; $script:Svc['OrbitMonitor'].Status = 'Running'; $script:Svc['OrbitMonitor'].StartType = 'auto'
    Add-Result 'OrbitMonitor running and set to start: never taken for a side-step' ((Register-OrbitHandSidestep -ZabbixDir $sdZ -ConfPath $sdConf -DataDir $sdData -Log $log) -eq 'none')
    $inst78 = [IO.File]::ReadAllText($Installer)
    $iHand = $inst78.IndexOf('Register-OrbitHandSidestep -ZabbixDir'); $iRead = $inst78.IndexOf('(Read-OrbitSidestep -DataDir $DataDir)) {')
    Add-Result 'installer: a side-step without a marker is adopted before the side-step rules run' ($iHand -gt 0 -and $iRead -gt $iHand) "$iHand $iRead"
    $script:FakeProcs = @([pscustomobject]@{ Id = 3524; ProcessName = 'OrbitMonitor' })
    # ------------------------------------------------------------ 8. agent 0.7.3: the installer's file swap (.new / .old)
    $swap = @'
param($Installer, $Root)
$ErrorActionPreference = 'Stop'
. $Installer
$base = Join-Path $Root 'swap'
$SourceDir = Join-Path $base 'pkg'; $ProgramDir = Join-Path $base 'pf'; $LogFile = Join-Path $base 'install.log'; $script:LogReady = $true
function Write-Text([string]$Path, [string]$Text) { New-Item -ItemType Directory -Path (Split-Path -Parent $Path) -Force | Out-Null; [IO.File]::WriteAllText($Path, $Text) }
function Reset-Swap {
    if (Test-Path $base) { Remove-Item -LiteralPath $base -Recurse -Force }
    foreach ($s in @('collectors', 'helper', 'updater', 'policy', 'doctor')) { Write-Text (Join-Path $SourceDir "$s\$s.ps1") "new $s" }
    Write-Text (Join-Path $SourceDir 'VERSION') '9.9.9'
    foreach ($s in @('collectors', 'helper', 'updater', 'policy')) { Write-Text (Join-Path $ProgramDir "$s\$s.ps1") "old $s"; Write-Text (Join-Path $ProgramDir "$s\gone.ps1") 'old only' }
}
function Read-T([string]$Rel) { $p = Join-Path $ProgramDir $Rel; if (Test-Path $p) { return [IO.File]::ReadAllText($p) } return $null }
Reset-Swap
Copy-OrbitFilesInner
$ok = (Read-T 'collectors\collectors.ps1') -eq 'new collectors' -and (Read-T 'doctor\doctor.ps1') -eq 'new doctor' -and -not (Test-Path (Join-Path $ProgramDir 'helper\gone.ps1')) -and
      (Test-Path (Join-Path $ProgramDir 'helper.old\helper.ps1')) -and -not (Test-Path (Join-Path $ProgramDir 'helper.new')) -and (@($script:SwappedDirs) -join ',') -eq 'collectors,helper,updater,policy'
if ($ok) { 'PASS|swap: each folder is copied to <name>.new, checked, then swapped in; the version before stays as <name>.old until the end|' } else { "FAIL|swap|$(@($script:SwappedDirs) -join ',')" }
Undo-OrbitFolderSwap
$ok = (Read-T 'collectors\collectors.ps1') -eq 'old collectors' -and (Read-T 'helper\gone.ps1') -eq 'old only' -and -not (Test-Path (Join-Path $ProgramDir 'policy.old')) -and (Read-T 'doctor\doctor.ps1') -eq 'new doctor'
if ($ok) { 'PASS|swap: a failure later in the install puts the version before back (a folder new in this version stays)|' } else { 'FAIL|swap undo|' }
Reset-Swap
Copy-OrbitFilesInner
Complete-OrbitFolderSwap
$ok = -not (Test-Path (Join-Path $ProgramDir 'collectors.old')) -and -not (Test-Path (Join-Path $ProgramDir 'policy.old')) -and (Read-T 'policy\policy.ps1') -eq 'new policy' -and @($script:SwappedDirs).Count -eq 0
if ($ok) { 'PASS|swap: a finished install removes the .old folders|' } else { 'FAIL|swap complete|' }
# An antivirus blocks one write: nothing installed is touched.
Reset-Swap
function Get-OrbitTreeHashes { param([string]$Path)
    $root = [IO.Path]::GetFullPath($Path).TrimEnd('\') + '\'; $h = @{}
    foreach ($f in @(Get-ChildItem -LiteralPath $Path -File -Recurse -Force)) { $h[$f.FullName.Substring($root.Length).ToLowerInvariant()] = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash }
    if ($Path -like '*\helper.new') { $h['helper.ps1'] = 'BLOCKED' }
    return $h
}
$err = $null
try { Copy-OrbitFilesInner } catch { $err = $_.Exception.Message }
$ok = $err -match 'could not be copied' -and $err -match 'antivirus' -and (Read-T 'helper\helper.ps1') -eq 'old helper' -and (Read-T 'collectors\collectors.ps1') -eq 'old collectors' -and
      -not (Test-Path (Join-Path $ProgramDir 'helper.new')) -and @($script:SwappedDirs).Count -eq 0
if ($ok) { 'PASS|swap: a write an antivirus blocked or changed stops the install before any installed file is touched|' } else { "FAIL|swap blocked|$err" }
Remove-Item Function:\Get-OrbitTreeHashes
. ([scriptblock]::Create(([regex]::Match([IO.File]::ReadAllText($Installer), '(?s)function Get-OrbitTreeHashes \{.*?\n\}').Value)))
# A folder Windows won't rename (a file in it is open): updated in place from the checked copy.
Reset-Swap
Write-Text (Join-Path $SourceDir 'updater\held.ps1') 'same'
Write-Text (Join-Path $ProgramDir 'updater\held.ps1') 'same'
$fs = [IO.File]::Open((Join-Path $ProgramDir 'updater\held.ps1'), 'Open', 'Read', 'ReadWrite')
try { Copy-OrbitFilesInner } finally { $fs.Dispose() }
$log = [IO.File]::ReadAllText($LogFile)
$ok = (Read-T 'updater\updater.ps1') -eq 'new updater' -and -not (Test-Path (Join-Path $ProgramDir 'updater\gone.ps1')) -and -not (Test-Path (Join-Path $ProgramDir 'updater.old')) -and
      -not (Test-Path (Join-Path $ProgramDir 'updater.new')) -and $log -match 'Program folder updater is in use' -and @($script:SwappedDirs) -notcontains 'updater' -and (Read-T 'helper\helper.ps1') -eq 'new helper'
if ($ok) { 'PASS|swap: a folder in use is updated in place from the checked copy; the others are swapped|' } else { "FAIL|swap in use|$(@($script:SwappedDirs) -join ',')" }
# Cut off in the middle of the swap: the folder that is gone gets its .old back, a .new copy is dropped.
Reset-Swap
Move-Item -LiteralPath (Join-Path $ProgramDir 'collectors') -Destination (Join-Path $ProgramDir 'collectors.old')
Write-Text (Join-Path $ProgramDir 'helper.new\half.ps1') 'half'
Repair-OrbitFolderSwapLeftovers
$ok = (Read-T 'collectors\collectors.ps1') -eq 'old collectors' -and -not (Test-Path (Join-Path $ProgramDir 'collectors.old')) -and -not (Test-Path (Join-Path $ProgramDir 'helper.new'))
if ($ok) { 'PASS|swap: an install cut off mid-swap is put right by the next one (.old back, .new dropped)|' } else { 'FAIL|swap leftovers|' }
# agent 0.7.4: a locked .new folder (an antivirus scanning it) is tried again; the end message names the antivirus.
Reset-Swap
$script:SwapRetrySeconds = 0
$script:Sleeps = 0
Write-Text (Join-Path $ProgramDir 'policy.new\policy.ps1') 'new policy'
$fs = [IO.File]::Open((Join-Path $ProgramDir 'policy.new\policy.ps1'), 'Open', 'Read', 'None')
$script:ReleaseAt = 2
function Start-Sleep { param([int]$Seconds) $script:Sleeps++; if ($script:Sleeps -eq $script:ReleaseAt -and $fs) { $fs.Dispose(); $script:fs = $null } }
$err = $null
try { [void](Switch-OrbitFolders -Names @('policy')) } catch { $err = $_.Exception.Message }
if ($fs) { $fs.Dispose() }
$ok = -not $err -and $script:Sleeps -eq 2 -and (Read-T 'policy\policy.ps1') -eq 'new policy' -and (Read-T 'policy.old\policy.ps1') -eq 'old policy'
if ($ok) { 'PASS|swap: a locked .new folder is moved on the 3rd try|' } else { "FAIL|swap retry|$err sleeps=$($script:Sleeps)" }
Reset-Swap
Write-Text (Join-Path $ProgramDir 'policy.new\policy.ps1') 'new policy'
$fs = [IO.File]::Open((Join-Path $ProgramDir 'policy.new\policy.ps1'), 'Open', 'Read', 'None')
$script:Sleeps = 0
$script:ReleaseAt = 0
function Get-OrbitSwapAvName { return '360 Total Security' }
$err = $null
try { [void](Switch-OrbitFolders -Names @('policy')) } catch { $err = $_.Exception.Message }
$ok = $err -match "360 Total Security blocked Orbit's files: add Orbit to its trusted list \(C:\\Program Files\\Orbit, C:\\ProgramData\\Orbit, C:\\Program Files\\Zabbix Agent 2, C:\\Program Files\\Mesh Agent\), then try again" -and
      $script:Sleeps -eq 4 -and (Read-T 'policy\policy.ps1') -eq 'old policy' -and -not (Test-Path (Join-Path $ProgramDir 'policy.old'))
if ($ok) { 'PASS|swap: still locked after 5 tries with an antivirus on the PC -> the files are back and the error names the antivirus and the folders to trust|' } else { "FAIL|swap av message|$err sleeps=$($script:Sleeps)" }
$fs.Dispose()
function Get-OrbitSwapAvName { return $null }
Reset-Swap
Write-Text (Join-Path $ProgramDir 'policy.new\policy.ps1') 'new policy'
$fs = [IO.File]::Open((Join-Path $ProgramDir 'policy.new\policy.ps1'), 'Open', 'Read', 'None')
$err = $null
try { [void](Switch-OrbitFolders -Names @('policy')) } catch { $err = $_.Exception.Message }
$fs.Dispose()
if ($err -match 'could not be swapped in' -and $err -notmatch 'trusted list') { 'PASS|swap: without an antivirus the old plain message stays|' } else { "FAIL|swap plain message|$err" }
Remove-Item Function:\Start-Sleep
'@
    $swapFile = Join-Path $Root 'swap.ps1'
    [IO.File]::WriteAllText($swapFile, $swap, (New-Object Text.UTF8Encoding($true)))
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $swapFile $Installer $Root 2>&1 } finally { $ErrorActionPreference = $old }
    $n = 0
    foreach ($l in @($out | ForEach-Object { "$_" })) {
        $p = $l.Trim() -split '\|', 3
        if ($p.Count -eq 3 -and ($p[0] -eq 'PASS' -or $p[0] -eq 'FAIL')) { Add-Result $p[1] ($p[0] -eq 'PASS') $p[2]; $n++ }
    }
    if ($n -lt 6) { Add-Result 'file swap checks ran to the end' $false (@($out) -join ' / ') }
    $fnMain = $inst.Substring($inst.IndexOf('# ---------------------------------------------------------------- main'))
    Add-Result 'installer: holds install.lock while it runs, puts the files back on a failure, removes .old once finished' (
        $fnMain -match "\[IO\.File\]::Open\(\`$InstallLockFile" -and $fnMain -match '(?s)FAILED: .*?Undo-OrbitFolderSwap' -and $fnMain -match "(?s)version\.txt'\) -Text \`$OrbitVersion\s*\r?\n\s*Complete-OrbitFolderSwap")
} catch {
    Add-Result 'test run' $false ("{0} (line {1})" -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber)
} finally {
    if (-not $Keep) { Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue } else { Write-Host "Kept: $Root" }
}

$fail = @($script:Results | Where-Object { $_.Result -eq 'FAIL' }).Count
Write-Host ''
Write-Host ("Result: {0} passed, {1} failed" -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
