#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit Live: tells the Orbit server at once when something changes on this PC (USB, sign-ins, in use / away).

.DESCRIPTION
    Runs as SYSTEM from the scheduled task "\Orbit\Orbit Live" (at start-up, and every 5 minutes it is started again
    when it is not running). Windows PowerShell 5.1, no modules. It waits for Windows events and uses nearly no CPU
    (docs/live-updates.md):
      - USB devices and drives: WMI Win32_DeviceChangeEvent (arrival, removal) and Win32_VolumeChangeEvent. These are
        event notifications, not polling queries (no WITHIN). On a change it runs collectors\usb.ps1 -KeepPending at
        once (the same collector Zabbix runs every minute) and sends its new USB events with the push.
      - Sign-in, sign-out, disconnect, reconnect: the TerminalServices-LocalSessionManager/Operational log (events 21,
        23, 24, 25), through an event log watcher.
      - In use / away: the files the session helper writes to C:\ProgramData\Orbit\idle\ every 30 s. A push only when a
        session appears or goes, or crosses 5 minutes without input (not for every file write).
    A push is POST <dashboard>/api/agent/push {device_key, kinds, at, usb?} over the updater's channel: HTTPS pinned to
    the Orbit root CA (C:\Program Files\Orbit\orbit-root-ca.crt, thumbprint in installed.json), the header
    "Authorization: Orbit-Agent <update identity>" (update-id.txt), no proxy, no redirects, 3 s timeout. The TLS
    pinning code is the updater's own C# helper, read from updater.ps1 next to this file (one copy of it).
    At most one push per kind every 5 s; changes in between go together in the next one. A failed push is not
    repeated: the same data still reaches Orbit through Zabbix (USB events stay pending in the collector's state for
    exactly that), so the dashboard only falls back to its normal speed. After a refused push (401/403/404/409) it
    waits 10 minutes, after 429 the server's Retry-After, after a network error 30 s.
    A watchdog every minute re-creates a subscription that broke, and ends the script when its own file changed (an
    update) or after 12 hours; the task starts it again within 5 minutes. One copy at a time (live.lock).
    T1b: when the push answer says update_waiting, it starts the task "Orbit Agent Update" at once (at most every 10
    minutes), and every 2 minutes the session guard (SessionGuard.ps1) starts the PC Helper and the session helper again
    in signed-in sessions where they are no longer running.
    T12: every minute the service watchdog (ServiceGuard.ps1) starts Orbit's services again when someone stopped them,
    and sends what happened (and every PC Helper restart) to <dashboard>/api/agent/watchdog for the Alerts tab.
    Log: C:\ProgramData\Orbit\live.log (512 KB, one old copy).

.PARAMETER NoRun
    Tests: load the functions only.
.PARAMETER ProgramDir
    Default C:\Program Files\Orbit. Only for tests.
.PARAMETER DataDir
    Default C:\ProgramData\Orbit. Only for tests.
