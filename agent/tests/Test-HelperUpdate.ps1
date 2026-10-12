#Requires -Version 5.1
<#
.SYNOPSIS
    Tests the session helper's agent update check (agent 0.3.1) without admin rights, without a server and without
    touching any scheduled task.

.DESCRIPTION
    Everything runs in a new %TEMP% folder (deleted afterwards; -Keep keeps it):
      1. Parser check of the helper, the updater, the installer and this file.
      2. The helper's functions (taken from the file) on a fake install folder, with a FAKE server answer and a FAKE
         "schtasks /run": no hint file, no update, same version, newer version, rollback, rate limits (shared marker and
         in memory), a marker edited into the future, a missing marker, no answer, a failed start, the log line.
      3. The helper's pinned-TLS C# part compiles (nothing in it is called).
      4. The updater writes helper-update.json and creates helper-trigger.txt with "Users: read + write, no delete".
      5. The installer's task right: the SDDL gets exactly one "(A;;GRGX;;;BU)" entry, also on -Upgrade.
    The real schtasks /run as a standard user and the server call need the lab (docs/setup/07-agent-updates.md).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File agent\tests\Test-HelperUpdate.ps1
#>
[CmdletBinding()]
param([switch]$Keep)

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Helper = Join-Path $Agent 'helper\OrbitSessionHelper.ps1'
$Updater = Join-Path $Agent 'updater\updater.ps1'
$Installer = Join-Path $Agent 'installer\Install-Orbit.ps1'
$Root = Join-Path $env:TEMP ('orbit-helper-update-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function Get-FileFunctions([string]$File, [string[]]$Names) {
    $tok = $null; $errs = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile($File, [ref]$tok, [ref]$errs)
    $fns = @($ast.FindAll({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $Names -contains $n.Name }, $true))
    return [pscustomobject]@{ Ast = $ast; Text = (($fns | ForEach-Object { $_.Extent.Text }) -join "`n"); Count = $fns.Count }
}

