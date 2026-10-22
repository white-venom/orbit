#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit's scheduled tasks through the Task Scheduler's own COM object (Schedule.Service), agent 0.7.3.

.DESCRIPTION
    Functions only. Windows PowerShell 5.1, no modules. The ScheduledTasks cmdlets (Get-ScheduledTask, ...) go through
    WMI and hang with it (SERVER, 13 Oct); this COM object talks to the Task Scheduler service directly.
    Dot-sourced by installer\Install-Orbit.ps1, updater\updater.ps1, updater\OrbitLive.ps1 and doctor\Orbit-Doctor.ps1.

      - "\Orbit\Orbit Doctor" (Register-OrbitDoctorTask / Repair-OrbitDoctorTask): SYSTEM, 3 minutes after start-up and
        every 5 minutes, at most 10 minutes a run, one run at a time. The installer registers it; the updater and Orbit
        Live put it back when it is gone or disabled.
      - "\Orbit\Orbit Install" (Start-OrbitInstallTask / Wait-OrbitInstallTask): one install or update at a time as
        SYSTEM in its own task with a 60-minute limit, so it is never ended with the updater's 25-minute run. No trigger:
        it only runs when the updater or Orbit Doctor starts it.
      - Backups (Save-OrbitTaskBackups / Restore-OrbitTaskFromBackup): the installer saves every Orbit task's XML and
        security descriptor in C:\ProgramData\Orbit\doctor\tasks (SYSTEM and Administrators only); Orbit Doctor
        re-creates a task that is gone from that copy.
    Tests replace Get-OrbitTaskInfo, Register-OrbitTaskXml, Set-OrbitTaskEnabled, Start-OrbitTaskNow and
    Set-OrbitTaskSddl: no real task is touched.
#>

$script:OrbitTaskFolderPath = '\Orbit'
$script:OrbitDoctorTaskName = 'Orbit Doctor'
$script:OrbitInstallTaskName = 'Orbit Install'
$script:OrbitInstallTaskLimit = 'PT60M'
# Every task the installer can make (the Doctor's backups cover the ones that exist on a PC).
$script:OrbitTaskNames = @('Orbit Session Helper', 'Orbit WU Scan', 'Orbit Agent Update', 'Orbit Tray', 'Orbit Policy',
    'Orbit Policy Sign-in', 'Orbit Live', 'Orbit Door', 'Orbit Doctor')
$script:OrbitTaskPowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

# ---------------------------------------------------------------- COM wrappers (tests replace them)
function Get-OrbitTaskFolderCom {
    # The \Orbit folder of the Task Scheduler; -Create makes it when missing (else a missing folder throws).
    param([switch]$Create)
    $svc = New-Object -ComObject 'Schedule.Service'
    $svc.Connect()
    try { return $svc.GetFolder($script:OrbitTaskFolderPath) } catch { if (-not $Create) { throw }; return $svc.GetFolder('\').CreateFolder('Orbit') }
}

function Get-OrbitTaskInfo {
    # @{ Exists; Enabled; State (ready | running | queued | disabled | unknown); LastResult; LastRunUtc; Xml; Sddl }.
    param([Parameter(Mandatory = $true)][string]$Name)
    $out = @{ Exists = $false; Enabled = $false; State = 'missing'; LastResult = $null; LastRunUtc = $null; Xml = $null; Sddl = $null }
    try {
        $t = (Get-OrbitTaskFolderCom).GetTask($Name)
    } catch { return $out }
    $out.Exists = $true
    try { $out.Enabled = [bool]$t.Enabled } catch { }
    try { $out.State = switch ([int]$t.State) { 1 { 'disabled' } 2 { 'queued' } 3 { 'ready' } 4 { 'running' } default { 'unknown' } } } catch { $out.State = 'unknown' }
    try { $out.LastResult = [int64]$t.LastTaskResult } catch { }
    try { $lr = [datetime]$t.LastRunTime; if ($lr.Year -gt 2000) { $out.LastRunUtc = $lr.ToUniversalTime() } } catch { }
    try { $out.Xml = [string]$t.Xml } catch { }
    try { $out.Sddl = [string]$t.GetSecurityDescriptor(7) } catch { }
    return $out
}

function Register-OrbitTaskXml {
    # Registers (or replaces) \Orbit\<Name> from its XML. A task for a group (the session helper, the tray: <GroupId>)
    # is registered for that group, every other one as SYSTEM.
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Xml)
    $folder = Get-OrbitTaskFolderCom -Create
    if ($Xml -match '<GroupId>') { [void]$folder.RegisterTask($Name, $Xml, 6, $null, $null, 4, $null) }
    else { [void]$folder.RegisterTask($Name, $Xml, 6, 'SYSTEM', $null, 5, $null) }
}

function Set-OrbitTaskEnabled {
    param([Parameter(Mandatory = $true)][string]$Name, [bool]$Enabled = $true)
    $t = (Get-OrbitTaskFolderCom).GetTask($Name)
    $t.Enabled = $Enabled
}

function Set-OrbitTaskSddl {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Sddl)
    $t = (Get-OrbitTaskFolderCom).GetTask($Name)
    $t.SetSecurityDescriptor($Sddl, 0)
}

