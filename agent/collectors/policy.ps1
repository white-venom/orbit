# policy.ps1 - Zabbix key orbit.policy (every 5 min, agent 0.3.0). Read-only, apart from its own cursor file.
# The restrictions on this PC (docs/policy-contract.md section 3). For each known setting: the mode and value the
# dashboard asked for, the value read NOW from the registry / services / Wi-Fi filters, and the state:
#   ok, drift (changed on the PC; the policy task puts it back within 15 min), conflict (put back 3+ times in 24 h),
#   restart_pending, waiting_window, report_only, unlocked, not_supported, error, off.
# It reads the policy engine's last result (C:\ProgramData\Orbit\policy\state.json, task "\Orbit\Orbit Policy") and
# checks every value again, so a value someone changed shows as drift at the next run of this item.
# Also: the USB devices present now (storage first, at most 50) and what was blocked since the previous run (at most
# 50: programs the agent ended, USB / CD / phone storage plugged in while blocked, "would be blocked" in report mode).
# The fixed setting map lives in ..\policy\OrbitPolicy.Common.ps1. Output stays under 60 KB.
# -RegistryRoot / -FactsFile / -NowUtc are for agent\tests\Test-Policy.ps1 only (a test registry root).

param([string]$RegistryRoot = 'HKLM', [string]$FactsFile, [string]$NowUtc)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$out = [ordered]@{
    v = 1; agent = $script:OrbitVersion; edition = $null; policy_version = ''; fetched_at = $null; last_fetch_at = $null; policy_age_seconds = $null
    clock_skew_seconds = $null; stopped = $null; last_error = $null; last_run_failed_at = $null; applied_at = $null; paused = $false
    settings = [ordered]@{}; unlocks = @(); usb_devices = @(); blocked = @(); errors = @()
}
$errors = New-Object System.Collections.Generic.List[string]
try { . (Join-Path (Split-Path -Parent $PSScriptRoot) 'policy\OrbitPolicy.Common.ps1') }
catch {
    $out.errors = @('the agent''s policy files are missing (policy\OrbitPolicy.Common.ps1); reinstall the agent')
    Write-OrbitJson $out
    exit 0
}

$now = [datetime]::UtcNow
if ($NowUtc) { $t = ConvertFrom-PolIso $NowUtc; if ($t) { $now = $t } }
if ($RegistryRoot -eq 'HKLM') { $FactsFile = $null }   # facts can be overridden for a test registry root only

function Get-PolUsbDevices {
    # USB devices present now (Win32_PnPEntity, "USB..." device ids): name, class, storage, vid_pid, plus the instance id
    # (kept for the cursor only). Hubs and composite parents are left out; a pendrive's "USB Mass Storage Device" parent is
    # merged into its disk (the disk's name, the parent's VID:PID).
    $all = @(Get-CimInstance -ClassName Win32_PnPEntity -Filter "PNPDeviceID LIKE 'USB%'" -Property Name, PNPDeviceID, PNPClass, Service -OperationTimeoutSec 8 -ErrorAction Stop)
    $parents = @{}
    foreach ($d in $all) {
        $id = [string]$d.PNPDeviceID
        if ($id -match '^USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})[^\\]*\\(.+)$' -and @('USBSTOR', 'UASPStor') -contains [string]$d.Service) {
            $parents[$Matches[3].ToUpperInvariant()] = @{ VidPid = ('{0}:{1}' -f $Matches[1], $Matches[2]).ToLowerInvariant(); Id = $id; Used = $false }
        }
    }
    $rows = @()
    foreach ($d in $all) {
        $id = [string]$d.PNPDeviceID; $svc = [string]$d.Service; $cls = [string]$d.PNPClass; $name = [string]$d.Name
        if (-not $name -or $id -like 'USB\ROOT_HUB*' -or @('usbhub', 'usbhub3', 'usbccgp') -contains $svc -or ($cls -eq 'USB' -and $name -match '(?i)\bhub\b|host controller')) { continue }
        $vid = $null
        if ($id -match '^USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})') { $vid = ('{0}:{1}' -f $Matches[1], $Matches[2]).ToLowerInvariant() }
        if ($id -like 'USBSTOR\*') {
            $serial = (($id -split '\\')[-1] -replace '&\d+$', '').ToUpperInvariant()
            if ($parents.ContainsKey($serial)) { $vid = $parents[$serial].VidPid; $parents[$serial].Used = $true }
        }
        $storage = (@('DiskDrive', 'CDROM', 'WPD') -contains $cls) -or (@('USBSTOR', 'UASPStor') -contains $svc)
        $rows += [pscustomobject]@{ Id = $id; name = (Get-PolClip $name 160); class = $(if ($cls) { $cls } else { $null }); storage = $storage; vid_pid = $vid }
    }
    $used = @($parents.Values | Where-Object { $_.Used } | ForEach-Object { $_.Id })
    $rows = @($rows | Where-Object { $used -notcontains $_.Id })
    $seen = @{}; $list = @()
    foreach ($r in @($rows | Sort-Object -Property @{ Expression = { -not $_.storage } }, name)) {
        $k = '{0}|{1}|{2}' -f $r.name, $r.class, $r.vid_pid
        if ($seen.ContainsKey($k)) { continue }
        $seen[$k] = $true; $list += $r
    }
    return $list
}