#>
[CmdletBinding()]
param(
    [string]$ProgramDir,
    [string]$DataDir,
    [ValidateRange(1, 60)][int]$TickSeconds = 10,
    [ValidateRange(1, 300)][int]$MinGapSeconds = 5,
    [ValidateRange(1, 1440)][int]$MaxMinutes = 720,
    [switch]$NoRun
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

if (-not $ProgramDir) { $ProgramDir = Join-Path $env:ProgramFiles 'Orbit' }
if (-not $DataDir) { $DataDir = Join-Path $env:ProgramData 'Orbit' }
else { $env:ORBIT_DATA_DIR = $DataDir }   # OrbitCommon's compile cache and the USB collector follow the data folder

. (Join-Path (Split-Path -Parent $PSScriptRoot) 'collectors\OrbitCommon.ps1')

$script:CollectorsDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'collectors'
$script:LogFile = Join-Path $DataDir 'live.log'
$script:IdleDir = Join-Path $DataDir 'idle'
$script:PushPath = '/api/agent/push'
$script:PushKinds = @('usb', 'sessions', 'idle')
$script:PushTimeoutMs = 3000
$script:MaxPushBytes = 60KB          # the server takes 64 KB
$script:MaxPushEvents = 25           # the newest; older ones come through Zabbix
$script:AwaySeconds = 300            # "away" after 5 minutes without keyboard or mouse input
$script:IdleCheckSeconds = 15        # the idle files are read at most this often
$script:RefusedWaitMinutes = 10
$script:FailWaitSeconds = 30
$script:UsbTimeoutMs = 30000
$script:PowerShellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$script:SessionLog = 'Microsoft-Windows-TerminalServices-LocalSessionManager/Operational'
$script:Src = @{
    Device  = 'OrbitLive.Device'
    Volume  = 'OrbitLive.Volume'
    Session = 'OrbitLive.Session'
    Idle    = @('OrbitLive.Idle.Changed', 'OrbitLive.Idle.Created', 'OrbitLive.Idle.Deleted', 'OrbitLive.Idle.Renamed')
}
$script:PushBlockedUntil = [datetime]::MinValue
$script:LastLogged = @{}
$script:SessionWatcher = $null
$script:IdleWatcher = $null
# Tests replace these: $script:Sender = { param($Url, $Auth, [byte[]]$Body) @{ Status; Error; RetryAfter } } and
# $script:UsbRunner = { <the collector's JSON text> }.
$script:Sender = $null
$script:UsbRunner = $null

# ---------------------------------------------------------------- log
function Write-LiveLog {
    param([string]$Message, [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    try {
        if (-not (Test-Path -LiteralPath $DataDir)) { return }
        if ((Test-Path -LiteralPath $script:LogFile) -and (Get-Item -LiteralPath $script:LogFile).Length -gt 512KB) {
            Move-Item -LiteralPath $script:LogFile -Destination ($script:LogFile + '.1') -Force
        }
        Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8
    } catch { }
}

function Write-LiveLogOnce {
    # The same problem is logged once per -Minutes (a PC that can't reach Orbit for a day writes a few lines, not thousands).
    param([string]$Key, [string]$Message, [string]$Level = 'WARN', [int]$Minutes = 60)
    $now = [datetime]::UtcNow
    if ($script:LastLogged.ContainsKey($Key) -and ($now - $script:LastLogged[$Key]).TotalMinutes -lt $Minutes) { return }
    $script:LastLogged[$Key] = $now
    Write-LiveLog $Message $Level
}

# ---------------------------------------------------------------- the channel (the updater's: pinned CA + update identity)
function Get-OrbitHttpHelperSource {
    # The pinned-CA HTTPS client is the updater's own C# helper (one copy of the TLS pinning code), read from updater.ps1
    # next to this file with the PowerShell parser; nothing in that file is run here.
    $p = Join-Path $PSScriptRoot 'updater.ps1'
    if (-not (Test-Path -LiteralPath $p)) { throw "no updater.ps1 next to OrbitLive.ps1 ($p)" }
    $tokens = $null; $errs = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile($p, [ref]$tokens, [ref]$errs)
    $a = $ast.Find({ param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -ieq '$script:HelperSource' }, $true)
    if (-not $a) { throw 'updater.ps1 has no HTTPS helper' }
    $v = $a.Right.Find({ param($n) $n -is [Management.Automation.Language.StringConstantExpressionAst] }, $true)
    if (-not $v -or $v.Value -notmatch 'class UpdateHttp') { throw "updater.ps1's HTTPS helper was not found" }
    return $v.Value
}

function Get-LiveChannel {
    # installed.json + the pinned CA + the update identity -> @{ Ok; Url; Key; Auth; Ca; Error }. Read for every push
    # (a few small files): a new identity (copied PC repair) or a new server address is used at once.
    $fail = { param($why) return @{ Ok = $false; Error = $why } }
    $inst = $null
    try { $inst = [IO.File]::ReadAllText((Join-Path $DataDir 'installed.json')) | ConvertFrom-Json } catch { return (& $fail 'no installed.json') }
    $get = { param($n) $p = $inst.PSObject.Properties[$n]; if ($p) { [string]$p.Value } else { '' } }
    $key = & $get 'device_key'
    if (-not $key) { $meta = & $get 'host_metadata'; if ($meta -match '(^|;)key=([^;]+)') { $key = $Matches[2] } }
    if (-not $key) { return (& $fail 'installed.json has no device_key') }
    $base = & $get 'dashboard'
    if ($base -notmatch '^https://[A-Za-z0-9.-]+(:\d{1,5})?$') { return (& $fail "installed.json: bad dashboard address '$base'") }
    $caPath = Join-Path $ProgramDir 'orbit-root-ca.crt'
    if (-not (Test-Path -LiteralPath $caPath)) { return (& $fail "no pinned Orbit root CA ($caPath)") }
    $ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $caPath
    $pin = & $get 'ca_thumbprint'
    if ($pin -and $pin -ne $ca.Thumbprint) { return (& $fail "pinned CA file does not match installed.json ($pin)") }
    $idFile = Join-Path $DataDir 'update-id.txt'
    if (-not (Test-Path -LiteralPath $idFile)) { return (& $fail 'no update identity yet (update-id.txt; the updater creates it)') }
    $identity = ([IO.File]::ReadAllText($idFile)).Trim()
    if ($identity -notmatch '^[0-9a-f]{64}$') { return (& $fail 'update-id.txt is damaged') }
    return @{ Ok = $true; Url = $base + $script:PushPath; Base = $base; Key = $key; Auth = "Orbit-Agent $identity"; Ca = $ca; Error = $null }
}

function New-LivePushBody {
    # -> UTF-8 JSON bytes: {device_key, kinds, at, usb?: {events}}. At most MaxPushEvents events (the newest) and
    # MaxPushBytes; what does not fit still comes through Zabbix.
    param([string]$DeviceKey, [string[]]$Kinds, [object[]]$UsbEvents = @(), [datetime]$NowUtc = [datetime]::UtcNow)
    $kinds = @($Kinds | Where-Object { $script:PushKinds -contains $_ } | Select-Object -Unique)
    $events = @($UsbEvents | Where-Object { $null -ne $_ } | Select-Object -Last $script:MaxPushEvents)
    $enc = New-Object Text.UTF8Encoding($false)
    while ($true) {
        $body = [ordered]@{ device_key = $DeviceKey; kinds = $kinds; at = (ConvertTo-OrbitIso $NowUtc) }
        if ($kinds -contains 'usb' -and $events.Count -gt 0) { $body.usb = [ordered]@{ events = $events } }
        $bytes = $enc.GetBytes((ConvertTo-Json -InputObject $body -Depth 8 -Compress))
        if ($bytes.Length -le $script:MaxPushBytes -or $events.Count -eq 0) { return , $bytes }
        $events = @($events | Select-Object -Last ([math]::Floor($events.Count / 2)))
    }
}

function Send-LivePush {
    param([byte[]]$Body, [hashtable]$Channel)
    if ($script:Sender) { return (& $script:Sender $Channel.Url $Channel.Auth $Body) }
    Import-OrbitType -Name 'OrbitAgent.UpdateHttp' -Source (Get-OrbitHttpHelperSource)
    [OrbitAgent.UpdateHttp]::PinnedCa = $Channel.Ca
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $r = [OrbitAgent.UpdateHttp]::Send('POST', $Channel.Url, $Channel.Auth, $Body, 64KB, $script:PushTimeoutMs)
    return @{ Status = $r.Status; Error = $r.Error; RetryAfter = $r.RetryAfter; Body = $r.Body }
}

# ---------------------------------------------------------------- T1b: "check now" and the session guard
# The push answer says update_waiting=true when a rollout offers this PC another version (Orbit 0.4.x+): Orbit Live then
# starts the SYSTEM task "Orbit Agent Update" at once instead of waiting up to 15 minutes; at most once per 10 minutes.
$script:UpdateTaskPath = '\Orbit\'
$script:UpdateTaskName = 'Orbit Agent Update'
$script:UpdateStartGapMinutes = 10
$script:LastUpdateStart = [datetime]::MinValue
$script:UpdateStarter = $null   # tests: { } instead of Start-ScheduledTask
$script:GuardEveryMinutes = 2
$script:NextGuard = [datetime]::MinValue
$script:SessionGuardFile = Join-Path $PSScriptRoot 'SessionGuard.ps1'
if (Test-Path -LiteralPath $script:SessionGuardFile) { . $script:SessionGuardFile }

function Test-LiveUpdateWaiting {
    # The push answer's update_waiting (a JSON body as bytes); $false for anything else.
    param($Body)
    if ($null -eq $Body -or $Body.Length -eq 0) { return $false }
    try {
        $o = (New-Object Text.UTF8Encoding($false)).GetString([byte[]]$Body) | ConvertFrom-Json
        $p = $o.PSObject.Properties['update_waiting']
        return [bool]($p -and $p.Value -eq $true)
    } catch { return $false }
}

function Start-LiveUpdateCheck {
    # Starts "\Orbit\Orbit Agent Update" now (its own lock keeps one run at a time). Returns started | throttled | failed.
    param([datetime]$NowUtc = [datetime]::UtcNow)
    if (($NowUtc - $script:LastUpdateStart).TotalMinutes -lt $script:UpdateStartGapMinutes) { return 'throttled' }
    $script:LastUpdateStart = $NowUtc
    try {
        if ($script:UpdateStarter) { [void](& $script:UpdateStarter) }
        else { Start-ScheduledTask -TaskPath $script:UpdateTaskPath -TaskName $script:UpdateTaskName -ErrorAction Stop }
        Write-LiveLog 'Orbit says an agent update waits for this PC: started the task "Orbit Agent Update" now'
        return 'started'
    } catch {
        Write-LiveLogOnce 'update-start' "could not start the task ""Orbit Agent Update"": $($_.Exception.Message) (it runs on its own within 15 minutes)"
        return 'failed'
    }
}

function Invoke-LiveSessionGuard {
    # Every -GuardEveryMinutes: the PC Helper and the session helper start again where they died (SessionGuard.ps1).
    param([datetime]$NowUtc = [datetime]::UtcNow)
    if ($NowUtc -lt $script:NextGuard) { return $null }
    $script:NextGuard = $NowUtc.AddMinutes($script:GuardEveryMinutes)
    if (-not (Get-Command Invoke-OrbitSessionGuard -ErrorAction SilentlyContinue)) { return $null }
    $r = Invoke-OrbitSessionGuard -ProgramDir $ProgramDir -DataDir $DataDir -NowUtc $NowUtc
    foreach ($l in @($r.Lines)) { Write-LiveLog $l }
    # ---- T12: every start is reported to Orbit (the Alerts tab shows a user who keeps ending it) ----
    if (@($r.Started).Count -and (Get-Command Add-OrbitWatchdogEvents -ErrorAction SilentlyContinue)) {
        $ev = @($r.Started | ForEach-Object { New-OrbitWatchdogEvent -Kind 'app_restarted' -What $_.Kind -AtUtc $NowUtc -User $_.User -Count $_.Count })
        Add-OrbitWatchdogEvents -DataDir $DataDir -Events $ev
    }
    return $r
}

# ---------------------------------------------------------------- T12: the service watchdog (every minute)
$script:ServiceGuardFile = Join-Path $PSScriptRoot 'ServiceGuard.ps1'
if (Test-Path -LiteralPath $script:ServiceGuardFile) { . $script:ServiceGuardFile }
$script:WatchdogPath = '/api/agent/watchdog'
$script:WatchdogSender = $null   # tests: { param($Url, $Auth, [byte[]]$Body) -> HTTP status }

function Send-LiveWatchdog {
    # POST <dashboard>/api/agent/watchdog over the push channel. Returns the HTTP status (0 = no answer).
    param([byte[]]$Body)
    $ch = Get-LiveChannel
    if (-not $ch.Ok) { return 0 }
    $url = $ch.Base + $script:WatchdogPath
    if ($script:WatchdogSender) { return [int](& $script:WatchdogSender $url $ch.Auth $Body) }
    Import-OrbitType -Name 'OrbitAgent.UpdateHttp' -Source (Get-OrbitHttpHelperSource)
    [OrbitAgent.UpdateHttp]::PinnedCa = $ch.Ca
    $r = [OrbitAgent.UpdateHttp]::Send('POST', $url, $ch.Auth, $Body, 64KB, 10000)
    if ($r.Error) { return 0 }
    return [int]$r.Status
}

function Invoke-LiveServiceGuard {
    # Every minute: Orbit's services start again when stopped (ServiceGuard.ps1), then the queued events go to Orbit.
    param([datetime]$NowUtc = [datetime]::UtcNow)
    if (-not (Get-Command Invoke-OrbitServiceGuard -ErrorAction SilentlyContinue)) { return $null }
    $g = Invoke-OrbitServiceGuard -DataDir $DataDir -NowUtc $NowUtc
    foreach ($l in @($g.Lines)) { Write-LiveLog $l 'WARN' }
    $ch = Get-LiveChannel
    if (-not $ch.Ok) { return $g }
    $s = Send-OrbitWatchdogQueue -DataDir $DataDir -DeviceKey $ch.Key -Send { param([byte[]]$Body) Send-LiveWatchdog -Body $Body }
    if ($s -eq 'failed') { Write-LiveLogOnce 'watchdog-send' 'watchdog: Orbit did not take the queued events; they are sent again later' }
    return $g
}
# ---- end T12 ----

function Invoke-LivePush {
    # One push. Never throws, never retries. Returns sent | blocked | no_channel | throttled | refused | failed.
    param([string[]]$Kinds, [object[]]$UsbEvents = @(), [datetime]$NowUtc = [datetime]::UtcNow)
    if ($NowUtc -lt $script:PushBlockedUntil) { return 'blocked' }
    try {
        $ch = Get-LiveChannel
        if (-not $ch.Ok) {
            Write-LiveLogOnce 'channel' "push skipped: $($ch.Error)"
            $script:PushBlockedUntil = $NowUtc.AddMinutes($script:RefusedWaitMinutes)
            return 'no_channel'
        }
        $bytes = New-LivePushBody -DeviceKey $ch.Key -Kinds $Kinds -UsbEvents $UsbEvents -NowUtc $NowUtc
        $r = Send-LivePush -Body $bytes -Channel $ch
    } catch { $r = @{ Status = 0; Error = $_.Exception.Message; RetryAfter = $null } }
    if (-not $r.Error -and $r.Status -eq 200) {
        if ($r.ContainsKey('Body') -and (Test-LiveUpdateWaiting $r.Body)) { [void](Start-LiveUpdateCheck -NowUtc $NowUtc) }
        return 'sent'
    }
    if ($r.Status -eq 429) {
        $wait = 60; $ra = 0
        if ([int]::TryParse([string]$r.RetryAfter, [ref]$ra) -and $ra -gt 0) { $wait = [math]::Min($ra, 3600) }
        $script:PushBlockedUntil = $NowUtc.AddSeconds($wait)
        Write-LiveLogOnce 'throttled' "the server asks to wait $wait s (too many pushes)"
        return 'throttled'
    }
    if (@(401, 403, 404, 409) -contains [int]$r.Status) {
        $script:PushBlockedUntil = $NowUtc.AddMinutes($script:RefusedWaitMinutes)
        Write-LiveLogOnce 'refused' "the server refused the push (HTTP $($r.Status)); trying again in $($script:RefusedWaitMinutes) minutes"
        return 'refused'
    }
    $script:PushBlockedUntil = $NowUtc.AddSeconds($script:FailWaitSeconds)
    Write-LiveLogOnce 'failed' "push failed: $(if ($r.Error) { $r.Error } else { "HTTP $($r.Status)" }) (the data still comes through Zabbix)"
    return 'failed'
}

# ---------------------------------------------------------------- what changed (pure)
function Get-LiveReadyKinds {
    # The changed kinds whose last push is at least -GapSeconds old, and the seconds until the next waiting one may go.
    param([hashtable]$Dirty, [hashtable]$LastSent, [datetime]$NowUtc, [int]$GapSeconds)
    $ready = @(); $wait = 0
    foreach ($k in $script:PushKinds) {
        if (-not $Dirty[$k]) { continue }
        $left = 0
        if ($LastSent.ContainsKey($k) -and $null -ne $LastSent[$k]) { $left = $GapSeconds - ($NowUtc - $LastSent[$k]).TotalSeconds }
        if ($left -le 0) { $ready += $k }
        else {
            $s = [int][math]::Ceiling($left)
            if ($wait -eq 0 -or $s -lt $wait) { $wait = $s }
        }
    }
    return @{ Ready = $ready; WaitSeconds = $wait }
}

function Get-LiveIdleState {
    # The session helper's files -> @{ "<session id>" = "<user>|in_use" or "<user>|away" }.
    param([hashtable]$Files, [datetime]$NowUtc, [int]$AwaySeconds = $script:AwaySeconds)
    $out = @{}
    foreach ($sid in @($Files.Keys)) {
        $o = $Files[$sid]
        $idle = $null
        try {
            $li = [datetime]::Parse([string]$o.last_input_at, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal)
            $idle = ($NowUtc - $li).TotalSeconds
        } catch { }
        $state = if ($null -ne $idle -and $idle -lt $AwaySeconds) { 'in_use' } else { 'away' }
        $out[[string]$sid] = '{0}|{1}' -f ([string]$o.user).ToLowerInvariant(), $state
    }
    return $out
}

function Test-LiveIdleChanged {
    # $true when a session appeared or went, or one crossed in use <-> away. The first look only remembers.
    param($Before, [hashtable]$After)
    if ($null -eq $Before) { return $false }
    if ($Before.Count -ne $After.Count) { return $true }
    foreach ($k in $After.Keys) { if (-not $Before.ContainsKey($k) -or $Before[$k] -ne $After[$k]) { return $true } }
    return $false
}

function ConvertFrom-LiveUsbOutput {
    # The USB collector's JSON -> its USB events, one by one on the pipeline (callers collect them with @(...)); nothing
    # for an error, "busy" or anything odd.
    param([string]$Text)
    if (-not $Text -or -not $Text.Trim()) { return }
    try { $j = $Text | ConvertFrom-Json } catch { return }
    if ($null -eq $j -or -not $j.PSObject.Properties['events'] -or $null -eq $j.events) { return }
    return @($j.events | Where-Object { $null -ne $_ -and $_.PSObject.Properties['kind'] -and ([string]$_.kind) -like 'usb_*' -and $_.PSObject.Properties['key'] })
}

# ---------------------------------------------------------------- Windows (I/O)
function Invoke-LiveUsbCollect {
    # collectors\usb.ps1 -KeepPending -NoSetup as a child process (exactly the Zabbix item's code; its events stay pending
    # for the next Zabbix run as well) -> its USB events.
    if ($script:UsbRunner) { return (ConvertFrom-LiveUsbOutput ([string](& $script:UsbRunner))) }
    $usb = Join-Path $script:CollectorsDir 'usb.ps1'
    if (-not (Test-Path -LiteralPath $usb)) { return }
    $psi = New-Object Diagnostics.ProcessStartInfo $script:PowerShellExe, ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -KeepPending -NoSetup' -f $usb)
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $p = [Diagnostics.Process]::Start($psi)
    try { $p.PriorityClass = [Diagnostics.ProcessPriorityClass]::BelowNormal } catch { }
    $o = $p.StandardOutput.ReadToEndAsync(); $e = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($script:UsbTimeoutMs)) {
        try { $p.Kill() } catch { }
        Write-LiveLogOnce 'usb-timeout' 'the USB collector did not finish in 30 s; the Zabbix run reports the change'
        return
    }
    [void]$o.Wait(2000); [void]$e.Wait(2000)
    return (ConvertFrom-LiveUsbOutput ([string]$o.Result))
}

function Test-LiveSubscribed { param([string]$Source) return (@(Get-EventSubscriber | Where-Object { $_.SourceIdentifier -eq $Source }).Count -gt 0) }

function Register-LiveWatchers {
    # Each watcher on its own: one that can't start (no session log on some editions, no idle folder yet) never stops the
    # others, and the watchdog tries it again a minute later.
    foreach ($w in @(@{ Src = $script:Src.Device; Q = 'SELECT * FROM Win32_DeviceChangeEvent WHERE EventType = 2 OR EventType = 3' },
            @{ Src = $script:Src.Volume; Q = 'SELECT * FROM Win32_VolumeChangeEvent WHERE EventType = 2 OR EventType = 3' })) {
        if (Test-LiveSubscribed $w.Src) { continue }
        try { Register-CimIndicationEvent -Namespace 'root/cimv2' -Query $w.Q -SourceIdentifier $w.Src -ErrorAction Stop | Out-Null }
        catch { Write-LiveLogOnce "sub-$($w.Src)" "cannot watch $($w.Src): $($_.Exception.Message)" }
    }
    if (-not (Test-LiveSubscribed $script:Src.Session)) {
        try {
            if ($script:SessionWatcher) { try { $script:SessionWatcher.Dispose() } catch { } }
            $q = New-Object Diagnostics.Eventing.Reader.EventLogQuery($script:SessionLog, [Diagnostics.Eventing.Reader.PathType]::LogName,
                '*[System[(EventID=21 or EventID=23 or EventID=24 or EventID=25)]]')
            $script:SessionWatcher = New-Object Diagnostics.Eventing.Reader.EventLogWatcher($q)
            Register-ObjectEvent -InputObject $script:SessionWatcher -EventName EventRecordWritten -SourceIdentifier $script:Src.Session | Out-Null
            $script:SessionWatcher.Enabled = $true
        } catch { Write-LiveLogOnce 'sub-session' "cannot watch sign-ins: $($_.Exception.Message)" }
    }
    $idleOk = $true
    foreach ($s in $script:Src.Idle) { if (-not (Test-LiveSubscribed $s)) { $idleOk = $false } }
    if (-not $idleOk -and (Test-Path -LiteralPath $script:IdleDir)) {
        try {
            foreach ($s in $script:Src.Idle) { try { Unregister-Event -SourceIdentifier $s -ErrorAction Stop } catch { } }
            if ($script:IdleWatcher) { try { $script:IdleWatcher.Dispose() } catch { } }
            $fw = New-Object IO.FileSystemWatcher($script:IdleDir, '*.json')
            $fw.NotifyFilter = [IO.NotifyFilters]'FileName, LastWrite'
            $fw.IncludeSubdirectories = $false
            $script:IdleWatcher = $fw
            foreach ($n in 'Changed', 'Created', 'Deleted', 'Renamed') {
                Register-ObjectEvent -InputObject $fw -EventName $n -SourceIdentifier "OrbitLive.Idle.$n" | Out-Null
            }
            $fw.EnableRaisingEvents = $true
        } catch { Write-LiveLogOnce 'sub-idle' "cannot watch the idle folder: $($_.Exception.Message)" }
    }
}

function Unregister-LiveWatchers {
    foreach ($s in @($script:Src.Device, $script:Src.Volume, $script:Src.Session) + $script:Src.Idle) {
        try { Unregister-Event -SourceIdentifier $s -ErrorAction Stop } catch { }
    }
    foreach ($w in @($script:SessionWatcher, $script:IdleWatcher)) { if ($w) { try { $w.Dispose() } catch { } } }
    $script:SessionWatcher = $null; $script:IdleWatcher = $null
    Get-Event -ErrorAction SilentlyContinue | Remove-Event -ErrorAction SilentlyContinue
}

function Receive-LiveEvents {
    # Takes every queued event off the queue -> @{ usb; sessions; idle } (what was hit).
    $hit = @{ usb = $false; sessions = $false; idle = $false }
    foreach ($ev in @(Get-Event -ErrorAction SilentlyContinue)) {
        $s = [string]$ev.SourceIdentifier
        if ($s -eq $script:Src.Device -or $s -eq $script:Src.Volume) { $hit.usb = $true }
        elseif ($s -eq $script:Src.Session) { $hit.sessions = $true }
        elseif ($s -like 'OrbitLive.Idle.*') { $hit.idle = $true }
        try { Remove-Event -EventIdentifier $ev.EventIdentifier -ErrorAction Stop } catch { }
    }
    return $hit
}

# ---------------------------------------------------------------- the loop
function Invoke-LiveStep {
    # One round after the wait: what changed -> at most one push. $State: Dirty, LastSent, IdlePrev, IdleCheckAt, IdleDirty.
    # -Hits: what Receive-LiveEvents saw. Returns the push result, or $null when nothing was sent.
    param([hashtable]$State, [hashtable]$Hits, [datetime]$NowUtc, [scriptblock]$ReadIdle)
    if ($Hits.usb) { $State.Dirty.usb = $true }
    if ($Hits.sessions) { $State.Dirty.sessions = $true; $State.IdleDirty = $true }
    if ($Hits.idle) { $State.IdleDirty = $true }
    if ($State.IdleDirty -and ($NowUtc - $State.IdleCheckAt).TotalSeconds -ge $script:IdleCheckSeconds) {
        $State.IdleCheckAt = $NowUtc; $State.IdleDirty = $false
        $cur = Get-LiveIdleState -Files (& $ReadIdle) -NowUtc $NowUtc
        if (Test-LiveIdleChanged $State.IdlePrev $cur) { $State.Dirty.idle = $true }
        $State.IdlePrev = $cur
    }
    $r = Get-LiveReadyKinds -Dirty $State.Dirty -LastSent $State.LastSent -NowUtc $NowUtc -GapSeconds $MinGapSeconds
    $State.WaitSeconds = $r.WaitSeconds
    if (@($r.Ready).Count -eq 0) { return $null }
    $kinds = @($r.Ready)
    $events = @()
    foreach ($k in $kinds) { $State.Dirty[$k] = $false; $State.LastSent[$k] = $NowUtc }
    if ($kinds -contains 'usb') {
        $events = @(Invoke-LiveUsbCollect)
        # Nothing new (another kind of device, or the minute's Zabbix run took it a moment earlier with nothing left).
        if ($events.Count -eq 0) { $kinds = @($kinds | Where-Object { $_ -ne 'usb' }) }
    }
    if ($kinds.Count -eq 0) { return $null }
    return (Invoke-LivePush -Kinds $kinds -UsbEvents $events -NowUtc $NowUtc)
}

function New-LiveState {
    return @{ Dirty = @{ usb = $false; sessions = $false; idle = $false }; LastSent = @{}; IdlePrev = $null
        IdleCheckAt = [datetime]::MinValue; IdleDirty = $true; WaitSeconds = 0 }
}

function Invoke-OrbitLive {
    if (-not (Test-Path -LiteralPath $DataDir)) { Write-Host "No Orbit data folder ($DataDir); nothing to do."; return 0 }
    # One copy at a time. A lock file in the admin-only data folder (a named mutex could be squatted by any user).
    try { $lock = [IO.File]::Open((Join-Path $DataDir 'live.lock'), 'OpenOrCreate', 'ReadWrite', 'None') }
    catch { return 0 }
    try {
        $self = Get-Item -LiteralPath $PSCommandPath
        $stamp = $self.LastWriteTimeUtc
        $started = [datetime]::UtcNow
        Write-LiveLog "Orbit Live $script:OrbitVersion started"
        $st = New-LiveState
        $readIdle = { Read-OrbitHelperFiles -IdleDir $script:IdleDir -MaxAgeSeconds 180 }
        $nextWatchdog = [datetime]::MinValue
        while ($true) {
            $now = [datetime]::UtcNow
            if ($now -ge $nextWatchdog) {
                Register-LiveWatchers
                $nextWatchdog = $now.AddSeconds(60)
                $st.IdleDirty = $true   # also notices "away" when the helper stopped writing
                try { if ((Get-Item -LiteralPath $PSCommandPath).LastWriteTimeUtc -ne $stamp) { Write-LiveLog 'updated: this copy ends, the task starts the new one'; break } } catch { }
                if (($now - $started).TotalMinutes -ge $MaxMinutes) { Write-LiveLog 'restarting (every 12 hours)'; break }
                try { [void](Invoke-LiveSessionGuard -NowUtc $now) } catch { Write-LiveLogOnce 'guard' "session guard failed: $($_.Exception.Message)" 'ERROR' }
                try { [void](Invoke-LiveServiceGuard -NowUtc $now) } catch { Write-LiveLogOnce 'svcguard' "service watchdog failed: $($_.Exception.Message)" 'ERROR' }
            }
            $wait = $TickSeconds
            if ($st.WaitSeconds -gt 0) { $wait = [math]::Max(1, [math]::Min($wait, $st.WaitSeconds)) }
            [void](Wait-Event -Timeout $wait)
            $hits = Receive-LiveEvents
            if ($hits.usb) {
                # One plug fires several events, and the drive letter comes a moment later: let them settle.
                Start-Sleep -Milliseconds 1500
                $more = Receive-LiveEvents
                foreach ($k in 'sessions', 'idle') { if ($more[$k]) { $hits[$k] = $true } }
            }
            try { [void](Invoke-LiveStep -State $st -Hits $hits -NowUtc ([datetime]::UtcNow) -ReadIdle $readIdle) }
            catch { Write-LiveLogOnce 'step' "step failed: $($_.Exception.Message)" 'ERROR' }
        }
    } finally {
        Unregister-LiveWatchers
        $lock.Dispose()
    }
    return 0
}

if (-not $NoRun) { exit (Invoke-OrbitLive) }