function Start-OrbitTaskNow {
    param([Parameter(Mandatory = $true)][string]$Name)
    [void](Get-OrbitTaskFolderCom).GetTask($Name).Run($null)
}

# ---------------------------------------------------------------- task XML
function New-OrbitTaskXml {
    # A SYSTEM task: powershell.exe <Arguments>. -BootDelay 'PT3M' adds a start-up trigger, -RepeatMinutes a trigger that
    # repeats all day from a random minute (PCs don't all start at the same second). No trigger = runs only when started.
    param([Parameter(Mandatory = $true)][string]$Description, [Parameter(Mandatory = $true)][string]$Arguments,
        [string]$WorkingDir, [string]$TimeLimit = 'PT10M', [string]$BootDelay, [int]$RepeatMinutes = 0, [int]$Priority = 7)
    $e = { param($s) [Security.SecurityElement]::Escape([string]$s) }
    $trig = ''
    if ($BootDelay) { $trig += "<BootTrigger><Enabled>true</Enabled><Delay>$BootDelay</Delay></BootTrigger>" }
    if ($RepeatMinutes -gt 0) {
        $start = (Get-Date).Date.AddMinutes((Get-Random -Minimum 0 -Maximum $RepeatMinutes)).AddSeconds((Get-Random -Minimum 0 -Maximum 60))
        $trig += ('<TimeTrigger><Enabled>true</Enabled><StartBoundary>{0}</StartBoundary><Repetition><Interval>PT{1}M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition></TimeTrigger>' -f
            $start.ToString('yyyy-MM-ddTHH:mm:ss', [Globalization.CultureInfo]::InvariantCulture), $RepeatMinutes)
    }
    $wd = if ($WorkingDir) { '<WorkingDirectory>' + (& $e $WorkingDir) + '</WorkingDirectory>' } else { '' }
    return @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>$(& $e $Description)</Description></RegistrationInfo>
  <Triggers>$trig</Triggers>
  <Principals><Principal id="Author"><UserId>S-1-5-18</UserId><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>$TimeLimit</ExecutionTimeLimit>
    <Priority>$Priority</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>$(& $e $script:OrbitTaskPowerShell)</Command><Arguments>$(& $e $Arguments)</Arguments>$wd</Exec></Actions>
</Task>
"@
}

# ---------------------------------------------------------------- Orbit Doctor's own task
function Get-OrbitDoctorScript {
    param([Parameter(Mandatory = $true)][string]$ProgramDir)
    return (Join-Path $ProgramDir 'doctor\Orbit-Doctor.ps1')
}