function Get-PolStorageSetting {
    # Which setting covers a storage device: CD/DVD, phones (MTP), else USB storage.
    param($Row)
    if ($Row.class -eq 'CDROM') { return 'cd_dvd' }
    if ($Row.class -eq 'WPD') { return 'phones_storage' }
    return 'usb_storage'
}

try {
    $ctx = New-OrbitPolicyContext -Root $RegistryRoot -DataDir (Get-OrbitDataDir) -PlanOnly -FactsFile $FactsFile
    $ctx.ReadCache = @{}
    $state = Read-PolJsonFile (Join-Path $ctx.PolicyDir 'state.json')
    $out.edition = [string]$ctx.Facts.edition
    if ($state) {
        $out.policy_version = [string](Get-PolProp $state 'policy_version')
        $out.fetched_at = Get-PolProp $state 'fetched_at'
        $out.applied_at = Get-PolProp $state 'applied_at'
        $out.paused = [bool](Get-PolProp $state 'paused')
        foreach ($e in @(Get-PolProp $state 'errors')) { if ($e) { $errors.Add([string]$e) } }
        # Age of the policy in force (C21.4): a PC that can't reach the server keeps its cached policy; the dashboard flags an old one.
        $out.last_fetch_at = $out.fetched_at
        $fa = ConvertFrom-PolIso $out.fetched_at
        if ($fa) { $out.policy_age_seconds = [int][Math]::Max(0, ($now - $fa).TotalSeconds) }
        # Clock difference to the server (C21.5), reported when it is over 5 minutes; unlocks end by the server's clock.
        $skew = [int](Get-PolProp $state 'clock_skew_seconds')
        if ([Math]::Abs($skew) -ge 300) { $out.clock_skew_seconds = $skew }
        $unlockNow = $now.AddSeconds($skew)
        $out.unlocks = @(@(Get-PolProp $state 'unlocks') | Where-Object { $u = ConvertFrom-PolIso (Get-PolProp $_ 'until'); $u -and $u -gt $unlockNow } |
            ForEach-Object { [ordered]@{ id = (Get-PolProp $_ 'id'); setting = (Get-PolProp $_ 'setting'); until = (Get-PolProp $_ 'until') } })
        $stopped = [string](Get-PolProp $state 'stopped')
        if ($stopped) { $out.stopped = $stopped; $errors.Add($stopped) }
        $lastError = [string](Get-PolProp $state 'last_error')
        if ($lastError) { $out.last_error = $lastError; $out.last_run_failed_at = Get-PolProp $state 'last_run_failed_at' }
    }
    $out.settings = Get-OrbitPolicySettingsReport $ctx $state $now
    if ($out.last_error) {
        # The engine failed (damaged before.json, a locked data folder, a bad update...): nothing can be trusted as "ok".
        foreach ($k in @($out.settings.Keys)) {
            if ($out.settings[$k].mode -ne 'off') { $out.settings[$k].state = 'error'; $out.settings[$k].detail = Get-PolClip ('the policy engine failed: ' + $out.last_error) 250 }
        }
        $errors.Add('the policy engine failed: ' + $out.last_error)
    }

    # ---- what was blocked since the previous run: the engine's list (numbered) + storage plugged in while blocked
    $cursorFile = Join-Path (Get-OrbitCacheDir) 'policy-cursor.json'
    $cursor = Read-PolJsonFile $cursorFile
    $firstRun = ($null -eq $cursor)
    $lastSeq = [long](Get-PolProp $cursor 'seq')
    $seenIds = @(Get-PolProp $cursor 'usb_seen')
    $blocked = @()
    $b = Read-PolJsonFile (Join-Path $ctx.PolicyDir 'blocked.json')
    $fileSeq = [long](Get-PolProp $b 'seq')
    if ($fileSeq -lt $lastSeq) { $lastSeq = 0 }   # the list was started again
    foreach ($i in @(@(Get-PolProp $b 'items') | Where-Object { [long](Get-PolProp $_ 'seq') -gt $lastSeq } | Sort-Object { [long](Get-PolProp $_ 'seq') })) {
        if ($blocked.Count -ge 50) { break }
        $blocked += [ordered]@{ at = (Get-PolProp $i 'at'); setting = (Get-PolProp $i 'setting'); what = (Get-PolProp $i 'what') }
        $lastSeq = [long](Get-PolProp $i 'seq')
    }
    $usb = @()
    try { $usb = @(Get-PolUsbDevices) } catch { $errors.Add('USB device list: ' + (Get-PolClip $_.Exception.Message 120)) }
    $nowIds = @($usb | Where-Object { $_.storage } | ForEach-Object { $_.Id })
    if (-not $firstRun) {
        foreach ($r in @($usb | Where-Object { $_.storage -and $seenIds -notcontains $_.Id })) {
            if ($blocked.Count -ge 50) { break }
            $set = Get-PolStorageSetting $r
            $rep = $out.settings[$set]
            if ($null -eq $rep -or $rep.state -notin @('ok', 'report_only')) { continue }
            $how = $null
            switch ([string]$rep.required) {
                'blocked' { $how = '' }
                'read_only' { $how = ' (write blocked)' }
                'company_only' { $how = ' (write blocked unless a company pendrive)' }
                'no_execute' { $how = ' (programs on it blocked)' }
            }
            if ($null -eq $how) { continue }
            if ($rep.state -eq 'report_only') { $how += ' (would be blocked)' }
            $blocked += [ordered]@{ at = (ConvertTo-PolIso $now); setting = $set; what = (Get-PolClip ($r.name + $how) 200) }
        }
    }
    $out.blocked = $blocked
    $out.usb_devices = @($usb | Select-Object -First 50 | ForEach-Object { [ordered]@{ name = $_.name; class = $_.class; storage = [bool]$_.storage; vid_pid = $_.vid_pid } })
    try { Save-PolJsonFile $cursorFile ([ordered]@{ seq = $lastSeq; usb_seen = $nowIds }) } catch { }
} catch {
    $errors.Add('orbit.policy: ' + (Get-PolClip $_.Exception.Message 200))
}
$out.errors = @($errors | Select-Object -Unique | Select-Object -First 20 | ForEach-Object { Get-PolClip $_ 250 })

# Size guard (Zabbix text items take 64 KB): fewer USB devices, blocked items, errors, then shorter details.
$json = ConvertTo-Json -InputObject $out -Depth 8 -Compress
if ($json.Length -gt 60000) { $out.usb_devices = @($out.usb_devices | Select-Object -First 10); $out.blocked = @($out.blocked | Select-Object -First 10); $out.errors = @($out.errors | Select-Object -First 5) }
$json = ConvertTo-Json -InputObject $out -Depth 8 -Compress
if ($json.Length -gt 60000) { foreach ($k in @($out.settings.Keys)) { if ($out.settings[$k].detail) { $out.settings[$k].detail = Get-PolClip $out.settings[$k].detail 60 } } }
Write-OrbitJson $out
