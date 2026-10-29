#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit Doctor (agent 0.7.3, request 142): checks the PC Helper on this PC and repairs what broke, also when Orbit's
    server can't be reached.

.DESCRIPTION
    Runs as SYSTEM from the scheduled task "\Orbit\Orbit Doctor" (3 minutes after start-up and every 5 minutes, at most
    10 minutes a run; registered through the Task Scheduler's COM object). Windows PowerShell 5.1, no modules.
    The checks and their order are in OrbitDoctor.Common.ps1 (data, files, hosts, tasks, monitor, monitor_hung, remote, install,
    clock, wmi); docs/orbit-doctor.md explains them.

    Safety:
      - one run at a time (doctor\doctor.lock), and never while an Orbit install or the updater runs (install.lock, the
        task "Orbit Install", update.lock, which this run holds meanwhile so the updater waits);
      - never a reboot; an MSI reinstall or an install waits for the market close on a Trading PC;
      - a service a person disabled is only reported; files come back only from the verified local copy
        (C:\ProgramData\Orbit\cache\<version>, signature and hashes checked again).
    Before anything else this run checks the updater's own files (its trust code) against the signed manifest of the
    installed version; when they don't match, the run uses the verified local copy instead (Resolve-DoctorEngine), and
    the files check puts the installed ones right.

    Log: C:\ProgramData\Orbit\doctor\doctor.log (512 KB, one old copy). State (what orbit.doctor reports):
    C:\ProgramData\Orbit\doctor\state.json. Repairs of the monitoring service and Orbit Remote also go to Orbit's Alerts
    tab through the watchdog queue (watchdog.json).

.PARAMETER Only
    Run only these checks, e.g. -Only hosts,files (by hand, as an administrator).
.PARAMETER IgnoreBackoff
    Run checks that wait after repairs that did not work.
.PARAMETER NoRun
    Tests: load the functions only.
.PARAMETER ProgramDir
    Default C:\Program Files\Orbit. Only for tests.
.PARAMETER DataDir
    Default C:\ProgramData\Orbit. Only for tests.
.PARAMETER HostsFile
    Default the Windows hosts file. Only for tests.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File "C:\Program Files\Orbit\doctor\Orbit-Doctor.ps1" -Only hosts -IgnoreBackoff
#>
[CmdletBinding()]
param(
    [string[]]$Only,
    [switch]$IgnoreBackoff,
    [switch]$NoRun,
    [string]$ProgramDir,
    [string]$DataDir,
    [string]$HostsFile
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

# Test folders: no real service, task, clock or remote-control change can happen (safe stand-ins below).
$script:DoctorTestFolders = $PSBoundParameters.ContainsKey('ProgramDir') -or $PSBoundParameters.ContainsKey('DataDir')
if (-not $ProgramDir) { $ProgramDir = Join-Path $env:ProgramFiles 'Orbit' }
if (-not $DataDir) { $DataDir = Join-Path $env:ProgramData 'Orbit' }
if (-not $HostsFile) { $HostsFile = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts' }
if ($Only) { $Only = @($Only | ForEach-Object { "$_" -split '[,;\s]+' } | Where-Object { $_ } | ForEach-Object { $_.ToLowerInvariant() }) }

# ---------------------------------------------------------------- bootstrap: whose code does this run trust?
# Only these few functions run before the updater's code is loaded. They check the updater's own files against the
# signed manifest in the local cache (the same RSA / SHA-256 rules as the updater), because a damaged updater.ps1 can't
# be trusted to check itself. Everything after uses the updater's own functions.
$script:DoctorBootEngineRe = '^(updater/[^/]+\.ps1|doctor/orbitdoctor\.common\.ps1|collectors/(orbitcommon|meshagentstatus)\.ps1)$'
$script:DoctorBootNeeded = @('updater\updater.ps1', 'updater\ServiceGuard.ps1', 'updater\OrbitTasks.ps1', 'updater\OrbitHosts.ps1',
    'collectors\OrbitCommon.ps1', 'collectors\MeshAgentStatus.ps1')

function Get-DoctorBootSha256 {
    param([byte[]]$Bytes)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return (-join ($sha.ComputeHash($Bytes) | ForEach-Object { $_.ToString('x2') })) } finally { $sha.Dispose() }
}

function Read-DoctorBootJson {
    param([byte[]]$Bytes)
    return ((New-Object Text.UTF8Encoding($false)).GetString($Bytes).TrimStart([char]0xFEFF) | ConvertFrom-Json)
}

function Test-DoctorBootSignature {
    # A manifest.sig of -Data by the key in -KeyPath (RSA-PKCS1-SHA256, 3072 bits or more, key_id = SHA-256 of n).
    param([byte[]]$Data, [byte[]]$SigBytes, [string]$KeyPath)
    try {
        $k = Read-DoctorBootJson ([IO.File]::ReadAllBytes($KeyPath))
        $s = Read-DoctorBootJson $SigBytes
        if ([string]$k.alg -ne 'RSA-PKCS1-SHA256' -or [string]$s.alg -ne 'RSA-PKCS1-SHA256') { return $false }
        $n = [Convert]::FromBase64String([string]$k.n); $e = [Convert]::FromBase64String([string]$k.e)
        $i = 0; while ($i -lt $n.Length - 1 -and $n[$i] -eq 0) { $i++ }
        $n = [byte[]]($n[$i..($n.Length - 1)])
        if ($n.Length * 8 -lt 3072) { return $false }
        if ([string]$s.key_id -ne (Get-DoctorBootSha256 $n).Substring(0, 16)) { return $false }
        $rsa = New-Object Security.Cryptography.RSACryptoServiceProvider
        try {
            $rsa.PersistKeyInCsp = $false
            $p = New-Object Security.Cryptography.RSAParameters
            $p.Modulus = $n; $p.Exponent = $e
            $rsa.ImportParameters($p)
            return $rsa.VerifyData($Data, 'SHA256', [Convert]::FromBase64String([string]$s.sig))
        } finally { $rsa.Dispose() }
    } catch { return $false }
}

function Get-DoctorBootVersion {
    foreach ($f in @((Join-Path $ProgramDir 'version.txt'))) {
        try { $v = ([IO.File]::ReadAllText($f)).Trim(); if ($v -match '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { return $v } } catch { }
    }
    try { $v = [string](([IO.File]::ReadAllText((Join-Path $DataDir 'installed.json')) | ConvertFrom-Json).version); if ($v -match '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { return $v } } catch { }
    return $null
}

function Get-DoctorBootRelease {
    # The cached manifest of -Version, signature and package hash checked: @{ Version; Zip; Files } or $null.
    param([string]$Version, [string]$KeyPath)
    $dir = Join-Path $DataDir "cache\$Version"
    $m = Join-Path $dir 'manifest.json'; $sg = Join-Path $dir 'manifest.sig'; $zip = Join-Path $dir "orbit-agent-$Version.zip"
    foreach ($f in @($m, $sg, $zip, $KeyPath)) { if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { return $null } }
    try {
        $mb = [IO.File]::ReadAllBytes($m)
        if (-not (Test-DoctorBootSignature -Data $mb -SigBytes ([IO.File]::ReadAllBytes($sg)) -KeyPath $KeyPath)) { return $null }
        $man = Read-DoctorBootJson $mb
        if ([string]$man.version -ne $Version -or [string]$man.product -ne 'orbit-agent') { return $null }
        $fs = [IO.File]::OpenRead($zip)
        $sha = [Security.Cryptography.SHA256]::Create()
        try { $h = -join ($sha.ComputeHash($fs) | ForEach-Object { $_.ToString('x2') }) } finally { $fs.Dispose(); $sha.Dispose() }
        if ($h -ne [string]$man.package_sha256) { return $null }
        $files = @{}
        foreach ($f in @($man.files)) {
            $p = [string]$f.path
            if ($p -notmatch '^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$' -or @($p -split '/') -contains '..') { return $null }
            $files[$p.ToLowerInvariant()] = @{ Path = $p; Sha256 = [string]$f.sha256 }
        }
        return @{ Version = $Version; Zip = $zip; Files = $files }
    } catch { return $null }
}

function Test-DoctorBootInstalledParses {
    foreach ($f in $script:DoctorBootNeeded) {
        $p = Join-Path $ProgramDir $f
        if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { return $false }
        $tok = $null; $errs = $null
        [void][Management.Automation.Language.Parser]::ParseFile($p, [ref]$tok, [ref]$errs)
        if ($errs -and @($errs).Count) { return $false }
    }
    return $true
}

function Expand-DoctorBootEngine {
    # The engine files of a checked release into C:\ProgramData\Orbit\update\doctor-engine, each hash checked. Root or $null.
    param($Release, [string[]]$Keys)
    Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
    $root = Join-Path $DataDir 'update\doctor-engine'
    try {
        if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
        New-Item -ItemType Directory -Path $root -Force | Out-Null
        $zip = [IO.Compression.ZipFile]::OpenRead($Release.Zip)
        try {
            foreach ($entry in $zip.Entries) {
                $k = $entry.FullName.Replace('\', '/').ToLowerInvariant()
                if ($Keys -notcontains $k) { continue }
                $target = Join-Path $root ($Release.Files[$k].Path -replace '/', '\')
                $d = Split-Path -Parent $target
                if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $true)
                if ((Get-DoctorBootSha256 ([IO.File]::ReadAllBytes($target))) -ne $Release.Files[$k].Sha256) { throw "hash mismatch for $k" }
            }
        } finally { $zip.Dispose() }
        foreach ($k in $Keys) { if (-not (Test-Path -LiteralPath (Join-Path $root ($Release.Files[$k].Path -replace '/', '\')))) { throw "missing $k" } }
        return $root
    } catch {
        try { Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue } catch { }
        return $null
    }
}

function Resolve-DoctorEngine {
    # Where this run takes the updater's code from: @{ Root; From; Replaced; Error }. The installed files when they
    # match the signed manifest of the installed version (or, with no local copy yet, when they are there and parse);
    # else the verified local copy of that version; else (installed files unusable) the newest other verified copy.
    $ver = Get-DoctorBootVersion
    $keys = @((Join-Path $ProgramDir 'update-pubkey.txt'), (Join-Path $DataDir 'doctor\backup\update-pubkey.txt'))
    $others = @()
    try {
        $others = @(Get-ChildItem -LiteralPath (Join-Path $DataDir 'cache') -Directory -ErrorAction Stop |
            Where-Object { $_.Name -match '^\d{1,4}\.\d{1,4}\.\d{1,6}$' -and $_.Name -ne $ver } | Sort-Object LastWriteTimeUtc -Descending | ForEach-Object { $_.Name })
    } catch { }
    $installedOk = Test-DoctorBootInstalledParses
    foreach ($v in @(@($ver) + $others)) {
        if (-not $v) { continue }
        if ($v -ne $ver -and $installedOk) { break }   # another version's copy only when the installed files are unusable
        $rel = $null
        foreach ($kp in $keys) { $rel = Get-DoctorBootRelease -Version $v -KeyPath $kp; if ($rel) { break } }
        if (-not $rel) { continue }
        $engine = @($rel.Files.Keys | Where-Object { $_ -match $script:DoctorBootEngineRe })
        $bad = @()
        if ($v -eq $ver) {
            foreach ($k in $engine) {
                $p = Join-Path $ProgramDir ($rel.Files[$k].Path -replace '/', '\')
                $ok = $false
                try { $ok = (Test-Path -LiteralPath $p -PathType Leaf) -and (Get-DoctorBootSha256 ([IO.File]::ReadAllBytes($p))) -eq $rel.Files[$k].Sha256 } catch { }
                if (-not $ok) { $bad += $rel.Files[$k].Path }
            }
            if ($bad.Count -eq 0) { return @{ Root = $ProgramDir; From = "the installed files (they match $v)"; Replaced = @(); Error = $null } }
        }
        $root = Expand-DoctorBootEngine -Release $rel -Keys $engine
        if ($root) { return @{ Root = $root; From = "the local copy of $v"; Replaced = $bad; Error = $null } }
    }
    if ($installedOk) { return @{ Root = $ProgramDir; From = 'the installed files (no local copy to check them against yet)'; Replaced = @(); Error = $null } }
    return @{ Root = $null; From = $null; Replaced = @(); Error = "the updater's files are damaged and there is no verified local copy" }
}

$script:DoctorEngine = Resolve-DoctorEngine
if (-not $script:DoctorEngine.Root) {
    try {
        $d = Join-Path $DataDir 'doctor'
        if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
        Add-Content -LiteralPath (Join-Path $d 'doctor.log') -Value ('{0} [ERROR] not started: {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $script:DoctorEngine.Error) -Encoding UTF8
    } catch { }
    if ($NoRun) { return }
    exit 1
}

# ---------------------------------------------------------------- the updater's code, the hosts line, the checks
. (Join-Path $script:DoctorEngine.Root 'updater\updater.ps1') -ProgramDir $ProgramDir -DataDir $DataDir
. (Join-Path $script:DoctorEngine.Root 'updater\OrbitHosts.ps1')
$script:DoctorCommon = Join-Path $script:DoctorEngine.Root 'doctor\OrbitDoctor.Common.ps1'
if (-not (Test-Path -LiteralPath $script:DoctorCommon)) { $script:DoctorCommon = Join-Path $PSScriptRoot 'OrbitDoctor.Common.ps1' }
. $script:DoctorCommon

# The updater's functions (the WMI check, the cache) log to doctor.log in this run.
function Write-UpdLog {
    param([string]$Message, [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO')
    Write-DoctorLog $Message $Level
}

if ($script:DoctorTestFolders) {
    # Safe stand-ins: tests replace the ones they need; nothing here touches this PC's services, tasks, clock or network.
    function Get-OrbitServiceState { param([string]$Name) return @{ Name = $Name; Exists = $false; Status = $null; StartType = $null; Display = $null; Image = $null } }
    function Invoke-OrbitSc { param([string[]]$ArgList) return @{ Code = 0; Out = 'test' } }
    function Start-OrbitService { param([string]$Name, [int]$Seconds = 30) return $false }
    function Stop-OrbitService { param([string]$Name, [int]$Seconds = 30) return $true }
    function Start-OrbitServiceGuarded { param([string]$Name, [int]$Seconds = 30) return 'failed' }
    function Restart-OrbitRemoteService { return $false }
    function Restart-OrbitZabbixService { return $false }
    function Get-OrbitMeshServiceInfo { param([string]$Name) return [ordered]@{ State = 'missing'; StartType = $null; Exe = $null } }
    function Install-OrbitMeshAgentExe { param([string]$Exe) return 1 }
    function Wait-OrbitMeshAgentRunning { param([int]$Seconds = 60) return [ordered]@{ Running = $false; NodeId = $null } }
    function Set-OrbitMeshNames { param([scriptblock]$Log, [string]$ServerHost) return 'missing' }
    function Get-OrbitTaskInfo { param([string]$Name) return @{ Exists = $false; Enabled = $false; State = 'missing'; LastResult = $null; LastRunUtc = $null; Xml = $null; Sddl = $null } }
    function Register-OrbitTaskXml { param([string]$Name, [string]$Xml) throw 'test folders: no real task' }
    function Set-OrbitTaskEnabled { param([string]$Name, [bool]$Enabled = $true) throw 'test folders: no real task' }
    function Set-OrbitTaskSddl { param([string]$Name, [string]$Sddl) throw 'test folders: no real task' }
    function Start-OrbitTaskNow { param([string]$Name) throw 'test folders: no real task' }
    function Test-OrbitAgentBusy { return $false }
    function Test-OrbitWmiResponds { return $true }
    function Stop-OrbitWmiProvider { return 0 }
    function Invoke-DoctorTimeResync { return @{ Code = 1; Out = 'test folders' } }
    function Get-DoctorServiceChanges { param([string]$Display) return @() }
    function Test-DoctorOrbitAt { param([string]$Ip, [int]$Port) return @{ Ok = $false; Date = $null; Error = 'test folders' } }
    function Test-DoctorMeshConnected { param($Msh) return $true }
    function Get-OrbitUptimeSeconds { return 3600 }
    function Get-OrbitMonitorProcesses { return @() }
    # Agent 0.7.9 (monitor_hung): no real process is ever listed, read or ended from test folders.
    function Get-DoctorProcessTable { return @() }
    function Get-DoctorProcessStartUtc { param([int]$Id) return $null }
    function Get-DoctorProcessCommandLine { param([int]$Id) return $null }
    function Stop-DoctorProcess { param([int]$Id, [datetime]$StartUtc) return $false }
    function Get-DoctorMonitorPid { param([string]$Name) return 0 }
    function Get-DoctorLastWakeUtc { return $null }
    function Set-DoctorSystemClock { param([datetime]$Utc) return $false }   # the clock of the PC running the tests never changes
    function Stop-DoctorMonitorService { param([string]$Name, [int]$Seconds = 30) return $true }
}

# ---------------------------------------------------------------- main
function Invoke-OrbitDoctor {
    if (-not (Test-Path -LiteralPath $DataDir)) { return 0 }
    $dir = Get-DoctorDir
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    # One run at a time: a lock file in the admin-only data folder (a named mutex could be taken first by any user).
    try { $lock = [IO.File]::Open((Join-Path $dir 'doctor.lock'), 'OpenOrCreate', 'ReadWrite', 'None') } catch { return 0 }
    $upd = $null
    try {
        $script:DoctorState = Read-DoctorState
        $script:DoctorCtx = New-DoctorContext
        $clock = [Diagnostics.Stopwatch]::StartNew()
        # Never while the updater or an install runs. The updater's lock is held for this run, so it waits meanwhile.
        try { $upd = [IO.File]::Open((Join-Path $DataDir 'update.lock'), 'OpenOrCreate', 'ReadWrite', 'None') } catch { $upd = $null }
        $busy = if (-not $upd) { @{ Busy = $true; Why = 'the updater runs' } } else { Test-DoctorInstallBusy }
        if ($busy.Busy) {
            Write-DoctorLogOnce 'busy' "skipped: $($busy.Why)"
            $script:DoctorState.last_result = 'busy'
            $script:DoctorState.last_run_at = Get-DoctorNowIso
            Save-DoctorState
            return 0
        }
        if (@($script:DoctorEngine.Replaced).Count) {
            Write-DoctorLog ("the updater's files on this PC don't match the signed copy ({0}); this run uses {1}" -f (@($script:DoctorEngine.Replaced) -join ', '), $script:DoctorEngine.From) 'WARN'
        }
        Import-OrbitType -Name 'OrbitAgent.UpdateHttp' -Source $script:HelperSource   # the signature check
        Update-DoctorTrust
        $results = Invoke-DoctorChecks -Only $Only -IgnoreBackoff:$IgnoreBackoff
        $sum = Get-DoctorSummary $results
        $s = $script:DoctorState
        $s.last_result = $sum
        $s.last_run_at = Get-DoctorNowIso
        $s.version = $script:OrbitVersion
        $s.engine = $script:DoctorEngine.From
        $s.seconds = [Math]::Round($clock.Elapsed.TotalSeconds, 1)
        $s.last_checks = $results
        Save-DoctorState
        if ($sum -ne 'ok') { Write-DoctorLog ('run: {0} ({1})' -f $sum, ((@($results.Keys) | ForEach-Object { "$_ $($results[$_])" }) -join ', ')) }
        return 0
    } catch {
        Write-DoctorLog ('Orbit Doctor failed: {0} (line {1})' -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber) 'ERROR'
        return 1
    } finally {
        if ($upd) { $upd.Dispose() }
        $lock.Dispose()
    }
}

if ($NoRun) { return }
$code = @(Invoke-OrbitDoctor)
exit ([int]$code[-1])
