#Requires -Version 5.1
<#
.SYNOPSIS
    T11 tests: Windows Security's allowed list for Orbit's own folders (collectors\OrbitDefender.ps1), the orbit.antivirus
    collector (collectors\antivirus.ps1) and the session helper without VBScript. No admin rights, no change to the PC.

.DESCRIPTION
    1. OrbitDefender.ps1 with FAKE Defender cmdlets (Get-MpComputerStatus, Get-MpPreference, Add-MpPreference,
       Remove-MpPreference as functions in this script, so the real ones are never called): add + verify, "appears to
       succeed" (Tamper Protection / policy), errors, Defender not running, a hidden list, a parent-folder exclusion,
       folders users can write refused, remove exactly what Orbit added, the -Skip / -Upgrade choice, defender.json.
    2. The collector's functions with fake Defender events (1116 / 1117 / 5007), and one real run of the collector.
    3. The installer's call sites and the session helper's launcher (no .vbs left anywhere).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File agent\tests\Test-Antivirus.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Repo = Split-Path -Parent $Agent
$Collector = Join-Path $Agent 'collectors\antivirus.ps1'
$Installer = Join-Path $Agent 'installer\Install-Orbit.ps1'
$Root = Join-Path $env:TEMP ('orbit-av-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

try {
    # ------------------------------------------------------------ 0. parse
    $bad = @()
    foreach ($f in @((Join-Path $Agent 'collectors\OrbitDefender.ps1'), $Collector, $Installer, (Join-Path $Agent 'updater\SessionRelaunch.ps1'), (Join-Path $Agent 'helper\OrbitSessionHelper.ps1'), $PSCommandPath)) {
        $tok = $null; $errs = $null
        [void][Management.Automation.Language.Parser]::ParseFile($f, [ref]$tok, [ref]$errs)
        if ($errs -and @($errs).Count) { $bad += ('{0}: {1}' -f (Split-Path -Leaf $f), @($errs)[0].Message) }
    }
    Add-Result 'changed scripts parse' ($bad.Count -eq 0) ($bad -join '; ')

    # The collector's functions (it dot-sources OrbitCommon.ps1 and OrbitDefender.ps1); nothing runs.
    $env:ORBIT_DATA_DIR = Join-Path $Root 'data'
    New-Item -ItemType Directory -Path $env:ORBIT_DATA_DIR | Out-Null
    . $Collector -FunctionsOnly
    $ErrorActionPreference = 'Stop'

    # ------------------------------------------------------------ 1. fake Defender (functions win over the cmdlets)
    $script:Mp = @{}
    function Reset-Mp {
        $script:Mp = @{
            Present = $true; Mode = 'Normal'; TP = $false; Hidden = $false; Excl = (New-Object System.Collections.Generic.List[string])
            AddThrows = $null; AddIgnored = $false; PrefThrows = $false; MpCmd = $null; Policy = $null; Others = @()
            AddCalls = (New-Object System.Collections.Generic.List[string]); RemoveCalls = (New-Object System.Collections.Generic.List[string])
        }
    }
    function Get-MpComputerStatus {
        [CmdletBinding()] param()
        if (-not $script:Mp.Present) { throw 'Invalid class' }
        [pscustomobject]@{ AMRunningMode = $script:Mp.Mode; RealTimeProtectionEnabled = $true; IsTamperProtected = $script:Mp.TP }
    }
    function Get-MpPreference {
        [CmdletBinding()] param()
        if ($script:Mp.PrefThrows) { throw 'WMI error' }
        if ($script:Mp.Hidden) { return [pscustomobject]@{ ExclusionPath = @('N/A: Must be an administrator to view exclusions') } }
        [pscustomobject]@{ ExclusionPath = $(if ($script:Mp.Excl.Count) { $script:Mp.Excl.ToArray() } else { $null }) }
    }
    function Add-MpPreference {
        [CmdletBinding()] param([string[]]$ExclusionPath)
        $script:Mp.AddCalls.Add(($ExclusionPath -join ';'))
        if ($script:Mp.AddThrows) { throw $script:Mp.AddThrows }
        if (-not $script:Mp.AddIgnored) { foreach ($p in $ExclusionPath) { $script:Mp.Excl.Add($p) } }
    }
    function Remove-MpPreference {
        [CmdletBinding()] param([string[]]$ExclusionPath)
        $script:Mp.RemoveCalls.Add(($ExclusionPath -join ';'))
        foreach ($p in $ExclusionPath) { [void]$script:Mp.Excl.Remove($p) }
    }
    function Invoke-OrbitAvMpCmdCheck { param([string]$Path) return $script:Mp.MpCmd }
    function Get-OrbitAvPolicyBlock { return $script:Mp.Policy }
    function Get-OrbitAvOtherProducts { return @($script:Mp.Others) }
    $script:Logged = New-Object System.Collections.Generic.List[string]
    function Write-Log { param([string]$Message, [string]$Level = 'INFO') $script:Logged.Add("[$Level] $Message") }

    # ------------------------------------------------------------ 2. folders
    Add-Result 'paths: full path, no trailing backslash, a drive root kept' ((ConvertTo-OrbitAvPath 'C:\Program Files\Orbit\') -eq 'C:\Program Files\Orbit' -and
        (ConvertTo-OrbitAvPath 'C:\') -eq 'C:\' -and $null -eq (ConvertTo-OrbitAvPath '  '))
    $pf = Join-Path $env:ProgramFiles ('Orbit-T11Test-' + [guid]::NewGuid().ToString('N').Substring(0, 6))   # never created
    $userDir = Join-Path $Root 'user-writable'
    New-Item -ItemType Directory -Path $userDir | Out-Null
    $pdNew = Join-Path $env:ProgramData ('Orbit-T11Test-' + [guid]::NewGuid().ToString('N').Substring(0, 6))   # never created
    Add-Result 'admin-only check: a new folder under Program Files yes; %TEMP%, a new folder in ProgramData (users may create there), a drive root no' (
        (Test-OrbitAvAdminOnly $pf) -and -not (Test-OrbitAvAdminOnly $userDir) -and -not (Test-OrbitAvAdminOnly $pdNew) -and -not (Test-OrbitAvAdminOnly 'C:\')) ''
    $want = @(Get-OrbitAvAllowPaths -ProgramDir $pf -DataDir 'C:\ProgramData\Orbit' -MeshDir 'C:\Program Files\Mesh Agent')
    Add-Result 'allowed folders: program folder, data cache + update (never the data folder itself: idle\ and clip\ are user-writable), MeshCentral agent' (
        ($want -join '|') -eq (@($pf, 'C:\ProgramData\Orbit\cache', 'C:\ProgramData\Orbit\update', 'C:\Program Files\Mesh Agent') -join '|')) ($want -join '|')
    $mesh = Get-OrbitAvMeshDir -Service ('NoSuchService' + [guid]::NewGuid().ToString('N'))
    Add-Result 'MeshCentral folder: from its service, else C:\Program Files\Mesh Agent' ($mesh -eq (Join-Path $env:ProgramFiles 'Mesh Agent')) $mesh

    # Admin-only folders for the add / check tests (none of them exists; their parent is Program Files).
    $p1 = Join-Path $pf 'one'; $p2 = Join-Path $pf 'two'

    # ------------------------------------------------------------ 3. add + check
    Reset-Mp
    $st = Set-OrbitDefenderExclusion -Paths @($p1, $p2) -Previous $null
    Add-Result 'add: both folders in one Add-MpPreference call, checked, status yes, Orbit remembers it added them' (
        $st.status -eq 'yes' -and $script:Mp.AddCalls.Count -eq 1 -and $script:Mp.AddCalls[0] -eq "$p1;$p2" -and @($st.missing).Count -eq 0 -and
        (@($st.added_by_orbit) -join '|') -eq "$p1|$p2" -and $st.choice -eq 'on') "$($st.status) adds=$($script:Mp.AddCalls -join ',')"
    $prev = [pscustomobject]$st
    $st2 = Set-OrbitDefenderExclusion -Paths @($p1, $p2) -Previous $prev
    Add-Result 'run again (upgrade): nothing added twice, still yes, still remembered' ($st2.status -eq 'yes' -and $script:Mp.AddCalls.Count -eq 1 -and @($st2.added_by_orbit).Count -eq 2)

    Reset-Mp; $script:Mp.Excl.Add($p1)   # an admin had already allowed it
    $st = Set-OrbitDefenderExclusion -Paths @($p1, $p2) -Previous $null
    Add-Result 'a folder already allowed by someone else: not added, and never counted as Orbit''s (so never removed)' (
        $st.status -eq 'yes' -and $script:Mp.AddCalls[0] -eq $p2 -and (@($st.added_by_orbit) -join '|') -eq $p2)

    Reset-Mp; $script:Mp.Excl.Add($env:ProgramFiles)
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'a folder above already allowed covers it (nothing added)' ($st.status -eq 'yes' -and $script:Mp.AddCalls.Count -eq 0)

    Reset-Mp; $script:Mp.AddIgnored = $true; $script:Mp.TP = $true
    $st = Set-OrbitDefenderExclusion -Paths @($p1, $p2) -Previous $null
    Add-Result '"appears to succeed" but is not there, Tamper Protection on: blocked (tamper_protection), nothing counted as added' (
        $st.status -eq 'blocked' -and $st.reason -eq 'tamper_protection' -and @($st.missing).Count -eq 2 -and @($st.added_by_orbit).Count -eq 0) "$($st.status)/$($st.reason)"
    Reset-Mp; $script:Mp.AddIgnored = $true; $script:Mp.Policy = 'policy'
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'not there with the "ignore local exclusions" policy: blocked (policy)' ($st.status -eq 'blocked' -and $st.reason -eq 'policy') "$($st.status)/$($st.reason)"
    Reset-Mp; $script:Mp.AddThrows = 'Operation failed with the following error: 0x80070005 Access is denied'
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'Add-MpPreference refused (access denied): blocked (not_admin), no error out of the function' ($st.status -eq 'blocked' -and $st.reason -eq 'not_admin' -and $st.detail -match '0x80070005') "$($st.status)/$($st.reason)"
    Reset-Mp; $script:Mp.AddThrows = 'Operation failed with the following error: 0x800106ba'
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'Defender service not running (0x800106ba): no_defender' ($st.status -eq 'no_defender') $st.status
    Reset-Mp; $script:Mp.Present = $false
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'Defender not there: no_defender, nothing tried' ($st.status -eq 'no_defender' -and $script:Mp.AddCalls.Count -eq 0)
    Reset-Mp; $script:Mp.Mode = 'Not running'
    Add-Result 'Defender "Not running" mode counts as not there' (-not (Get-OrbitAvDefenderInfo).present)
    Reset-Mp; $script:Mp.Hidden = $true; $script:Mp.MpCmd = $true
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'list hidden from admins: Defender asked per folder (MpCmdRun -CheckExclusion): yes' ($st.status -eq 'yes' -and $script:Mp.AddCalls.Count -eq 0) $st.status
    Reset-Mp; $script:Mp.Hidden = $true; $script:Mp.MpCmd = $null
    $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null
    Add-Result 'list hidden and Defender can''t tell: added, status unknown (hidden)' ($st.status -eq 'unknown' -and $st.reason -eq 'hidden' -and $script:Mp.AddCalls.Count -eq 1) "$($st.status)/$($st.reason)"
    Reset-Mp
    $st = Set-OrbitDefenderExclusion -Paths @($userDir, $p1) -Previous $null
    Add-Result 'a folder normal users can write is never added (refused), the others are' ((@($st.refused) -join '|') -eq $userDir -and $script:Mp.AddCalls[0] -eq $p1 -and $st.status -eq 'yes')
    Reset-Mp
    $st = Set-OrbitDefenderExclusion -Paths @($userDir) -Previous $null
    Add-Result 'only user-writable folders: nothing added, status no (users_can_write)' ($st.status -eq 'no' -and $st.reason -eq 'users_can_write' -and $script:Mp.AddCalls.Count -eq 0)
    Reset-Mp; $script:Mp.PrefThrows = $true
    $threw = $false
    try { $st = Set-OrbitDefenderExclusion -Paths @($p1) -Previous $null } catch { $threw = $true }
    Add-Result 'Get-MpPreference failing never throws' (-not $threw)
    $allNames = @(Get-Content -LiteralPath (Join-Path $Agent 'collectors\OrbitDefender.ps1') | Where-Object { $_ -match '(Add|Set|Remove)-MpPreference\s+-(\w+)' } | ForEach-Object { [regex]::Match($_, '(Add|Set|Remove)-MpPreference\s+-(\w+)').Groups[2].Value } | Select-Object -Unique)
    Add-Result 'only -ExclusionPath is ever changed (no process, extension or other Defender setting)' (($allNames -join ',') -eq 'ExclusionPath') ($allNames -join ',')

    # ------------------------------------------------------------ 4. remove
    Reset-Mp; $script:Mp.Excl.Add($p1); $script:Mp.Excl.Add('C:\Admins\Own')
    $left = @(Remove-OrbitDefenderExclusion -State ([pscustomobject]@{ added_by_orbit = @($p1) }))
    Add-Result 'remove: exactly what Orbit added, checked; an admin''s own exclusion stays' ($left.Count -eq 0 -and $script:Mp.RemoveCalls[0] -eq $p1 -and $script:Mp.Excl.Contains('C:\Admins\Own'))
    Reset-Mp
    $left = @(Remove-OrbitDefenderExclusion -State $null)
    Add-Result 'remove without a record: nothing touched' ($left.Count -eq 0 -and $script:Mp.RemoveCalls.Count -eq 0)
    Reset-Mp; $script:Mp.Excl.Add('C:\Admins\Own'); $script:Mp.Excl.Add($p1)
    $left = @(Remove-OrbitDefenderExclusion -State ([pscustomobject]@{ added_by_orbit = @('C:\Admins\Own', 'D:\', $p1) }))
    Add-Result 'remove: a record naming other folders (not under Program Files or Orbit''s data folder) is not believed for them' (
        $script:Mp.RemoveCalls.Count -eq 1 -and $script:Mp.RemoveCalls[0] -eq $p1 -and $script:Mp.Excl.Contains('C:\Admins\Own')) ($script:Mp.RemoveCalls -join ',')

    # ------------------------------------------------------------ 5. the installer's one call
    $dd = Join-Path $Root 'data-step'
    New-Item -ItemType Directory -Path $dd | Out-Null
    Reset-Mp; $script:Mp.Others = @([pscustomobject]@{ name = 'Quick Heal Total Security'; enabled = $true; up_to_date = $true }); $script:Logged.Clear()
    Invoke-OrbitDefenderStep -Mode Install -ProgramDir $pf -DataDir $dd -MeshService 'NoSuchService-T11'
    $js = Read-OrbitAvState -DataDir $dd
    Add-Result 'install: defender.json written (choice on, status, folders, the other antivirus); data cache/update in a user folder refused' (
        $null -ne $js -and $js.choice -eq 'on' -and $js.status -eq 'yes' -and @($js.paths).Count -eq 4 -and @($js.refused).Count -eq 2 -and
        @($js.other_av)[0].name -eq 'Quick Heal Total Security' -and @($js.added_by_orbit).Count -eq 2) "$($js.status) refused=$(@($js.refused).Count)"
    Add-Result 'install: plain log lines ("Windows Security: ... (checked)", the other antivirus, never ERROR)' (
        @($script:Logged | Where-Object { $_ -match '^\[INFO\] Windows Security: Orbit''s folders are on the allowed list \(checked\)' }).Count -eq 1 -and
        @($script:Logged | Where-Object { $_ -match 'Quick Heal Total Security\. Allow PC Helper there too' }).Count -eq 1 -and
        @($script:Logged | Where-Object { $_ -like '`[ERROR`]*' }).Count -eq 0) ($script:Logged -join ' / ')
    $script:Logged.Clear()
    Invoke-OrbitDefenderStep -Mode Install -Skip -ProgramDir $pf -DataDir $dd -MeshService 'NoSuchService-T11'
    $js = Read-OrbitAvState -DataDir $dd
    Add-Result '-NoDefenderExclusion: Orbit''s earlier exclusions removed, choice off' ($js.choice -eq 'off' -and $js.status -eq 'off' -and $script:Mp.Excl.Count -eq 0 -and $script:Mp.RemoveCalls.Count -eq 1)
    $adds = $script:Mp.AddCalls.Count
    Invoke-OrbitDefenderStep -Mode Install -Upgrade -ProgramDir $pf -DataDir $dd -MeshService 'NoSuchService-T11'
    Add-Result '-Upgrade keeps the choice off (nothing added)' ((Read-OrbitAvState -DataDir $dd).choice -eq 'off' -and $script:Mp.AddCalls.Count -eq $adds)
    Invoke-OrbitDefenderStep -Mode Install -ProgramDir $pf -DataDir $dd -MeshService 'NoSuchService-T11'
    Add-Result 'a normal install without the switch turns it on again' ((Read-OrbitAvState -DataDir $dd).status -eq 'yes' -and $script:Mp.Excl.Count -eq 2)
    $script:Mp.Excl.Add('C:\Admins\Own'); $script:Logged.Clear()
    # A data folder that is not Orbit's own (the installer's Test-OrbitDataDirOurs says no): its record is not used.
    function Test-OrbitDataDirOurs { return $false }
    $before = $script:Mp.RemoveCalls.Count
    Invoke-OrbitDefenderStep -Mode Uninstall -DataDir $dd
    Add-Result 'uninstall: a data folder a normal user made is not believed (nothing removed, one WARN)' (
        $script:Mp.RemoveCalls.Count -eq $before -and @($script:Logged | Where-Object { $_ -match '^\[WARN\] .*not Orbit''s own' }).Count -eq 1) ($script:Logged -join ' / ')
    Remove-Item Function:\Test-OrbitDataDirOurs
    $script:Logged.Clear()
    Invoke-OrbitDefenderStep -Mode Uninstall -DataDir $dd
    Add-Result 'uninstall: exactly Orbit''s exclusions removed (an admin''s own stays), logged' (
        $script:Mp.Excl.Count -eq 1 -and $script:Mp.Excl[0] -eq 'C:\Admins\Own' -and @($script:Logged | Where-Object { $_ -match 'removed from the allowed list' }).Count -eq 1) ($script:Logged -join ' / ')
    Reset-Mp; $script:Mp.AddIgnored = $true; $script:Mp.TP = $true; $script:Logged.Clear()
    Remove-Item -LiteralPath (Join-Path $dd 'defender.json') -Force
    Invoke-OrbitDefenderStep -Mode Install -ProgramDir $pf -DataDir $dd -MeshService 'NoSuchService-T11'
    Add-Result 'blocked by Tamper Protection: one WARN line that says so and that the install continues' (
        @($script:Logged | Where-Object { $_ -match '^\[WARN\] Windows Security: .*could NOT be added \(Tamper Protection.*The install continues' }).Count -eq 1) ($script:Logged -join ' / ')

    # ------------------------------------------------------------ 6. the collector's parts
    $folders = @('C:\Program Files\Orbit', 'C:\ProgramData\Orbit', 'C:\Program Files\Mesh Agent', 'C:\Program Files\Zabbix Agent 2')
    $orbitYes = @('C:\Program Files\Orbit\tray\Orbit.exe', 'file:_C:\ProgramData\Orbit\cache\Sessions-1a2b.dll', 'C:\Users\amit\Downloads\Orbit-Setup-0.3.2.exe',
        'containerfile:_C:\Users\amit\Downloads\Orbit-Agent-Installer-0.3.2.zip', 'C:\Program Files\Mesh Agent\MeshAgent.exe', 'C:\Program Files\Orbit')
    $orbitNo = @('C:\Program Files\Orbital\x.exe', 'C:\Users\amit\orbit.txt', 'C:\Windows\System32\cmd.exe', '')
    $yes = @($orbitYes | Where-Object { -not (Test-OrbitAvOrbitPath -Text $_ -Folders $folders) })
    $no = @($orbitNo | Where-Object { Test-OrbitAvOrbitPath -Text $_ -Folders $folders })
    Add-Result 'Orbit file: its folders and its program names (a download of Orbit Setup too); not other folders' ($yes.Count -eq 0 -and $no.Count -eq 0) ("missed: $($yes -join ', '); wrong: $($no -join ', ')")
    function New-AvRow($Id, $At, [hashtable]$Data) { [pscustomobject]@{ Id = $Id; At = $At; Data = $Data } }
    $rows = @(
        (New-AvRow 1117 '2026-10-12T05:00:00Z' @{ 'Threat Name' = 'Trojan:Win32/Wacatac.B!ml'; 'Path' = 'file:_C:\Program Files\Orbit\tray\Orbit.exe'; 'Action Name' = 'Quarantine' })
        (New-AvRow 1116 '2026-10-12T04:59:00Z' @{ 'Threat Name' = 'Trojan:Win32/Wacatac.B!ml'; 'Path' = 'file:_C:\Program Files\Orbit\tray\Orbit.exe' })
        (New-AvRow 1116 '2026-10-11T04:00:00Z' @{ 'Threat Name' = 'Virus:DOS/EICAR_Test_File'; 'Path' = 'file:_C:\Users\amit\Downloads\eicar.com' })
        (New-AvRow 1117 '2026-10-10T04:00:00Z' @{ 'Threat Name' = 'HackTool:Win32/RemoteAdmin'; 'Path' = 'process:_pid:4321,ProcessStart:1; file:_C:\Program Files\Mesh Agent\MeshAgent.exe' })
        (New-AvRow 1116 '2026-10-09T04:00:00Z' @{ 'Threat Name' = 'Behavior:Win32/Suspicious'; 'Path' = 'CmdLine:_C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -File "C:\Program Files\Orbit\collectors\usb.ps1"' })
        (New-AvRow 5007 '2026-10-08T04:00:00Z' @{ 'Old Value' = 'HKLM\SOFTWARE\Microsoft\Windows Defender\Exclusions\Paths\C:\Program Files\Orbit = 0x0'; 'New Value' = '' })
    )
    $det = @(Get-OrbitAvDetections -Rows $rows -Folders $folders)
    Add-Result 'detections: Orbit files only, newest first, action from 1117, the file''s path without its "file:_" prefix' (
        $det.Count -eq 4 -and $det[0].action -eq 'Quarantine' -and $det[0].path -eq 'C:\Program Files\Orbit\tray\Orbit.exe' -and $det[1].action -eq 'Detected' -and
        $det[2].path -eq 'C:\Program Files\Mesh Agent\MeshAgent.exe' -and $det[3].path -match 'usb\.ps1' -and $det[0].at -eq '2026-10-12T05:00:00Z') (($det | ForEach-Object { "$($_.event_id):$($_.path)" }) -join ' | ')
    $many = @(1..30 | ForEach-Object { New-AvRow 1116 '2026-10-01T00:00:00Z' @{ 'Threat Name' = ('x' * 300); 'Path' = 'file:_C:\Program Files\Orbit\x.ps1' } })
    $capped = @(Get-OrbitAvDetections -Rows $many -Folders $folders)
    Add-Result 'detections: at most 20, threat names clipped' ($capped.Count -eq 20 -and $capped[0].threat.Length -eq 120)
    $chg = @(Get-OrbitAvExclusionChanges -Rows ($rows + @(
        (New-AvRow 5007 '2026-10-07T04:00:00Z' @{ 'Old Value' = ''; 'New Value' = 'HKLM\SOFTWARE\Microsoft\Windows Defender\Exclusions\Paths\C:\Program Files\Orbit = 0x0' })
        (New-AvRow 5007 '2026-10-06T04:00:00Z' @{ 'Old Value' = ''; 'New Value' = 'HKLM\SOFTWARE\Microsoft\Windows Defender\Exclusions\Paths\D:\Games = 0x0' })
        (New-AvRow 5007 '2026-10-05T04:00:00Z' @{ 'Old Value' = 'HKLM\SOFTWARE\Microsoft\Windows Defender\Real-Time Protection\DisableRealtimeMonitoring = 0x0'; 'New Value' = '...= 0x1' })
    )) -Folders $folders)
    Add-Result 'exclusion changes (5007): Orbit''s folder removed / added; other folders and settings ignored' (
        $chg.Count -eq 2 -and $chg[0].change -eq 'removed' -and $chg[1].change -eq 'added' -and $chg[0].path -eq 'C:\Program Files\Orbit') (($chg | ForEach-Object { "$($_.change) $($_.path)" }) -join ' | ')

    $on = @{ present = $true }
    $L = { param([string[]]$P) [ordered]@{ Readable = $true; Paths = @($P) } }
    $paths = @('C:\Program Files\Orbit', 'C:\ProgramData\Orbit\cache')
    $r1 = Get-OrbitAvExclusionReport -State ([pscustomobject]@{ choice = 'on'; status = 'yes'; checked_at = '2026-10-13T04:00:00Z' }) -Paths $paths -List (& $L $paths) -Defender $on
    $r2 = Get-OrbitAvExclusionReport -State $null -Paths $paths -List (& $L @()) -Defender $on
    $r3 = Get-OrbitAvExclusionReport -State ([pscustomobject]@{ choice = 'on'; status = 'yes' }) -Paths $paths -List (& $L @($paths[1])) -Defender $on
    $r4 = Get-OrbitAvExclusionReport -State ([pscustomobject]@{ choice = 'on'; status = 'blocked'; reason = 'tamper_protection' }) -Paths $paths -List (& $L @()) -Defender $on
    $r5 = Get-OrbitAvExclusionReport -State ([pscustomobject]@{ choice = 'off'; status = 'off' }) -Paths $paths -List (& $L @()) -Defender $on
    $r6 = Get-OrbitAvExclusionReport -State $null -Paths $paths -List (& $L @()) -Defender @{ present = $false }
    $script:Mp.MpCmd = $null
    $r7 = Get-OrbitAvExclusionReport -State $null -Paths $paths -List ([ordered]@{ Readable = $false; Paths = @() }) -Defender $on
    $r8 = Get-OrbitAvExclusionReport -State ([pscustomobject]@{ choice = 'on'; status = 'yes'; refused = @($paths[1]) }) -Paths $paths -List (& $L @($paths[0])) -Defender $on
    $sig = (@($r1, $r2, $r3, $r4, $r5, $r6, $r7, $r8) | ForEach-Object { '{0}/{1}' -f $_.state, $_.reason }) -join ' '
    Add-Result 'exclusion now: yes; no (not tried / removed); blocked (from the install); off; no_defender; unknown (hidden); a refused folder does not count' (
        $sig -eq 'yes/ no/not_tried no/removed blocked/tamper_protection off/skipped no_defender/ unknown/hidden yes/' -and @($r3.missing).Count -eq 1 -and $r1.set_at -eq '2026-10-13T04:00:00Z') $sig

    # ------------------------------------------------------------ 7. one real run of the collector (this user, no admin)
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $Collector 2>$null } finally { $ErrorActionPreference = $old }
    $ms = $sw.ElapsedMilliseconds
    $j = $null; try { $j = (@($out) -join '') | ConvertFrom-Json } catch { }
    $okShape = $null -ne $j -and $j.PSObject.Properties['exclusion'] -and $j.PSObject.Properties['detections'] -and $j.PSObject.Properties['other_av'] -and
        $j.PSObject.Properties['exclusion_changes'] -and $j.PSObject.Properties['defender'] -and @('yes', 'no', 'blocked', 'off', 'no_defender', 'unknown') -contains [string]$j.exclusion.state -and
        @('ok', 'missing', 'denied', 'error') -contains [string]$j.events -and $j.collected_at -match '^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$'
    Add-Result 'collector: one JSON object with every part, under 15 s (as a normal user: the list is hidden, state unknown)' ($okShape -and $LASTEXITCODE -eq 0 -and $ms -lt 15000) ("$ms ms: " + (@($out) -join '').Substring(0, [math]::Min(200, (@($out) -join '').Length)))
    $cText = [IO.File]::ReadAllText($Collector)
    Add-Result 'collector reads names, paths and times only: no file contents, never changes Defender' ($cText -notmatch '(?i)Get-Content|ReadAllBytes|Add-MpPreference|Set-MpPreference|Remove-MpPreference')

    # ------------------------------------------------------------ 8. the installer and Zabbix
    $iText = [IO.File]::ReadAllText($Installer)
    Add-Result 'installer: -NoDefenderExclusion, the functions dot-sourced, one install call before the files are copied, one uninstall call before the data folder goes' (
        $iText -match '\[switch\]\$NoDefenderExclusion' -and $iText -match "collectors\\OrbitDefender\.ps1'" -and
        ([regex]::Matches($iText, 'Invoke-OrbitDefenderStep -Mode Install')).Count -eq 1 -and ([regex]::Matches($iText, 'Invoke-OrbitDefenderStep -Mode Uninstall')).Count -eq 1 -and
        $iText.IndexOf('Invoke-OrbitDefenderStep -Mode Install') -lt $iText.IndexOf("`n    Copy-OrbitFiles") -and
        $iText.IndexOf('Invoke-OrbitDefenderStep -Mode Uninstall') -lt $iText.IndexOf('Removed $ProgramDir'))
    $conf = [IO.File]::ReadAllText((Join-Path $Agent 'zabbix\zabbix_agent2.d\orbit.conf'))
    $tpl = [IO.File]::ReadAllText((Join-Path $Repo 'infra\zabbix\orbit-windows-template.yaml'))
    Add-Result 'Zabbix: orbit.antivirus served (full PowerShell path) and in the Windows template (10 min, 30 s timeout)' (
        $conf -match '(?m)^UserParameter=orbit\.antivirus,C:\\Windows\\System32\\WindowsPowerShell\\v1\.0\\powershell\.exe .*\\collectors\\antivirus\.ps1"\s*$' -and
        $tpl -match 'key: orbit\.antivirus\s+delay: 10m\s+timeout: 30s')

    # ------------------------------------------------------------ 9. no VBScript
    $vbs = @(Get-ChildItem -LiteralPath $Agent -Recurse -Filter '*.vbs' -File)
    Add-Result 'no .vbs file in the agent' ($vbs.Count -eq 0) (($vbs | ForEach-Object { $_.FullName }) -join ', ')
    $reg = [regex]::Match($iText, '(?s)function Register-OrbitTasks \{.*?\n\}').Value
    Add-Result 'logon task: "Orbit.exe /start-helper" (or hidden PowerShell), never wscript' (
        $reg -match "-Execute \`$trayExe -Argument '/start-helper'" -and $reg -match 'WindowStyle Hidden -File' -and $reg -notmatch '(?i)wscript|\.vbs')
    $hText = [IO.File]::ReadAllText((Join-Path $Agent 'helper\OrbitSessionHelper.ps1'))
    $start = [regex]::Match($hText, '(?s)function Start-NewHelper \{.*?\n\}').Value
    Add-Result 'session helper restarts itself as a hidden PowerShell (no .vbs)' ($start -match 'WindowStyle.*Hidden' -and $start -notmatch '(?i)wscript|\.vbs')
    $pkg = [IO.File]::ReadAllText((Join-Path $Repo 'infra\tools\New-OrbitAgentPackage.ps1'))
    Add-Result 'update package: no *.vbs pattern' ($pkg -notmatch "'\*\.vbs'")
    $launcher = Join-Path $Agent 'setup\src\Tray\HelperLauncher.cs'
    Add-Result 'tray: Orbit.exe /start-helper (HelperLauncher.cs) wired before the tray''s single-instance check' (
        (Test-Path -LiteralPath $launcher) -and ([IO.File]::ReadAllText((Join-Path $Agent 'setup\src\Tray\TrayApp.cs')) -match '(?s)HelperLauncher\.Asked\(args\).*new Mutex\(true, @"Local\\Orbit\.Tray"'))
} catch {
    Add-Result 'test run finished' $false ($_.Exception.Message + ' line ' + $_.InvocationInfo.ScriptLineNumber)
} finally {
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item Env:\ORBIT_DATA_DIR -ErrorAction SilentlyContinue
}

$failed = @($script:Results | Where-Object { $_.Result -eq 'FAIL' }).Count
Write-Host ''
$total = [int]$script:Results.Count   # (OrbitCommon.ps1 removed the System.Array type data: no @(...).Count arithmetic here)
Write-Host ("Result: {0} passed, {1} failed" -f ($total - [int]$failed), $failed)
if ($failed) { exit 1 }
exit 0
