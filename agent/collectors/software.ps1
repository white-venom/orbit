# software.ps1 - Zabbix key orbit.software (every 6h)
# Installed programs from the Uninstall registry keys. Feeds DeviceDetail.software and
# the new-software alert (req 23).
#   scope "machine": HKLM 64-bit + HKLM 32-bit (WOW6432Node).
#   scope "user":    HKEY_USERS\<SID> of users whose profile is loaded right now (logged on).
#                    HKCU of logged-off users is not loaded, so per-user installs of those users
#                    are not visible to the agent service until they log on again.
# Skips system components, updates, hotfixes and KBs. De-duplicates by name+version. Read-only.

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$uninstallPath = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
$seen = @{}
$items = New-Object System.Collections.ArrayList

function Convert-InstallDate { param($v)
    if ($null -eq $v) { return $null }
    $s = ([string]$v).Trim()
    if ($s -match '^(\d{4})(\d{2})(\d{2})$') {
        $y = [int]$Matches[1]; $m = [int]$Matches[2]; $d = [int]$Matches[3]
        if ($y -ge 1990 -and $m -ge 1 -and $m -le 12 -and $d -ge 1 -and $d -le 31) { return ('{0:D4}-{1:D2}-{2:D2}' -f $y, $m, $d) }
    }
    return $null
}

function Read-UninstallKey { param([Microsoft.Win32.RegistryKey]$Root, [string]$SubPath, [string]$Scope)
    $key = $null
    try { $key = $Root.OpenSubKey($SubPath, $false) } catch { return }
    if ($null -eq $key) { return }
    try {
        foreach ($sub in $key.GetSubKeyNames()) {
            $k = $null
            try {
                $k = $key.OpenSubKey($sub, $false)
                if ($null -eq $k) { continue }
                $name = $k.GetValue('DisplayName')
                if (-not $name) { continue }
                $name = ([string]$name).Trim()
                if ([int]($k.GetValue('SystemComponent', 0)) -eq 1) { continue }
                if ($k.GetValue('ParentKeyName')) { continue }
                $rt = [string]$k.GetValue('ReleaseType', '')
                if ($rt -match 'Update|Hotfix') { continue }
                if ($name -match '\bKB\d{6,}\b' -or $sub -match '^KB\d+') { continue }
                if ($name -match '^(Security )?Update for |^Hotfix for ') { continue }
                $ver = $k.GetValue('DisplayVersion')
                if ($null -ne $ver) { $ver = ([string]$ver).Trim() }
                $dedupe = ('{0}|{1}' -f $name.ToLowerInvariant(), $ver)
                if ($seen.ContainsKey($dedupe)) { continue }
                $seen[$dedupe] = $true
                $pub = $k.GetValue('Publisher')
                [void]$items.Add([ordered]@{
                    name         = $name
                    version      = $ver
                    publisher    = if ($pub) { ([string]$pub).Trim() } else { $null }
                    installed_on = Convert-InstallDate ($k.GetValue('InstallDate'))
                    scope        = $Scope
                })
            } catch { } finally { if ($k) { $k.Close() } }
        }
    } finally { $key.Close() }
}

# Machine-wide: open the 64-bit view explicitly so a 32-bit host process still sees both hives.
$hklm = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
try {
    Read-UninstallKey $hklm $uninstallPath 'machine'
    Read-UninstallKey $hklm ('SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall') 'machine'
} finally { $hklm.Close() }

# Per-user: loaded user hives (S-1-5-21-* without _Classes). As a normal user only the own hive is readable.
$hku = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::Users, [Microsoft.Win32.RegistryView]::Registry64)
try {
    foreach ($sid in $hku.GetSubKeyNames()) {
        if ($sid -notmatch '^S-1-5-21-[\d-]+$') { continue }
        Read-UninstallKey $hku ('{0}\{1}' -f $sid, $uninstallPath) 'user'
    }
} finally { $hku.Close() }

$sorted = @($items | Sort-Object -Property @{ Expression = { $_.name } })
Write-OrbitJson $sorted -Depth 4
