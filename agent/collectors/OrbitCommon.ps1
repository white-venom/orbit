# OrbitCommon.ps1 - shared helpers for Orbit collectors.
# Dot-sourced by every collector. Windows PowerShell 5.1 compatible. Read-only.

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

# Agent version: version.txt next to the collectors folder (written by the installer), else agent\VERSION
# in the package. The fallback only matters for a copy without either file.
$script:OrbitVersion = '0.3.0'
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
