#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit Doctor's checks (agent 0.7.3, request 142: "everything must heal itself as much as possible").

.DESCRIPTION
    Functions only, dot-sourced by doctor\Orbit-Doctor.ps1 after updater\updater.ps1 (its trust code, the local cache,
    the install task, the WMI check, the MeshCentral repair functions) and updater\OrbitHosts.ps1. Windows PowerShell 5.1.

    The checks, in this order (each with its own back-off after a repair that did not work: 15 min, 1 h, 4 h, 24 h):
      data     installed.json, update-id.txt (from their .bak copies), the pinned root CA and the update key (from
               doctor\backup or the local copy of the installed version)
      files    every program file against the signed manifest of the installed version; a missing or changed file comes
               back from the verified local copy (C:\ProgramData\Orbit\cache\<version>)
      hosts    the "orbit" line of the hosts file points at an address that answers as Orbit (/api/health, TLS pinned to
               the Orbit root CA): the installed address, the office ones, the ones this PC found, then the public one
      tasks    Orbit's scheduled tasks exist and are enabled (re-created from the copies the installer saved)
      monitor  the monitoring service: one Orbit left disabled (an install cut off during the rename, WIN-LPVG9A2P1IB) is
               turned on and started; one a person disabled is only reported; both gone = the monitoring part is
               reinstalled from the local copy and the local Zabbix MSI (after the market closes on a Trading PC)
      monitor_hung  (agent 0.7.9, request 171) the monitoring service is "Running" but has run no collector for 10
               minutes (collector-heartbeat): the WMI provider hosts and its own old collector processes are stopped and
               the service is restarted (the side-step when its process can't be ended); at most once per 15 minutes
               and 24 times a day, then only reported
      remote  Orbit Remote: a removed agent is put back from the local copy; one that runs but has not connected for two
               runs is restarted, twice at most, then reported (Repair remote control on the dashboard)
      install  an install that was cut off (update-state.json "pending") is finished from the local copy, or rolled back
               to the version before, even when no rollout is offered (after the market closes on a Trading PC)
      clock    (0.7.9) Windows Time running; a clock more than 60 s off the Orbit server's: w32tm /resync, else set from
               the Orbit server's time (sane, once an hour at most)
      wmi      a WMI that does not answer: its provider processes are stopped (the updater's own check)
    Never: a reboot, an action while an install runs, a change on a service a person disabled.
#>

$script:DoctorChecks = @('data', 'files', 'hosts', 'tasks', 'monitor', 'monitor_hung', 'remote', 'install', 'clock', 'wmi')
# monitor_hung (agent 0.7.9). The silence limit: the Orbit template runs orbit.internet, orbit.idle, orbit.users,
# orbit.sessions, orbit.usb and orbit.clipboard every 60 s (infra/zabbix/orbit-windows-template.yaml), so a working
# monitor starts a collector at least every minute and the heartbeat (written at most every 30 s) is never more than
# about 1.5 minutes old. 10 minutes is 6-7 times that: a slow minute, a busy PC or a late config refresh from the server
# (RefreshActiveChecks=60) never looks like a hang, and the doctor (every 5 minutes) still acts within 10-15 minutes.
$script:DoctorHungLimitMinutes = 10
$script:DoctorHungGapMinutes = 15       # at most one restart per 15 minutes
$script:DoctorHungDayCap = 24           # and 24 in 24 hours (like the updater's WMI reset, once an hour); then reported
$script:DoctorHungCollectorMinutes = 3  # a collector process of the hung monitor older than this is stopped
$script:DoctorHeartbeatName = 'collector-heartbeat'
$script:DoctorBackoffMinutes = @(15, 60, 240, 1440)
$script:DoctorKeepRecords = 20
$script:DoctorOfficeServers = @('192.168.5.67', '192.168.72.67')
$script:DoctorSkewSeconds = 60   # agent 0.7.9: was 300; the server calls a PC silent at 180 s
$script:DoctorResumeTries = 2
$script:DoctorRemoteHeals = 2
$script:DoctorPolicyFreshMinutes = 60
$script:DoctorInstallWaitMinutes = 70
$script:DoctorEngineFiles = '^(updater/[^/]+\.ps1|doctor/[^/]+\.ps1|collectors/(OrbitCommon|MeshAgentStatus)\.ps1)$'
$script:DoctorState = $null
$script:DoctorCtx = $null

# ---------------------------------------------------------------- paths, log, state
function Get-DoctorDir { return (Join-Path $DataDir 'doctor') }
function Get-DoctorBackupDir { return (Join-Path (Get-DoctorDir) 'backup') }
function Get-DoctorStateFile { return (Join-Path (Get-DoctorDir) 'state.json') }
function Get-DoctorNowIso { return [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture) }

function Write-DoctorLog {
    param([string]$Message, [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    Write-Host $line
    try {
        $dir = Get-DoctorDir
        if (-not (Test-Path -LiteralPath $dir)) { return }
        $log = Join-Path $dir 'doctor.log'
        if ((Test-Path -LiteralPath $log) -and (Get-Item -LiteralPath $log).Length -gt 512KB) { Move-Item -LiteralPath $log -Destination "$log.1" -Force }
        Add-Content -LiteralPath $log -Value $line -Encoding UTF8
    } catch { }
}

function Write-DoctorLogOnce {
    # The same line at most once per -Minutes, across runs (a PC that stays busy or offline writes a few lines a day).
    param([string]$Key, [string]$Message, [string]$Level = 'INFO', [int]$Minutes = 60)
    $q = $script:DoctorState.quiet
    $last = ConvertTo-OrbitUtc $q[$Key]
    if ($last -and ([datetime]::UtcNow - $last).TotalMinutes -lt $Minutes -and $last -le [datetime]::UtcNow) { return }
    $q[$Key] = Get-DoctorNowIso
    Write-DoctorLog $Message $Level
}

function New-DoctorState {
    return @{ checks = @{}; repairs = @(); reported = @(); quiet = @{}; trading_seen = $false; install_run = $null
        mesh = @{ down_runs = 0; heals = 0; last_heal_at = $null; stuck = $false }; monitor = @{ stopped_at = $null }
        hung = @{ times = @(); last_restart_at = $null; cap_event_at = $null }; clock = @{ skew = $null; measured_at = $null; fixed_at = $null; set_at = $null }
        last_run_at = $null; last_result = $null; version = $null }
}

function Read-DoctorState {
    $s = New-DoctorState
    try {
        $f = Get-DoctorStateFile
        if (-not (Test-Path -LiteralPath $f)) { return $s }
        $o = [IO.File]::ReadAllText($f) | ConvertFrom-Json
        $c = Get-Prop $o 'checks'
        if ($c) { foreach ($p in $c.PSObject.Properties) { $s.checks[$p.Name] = ConvertTo-OrbitStateTable $p.Value } }
        $s.repairs = @(Get-Prop $o 'repairs' | Where-Object { $null -ne $_ })
        $s.reported = @(Get-Prop $o 'reported' | Where-Object { $null -ne $_ })
        foreach ($n in @('quiet', 'mesh', 'monitor', 'hung', 'clock')) { $v = Get-Prop $o $n; if ($v) { $t = ConvertTo-OrbitStateTable $v; foreach ($k in $t.Keys) { $s[$n][$k] = $t[$k] } } }
        $ir = Get-Prop $o 'install_run'; if ($ir) { $s.install_run = ConvertTo-OrbitStateTable $ir }
        $s.trading_seen = [bool](Get-Prop $o 'trading_seen')
        foreach ($n in @('last_run_at', 'last_result', 'version')) { $s[$n] = Get-Prop $o $n }
    } catch { }   # a damaged state file starts fresh
    return $s
}

function Save-DoctorState {
    try {
        $dir = Get-DoctorDir
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        $s = $script:DoctorState
        $s.repairs = @($s.repairs | Select-Object -Last $script:DoctorKeepRecords)
        $s.reported = @($s.reported | Select-Object -Last $script:DoctorKeepRecords)
        $f = Get-DoctorStateFile
        $tmp = "$f.tmp"
        [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $s -Depth 6 -Compress), (New-Object Text.UTF8Encoding($false)))
        if (Test-Path -LiteralPath $f) { [IO.File]::Replace($tmp, $f, [NullString]::Value) } else { [IO.File]::Move($tmp, $f) }
    } catch { Write-DoctorLog "state.json not saved: $($_.Exception.Message)" 'WARN' }
}

# ---------------------------------------------------------------- back-off
function Test-DoctorBackoff {
    # $true while a check waits after repairs that did not work.
    param([string]$Check, [datetime]$NowUtc = [datetime]::UtcNow)
    $e = $script:DoctorState.checks[$Check]
    if (-not $e) { return $false }
    $next = ConvertTo-OrbitUtc $e['next_at']
    return [bool]($next -and $NowUtc -lt $next)
}

function Set-DoctorOutcome {
    # Records one check's result: ok / skipped / waiting leave the back-off as it is or end it; repaired ends it;
    # failed starts or lengthens it (15 min, 1 h, 4 h, then 24 h); reported is kept once a day per text.
    param([string]$Check, [hashtable]$Result, [datetime]$NowUtc = [datetime]::UtcNow)
    $s = $script:DoctorState
    $e = $s.checks[$Check]
    if (-not $e) { $e = @{ fails = 0; next_at = $null }; $s.checks[$Check] = $e }
    $status = [string]$Result.Status
    $detail = [string]$Result.Detail
    if ($detail.Length -gt 300) { $detail = $detail.Substring(0, 300) }
    $at = $NowUtc.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
    switch ($status) {
        'failed' {
            $e.fails = [int]$e['fails'] + 1
            $wait = $script:DoctorBackoffMinutes[[Math]::Min($e.fails, $script:DoctorBackoffMinutes.Count) - 1]
            $e.next_at = $NowUtc.AddMinutes($wait).ToString('o')
            $s.repairs = @($s.repairs) + @([pscustomobject][ordered]@{ at = $at; check = $Check; ok = $false; detail = $detail })
        }
        'repaired' {
            $e.fails = 0; $e.next_at = $null
            $s.repairs = @($s.repairs) + @([pscustomobject][ordered]@{ at = $at; check = $Check; ok = $true; detail = $detail })
        }
        'reported' {
            $e.fails = 0; $e.next_at = $null
            $recent = @($s.reported | Where-Object { [string](Get-Prop $_ 'detail') -eq $detail -and ($t = ConvertTo-OrbitUtc (Get-Prop $_ 'at')) -and ($NowUtc - $t).TotalHours -lt 24 })
            if ($recent.Count -eq 0) { $s.reported = @($s.reported) + @([pscustomobject][ordered]@{ at = $at; check = $Check; detail = $detail }) }
        }
        'ok' { $e.fails = 0; $e.next_at = $null }
        'skipped' { $e.fails = 0; $e.next_at = $null }
    }
    $e.last = $status; $e.last_at = $at; $e.detail = $detail
}

function New-DoctorResult { param([string]$Status, [string]$Detail = '') return @{ Status = $Status; Detail = $Detail } }

# ---------------------------------------------------------------- the run's facts
function Get-DoctorInstalled {
    # installed.json, or $null when it can't be read.
    try { return ([IO.File]::ReadAllText((Join-Path $DataDir 'installed.json')) | ConvertFrom-Json) } catch { return $null }
}

function New-DoctorContext {
    $inst = Get-DoctorInstalled
    $port = 8443
    if ($inst -and ([string](Get-Prop $inst 'dashboard')) -match ':(\d{2,5})$') { $port = [int]$Matches[1] }
    return @{ Installed = $inst; HttpsPort = $port; Key = $null; Ca = $null; OrbitReachable = $null; OrbitIp = $null; ServerDate = $null; TlsTimeInvalid = $false
        Events = (New-Object System.Collections.ArrayList); NowUtc = [datetime]::UtcNow }
}

function Update-DoctorTrust {
    # The update key and the pinned CA for this run (after the data check).
    $c = $script:DoctorCtx
    $c.Installed = Get-DoctorInstalled
    $script:Installed = $c.Installed   # the updater's Get-InstalledVersion reads it
    $c.Key = $null; $c.Ca = $null
    try { $c.Key = Read-OrbitPublicKey (Join-Path $ProgramDir 'update-pubkey.txt') } catch { }
    try { $c.Ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (Join-Path $ProgramDir 'orbit-root-ca.crt') } catch { }
}

function Add-DoctorEvent {
    # A watchdog event for Orbit (the queue Orbit Live and the updater send). Only the kinds the server knows:
    # service_restarted / service_down for monitor and remote (a new kind would make Orbit refuse the whole queue).
    param([ValidateSet('service_restarted', 'service_down')][string]$Kind, [ValidateSet('monitor', 'remote')][string]$What, [string]$Detail)
    if (-not (Get-Command New-OrbitWatchdogEvent -ErrorAction SilentlyContinue)) { return }
    [void]$script:DoctorCtx.Events.Add((New-OrbitWatchdogEvent -Kind $Kind -What $What -AtUtc ([datetime]::UtcNow) -Detail ('Orbit Doctor: ' + $Detail)))
}

# ---------------------------------------------------------------- safety
function Test-DoctorInstallBusy {
    # @{ Busy; Why }: an Orbit install or the updater is at work (never act then). Tests replace it.
    if (Test-OrbitInstallLockHeld) { return @{ Busy = $true; Why = 'an Orbit install runs (install.lock)' } }
    if ((Get-Command Test-OrbitInstallTaskRunning -ErrorAction SilentlyContinue) -and (Test-OrbitInstallTaskRunning)) { return @{ Busy = $true; Why = 'the task "Orbit Install" runs' } }
    if ((Get-Command Test-OrbitAgentBusy -ErrorAction SilentlyContinue) -and (Test-OrbitAgentBusy)) { return @{ Busy = $true; Why = 'the Orbit updater or installer runs' } }
    return @{ Busy = $false; Why = $null }
}

function Get-DoctorIstNow { return [datetime]::UtcNow.AddMinutes(330) }   # tests replace it

function Get-DoctorMarketHold {
    # @{ Hold; Why }: heavy repairs (an MSI, an install) wait on a Trading PC in market hours. The agent's own knowledge
    # of that is the signed restriction policy: stricter_allowed is false for a Trading PC outside its change window
    # (policy\state.json, written by the policy engine every 15 minutes). When that is older than an hour on a PC seen as
    # a Trading PC before, the default change window counts (weeknights 23:45-08:00 IST and weekends).
    $now = [datetime]::UtcNow
    $ps = $null
    try { $ps = [IO.File]::ReadAllText((Join-Path $DataDir 'policy\state.json')) | ConvertFrom-Json } catch { }
    $fetched = ConvertTo-OrbitUtc (Get-Prop $ps 'fetched_at')
    $allowed = Get-Prop $ps 'stricter_allowed'
    if ($fetched -and $null -ne $allowed -and ($now - $fetched).TotalMinutes -lt $script:DoctorPolicyFreshMinutes -and $fetched -le $now.AddMinutes(5)) {
        if (-not [bool]$allowed) {
            $script:DoctorState.trading_seen = $true
            return @{ Hold = $true; Why = 'a Trading PC in market hours (outside its change window): this waits for the market to close' }
        }
        return @{ Hold = $false; Why = $null }
    }
    if ($script:DoctorState.trading_seen) {
        $ist = Get-DoctorIstNow
        $mins = $ist.Hour * 60 + $ist.Minute
        $weekday = $ist.DayOfWeek -ne 'Saturday' -and $ist.DayOfWeek -ne 'Sunday'
        if ($weekday -and $mins -ge 480 -and $mins -lt 1425) {
            return @{ Hold = $true; Why = 'a Trading PC (the restriction policy is not fresh): this waits for the change window (weeknights 23:45-08:00 IST, weekends)' }
        }
    }
    return @{ Hold = $false; Why = $null }
}

# ---------------------------------------------------------------- the local copy
function Get-DoctorRelease {
    # The verified local copy of a version, or $null (with -Why the reason in $script:DoctorLastWhy).
    param([string]$Version)
    $script:DoctorLastWhy = $null
    if (-not $script:DoctorCtx.Key) { $script:DoctorLastWhy = 'the update key is damaged'; return $null }
    try { return (Get-OrbitCachedRelease -Version $Version -Key $script:DoctorCtx.Key) } catch { $script:DoctorLastWhy = $_.Exception.Message; return $null }
}

function Get-DoctorReleaseFileBytes {
    # One file of a verified local copy, checked against the signed manifest. Throws when it is not there or differs.
    param([Parameter(Mandatory = $true)]$Release, [Parameter(Mandatory = $true)][string]$Path)
    $k = $Path.ToLowerInvariant()
    if (-not $Release.FileMap.ContainsKey($k)) { throw "the package of $($Release.Version) has no $Path" }
    Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($Release.ZipPath)
    try {
        $e = @($zip.Entries | Where-Object { $_.FullName.Replace('\', '/').ToLowerInvariant() -eq $k }) | Select-Object -First 1
        if (-not $e) { throw "the package of $($Release.Version) has no $Path" }
        $s = $e.Open(); $ms = New-Object IO.MemoryStream
        try { $s.CopyTo($ms) } finally { $s.Dispose() }
        $bytes = $ms.ToArray()
    } finally { $zip.Dispose() }
    if ((Get-Sha256Hex $bytes) -ne $Release.FileMap[$k].Sha256) { throw "$Path in the local copy does not match the signed manifest" }
    return , $bytes
}

function Start-DoctorInstall {
    # Install-Orbit.ps1 of a verified local copy in the one-time task "\Orbit\Orbit Install" (60 minutes at most).
    param([Parameter(Mandatory = $true)][string]$Version, [string]$Arguments = '-Upgrade')
    $rel = Get-DoctorRelease -Version $Version
    if (-not $rel) { throw "no verified local copy of $($Version): $script:DoctorLastWhy" }
    $stage = Join-Path $script:StageRoot $Version
    Expand-OrbitPackage -ZipPath $rel.ZipPath -Dest $stage -FileMap $rel.FileMap
    $v = ([IO.File]::ReadAllText((Join-Path $stage 'VERSION'))).Trim()
    if ($v -ne $Version) { throw "VERSION in the local copy says '$v', not $Version" }
    $r = Start-OrbitInstallTask -Script (Join-Path $stage 'installer\Install-Orbit.ps1') -Arguments $Arguments -WorkingDir $stage
    if ($r -ne 'started') { throw 'another Orbit install runs now' }
    Write-DoctorLog "install of $Version started from the local copy ($Arguments)"
}

# ---------------------------------------------------------------- a. Orbit's data files
function Test-DoctorInstalledText {
    param([string]$Path)
    try {
        $j = [IO.File]::ReadAllText($Path) | ConvertFrom-Json
        $key = [string](Get-Prop $j 'device_key')
        if (-not $key -and ([string](Get-Prop $j 'host_metadata')) -match '(^|;)key=') { $key = 'meta' }
        return ([bool]$key -and ([string](Get-Prop $j 'dashboard')) -match '^https://[A-Za-z0-9.-]+(:\d{1,5})?$')
    } catch { return $false }
}

function Test-DoctorUpdateId {
    param([string]$Path)
    try { return (([IO.File]::ReadAllText($Path)).Trim() -match '^[0-9a-f]{64}$') } catch { return $false }
}

function Test-DoctorCaFile {
    param([string]$Path, [string]$Pin)
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
        $c = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $Path
        if ($c.Subject -ne $c.Issuer) { return $false }
        return (-not $Pin -or $c.Thumbprint -eq $Pin)
    } catch { return $false }
}

function Test-DoctorKeyFile {
    param([string]$Path)
    try { [void](Read-OrbitPublicKey $Path); return $true } catch { return $false }
}

function Sync-DoctorCopy {
    # Keeps -Backup equal to the good -Path (only written when it differs).
    param([string]$Path, [string]$Backup)
    try {
        $dir = Split-Path -Parent $Backup
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        $a = [IO.File]::ReadAllBytes($Path)
        if ((Test-Path -LiteralPath $Backup) -and (Get-Sha256Hex ([IO.File]::ReadAllBytes($Backup))) -eq (Get-Sha256Hex $a)) { return }
        [IO.File]::WriteAllBytes("$Backup.tmp", $a)
        if (Test-Path -LiteralPath $Backup) { [IO.File]::Replace("$Backup.tmp", $Backup, [NullString]::Value) } else { [IO.File]::Move("$Backup.tmp", $Backup) }
    } catch { }
}

function Restore-DoctorCopy {
    param([string]$From, [string]$To)
    $dir = Split-Path -Parent $To
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    [IO.File]::Copy($From, $To, $true)
}

function Invoke-DoctorCheckData {
    $fixed = New-Object System.Collections.Generic.List[string]
    $bad = New-Object System.Collections.Generic.List[string]
    $bk = Get-DoctorBackupDir
    # installed.json (and its .bak next to it)
    $inst = Join-Path $DataDir 'installed.json'
    if (Test-DoctorInstalledText $inst) { Sync-DoctorCopy $inst "$inst.bak" }
    elseif (Test-DoctorInstalledText "$inst.bak") { Restore-DoctorCopy "$inst.bak" $inst; $fixed.Add('installed.json (from installed.json.bak)') }
    else { $bad.Add('installed.json is damaged and has no good copy (run Orbit Setup or the installer again)') }
    # update-id.txt: a lost identity would make the server refuse this PC
    $uid = Join-Path $DataDir 'update-id.txt'
    if (Test-DoctorUpdateId $uid) { Sync-DoctorCopy $uid "$uid.bak" }
    elseif (Test-DoctorUpdateId "$uid.bak") { Restore-DoctorCopy "$uid.bak" $uid; $fixed.Add('update-id.txt (from update-id.txt.bak)') }
    elseif (Test-Path -LiteralPath $uid) { $bad.Add('update-id.txt is damaged and has no good copy (a super admin can reset the identity on the Agent updates page)') }
    # The update key (before the CA: the local copy is checked with it)
    $pub = Join-Path $ProgramDir 'update-pubkey.txt'
    if (Test-DoctorKeyFile $pub) { Sync-DoctorCopy $pub (Join-Path $bk 'update-pubkey.txt') }
    elseif (Test-DoctorKeyFile (Join-Path $bk 'update-pubkey.txt')) { Restore-DoctorCopy (Join-Path $bk 'update-pubkey.txt') $pub; $fixed.Add('update-pubkey.txt (from doctor\backup)') }
    elseif ((Test-Path -LiteralPath (Join-Path $bk 'update-pubkey.txt')) -or (Test-Path -LiteralPath $pub)) { $bad.Add('the update key (update-pubkey.txt) is damaged and has no good copy') }
    Update-DoctorTrust
    # The pinned root CA
    $pin = [string](Get-Prop $script:DoctorCtx.Installed 'ca_thumbprint')
    $ca = Join-Path $ProgramDir 'orbit-root-ca.crt'
    if (Test-DoctorCaFile $ca $pin) { Sync-DoctorCopy $ca (Join-Path $bk 'orbit-root-ca.crt') }
    elseif (Test-DoctorCaFile (Join-Path $bk 'orbit-root-ca.crt') $pin) { Restore-DoctorCopy (Join-Path $bk 'orbit-root-ca.crt') $ca; $fixed.Add('orbit-root-ca.crt (from doctor\backup)') }
    elseif ($pin) {
        $done = $false
        $rel = Get-DoctorRelease -Version (Get-InstalledVersion)
        if ($rel) {
            try {
                $bytes = Get-DoctorReleaseFileBytes -Release $rel -Path 'installer/bin/orbit-root-ca.crt'
                $tmp = "$ca.doctor"
                [IO.File]::WriteAllBytes($tmp, $bytes)
                if (Test-DoctorCaFile $tmp $pin) { Restore-DoctorCopy $tmp $ca; $fixed.Add('orbit-root-ca.crt (from the local copy)'); $done = $true }
                Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
            } catch { }
        }
        if (-not $done) { $bad.Add('the pinned Orbit root CA (orbit-root-ca.crt) is damaged and has no good copy') }
    }
    Update-DoctorTrust
    if ($bad.Count) { return (New-DoctorResult 'failed' (($bad + $fixed) -join '; ')) }
    if ($fixed.Count) { return (New-DoctorResult 'repaired' ('restored: ' + ($fixed -join ', '))) }
    return (New-DoctorResult 'ok')
}

# ---------------------------------------------------------------- b. program files
function Get-DoctorZabbixDir {
    # The Zabbix agent's folder, from the monitoring service (no WMI), or $null.
    $m = Get-OrbitMonitorService
    if ($m -and [string]$m.Image -match '^\s*"?([^"]+\\)(zabbix_agent2|OrbitMonitor)\.exe') { return $Matches[1].TrimEnd('\') }
    return $null
}

function Get-DoctorInstallMap {
    # Package path -> installed path, for the files the installer puts on the PC unchanged.
    param([Parameter(Mandatory = $true)][hashtable]$FileMap, [string]$ZabbixDir)
    $out = @{}
    $tray = Join-Path $ProgramDir 'tray'
    $plainWindows = ($env:SystemRoot -eq 'C:\Windows')
    foreach ($k in $FileMap.Keys) {
        $p = [string]$FileMap[$k].Path
        if ($p -match '^(collectors|helper|updater|policy|doctor)/') { $out[$k] = Join-Path $ProgramDir ($p -replace '/', '\') }
        elseif ($p -eq 'VERSION') { $out[$k] = Join-Path $ProgramDir 'VERSION' }
        elseif ($p -eq 'installer/update-pubkey.txt') { $out[$k] = Join-Path $ProgramDir 'update-pubkey.txt' }
        elseif ($p -match '^installer/bin/tray/(Orbit\.exe|Orbit-Setup\.exe)$' -and (Test-Path -LiteralPath $tray)) { $out[$k] = Join-Path $tray $Matches[1] }
        elseif ($p -eq 'zabbix/zabbix_agent2.d/orbit.conf' -and $ZabbixDir -and $plainWindows) { $out[$k] = Join-Path $ZabbixDir 'zabbix_agent2.d\orbit.conf' }
    }
    return $out
}

function Restore-DoctorProgramFile {
    # Copies a checked file over an installed one. A program in use (the tray icon) is renamed first, which Windows
    # allows; the old copy goes at the next install. Throws when the copy does not match afterwards.
    param([string]$Source, [string]$Target, [string]$Sha256)
    $dir = Split-Path -Parent $Target
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    try { Copy-Item -LiteralPath $Source -Destination $Target -Force -ErrorAction Stop }
    catch {
        if (-not (Test-Path -LiteralPath $Target)) { throw }
        Move-Item -LiteralPath $Target -Destination ('{0}.old-{1}' -f $Target, [guid]::NewGuid().ToString('N').Substring(0, 8)) -Force -ErrorAction Stop
        Copy-Item -LiteralPath $Source -Destination $Target -Force -ErrorAction Stop
    }
    if ((Get-FileSha256Hex $Target) -ne $Sha256) { throw "$Target does not match after the copy (an antivirus may block it)" }
}

function Invoke-DoctorCheckFiles {
    $ver = Get-InstalledVersion
    if ($ver -eq '0.0.0') { return (New-DoctorResult 'skipped' 'no installed version') }
    $rel = Get-DoctorRelease -Version $ver
    if (-not $rel) {
        if ($script:DoctorLastWhy -match 'no local copy') { return (New-DoctorResult 'skipped' "no local copy of $ver yet (the updater keeps one)") }
        # A damaged copy goes, so the updater fetches it again.
        try { Remove-Item -LiteralPath (Join-Path (Get-OrbitReleaseCacheRoot) $ver) -Recurse -Force -ErrorAction Stop } catch { }
        return (New-DoctorResult 'failed' "the local copy of $ver was damaged and is removed: $script:DoctorLastWhy")
    }
    $map = Get-DoctorInstallMap -FileMap $rel.FileMap -ZabbixDir (Get-DoctorZabbixDir)
    $bad = @()
    foreach ($k in $map.Keys) {
        $t = $map[$k]
        if (-not (Test-Path -LiteralPath $t -PathType Leaf)) { $bad += $k; continue }
        try { if ((Get-FileSha256Hex $t) -ne $rel.FileMap[$k].Sha256) { $bad += $k } } catch { $bad += $k }
    }
    if ($bad.Count -eq 0) { return (New-DoctorResult 'ok' "$($map.Count) files match $ver") }
    $work = Join-Path $script:StageRoot "doctor-$ver"
    $fixed = @(); $failed = @()
    try {
        Expand-OrbitPackage -ZipPath $rel.ZipPath -Dest $work -FileMap $rel.FileMap   # every file checked again
        foreach ($k in $bad) {
            $src = Join-Path $work ($rel.FileMap[$k].Path -replace '/', '\')
            try { Restore-DoctorProgramFile -Source $src -Target $map[$k] -Sha256 $rel.FileMap[$k].Sha256; $fixed += $rel.FileMap[$k].Path }
            catch { $failed += ('{0} ({1})' -f $rel.FileMap[$k].Path, $_.Exception.Message) }
        }
    } finally { if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue } }
    if ($fixed -contains 'zabbix/zabbix_agent2.d/orbit.conf') {
        try { [void](Restart-OrbitZabbixService) } catch { Write-DoctorLog "monitoring service not restarted after orbit.conf came back: $($_.Exception.Message)" 'WARN' }
    }
    if ($failed.Count) { return (New-DoctorResult 'failed' ("not restored: {0}; restored: {1}" -f ($failed -join ', '), ($fixed -join ', '))) }
    return (New-DoctorResult 'repaired' ("restored from the local copy of {0}: {1}" -f $ver, ($fixed -join ', ')))
}

# ---------------------------------------------------------------- c. the hosts line
function Import-DoctorDoorClient {
    # The outside door's own C# client (pinned TLS with the name "orbit" to an address): OrbitDoor.ps1 is loaded in a
    # module of its own, so its variables never mix with this script's, and compiled from the shared cache.
    if ('OrbitDoorClient.Door' -as [type]) { return }
    $door = Join-Path $ProgramDir 'updater\OrbitDoor.ps1'
    if (-not (Test-Path -LiteralPath $door)) { throw 'no updater\OrbitDoor.ps1' }
    $m = New-Module -Name 'OrbitDoctorDoor' -ScriptBlock { param($f, $p, $d) . $f -NoRun -ProgramDir $p -DataDir $d; Import-DoorType } -ArgumentList $door, $ProgramDir, $DataDir
    try { Remove-Module -ModuleInfo $m -ErrorAction SilentlyContinue } catch { }
}

function Test-DoctorOrbitAt {
    # @{ Ok; Date (the server's clock, UTC); Error }: GET https://<Ip>:<Port>/api/health with the name "orbit" and the
    # certificate pinned to the Orbit root CA. Tests replace it.
    param([string]$Ip, [int]$Port)
    Import-DoctorDoorClient
    [OrbitDoorClient.Door]::PinnedCa = $script:DoctorCtx.Ca
    $a = [OrbitDoorClient.Door]::Request($Ip, $Port, 'orbit', 'GET', '/api/health', $null, $null, $null, 3000)
    $date = $null
    $d = $null
    if ($a.Headers.TryGetValue('Date', [ref]$d)) {
        $p = [datetime]::MinValue
        if ([datetime]::TryParse($d, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal', [ref]$p)) { $date = $p }
    }
    return @{ Ok = ($null -eq $a.Error -and $a.Status -eq 200); Date = $date; Error = $a.Error }
}

function Test-DoctorDoorBusy {
    # The outside door runs now (it holds door.lock): it looks after the hosts line itself.
    $p = Join-Path $DataDir 'door.lock'
    if (-not (Test-Path -LiteralPath $p)) { return $false }
    try { $fs = [IO.File]::Open($p, 'Open', 'ReadWrite', 'None'); $fs.Dispose(); return $false } catch { return $true }
}

function Get-DoctorOrbitCandidates {
    # Where Orbit may answer: the installed address, the office ones, the ones this PC found (orbit-servers.json), the
    # office's public address last.
    $inst = $script:DoctorCtx.Installed
    $list = New-Object System.Collections.Generic.List[string]
    $add = { param($ip) if ($ip -and $ip -match '^\d{1,3}(\.\d{1,3}){3}$' -and $ip -notlike '127.*' -and -not $list.Contains($ip)) { $list.Add($ip) } }
    & $add ([string](Get-Prop $inst 'server_ip'))
    foreach ($ip in $script:DoctorOfficeServers) { & $add $ip }
    try {
        $j = [IO.File]::ReadAllText((Join-Path $DataDir 'orbit-servers.json')) | ConvertFrom-Json
        foreach ($s in @(Get-Prop $j 'learned')) { & $add ([string](Get-Prop $s 'ip')) }
    } catch { }
    & $add ([string](Get-Prop $inst 'public_ip'))
    return $list.ToArray()
}

function Write-DoctorAnswer {
    # Keeps what an answer tells about the clock.
    param($Answer)
    if ($Answer.Date) { $script:DoctorCtx.ServerDate = $Answer.Date; $script:DoctorCtx.ServerDateAt = [datetime]::UtcNow }
    if ([string]$Answer.Error -match 'NotTimeValid') { $script:DoctorCtx.TlsTimeInvalid = $true }
}

function Invoke-DoctorCheckHosts {
    $inst = $script:DoctorCtx.Installed
    if (-not $inst) { return (New-DoctorResult 'skipped' 'no installed.json') }
    if (-not $script:DoctorCtx.Ca) { return (New-DoctorResult 'skipped' 'no pinned Orbit root CA') }
    if (Test-DoctorDoorBusy) { return (New-DoctorResult 'skipped' 'the outside door runs now and looks after the hosts line') }
    $port = $script:DoctorCtx.HttpsPort
    $cur = Get-OrbitHostsIp -HostsFile $HostsFile
    if ($cur -like '127.*' -and [string](Get-Prop $inst 'public_ip')) {
        return (New-DoctorResult 'skipped' 'the Orbit names point at the outside door (127.0.0.1): Orbit Door puts them right')
    }
    if ($cur) {
        $a = Test-DoctorOrbitAt -Ip $cur -Port $port
        Write-DoctorAnswer $a
        if ($a.Ok) { $script:DoctorCtx.OrbitReachable = $true; $script:DoctorCtx.OrbitIp = $cur; return (New-DoctorResult 'ok' "orbit -> $cur answers") }
    }
    foreach ($c in @(Get-DoctorOrbitCandidates | Where-Object { $_ -ne $cur })) {
        $a = Test-DoctorOrbitAt -Ip $c -Port $port
        Write-DoctorAnswer $a
        if ($a.Ok) {
            [void](Set-OrbitHostsLine -HostsFile $HostsFile -Ip $c -Why 'Orbit Doctor: Orbit answers here')
            $script:DoctorCtx.OrbitReachable = $true; $script:DoctorCtx.OrbitIp = $c
            $was = if ($cur) { "pointed at $cur, which does not answer" } else { 'were missing' }
            return (New-DoctorResult 'repaired' "the Orbit names $was; they point at $c now (it answers as Orbit)")
        }
    }
    $script:DoctorCtx.OrbitReachable = $false
    if (-not $cur) {
        $fallback = [string](Get-Prop $inst 'server_ip')
        if (-not $fallback) { $fallback = $script:DoctorOfficeServers[0] }
        [void](Set-OrbitHostsLine -HostsFile $HostsFile -Ip $fallback -Why 'Orbit Doctor: the installed address')
        return (New-DoctorResult 'repaired' "the Orbit line was missing; it points at the installed address $fallback again (Orbit does not answer now)")
    }
    return (New-DoctorResult 'failed' "Orbit does not answer at $cur or at any known address (Orbit may be down, or this PC's network changed)")
}

# ---------------------------------------------------------------- d. scheduled tasks
function Invoke-DoctorCheckTasks {
    $names = @(Get-OrbitTaskBackupNames -DataDir $DataDir | Where-Object { $_ -ne $script:OrbitDoctorTaskName })
    if ($names.Count -eq 0) { return (New-DoctorResult 'skipped' 'no saved task copies yet (the installer saves them)') }
    $fixed = @(); $bad = @()
    foreach ($n in $names) {
        try {
            $t = Get-OrbitTaskInfo -Name $n
            if (-not $t.Exists) { Restore-OrbitTaskFromBackup -DataDir $DataDir -Name $n; $fixed += "$n re-created" }
            elseif (-not $t.Enabled) { Set-OrbitTaskEnabled -Name $n -Enabled $true; $fixed += "$n turned on again" }
        } catch { $bad += ('{0} ({1})' -f $n, $_.Exception.Message) }
    }
    if ($bad.Count) { return (New-DoctorResult 'failed' ("tasks not repaired: {0}{1}" -f ($bad -join ', '), $(if ($fixed.Count) { '; ' + ($fixed -join ', ') } else { '' }))) }
    if ($fixed.Count) { return (New-DoctorResult 'repaired' ($fixed -join ', ')) }
    return (New-DoctorResult 'ok' "$($names.Count) tasks in place")
}

# ---------------------------------------------------------------- e. the monitoring service
function Get-DoctorServiceChanges {
    # Windows' records (System log, event 7040) of start-type changes of the service shown as -Display in the last 30
    # days: @{ TimeUtc; Sid; To }. Tests replace it.
    param([string]$Display)
    $out = @()
    try {
        $f = @{ LogName = 'System'; Id = 7040; StartTime = (Get-Date).AddDays(-30) }
        foreach ($e in @(Get-WinEvent -FilterHashtable $f -MaxEvents 300 -ErrorAction Stop)) {
            $p = @($e.Properties | ForEach-Object { [string]$_.Value })
            if ($p.Count -lt 3 -or $p[0] -ne $Display) { continue }
            $out += @{ TimeUtc = $e.TimeCreated.ToUniversalTime(); Sid = $(if ($e.UserId) { $e.UserId.Value } else { $null }); To = $p[2] }
        }
    } catch { }
    return $out
}

function Get-DoctorDisabledBy {
    # Who left the service disabled: @{ By = orbit | person | unknown; Who }. Orbit's own change is the newest 7040 event
    # made as SYSTEM or noted by Orbit itself (the watchdog's list of its own changes); one made by another account is a
    # person's. Without an event, Orbit's own list alone counts.
    param([string]$Display)
    $own = @()
    try { $own = @((Read-OrbitWatchdogState -DataDir $DataDir).Own | Where-Object { $_ -and [string]$_.display -eq $Display }) } catch { }
    $ev = @(Get-DoctorServiceChanges -Display $Display | Where-Object { [string]$_.To -match 'disabled' } | Sort-Object { $_.TimeUtc } -Descending)
    if ($ev.Count) {
        $e = $ev[0]
        if ($e.Sid -eq 'S-1-5-18' -or (Test-OrbitOwnChange -Own $own -Display $Display -AtUtc $e.TimeUtc)) { return @{ By = 'orbit'; Who = $null } }
        return @{ By = 'person'; Who = (Resolve-OrbitAccount $e.Sid) }
    }
    if ($own.Count) { return @{ By = 'orbit'; Who = $null } }
    return @{ By = 'unknown'; Who = $null }
}

function Get-DoctorServiceExe {
    param($State)
    if ([string]$State.Image -match '^\s*"([^"]+?\.exe)"' -or [string]$State.Image -match '^\s*([^"]+?\.exe)(\s|$)') { return $Matches[1] }
    return $null
}

function Get-DoctorMonitorMsi {
    # The newest Zabbix MSI the installer kept (cache\monitor), or $null. The installer checks its signature again.
    $d = Join-Path (Get-OrbitReleaseCacheRoot) 'monitor'
    if (-not (Test-Path -LiteralPath $d)) { return $null }
    $f = @(Get-ChildItem -LiteralPath $d -Filter 'zabbix_agent2-*-windows-amd64-openssl.msi' -File -ErrorAction SilentlyContinue | Sort-Object Name -Descending) | Select-Object -First 1
    if ($f) { return $f.FullName }
    return $null
}

function Invoke-DoctorMonitorReinstall {
    # Both monitoring services are gone: the installed version's installer runs again from the local copy (with the
    # local Zabbix MSI), after the market closes on a Trading PC.
    $run = $script:DoctorState.install_run
    if ($run -and [string]$run['why'] -eq 'monitor') {
        $at = ConvertTo-OrbitUtc $run['started_at']
        if ($at -and ([datetime]::UtcNow - $at).TotalMinutes -lt $script:DoctorInstallWaitMinutes -and (Test-OrbitInstallTaskRunning)) { return (New-DoctorResult 'waiting' 'the monitoring part is being reinstalled') }
        $script:DoctorState.install_run = $null
        return (New-DoctorResult 'failed' 'the reinstall from the local copy did not bring the monitoring service back (see install.log)')
    }
    $hold = Get-DoctorMarketHold
    if ($hold.Hold) { return (New-DoctorResult 'waiting' "both monitoring services are gone; the reinstall waits: $($hold.Why)") }
    $ver = Get-InstalledVersion
    $msi = Get-DoctorMonitorMsi
    $instArgs = '-Upgrade'
    if ($msi) { $instArgs += (' -ZabbixMsiPath "{0}"' -f $msi) }
    try { Start-DoctorInstall -Version $ver -Arguments $instArgs }
    catch { return (New-DoctorResult 'failed' "both monitoring services are gone and the reinstall could not start: $($_.Exception.Message)") }
    $script:DoctorState.install_run = @{ why = 'monitor'; version = $ver; started_at = (Get-DoctorNowIso) }
    Add-DoctorEvent -Kind 'service_restarted' -What 'monitor' -Detail "both monitoring services were gone; the monitoring part is reinstalled from the local copy of $ver"
    return (New-DoctorResult 'repaired' "both monitoring services were gone: reinstall of $ver started from the local copy$(if ($msi) { ' with the local Zabbix MSI' })")
}

function Get-DoctorMonitorConf {
    # The config file the monitor service reads (-c "..."), from its service command line; $null when not readable.
    param($State)
    if ([string]$State.Image -match '-c\s+"?([^"]+?\.conf)"?') { return $Matches[1] }
    return $null
}

function Invoke-DoctorMonitorSidestep {
    # 23 Oct 2026: the monitor can't start because its old process is stuck (WIN-LPVG9A2P1IB). Once: a fresh agent under
    # "Zabbix Agent 2" with its own buffer file (ServiceGuard.ps1). A marker file makes sure it is never done twice.
    param($State, [string]$Why)
    if (Read-OrbitSidestep -DataDir $DataDir) { return (New-DoctorResult 'failed' "$($State.Display) is stuck and the side-step is already on; waiting for the next restart of Windows") }
    $exe = Get-DoctorServiceExe $State
    $conf = Get-DoctorMonitorConf $State
    if (-not $exe -or -not $conf) { return $null }
    $r = Invoke-OrbitMonitorSidestep -ZabbixDir (Split-Path -Parent $exe) -ConfPath $conf -DataDir $DataDir -Reason $Why -StuckName $State.Name -Log { param($m, $l) Write-DoctorLog $m $(if ($l) { $l } else { 'INFO' }) }
    if ($r -eq 'done') {
        Add-DoctorEvent -Kind 'service_restarted' -What 'monitor' -Detail "$($State.Display) was stuck and could not be ended; a fresh monitor runs under 'Zabbix Agent 2' with its own buffer file (side-step, no restart needed)"
        return (New-DoctorResult 'repaired' "$($State.Display) was stuck and could not be ended: side-step done (a fresh monitor runs; the normal setup comes back after the next restart of Windows)")
    }
    return $null
}

function Invoke-DoctorCheckMonitor {
    # A side-step is on and Windows has started again since: the normal setup comes back.
    if ((Read-OrbitSidestep -DataDir $DataDir) -and (Test-OrbitSidestepOver -DataDir $DataDir)) {
        $rs = Restore-OrbitMonitorSidestep -DataDir $DataDir -Log { param($m, $l) Write-DoctorLog $m $(if ($l) { $l } else { 'INFO' }) }
        if ($rs -eq 'restored') {
            Add-DoctorEvent -Kind 'service_restarted' -What 'monitor' -Detail 'Windows was restarted; the side-step is undone and Orbit Monitor runs under its normal name again'
            return (New-DoctorResult 'repaired' 'the side-step is undone after the restart of Windows; Orbit Monitor runs under its normal name again')
        }
        if ($rs -eq 'failed') { return (New-DoctorResult 'failed' 'the side-step could not be undone after the restart; it stays on') }
    }
    $svcs = @(@((Get-OrbitServiceState -Name $script:OrbitMonitorName), (Get-OrbitServiceState -Name $script:ZabbixLegacyName)) | Where-Object { $_.Exists })
    $mon = $script:DoctorState.monitor
    if (@($svcs | Where-Object { $_.Status -eq 'Running' }).Count) {
        $mon.stopped_at = $null
        if ($script:DoctorState.install_run -and [string]$script:DoctorState.install_run['why'] -eq 'monitor') { $script:DoctorState.install_run = $null }
        return (New-DoctorResult 'ok')
    }
    if ($svcs.Count -eq 0) { return (Invoke-DoctorMonitorReinstall) }
    # Automatic but stopped: Orbit Live's watchdog starts it within two minutes. When nothing did by the next run
    # (stopped at two looks 5 minutes apart), this run starts it.
    $auto = @($svcs | Where-Object { $_.StartType -eq 'auto' })
    if ($auto.Count) {
        $s = $auto[0]
        $first = ConvertTo-OrbitUtc $mon.stopped_at
        if (-not $first -or ([datetime]::UtcNow - $first).TotalMinutes -gt 30) { $mon.stopped_at = Get-DoctorNowIso; return (New-DoctorResult 'waiting' "$($s.Display) is stopped; looked at again at the next run") }
        $mon.stopped_at = $null
        $r = Start-OrbitServiceGuarded -Name $s.Name
        if ($r -eq 'started' -or $r -eq 'running') {
            Add-DoctorEvent -Kind 'service_restarted' -What 'monitor' -Detail "$($s.Display) was stopped; started it again"
            return (New-DoctorResult 'repaired' "$($s.Display) was stopped; started it again")
        }
        if (Test-OrbitMonitorStuck -State $s) {
            $sr = Invoke-DoctorMonitorSidestep -State $s -Why "$($s.Display) is $($s.Status) and its process can't be ended"
            if ($sr) { return $sr }
        }
        Add-DoctorEvent -Kind 'service_down' -What 'monitor' -Detail "$($s.Display) is stopped and does not start"
        return (New-DoctorResult 'failed' "$($s.Display) is stopped and does not start")
    }
    # None runs and none is Automatic: disabled (or Manual). OrbitMonitor first when its program is there.
    $order = @($svcs | Sort-Object { if ($_.Name -eq $script:OrbitMonitorName) { 0 } else { 1 } })
    $notes = @()
    foreach ($s in $order) {
        if ($s.StartType -ne 'disabled') { $notes += "$($s.Display) is set to $($s.StartType) by someone; left as it is"; continue }
        $exe = Get-DoctorServiceExe $s
        if ($s.Name -eq $script:OrbitMonitorName -and -not ($exe -and (Test-Path -LiteralPath $exe))) { $notes += "$($s.Display) is disabled and its program is gone"; continue }
        $by = Get-DoctorDisabledBy -Display $s.Display
        if ($by.By -eq 'person') { $notes += "$($s.Display) was disabled by $($by.Who); Orbit does not turn it back on"; continue }
        if ($by.By -eq 'unknown') { $notes += "$($s.Display) is disabled and Orbit can't tell who did it; left as it is"; continue }
        # Orbit left it disabled (an install cut off during the rename): turn it on and start it.
        $r = Invoke-OrbitSc @('config', $s.Name, 'start=', 'auto')
        Add-OrbitOwnChange -DataDir $DataDir -Display $s.Display
        if ($r.Code -ne 0) { return (New-DoctorResult 'failed' "$($s.Display) was left disabled by Orbit; sc.exe could not turn it on ($($r.Code): $($r.Out))") }
        if (Start-OrbitService -Name $s.Name) {
            Add-DoctorEvent -Kind 'service_restarted' -What 'monitor' -Detail "$($s.Display) was left disabled by a cut-off Orbit install; turned on again and started"
            return (New-DoctorResult 'repaired' "$($s.Display) was left disabled by a cut-off Orbit install; turned on again and started")
        }
        Add-DoctorEvent -Kind 'service_down' -What 'monitor' -Detail "$($s.Display) was turned on again but does not start"
        return (New-DoctorResult 'failed' "$($s.Display) was turned on again but does not start")
    }
    return (New-DoctorResult 'reported' ($notes -join '; '))
}

# ---------------------------------------------------------------- e3. agent 0.7.9: a monitor that is "Running" but hung
# Request 171 (DESKTOP-FK0LGJE): the Zabbix agent froze every 25-60 minutes while its service stayed "Running"; only the
# server noticed and restarted it through remote control. This check heals it on the PC, also when the server or remote
# control can't reach it. Hung = all of these:
#   - the monitor service (as ServiceGuard picks it: OrbitMonitor, or "Zabbix Agent 2" after a side-step) is Running;
#   - the collector heartbeat (OrbitCommon Write-OrbitHeartbeat) is older than the limit, on the wall clock AND on the
#     since-start counter (a clock set forward never looks like silence);
#   - the heartbeat is newer than the monitor process's own start: it ran collectors in this life, then went silent. A
#     monitor that never ran one since it started (no item list from the server yet, a host disabled in Zabbix, the
#     server down after a restart) is not hung, so a restart can never loop;
#   - Windows has run longer than the limit, the PC did not wake from sleep within it, the monitor process is older than
#     the limit, and no Orbit install or updater runs.
# The repair: the WMI provider hosts are stopped (the updater's Stop-OrbitWmiProvider; Windows starts fresh ones), then
# the monitor's own collector processes older than 3 minutes (powershell.exe below the monitor process in the process
# tree, read without WMI; never any other PowerShell), then the service is stopped (sc.exe stop, then ServiceGuard's
# Stop-OrbitHungService, which ends a hung Zabbix process itself) and started again; when it can't be ended, the side-step. Never a restart of
# Windows, never Orbit Remote.

function Read-DoctorHeartbeat {
    # The collector heartbeat: @{ AtUtc; WallAgeSec; UpAgeSec ($null when not comparable: another boot or an old file);
    # Collector }, or $null when there is none. Never throws.
    try {
        $f = Join-Path $DataDir $script:DoctorHeartbeatName
        $fi = New-Object IO.FileInfo($f)
        if (-not $fi.Exists) { return $null }
        $at = $fi.LastWriteTimeUtc
        $parts = @(([IO.File]::ReadAllText($f)).Trim() -split '\s+')
        $up = $null; $u = 0.0
        if ($parts.Count -ge 2 -and [double]::TryParse($parts[1], [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$u)) { $up = $u }
        $upAge = $null
        if ($null -ne $up) { $nowUp = [double](Get-OrbitUptimeSeconds); if ($up -le $nowUp + 5) { $upAge = $nowUp - $up } }
        return @{ AtUtc = $at; WallAgeSec = ([datetime]::UtcNow - $at).TotalSeconds; UpAgeSec = $upAge; Collector = $(if ($parts.Count -ge 3) { $parts[2] } else { $null }) }
    } catch { return $null }
}

function Get-DoctorHeartbeatAgeSec {
    # The heartbeat's age that counts: the smaller of the wall-clock and the since-start ages.
    param($Heartbeat)
    $a = [double]$Heartbeat.WallAgeSec
    if ($null -ne $Heartbeat.UpAgeSec) { $a = [Math]::Min($a, [double]$Heartbeat.UpAgeSec) }
    return $a
}

function Get-DoctorLastWakeUtc {
    # When Windows last came back from sleep or hibernation (fast start-up too) within a day, or $null. Event log, no
    # WMI. Tests replace it.
    try {
        $e = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Power-Troubleshooter'; Id = 1; StartTime = (Get-Date).AddDays(-1) } -MaxEvents 1 -ErrorAction Stop)
        if ($e.Count) { return $e[0].TimeCreated.ToUniversalTime() }
    } catch { }   # "no events found" is an error too
    return $null
}

function Get-DoctorMonitorPid {
    # The process id of a service, from sc.exe queryex (no WMI); 0 when there is none. Tests replace it.
    param([string]$Name)
    try { return (Get-OrbitServicePid -QueryText (Invoke-OrbitSc @('queryex', $Name)).Out) } catch { return 0 }
}

function Get-DoctorProcessStartUtc {
    # When a process started (UTC), or $null. Tests replace it.
    param([int]$Id)
    try { return (Get-Process -Id $Id -ErrorAction Stop).StartTime.ToUniversalTime() } catch { return $null }
}

$script:DoctorProcTreeSource = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
namespace OrbitAgent {
    public static class ProcTree {
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct PROCESSENTRY32W {
            public uint dwSize; public uint cntUsage; public uint th32ProcessID; public IntPtr th32DefaultHeapID;
            public uint th32ModuleID; public uint cntThreads; public uint th32ParentProcessID; public int pcPriClassBase;
            public uint dwFlags; [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string szExeFile;
        }
        [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint pid);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool Process32FirstW(IntPtr h, ref PROCESSENTRY32W e);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool Process32NextW(IntPtr h, ref PROCESSENTRY32W e);
        [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
        // Every process as "pid|parent pid|exe name" (a Toolhelp snapshot: no WMI, works while WMI hangs).
        public static string[] List() {
            List<string> o = new List<string>();
            IntPtr h = CreateToolhelp32Snapshot(2, 0);
            if (h == IntPtr.Zero || h == new IntPtr(-1)) return o.ToArray();
            try {
                PROCESSENTRY32W e = new PROCESSENTRY32W();
                e.dwSize = (uint)Marshal.SizeOf(typeof(PROCESSENTRY32W));
                if (Process32FirstW(h, ref e)) { do { o.Add(e.th32ProcessID + "|" + e.th32ParentProcessID + "|" + e.szExeFile); } while (Process32NextW(h, ref e)); }
            } finally { CloseHandle(h); }
            return o.ToArray();
        }
    }
}
'@

function Get-DoctorProcessTable {
    # @(@{ Id; ParentId; Name }) for every process, without WMI. Tests replace it.
    Import-OrbitType -Name 'OrbitAgent.ProcTree' -Source $script:DoctorProcTreeSource
    $out = @()
    foreach ($l in [OrbitAgent.ProcTree]::List()) {
        $p = $l.Split('|')
        if ($p.Count -ge 3) { $out += @{ Id = [int]$p[0]; ParentId = [int]$p[1]; Name = [string]$p[2] } }
    }
    return $out
}

function Get-DoctorProcessCommandLine {
    # A process's command line through WMI with a hard time limit (asked after the provider hosts were stopped), or
    # $null when WMI does not answer: the process tree alone decides then. Tests replace it.
    param([int]$Id)
    try { return [string]@(Get-OrbitCim -ClassName Win32_Process -Filter "ProcessId=$Id" -Property CommandLine -TimeoutSec 5)[0].CommandLine } catch { return $null }
}

function Stop-DoctorProcess {
    # Ends one process, only when it is still the same one (same start time). $true when it was ended. Tests replace it.
    param([int]$Id, [datetime]$StartUtc)
    try {
        $p = Get-Process -Id $Id -ErrorAction Stop
        if ([Math]::Abs(($p.StartTime.ToUniversalTime() - $StartUtc).TotalSeconds) -gt 1) { return $false }
        Stop-Process -Id $Id -Force -ErrorAction Stop
        return $true
    } catch { return $false }
}

function Stop-DoctorMonitorService {
    # Stops the monitor without Stop-Service (in Windows PowerShell 5.1 it waits for ever on a service that never reaches
    # Stopped, and the doctor's run would be cut off at its 10 minutes): sc.exe stop, up to -Seconds for Stopped, then
    # ServiceGuard's Stop-OrbitHungService (ends the Zabbix process itself, nothing else). $true when it is stopped.
    # Tests replace it.
    param([string]$Name, [int]$Seconds = 30)
    try {
        if ([string](Get-Service -Name $Name -ErrorAction Stop).Status -eq 'Stopped') { return $true }
        [void](Invoke-OrbitSc @('stop', $Name))
        $until = (Get-Date).AddSeconds($Seconds)
        do {
            Start-Sleep -Seconds 1
            if ([string](Get-Service -Name $Name -ErrorAction Stop).Status -eq 'Stopped') { return $true }
        } while ((Get-Date) -lt $until)
    } catch { }
    return [bool](Stop-OrbitHungService -Name $Name)
}
function Find-DoctorHungCollectors {
    # The monitor's own collector processes older than -Minutes: powershell.exe up to three levels below the monitor
    # process (agent2 runs a UserParameter through cmd.exe; system.run is denied in its config, so a PowerShell there is
    # always an Orbit collector), each process on the way started after the monitor (a reused process id never counts),
    # and, when WMI answers, a command line that runs a script in \Orbit\collectors\. @(@{ Id; StartUtc; Why }).
    param([int]$MonitorPid, [datetime]$MonitorStartUtc, [datetime]$NowUtc = [datetime]::UtcNow, [int]$Minutes = $script:DoctorHungCollectorMinutes)
    $out = @()
    if ($MonitorPid -le 0) { return $out }
    $table = @(Get-DoctorProcessTable)
    $level = @($MonitorPid)
    $seen = @{ $MonitorPid = $true }
    for ($depth = 1; $depth -le 3 -and $level.Count; $depth++) {
        $next = @()
        foreach ($p in $table) {
            if ($seen.ContainsKey($p.Id) -or $level -notcontains $p.ParentId) { continue }
            $st = Get-DoctorProcessStartUtc -Id $p.Id
            if (-not $st -or $st -lt $MonitorStartUtc.AddSeconds(-1)) { continue }   # older than the monitor: not its child
            $seen[$p.Id] = $true
            $next += $p.Id
            if ([string]$p.Name -ine 'powershell.exe') { continue }
            if (($NowUtc - $st).TotalMinutes -lt $Minutes) { continue }
            $cmd = Get-DoctorProcessCommandLine -Id $p.Id
            if ($cmd -and $cmd -notmatch '(?i)\\Orbit\\collectors\\[^\\"]+\.ps1') { continue }
            $out += @{ Id = $p.Id; StartUtc = $st; Why = $(if ($cmd) { 'command line' } else { 'process tree' }) }
        }
        $level = $next
    }
    return $out
}

function Invoke-DoctorMonitorUnhang {
    # The repair (see above). Returns a doctor result.
    param($State, [int]$MonitorPid, [datetime]$MonitorStartUtc, [string]$Why)
    $h = $script:DoctorState.hung
    $h.times = @(@($h['times']) + @(Get-DoctorNowIso))
    $h.last_restart_at = Get-DoctorNowIso
    $wmi = 0
    try { $wmi = [int](Stop-OrbitWmiProvider) } catch { }
    $ended = 0
    foreach ($c in @(Find-DoctorHungCollectors -MonitorPid $MonitorPid -MonitorStartUtc $MonitorStartUtc)) { if (Stop-DoctorProcess -Id $c.Id -StartUtc $c.StartUtc) { $ended++ } }
    $what = "{0} ({1}); stopped {2} WMI provider process(es) and {3} old collector process(es)" -f $Why, $State.Display, $wmi, $ended
    $stopped = Stop-DoctorMonitorService -Name $State.Name -Seconds 30
    $r = 'failed'
    if ($stopped) { $r = Start-OrbitServiceGuarded -Name $State.Name }
    if ($r -eq 'started' -or $r -eq 'running') {
        Add-DoctorEvent -Kind 'service_restarted' -What 'monitor' -Detail "$($State.Display) was running but hung ($Why); restarted it"
        return (New-DoctorResult 'repaired' "$what; restarted $($State.Display)")
    }
    if ($r -eq 'shutdown') { return (New-DoctorResult 'waiting' "$what; Windows is shutting down") }
    $now = Get-OrbitServiceState -Name $State.Name
    if (Test-OrbitMonitorStuck -State $now) {
        $sr = Invoke-DoctorMonitorSidestep -State $now -Why "$($State.Display) hung and its process can't be ended"
        if ($sr) { return $sr }
    }
    Add-DoctorEvent -Kind 'service_down' -What 'monitor' -Detail "$($State.Display) hung ($Why) and could not be restarted"
    return (New-DoctorResult 'failed' "$what; $($State.Display) could not be $(if ($stopped) { 'started again' } else { 'stopped' })")
}

function Invoke-DoctorCheckMonitorHung {
    $now = [datetime]::UtcNow
    $lim = $script:DoctorHungLimitMinutes
    $h = $script:DoctorState.hung
    $svc = Get-OrbitMonitorService
    if (-not $svc -or [string]$svc.Status -ne 'Running') { return (New-DoctorResult 'skipped' 'the monitor does not run (the monitor check sees to that)') }
    $hb = Read-DoctorHeartbeat
    if (-not $hb) { return (New-DoctorResult 'skipped' 'no collector heartbeat yet') }
    $age = Get-DoctorHeartbeatAgeSec $hb
    if ($age -lt $lim * 60) { return (New-DoctorResult 'ok' ("a collector ran {0:N0} s ago" -f [Math]::Max(0, $age))) }
    $mins = [int][Math]::Floor($age / 60)
    $up = [double](Get-OrbitUptimeSeconds)
    if ($up -lt $lim * 60) { return (New-DoctorResult 'skipped' ("Windows started {0:N0} minutes ago" -f ($up / 60))) }
    $wake = Get-DoctorLastWakeUtc
    if ($wake -and ($now - $wake).TotalMinutes -lt $lim) { return (New-DoctorResult 'skipped' 'the PC woke from sleep a moment ago') }
    $busy = Test-DoctorInstallBusy
    if ($busy.Busy) { return (New-DoctorResult 'skipped' "no collector for $mins minutes, but $($busy.Why)") }
    $mpid = Get-DoctorMonitorPid -Name $svc.Name
    $start = $null
    if ($mpid -gt 0) { $start = Get-DoctorProcessStartUtc -Id $mpid }
    if (-not $start) { return (New-DoctorResult 'skipped' "no collector for $mins minutes, but when $($svc.Display) started can't be read") }
    if (($now - $start).TotalMinutes -lt $lim) { return (New-DoctorResult 'skipped' ("{0} started {1:N0} minutes ago" -f $svc.Display, ($now - $start).TotalMinutes)) }
    if ($hb.AtUtc -lt $start) {
        # It has run no collector at all since it started: not a hang this check can fix (see above), never a loop.
        $last = ConvertTo-OrbitUtc $h['last_restart_at']
        if ($last -and $last -le $start.AddMinutes(2) -and $last -ge $start.AddMinutes(-2)) {
            return (New-DoctorResult 'reported' "$($svc.Display) was restarted because it hung, but has run no collector since; left to Orbit's server (is this PC's host enabled in Zabbix, does the server answer?)")
        }
        return (New-DoctorResult 'skipped' "$($svc.Display) has run no collector since it started (no checks from the server yet?)")
    }
    $times = @(@($h['times']) | Where-Object { ($t = ConvertTo-OrbitUtc $_) -and ($now - $t).TotalHours -lt 24 -and $t -le $now.AddMinutes(1) })
    $h.times = $times
    $lastT = ConvertTo-OrbitUtc $h['last_restart_at']
    if ($lastT -and ($now - $lastT).TotalMinutes -lt $script:DoctorHungGapMinutes -and $lastT -le $now) { return (New-DoctorResult 'waiting' "$($svc.Display) is hung again; restarted less than $($script:DoctorHungGapMinutes) minutes ago") }
    if ($times.Count -ge $script:DoctorHungDayCap) {
        $ev = ConvertTo-OrbitUtc $h['cap_event_at']
        if (-not $ev -or ($now - $ev).TotalHours -ge 24 -or $ev -gt $now) {
            $h.cap_event_at = Get-DoctorNowIso   # one alert a day, not one per run
            Add-DoctorEvent -Kind 'service_down' -What 'monitor' -Detail "$($svc.Display) hung again; restarted $($times.Count) times in 24 hours, the limit: left to Orbit's server"
        }
        return (New-DoctorResult 'reported' "$($svc.Display) keeps hanging: restarted $($times.Count) times in 24 hours (the limit); Orbit's server restarts it from now on")
    }
    return (Invoke-DoctorMonitorUnhang -State $svc -MonitorPid $mpid -MonitorStartUtc $start -Why "Running, but no collector ran for $mins minutes")
}

# ---------------------------------------------------------------- f. Orbit Remote (the MeshCentral agent)
function Get-DoctorMeshAgentCache {
    # The kept MeshCentral agent (cache\remote), checked again: its size and SHA-256, a Windows program, and for a
    # signed release the signature of release.json and the SHA-256 it names. @{ Ok; Exe; Why }.
    $dir = Join-Path (Get-OrbitReleaseCacheRoot) 'remote'
    $exe = Join-Path $dir 'orbit-meshagent.exe'
    $metaPath = Join-Path $dir 'meshagent.json'
    if (-not (Test-Path -LiteralPath $exe) -or -not (Test-Path -LiteralPath $metaPath)) { return @{ Ok = $false; Exe = $null; Why = 'no local copy of the MeshCentral agent' } }
    try {
        $meta = [IO.File]::ReadAllText($metaPath) | ConvertFrom-Json
        $bytes = [IO.File]::ReadAllBytes($exe)
        if ($bytes.Length -lt 2 -or $bytes[0] -ne 0x4D -or $bytes[1] -ne 0x5A) { throw 'it is not a Windows program' }
        $sha = Get-Sha256Hex $bytes
        if ($bytes.Length -ne [long](Get-Prop $meta 'size') -or $sha -ne [string](Get-Prop $meta 'sha256')) { throw 'it was changed since it was kept' }
        if ([string](Get-Prop $meta 'source') -eq 'release') {
            if (-not $script:DoctorCtx.Key) { throw 'the update key is damaged' }
            $rb = [IO.File]::ReadAllBytes((Join-Path $dir 'release.json')); $sb = [IO.File]::ReadAllBytes((Join-Path $dir 'release.sig'))
            if (-not (Test-OrbitSignature -Data $rb -SigBytes $sb -Key $script:DoctorCtx.Key)) { throw 'release.sig is not valid for the Orbit update key' }
            $rel = ConvertFrom-OrbitJsonBytes $rb
            if ([string](Get-Prop (Get-Prop (Get-Prop $rel 'installer') 'meshagent') 'sha256') -ne $sha) { throw 'it is not the program the signed release names' }
        }
        return @{ Ok = $true; Exe = $exe; Why = $null }
    } catch { return @{ Ok = $false; Exe = $null; Why = "the local copy of the MeshCentral agent is not usable: $($_.Exception.Message)" } }
}

function Test-DoctorMeshConnected {
    # The MeshCentral agent's connection: an established TCP connection to its server's address and port (the hosts
    # file names it; 127.0.0.1 through the outside door). Read from Windows' TCP table, no WMI. Tests replace it.
    param($Msh)
    $port = if ($Msh -and $Msh.ServerPort) { [int]$Msh.ServerPort } else { [int]$script:DoctorCtx.HttpsPort }
    $hostName = if ($Msh -and $Msh.ServerHost) { [string]$Msh.ServerHost } else { 'mesh.orbit' }
    $ips = @('127.0.0.1')
    try { $ips += @([Net.Dns]::GetHostAddresses($hostName) | Where-Object { $_.AddressFamily -eq 'InterNetwork' } | ForEach-Object { $_.ToString() }) } catch { }
    try {
        $conns = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpConnections()
        return (@($conns | Where-Object { [string]$_.State -eq 'Established' -and $_.RemoteEndPoint.Port -eq $port -and $ips -contains $_.RemoteEndPoint.Address.ToString() }).Count -gt 0)
    } catch { return $true }   # can't tell: never restart on a guess
}

function Invoke-DoctorCheckRemote {
    $inst = $script:DoctorCtx.Installed
    if ([bool](Get-Prop $inst 'skip_mesh')) { return (New-DoctorResult 'skipped' 'installed without remote control on purpose') }
    $m = $script:DoctorState.mesh
    $svc = Get-OrbitMeshServiceInfo
    if ($svc.State -eq 'missing') {
        $c = Get-DoctorMeshAgentCache
        if (-not $c.Ok) { return (New-DoctorResult 'failed' "Orbit Remote is not installed and can't be put back here: $($c.Why) (use Repair remote control on the dashboard)") }
        $code = Install-OrbitMeshAgentExe -Exe $c.Exe
        $run = Wait-OrbitMeshAgentRunning -Seconds 60
        if (-not $run.Running) {
            Add-DoctorEvent -Kind 'service_down' -What 'remote' -Detail "Orbit Remote was gone; reinstalled from the local copy (exit $code) but it does not run"
            return (New-DoctorResult 'failed' "Orbit Remote was gone; reinstalled from the local copy (exit $code) but its service does not run (an antivirus may block it)")
        }
        try { [void](Set-OrbitMeshNames) } catch { }
        Add-DoctorEvent -Kind 'service_restarted' -What 'remote' -Detail 'Orbit Remote was gone; reinstalled from the local copy and it runs'
        return (New-DoctorResult 'repaired' 'Orbit Remote was gone; reinstalled from the local copy and it runs')
    }
    $msh = Read-OrbitMeshSettings -Path $(if ($svc.Exe) { [IO.Path]::ChangeExtension([string]$svc.Exe, '.msh') } else { $null })
    if ($msh.ServerHost -and $msh.ServerHost -ne $script:OrbitMeshHost) { return (New-DoctorResult 'skipped' "the MeshCentral agent belongs to another server ($($msh.ServerHost))") }
    if ($svc.State -ne 'running') { $m.down_runs = 0; return (New-DoctorResult 'ok' "Orbit Remote is $($svc.State) (the watchdog starts a stopped one and reports a disabled one)") }
    if (Test-DoctorMeshConnected -Msh $msh) { $m.down_runs = 0; $m.heals = 0; $m.stuck = $false; return (New-DoctorResult 'ok' 'connected') }
    if ($script:DoctorCtx.OrbitReachable -ne $true) { $m.down_runs = 0; return (New-DoctorResult 'ok' 'not connected, but Orbit itself does not answer now: nothing to heal on this PC') }
    $m.down_runs = [int]$m.down_runs + 1
    if ($m.down_runs -lt 2) { return (New-DoctorResult 'waiting' 'Orbit Remote runs but is not connected; looked at again at the next run') }
    if ([int]$m.heals -ge $script:DoctorRemoteHeals) {
        $last = ConvertTo-OrbitUtc $m.last_heal_at
        if ($last -and ([datetime]::UtcNow - $last).TotalHours -lt 24) {
            $m.stuck = $true
            return (New-DoctorResult 'reported' 'Orbit Remote runs but has not connected to Orbit after 2 restarts; use Repair remote control on the dashboard')
        }
        $m.heals = 0   # a day later: try again
    }
    $ok = $false
    try { $ok = Restart-OrbitRemoteService } catch { }
    $m.heals = [int]$m.heals + 1; $m.down_runs = 0; $m.last_heal_at = Get-DoctorNowIso
    if (-not $ok) { return (New-DoctorResult 'failed' 'Orbit Remote is not connected and could not be restarted') }
    return (New-DoctorResult 'repaired' ("Orbit Remote ran but was not connected for 2 runs; restarted it (restart {0} of {1})" -f $m.heals, $script:DoctorRemoteHeals))
}

# ---------------------------------------------------------------- g. an install that was cut off
function Invoke-DoctorCheckInstall {
    $st = Read-UpdState
    $p = $st['pending']
    if (-not $p) { return (New-DoctorResult 'ok') }
    $pt = ConvertTo-OrbitStateTable $p
    $pv = [string]$pt['version']; $from = [string]$pt['from']
    $pStart = ConvertTo-OrbitUtc $pt['started_at']
    $cur = Get-InstalledVersion
    if ($cur -eq $pv) { return (New-DoctorResult 'ok' "the install of $pv has finished; the updater reports it") }
    if ($pt['rolled_back'] -and $cur -eq $from) {
        $st.Remove('pending'); Save-UpdState $st
        return (New-DoctorResult 'repaired' "the cut-off install of $pv is rolled back: $from runs again")
    }
    if ($pStart -and ([datetime]::UtcNow - $pStart).TotalMinutes -lt 2 -and $pStart -le [datetime]::UtcNow) { return (New-DoctorResult 'waiting' "the install of $pv started a moment ago") }
    $hold = Get-DoctorMarketHold
    if ($hold.Hold) { return (New-DoctorResult 'waiting' "the cut-off install of $pv waits: $($hold.Why)") }
    $tries = [int]$pt['resumes']
    $why = $null
    if ($tries -lt $script:DoctorResumeTries) {
        try {
            Start-DoctorInstall -Version $pv
            $pt['resumes'] = $tries + 1; $pt['started_at'] = Get-NowIso
            $st['pending'] = $pt; Save-UpdState $st
            return (New-DoctorResult 'repaired' ("the cut-off install of {0} is resumed from the local copy (try {1} of {2})" -f $pv, ($tries + 1), $script:DoctorResumeTries))
        } catch { $why = $_.Exception.Message }
    }
    if (-not $pt['rolled_back'] -and $from -and (Test-OrbitVersionText $from)) {
        try {
            Start-DoctorInstall -Version $from
            $pt['rolled_back'] = $true; $pt['started_at'] = Get-NowIso
            $st['pending'] = $pt; Save-UpdState $st
            return (New-DoctorResult 'repaired' "the cut-off install of $pv could not be finished$(if ($why) { " ($why)" }); rolling back to $from from the local copy")
        } catch { $why = $_.Exception.Message }
    }
    $st.Remove('pending'); Save-UpdState $st
    return (New-DoctorResult 'failed' "the cut-off install of $pv could not be finished or rolled back ($why); the updater tries the update again")
}

# ---------------------------------------------------------------- h. the clock and WMI
# Agent 0.7.9 (request 171, DESKTOP-FK0LGJE): a clock 3 minutes slow with Windows Time stopped made the server think
# the monitor was silent (Zabbix values carry the PC's time). The clock check now keeps the clock right:
#   1. Windows Time (W32Time) is there, not disabled and running: a disabled or a stopped one is set to Automatic and
#      started (Manual and running, the trigger start, is left as it is);
#   2. the skew is measured against the Orbit server: 3 quick HTTPS requests to /api/health (pinned CA), each the
#      server's Date header (+0.5 s: it has whole seconds) against the middle of its round trip; the median counts;
#   3. more than 60 s off: w32tm /resync /rediscover (Windows' own time sources; the Orbit VM is no NTP server, so
#      Windows' peers are never changed), measured again; still off (a trading-LAN PC has no internet): the clock is
#      set from the Orbit server's time, only when that time looks right (year 2026 or later, at least 2 samples within
#      5 s of each other, a move of 24 hours at most), at most once an hour, with the time before and after logged.
# orbit.doctor reports clock_skew_seconds (the last measure, positive = this PC is behind) and clock_fixed_at.
function Invoke-DoctorTimeResync {
    # w32tm /resync /rediscover (Windows Time finds its sources again and syncs now; without /soft the correction is
    # applied at once). @{ Code; Out }. Tests replace it.
    $psi = New-Object Diagnostics.ProcessStartInfo (Join-Path $env:SystemRoot 'System32\w32tm.exe'), '/resync /rediscover'
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $p = [Diagnostics.Process]::Start($psi)
    $o = $p.StandardOutput.ReadToEndAsync(); $e = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit(60000)) { try { $p.Kill() } catch { }; return @{ Code = -1; Out = 'w32tm did not finish in 60 s' } }
    [void]$o.Wait(2000); [void]$e.Wait(2000)
    return @{ Code = $p.ExitCode; Out = (([string]$o.Result + ' ' + [string]$e.Result) -replace '\s+', ' ').Trim() }
}

function Set-DoctorSystemClock {
    # Sets this PC's clock (as SYSTEM). $true when it was set. Tests replace it.
    param([datetime]$Utc)
    try { [void](Set-Date -Date $Utc.ToLocalTime() -ErrorAction Stop); return $true } catch { return $false }
}

function Repair-DoctorTimeService {
    # Windows Time must run: @{ Fixed; Failed; Note }.
    $s = Get-OrbitServiceState -Name 'W32Time'
    if (-not $s.Exists) { return @{ Fixed = $false; Failed = $true; Note = 'the Windows Time service (W32Time) is not installed' } }
    if ([string]$s.Status -eq 'Running' -and $s.StartType -ne 'disabled') { return @{ Fixed = $false; Failed = $false; Note = $null } }
    $found = "Windows Time was $($s.Status) ($($s.StartType))"
    if ($s.StartType -ne 'auto') {
        $r = Invoke-OrbitSc @('config', 'W32Time', 'start=', 'auto')
        if ($r.Code -ne 0) { return @{ Fixed = $false; Failed = $true; Note = "$found; sc.exe could not set it to Automatic ($($r.Code): $($r.Out))" } }
    }
    if (-not (Start-OrbitService -Name 'W32Time')) { return @{ Fixed = $false; Failed = $true; Note = "$found; set to Automatic but it does not start" } }
    return @{ Fixed = $true; Failed = $false; Note = "$found; set to Automatic and started" }
}

function Measure-DoctorClockSkew {
    # @{ Skew (s, the median; positive = the server is ahead); Spread; Samples; ServerYear } from -Count requests to
    # Orbit at -Ip, or $null when none answered with a time. Tests replace it.
    param([string]$Ip, [int]$Port = $script:DoctorCtx.HttpsPort, [int]$Count = 3)
    if (-not $Ip) { return $null }
    $sk = @(); $year = 0
    for ($i = 0; $i -lt $Count; $i++) {
        $t0 = [datetime]::UtcNow
        try { $a = Test-DoctorOrbitAt -Ip $Ip -Port $Port } catch { continue }
        $t1 = [datetime]::UtcNow
        if ([string]$a.Error -match 'NotTimeValid') { $script:DoctorCtx.TlsTimeInvalid = $true }
        if (-not $a.Date) { continue }
        $mid = $t0.AddTicks([long](($t1 - $t0).Ticks / 2))
        $sk += ($a.Date.AddMilliseconds(500) - $mid).TotalSeconds
        $year = $a.Date.Year
    }
    if ($sk.Count -eq 0) { return $null }
    $s = @($sk | Sort-Object)
    return @{ Skew = [Math]::Round([double]$s[[int][Math]::Floor($s.Count / 2)], 1); Spread = [Math]::Round([double]($s[-1] - $s[0]), 1); Samples = $s.Count; ServerYear = $year }
}

function Get-DoctorClockSkew {
    # The fallback when no fresh measure was possible: the server's answer in this run (hosts check), else the policy
    # engine's last measure (fresh within an hour); seconds, or $null.
    $c = $script:DoctorCtx
    if ($c.ServerDate) { return [int][Math]::Round(($c.ServerDate - $c.ServerDateAt).TotalSeconds) }
    try {
        $ps = [IO.File]::ReadAllText((Join-Path $DataDir 'policy\state.json')) | ConvertFrom-Json
        $f = ConvertTo-OrbitUtc (Get-Prop $ps 'fetched_at')
        $sk = Get-Prop $ps 'clock_skew_seconds'
        if ($f -and $null -ne $sk -and ([datetime]::UtcNow - $f).TotalMinutes -lt $script:DoctorPolicyFreshMinutes) { return [int]$sk }
    } catch { }
    return $null
}

function Invoke-DoctorCheckClock {
    $c = $script:DoctorState.clock
    $lim = $script:DoctorSkewSeconds
    $svc = Repair-DoctorTimeService
    $notes = @(); if ($svc.Note) { $notes += $svc.Note }
    $ip = $script:DoctorCtx.OrbitIp
    if (-not $ip) { try { $ip = Get-OrbitHostsIp -HostsFile $HostsFile } catch { } }
    $measure = { if ($ip -and $script:DoctorCtx.Ca) { Measure-DoctorClockSkew -Ip $ip } else { $null } }
    $note = { param($s) $c.skew = $s; $c.measured_at = Get-DoctorNowIso }
    $text = { param($t) (@($notes) + @($t) | Where-Object { $_ }) -join '; ' }
    $m = & $measure
    $skew = if ($m) { $m.Skew } else { Get-DoctorClockSkew }
    if ($null -eq $skew -and -not $script:DoctorCtx.TlsTimeInvalid) {
        if ($svc.Failed) { return (New-DoctorResult 'failed' (& $text 'no server time to compare with now')) }
        if ($svc.Fixed) { return (New-DoctorResult 'repaired' (& $text 'no server time to compare with now')) }
        return (New-DoctorResult 'skipped' 'no server time to compare with now')
    }
    if ($null -ne $skew) {
        & $note $skew
        if ([Math]::Abs($skew) -le $lim) {
            $t = "$skew s off the Orbit server"
            if ($svc.Failed) { return (New-DoctorResult 'failed' (& $text $t)) }
            if ($svc.Fixed) { return (New-DoctorResult 'repaired' (& $text $t)) }
            return (New-DoctorResult 'ok' $t)
        }
        $why = "this PC's clock was $skew s off the Orbit server's"
    } else { $why = "Orbit's certificate is not valid at this PC's time (the clock is far off)" }
    # 1. Windows' own time sources.
    $step = ''
    $r = Invoke-DoctorTimeResync
    if ($r.Code -eq 0) {
        $m2 = & $measure
        if (-not $m2 -and -not $m) {
            $c.fixed_at = Get-DoctorNowIso
            return (New-DoctorResult 'repaired' (& $text "$why$step; Windows Time synced the clock again (w32tm /resync)"))
        }
        if ($m2) {
            & $note $m2.Skew
            if ([Math]::Abs($m2.Skew) -le $lim) {
                $c.fixed_at = Get-DoctorNowIso
                return (New-DoctorResult 'repaired' (& $text "$why$step; Windows Time synced it (w32tm /resync), now $($m2.Skew) s off"))
            }
            $m = $m2
        }
        $step = '; w32tm /resync did not bring it right (no time source reachable?)'
    } else { $step = "; w32tm /resync failed ($($r.Code): $($r.Out))" }
    # 2. The Orbit server's time.
    if (-not $m) { return (New-DoctorResult 'failed' (& $text "$why$step; no fresh time from the Orbit server to set the clock from: check the PC's time source")) }
    if ($m.ServerYear -lt 2026 -or $m.Samples -lt 2 -or $m.Spread -ge 5 -or [Math]::Abs($m.Skew) -gt 86400) {
        return (New-DoctorResult 'failed' (& $text ("$why$step; the server's time does not look right (year {0}, {1} samples {2} s apart, {3} s off): the clock is left as it is" -f $m.ServerYear, $m.Samples, $m.Spread, $m.Skew)))
    }
    $last = ConvertTo-OrbitUtc $c['set_at']
    if ($last -and $last -le [datetime]::UtcNow.AddMinutes(5) -and ([datetime]::UtcNow - $last).TotalMinutes -lt 60) {
        return (New-DoctorResult 'failed' (& $text "$why$step; the clock was set from the Orbit server within the hour, not again"))
    }
    $before = [datetime]::UtcNow
    $target = $before.AddSeconds($m.Skew)
    $c.set_at = Get-DoctorNowIso
    $inv = [Globalization.CultureInfo]::InvariantCulture
    Write-DoctorLog ("clock: setting this PC's clock from the Orbit server's time: {0} -> {1} UTC ({2} s)" -f $before.ToString('yyyy-MM-dd HH:mm:ss', $inv), $target.ToString('yyyy-MM-dd HH:mm:ss', $inv), $m.Skew) 'WARN'
    if (-not (Set-DoctorSystemClock -Utc $target)) { return (New-DoctorResult 'failed' (& $text "$why$step; setting the clock from the Orbit server failed")) }
    $m3 = & $measure
    Write-DoctorLog ("clock: now {0} UTC; {1}" -f [datetime]::UtcNow.ToString('yyyy-MM-dd HH:mm:ss', $inv), $(if ($m3) { "$($m3.Skew) s off the Orbit server" } else { 'not measured again' }))
    if ($m3) {
        & $note $m3.Skew
        if ([Math]::Abs($m3.Skew) -gt $lim) { return (New-DoctorResult 'failed' (& $text "$why$step; set from the Orbit server's time, but still $($m3.Skew) s off")) }
    }
    $c.fixed_at = Get-DoctorNowIso
    return (New-DoctorResult 'repaired' (& $text ("$why$step; set from the Orbit server's time ({0} -> {1} UTC)" -f $before.ToString('HH:mm:ss', $inv), $target.ToString('HH:mm:ss', $inv))))
}
function Invoke-DoctorCheckWmi {
    $st = Read-UpdState
    $r = Invoke-OrbitWmiCheck -State $st -NowUtc ([datetime]::UtcNow)
    switch ($r) {
        'ok' { return (New-DoctorResult 'ok') }
        'stopped' { return (New-DoctorResult 'repaired' "WMI did not answer within $($script:WmiTimeoutSec) s; its provider processes were stopped (Windows starts a fresh one)") }
        default { return (New-DoctorResult 'waiting' 'WMI does not answer; it was reset within the hour') }
    }
}

# ---------------------------------------------------------------- the run
function Invoke-DoctorChecks {
    # Every check in order (or only -Only), each guarded: one that throws counts as failed and the others still run.
    # A check in back-off is skipped. An install that starts meanwhile stops the run.
    param([string[]]$Only, [switch]$IgnoreBackoff)
    $results = [ordered]@{}
    foreach ($c in $script:DoctorChecks) {
        if ($Only -and $Only -notcontains $c) { continue }
        if (-not $IgnoreBackoff -and (Test-DoctorBackoff -Check $c)) { $results[$c] = 'backoff'; continue }
        if (Test-OrbitInstallLockHeld) { Write-DoctorLog 'an Orbit install started: this run stops here'; break }
        $fn = 'Invoke-DoctorCheck' + ((@($c -split '_') | ForEach-Object { $_.Substring(0, 1).ToUpperInvariant() + $_.Substring(1) }) -join '')   # monitor_hung -> MonitorHung
        try { $r = & $fn } catch { $r = New-DoctorResult 'failed' "the check itself failed: $($_.Exception.Message)" }
        if (-not ($r -is [hashtable])) { $r = New-DoctorResult 'failed' 'the check gave no result' }
        Set-DoctorOutcome -Check $c -Result $r
        $results[$c] = [string]$r.Status
        if ($r.Status -in @('repaired', 'failed', 'reported')) {
            Write-DoctorLog ("{0}: {1}: {2}" -f $c, $r.Status, $r.Detail) $(if ($r.Status -eq 'failed') { 'WARN' } else { 'INFO' })
        }
    }
    if ($script:DoctorCtx.Events.Count -and (Get-Command Add-OrbitWatchdogEvents -ErrorAction SilentlyContinue)) {
        Add-OrbitWatchdogEvents -DataDir $DataDir -Events @($script:DoctorCtx.Events)
    }
    return $results
}

function Get-DoctorSummary {
    # One word for the run: repaired | failed | reported | ok.
    param($Results)
    $v = @($Results.Values)
    foreach ($w in @('failed', 'repaired', 'reported')) { if ($v -contains $w) { return $w } }
    return 'ok'
}
