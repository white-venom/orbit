#Requires -Version 5.1
<#
.SYNOPSIS
    Tests updater\SessionRelaunch.ps1 (old session helpers and tray icons restarted after an update) without admin
    rights and without touching any real session or process.

.DESCRIPTION
    Default (safe anywhere, any time):
      1. Parser check of the changed agent scripts.
      2. The planning and the actions with FAKE process lists, sessions and actions: which processes are Orbit's,
         old against new, session 0 / no user / no token, command lines, dry run, start and stop failures.
      3. The C# part compiles (nothing in it is called).
      4. The updater's and the installer's call of the relaunch script (a stub script in a %TEMP% folder): arguments,
         logging, a missing script.
      5. The session helper's version check (its functions, taken from the file, on a fake install folder).
    -Live adds read-only checks on this PC plus one throwaway test process (run them when nobody is presenting):
      the script itself with -DryRun, the session list, the token check failing without SYSTEM, ending a throwaway
      ping.exe only when pid AND start time match, and helper_version from a helper -Once run and orbit.users.
    Starting a program in another user's session needs SYSTEM: that part can only be checked in the lab.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File agent\tests\Test-Relaunch.ps1
    powershell -ExecutionPolicy Bypass -File agent\tests\Test-Relaunch.ps1 -Live
#>
[CmdletBinding()]
param(
    [switch]$Live,
    [switch]$Keep
)

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Relaunch = Join-Path $Agent 'updater\SessionRelaunch.ps1'
$Updater = Join-Path $Agent 'updater\updater.ps1'
$Installer = Join-Path $Agent 'installer\Install-Orbit.ps1'
$Helper = Join-Path $Agent 'helper\OrbitSessionHelper.ps1'
$Sessions = Join-Path $Agent 'collectors\sessions.ps1'
$Ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$Root = Join-Path $env:TEMP ('orbit-relaunch-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function Invoke-Ps([string]$File, [string[]]$ArgList) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $File @ArgList 2>&1 } finally { $ErrorActionPreference = $old }
    return [pscustomobject]@{ Code = $LASTEXITCODE; Out = (@($out | ForEach-Object { "$_" }) -join "`n") }
}

function Add-ChildResults($R) {
    foreach ($l in ($R.Out -split "`n")) {
        $p = $l.Trim() -split '\|', 3
        if ($p.Count -eq 3 -and ($p[0] -eq 'PASS' -or $p[0] -eq 'FAIL')) { Add-Result $p[1] ($p[0] -eq 'PASS') $p[2] }
    }
}

