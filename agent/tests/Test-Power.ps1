#Requires -Version 5.1
<#
.SYNOPSIS
    Tests the wake readiness collector (collectors\power.ps1, Zabbix key orbit.power). No admin needed; nothing on this PC
    changes (the collector only reads; its compiled helper goes to a temp data folder, deleted at the end).

.DESCRIPTION
    Plain PowerShell (no Pester).
      1. The real run on this PC, the way Zabbix runs it (new powershell.exe -File): one JSON value with every field, no
         stderr, no timestamp (so "discard unchanged" works), the same value twice, fast enough for a 15-minute item.
      2. Fixtures (-Fixture) for what Windows would answer:
         - the wired card with a default gateway is picked over one without, Wi-Fi is not; its MAC, address, prefix;
         - only Wi-Fi connected: link "wifi", no card, wake settings unknown;
         - "Wake on Magic Packet" off / missing, the vendor shutdown-wake keywords (S5WakeOnLan, EnablePME);
         - Modern Standby (S0 low power idle) without S3; hibernate only with a hibernation file; "Hibernate after" and
           hybrid sleep count only with hibernation; Fast Startup;
         - a part that fails is listed in errors while the rest is still reported;
         - the last sleep and wake pass through.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-Power.ps1
#>
[CmdletBinding()]
param([switch]$Keep)

$ErrorActionPreference = 'Stop'
try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch { }
$Agent = Split-Path -Parent $PSScriptRoot
$Collector = Join-Path $Agent 'collectors\power.ps1'
$Ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$Root = Join-Path $env:TEMP ('orbit-power-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path (Join-Path $Root 'pd') -Force | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Ok = $Ok })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function Invoke-Power([string]$FixtureJson) {
    $env:ORBIT_DATA_DIR = Join-Path $Root 'pd'
    $extra = @()
    if ($FixtureJson) {
        $f = Join-Path $Root ('fx-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.json')
        [IO.File]::WriteAllText($f, $FixtureJson)
        $extra = @('-Fixture', $f)
    }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $Collector @extra 2>&1 } finally { $ErrorActionPreference = $old }
    $sw.Stop()
    $std = @($out | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | ForEach-Object { "$_" }) -join "`n"
    $err = @($out | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] } | ForEach-Object { "$_" }) -join "`n"
    $obj = $null
    try { $obj = $std | ConvertFrom-Json } catch { }
    return [pscustomobject]@{ Out = $std; Err = $err; Json = $obj; Ms = [int]$sw.ElapsedMilliseconds }
}

function Get-Fixture([hashtable]$Over = @{}) {
    # A desktop with two wired cards (only one has a gateway) and Wi-Fi, S3 sleep, no hibernation.
    $fx = [ordered]@{
        adapters = @(
            [ordered]@{ Name = 'Ethernet 2'; Description = 'Realtek PCIe GbE Family Controller'; Guid = '{B}'; PnpId = 'PCI\B'; Medium = 'ethernet'; Connected = $true; Virtual = $false },
            [ordered]@{ Name = 'Ethernet'; Description = 'Intel(R) Ethernet Connection I219-V'; Guid = '{A}'; PnpId = 'PCI\A'; Medium = 'ethernet'; Connected = $true; Virtual = $false },
            [ordered]@{ Name = 'Wi-Fi'; Description = 'Intel(R) Wi-Fi 6 AX201'; Guid = '{W}'; PnpId = 'PCI\W'; Medium = 'wifi'; Connected = $true; Virtual = $false }
        )
        nets = [ordered]@{
            '{A}' = [ordered]@{ Mac = 'AA:BB:CC:00:00:01'; Ip = '192.168.5.20'; Prefix = 24; Gateway = '192.168.5.1'; SpeedMbps = 1000 }
            '{B}' = [ordered]@{ Mac = 'AA:BB:CC:00:00:02'; Ip = '192.168.72.20'; Prefix = 24; Gateway = $null; SpeedMbps = 1000 }
            '{W}' = [ordered]@{ Mac = 'AA:BB:CC:00:00:03'; Ip = '192.168.9.20'; Prefix = 24; Gateway = '192.168.9.1'; SpeedMbps = 433 }
        }
        advanced = @(
            [ordered]@{ Name = 'Ethernet'; RegistryKeyword = '*WakeOnMagicPacket'; RegistryValue = @('1') },
            [ordered]@{ Name = 'Ethernet'; RegistryKeyword = 'EnablePME'; RegistryValue = @('0') },
            [ordered]@{ Name = 'Ethernet 2'; RegistryKeyword = '*WakeOnMagicPacket'; RegistryValue = @('0') }
        )
        wake_armed = $true
        magic_only = $false
        caps = [ordered]@{ s3 = $true; s0 = $false; s4 = $true; hiberfile = $false; hiberboot = $false }
        plan = [ordered]@{ hibernate_after_s = 3600; hybrid_sleep = 1 }
        fast_startup = $false
        history = [ordered]@{ last_sleep = $null; last_wake = $null }
    }
    foreach ($k in $Over.Keys) { $fx[$k] = $Over[$k] }
    return (ConvertTo-Json -InputObject $fx -Depth 6 -Compress)
}