function Register-OrbitDoctorTask {
    # "\Orbit\Orbit Doctor": SYSTEM, 3 minutes after start-up and every 5 minutes, 10 minutes at most, one run at a time.
    param([Parameter(Mandatory = $true)][string]$ProgramDir)
    $ps1 = Get-OrbitDoctorScript -ProgramDir $ProgramDir
    $xml = New-OrbitTaskXml -Description 'Orbit: Orbit Doctor checks the PC Helper (files, settings, tasks, services, remote control) and repairs what broke.' `
        -Arguments ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $ps1) -TimeLimit 'PT10M' -BootDelay 'PT3M' -RepeatMinutes 5
    Register-OrbitTaskXml -Name $script:OrbitDoctorTaskName -Xml $xml
}

function Repair-OrbitDoctorTask {
    # The Doctor's task exists, is enabled and runs this PC's Orbit-Doctor.ps1. Returns ok | created | enabled |
    # updated | no_doctor | failed. Never throws.
    param([Parameter(Mandatory = $true)][string]$ProgramDir)
    try {
        $ps1 = Get-OrbitDoctorScript -ProgramDir $ProgramDir
        if (-not (Test-Path -LiteralPath $ps1)) { return 'no_doctor' }
        $t = Get-OrbitTaskInfo -Name $script:OrbitDoctorTaskName
        if (-not $t.Exists) { Register-OrbitDoctorTask -ProgramDir $ProgramDir; return 'created' }
        if ($t.Xml -and $t.Xml.IndexOf($ps1, [StringComparison]::OrdinalIgnoreCase) -lt 0) { Register-OrbitDoctorTask -ProgramDir $ProgramDir; return 'updated' }
        if (-not $t.Enabled) { Set-OrbitTaskEnabled -Name $script:OrbitDoctorTaskName -Enabled $true; return 'enabled' }
        return 'ok'
    } catch { return 'failed' }
}

# ---------------------------------------------------------------- the one-time install task
function Test-OrbitInstallTaskRunning {
    try { $t = Get-OrbitTaskInfo -Name $script:OrbitInstallTaskName; return ($t.Exists -and ($t.State -eq 'running' -or $t.State -eq 'queued')) } catch { return $false }
}

function Start-OrbitInstallTask {
    # Runs <Script> <Arguments> (Install-Orbit.ps1 of a verified package) as SYSTEM in "\Orbit\Orbit Install", 60 minutes
    # at most. Returns started | busy (an install task runs already). Throws when the task can't be made or started.
    param([Parameter(Mandatory = $true)][string]$Script, [string]$Arguments = '', [string]$WorkingDir)
    if (Test-OrbitInstallTaskRunning) { return 'busy' }
    $xml = New-OrbitTaskXml -Description 'Orbit: one PC Helper install or update, started by the updater or Orbit Doctor (60 minutes at most).' `
        -Arguments (('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" {1}' -f $Script, $Arguments).Trim()) -WorkingDir $WorkingDir -TimeLimit $script:OrbitInstallTaskLimit -Priority 6
    Register-OrbitTaskXml -Name $script:OrbitInstallTaskName -Xml $xml
    Start-OrbitTaskNow -Name $script:OrbitInstallTaskName
    return 'started'
}

