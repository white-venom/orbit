# OrbitCommon.ps1 - shared helpers for Orbit collectors.
# Dot-sourced by every collector. Windows PowerShell 5.1 compatible. Read-only.

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

# Agent version: version.txt next to the collectors folder (written by the installer), else agent\VERSION
# in the package. The fallback only matters for a copy without either file.
$script:OrbitVersion = '0.7.9'
foreach ($vf in @('version.txt', 'VERSION')) {
    try {
        $vp = Join-Path (Split-Path -Parent $PSScriptRoot) $vf
        if (Test-Path -LiteralPath $vp) {
            $vt = ([IO.File]::ReadAllText($vp)).Trim()
            if ($vt -match '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { $script:OrbitVersion = $vt; break }
        }
    } catch { }
}

# PS 5.1 quirk: a System.Array type-data entry can make ConvertTo-Json emit {"value":[..],"Count":n}.
try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch { }

# UTF-8 stdout so software names with non-ASCII characters reach Zabbix intact.
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

function Get-OrbitDataDir {
    # Production: C:\ProgramData\Orbit (created by the installer, writable by SYSTEM).
    # Testing as a normal user without the installer: %TEMP%\Orbit.
    if ($env:ORBIT_DATA_DIR) { $d = $env:ORBIT_DATA_DIR }
    else {
        $d = Join-Path $env:ProgramData 'Orbit'
        if (-not (Test-Path -LiteralPath $d)) { $d = Join-Path $env:TEMP 'Orbit' }
    }
    return $d
}

function Get-OrbitCacheDir {
    $c = Join-Path (Get-OrbitDataDir) 'cache'
    if (-not (Test-Path -LiteralPath $c)) {
        try { New-Item -ItemType Directory -Path $c -Force | Out-Null } catch {
            $c = Join-Path $env:TEMP 'Orbit\cache'
            New-Item -ItemType Directory -Path $c -Force | Out-Null
        }
    }
    return $c
}

function ConvertTo-OrbitIso {
    # Any DateTime (or $null) -> "2026-09-25T04:12:00Z" or $null.
    param($Date)
    if ($null -eq $Date) { return $null }
    try {
        $dt = [datetime]$Date
        if ($dt.Year -lt 1990) { return $null }
        return $dt.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
    } catch { return $null }
}

function Get-OrbitNowIso {
    return [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
}

function Get-OrbitIstDay {
    # The India (IST, UTC+5:30, no daylight saving) calendar day of a UTC time as "2026-09-30". Work hours and
    # app usage are counted per IST day, whatever time zone the PC is set to.
    param([datetime]$Utc = [datetime]::UtcNow)
    return $Utc.AddMinutes(330).ToString('yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
}

function Get-OrbitUserHives {
    # SIDs of the user profiles loaded under HKEY_USERS (the signed-in users, plus profiles Windows keeps loaded),
    # local / domain (S-1-5-21-...) and Azure AD (S-1-12-1-...) accounts only. Listing the names needs no rights;
    # opening another user's hive needs SYSTEM or admin (callers handle the denial).
    $out = @()
    try {
        foreach ($n in [Microsoft.Win32.Registry]::Users.GetSubKeyNames()) {
            if ($n -match '^S-1-(5-21|12-1)-[\d-]+$') { $out += $n }
        }
    } catch { }
    return $out
}

function Write-OrbitJson {
    # Writes one compact JSON document to stdout with no trailing newline.
    param($Object, [int]$Depth = 8)
    $json = ConvertTo-Json -InputObject $Object -Depth $Depth -Compress
    [Console]::Out.Write($json)
}

# ---- WMI with a hard time limit (agent 0.7.8, O139) ------------------------------------------------------------
# On some PCs a WMI provider host (WmiPrvSE) hangs every half hour or so. -OperationTimeoutSec is not always kept then
# (a call into a hung provider can wait for minutes), and cmdlets like Get-MpComputerStatus, Get-NetTCPConnection or
# Get-Disk have no time limit at all, so a collector froze and the monitoring stalled until the provider was killed.
# Every WMI read now runs on a background runspace of this process (made once, ~50 ms) and is waited for at most its
# time limit + a short grace. A read that does not answer by then is left behind (the process ends normally; Windows
# ends the stuck thread with it), the caller gets an exception (every call site already handles a failed read by
# returning what it knows), and the rest of this run skips WMI for a while, so one hung provider costs one wait, not
# one per query. Each timeout is written to C:\ProgramData\Orbit\wmi-hangs.jsonl (newest last, bounded), which
# orbit.doctor reports (wmi_hangs), so the server can see which query hung on which PC and when.
$script:OrbitWmiGraceSec = 3          # extra wait after the call's own time limit before it counts as hung
$script:OrbitWmiSkipSec = 120         # after a hang, later WMI reads in this process are skipped this long
$script:OrbitWmiHungAt = $null        # when a read last hung in this process (UTC)
$script:OrbitWmiHungWhat = $null      # which read it was
# WMI's own time limit hit this many times in a row in one process = WMI is stuck too (lab, 26 Oct 2026: with the
# provider hosts frozen every read failed at its own 5 s limit, never "hung", and inventory took 104 s instead of
# skipping); one slow class alone still costs only its own wait.
$script:OrbitWmiTimeoutsInARow = 0
$script:OrbitWmiTimeoutsToSkip = 2
$script:OrbitWmiWorker = $null        # the background runspace the reads run on
$script:OrbitWmiLogName = 'wmi-hangs.jsonl'
$script:OrbitWmiLogMaxBytes = 32768   # about 200 lines; trimmed to the newest 60 when bigger
$script:OrbitCollectorName = ''
$script:OrbitCollectorPath = ''
try {
    $cp = if ($MyInvocation.PSCommandPath) { $MyInvocation.PSCommandPath } else { [string]$MyInvocation.ScriptName }
    if ($cp) { $script:OrbitCollectorName = [IO.Path]::GetFileNameWithoutExtension($cp); $script:OrbitCollectorPath = [string]$cp }
} catch { }

# ---- The collector heartbeat (agent 0.7.9, request 171 layer 2) -----------------------------------------------
# DESKTOP-FK0LGJE: Orbit Monitor (the Zabbix agent) froze every 25-60 minutes: its service stayed "Running" but it ran
# no collector and sent nothing. Every collector the monitor starts writes "a collector ran now" to
# C:\ProgramData\Orbit\collector-heartbeat (UTC time, seconds since Windows started, the collector's name), at most
# once per 30 s across all collectors (the file's own time is looked at first, so most runs only read one timestamp:
# well under a millisecond). Orbit Doctor's monitor_hung check (doctor\OrbitDoctor.Common.ps1) restarts a monitor that
# stays "Running" while this file gets old. Only scripts in the collectors folder write it (the updater, Orbit Live,
# the policy engine and the doctor load this file too), and not when ORBIT_NO_HEARTBEAT is set: Orbit Live and the
# policy engine set it when they run a collector themselves, so only the monitor's own runs count. Never throws.
$script:OrbitHeartbeatName = 'collector-heartbeat'
$script:OrbitHeartbeatEverySec = 30

function Write-OrbitHeartbeat {
    # $true when the file was written now; $false when it was fresh enough, the data folder is not there (never made
    # here) or the write failed (another collector writing at the same moment is fine: one of them wins).
    param([string]$DataDir = (Get-OrbitDataDir), [switch]$Force)
    try {
        if (-not [IO.Directory]::Exists($DataDir)) { return $false }
        $f = [IO.Path]::Combine($DataDir, $script:OrbitHeartbeatName)
        $now = [datetime]::UtcNow
        if (-not $Force) {
            $fi = New-Object IO.FileInfo($f)
            if ($fi.Exists) {
                $age = ($now - $fi.LastWriteTimeUtc).TotalSeconds
                if ($age -ge 0 -and $age -lt $script:OrbitHeartbeatEverySec) { return $false }
            }
        }
        $inv = [Globalization.CultureInfo]::InvariantCulture
        $up = [Diagnostics.Stopwatch]::GetTimestamp() / [double][Diagnostics.Stopwatch]::Frequency
        $text = '{0} {1} {2}' -f $now.ToString('yyyy-MM-ddTHH:mm:ssZ', $inv), ([Math]::Round($up, 1)).ToString($inv), $script:OrbitCollectorName
        [IO.File]::WriteAllText($f, $text, (New-Object Text.UTF8Encoding($false)))
        return $true
    } catch { return $false }
}

try {
    if (-not $env:ORBIT_NO_HEARTBEAT -and $script:OrbitCollectorPath -and
        [IO.Path]::GetFileName([IO.Path]::GetDirectoryName($script:OrbitCollectorPath)) -ieq 'collectors' -and
        $script:OrbitCollectorName -ine 'OrbitCommon' -and [Environment]::CommandLine -notmatch '(?i)\s-WuScan\b') {
        # (-WuScan: the Windows Update scan task runs security.ps1 itself, every 6 hours: not the monitor's run.)
        [void](Write-OrbitHeartbeat)
    }
} catch { }

function Add-OrbitWmiHang {
    # One line in wmi-hangs.jsonl: {at, collector, query, seconds, kind}. kind = hung (no answer by the deadline; the
    # read was left behind) | timeout (WMI itself gave up at the call's time limit) | skipped is never written.
    # Never throws; a busy file (another collector writing) is retried briefly, then the line is dropped.
    param([string]$What, [double]$Seconds, [string]$Kind = 'hung', [string]$Collector = $script:OrbitCollectorName)
    try {
        $dir = Get-OrbitDataDir
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        $f = Join-Path $dir $script:OrbitWmiLogName
        $line = ConvertTo-Json -Compress -InputObject ([ordered]@{
            at = (Get-OrbitNowIso); collector = [string]$Collector; query = ([string]$What).Substring(0, [Math]::Min(200, ([string]$What).Length))
            seconds = [math]::Round($Seconds, 1); kind = $Kind })
        for ($i = 0; $i -lt 5; $i++) {
            try {
                if ((Test-Path -LiteralPath $f) -and (New-Object IO.FileInfo($f)).Length -gt $script:OrbitWmiLogMaxBytes) {
                    $keep = @([IO.File]::ReadAllLines($f) | Where-Object { $_ } | Select-Object -Last 60)
                    [IO.File]::WriteAllLines($f, [string[]]($keep + $line))
                } else {
                    [IO.File]::AppendAllText($f, $line + "`r`n")
                }
                return
            } catch [IO.IOException] { Start-Sleep -Milliseconds 50 }
        }
    } catch { }
}

function Read-OrbitWmiHangs {
    # The recorded WMI timeouts (wmi-hangs.jsonl), oldest first, as objects; @() when none or unreadable.
    param([string]$DataDir = (Get-OrbitDataDir))
    $out = @()
    try {
        $f = Join-Path $DataDir $script:OrbitWmiLogName
        if (-not (Test-Path -LiteralPath $f)) { return @() }
        foreach ($l in [IO.File]::ReadAllLines($f)) {
            if (-not $l.Trim()) { continue }
            try { $out += ($l | ConvertFrom-Json) } catch { }
        }
    } catch { }
    return $out
}

function Test-OrbitWmiTroubled {
    # True once a WMI read timed out or hung in this process: a caller then skips optional extra reads (a fallback).
    return [bool]($script:OrbitWmiTimeoutsInARow -gt 0 -or $script:OrbitWmiHungAt)
}

function Invoke-OrbitWmi {
    # Runs -Script (its text, with -ArgumentList; it can't see the caller's variables) on the WMI worker runspace and
    # waits at most -TimeoutSec + $script:OrbitWmiGraceSec. Returns the script's output (the same objects the cmdlet
    # gives). Throws the script's own error, or "WMI read timed out" when it did not answer in time (recorded, see
    # above). -What names the read in the record (e.g. "root/cimv2:Win32_BIOS" or "Get-MpComputerStatus").
    # -Command: the cmdlet the script calls. When a function of that name exists that no module brought (a test's fake
    # Get-MpComputerStatus), the script runs here, in the caller's scope, so the fake is used.
    param([Parameter(Mandatory = $true)][string]$What, [Parameter(Mandatory = $true)][scriptblock]$Script,
        [object[]]$ArgumentList = @(), [int]$TimeoutSec = 5, [string]$Command)
    if ($Command) {
        $fn = Get-Item -LiteralPath ('function:\' + $Command) -ErrorAction SilentlyContinue
        if ($fn -and -not $fn.ModuleName) { return (& $Script @ArgumentList) }
    }
    if ($script:OrbitWmiHungAt -and ([datetime]::UtcNow - $script:OrbitWmiHungAt).TotalSeconds -lt $script:OrbitWmiSkipSec) {
        throw "WMI read skipped ($What): WMI did not answer earlier in this run ($($script:OrbitWmiHungWhat))"
    }
    if ($null -eq $script:OrbitWmiWorker) {
        $rs = [runspacefactory]::CreateRunspace([Management.Automation.Runspaces.InitialSessionState]::CreateDefault2())
        $rs.Open()
        $script:OrbitWmiWorker = $rs
    }
    $ps = [powershell]::Create()
    $ps.Runspace = $script:OrbitWmiWorker
    [void]$ps.AddScript('$ProgressPreference = ''SilentlyContinue''').AddStatement()
    [void]$ps.AddScript($Script.ToString())
    foreach ($a in $ArgumentList) { [void]$ps.AddArgument($a) }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $h = $ps.BeginInvoke()
    $waitMs = [int](1000 * ([Math]::Max(1, $TimeoutSec) + [Math]::Max(0, $script:OrbitWmiGraceSec)))
    if (-not $h.AsyncWaitHandle.WaitOne($waitMs)) {
        # Left behind: never wait for it or dispose it (both can block on the hung call). The next read gets a new
        # runspace once the skip time is over.
        try { [void]$ps.BeginStop($null, $null) } catch { }
        $script:OrbitWmiWorker = $null
        $script:OrbitWmiHungAt = [datetime]::UtcNow
        $script:OrbitWmiHungWhat = $What
        Add-OrbitWmiHang -What $What -Seconds $clock.Elapsed.TotalSeconds -Kind 'hung'
        throw "WMI read timed out ($What): no answer in $([int]($waitMs / 1000)) s"
    }
    try {
        $res = $ps.EndInvoke($h)
        $err = @($ps.Streams.Error)
        if ($err.Count -gt 0 -and $res.Count -eq 0) { throw $err[0].Exception }
        $script:OrbitWmiTimeoutsInARow = 0
        foreach ($o in $res) { $o }
    } catch {
        # WMI's own time limit ("the operation timed out"): recorded too. One is a slow class; a second one in a row
        # means WMI is stuck, so the rest of this run skips WMI like after a hang.
        if ($clock.Elapsed.TotalSeconds -ge ([Math]::Max(1, $TimeoutSec) - 0.5)) {
            Add-OrbitWmiHang -What $What -Seconds $clock.Elapsed.TotalSeconds -Kind 'timeout'
            $script:OrbitWmiTimeoutsInARow++
            if ($script:OrbitWmiTimeoutsInARow -ge $script:OrbitWmiTimeoutsToSkip) {
                $script:OrbitWmiHungAt = [datetime]::UtcNow
                $script:OrbitWmiHungWhat = $What
            }
        }
        # The script's own error, unwrapped from EndInvoke's MethodInvocationException and -ErrorAction Stop's wrapper.
        $e = $_.Exception
        while ($e -is [Management.Automation.MethodInvocationException] -and $e.InnerException) { $e = $e.InnerException }
        if ($e -is [Management.Automation.ActionPreferenceStopException] -and $e.ErrorRecord -and $e.ErrorRecord.Exception) { $e = $e.ErrorRecord.Exception }
        throw $e
    } finally {
        $ps.Dispose()
    }
}

function Get-OrbitCim {
    # Get-CimInstance with a hard time limit (Invoke-OrbitWmi): same objects, same -Filter / -Property meaning; the
    # call's own -OperationTimeoutSec is -TimeoutSec, the hard deadline a few seconds later. Throws when it fails.
    param([Parameter(Mandatory = $true)][string]$ClassName, [string]$Namespace = 'root/cimv2', [string]$Filter,
        [string[]]$Property, [int]$TimeoutSec = 5)
    Invoke-OrbitWmi -What ('{0}:{1}' -f $Namespace, $ClassName) -TimeoutSec $TimeoutSec -ArgumentList @($Namespace, $ClassName, $Filter, $Property, $TimeoutSec) -Script {
        param($Ns, $Cls, $Flt, $Prop, $T)
        $p = @{ Namespace = $Ns; ClassName = $Cls; OperationTimeoutSec = $T; ErrorAction = 'Stop' }
        if ($Flt) { $p.Filter = $Flt }
        if ($Prop) { $p.Property = [string[]]$Prop }
        Get-CimInstance @p
    }
}

function Get-OrbitIdleDir {
    param([string]$Override)
    if ($Override) { return $Override }
    return (Join-Path (Get-OrbitDataDir) 'idle')
}

function Read-OrbitHelperFiles {
    # Reads the per-session files written by OrbitSessionHelper.ps1.
    # Returns a hashtable: session_id -> parsed object (newest valid file per session).
    # A file is trusted only if it is fresh and its NTFS owner is the user named inside it
    # (or Administrators/SYSTEM), so one user cannot fake data for another user's session.
    # -SessionUsers (session id -> "DOMAIN\user" of the signed-in user, from the WTS API): a file then counts only
    # for a session of the user named in it. The session id is the helper's own word, so without this one user
    # could put window titles, a foreground app or input times into a colleague's session (security review B4).
    param([string]$IdleDir, [int]$MaxAgeSeconds = 180, [switch]$SkipOwnerCheck, [hashtable]$SessionUsers)
    $out = @{}
    if (-not (Test-Path -LiteralPath $IdleDir)) { return $out }
    $now = [datetime]::UtcNow
    foreach ($f in [IO.Directory]::GetFiles($IdleDir, '*.json')) {
        try {
            $fi = New-Object IO.FileInfo($f)
            $age = ($now - $fi.LastWriteTimeUtc).TotalSeconds
            if ($age -gt 86400) { try { $fi.Delete() } catch { }; continue }   # housekeeping (works as SYSTEM)
            if ($age -gt $MaxAgeSeconds) { continue }
            $o = [IO.File]::ReadAllText($f) | ConvertFrom-Json
            if ($null -eq $o.session_id -or -not $o.user) { continue }
            if (-not $SkipOwnerCheck) {
                $owner = $fi.GetAccessControl().GetOwner([Security.Principal.SecurityIdentifier])
                $ownerOk = $false
                if ($owner.Value -eq 'S-1-5-18' -or $owner.Value -eq 'S-1-5-32-544') { $ownerOk = $true }
                else {
                    try { $ownerOk = ($owner.Translate([Security.Principal.NTAccount]).Value -ieq [string]$o.user) } catch { }
                }
                if (-not $ownerOk) { continue }
            }
            $sid = [int]$o.session_id
            if ($null -ne $SessionUsers) {
                if (-not $SessionUsers.ContainsKey($sid)) { continue }
                $want = [string]$SessionUsers[$sid]
                $have = [string]$o.user
                $same = ($have -ieq $want) -or (-not $want.Contains('\') -and ($have -split '\\')[-1] -ieq $want)
                if (-not $same) { continue }
            }
            $o | Add-Member -NotePropertyName _mtime -NotePropertyValue $fi.LastWriteTimeUtc -Force
            if (-not $out.ContainsKey($sid) -or $out[$sid]._mtime -lt $fi.LastWriteTimeUtc) { $out[$sid] = $o }
        } catch { }
    }
    return $out
}

function Import-OrbitType {
    # Compiles C# once and caches the DLL, so collectors that run every minute
    # do not start csc.exe each time. Cache key = hash of the source.
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Source)

    if ($Name -as [type]) { return }
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $hash = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Source))[0..7] | ForEach-Object { $_.ToString('x2') })
    $short = ($Name -split '\.')[-1]
    $cache = Get-OrbitCacheDir
    # Security: a DLL is only ever loaded from a folder that normal users cannot write. As SYSTEM that is
    # C:\ProgramData\Orbit\cache (the installer's ACL: SYSTEM + Administrators only). Never from the shared
    # C:\Windows\Temp, where any user could plant a file with a predictable name (privilege escalation).
    $isSystem = [Security.Principal.WindowsIdentity]::GetCurrent().IsSystem
    $trusted = (-not $isSystem) -or [bool]$env:ORBIT_DATA_DIR -or
        $cache.StartsWith((Join-Path $env:ProgramData 'Orbit'), [StringComparison]::OrdinalIgnoreCase)
    if (-not $trusted) { Add-Type -TypeDefinition $Source -Language CSharp; return }
    $dll = Join-Path $cache ("{0}-{1}.dll" -f $short, $hash)
    if (Test-Path -LiteralPath $dll) {
        try { Add-Type -Path $dll; return } catch { }
    }
    # Unique build name in the same folder: nothing prepared in advance can be picked up.
    Get-ChildItem -LiteralPath $cache -Filter ("{0}-*.build.dll" -f $short) -ErrorAction SilentlyContinue |
        ForEach-Object { try { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction Stop } catch { } }
    $tmp = Join-Path $cache ("{0}-{1}.{2}.build.dll" -f $short, $hash, [guid]::NewGuid().ToString('N'))
    try {
        Add-Type -TypeDefinition $Source -Language CSharp -OutputAssembly $tmp -OutputType Library
        if (-not ($Name -as [type])) { Add-Type -Path $tmp }
        # Cache for the next run (the build copy stays locked while loaded; the next run removes it).
        try { Copy-Item -LiteralPath $tmp -Destination $dll -Force } catch { }
    } catch {
        # Last resort: in-memory compile (slower, but works when no folder is writable).
        Add-Type -TypeDefinition $Source -Language CSharp
    }
}

# ---- Device identity -------------------------------------------------------------------------------------------
# One set of rules for inventory.ps1 (device_key, copied_from), the updater and the installer (lab bug L10: a PC copied
# from a disk image with Orbit installed carries the original PC's Orbit identity). Read-only.
# Many boards (e.g. Gigabyte desktop boards) ship with a placeholder BIOS serial such as "Default string" or
# "To be filled by O.E.M.": such a value is not an identity.
$script:OrbitIdPlaceholder = '^(|default string|to be filled by o\.e\.m\.?|system serial number|chassis serial number|base board serial number|serialnumber|none|n/?a|not specified|not applicable|invalid|oem|o\.e\.m\.?|0+|1234567890|123456789|x+|\.+)$'

function Test-OrbitRealId {
    param($Value)
    if ($null -eq $Value) { return $false }
    return -not (([string]$Value).Trim().ToLowerInvariant() -match $script:OrbitIdPlaceholder)
}

function ConvertTo-OrbitKeyText {
    # A device key the way the installer writes it into HostMetadata (only A-Z a-z 0-9 . _ : -), in lower case, so two
    # spellings of one key compare equal.
    param([string]$Key)
    if (-not $Key) { return '' }
    return ($Key -replace '[^A-Za-z0-9._:-]', '').ToLowerInvariant()
}

function Get-OrbitIdentityFacts {
    # This PC's identity values: BIOS serial, SMBIOS UUID, baseboard serial, the MACs of the physical network cards, and
    # device_key = the first real one of BIOS serial > SMBIOS UUID > baseboard serial > MAC of the first physical card.
    # -Bios / -Product / -BaseBoard: CIM objects the caller already read (else they are read here; -NoQuery: never).
    # -Macs: the cards' MACs (tests); else read from the network cards. Complete = all three CIM objects were read, so
    # a missing value is really missing (only then may a copy check say "not this PC").
    param($Bios, $Product, $BaseBoard, [string[]]$Macs, [switch]$NoQuery)
    $one = {
        param([string]$Class)
        try { return (@(Get-OrbitCim -ClassName $Class -TimeoutSec 5) | Select-Object -First 1) } catch { return $null }
    }
    if (-not $NoQuery) {
        if ($null -eq $Bios) { $Bios = & $one 'Win32_BIOS' }
        if ($null -eq $Product) { $Product = & $one 'Win32_ComputerSystemProduct' }
        if ($null -eq $BaseBoard) { $BaseBoard = & $one 'Win32_BaseBoard' }
    }
    $trim = { param($s) if ($null -eq $s) { return $null }; $t = ([string]$s).Trim(); if ($t) { return $t }; return $null }
    $biosSerial = if ($Bios) { & $trim $Bios.SerialNumber } else { $null }
    $uuid = if ($Product) { & $trim $Product.UUID } else { $null }
    if ($uuid -and ($uuid -match '^[0F-]+$' -or $uuid -eq '03000200-0400-0500-0006-000700080009')) { $uuid = $null }
    $bbSerial = if ($BaseBoard) { & $trim $BaseBoard.SerialNumber } else { $null }
    if ($null -eq $Macs) {
        $Macs = @()
        try {
            foreach ($n in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
                if ($n.NetworkInterfaceType -ne 'Ethernet' -and $n.NetworkInterfaceType -ne 'Wireless80211') { continue }
                $b = $n.GetPhysicalAddress().GetAddressBytes()
                if ($b.Length -eq 6 -and $n.Description -notmatch 'Virtual|Hyper-V|VPN|TAP|Loopback|Bluetooth') {
                    $Macs += (($b | ForEach-Object { $_.ToString('X2') }) -join ':')
                }
            }
        } catch { }
    }
    $Macs = @($Macs | Where-Object { $_ })
    $firstMac = if ($Macs.Count -gt 0) { [string]$Macs[0] } else { $null }
    $key = $null; $source = $null
    if (Test-OrbitRealId $biosSerial) { $key = $biosSerial; $source = 'bios_serial' }
    elseif ($uuid) { $key = $uuid; $source = 'system_uuid' }
    elseif (Test-OrbitRealId $bbSerial) { $key = $bbSerial; $source = 'baseboard_serial' }
    elseif ($firstMac) { $key = $firstMac; $source = 'mac' }
    return [pscustomobject]@{
        DeviceKey = $key; Source = $source; BiosSerial = $biosSerial; Uuid = $uuid; BaseboardSerial = $bbSerial
        FirstMac = $firstMac; Macs = $Macs
        Complete = [bool]($null -ne $Bios -and $null -ne $Product -and $null -ne $BaseBoard)
    }
}

function Test-OrbitKeyIsThisPc {
    # Is -Key one of this PC's identity values? $true / $false; $null = can't tell (no key, a placeholder key, or not
    # every identity value could be read). A key the installer recorded is compared with every value, not only today's
    # device_key, so a key that came from another source (e.g. the UUID while the BIOS could not be read) still counts
    # as this PC. A MAC-shaped key is compared with the MACs of every physical card.
    param([string]$Key, $Facts)
    $k = ConvertTo-OrbitKeyText $Key
    if (-not $k -or $null -eq $Facts -or -not $Facts.DeviceKey -or -not (Test-OrbitRealId $Key)) { return $null }
    $mine = @($Facts.DeviceKey, $Facts.Uuid)
    if (Test-OrbitRealId $Facts.BiosSerial) { $mine += $Facts.BiosSerial }
    if (Test-OrbitRealId $Facts.BaseboardSerial) { $mine += $Facts.BaseboardSerial }
    if ($Key.Trim() -match '^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$') { $mine += @($Facts.Macs) }
    foreach ($m in $mine) { if ($m -and (ConvertTo-OrbitKeyText $m) -eq $k) { return $true } }
    if (-not $Facts.Complete) { return $null }
    return $false
}

function Read-OrbitInstalledState {
    # C:\ProgramData\Orbit\installed.json (SYSTEM and Administrators only) as an object; $null when missing or unreadable
    # (e.g. a normal user testing a collector).
    param([string]$DataDir = (Get-OrbitDataDir))
    $f = Join-Path $DataDir 'installed.json'
    try {
        if (-not (Test-Path -LiteralPath $f)) { return $null }
        return ([IO.File]::ReadAllText($f).TrimStart([char]0xFEFF) | ConvertFrom-Json)
    } catch { return $null }
}

function Get-OrbitInstalledKey {
    # The device_key this PC was installed with (installed.json), else the key= of its recorded HostMetadata.
    param($State)
    if ($null -eq $State) { return $null }
    $p = $State.PSObject.Properties['device_key']
    if ($p -and [string]$p.Value) { return ([string]$p.Value).Trim() }
    $m = $State.PSObject.Properties['host_metadata']
    if ($m -and ([string]$m.Value) -match '(^|;)key=([^;]+)') { return $Matches[2] }
    return $null
}

function Get-OrbitCopiedFrom {
    # The device_key this PC was installed with, when that key is not this PC's hardware: the PC was made from a disk
    # image of that PC (installed.json, Zabbix HostMetadata, update-id.txt and the MeshCentral agent came with the
    # copy). $null when it is this PC's own key or it can't be told.
    param($State, $Facts)
    $old = Get-OrbitInstalledKey $State
    if (-not $old) { return $null }
    if ((Test-OrbitKeyIsThisPc -Key $old -Facts $Facts) -eq $false) { return $old }
    return $null
}

function Get-OrbitCopyReport {
    # orbit.inventory's copied_from / identity_renewed: a copy found now (its identity is renewed by the updater or the
    # installer, which run as SYSTEM), or one an earlier run renewed (installed.json copied_from).
    param($State, $Facts)
    $now = Get-OrbitCopiedFrom -State $State -Facts $Facts
    if ($now) { return [ordered]@{ copied_from = $now; identity_renewed = $false } }
    if ($null -ne $State) {
        $p = $State.PSObject.Properties['copied_from']
        if ($p -and [string]$p.Value) { return [ordered]@{ copied_from = [string]$p.Value; identity_renewed = $true } }
    }
    return [ordered]@{ copied_from = $null; identity_renewed = $false }
}