try {
    # ---------------------------------------------------------------- 1. the real run
    $real = Invoke-Power
    $j = $real.Json
    $fields = @('v', 'link', 'wired_present', 'nic', 'wol', 'wake_armed', 'magic_only', 'sleep', 'fast_startup', 'last_sleep', 'last_wake', 'errors')
    $missing = @($fields | Where-Object { $null -eq $j -or -not $j.PSObject.Properties[$_] })
    Add-Result 'real run: one JSON value with every field, no stderr' ($null -ne $j -and $missing.Count -eq 0 -and -not $real.Err) ("missing: $($missing -join ', ') $($real.Err)")
    if ($null -ne $j) {
        $okLink = @('ethernet', 'wifi', 'none') -contains [string]$j.link
        $okWol = ($null -eq $j.nic) -or (@('on', 'off', 'not_supported', 'unknown') -contains [string]$j.wol.magic)
        $okSleep = $j.sleep.PSObject.Properties['s3'] -and $j.sleep.PSObject.Properties['s0_low_power_idle'] -and $j.sleep.PSObject.Properties['hibernate_after_s']
        $okMac = ($null -eq $j.nic) -or ([string]$j.nic.mac -match '^[0-9A-F]{2}(:[0-9A-F]{2}){5}$')
        Add-Result 'real run: link, wake settings, sleep states and the MAC are well formed' ($okLink -and $okWol -and $okSleep -and $okMac) $real.Out
        Add-Result 'real run: no timestamp in the value (the template discards unchanged values)' ($real.Out -notmatch '"(collected_at|checked_at)"')
    }
    $again = Invoke-Power
    Add-Result 'real run: the same value on the next run' ($again.Out -eq $real.Out) $again.Out
    Add-Result "real run: fast enough for a 15-minute item ($($again.Ms) ms incl. powershell.exe start-up)" ($again.Ms -lt 5000)

    # ---------------------------------------------------------------- 2. fixtures
    $r = (Invoke-Power (Get-Fixture)).Json
    Add-Result 'fixture: the wired card with a gateway is picked (not the one without, not Wi-Fi)' (
        $r.link -eq 'ethernet' -and $r.nic.name -eq 'Ethernet' -and $r.nic.mac -eq 'AA:BB:CC:00:00:01' -and $r.nic.ip -eq '192.168.5.20' -and
        [int]$r.nic.prefix -eq 24 -and $r.nic.gateway -eq '192.168.5.1' -and $r.wired_present -eq $true) (ConvertTo-Json $r.nic -Compress)
    Add-Result 'fixture: Wake on Magic Packet on, the Intel power-off keyword (EnablePME) off, no Modern Standby keyword' (
        $r.wol.magic -eq 'on' -and $r.wol.shutdown -eq 'off' -and $r.wol.modern_standby -eq 'not_supported' -and $r.wake_armed -eq $true -and $r.magic_only -eq $false) (ConvertTo-Json $r.wol -Compress)
    Add-Result 'fixture: no hibernation file = no hibernate, so "Hibernate after" and hybrid sleep do not count' (
        $r.sleep.s3 -eq $true -and $r.sleep.s0_low_power_idle -eq $false -and $r.sleep.hibernate -eq $false -and [int]$r.sleep.hibernate_after_s -eq 0 -and $r.sleep.hybrid_sleep -eq $false) (ConvertTo-Json $r.sleep -Compress)
    Add-Result 'fixture: nothing failed' (@($r.errors).Count -eq 0) (@($r.errors) -join '; ')

    # The gateway card's settings: off, and Realtek's shutdown keyword.
    $adv = @(
        [ordered]@{ Name = 'Ethernet'; RegistryKeyword = '*WakeOnMagicPacket'; RegistryValue = @('0') },
        [ordered]@{ Name = 'Ethernet'; RegistryKeyword = 'S5WakeOnLan'; RegistryValue = @('1') },
        [ordered]@{ Name = 'Ethernet'; RegistryKeyword = '*ModernStandbyWoLMagicPacket'; RegistryValue = @('1') }
    )
    $r = (Invoke-Power (Get-Fixture @{ advanced = $adv; wake_armed = $false })).Json
    Add-Result 'fixture: Wake on Magic Packet off, Shutdown Wake-On-LAN on, not armed' ($r.wol.magic -eq 'off' -and $r.wol.shutdown -eq 'on' -and $r.wol.modern_standby -eq 'on' -and $r.wake_armed -eq $false)
    $r = (Invoke-Power (Get-Fixture @{ advanced = @() })).Json
    Add-Result 'fixture: a driver without the setting = not_supported' ($r.wol.magic -eq 'not_supported' -and $r.wol.shutdown -eq 'not_supported')

    # Only Wi-Fi: the wired card is unplugged.
    $ads = @(
        [ordered]@{ Name = 'Ethernet'; Description = 'Intel(R) Ethernet Connection I219-V'; Guid = '{A}'; PnpId = 'PCI\A'; Medium = 'ethernet'; Connected = $false; Virtual = $false },
        [ordered]@{ Name = 'Wi-Fi'; Description = 'Intel(R) Wi-Fi 6 AX201'; Guid = '{W}'; PnpId = 'PCI\W'; Medium = 'wifi'; Connected = $true; Virtual = $false }
    )
    $r = (Invoke-Power (Get-Fixture @{ adapters = $ads })).Json
    Add-Result 'fixture: only Wi-Fi connected = link wifi, no card, wake settings unknown' (
        $r.link -eq 'wifi' -and $null -eq $r.nic -and $r.wired_present -eq $true -and $r.wol.magic -eq 'unknown' -and $null -eq $r.wake_armed)
    $r = (Invoke-Power (Get-Fixture @{ adapters = @($ads[1]) })).Json
    Add-Result 'fixture: a laptop without a wired card = wired_present false' ($r.link -eq 'wifi' -and $r.wired_present -eq $false)

    # Modern Standby, with hibernation after an hour and Fast Startup.
    $caps = [ordered]@{ s3 = $false; s0 = $true; s4 = $true; hiberfile = $true; hiberboot = $true }
    $r = (Invoke-Power (Get-Fixture @{ caps = $caps; fast_startup = $true })).Json
    Add-Result 'fixture: Modern Standby without S3; hibernate after 1 h and hybrid sleep with hibernation; Fast Startup' (
        $r.sleep.s3 -eq $false -and $r.sleep.s0_low_power_idle -eq $true -and $r.sleep.hibernate -eq $true -and [int]$r.sleep.hibernate_after_s -eq 3600 -and
        $r.sleep.hybrid_sleep -eq $true -and $r.fast_startup -eq $true) (ConvertTo-Json $r.sleep -Compress)

    # One part fails: listed, the rest still there.
    $r = (Invoke-Power (Get-Fixture @{ advanced = 'error'; caps = 'error' })).Json
    Add-Result 'fixture: failed parts are listed in errors, the rest is still reported' (
        @($r.errors).Count -eq 2 -and (@($r.errors) -join ' ') -match 'wake on magic packet' -and (@($r.errors) -join ' ') -match 'sleep states' -and
        $r.wol.magic -eq 'unknown' -and $null -eq $r.sleep.s3 -and $r.nic.name -eq 'Ethernet' -and $r.wake_armed -eq $true) (@($r.errors) -join '; ')
    $r = (Invoke-Power (Get-Fixture @{ adapters = 'error' })).Json
    Add-Result 'fixture: no network cards readable = link none, still one value' ($r.link -eq 'none' -and $null -eq $r.nic -and @($r.errors).Count -ge 1)

    # The last sleep and wake.
    $hist = [ordered]@{ last_sleep = [ordered]@{ at = '2026-10-13T12:30:00Z'; state = 'hibernate' }; last_wake = [ordered]@{ at = '2026-10-13T13:02:00Z'; source = 'Power Button' } }
    $r = (Invoke-Power (Get-Fixture @{ history = $hist })).Json
    Add-Result 'fixture: the last sleep (hibernate) and wake (power button) pass through' (
        $r.last_sleep.state -eq 'hibernate' -and $r.last_wake.source -eq 'Power Button' -and $r.last_wake.at -eq '2026-10-13T13:02:00Z')
} catch {
    Add-Result 'test run' $false ("{0} (line {1})" -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber)
} finally {
    Remove-Item Env:\ORBIT_DATA_DIR -ErrorAction SilentlyContinue
    if (-not $Keep) { Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue } else { Write-Host "Kept: $Root" }
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