function Wait-OrbitInstallTask {
    # Waits until the install task started at -StartedUtc has ended, or until -Until. @{ Done; Code; Running }.
    # -PollSeconds 0 looks once (tests).
    param([Parameter(Mandatory = $true)][datetime]$StartedUtc, [Parameter(Mandatory = $true)][datetime]$Until, [int]$PollSeconds = 3)
    $seenRun = $false
    do {
        $t = Get-OrbitTaskInfo -Name $script:OrbitInstallTaskName
        if (-not $t.Exists) { return @{ Done = $true; Code = -1; Running = $false } }
        $running = ($t.State -eq 'running' -or $t.State -eq 'queued')
        if ($running) { $seenRun = $true }
        $ranSince = $t.LastRunUtc -and $t.LastRunUtc -ge $StartedUtc.AddSeconds(-5)
        # 267009 = still running, 267011 = has not run yet (SCHED_S_TASK_RUNNING / SCHED_S_TASK_HAS_NOT_RUN)
        if (-not $running -and ($seenRun -or $ranSince) -and $t.LastResult -ne 267009 -and $t.LastResult -ne 267011) {
            return @{ Done = $true; Code = [int64]$t.LastResult; Running = $false }
        }
        if ($PollSeconds -le 0) { break }
        Start-Sleep -Seconds $PollSeconds
    } while ([datetime]::UtcNow -lt $Until.ToUniversalTime())
    return @{ Done = $false; Code = $null; Running = $true }
}

# ---------------------------------------------------------------- backups of the task definitions
function Get-OrbitTaskBackupDir {
    param([Parameter(Mandatory = $true)][string]$DataDir)
    return (Join-Path $DataDir 'doctor\tasks')
}

function ConvertTo-OrbitTaskFileName { param([string]$Name) return ($Name -replace '[^A-Za-z0-9 _.-]', '_') }

function Save-OrbitTaskBackups {
    # The XML (and security descriptor) of every Orbit task that exists now. Returns how many were saved. Never throws.
    param([Parameter(Mandatory = $true)][string]$DataDir, [string[]]$Names = $script:OrbitTaskNames)
    $n = 0
    try {
        $dir = Get-OrbitTaskBackupDir -DataDir $DataDir
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        $enc = New-Object Text.UnicodeEncoding($false, $true)   # UTF-16 with its mark, as the XML says (read back as such)
        foreach ($name in $Names) {
            try {
                $t = Get-OrbitTaskInfo -Name $name
                if (-not $t.Exists -or -not $t.Xml) { continue }
                $base = Join-Path $dir (ConvertTo-OrbitTaskFileName $name)
                [IO.File]::WriteAllText("$base.xml", $t.Xml, $enc)
                if ($t.Sddl) { [IO.File]::WriteAllText("$base.sddl", $t.Sddl, [Text.Encoding]::ASCII) }
                $n++
            } catch { }
        }
    } catch { }
    return $n
}

function Get-OrbitTaskBackupNames {
    # The task names that have a saved XML.
    param([Parameter(Mandatory = $true)][string]$DataDir)
    $dir = Get-OrbitTaskBackupDir -DataDir $DataDir
    if (-not (Test-Path -LiteralPath $dir)) { return @() }
    $have = @(Get-ChildItem -LiteralPath $dir -Filter '*.xml' -File -ErrorAction SilentlyContinue | ForEach-Object { $_.BaseName })
    return @($script:OrbitTaskNames | Where-Object { $have -contains (ConvertTo-OrbitTaskFileName $_) })
}

function Restore-OrbitTaskFromBackup {
    # Re-creates \Orbit\<Name> from its saved XML (and its security descriptor). Throws when it can't.
    param([Parameter(Mandatory = $true)][string]$DataDir, [Parameter(Mandatory = $true)][string]$Name)
    $base = Join-Path (Get-OrbitTaskBackupDir -DataDir $DataDir) (ConvertTo-OrbitTaskFileName $Name)
    if (-not (Test-Path -LiteralPath "$base.xml")) { throw "no saved copy of the task $Name" }
    $xml = [IO.File]::ReadAllText("$base.xml")
    if ($xml -notmatch '<Task[\s>]' -or $xml -notmatch '<Actions') { throw "the saved copy of the task $Name is damaged" }
    Register-OrbitTaskXml -Name $Name -Xml $xml
    if (Test-Path -LiteralPath "$base.sddl") {
        $sddl = ([IO.File]::ReadAllText("$base.sddl")).Trim()
        if ($sddl -match '^O:') { try { Set-OrbitTaskSddl -Name $Name -Sddl $sddl } catch { } }
    }
}
