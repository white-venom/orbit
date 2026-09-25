# security.ps1 - Zabbix key orbit.security (every 1h)
# Output: {antivirus:{name,enabled,up_to_date}|null,
#          windows_update:{pending_count,last_installed_at,reboot_required,scanned_at}|null}
# Feeds DeviceDetail.security (req 25).
#
# Antivirus: root/SecurityCenter2 (workstations). Server SKUs have no SecurityCenter2, so it
# falls back to Microsoft Defender (Get-MpComputerStatus).
# Windows Update: the full "pending updates" search can take minutes and uses the network, so
# it never runs inside the Zabbix item. The scheduled task "Orbit\Orbit WU Scan" (SYSTEM, every
# 6 h, created by the installer) runs "security.ps1 -WuScan", which writes cache\wu.json.
# The normal run only reads that cache plus two fast local COM calls (last install date, reboot flag).

param([switch]$WuScan, [int]$WuScanTimeoutSeconds = 900)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$wuCache = Join-Path (Get-OrbitCacheDir) 'wu.json'

if ($WuScan) {
    # Slow path, run by the scheduled task only. Bounded by a background job + timeout.
    $job = Start-Job -ScriptBlock {
        $s = New-Object -ComObject Microsoft.Update.Session
        $searcher = $s.CreateUpdateSearcher()
        $r = $searcher.Search("IsInstalled=0 and IsHidden=0 and Type='Software'")
        $titles = @(); foreach ($u in $r.Updates) { $titles += [string]$u.Title }
        [pscustomobject]@{ count = [int]$r.Updates.Count; titles = $titles }
    }
    $res = $null; $err = $null
    if (Wait-Job -Job $job -Timeout $WuScanTimeoutSeconds) {
        try { $res = Receive-Job -Job $job -ErrorAction Stop } catch { $err = $_.Exception.Message }
    } else { $err = 'timeout' }
    Remove-Job -Job $job -Force -ErrorAction SilentlyContinue
    $obj = [ordered]@{
        scanned_at    = Get-OrbitNowIso
        pending_count = if ($res) { [int]$res.count } else { $null }
        titles        = if ($res) { @($res.titles | Select-Object -First 50) } else { @() }
        error         = $err
    }
    $tmp = $wuCache + '.tmp'
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $obj -Compress -Depth 4))
    if (Test-Path -LiteralPath $wuCache) { [IO.File]::Replace($tmp, $wuCache, $null) } else { [IO.File]::Move($tmp, $wuCache) }
    Write-OrbitJson $obj
    return
}

# ---------- Antivirus ----------
$av = $null
try {
    $products = @(Get-CimInstance -Namespace 'root/SecurityCenter2' -ClassName AntiVirusProduct -OperationTimeoutSec 5 -ErrorAction Stop)
    if ($products.Count -gt 0) {
        $list = foreach ($p in $products) {
            # productState: byte 2 (0x..10..) = real-time on; byte 1 (0x....10) = definitions out of date.
            $st = [int]$p.productState
            $on = ((($st -shr 8) -band 0xFF) -band 0x10) -ne 0
            $old = (($st -band 0xFF) -band 0x10) -ne 0
            [ordered]@{ name = [string]$p.displayName; enabled = $on; up_to_date = (-not $old) }
        }
        $pick = @($list | Where-Object { $_.enabled } | Select-Object -First 1)
        if ($pick.Count -eq 0) { $pick = @($list | Select-Object -First 1) }
        $av = $pick[0]
        $av.all = @($list)   # extra: every registered product (e.g. third-party AV + passive Defender)
    }
} catch { }

if ($null -eq $av) {
    try {
        $mp = Get-MpComputerStatus -ErrorAction Stop
        $age = $null; if ($mp.PSObject.Properties['AntivirusSignatureAge']) { $age = [int]$mp.AntivirusSignatureAge }
        $mode = $null; if ($mp.PSObject.Properties['AMRunningMode']) { $mode = [string]$mp.AMRunningMode }
        $av = [ordered]@{
            name       = 'Microsoft Defender Antivirus'
            enabled    = [bool]($mp.AntivirusEnabled -and $mp.RealTimeProtectionEnabled)
            up_to_date = if ($null -ne $age) { $age -le 3 } else { $null }
            signature_age_days = $age
            mode       = $mode
        }
    } catch { }
}

# ---------- Windows Update ----------
$wu = [ordered]@{ pending_count = $null; last_installed_at = $null; reboot_required = $null; scanned_at = $null }
$haveWu = $false
try {
    $au = New-Object -ComObject Microsoft.Update.AutoUpdate
    $d = $au.Results.LastInstallationSuccessDate
    if ($d) { $wu.last_installed_at = ConvertTo-OrbitIso ([datetime]::SpecifyKind([datetime]$d, 'Utc')); $haveWu = $true }
} catch { }
if (-not $wu.last_installed_at) {
    # Fallback 1: local Windows Update history (no network; newest successful install in the last 50 entries).
    try {
        $srch = (New-Object -ComObject Microsoft.Update.Session).CreateUpdateSearcher()
        $n = [int]$srch.GetTotalHistoryCount()
        if ($n -gt 0) {
            $best = $null
            foreach ($h in $srch.QueryHistory(0, [math]::Min($n, 50))) {
                if ([int]$h.Operation -eq 1 -and [int]$h.ResultCode -eq 2 -and $h.Date) {
                    $hd = [datetime]::SpecifyKind([datetime]$h.Date, 'Utc')   # WUA returns UTC
                    if ($null -eq $best -or $hd -gt $best) { $best = $hd }
                }
            }
            if ($best) { $wu.last_installed_at = ConvertTo-OrbitIso $best; $haveWu = $true }
        }
    } catch { }
}
if (-not $wu.last_installed_at) {
    # Fallback 2: newest hotfix date from Win32_QuickFixEngineering (InstalledOn is a M/d/yyyy string).
    try {
        $best = $null
        foreach ($q in @(Get-CimInstance -ClassName Win32_QuickFixEngineering -OperationTimeoutSec 5 -ErrorAction Stop)) {
            $dt = [datetime]::MinValue
            if ($q.InstalledOn -and [datetime]::TryParse([string]$q.InstalledOn, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$dt)) {
                if ($null -eq $best -or $dt -gt $best) { $best = $dt }
            }
        }
        if ($best) { $wu.last_installed_at = ConvertTo-OrbitIso $best; $haveWu = $true }
    } catch { }
}
try { $si = New-Object -ComObject Microsoft.Update.SystemInfo; $wu.reboot_required = [bool]$si.RebootRequired; $haveWu = $true } catch { }
try {
    if (Test-Path -LiteralPath $wuCache) {
        $c = [IO.File]::ReadAllText($wuCache) | ConvertFrom-Json
        $wu.scanned_at = [string]$c.scanned_at
        if ($null -ne $c.pending_count) { $wu.pending_count = [int]$c.pending_count }
        $haveWu = $true
    }
} catch { }

$result = [ordered]@{
    antivirus      = $av
    windows_update = if ($haveWu) { $wu } else { $null }
    collected_at   = Get-OrbitNowIso
}
Write-OrbitJson $result -Depth 5
