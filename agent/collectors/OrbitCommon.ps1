# OrbitCommon.ps1 - shared helpers for Orbit collectors.
# Dot-sourced by every collector. Windows PowerShell 5.1 compatible. Read-only.

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$script:OrbitVersion = '0.1.0'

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

function Write-OrbitJson {
    # Writes one compact JSON document to stdout with no trailing newline.
    param($Object, [int]$Depth = 8)
    $json = ConvertTo-Json -InputObject $Object -Depth $Depth -Compress
    [Console]::Out.Write($json)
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
    param([string]$IdleDir, [int]$MaxAgeSeconds = 180, [switch]$SkipOwnerCheck)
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
    $dll = Join-Path (Get-OrbitCacheDir) ("{0}-{1}.dll" -f $short, $hash)
    if (Test-Path -LiteralPath $dll) {
        try { Add-Type -Path $dll; return } catch { }
    }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("orbit-{0}-{1}.dll" -f $short, $hash)
    try {
        if (-not (Test-Path -LiteralPath $tmp)) {
            Add-Type -TypeDefinition $Source -Language CSharp -OutputAssembly $tmp -OutputType Library
        }
        if (-not ($Name -as [type])) { Add-Type -Path $tmp }
        # Cache for the next run (the temp copy may stay locked while loaded; that is fine).
        try { Copy-Item -LiteralPath $tmp -Destination $dll -Force } catch { }
    } catch {
        # Last resort: in-memory compile (slower, but works when no folder is writable).
        Add-Type -TypeDefinition $Source -Language CSharp
    }
}