try {
    # ------------------------------------------------------------ 1. parser
    $bad = @()
    foreach ($f in @($Relaunch, $Updater, $Installer, $Helper, $Sessions, $PSCommandPath, (Join-Path $Agent 'updater\SessionGuard.ps1'), (Join-Path $Agent 'updater\OrbitLive.ps1'))) {
        $errs = $null; $tok = $null
        [void][Management.Automation.Language.Parser]::ParseFile($f, [ref]$tok, [ref]$errs)
        if ($errs -and @($errs).Count) { $bad += ('{0}: {1}' -f (Split-Path -Leaf $f), @($errs)[0].Message) }
    }
    Add-Result 'changed scripts parse' ($bad.Count -eq 0) ($bad -join '; ')

    # ------------------------------------------------------------ 2. planning and actions with fakes
    . $Relaunch   # functions only

    $pf = Join-Path $Root 'Program Files\Orbit'
    New-Item -ItemType Directory -Path (Join-Path $pf 'helper'), (Join-Path $pf 'tray') -Force | Out-Null
    foreach ($f in @('helper\OrbitSessionHelper.ps1', 'helper\OrbitSessionHelper.vbs', 'tray\Orbit.exe')) { [IO.File]::WriteAllText((Join-Path $pf $f), 'fake') }
    $paths = Get-OrbitRelaunchPaths -ProgramDir $pf
    $since = [datetime]::UtcNow.AddMinutes(-5)
    $old = $since.AddDays(-10); $new = $since.AddMinutes(2)
    $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $wsExe = Join-Path $env:SystemRoot 'System32\wscript.exe'
    $helperCmd = '"{0}" -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{1}"' -f $psExe, $paths.HelperPs1
    $vbsCmd = '"{0}" //B //Nologo "{1}"' -f $wsExe, $paths.HelperVbs
    function P($Id, $Name, $Cmd, $Path, $Session, $Started) {
        [pscustomobject]@{ Pid = $Id; Name = $Name; CommandLine = $Cmd; Path = $Path; SessionId = $Session; StartedUtc = $Started }
    }
    $procs = @(
        (P 101 'powershell.exe' $helperCmd $psExe 2 $old)                                   # old helper
        (P 102 'Orbit.exe' ('"{0}"' -f $paths.TrayExe) $paths.TrayExe 2 $old)                 # old tray
        (P 103 'powershell.exe' ($helperCmd.ToLowerInvariant()) $psExe 3 $old)                # path in another case
        (P 104 'Orbit.exe' $null ($paths.TrayDir + 'Orbit.exe.old-3559875b') 3 $old)          # renamed old tray
        (P 105 'Orbit.exe' $null $paths.TrayExe 3 $new)                                       # current tray
        (P 106 'powershell.exe' $helperCmd $psExe 0 $old)                                     # session 0
        (P 107 'powershell.exe' $helperCmd $psExe 5 $old)                                     # session without a user
        (P 108 'wscript.exe' $vbsCmd $wsExe 6 $old)                                           # launcher, no token
        (P 109 'powershell.exe' ('powershell -File "C:\dev\Orbit\agent\helper\OrbitSessionHelper.ps1" -Once') $psExe 2 $old)
        (P 110 'notepad.exe' ('notepad.exe "{0}"' -f $paths.HelperPs1) 'C:\Windows\notepad.exe' 2 $old)
        (P 111 'Orbit-Setup.exe' $null ($paths.TrayDir + 'Orbit-Setup.exe') 2 $old)
        (P 112 'Orbit.exe' $null 'C:\Users\x\Downloads\Orbit.exe' 2 $old)
        (P 113 'powershell.exe' ('powershell -Command "Get-Content ''{0}''"' -f $paths.HelperPs1) $psExe 2 $old)
        (P 114 'powershell.exe' $helperCmd $psExe 7 $null)                                    # no start time
        (P 115 'Orbit.exe' $null ($paths.TrayDir + 'sub\Orbit.exe') 2 $old)
        (P 116 'powershell.exe' $helperCmd $psExe 8 $new)                                     # current helper only
        (P 117 'wscript.exe' $vbsCmd $wsExe 9 $old)                                           # two old ones
        (P 118 'powershell.exe' $helperCmd $psExe 9 ($old.AddMinutes(1)))
    )
    $users = @{ 2 = 'OFFICE\pankaj'; 3 = 'OFFICE\sujeet'; 6 = 'OFFICE\amit'; 7 = 'OFFICE\ravi'; 8 = 'OFFICE\neha'; 9 = 'OFFICE\vikas' }

    $kinds = @{}; foreach ($p in $procs) { $kinds[$p.Pid] = Get-OrbitRelaunchKind -Process $p -Paths $paths }
    Add-Result 'helper: powershell -File <installed helper>, any letter case, and the .vbs launcher' (
        $kinds[101] -eq 'helper' -and $kinds[103] -eq 'helper' -and $kinds[108] -eq 'helper')
    Add-Result 'tray: Orbit.exe and its renamed old copy in the installed tray folder' ($kinds[102] -eq 'tray' -and $kinds[104] -eq 'tray')
    $never = @(109, 110, 111, 112, 113, 115) | Where-Object { $null -ne $kinds[$_] }
    Add-Result 'never matched: a helper copy elsewhere, other programs, Orbit-Setup.exe, Orbit.exe elsewhere or in a subfolder, a script that only reads the file' (@($never).Count -eq 0) ("matched: $($never -join ', ')")

    $plan = @(Get-OrbitRelaunchPlan -Processes $procs -Sessions $users -SinceUtc $since -Paths $paths)
    $sig = @($plan | ForEach-Object { '{0}:{1}:{2}:{3}:{4}' -f $_.SessionId, $_.Kind, (@($_.EndProcs | ForEach-Object { $_.Pid }) -join '+'), $_.Start, [bool]$_.Skip }) -join ' '
    $want = '0:helper:106:True:True 2:helper:101:True:False 2:tray:102:True:False 3:helper:103:True:False 3:tray:104:False:False 5:helper:107:True:True 6:helper:108:True:False 9:helper:117+118:True:False'
    Add-Result 'plan: old ones per session; session 0 and no-user sessions skipped; no start where a current copy runs; no start time = left alone' ($sig -eq $want) $sig

    # T11, no VBScript: the helper starts through "Orbit.exe /start-helper" when the installed tray can do it, else a
    # hidden PowerShell; the old .vbs (still in this fake folder) is never used again.
    $cmdHelper = Get-OrbitRelaunchCommandLine -Kind helper -Paths $paths -TrayLaunches $true
    $cmdTray = Get-OrbitRelaunchCommandLine -Kind tray -Paths $paths
    Add-Result 'start command = the logon task''s (Orbit.exe /start-helper; the tray exe)' ($cmdHelper -eq ('"{0}" /start-helper' -f $paths.TrayExe) -and $cmdTray -eq ('"{0}"' -f $paths.TrayExe)) "$cmdHelper | $cmdTray"
    $noWs = Join-Path $Root 'nowindows'
    $fallback = Get-OrbitRelaunchCommandLine -Kind helper -Paths $paths -SystemRoot $noWs -TrayLaunches $false
    Add-Result 'a tray that can''t start the helper: the hidden PowerShell (no VBScript)' ($fallback -eq ('"{0}\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{1}"' -f $noWs, $paths.HelperPs1)) $fallback
    $auto = Get-OrbitRelaunchCommandLine -Kind helper -Paths $paths
    Add-Result 'a tray without a version (fake file, no version.txt) counts as unable: hidden PowerShell, never wscript' ($auto -eq $helperCmd -and $auto -notmatch 'wscript|\.vbs') $auto
    # The tray's file version against version.txt: a copy of a Windows program stands in for Orbit.exe.
    $vpf = Join-Path $Root 'versioned\Orbit'
    New-Item -ItemType Directory -Path (Join-Path $vpf 'tray'), (Join-Path $vpf 'helper') -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $env:SystemRoot 'System32\whoami.exe') -Destination (Join-Path $vpf 'tray\Orbit.exe')
    [IO.File]::WriteAllText((Join-Path $vpf 'helper\OrbitSessionHelper.ps1'), 'fake')
    $vfv = (Get-Item -LiteralPath (Join-Path $vpf 'tray\Orbit.exe')).VersionInfo
    $vpaths = Get-OrbitRelaunchPaths -ProgramDir $vpf
    [IO.File]::WriteAllText($vpaths.VersionFile, ('{0}.{1}.{2}' -f $vfv.FileMajorPart, $vfv.FileMinorPart, $vfv.FileBuildPart))
    $same = Test-OrbitRelaunchTrayLauncher -Paths $vpaths
    [IO.File]::WriteAllText($vpaths.VersionFile, ('{0}.{1}.{2}' -f ($vfv.FileMajorPart + 1), 0, 0))
    $older = Test-OrbitRelaunchTrayLauncher -Paths $vpaths
    Add-Result 'tray launcher: the tray of the installed version (or newer) starts the helper; an older tray does not' ($same -and -not $older) "same $same, older $older"
    # T11 fallback: when Orbit.exe won't start (missing, blocked by an antivirus), the hidden PowerShell starts the helper.
    [IO.File]::WriteAllText($vpaths.VersionFile, ('{0}.{1}.{2}' -f $vfv.FileMajorPart, $vfv.FileMinorPart, $vfv.FileBuildPart))
    $script:FbStarted = New-Object System.Collections.Generic.List[string]
    $fb = @{ TestToken = { 0 }; StopProcess = { $true }
             StartInSession = { param($SessionId, $CommandLine) $script:FbStarted.Add($CommandLine); if ($CommandLine -match '/start-helper$') { -1260 } else { 4321 } } }
    $fbItem = [pscustomobject]@{ SessionId = 2; User = 'OFFICE\pankaj'; Kind = 'helper'; EndProcs = @((P 130 'powershell.exe' 'x' $psExe 2 $old)); Start = $true; Skip = $null }
    $fl = @(Invoke-OrbitRelaunchPlan -Plan @($fbItem) -Paths $vpaths -Actions $fb)
    Add-Result 'Orbit.exe would not start (e.g. blocked by an antivirus): the helper starts with the hidden PowerShell instead' (
        $script:FbStarted.Count -eq 2 -and $script:FbStarted[0] -match '/start-helper$' -and $script:FbStarted[1] -match '-WindowStyle Hidden -File ' -and
        $fl[0] -match 'restarted with the current files .*started process 4321.*Orbit\.exe would not start: started with PowerShell') ($fl -join ' / ')
    # N6: Orbit.exe starts but ends with an error within 10 s: the same fallback at once (and no second start when it ended well).
    $script:FbStarted.Clear(); $script:FbWaits = New-Object System.Collections.Generic.List[int]; $script:FbExit = 5
    $fb2 = @{ TestToken = { 0 }; StopProcess = { $true }
              StartInSession = { param($SessionId, $CommandLine, $WaitMs = 0) $script:FbStarted.Add($CommandLine); $script:FbWaits.Add([int]$WaitMs); if ($CommandLine -match '/start-helper$') { 4000 } else { 4321 } }
              LastExit = { $script:FbExit } }
    $fl2 = @(Invoke-OrbitRelaunchPlan -Plan @($fbItem) -Paths $vpaths -Actions $fb2)
    Add-Result 'Orbit.exe starts but ends with an error within 10 s: the helper starts with the hidden PowerShell at once (waits 10 s only for Orbit.exe)' (
        $script:FbStarted.Count -eq 2 -and $script:FbStarted[1] -match '-WindowStyle Hidden -File ' -and $script:FbWaits[0] -eq 10000 -and $script:FbWaits[1] -eq 0 -and
        $fl2[0] -match 'started process 4321.*Orbit\.exe ended with error 5: started with PowerShell') ($fl2 -join ' / ')
    foreach ($ok in 0, -1, $null) {
        $script:FbStarted.Clear(); $script:FbExit = $ok
        $fl3 = @(Invoke-OrbitRelaunchPlan -Plan @($fbItem) -Paths $vpaths -Actions $fb2)
        Add-Result "Orbit.exe ends well or is still running (exit '$ok'): no second start" ($script:FbStarted.Count -eq 1 -and $fl3[0] -match 'started process 4000' -and $fl3[0] -notmatch 'PowerShell') ($fl3 -join ' / ')
    }
    $script:FbStarted.Clear()
    $fl4 = @(Invoke-OrbitRelaunchPlan -Plan @([pscustomobject]@{ SessionId = 2; User = 'OFFICE\pankaj'; Kind = 'tray'; EndProcs = @((P 131 'Orbit.exe' 'x' $paths.TrayExe 2 $old)); Start = $true; Skip = $null }) -Paths $vpaths -Actions $fb2)
    Add-Result 'the tray icon is never waited for or retried with PowerShell' ($script:FbStarted.Count -eq 1 -and $script:FbWaits[-1] -eq 0) ($fl4 -join ' / ')
    $launcherKind = Get-OrbitRelaunchKind -Process (P 120 'Orbit.exe' ('"{0}" /start-helper' -f $paths.TrayExe) $paths.TrayExe 2 $old) -Paths $paths
    Add-Result 'a running "Orbit.exe /start-helper" (it ends at once) is not a tray icon' ($null -eq $launcherKind) "$launcherKind"

    $script:Stopped = New-Object System.Collections.Generic.List[int]
    $script:Started = New-Object System.Collections.Generic.List[string]
    $script:TokenAsked = New-Object System.Collections.Generic.List[int]
    $fake = @{
        TestToken      = { param($SessionId) $script:TokenAsked.Add([int]$SessionId); if ($SessionId -eq 6) { 1314 } else { 0 } }
        StopProcess    = { param($Process) $script:Stopped.Add([int]$Process.Pid); $true }
        StartInSession = { param($SessionId, $CommandLine) $script:Started.Add(('{0}={1}' -f $SessionId, $CommandLine)); 5000 + [int]$SessionId }
    }
    $lines = @(Invoke-OrbitRelaunchPlan -Plan $plan -Paths $paths -Actions $fake)
    $stopText = ($script:Stopped | Sort-Object) -join ','
    Add-Result 'ends exactly the old Orbit processes of sessions it can start in' ($stopText -eq '101,102,103,104,117,118') $stopText
    $startText = $script:Started -join ' | '
    Add-Result 'starts helper/tray in sessions 2, 3 (helper only) and 9, as that session''s user (never the old .vbs)' ($startText -eq ("2=$helperCmd | 2=$cmdTray | 3=$helperCmd | 9=$helperCmd")) $startText
    Add-Result 'no token (not SYSTEM / error 1314): old helper left running, nothing ended' ((@($lines | Where-Object { $_ -match '^session 6 \(OFFICE\\amit\): old session helper .*left running: .*Windows error 1314' }).Count -eq 1) -and ($script:Stopped -notcontains 108))
    Add-Result 'token checked once per session, before anything is ended' ((($script:TokenAsked | Sort-Object -Unique) -join ',') -eq '2,3,6,9' -and $script:TokenAsked.Count -eq 4) (($script:TokenAsked) -join ',')
    Add-Result 'one line per action plus a summary' ($lines.Count -eq 9 -and $lines[-1] -eq '5 restarted, 3 left as they were' -and @($lines | Where-Object { $_ -match 'session 2 \(OFFICE\\pankaj\): session helper restarted .*started process 5002' }).Count -eq 1) ($lines -join ' / ')

    $throw = @{ TestToken = { throw 'called' }; StopProcess = { throw 'called' }; StartInSession = { throw 'called' } }
    $dry = @(Invoke-OrbitRelaunchPlan -Plan $plan -Paths $paths -Actions $throw -DryRun)
    Add-Result 'dry run: only "would" lines, no action called' (@($dry | Where-Object { $_ -match 'would end' }).Count -eq 6 -and @($dry | Where-Object { $_ -match 'restarted|ended the old' }).Count -eq 0) ($dry -join ' / ')

    $one = @($plan | Where-Object { $_.SessionId -eq 2 -and $_.Kind -eq 'helper' })
    $failStart = @{ TestToken = { 0 }; StopProcess = { $true }; StartInSession = { -2 } }
    $l = @(Invoke-OrbitRelaunchPlan -Plan $one -Paths $paths -Actions $failStart)
    Add-Result 'start fails: says so (Windows error), the logon task starts it at the next sign-in' ($l[0] -match 'could not start the current one \(Windows error 2\)') $l[0]
    $script:Started.Clear()
    $failStop = @{ TestToken = { 0 }; StopProcess = { $false }; StartInSession = { $script:Started.Add('x'); 1 } }
    $l = @(Invoke-OrbitRelaunchPlan -Plan $one -Paths $paths -Actions $failStop)
    Add-Result 'stop fails: nothing new is started' ($l[0] -match 'could not end the old session helper' -and $script:Started.Count -eq 0) $l[0]

    Remove-Item -LiteralPath $paths.TrayExe -Force
    $script:Stopped.Clear()
    $trayOnly = @($plan | Where-Object { $_.SessionId -eq 2 -and $_.Kind -eq 'tray' })
    $l = @(Invoke-OrbitRelaunchPlan -Plan $trayOnly -Paths $paths -Actions $fake)
    Add-Result 'tray file missing: the running tray is left alone' ($l[0] -match 'left running: the installed file is missing' -and $script:Stopped.Count -eq 0) $l[0]
    [IO.File]::WriteAllText($paths.TrayExe, 'fake')

    $l = @(Invoke-OrbitSessionRelaunch -Paths $paths -SinceUtc $since -Processes $procs -Sessions $users -Actions $throw -IsSystem $false)
    Add-Result 'not SYSTEM: one line, nothing ended or started' ($l.Count -eq 1 -and $l[0] -match '^8 old session helper / tray process\(es\) keep running .*needs SYSTEM') $l[0]
    $l = @(Invoke-OrbitSessionRelaunch -Paths $paths -SinceUtc $since -Processes @($procs | Where-Object { $_.Pid -in 105, 109, 110, 116 }) -Sessions $users -Actions $throw -IsSystem $true)
    Add-Result 'nothing old: "nothing to restart", no session lookup or action' ($l.Count -eq 1 -and $l[0] -match '^nothing to restart') $l[0]
    $script:Stopped.Clear(); $script:Started.Clear(); $script:TokenAsked.Clear()
    $l = @(Invoke-OrbitSessionRelaunch -Paths $paths -SinceUtc $since -Processes $procs -Sessions $users -Actions $fake -IsSystem $true)
    Add-Result 'whole step with fakes (as SYSTEM): same result as the plan' ($l[-1] -eq '5 restarted, 3 left as they were' -and $script:Stopped.Count -eq 6) $l[-1]

    $u = ConvertTo-OrbitRelaunchUtc '2026-10-05T04:30:00Z'
    Add-Result 'time argument: ISO text read as UTC; anything else refused' ($u.Kind -eq 'Utc' -and $u.Hour -eq 4 -and $u.Minute -eq 30 -and $null -eq (ConvertTo-OrbitRelaunchUtc 'not a time')) "$u"

    # ------------------------------------------------------------ 3. the C# part compiles (nothing is called)
    try {
        Import-OrbitRelaunchType
        $t = [type]'OrbitAgent.SessionLauncher'
        $m = @($t.GetMethods() | ForEach-Object { $_.Name })
        Add-Result 'C# session launcher compiles (Sessions, TestToken, Start)' (($m -contains 'Sessions') -and ($m -contains 'TestToken') -and ($m -contains 'Start'))
    } catch { Add-Result 'C# session launcher compiles' $false $_.Exception.Message }

    # ------------------------------------------------------------ 4. how the updater and the installer call it
    $stub = "param([string]`$SinceUtc, [string]`$OrbitProgramDir, [switch]`$DryRun)`r`n" +
        'Write-Output ("Session relaunch: stub since={0} dir={1} dry={2}" -f $SinceUtc, $OrbitProgramDir, [bool]$DryRun)'
    $unit = @'
