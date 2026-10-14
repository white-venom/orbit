#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit session guard (T1b): the PC Helper (tray\Orbit.exe) and the session helper start again when they die.

.DESCRIPTION
    Functions only. Orbit Live (updater\OrbitLive.ps1, SYSTEM, always running) dot-sources this file and calls
    Invoke-OrbitSessionGuard every 2 minutes. Windows PowerShell 5.1, no modules.

    The logon tasks "Orbit Tray" and "Orbit Session Helper" start both programs at every user sign-in. When one of them
    is no longer running in a signed-in session (a user ended it in Task Manager, or it crashed), the guard starts it
    again in that session, as that user (updater\SessionRelaunch.ps1's CreateProcessAsUser), with the logon task's own
    command line:
      - only sessions with a signed-in user (active or disconnected), never session 0;
      - a program counts as missing only when it was missing at two checks at least 90 seconds apart, so a fresh sign-in
        (its logon tasks still starting) is left alone; both programs allow one copy per session (a Local\ mutex), so a
        race with the logon task can't start a second one;
      - a program whose installed file is missing is never started (a PC without the tray);
      - every start is counted per user and program for the day (IST) in C:\ProgramData\Orbit\session-guard.json (SYSTEM
        and Administrators only), so the log says "3rd time today" and Orbit can be told when someone keeps ending it.
    Nothing is ever ended here; no other program is touched. Starting a program in another session needs SYSTEM:
    run as anyone else, the guard only reports what it would do.
#>

$script:GuardKinds = @('tray', 'helper')
$script:GuardGraceSeconds = 90
$script:GuardRetrySeconds = 600       # a start that failed is tried again after 10 minutes
$script:GuardStateName = 'session-guard.json'
$script:GuardRelaunchFile = Join-Path $PSScriptRoot 'SessionRelaunch.ps1'
# The relaunch functions (Get-OrbitRelaunchKind, Get-OrbitRelaunchPaths, Get-OrbitRelaunchCommandLine, the C# launcher).
if (-not (Get-Command Get-OrbitRelaunchKind -ErrorAction SilentlyContinue) -and (Test-Path -LiteralPath $script:GuardRelaunchFile)) {
    . $script:GuardRelaunchFile
}

# ---------------------------------------------------------------- pure logic (tests pass fake lists)
function Get-OrbitGuardPlan {
    # What to start now.
    #   -Processes {Pid, Name, CommandLine, Path, SessionId} (Get-OrbitRelaunchProcesses)
    #   -Sessions  session id -> "DOMAIN\user" (signed-in sessions only)
    #   -Seen      "<session>|<kind>" -> UTC time it was first seen missing (from the previous checks)
    #   -Installed kind -> $true when the program's installed file exists
    # Returns @{ Start = @({SessionId, User, Kind}); Seen = <new Seen table> }. A key leaves Seen once the program runs
    # again (or the session is gone); a planned start keeps its key with the time of this try, so a failing start is
    # tried again only after -RetrySeconds.
    param([object[]]$Processes, [hashtable]$Sessions, [hashtable]$Seen, $Paths, [hashtable]$Installed,
        [Parameter(Mandatory = $true)][datetime]$NowUtc, [int]$GraceSeconds = $script:GuardGraceSeconds,
        [int]$RetrySeconds = $script:GuardRetrySeconds, [string[]]$Kinds = $script:GuardKinds)
    if ($null -eq $Sessions) { $Sessions = @{} }
    if ($null -eq $Seen) { $Seen = @{} }
    if ($null -eq $Installed) { $Installed = @{} }
    $running = @{}
    foreach ($p in @($Processes)) {
        if ($null -eq $p) { continue }
        $kind = Get-OrbitRelaunchKind -Process $p -Paths $Paths
        if ($kind) { $running[('{0}|{1}' -f [int]$p.SessionId, $kind)] = $true }
    }
    $next = @{}
    $start = New-Object System.Collections.ArrayList
    foreach ($sid in @($Sessions.Keys | Sort-Object)) {
        if ([int]$sid -le 0) { continue }
        foreach ($kind in $Kinds) {
            if (-not $Installed[$kind]) { continue }
            $key = '{0}|{1}' -f [int]$sid, $kind
            if ($running.ContainsKey($key)) { continue }
            $first = $null
            if ($Seen.ContainsKey($key)) { $first = ConvertTo-OrbitRelaunchUtc $Seen[$key] }
            if ($null -eq $first -or $first -gt $NowUtc) { $next[$key] = $NowUtc; continue }
            $wait = if ($Seen.ContainsKey("$key|tried")) { $RetrySeconds } else { $GraceSeconds }
            if (($NowUtc - $first).TotalSeconds -lt $wait) {
                $next[$key] = $first
                if ($Seen.ContainsKey("$key|tried")) { $next["$key|tried"] = $true }
                continue
            }
            [void]$start.Add([pscustomobject]@{ SessionId = [int]$sid; User = [string]$Sessions[$sid]; Kind = $kind })
            $next[$key] = $NowUtc
            $next["$key|tried"] = $true
        }
    }
    return @{ Start = @($start); Seen = $next }
}

function Add-OrbitGuardCount {
    # Counts one start for -User / -Kind on the IST day of -NowUtc in -Counts (day -> "user|kind" -> n); days other than
    # today are dropped. Returns the new count for today.
    param([hashtable]$Counts, [string]$User, [string]$Kind, [datetime]$NowUtc)
    $day = $NowUtc.AddMinutes(330).ToString('yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
    foreach ($d in @($Counts.Keys)) { if ($d -ne $day) { $Counts.Remove($d) } }
    if (-not $Counts.ContainsKey($day)) { $Counts[$day] = @{} }
    $k = '{0}|{1}' -f $User.ToLowerInvariant(), $Kind
    $n = 1
    if ($Counts[$day].ContainsKey($k)) { $n = [int]$Counts[$day][$k] + 1 }
    $Counts[$day][$k] = $n
    return $n
}

function Format-OrbitGuardTimes {
    param([int]$N)
    switch ($N) { 1 { return 'first time today' } 2 { return '2nd time today' } 3 { return '3rd time today' } default { return "${N}th time today" } }
}

# ---------------------------------------------------------------- state file
function Read-OrbitGuardState {
    param([string]$DataDir)
    $s = @{ Seen = @{}; Counts = @{} }
    try {
        $f = Join-Path $DataDir $script:GuardStateName
        if (-not (Test-Path -LiteralPath $f)) { return $s }
        $o = [IO.File]::ReadAllText($f) | ConvertFrom-Json
        foreach ($p in @($o.seen.PSObject.Properties)) { $s.Seen[$p.Name] = $p.Value }
        foreach ($d in @($o.counts.PSObject.Properties)) {
            $s.Counts[$d.Name] = @{}
            foreach ($p in @($d.Value.PSObject.Properties)) { $s.Counts[$d.Name][$p.Name] = [int]$p.Value }
        }
    } catch { }
    return $s
}

function Save-OrbitGuardState {
    param([string]$DataDir, [hashtable]$State)
    try {
        $seen = [ordered]@{}
        foreach ($k in @($State.Seen.Keys | Sort-Object)) {
            $v = $State.Seen[$k]
            $seen[$k] = $(if ($v -is [datetime]) { $v.ToUniversalTime().ToString('o') } else { $v })
        }
        $doc = [ordered]@{ seen = $seen; counts = $State.Counts }
        [IO.File]::WriteAllText((Join-Path $DataDir $script:GuardStateName), (ConvertTo-Json -InputObject $doc -Depth 5 -Compress), (New-Object Text.UTF8Encoding($false)))
    } catch { }
}

# ---------------------------------------------------------------- the step
function Invoke-OrbitSessionGuard {
    # One check. Returns @{ Lines = @(log lines); Started = @({User, Kind, Count, SessionId}) }. Never throws.
    # Tests pass -Processes / -Sessions / -Actions (StartInSession { param($SessionId, $CommandLine) }) / -IsSystem.
    param([Parameter(Mandatory = $true)][string]$ProgramDir, [Parameter(Mandatory = $true)][string]$DataDir,
        [datetime]$NowUtc = [datetime]::UtcNow, [object[]]$Processes, [hashtable]$Sessions, [hashtable]$Actions, $IsSystem)
    $lines = New-Object System.Collections.Generic.List[string]
    $started = New-Object System.Collections.ArrayList
    try {
        if (-not (Get-Command Get-OrbitRelaunchKind -ErrorAction SilentlyContinue)) { return @{ Lines = @('session guard: SessionRelaunch.ps1 is missing'); Started = @() } }
        $paths = Get-OrbitRelaunchPaths -ProgramDir $ProgramDir
        $installed = @{ tray = (Test-Path -LiteralPath $paths.TrayExe -PathType Leaf); helper = (Test-Path -LiteralPath $paths.HelperPs1 -PathType Leaf) }
        if (-not $installed.tray -and -not $installed.helper) { return @{ Lines = @(); Started = @() } }
        if ($null -eq $IsSystem) { $IsSystem = [Security.Principal.WindowsIdentity]::GetCurrent().IsSystem }
        if ($null -eq $Sessions) {
            Import-OrbitRelaunchType
            $Sessions = @{}
            foreach ($s in [OrbitAgent.SessionLauncher]::Sessions()) {
                $Sessions[[int]$s.Id] = $(if ($s.Domain) { '{0}\{1}' -f $s.Domain, $s.User } else { [string]$s.User })
            }
        }
        if ($null -eq $Processes) { $Processes = @(Get-OrbitRelaunchProcesses) }
        $state = Read-OrbitGuardState -DataDir $DataDir
        $plan = Get-OrbitGuardPlan -Processes $Processes -Sessions $Sessions -Seen $state.Seen -Paths $paths -Installed $installed -NowUtc $NowUtc
        $state.Seen = $plan.Seen
        if (@($plan.Start).Count -gt 0) {
            if (-not $IsSystem) {
                foreach ($i in $plan.Start) { $lines.Add(('session guard: the {0} is not running in session {1} ({2}); starting it there needs SYSTEM' -f $(if ($i.Kind -eq 'tray') { 'PC Helper' } else { 'session helper' }), $i.SessionId, $i.User)) }
            } else {
                if ($null -eq $Actions) {
                    Import-OrbitRelaunchType
                    $workDir = Join-Path $env:SystemRoot 'System32'
                    $Actions = @{ StartInSession = { param($SessionId, $CommandLine) [OrbitAgent.SessionLauncher]::Start([int]$SessionId, [string]$CommandLine, $workDir) }.GetNewClosure() }
                }
                foreach ($i in $plan.Start) {
                    $what = if ($i.Kind -eq 'tray') { 'PC Helper (Orbit.exe)' } else { 'session helper' }
                    $cmd = Get-OrbitRelaunchCommandLine -Kind $i.Kind -Paths $paths
                    if (-not $cmd) { continue }
                    $newPid = 0
                    try { $newPid = [int](& $Actions.StartInSession $i.SessionId $cmd) } catch { $newPid = -1 }
                    if ($newPid -gt 0) {
                        $n = Add-OrbitGuardCount -Counts $state.Counts -User $i.User -Kind $i.Kind -NowUtc $NowUtc
                        $lines.Add(('session guard: the {0} was not running in session {1} ({2}); started it again (process {3}, {4})' -f $what, $i.SessionId, $i.User, $newPid, (Format-OrbitGuardTimes $n)))
                        [void]$started.Add([pscustomobject]@{ User = $i.User; Kind = $i.Kind; Count = $n; SessionId = $i.SessionId })
                    } else {
                        $lines.Add(('session guard: the {0} is not running in session {1} ({2}) and could not be started (Windows error {3}); trying again in 10 minutes' -f $what, $i.SessionId, $i.User, (-$newPid)))
                    }
                }
            }
        }
        Save-OrbitGuardState -DataDir $DataDir -State $state
    } catch { $lines.Add("session guard failed: $($_.Exception.Message)") }
    return @{ Lines = @($lines); Started = @($started) }
}