try {
    # ------------------------------------------------------------ 1. parser
    $bad = @()
    foreach ($f in @($Helper, $Updater, $Installer, $PSCommandPath)) {
        $errs = $null; $tok = $null
        [void][Management.Automation.Language.Parser]::ParseFile($f, [ref]$tok, [ref]$errs)
        if ($errs -and @($errs).Count) { $bad += ('{0}: {1}' -f (Split-Path -Leaf $f), @($errs)[0].Message) }
    }
    Add-Result 'helper, updater, installer parse' ($bad.Count -eq 0) ($bad -join '; ')

    # ------------------------------------------------------------ 2. the helper's check with fakes
    $names = @('Format-Utc', 'ConvertFrom-Utc', 'Write-HelperLog', 'Read-HelperUpdateHint', 'Read-HelperTriggerMarker',
        'Write-HelperTriggerMarker', 'Invoke-HelperUpdateCheck', 'Get-InstalledAgentVersion', 'Test-HelperReplaced')
    $h = Get-FileFunctions $Helper $names
    Add-Result 'helper has the update check functions' ($h.Count -eq $names.Count) "$($h.Count) of $($names.Count)"
    . ([scriptblock]::Create($h.Text))
    $Invariant = [Globalization.CultureInfo]::InvariantCulture

    $pf = Join-Path $Root 'Program Files\Orbit'
    $pd = Join-Path $Root 'ProgramData\Orbit'
    New-Item -ItemType Directory -Path (Join-Path $pf 'helper'), $pd -Force | Out-Null
    $selfPath = Join-Path $pf 'helper\OrbitSessionHelper.ps1'
    [IO.File]::WriteAllText($selfPath, '# fake helper')
    [IO.File]::WriteAllText((Join-Path $pf 'version.txt'), '0.3.1')
    $selfVersion = Get-InstalledAgentVersion
    $selfStamp = [IO.File]::GetLastWriteTimeUtc($selfPath)
    $marker = Join-Path $pd 'helper-trigger.txt'
    $log = Join-Path $Root 'LocalAppData\Orbit\session-helper.log'
    $script:HelperUpdate = @{ ProgramDir = $pf; MarkerPath = $marker; LogPath = $log; TaskName = '\Orbit\Orbit Agent Update'
        AskGapMin = 14; TriggerGapMin = 30; NextCheckUtc = [datetime]::UtcNow; LastTriggerUtc = $null }

    # Fakes: the server's answer and schtasks /run.
    $script:Offer = $null; $script:ProbeCalls = New-Object System.Collections.Generic.List[string]; $script:Starts = 0; $script:StartOk = $true
    function Invoke-HelperUpdateProbe { param($Hint, [string]$Version) $script:ProbeCalls.Add("$($Hint.Dashboard)|$($Hint.DeviceKey)|$Version"); return $script:Offer }
    function Start-HelperUpdaterTask { $script:Starts++; return $script:StartOk }
    function Offer([bool]$Update, [string]$V, [string]$Kind = 'upgrade') { return [pscustomobject]@{ update = $Update; version = $V; kind = $Kind; reason = $(if ($Update) { $null } else { 'up_to_date' }) } }

    $t0 = [datetime]::SpecifyKind([datetime]'2026-10-12 09:00:00', 'Utc')
    Add-Result 'no helper-update.json yet (older updater): nothing asked' ((Invoke-HelperUpdateCheck -NowUtc $t0) -eq 'no_hint' -and $script:ProbeCalls.Count -eq 0)

    [IO.File]::WriteAllText((Join-Path $pf 'helper-update.json'), '{"dashboard":"https://orbit:8443","device_key":"SN-123/ABC"}')
    [IO.File]::WriteAllText($marker, '')
    $script:Offer = Offer $false '0.3.1'
    $r1 = Invoke-HelperUpdateCheck -NowUtc $t0
    $mtext = [IO.File]::ReadAllText($marker)
    Add-Result 'no update offered: asks once, nothing started, the ask is noted in the shared marker' (
        $r1 -eq 'no_update' -and $script:Starts -eq 0 -and $script:ProbeCalls[0] -eq 'https://orbit:8443|SN-123/ABC|0.3.1' -and $mtext -match 'asked=2026-10-12T09:00:00Z') "$r1 / $mtext"
    $r2 = Invoke-HelperUpdateCheck -NowUtc $t0.AddMinutes(5)
    Add-Result 'another session within 14 minutes: no second question (one per PC)' ($r2 -eq 'recently_asked' -and $script:ProbeCalls.Count -eq 1) $r2

    $script:Offer = Offer $true '0.3.1'
    Add-Result 'the server "offers" the installed version: no start' ((Invoke-HelperUpdateCheck -NowUtc $t0.AddMinutes(15)) -eq 'no_update' -and $script:Starts -eq 0)
    $script:Offer = Offer $true '0.3.2; calc.exe'
    Add-Result 'an offered version that is not 1.2.3: no start' ((Invoke-HelperUpdateCheck -NowUtc $t0.AddMinutes(30)) -eq 'no_update' -and $script:Starts -eq 0)

    $script:Offer = Offer $true '0.3.2'
    $tTrig = $t0.AddMinutes(45)
    $r3 = Invoke-HelperUpdateCheck -NowUtc $tTrig
    $logText = if (Test-Path -LiteralPath $log) { [IO.File]::ReadAllText($log) } else { '' }
    Add-Result 'newer version offered: the updater task is started once' ($r3 -eq 'triggered' -and $script:Starts -eq 1) $r3
    Add-Result 'one log line per start' ((@($logText -split "`n" | Where-Object { $_.Trim() }).Count -eq 1) -and $logText -match 'Orbit offers agent 0\.3\.2 \(upgrade\), this PC runs 0\.3\.1: started the task') $logText.Trim()
    Add-Result 'the start is noted in the shared marker' ([IO.File]::ReadAllText($marker) -match 'triggered=2026-10-12T09:45:00Z')

    $r4 = Invoke-HelperUpdateCheck -NowUtc $tTrig.AddMinutes(16)
    Add-Result 'still offered 16 minutes later: no second start within 30 minutes (rate limit)' ($r4 -eq 'rate_limited' -and $script:Starts -eq 1) $r4
    $script:HelperUpdate.LastTriggerUtc = $null   # another session's helper: only the shared marker knows
    [IO.File]::WriteAllText($marker, 'asked= triggered=2026-10-12T09:45:00Z')   # its last question long ago
    $r5 = Invoke-HelperUpdateCheck -NowUtc $tTrig.AddMinutes(29)
    Add-Result 'another session of the same PC is limited by the shared marker' ($r5 -eq 'rate_limited' -and $script:Starts -eq 1) $r5
    $r6 = Invoke-HelperUpdateCheck -NowUtc $tTrig.AddMinutes(45)
    Add-Result 'after 30 minutes: started again' ($r6 -eq 'triggered' -and $script:Starts -eq 2) $r6

    # A user edits the marker into the future: it counts as no time at all (cannot block the check for long).
    [IO.File]::WriteAllText($marker, 'asked=2099-01-01T00:00:00Z triggered=2099-01-01T00:00:00Z')
    $script:HelperUpdate.LastTriggerUtc = $null
    $m = Read-HelperTriggerMarker
    Add-Result 'marker times in the future are ignored' ($null -eq $m.Asked -and $null -eq $m.Triggered)
    # Garbage in the marker never breaks the check.
    [IO.File]::WriteAllText($marker, ('x' * 600) + 'asked=garbage')
    $m = Read-HelperTriggerMarker
    Add-Result 'garbage in the marker reads as "never"' ($null -eq $m.Asked -and $null -eq $m.Triggered)

    # No marker (updater older than 0.3.1): the in-memory limit of this helper still holds.
    Remove-Item -LiteralPath $marker -Force
    $script:HelperUpdate.LastTriggerUtc = $null
    $s0 = $script:Starts
    $tNo = $tTrig.AddHours(3)
    $a = Invoke-HelperUpdateCheck -NowUtc $tNo
    $b = Invoke-HelperUpdateCheck -NowUtc $tNo.AddMinutes(15)
    Add-Result 'without the marker: one start, then the in-memory 30-minute limit' ($a -eq 'triggered' -and $b -eq 'rate_limited' -and $script:Starts -eq $s0 + 1 -and -not (Test-Path -LiteralPath $marker)) "$a / $b"

    [IO.File]::WriteAllText($marker, '')
    $script:HelperUpdate.LastTriggerUtc = $null
    $script:Offer = $null
    Add-Result 'no answer (server down, TLS refused): nothing started' ((Invoke-HelperUpdateCheck -NowUtc $tNo.AddHours(1)) -eq 'no_answer')
    $script:Offer = Offer $true '0.3.0' 'rollback'
    $s0 = $script:Starts
    Add-Result 'a rollback offer also starts the updater (it checks the signed rollback itself)' ((Invoke-HelperUpdateCheck -NowUtc $tNo.AddHours(2)) -eq 'triggered' -and $script:Starts -eq $s0 + 1)
    $script:StartOk = $false; $script:HelperUpdate.LastTriggerUtc = $null
    [IO.File]::WriteAllText($marker, '')
    $rf = Invoke-HelperUpdateCheck -NowUtc $tNo.AddHours(4)
    $last = @([IO.File]::ReadAllLines($log))[-1]
    Add-Result 'schtasks failing: reported in the log, the task''s own schedule stays' ($rf -eq 'trigger_failed' -and $last -match 'could not start the task') $last

    # Bad hint files are never used.
    foreach ($bad in @('{"dashboard":"http://orbit:8443","device_key":"k"}', '{"dashboard":"https://orbit:8443/x?y","device_key":"k"}', '{"dashboard":"https://orbit:8443","device_key":""}', 'not json')) {
        [IO.File]::WriteAllText((Join-Path $pf 'helper-update.json'), $bad)
        if ($null -ne (Read-HelperUpdateHint)) { Add-Result "bad hint refused: $bad" $false; break }
    }
    Add-Result 'a hint with http://, a path or no key is refused' ($null -eq (Read-HelperUpdateHint))

    # (a) the stale-helper check: the installed version changes while this helper runs.
    $same = Test-HelperReplaced
    [IO.File]::WriteAllText((Join-Path $pf 'version.txt'), '0.3.2')
    [IO.File]::SetLastWriteTimeUtc($selfPath, $selfStamp)
    Add-Result 'stale helper: a new installed version is noticed (it then starts the installed helper and ends)' (-not $same -and (Test-HelperReplaced))

    $helperText = [IO.File]::ReadAllText($Helper)
    Add-Result 'main loop runs the check (after -Once, so a -Once run never asks)' ($helperText -match '(?s)if \(\$Once\) \{ break \}\s*\r?\n\s*Invoke-HelperUpdateTick')
    Add-Result 'the helper asks /api/agent/latest with platform=windows and starts the task with schtasks /run' (
        $helperText -match '/api/agent/latest\?device_key=\{1\}&version=\{2\}&platform=windows' -and $helperText -match "'/run', '/tn'")

    # ------------------------------------------------------------ 3. C# part compiles
    $assign = @($h.Ast.FindAll({ param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq '$probeSrc' }, $true))
    $ok = $false; $why = ''
    if ($assign.Count -eq 1) {
        $src = $assign[0].Right.Extent.Text
        $src = $src.Substring($src.IndexOf("`n") + 1); $src = $src.Substring(0, $src.LastIndexOf("`n"))
        try {
            if (-not ('OrbitAgent.HelperProbe' -as [type])) { Add-Type -TypeDefinition $src -Language CSharp }
            $ok = [bool]('OrbitAgent.HelperProbe' -as [type]) -and [bool]([OrbitAgent.HelperProbe].GetMethod('Get'))
        } catch { $why = $_.Exception.Message }
    } else { $why = 'no $probeSrc' }
    Add-Result 'the helper''s pinned-TLS probe compiles' $ok $why

    # ------------------------------------------------------------ 4. the updater writes the helper files
    $u = Get-FileFunctions $Updater @('Update-OrbitHelperFiles')
    . ([scriptblock]::Create($u.Text))
    function Write-UpdLog { param([string]$Message, [string]$Level = 'INFO') $script:UpdLog += "$Level $Message" }
    $script:UpdLog = @()
    $ProgramDir = Join-Path $Root 'upd\pf'; $DataDir = Join-Path $Root 'upd\pd'
    New-Item -ItemType Directory -Path $ProgramDir, $DataDir -Force | Out-Null
    Update-OrbitHelperFiles -Dashboard 'https://orbit:8443' -DeviceKey 'KEY-1'
    $hintText = [IO.File]::ReadAllText((Join-Path $ProgramDir 'helper-update.json'))
    $mk = Join-Path $DataDir 'helper-trigger.txt'
    $rules = @((Get-Acl -LiteralPath $mk).Access | Where-Object { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -eq 'S-1-5-32-545' -and -not $_.IsInherited })
    $rights = if ($rules.Count) { $rules[0].FileSystemRights } else { 0 }
    $noDelete = -not ($rights -band [Security.AccessControl.FileSystemRights]::Delete) -and -not ($rights -band [Security.AccessControl.FileSystemRights]::ChangePermissions) -and -not ($rights -band [Security.AccessControl.FileSystemRights]::TakeOwnership)
    Add-Result 'updater: helper-update.json = dashboard + key' ($hintText -eq '{"dashboard":"https://orbit:8443","device_key":"KEY-1"}') $hintText
    Add-Result 'updater: helper-trigger.txt with Users read + write, no delete / rights change' (
        $rules.Count -eq 1 -and ($rights -band [Security.AccessControl.FileSystemRights]::WriteData) -and ($rights -band [Security.AccessControl.FileSystemRights]::ReadData) -and $noDelete) "$rights"
    [IO.File]::WriteAllText($mk, 'asked=2026-10-12T09:00:00Z triggered=')
    Update-OrbitHelperFiles -Dashboard 'https://orbit:8443' -DeviceKey 'KEY-2'
    Add-Result 'updater: the marker is kept as it is; the hint follows a new key' ([IO.File]::ReadAllText($mk) -match 'asked=2026' -and [IO.File]::ReadAllText((Join-Path $ProgramDir 'helper-update.json')) -match 'KEY-2')
    [IO.File]::WriteAllText($mk, ('x' * 5000))
    Update-OrbitHelperFiles -Dashboard 'https://orbit:8443' -DeviceKey 'KEY-2'
    Add-Result 'updater: a marker grown over 4 KB is replaced by an empty one' ((Get-Item -LiteralPath $mk).Length -eq 0)
    $updText = [IO.File]::ReadAllText($Updater)
    Add-Result 'updater: writes them on every normal run (not -IdentityCheck)' ($updText -match 'if \(-not \$IdentityCheck\) \{ Update-OrbitHelperFiles -Dashboard \$script:BaseUrl -DeviceKey \$script:DeviceKey \}')

    # ------------------------------------------------------------ 5. installer: Users may run the update task
    $i = Get-FileFunctions $Installer @('Add-OrbitTaskRunAce', 'Grant-OrbitUpdateTaskRun')
    . ([scriptblock]::Create($i.Text))
    $base = 'O:BAG:SYD:(A;;FA;;;BA)(A;;FA;;;SY)'
    $one = Add-OrbitTaskRunAce -Sddl $base
    $two = Add-OrbitTaskRunAce -Sddl $one
    Add-Result 'task SDDL: one (A;;GRGX;;;BU) entry added, SYSTEM / Administrators full kept' ($one -eq ($base + '(A;;GRGX;;;BU)')) $one
    Add-Result 'task SDDL: idempotent (re-run and -Upgrade add nothing)' ($two -eq $one)
    Add-Result 'task SDDL: with a SACL the entry goes into the DACL' ((Add-OrbitTaskRunAce -Sddl 'O:BAD:(A;;FA;;;SY)S:(AU;FA;FA;;;WD)') -eq 'O:BAD:(A;;FA;;;SY)(A;;GRGX;;;BU)S:(AU;FA;FA;;;WD)')
    $threw = $false; try { [void](Add-OrbitTaskRunAce -Sddl 'O:BAG:SY') } catch { $threw = $true }
    Add-Result 'task SDDL: no DACL is refused, not invented' $threw
    Add-Result 'task SDDL: no write / delete / full rights for Users' ($one -notmatch '\(A;;[^;]*(FA|GA|GW|WD|SD|WO)[^;]*;;;BU\)')
    $instText = [IO.File]::ReadAllText($Installer)
    Add-Result 'installer grants it on a normal install and on -Upgrade (task kept)' (
        $instText -match '(?s)Scheduled task kept: \$TaskPath\$UpdateTaskName"\s*\r?\n\s*Grant-OrbitUpdateTaskRun' -and
        $instText -match '(?s)Scheduled task registered: \$TaskPath\$UpdateTaskName"\s*\r?\n\s*Grant-OrbitUpdateTaskRun')
} catch {
    Add-Result 'test run' $false ("{0} (line {1})" -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber)
} finally {
    if (-not $Keep) { Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue }
}

$fail = @($script:Results | Where-Object { $_.Result -eq 'FAIL' }).Count
Write-Host ('{0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail)
exit $(if ($fail) { 1 } else { 0 })