param($Updater, $Installer, $Root, $StubPath)
$ErrorActionPreference = 'Stop'
$Stub = [IO.File]::ReadAllText($StubPath)
$t = [datetime]::SpecifyKind([datetime]'2026-10-05 04:30:00', 'Utc')
# ---- updater
$pd = Join-Path $Root 'upd'
New-Item -ItemType Directory -Path (Join-Path $pd 'updater') -Force | Out-Null
. $Updater -DataDir $pd -ProgramDir $pd
$stubFile = Join-Path $pd 'updater\SessionRelaunch.ps1'
[IO.File]::WriteAllText($stubFile, $Stub)
Invoke-OrbitUpdaterRelaunch -SinceUtc $t
$log = [IO.File]::ReadAllText((Join-Path $pd 'update.log'))
if ($log -match ('Session relaunch: stub since=2026-10-05T04:30:00Z dir=' + [regex]::Escape($pd) + ' dry=False')) { 'PASS|updater: runs the installed relaunch script with the install start time and logs its lines|' } else { "FAIL|updater: relaunch call|$log" }
Remove-Item -LiteralPath $stubFile -Force
$before = $log.Length
try { Invoke-OrbitUpdaterRelaunch -SinceUtc $t; $ok = ([IO.File]::ReadAllText((Join-Path $pd 'update.log'))).Length -eq $before } catch { $ok = $false }
if ($ok) { 'PASS|updater: no relaunch script (older package): skipped quietly|' } else { 'FAIL|updater: missing relaunch script|' }
[IO.File]::WriteAllText($stubFile, 'throw "broken"')
try { Invoke-OrbitUpdaterRelaunch -SinceUtc $t; 'PASS|updater: a failing relaunch script never fails the update|' } catch { "FAIL|updater: failing relaunch script|$($_.Exception.Message)" }
# ---- installer
. $Installer
$ProgramDir = Join-Path $Root 'inst'
New-Item -ItemType Directory -Path (Join-Path $ProgramDir 'updater') -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $ProgramDir 'updater\SessionRelaunch.ps1'), $Stub)
Invoke-OrbitSessionRelaunchStep -SinceUtc $t
$buf = $script:LogBuffer -join "`n"
if ($buf -match 'Session relaunch: stub since=2026-10-05T04:30:00Z dir= dry=False') { 'PASS|installer: runs the installed relaunch script with the time before the file copy and logs its lines|' } else { "FAIL|installer: relaunch call|$buf" }
Remove-Item -LiteralPath (Join-Path $ProgramDir 'updater\SessionRelaunch.ps1') -Force
Invoke-OrbitSessionRelaunchStep -SinceUtc $t
if (($script:LogBuffer -join "`n") -match 'Session relaunch: not in this package') { 'PASS|installer: no relaunch script: one warning, the install goes on|' } else { 'FAIL|installer: missing relaunch script|' }
'@
    $unitFile = Join-Path $Root 'unit.ps1'
    [IO.File]::WriteAllText($unitFile, $unit, (New-Object Text.UTF8Encoding($true)))
    $stubPath = Join-Path $Root 'stub.ps1'
    [IO.File]::WriteAllText($stubPath, $stub)   # a file: quotes in a command-line argument get lost in PS 5.1
    $r = Invoke-Ps $unitFile @($Updater, $Installer, $Root, $stubPath)
    Add-ChildResults $r
    if (@($r.Out -split "`n" | Where-Object { $_ -match '^(PASS|FAIL)\|' }).Count -lt 5) { Add-Result 'updater/installer call checks ran to the end' $false $r.Out }

    # ------------------------------------------------------------ 5. the helper's own version check
    $tok = $null; $errs = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile($Helper, [ref]$tok, [ref]$errs)
    $fns = @($ast.FindAll({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and @('Get-InstalledAgentVersion', 'Test-HelperReplaced') -contains $n.Name }, $true))
    foreach ($f in $fns) { . ([scriptblock]::Create($f.Extent.Text)) }
    $fakeHelper = Join-Path $Root 'agent-install\helper\OrbitSessionHelper.ps1'
    New-Item -ItemType Directory -Path (Split-Path -Parent $fakeHelper) -Force | Out-Null
    [IO.File]::WriteAllText($fakeHelper, '# fake')
    [IO.File]::SetLastWriteTimeUtc($fakeHelper, [datetime]::SpecifyKind([datetime]'2025-12-31 18:30:00', 'Utc'))   # what update packages give
    $vt = Join-Path $Root 'agent-install\version.txt'
    [IO.File]::WriteAllText($vt, "0.2.6")
    $selfPath = $fakeHelper
    $selfStamp = [IO.File]::GetLastWriteTimeUtc($selfPath)
    $selfVersion = Get-InstalledAgentVersion
    $same = Test-HelperReplaced
    [IO.File]::WriteAllText($fakeHelper, '# new helper')
    [IO.File]::SetLastWriteTimeUtc($fakeHelper, [datetime]::SpecifyKind([datetime]'2025-12-31 18:30:00', 'Utc'))   # same fixed time again
    $fileOnly = Test-HelperReplaced
    [IO.File]::WriteAllText($vt, "0.3.0")
    $afterInstall = Test-HelperReplaced
    Add-Result 'helper: reads its agent version from version.txt' ($fns.Count -eq 2 -and $selfVersion -eq '0.2.6') "$selfVersion"
    Add-Result 'helper: an update package (same fixed file time) is noticed once version.txt changes' (-not $same -and -not $fileOnly -and $afterInstall) "same=$same fileOnly=$fileOnly afterInstall=$afterInstall"
    [IO.File]::WriteAllText($vt, "0.2.6")
    [IO.File]::SetLastWriteTimeUtc($fakeHelper, [datetime]::UtcNow)
    Add-Result 'helper: a hand-copied script (new file time) is still noticed' (Test-HelperReplaced)
    $helperText = [IO.File]::ReadAllText($Helper)
    $sessText = [IO.File]::ReadAllText($Sessions)
    Add-Result 'helper writes helper_version; orbit.users passes it on per session (extra field, old fields unchanged)' (
        $helperText -match 'helper_version\s*=\s*\$selfVersion' -and $sessText -match "helper_version\s*=\s*if \(\`$h -and \`$h\.PSObject\.Properties\['helper_version'\]")

    # ------------------------------------------------------------ 5b. T1b: the session guard (PC Helper / helper start again)
    . (Join-Path $Agent 'updater\SessionGuard.ps1')
    $g0 = [datetime]::SpecifyKind([datetime]'2026-10-13 05:00:00', 'Utc')
    $gUsers = @{ 2 = 'OFFICE\pankaj'; 3 = 'OFFICE\sujeet'; 10 = 'OFFICE\lata' }
    $gProcs = @(
        (P 201 'powershell.exe' $helperCmd $psExe 2 $old)
        (P 202 'Orbit.exe' $null $paths.TrayExe 2 $old)
        (P 203 'Orbit.exe' $null $paths.TrayExe 3 $old)
        (P 204 'Orbit.exe' $null $paths.TrayExe 11 $old)      # a session without a signed-in user
        (P 205 'powershell.exe' $helperCmd $psExe 0 $old)     # session 0
    )
    $both = @{ tray = $true; helper = $true }
    $p1 = Get-OrbitGuardPlan -Processes $gProcs -Sessions $gUsers -Seen @{} -Paths $paths -Installed $both -NowUtc $g0
    $seenKeys = (@($p1.Seen.Keys) | Sort-Object) -join ','
    Add-Result 'guard: the first look only notes what is missing (a fresh sign-in is left alone)' (@($p1.Start).Count -eq 0 -and $seenKeys -eq '10|helper,10|tray,3|helper') $seenKeys
    $p2 = Get-OrbitGuardPlan -Processes $gProcs -Sessions $gUsers -Seen $p1.Seen -Paths $paths -Installed $both -NowUtc $g0.AddSeconds(60)
    Add-Result 'guard: still inside the 90 seconds: nothing started' (@($p2.Start).Count -eq 0)
    $p3 = Get-OrbitGuardPlan -Processes $gProcs -Sessions $gUsers -Seen $p2.Seen -Paths $paths -Installed $both -NowUtc $g0.AddSeconds(100)
    $sig = (@($p3.Start | ForEach-Object { '{0}:{1}:{2}' -f $_.SessionId, $_.Kind, $_.User })) -join ' '
    Add-Result 'guard: missing at two checks 90 s apart: started in that session as its user; never session 0 or a session without a user' ($sig -eq '3:helper:OFFICE\sujeet 10:tray:OFFICE\lata 10:helper:OFFICE\lata') $sig
    $back = @($gProcs) + @((P 206 'Orbit.exe' $null $paths.TrayExe 10 $new))
    $p4 = Get-OrbitGuardPlan -Processes $back -Sessions $gUsers -Seen $p3.Seen -Paths $paths -Installed $both -NowUtc $g0.AddSeconds(160)
    Add-Result 'guard: a program running again leaves the list' (-not $p4.Seen.ContainsKey('10|tray') -and -not $p4.Seen.ContainsKey('10|tray|tried') -and @($p4.Start).Count -eq 0)
    $p5 = Get-OrbitGuardPlan -Processes $back -Sessions $gUsers -Seen $p4.Seen -Paths $paths -Installed $both -NowUtc $g0.AddSeconds(650)
    $p6 = Get-OrbitGuardPlan -Processes $back -Sessions $gUsers -Seen $p5.Seen -Paths $paths -Installed $both -NowUtc $g0.AddSeconds(710)
    $sig6 = (@($p6.Start | ForEach-Object { '{0}:{1}' -f $_.SessionId, $_.Kind })) -join ' '
    Add-Result 'guard: a start that did not take is tried again only after 10 minutes' (@($p5.Start).Count -eq 0 -and $sig6 -eq '3:helper 10:helper') $sig6
    $noTray = Get-OrbitGuardPlan -Processes @() -Sessions @{ 4 = 'OFFICE\x' } -Seen @{ '4|tray' = $g0; '4|helper' = $g0 } -Paths $paths -Installed @{ tray = $false; helper = $true } -NowUtc $g0.AddMinutes(5)
    Add-Result 'guard: a PC without the tray file never gets one started' ((@($noTray.Start | ForEach-Object { $_.Kind }) -join ',') -eq 'helper')
    $counts = @{}
    $n1 = Add-OrbitGuardCount -Counts $counts -User 'OFFICE\Lata' -Kind tray -NowUtc $g0
    $n2 = Add-OrbitGuardCount -Counts $counts -User 'office\lata' -Kind tray -NowUtc $g0.AddHours(2)
    $n3 = Add-OrbitGuardCount -Counts $counts -User 'OFFICE\Lata' -Kind tray -NowUtc $g0.AddDays(1)
    Add-Result 'guard: starts are counted per user and program per IST day (any letter case); other days are dropped' ($n1 -eq 1 -and $n2 -eq 2 -and $n3 -eq 1 -and $counts.Count -eq 1) "$n1 $n2 $n3"
    Add-Result 'guard: count words' ((Format-OrbitGuardTimes 1) -eq 'first time today' -and (Format-OrbitGuardTimes 3) -eq '3rd time today' -and (Format-OrbitGuardTimes 5) -eq '5th time today')

    $gData = Join-Path $Root 'guard-data'
    New-Item -ItemType Directory -Path $gData -Force | Out-Null
    $script:GuardStarted = New-Object System.Collections.Generic.List[string]
    $gFake = @{ StartInSession = { param($SessionId, $CommandLine) $script:GuardStarted.Add(('{0}={1}' -f $SessionId, $CommandLine)); 7000 + [int]$SessionId } }
    $only = @{ 3 = 'OFFICE\sujeet' }
    $r1 = Invoke-OrbitSessionGuard -ProgramDir $pf -DataDir $gData -NowUtc $g0 -Processes $gProcs -Sessions $only -Actions $gFake -IsSystem $true
    $r2 = Invoke-OrbitSessionGuard -ProgramDir $pf -DataDir $gData -NowUtc $g0.AddSeconds(120) -Processes $gProcs -Sessions $only -Actions $gFake -IsSystem $true
    Add-Result 'guard step: the state survives between runs (state file); the helper starts in session 3 with the logon task''s command' (@($r1.Lines).Count -eq 0 -and $script:GuardStarted.Count -eq 1 -and $script:GuardStarted[0] -eq ('3=' + (Get-OrbitRelaunchCommandLine -Kind helper -Paths $paths)) -and (Test-Path -LiteralPath (Join-Path $gData 'session-guard.json'))) (($r2.Lines) -join ' / ')
    Add-Result 'guard step: one log line with the count, and the start is reported back' ((@($r2.Lines) -join '') -match 'session helper was not running in session 3 \(OFFICE\\sujeet\); started it again \(process 7003, first time today\)' -and @($r2.Started).Count -eq 1 -and $r2.Started[0].Count -eq 1) (($r2.Lines) -join ' / ')
    $r3 = Invoke-OrbitSessionGuard -ProgramDir $pf -DataDir $gData -NowUtc $g0.AddSeconds(180) -Processes ($gProcs + @((P 207 'powershell.exe' $helperCmd $psExe 3 $new))) -Sessions $only -Actions $gFake -IsSystem $true
    $r4 = Invoke-OrbitSessionGuard -ProgramDir $pf -DataDir $gData -NowUtc $g0.AddSeconds(240) -Processes $gProcs -Sessions $only -Actions $gFake -IsSystem $true
    $r5 = Invoke-OrbitSessionGuard -ProgramDir $pf -DataDir $gData -NowUtc $g0.AddSeconds(340) -Processes $gProcs -Sessions $only -Actions $gFake -IsSystem $true
    Add-Result 'guard step: ended again by the user -> started again, "2nd time today"' ((@($r5.Lines) -join '') -match '2nd time today' -and $script:GuardStarted.Count -eq 2 -and @($r3.Lines).Count -eq 0 -and @($r4.Lines).Count -eq 0) (($r5.Lines) -join ' / ')
    $gData2 = Join-Path $Root 'guard-data2'
    New-Item -ItemType Directory -Path $gData2 -Force | Out-Null
    [void](Invoke-OrbitSessionGuard -ProgramDir $pf -DataDir $gData2 -NowUtc $g0 -Processes $gProcs -Sessions $only -Actions $throw -IsSystem $false)
    $rn = Invoke-OrbitSessionGuard -ProgramDir $pf -DataDir $gData2 -NowUtc $g0.AddSeconds(120) -Processes $gProcs -Sessions $only -Actions $throw -IsSystem $false
    Add-Result 'guard step: not SYSTEM -> says it needs SYSTEM, starts nothing' ((@($rn.Lines) -join '') -match 'needs SYSTEM' -and @($rn.Started).Count -eq 0) (($rn.Lines) -join ' / ')
    $gFail = @{ StartInSession = { param($SessionId, $CommandLine) -5 } }
    $gData3 = Join-Path $Root 'guard-data3'
    New-Item -ItemType Directory -Path $gData3 -Force | Out-Null
    [void](Invoke-OrbitSessionGuard -ProgramDir $pf -DataDir $gData3 -NowUtc $g0 -Processes $gProcs -Sessions $only -Actions $gFail -IsSystem $true)
    $rf = Invoke-OrbitSessionGuard -ProgramDir $pf -DataDir $gData3 -NowUtc $g0.AddSeconds(120) -Processes $gProcs -Sessions $only -Actions $gFail -IsSystem $true
    Add-Result 'guard step: a failed start says so (Windows error) and is tried again later' ((@($rf.Lines) -join '') -match 'could not be started \(Windows error 5\); trying again in 10 minutes' -and @($rf.Started).Count -eq 0) (($rf.Lines) -join ' / ')
    $liveText = [IO.File]::ReadAllText((Join-Path $Agent 'updater\OrbitLive.ps1'))
    Add-Result 'Orbit Live runs the guard every 2 minutes from its watchdog' ($liveText -match '\$script:GuardEveryMinutes = 2' -and $liveText -match 'Invoke-LiveSessionGuard -NowUtc \$now')

    # ------------------------------------------------------------ 6. -Live: this PC, read-only + one throwaway process
    if ($Live) {
        $r = Invoke-Ps $Relaunch @('-DryRun', '-SinceUtc', '2026-01-01T00:00:00Z', '-OrbitProgramDir', $pf)
        Add-Result 'live: script -DryRun on a test folder: exit 0, nothing to restart' ($r.Code -eq 0 -and $r.Out -match 'Session relaunch: nothing to restart') $r.Out
        if (Test-Path -LiteralPath (Join-Path $env:ProgramFiles 'Orbit\version.txt')) {
            $r = Invoke-Ps $Relaunch @('-DryRun')
            Add-Result 'live: script -DryRun on the installed Orbit: a plan, nothing done' ($r.Code -eq 0 -and $r.Out -match '^Session relaunch: ') $r.Out
        }
        $mySession = [Diagnostics.Process]::GetCurrentProcess().SessionId
        $list = @([OrbitAgent.SessionLauncher]::Sessions())
        $me = @($list | Where-Object { $_.Id -eq $mySession })
        Add-Result 'live: session list has this session and its user' ($me.Count -eq 1 -and $me[0].User -ieq $env:USERNAME) ("{0} sessions" -f $list.Count)
        $code = [OrbitAgent.SessionLauncher]::TestToken($mySession)
        $isSystem = [Security.Principal.WindowsIdentity]::GetCurrent().IsSystem
        Add-Result 'live: without SYSTEM the user token is refused (so nothing could be ended)' ($isSystem -or $code -ne 0) "error $code"
        $ping = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\PING.EXE') -ArgumentList '-n', '60', '127.0.0.1' -WindowStyle Hidden -PassThru
        Start-Sleep -Milliseconds 300
        $realStart = $ping.StartTime.ToUniversalTime()
        $r1 = Stop-OrbitRelaunchProcess -Process ([pscustomobject]@{ Pid = $ping.Id; StartedUtc = $realStart.AddHours(-1) })
        $alive = -not $ping.HasExited
        $r2 = Stop-OrbitRelaunchProcess -Process ([pscustomobject]@{ Pid = $ping.Id; StartedUtc = $realStart })
        Add-Result 'live: a process is ended only when pid AND start time match' ($r1 -and $alive -and $r2 -and $ping.HasExited) "mismatch kept it: $alive"
        if (-not $ping.HasExited) { try { $ping.Kill() } catch { } }
        $idle = Join-Path $Root 'idle'
        New-Item -ItemType Directory -Path $idle | Out-Null
        $r = Invoke-Ps $Helper @('-Once', '-OutputDir', $idle)
        $hf = @(Get-ChildItem -LiteralPath $idle -Filter '*.json')
        $hv = if ($hf.Count) { (Get-Content -Raw -LiteralPath $hf[0].FullName | ConvertFrom-Json).helper_version } else { $null }
        $agentVersion = ([IO.File]::ReadAllText((Join-Path $Agent 'VERSION'))).Trim()
        Add-Result 'live: helper -Once writes helper_version' ($hv -eq $agentVersion) "$hv"
        $r = Invoke-Ps (Join-Path $Agent 'collectors\sessions.ps1') @('-Users', '-IdleDir', $idle, '-NoReuse')
        $mine = @(@(($r.Out | ConvertFrom-Json).users) | Where-Object { [int]$_.session_id -eq $mySession })
        Add-Result 'live: orbit.users shows helper_version for this session' ($mine.Count -eq 1 -and $mine[0].helper_version -eq $agentVersion) "$($mine | ForEach-Object { $_.helper_version })"
    } else {
        Write-Host 'Skipped the -Live checks (read-only checks on this PC and one throwaway ping.exe).' -ForegroundColor Yellow
    }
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
