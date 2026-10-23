#Requires -Version 5.1
<#
.SYNOPSIS
    Tests the Orbit policy engine (agent 0.3.0, policy\Orbit-Policy.ps1) and the orbit.policy collector. No admin needed.

.DESCRIPTION
    Plain PowerShell (no Pester). Nothing on this PC changes:
      - every registry write goes to a throw-away key HKCU\Software\OrbitPolicyTest-<random> (the engine's -RegistryRoot),
        and the data folder is a new folder in %TEMP%; both are deleted at the end (-Keep keeps them);
      - outside HKLM the engine only simulates services (their start type is written under the test key), netsh Wi-Fi
        filters, AppLocker and ending programs (policy\sim.json), and lists them as planned actions.
    Covered:
      1. Strict check of the server's answer (unknown keys / settings / values / modes ignored and reported; a bad
         format, version or core field refuses the whole answer), "stricter" order, AppLocker rule ids.
      2. Every setting's writes for every value (checked against the contract's table, not the engine's own map).
      3. Before-values and undo (a value the PC had before comes back), report mode changes nothing, unlock expiry by
         the PC's clock, stricter_allowed = false (stricter waits, looser applies), emergency pause, drift -> re-apply,
         conflict after 3 re-applies in 24 h, restart pending, not supported (Home, no Wi-Fi, not an RDP host, old
         build), an invalid entry keeps the last applied state, the cached policy when the server is unreachable,
         -PlanOnly (services, netsh, AppLocker only listed), -RestoreAll, Wi-Fi filters, AppLocker (simulated).
      4. The real HTTPS fetch with the updater's pinned-CA client against a local Node server (skipped without Node):
         right CA + identity, a refused identity (403) and a foreign CA keep the cached policy.
      5. The collector's JSON (contract section 3), drift / conflict / restart_pending as it reports them, blocked items
         reported once, size under 60 KB.
      6. The tray's files for "Ask IT for USB access" (contract section 5): request-token.txt (fresh token, kept while the
         server is unreachable, removed when an answer has none or on -RestoreAll; never in state.json, the log or
         orbit.policy), usb-status.json (blocked / unlocked until / no request in report mode, no_execute or a pause), the
         production ACLs on throw-away files.
      7. The copy report's file (clipboard_log, record-only): clipboard-log.json (metadata by default, the enforced value,
         never held back by the change window, report mode and a pause keep the default, drift, removed on -RestoreAll).

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-Policy.ps1
#>
[CmdletBinding()]
param([switch]$Keep)

$ErrorActionPreference = 'Stop'
try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch { }
$Agent = Split-Path -Parent $PSScriptRoot
$Engine = Join-Path $Agent 'policy\Orbit-Policy.ps1'
$Collector = Join-Path $Agent 'collectors\policy.ps1'
$Ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$Rand = [guid]::NewGuid().ToString('N').Substring(0, 10)
$Root = Join-Path $env:TEMP "orbit-policy-test-$Rand"
$RegName = "OrbitPolicyTest-$Rand"
$RegRoot = "HKCU\Software\$RegName"
$Pd = Join-Path $Root 'pd'
$Pf = Join-Path $Root 'pf'
New-Item -ItemType Directory -Path $Pd, $Pf -Force | Out-Null   # Reset-Test also writes the test policy public key
$script:Results = New-Object System.Collections.Generic.List[object]
$script:VerN = 4096
$script:Now0 = '2026-10-04T10:00:00Z'
$node = $null

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Ok = $Ok })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

# ---------------------------------------------------------------- the contract's table (independent of the engine)
$RSD = 'SOFTWARE\Policies\Microsoft\Windows\RemovableStorageDevices'
$P = @{
    disk = "$RSD\{53f5630d-b6bf-11d0-94f2-00a0c91efb8b}"; cd = "$RSD\{53f56308-b6bf-11d0-94f2-00a0c91efb8b}"
    wpd1 = "$RSD\{6AC27878-A6FA-4155-BA85-F98F491D4F33}"; wpd2 = "$RSD\{F33FDC04-D1AC-4E8E-9A30-19BBD4B108AE}"
    fveSys = 'SYSTEM\CurrentControlSet\Policies\Microsoft\FVE'; fveSw = 'SOFTWARE\Policies\Microsoft\FVE'
    exp = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Explorer'; sys = 'SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
    winsys = 'SOFTWARE\Policies\Microsoft\Windows\System'; ts = 'SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services'
    chrome = 'SOFTWARE\Policies\Google\Chrome'; edge = 'SOFTWARE\Policies\Microsoft\Edge'; brave = 'SOFTWARE\Policies\BraveSoftware\Brave'
    firefox = 'SOFTWARE\Policies\Mozilla\Firefox'; onedrive = 'SOFTWARE\Policies\Microsoft\Windows\OneDrive'
    devinst = 'SOFTWARE\Policies\Microsoft\Windows\DeviceInstall\Restrictions'; svc = 'SYSTEM\CurrentControlSet\Services'
}
$Values = [ordered]@{
    usb_storage = @('allowed', 'no_execute', 'read_only', 'company_only', 'blocked'); cd_dvd = @('allowed', 'blocked'); phones_storage = @('allowed', 'blocked')
    autorun = @('allowed', 'off'); downloads = @('allowed', 'block_malware', 'block_programs', 'block_all'); uploads = @('allowed', 'blocked')
    rdp_clipboard = @('allowed', 'text_in', 'blocked'); rdp_drives = @('allowed', 'blocked'); rdp_devices = @('allowed', 'blocked')
    clipboard_history = @('allowed', 'off'); remote_tools = @('allowed', 'blocked'); wifi_office_only = @('off', 'on'); tethering = @('allowed', 'blocked')
    hotspot = @('allowed', 'blocked'); cloud_drives = @('allowed', 'blocked'); screen_lock = @('off', '120', '30', '10', '1'); clipboard_log = @('off', 'metadata', 'preview')
}

function Get-Expected([string]$Setting, [string]$Value) {
    # @(path, name, data) per value; data $null = the value must not exist. Services start at 3 in the test key.
    $o = $null
    switch ($Setting) {
        'usb_storage' {
            $d = @{ allowed = @($null, $null, $null); no_execute = @($null, $null, 1); read_only = @($null, 1, 1); company_only = @($null, $null, 1); blocked = @(1, 1, 1) }[$Value]
            $o = @(, @($P.disk, 'Deny_Read', $d[0])) + @(, @($P.disk, 'Deny_Write', $d[1])) + @(, @($P.disk, 'Deny_Execute', $d[2]))
            $c = ($Value -eq 'company_only')
            $o += @(, @($P.fveSys, 'RDVDenyWriteAccess', $(if ($c) { 1 })))
            $o += @(, @($P.fveSys, 'RDVDenyCrossOrg', $(if ($c) { 1 })))
            $o += @(, @($P.fveSw, 'IdentificationField', $(if ($c) { 1 })))
            $o += @(, @($P.fveSw, 'IdentificationFieldString', $(if ($c) { 'ORBIT' })))
        }
        'cd_dvd' { $v = $(if ($Value -eq 'blocked') { 1 }); $o = @(@($P.cd, 'Deny_Read', $v), @($P.cd, 'Deny_Write', $v)) }
        'phones_storage' { $v = $(if ($Value -eq 'blocked') { 1 }); $o = @(@($P.wpd1, 'Deny_Read', $v), @($P.wpd1, 'Deny_Write', $v), @($P.wpd2, 'Deny_Read', $v), @($P.wpd2, 'Deny_Write', $v)) }
        'autorun' { $on = ($Value -eq 'off'); $o = @(@($P.exp, 'NoDriveTypeAutoRun', $(if ($on) { 255 })), @($P.exp, 'NoAutorun', $(if ($on) { 1 }))) }
        'downloads' {
            $n = @{ allowed = $null; block_malware = 4; block_programs = 1; block_all = 3 }[$Value]   # "allowed" writes nothing (a clean PC keeps no value)
            $o = @(@($P.chrome, 'DownloadRestrictions', $n), @($P.edge, 'DownloadRestrictions', $n), @($P.brave, 'DownloadRestrictions', $n))
            $all = ($Value -eq 'block_all')
            $o += @(, @($P.firefox, 'DownloadDirectory', $(if ($all) { Join-Path $Pd 'policy\no-downloads' })))
            $o += @(, @($P.firefox, 'PromptForDownloadLocation', $(if ($all) { 0 })))
        }
        'uploads' { $v = $(if ($Value -eq 'blocked') { 0 }); $o = @(@($P.chrome, 'AllowFileSelectionDialogs', $v), @($P.edge, 'AllowFileSelectionDialogs', $v), @($P.brave, 'AllowFileSelectionDialogs', $v), @($P.firefox, 'AllowFileSelectionDialogs', $v)) }
        'rdp_clipboard' {
            $d = @{ allowed = @($null, $null, $null); text_in = @($null, 1, 0); blocked = @(1, $null, $null) }[$Value]
            $o = @(@($P.ts, 'fDisableClip', $d[0]), @($P.ts, 'CSClipLevel', $d[1]), @($P.ts, 'SCClipLevel', $d[2]))
        }
        'rdp_drives' { $o = @(, @($P.ts, 'fDisableCdm', $(if ($Value -eq 'blocked') { 1 }))) }
        'rdp_devices' { $o = @(, @($P.ts, 'fDisablePNPRedir', $(if ($Value -eq 'blocked') { 1 }))) }
        'clipboard_history' { $v = $(if ($Value -eq 'off') { 0 }); $o = @(@($P.winsys, 'AllowClipboardHistory', $v), @($P.winsys, 'AllowCrossDeviceClipboard', $v)) }
        'remote_tools' { $o = @() }
        'wifi_office_only' { $o = @() }
        'hotspot' {
            # Request 143: the PC's own hotspot (icssvc) and Internet Connection Sharing (SharedAccess), apart from tethering.
            $on = ($Value -eq 'blocked')
            $o = @(@("$($P.svc)\icssvc", 'Start', $(if ($on) { 4 } else { 3 })), @("$($P.svc)\SharedAccess", 'Start', $(if ($on) { 4 } else { 3 })))
        }
        'tethering' {
            $on = ($Value -eq 'blocked')
            $o = @(, @($P.devinst, 'DenyDeviceIDs', $(if ($on) { 1 })))
            $ids = [ordered]@{ '9001' = 'USB\Class_E0&SubClass_01&Prot_03'; '9002' = 'USB\Class_EF&SubClass_04&Prot_01'; '9003' = 'USB\MS_COMP_RNDIS'; '9004' = 'USB\Class_02&SubClass_0D' }
            foreach ($k in $ids.Keys) { $o += @(, @("$($P.devinst)\DenyDeviceIDs", $k, $(if ($on) { $ids[$k] }))) }
        }
        'cloud_drives' { $o = @(, @($P.onedrive, 'DisableFileSyncNGSC', $(if ($Value -eq 'blocked') { 1 }))) }
        'screen_lock' { $o = @(, @($P.sys, 'InactivityTimeoutSecs', $(if ($Value -ne 'off') { [int]$Value * 60 }))) }
        'clipboard_log' { $o = @() }   # record-only: no registry value (policy\clipboard-log.json, section 10)
    }
    return , $o
}

# ---------------------------------------------------------------- registry of the test key
function Get-TestValue([string]$Path, [string]$Name) {
    $k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey("Software\$RegName\$Path")
    if (-not $k) { return $null }
    try { if (@($k.GetValueNames()) -notcontains $Name) { return $null }; return $k.GetValue($Name) } finally { $k.Close() }
}
function Set-TestValue([string]$Path, [string]$Name, $Data, [string]$Kind = 'DWord') {
    $k = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey("Software\$RegName\$Path")
    try { $k.SetValue($Name, $Data, [Microsoft.Win32.RegistryValueKind]$Kind) } finally { $k.Close() }
}
function Get-Snapshot {
    # Every value under the test key (keys without values don't count).
    $h = @{}
    $stack = New-Object System.Collections.Stack
    $stack.Push("Software\$RegName")
    while ($stack.Count -gt 0) {
        $kp = $stack.Pop()
        $k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($kp)
        if (-not $k) { continue }
        foreach ($n in $k.GetValueNames()) { $h["$kp|$n"] = '{0}:{1}' -f $k.GetValueKind($n), ((@($k.GetValue($n)) | ForEach-Object { "$_" }) -join ';') }
        foreach ($s in $k.GetSubKeyNames()) { $stack.Push("$kp\$s") }
        $k.Close()
    }
    return $h
}
function Compare-Snapshot($A, $B) {
    $diff = @()
    foreach ($k in $A.Keys) { if (-not $B.ContainsKey($k)) { $diff += "gone: $k" } elseif ($A[$k] -ne $B[$k]) { $diff += "changed: $k $($A[$k]) -> $($B[$k])" } }
    foreach ($k in $B.Keys) { if (-not $A.ContainsKey($k)) { $diff += "new: $k = $($B[$k])" } }
    return , $diff
}
function Test-Expected([string]$Setting, [string]$Value) {
    $bad = @()
    foreach ($e in (Get-Expected $Setting $Value)) {
        $have = Get-TestValue $e[0] $e[1]
        $ok = $(if ($null -eq $e[2]) { $null -eq $have } else { $null -ne $have -and "$have" -eq "$($e[2])" })
        if (-not $ok) { $bad += '{0}\{1} = {2} (want {3})' -f $e[0], $e[1], $(if ($null -eq $have) { 'missing' } else { $have }), $(if ($null -eq $e[2]) { 'missing' } else { $e[2] }) }
    }
    return $bad   # callers wrap it in @()
}

# ---------------------------------------------------------------- runs
$DefaultFacts = [ordered]@{ edition = 'Professional'; home = $false; server = $false; build = 22631; ubr = 4000; role = 'pc'; rdp_host = $true; wlan = $true
    applocker = $true; bitlocker = $true; boot_id = '7'; clip_direction = $true; services = [ordered]@{ USBSTOR = $true; UASPStor = $true; icssvc = $true; SharedAccess = $true } }
$FactsFile = Join-Path $Root 'facts.json'
function Set-Facts([hashtable]$Over = @{}) {
    $f = [ordered]@{}; foreach ($k in $DefaultFacts.Keys) { $f[$k] = $DefaultFacts[$k] }
    foreach ($k in $Over.Keys) { $f[$k] = $Over[$k] }
    [IO.File]::WriteAllText($FactsFile, (ConvertTo-Json -InputObject $f -Depth 4 -Compress))
}
# The test server's signing key (RSA-3072, made once per run): the engine applies only a policy signed with the key in
# <data folder>\policy-pubkey.txt, so every answer the tests serve is signed like the real server does it.
$script:SignKey = New-Object Security.Cryptography.RSACryptoServiceProvider(3072)
$script:SignKey.PersistKeyInCsp = $false
function Get-TestKeyText([Security.Cryptography.RSACryptoServiceProvider]$Key = $script:SignKey) {
    $pp = $Key.ExportParameters($false)
    return (ConvertTo-Json -InputObject ([ordered]@{ alg = 'RSA-PKCS1-SHA256'; key_id = 'test'; n = [Convert]::ToBase64String($pp.Modulus); e = [Convert]::ToBase64String($pp.Exponent) }) -Compress)
}
function Write-TestKey { [IO.File]::WriteAllText((Join-Path $Pd 'policy-pubkey.txt'), (Get-TestKeyText)) }
function New-SignedText([string]$Inner, [Security.Cryptography.RSACryptoServiceProvider]$Key = $script:SignKey) {
    $sig = $Key.SignData((New-Object Text.UTF8Encoding($false)).GetBytes($Inner), 'SHA256')
    return (ConvertTo-Json -InputObject ([ordered]@{ policy = $Inner; sig = [Convert]::ToBase64String($sig); key_id = 'test' }) -Compress)
}
function New-PolicyInner([hashtable]$Settings = @{}, [object[]]$Unlocks = @(), [bool]$Paused = $false, [bool]$Stricter = $true, [string]$Token) {
    $script:VerN++
    $doc = [ordered]@{ format = 1; policy_version = ('{0:x16}' -f $script:VerN); generated_at = '2026-10-04T10:00:00Z'; profile = 'Test profile'
        paused = $Paused; settings = $Settings; unlocks = @($Unlocks); stricter_allowed = $Stricter }
    if ($Token) { $doc['request_token'] = $Token }
    return (ConvertTo-Json -InputObject $doc -Depth 6 -Compress)
}
function New-PolicyText([hashtable]$Settings = @{}, [object[]]$Unlocks = @(), [bool]$Paused = $false, [bool]$Stricter = $true, [string]$Token) {
    return (New-SignedText (New-PolicyInner $Settings $Unlocks $Paused $Stricter $Token))
}
function Invoke-Child([string]$File, [string[]]$ArgList) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $File @ArgList 2>&1 } finally { $ErrorActionPreference = $old }
    $code = $LASTEXITCODE
    $std = @($out | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | ForEach-Object { "$_" }) -join "`n"
    $err = @($out | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] } | ForEach-Object { "$_" }) -join "`n"
    $obj = $null
    $line = @($std -split "`n" | Where-Object { $_.Trim().StartsWith('{') }) | Select-Object -Last 1
    if ($line) { try { $obj = $line | ConvertFrom-Json } catch { } }
    return [pscustomobject]@{ Code = $code; Out = $std; Err = $err; Json = $obj }
}
function Invoke-Engine {
    param([string]$PolicyText, [string]$Now = $script:Now0, [string[]]$Extra = @())
    $a = @('-RegistryRoot', $RegRoot, '-DataDir', $Pd, '-ProgramDir', $Pf, '-FactsFile', $FactsFile, '-NowUtc', $Now, '-GuardSeconds', '0', '-Json')
    if ($PolicyText) { $polIn = Join-Path $Root 'policy-in.json'; [IO.File]::WriteAllText($polIn, $PolicyText); $a += @('-PolicyFile', $polIn) }
    return (Invoke-Child $Engine ($a + $Extra))
}
function Invoke-Report([string]$Now = $script:Now0) {
    $env:ORBIT_DATA_DIR = $Pd
    return (Invoke-Child $Collector @('-RegistryRoot', $RegRoot, '-FactsFile', $FactsFile, '-NowUtc', $Now))
}
function Get-St($Run, [string]$Setting) { try { return [string]$Run.Json.states.$Setting.state } catch { return '?' } }
function Get-Sim { return ([IO.File]::ReadAllText((Join-Path $Pd 'policy\sim.json')) | ConvertFrom-Json) }
function Get-State { return ([IO.File]::ReadAllText((Join-Path $Pd 'policy\state.json')) | ConvertFrom-Json) }
function Reset-Test {
    # A clean test key (services start at 3, like a real PC) and an empty data folder.
    [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree("Software\$RegName", $false)
    foreach ($s in @('USBSTOR', 'UASPStor', 'icssvc', 'SharedAccess')) { Set-TestValue "$($P.svc)\$s" 'Start' 3 }
    if (Test-Path -LiteralPath $Pd) { Remove-Item -LiteralPath $Pd -Recurse -Force }
    New-Item -ItemType Directory -Path $Pd | Out-Null
    Write-TestKey
    Set-Facts
}

try {
    # ============================================================ 1. function-level checks (one child process)
    $unit = @'
param($Agent)
$ErrorActionPreference = 'Stop'
. (Join-Path $Agent 'collectors\OrbitCommon.ps1')
. (Join-Path $Agent 'policy\OrbitPolicy.Common.ps1')
function Emit([string]$n, [bool]$ok, [string]$d = '') { '{0}|{1}|{2}' -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $n, $d }
function J($o) { ConvertTo-Json -InputObject $o -Depth 6 -Compress }
function Base { [ordered]@{ format = 1; policy_version = '0123456789abcdef'; generated_at = '2026-10-04T10:00:00Z'; profile = 'P'; paused = $false
    settings = [ordered]@{ usb_storage = [ordered]@{ mode = 'enforce'; value = 'read_only' } }; unlocks = @(); stricter_allowed = $true } }
$r = ConvertFrom-OrbitPolicyText (J (Base))
Emit 'valid policy accepted without errors' ($null -ne $r.Policy -and $r.Errors.Count -eq 0 -and $r.Policy.settings.usb_storage.value -eq 'read_only') ($r.Errors -join '; ')
$b = Base; $b['extra_field'] = 1
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'unknown top-level key: ignored and reported' ($null -ne $r.Policy -and ($r.Errors -join ';') -match "unknown key 'extra_field'")
$b = Base; $b.settings['usb_storage2'] = [ordered]@{ mode = 'enforce'; value = 'blocked' }
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'unknown setting: ignored and reported' ($null -ne $r.Policy -and -not $r.Policy.settings.Contains('usb_storage2') -and ($r.Errors -join ';') -match "unknown setting 'usb_storage2'")
$b = Base; $b.settings.usb_storage.value = 'everything'
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'unknown value: entry marked invalid (last applied kept) and reported' ($r.Policy.settings.usb_storage.Contains('invalid') -and ($r.Errors -join ';') -match "unknown value 'everything'")
$b = Base; $b.settings.usb_storage.value = 'Blocked'
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'values are case-sensitive (Blocked is not blocked)' ($r.Policy.settings.usb_storage.Contains('invalid'))
$b = Base; $b.settings.usb_storage.mode = 'force'
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'unknown mode: entry invalid and reported' ($r.Policy.settings.usb_storage.Contains('invalid') -and ($r.Errors -join ';') -match "unknown mode 'force'")
$b = Base; $b.settings.usb_storage['note'] = 'x'
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'unknown key inside a setting: ignored and reported, the setting stays valid' (-not $r.Policy.settings.usb_storage.Contains('invalid') -and ($r.Errors -join ';') -match "unknown key 'note'")
foreach ($case in @(@('format', 2, 'format'), @('format', '1', 'format'), @('policy_version', 'XYZ', 'policy_version'), @('paused', 'yes', 'paused'), @('stricter_allowed', 1, 'stricter_allowed'), @('settings', @(1), 'settings'))) {
    $b = Base; $b[$case[0]] = $case[1]
    $r = ConvertFrom-OrbitPolicyText (J $b)
    Emit "bad $($case[0]) ($(J $case[1])): whole answer refused" ($null -eq $r.Policy -and ($r.Errors -join ';') -match "policy refused: .*$($case[2])")
}
$b = Base; $b.Remove('settings'); $r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'settings missing: refused (never read as "everything off")' ($null -eq $r.Policy)
Emit 'not JSON / a JSON list: refused' (($null -eq (ConvertFrom-OrbitPolicyText 'not json{').Policy) -and ($null -eq (ConvertFrom-OrbitPolicyText '[1,2]').Policy))
$b = Base; $b.Remove('stricter_allowed'); $r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'stricter_allowed missing: treated as false and reported' ($null -ne $r.Policy -and $r.Policy.stricter_allowed -eq $false -and ($r.Errors -join ';') -match 'stricter_allowed missing')
$wifi = { param($s) $b = Base; $b.settings['wifi_office_only'] = [ordered]@{ mode = 'enforce'; value = 'on'; ssids = $s }; (ConvertFrom-OrbitPolicyText (J $b)).Policy.settings.wifi_office_only }
Emit 'Wi-Fi on: needs ssids' ((& $wifi $null).Contains('invalid'))
Emit 'Wi-Fi on: a name with a quote is refused (netsh safety)' ((& $wifi @('OFF"ICE')).Contains('invalid'))
Emit 'Wi-Fi on: a name over 32 bytes is refused' ((& $wifi @('A' * 33)).Contains('invalid'))
$ok = & $wifi @('OFFICE-HO', 'OFFICE BR1')
Emit 'Wi-Fi on: valid names kept (with spaces)' (-not $ok.Contains('invalid') -and @($ok.ssids).Count -eq 2)
$one = & $wifi @('ONLY-ONE')
Emit 'Wi-Fi on: a one-name list stays a list' (-not $one.Contains('invalid') -and @($one.ssids).Count -eq 1 -and $one.ssids[0] -eq 'ONLY-ONE')
$sl = { param($v) $b = Base; $b.settings['screen_lock'] = [ordered]@{ mode = 'enforce'; value = $v }; (ConvertFrom-OrbitPolicyText (J $b)).Policy.settings.screen_lock }
Emit 'screen_lock: "0", "121" and the number 10 refused; "120" and "off" accepted' ((& $sl '0').Contains('invalid') -and (& $sl '121').Contains('invalid') -and (& $sl 10).Contains('invalid') -and -not (& $sl '120').Contains('invalid') -and -not (& $sl 'off').Contains('invalid'))
$b = Base; $b.unlocks = @([ordered]@{ id = 1; setting = 'usb_storage'; until = 'tomorrow' }, [ordered]@{ id = 2; setting = 'nope'; until = '2026-10-04T12:00:00Z' }, [ordered]@{ id = 3; setting = 'usb_storage'; until = '2026-10-04T12:30:00Z' })
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'unlocks: bad time / unknown setting ignored and reported, the good one kept' (@($r.Policy.unlocks).Count -eq 1 -and $r.Policy.unlocks[0].id -eq 3 -and ($r.Errors -join ';') -match 'unlock 1' -and ($r.Errors -join ';') -match 'unlock 2')
$T = { param($m, $v, $s) New-PolTarget $m $v $s }
Emit 'stricter: off -> enforce, read_only -> blocked' ((Test-PolStricter 'usb_storage' (& $T 'enforce' 'read_only') (& $T 'off')) -and (Test-PolStricter 'usb_storage' (& $T 'enforce' 'blocked') (& $T 'enforce' 'read_only')))
Emit 'not stricter: blocked -> read_only, enforce -> report, off -> report' (-not (Test-PolStricter 'usb_storage' (& $T 'enforce' 'read_only') (& $T 'enforce' 'blocked')) -and -not (Test-PolStricter 'usb_storage' (& $T 'report' 'blocked') (& $T 'enforce' 'read_only')) -and -not (Test-PolStricter 'usb_storage' (& $T 'report' 'blocked') (& $T 'off')))
Emit 'stricter: screen_lock 10 -> 5 is stricter, 10 -> 15 and -> off are not' ((Test-PolStricter 'screen_lock' (& $T 'enforce' '5') (& $T 'enforce' '10')) -and -not (Test-PolStricter 'screen_lock' (& $T 'enforce' '15') (& $T 'enforce' '10')) -and -not (Test-PolStricter 'screen_lock' (& $T 'enforce' 'off') (& $T 'enforce' '10')))
Emit 'stricter: dropping an office Wi-Fi is stricter, adding one is not' ((Test-PolStricter 'wifi_office_only' (& $T 'enforce' 'on' @('A')) (& $T 'enforce' 'on' @('A', 'B'))) -and -not (Test-PolStricter 'wifi_office_only' (& $T 'enforce' 'on' @('A', 'B')) (& $T 'enforce' 'on' @('A'))))
$id1 = Get-PolRuleId 'deny:anydesk'; $id2 = Get-PolRuleId 'deny:anydesk'; $id3 = Get-PolRuleId 'deny:teamviewer'
Emit 'AppLocker rule ids: fixed per rule, distinct, GUID format' ($id1 -eq $id2 -and $id1 -ne $id3 -and $id1 -match '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
$homeFacts = @{ home = $true; services = @{ USBSTOR = $true; UASPStor = $true } }
$h1 = Get-OrbitDesired -Setting 'usb_storage' -Value 'read_only' -Facts $homeFacts -PolicyDir 'C:\x'
$h2 = Get-OrbitDesired -Setting 'usb_storage' -Value 'blocked' -Facts $homeFacts -PolicyDir 'C:\x'
Emit 'Home: read_only not supported; blocked = USBSTOR + UASPStor start 4' (-not $h1.Supported -and $h2.Supported -and @($h2.Slots | Where-Object { $_.Kind -eq 'svc' -and $_.Data -eq 4 }).Count -eq 2)
$proFacts = @{ home = $false; services = @{ USBSTOR = $true; UASPStor = $true } }
$p1 = Get-OrbitDesired -Setting 'usb_storage' -Value 'blocked' -Facts $proFacts -PolicyDir 'C:\x'
$p2 = Get-OrbitDesired -Setting 'usb_storage' -Value 'read_only' -Facts $proFacts -PolicyDir 'C:\x'
$p3 = Get-OrbitDesired -Setting 'usb_storage' -Value 'blocked' -Facts @{ home = $false; services = @{} } -PolicyDir 'C:\x'
Emit 'Pro: blocked = Removable Disks deny + USB storage drivers off (USB disks that report as fixed)' (@($p1.Slots | Where-Object { $_.Kind -eq 'svc' -and $_.Data -eq 4 }).Count -eq 2 -and @($p1.Slots | Where-Object { $_.Name -eq 'Deny_Write' -and $_.Data -eq 1 }).Count -eq 1)
Emit 'Pro: read_only keeps the drivers on; no driver slot for a service the PC lacks' (@($p2.Slots | Where-Object { $_.Kind -eq 'svc' }).Count -eq 0 -and @($p3.Slots | Where-Object { $_.Kind -eq 'svc' }).Count -eq 0)
# Request 141: a PC whose Windows starts from a USB disk never gets the USB storage drivers turned off.
$ub1 = Get-OrbitDesired -Setting 'usb_storage' -Value 'blocked' -Facts @{ home = $false; usb_boot_disk = $true; services = @{ USBSTOR = $true; UASPStor = $true } } -PolicyDir 'C:\x'
Emit 'USB boot disk, Pro: blocked keeps the Removable Disks deny, never turns the USB drivers off, says why' (@($ub1.Slots | Where-Object { $_.Kind -eq 'svc' }).Count -eq 0 -and @($ub1.Slots | Where-Object { $_.Name -eq 'Deny_Write' -and $_.Data -eq 1 }).Count -eq 1 -and $ub1.Supported -and $ub1.Detail -like '*starts from a USB disk*') "$($ub1.Detail)"
$ub2 = Get-OrbitDesired -Setting 'usb_storage' -Value 'blocked' -Facts @{ home = $true; usb_boot_disk = $true; services = @{ USBSTOR = $true; UASPStor = $true } } -PolicyDir 'C:\x'
Emit 'USB boot disk, Home: blocked can''t be done, the drivers stay on' (-not $ub2.Supported -and @($ub2.Slots | Where-Object { $_.Kind -eq 'svc' }).Count -eq 0 -and $ub2.Detail -like '*stay on*')
$ub3 = Get-OrbitDesired -Setting 'usb_storage' -Value 'blocked' -Facts @{ home = $false; usb_boot_disk = $true; usb_boot_unknown = $true; services = @{ USBSTOR = $true; UASPStor = $true } } -PolicyDir 'C:\x'
Emit 'disks not readable: the drivers stay on to be safe, with that reason' (@($ub3.Slots | Where-Object { $_.Kind -eq 'svc' }).Count -eq 0 -and $ub3.Detail -like '*could not be read*')
# Request 141: renamed / portable copies are matched by the file's own names; nothing else is.
$rt = @($script:PolicyPrograms.remote_tools.Keys); $cl = @($script:PolicyPrograms.cloud_drives.Keys)
Emit 'programs: a renamed AnyDesk (ad.exe, product "AnyDesk") is found' ((Resolve-PolProgramName 'ad' '' 'AnyDesk' $rt) -eq 'anydesk')
Emit 'programs: a renamed TeamViewer is found by its original file name' ((Resolve-PolProgramName 'tool' 'TeamViewer.exe' 'Remote support' $rt) -eq 'teamviewer')
Emit 'programs: Chrome, Orbit''s MeshCentral agent and Windows tools are not matched' ($null -eq (Resolve-PolProgramName 'chrome' 'chrome.exe' 'Google Chrome' ($rt + $cl)) -and $null -eq (Resolve-PolProgramName 'meshagent' 'MeshAgent.exe' 'MeshCentral Agent' $rt) -and $null -eq (Resolve-PolProgramName 'mstsc' 'mstsc.exe' 'MicrosoftÂ® WindowsÂ® Operating System' $rt) -and $null -eq (Resolve-PolProgramName 'quickassist' 'QuickAssist.exe' 'Microsoft Quick Assist' $rt))
Emit 'programs: a cloud drive is matched only when cloud drives are blocked' ($null -eq (Resolve-PolProgramName 'db' '' 'Dropbox' $rt) -and (Resolve-PolProgramName 'db' '' 'Dropbox' $cl) -eq 'dropbox')
$allProg = @(foreach ($s in $script:PolicyPrograms.Keys) { $script:PolicyPrograms[$s].Keys })
Emit 'programs: every product name points at a program on the list' (@($script:PolicyProducts.Values | Where-Object { $allProg -notcontains $_ }).Count -eq 0)
Emit 'programs: more remote tools on the list (Chrome Remote Desktop, ToDesk, Splashtop, ScreenConnect, VNC)' (@(@('remoting_host', 'todesk', 'srstreamer', 'screenconnect.windowsclient', 'vncviewer') | Where-Object { $rt -notcontains $_ }).Count -eq 0)
# Request 143: which programs is picked in the dashboard (items = ticked built-in programs, custom = its own ones).
Emit 'catalog: every program has a key, a name, a group and lower-case exe names; keys are unique' (@(foreach ($s in $script:PolicyCatalog.Keys) { foreach ($k in $script:PolicyCatalog[$s].Keys) { $e = $script:PolicyCatalog[$s][$k]
    if ($k -cnotmatch '^[a-z0-9_]{1,40}$' -or -not $e.name -or @('remote', 'torrent', 'cloud') -notcontains $e.group -or @($e.exe | Where-Object { $_ -cne $_.ToLowerInvariant() -or $_ -like '*.exe' }).Count) { $k } } }).Count -eq 0 -and
    @($script:PolicyCatalog.remote_tools.Keys).Count -ge 25 -and $script:PolicyCatalog.cloud_drives.Contains('onedrive'))
$prog = { param($set, $items, $custom) $b = Base; $e = [ordered]@{ mode = 'enforce'; value = 'blocked' }; if ($null -ne $items) { $e['items'] = $items }; if ($null -ne $custom) { $e['custom'] = $custom }
    $b.settings = [ordered]@{ $set = $e }; ConvertFrom-OrbitPolicyText (J $b) }
$pr = & $prog 'remote_tools' @('anydesk', 'teamviewer') $null
$plan = Get-PolProgramPlan 'remote_tools' $pr.Policy.settings.remote_tools
Emit 'items: only the ticked programs are blocked (AnyDesk + all of TeamViewer''s names)' ($pr.Errors.Count -eq 0 -and $plan.Names.Count -eq 6 -and ($plan.Names -contains 'anydesk') -and ($plan.Names -contains 'tv_w32') -and ($plan.Names -notcontains 'rustdesk')) (($plan.Names -join ',') + ' ' + ($pr.Errors -join '; '))
$pr = & $prog 'remote_tools' $null $null
Emit 'items left out (an older server, or every program ticked): the full built-in list, as before' ((Get-PolProgramPlan 'remote_tools' $pr.Policy.settings.remote_tools).Names.Count -eq $rt.Count -and (Get-PolProgramPlan 'remote_tools' $null).Names.Count -eq $rt.Count)
$pr = & $prog 'remote_tools' @() $null
$tn = $pr.Policy.settings.remote_tools
$tn2 = ConvertTo-PolTarget (ConvertTo-PolPlain ((J $tn) | ConvertFrom-Json))
Emit 'items empty (nothing ticked): no built-in program is blocked, also after state.json (never "all")' ((Get-PolProgramPlan 'remote_tools' $tn).Names.Count -eq 0 -and (Get-PolProgramPlan 'remote_tools' $tn2).Names.Count -eq 0 -and (Test-PolSameTarget $tn $tn2))
$pr = & $prog 'remote_tools' @('anydesk', 'future_tool') $null
Emit 'items: a program this PC Helper does not know is ignored and reported, the rest applies' (-not $pr.Policy.settings.remote_tools.Contains('invalid') -and ($pr.Errors -join ';') -match "program 'future_tool' is not known" -and (Get-PolProgramPlan 'remote_tools' $pr.Policy.settings.remote_tools).Names.Count -eq 1)
Emit 'items: not a list, or a name with odd characters: the entry is invalid (last applied kept)' ((& $prog 'remote_tools' 'anydesk' $null).Policy.settings.remote_tools.Contains('invalid') -and (& $prog 'remote_tools' @('Any Desk') $null).Policy.settings.remote_tools.Contains('invalid'))
$pr = & $prog 'remote_tools' @() @([ordered]@{ name = 'Office VPN tool'; exe = 'VPNTool.exe' }, [ordered]@{ name = 'Notepad'; exe = 'notepad.exe' }, [ordered]@{ name = 'Orbit'; exe = 'zabbix_agent2.exe' })
$plan = Get-PolProgramPlan 'remote_tools' $pr.Policy.settings.remote_tools
Emit 'custom: the dashboard''s own program is blocked by its file name; Windows and Orbit programs are left out and reported' ($plan.Names.Count -eq 1 -and $plan.Names[0] -eq 'vpntool' -and $plan.Labels['vpntool'] -eq 'Office VPN tool (vpntool.exe)' -and ($pr.Errors -join ';') -match "'notepad.exe' is a Windows or Orbit program" -and ($pr.Errors -join ';') -match "'zabbix_agent2.exe' is a Windows or Orbit program") (($plan.Names -join ',') + ' ' + ($pr.Errors -join '; '))
Emit 'custom: a renamed copy is found by the file''s original name' ((Resolve-PolProgramName 'renamed' 'VPNTool.exe' '' @('vpntool')) -eq 'vpntool')
$badCustom = @(@{ name = 'X'; exe = '..\evil.exe' }, @{ name = 'X'; exe = 'C:\Tools\a.exe' }, @{ name = 'X'; exe = 'run.bat' }, @{ name = 'X'; exe = ('a' * 61) + '.exe' }, @{ name = 'Bad"name'; exe = 'a.exe' }, @{ name = ''; exe = 'a.exe' }, @{ name = 'X'; exe = '.exe' })
Emit 'custom: a path, another file type, over 64 characters or an odd name makes the entry invalid' (@($badCustom | Where-Object { -not (& $prog 'remote_tools' @() @([ordered]@{ name = $_.name; exe = $_.exe })).Policy.settings.remote_tools.Contains('invalid') }).Count -eq 0)
Emit 'custom: more than 50 programs make the entry invalid' ((& $prog 'cloud_drives' $null @(1..51 | ForEach-Object { [ordered]@{ name = "P$_"; exe = "p$_.exe" } })).Policy.settings.cloud_drives.Contains('invalid'))
$c1 = (& $prog 'cloud_drives' @('dropbox') $null).Policy.settings.cloud_drives
$cd1 = Get-OrbitDesired -Setting 'cloud_drives' -Value 'blocked' -Facts @{ services = @{} } -PolicyDir 'C:\x' -Target $c1
$cd2 = Get-OrbitDesired -Setting 'cloud_drives' -Value 'blocked' -Facts @{ services = @{} } -PolicyDir 'C:\x'
Emit 'cloud drives: OneDrive unticked leaves Windows'' OneDrive policy alone; ticked (or the full list) sets it' (@($cd1.Slots).Count -eq 0 -and @($cd1.Programs).Count -eq 1 -and @($cd2.Slots | Where-Object { $_.Name -eq 'DisableFileSyncNGSC' -and $_.Data -eq 1 }).Count -eq 1 -and @($cd2.Programs).Count -ge 3)
$PT = { param($items, $custom) New-PolTarget 'enforce' 'blocked' @() @() $items $custom }
Emit 'stricter: a program ticked or added is stricter; one unticked or removed is not' ((Test-PolStricter 'remote_tools' (& $PT 'anydesk teamviewer' @()) (& $PT 'anydesk' @())) -and -not (Test-PolStricter 'remote_tools' (& $PT 'anydesk' @()) (& $PT 'anydesk teamviewer' @())) -and
    (Test-PolStricter 'remote_tools' (& $PT 'anydesk' @(@{ name = 'T'; exe = 't.exe' })) (& $PT 'anydesk' @())) -and -not (Test-PolStricter 'remote_tools' (& $PT '' @()) (& $PT $null @())) -and (Test-PolStricter 'remote_tools' (& $PT $null @()) (& $PT 'anydesk' @())))
$alr = Get-PolAppLockerRules ([ordered]@{ anydesk = 'AnyDesk (anydesk.exe)'; vpntool = 'Office VPN tool (vpntool.exe)' })
Emit 'AppLocker: one deny rule per blocked program (built-in or own) plus allow-all; none for no programs' ($alr.Count -eq 3 -and @($alr.Values | Where-Object { $_.Path -eq '*\vpntool.exe' -and $_.Action -eq 'Deny' }).Count -eq 1 -and (Get-PolAppLockerRules ([ordered]@{})).Count -eq 0)
# Request 143: tethering = a phone's internet over USB; hotspot = this PC's own hotspot. An older server sends no hotspot.
$tf = @{ home = $false; tether_office_link = $false; services = @{ icssvc = $true; SharedAccess = $true } }
$dt = Get-OrbitDesired -Setting 'tethering' -Value 'blocked' -Facts $tf -PolicyDir 'C:\x'
$dh = Get-OrbitDesired -Setting 'hotspot' -Value 'blocked' -Facts $tf -PolicyDir 'C:\x'
Emit 'tethering blocks phone USB adapters only; hotspot turns off icssvc and SharedAccess' (@($dt.Slots | Where-Object { $_.Kind -eq 'svc' }).Count -eq 0 -and @($dt.Slots | Where-Object { $_.Name -eq 'DenyDeviceIDs' }).Count -eq 1 -and @($dh.Slots | Where-Object { $_.Kind -eq 'svc' -and $_.Data -eq 4 }).Count -eq 2 -and @($dh.Slots).Count -eq 2)
$b = Base; $b.settings = [ordered]@{ tethering = [ordered]@{ mode = 'enforce'; value = 'blocked' } }; $b.unlocks = @([ordered]@{ id = 7; setting = 'tethering'; until = '2026-10-04T12:00:00Z' })
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'an older server (no hotspot): the hotspot follows tethering, its unlocks too' ($r.Policy.settings.hotspot.mode -eq 'enforce' -and $r.Policy.settings.hotspot.value -eq 'blocked' -and @($r.Policy.unlocks | Where-Object { $_.setting -eq 'hotspot' -and $_.id -eq 7 }).Count -eq 1 -and $r.Errors.Count -eq 0) ($r.Errors -join '; ')
$b = Base; $b.settings = [ordered]@{ tethering = [ordered]@{ mode = 'enforce'; value = 'blocked' }; hotspot = [ordered]@{ mode = 'enforce'; value = 'allowed' } }; $b.unlocks = @([ordered]@{ id = 8; setting = 'tethering'; until = '2026-10-04T12:00:00Z' })
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'a new server: hotspot is its own setting (tethering''s unlock stays with tethering)' ($r.Policy.settings.hotspot.value -eq 'allowed' -and @($r.Policy.unlocks).Count -eq 1)
$b = Base; $b.settings = [ordered]@{ tethering = [ordered]@{ mode = 'enforce'; value = 'blocked' } }
Emit 'no tethering and no hotspot sent: hotspot off' (-not (ConvertFrom-OrbitPolicyText (J (Base))).Policy.settings.Contains('hotspot'))
# Request 141: company pendrives can't be made by staff on a company_only PC.
$co = Get-OrbitDesired -Setting 'usb_storage' -Value 'company_only' -Facts @{ home = $false; bitlocker = $true; services = @{} } -PolicyDir 'C:\x'
Emit 'company_only: staff may not turn BitLocker on for a pendrive here' (@($co.Slots | Where-Object { $_.Name -eq 'RDVConfigureBDE' -and $_.Data -eq 1 }).Count -eq 1 -and @($co.Slots | Where-Object { $_.Name -eq 'RDVAllowBDE' -and $_.Data -eq 0 }).Count -eq 1)
# Request 141: tethering also stops phones set up before, unless the PC reaches Orbit over such an adapter.
$te1 = Get-OrbitDesired -Setting 'tethering' -Value 'blocked' -Facts @{ home = $false; tether_office_link = $false; services = @{ icssvc = $true; SharedAccess = $true } } -PolicyDir 'C:\x'
$te2 = Get-OrbitDesired -Setting 'tethering' -Value 'blocked' -Facts @{ home = $false; tether_office_link = $true; services = @{ icssvc = $true; SharedAccess = $true } } -PolicyDir 'C:\x'
$te3 = Get-OrbitDesired -Setting 'tethering' -Value 'blocked' -Facts @{ home = $false; services = @{ icssvc = $true; SharedAccess = $true } } -PolicyDir 'C:\x'
$retro = { param($d) @($d.Slots | Where-Object { $_.Name -eq 'DenyDeviceIDsRetroactive' -and $_.Data -eq 1 }).Count }
Emit 'tethering: phones set up before are stopped too' ((& $retro $te1) -eq 1)
Emit 'tethering: not when the PC reaches Orbit over such an adapter, or when that is unknown (says why)' ((& $retro $te2) -eq 0 -and (& $retro $te3) -eq 0 -and $te2.Detail -like '*new phones are blocked*')
$realFacts = Get-OrbitPolicyFacts -Ctx @{ Production = $true }
Emit 'this PC: the tethering check runs (its Orbit link is a normal network card)' ($realFacts.Contains('tether_office_link') -and $realFacts.tether_office_link -eq $false) "tether_office_link=$($realFacts.tether_office_link)"
Emit 'this PC: the USB boot-disk fact is read (internal disk, so no)' ($realFacts.Contains('usb_boot_disk') -and $realFacts.usb_boot_disk -eq $false -and $realFacts.usb_boot_unknown -eq $false) "usb_boot_disk=$($realFacts.usb_boot_disk) unknown=$($realFacts.usb_boot_unknown)"
$all = 0; foreach ($n in $script:PolicyPrograms.Keys) { $all += $script:PolicyPrograms[$n].Count }
Emit 'program list: no Orbit, MeshCentral, PowerShell or Windows process on it' (@($(foreach ($n in $script:PolicyPrograms.Keys) { $script:PolicyPrograms[$n].Keys }) | Where-Object { $_ -match 'orbit|mesh|powershell|explorer|svchost|zabbix' }).Count -eq 0 -and $all -gt 20)
$b = Base; $b['request_token'] = ('0f' * 32); $r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'request_token (64 hex): accepted, no error' ($r.Policy.request_token -eq ('0f' * 32) -and $r.Errors.Count -eq 0) ($r.Errors -join '; ')
$bad = @(('0F' * 32), ('0f' * 31), 'not a token', 42) | ForEach-Object { $b = Base; $b['request_token'] = $_; ConvertFrom-OrbitPolicyText (J $b) }
Emit 'request_token not 64 lower-case hex: ignored and reported, the policy still applies' (@($bad | Where-Object { $null -eq $_.Policy -or $null -ne $_.Policy.request_token -or ($_.Errors -join ';') -notmatch 'request_token is not 64 hex' }).Count -eq 0)
$r = ConvertFrom-OrbitPolicyText (J (Base))
Emit 'request_token left out: none (an older server or an all-off answer)' ($null -eq $r.Policy.request_token -and $r.Errors.Count -eq 0)
# C21.15: the Wi-Fi name rule (the server's clean_ssids refuses the same strings)
$zw = [string][char]0x200B; $lrm = [string][char]0x200E
Emit 'C21.15 Wi-Fi name: trailing backslash, quote, control and Unicode format characters are refused' (-not (Test-PolSsid 'OFFICE\') -and -not (Test-PolSsid 'OFF"ICE') -and -not (Test-PolSsid "OFF`tICE") -and
    -not (Test-PolSsid "OFFICE$zw") -and -not (Test-PolSsid "$($lrm)OFFICE") -and -not (Test-PolSsid '') -and -not (Test-PolSsid ('x' * 33)))
Emit 'C21.15 Wi-Fi name: normal names (spaces, dots, accents, a backslash inside) pass' ((Test-PolSsid 'OFFICE-HO') -and (Test-PolSsid 'Office BR1.5G') -and (Test-PolSsid ('B' + [char]0xFC + 'ro')) -and (Test-PolSsid 'A\B'))
$b = Base; $b.settings = [ordered]@{ wifi_office_only = [ordered]@{ mode = 'enforce'; value = 'on'; ssids = @('GOOD', 'BAD\') } }
$r = ConvertFrom-OrbitPolicyText (J $b)
Emit 'C21.15 a policy with a refused Wi-Fi name marks the entry invalid' ($r.Policy.settings.wifi_office_only.Contains('invalid'))
# websites (PHASE3-PLAN 9a): the site rule equals the server's text_rules.site_problem
$sitesOk = @('youtube.com', '.exact.example.com', 'https://example.com/a/b', 'portal.broker.in:8443/login', '192.168.10.20', 'orbit')
$sitesBad = @('', '*', '*.example.com', 'exa mple.com', 'ftp://x.com', 'x.com:70000', 'UPPER.com', ('a' * 201), "x.com`n", 'a"b.com', 'x.com/a b')
Emit 'websites: site patterns the server saves pass, wildcards / spaces / bad ports / upper case / over 200 characters are refused' (@($sitesOk | Where-Object { -not (Test-PolSite $_) }).Count -eq 0 -and @($sitesBad | Where-Object { Test-PolSite $_ }).Count -eq 0) (($sitesOk | Where-Object { -not (Test-PolSite $_) }) -join ',')
$web = { param($mode, $value, $sites, $allow) $b = Base; $b.settings['websites'] = [ordered]@{ mode = $mode; value = $value; sites = $sites; always_allow = $allow }; $b['unlocks'] = @(); (ConvertFrom-OrbitPolicyText (J $b)).Policy.settings.websites }
$w = & $web 'enforce' 'block' @('a.com', 'b.com') @('orbit')
Emit 'websites: a valid entry is kept (sites in the target list, always_allow in allow)' (-not $w.Contains('invalid') -and @($w.ssids).Count -eq 2 -and @($w.allow).Count -eq 1 -and $w.allow[0] -eq 'orbit')
Emit 'websites: allow only needs at least one site' ((& $web 'enforce' 'allow' @() @('orbit')).Contains('invalid'))
Emit 'websites: an empty block list is fine; a bad site (*) or a bad always_allow entry is refused' (-not (& $web 'enforce' 'block' @() @()).Contains('invalid') -and (& $web 'enforce' 'block' @('*') @()).Contains('invalid') -and (& $web 'enforce' 'block' @('a.com') @('bad host')).Contains('invalid'))
Emit 'websites: more than 900 sites are refused' ((& $web 'enforce' 'block' @(1..901 | ForEach-Object { "s$_.com" }) @()).Contains('invalid'))
Emit 'websites: stricter = more sites on a block list, fewer on an allow-only list, block -> allow' ((Test-PolStricter 'websites' (& $T 'enforce' 'block' @('a.com', 'b.com')) (& $T 'enforce' 'block' @('a.com'))) -and -not (Test-PolStricter 'websites' (& $T 'enforce' 'block' @('a.com')) (& $T 'enforce' 'block' @('a.com', 'b.com'))) -and
    (Test-PolStricter 'websites' (& $T 'enforce' 'allow' @('a.com')) (& $T 'enforce' 'allow' @('a.com', 'b.com'))) -and -not (Test-PolStricter 'websites' (& $T 'enforce' 'allow' @('a.com', 'b.com')) (& $T 'enforce' 'allow' @('a.com'))) -and
    (Test-PolStricter 'websites' (& $T 'enforce' 'allow' @('a.com')) (& $T 'enforce' 'block' @('a.com'))))
$TA = { param($v, $s, $allow) New-PolTarget 'enforce' $v $s $allow }
Emit 'websites: allow only -> block list is stricter only when a blocked site was allowed (same host or a subdomain); fewer always-allowed sites are stricter' (
    (Test-PolStricter 'websites' (& $T 'enforce' 'block' @('m.a.com')) (& $T 'enforce' 'allow' @('a.com', 'b.com'))) -and
    -not (Test-PolStricter 'websites' (& $T 'enforce' 'block' @('z.com')) (& $T 'enforce' 'allow' @('a.com', 'b.com'))) -and
    -not (Test-PolStricter 'websites' (& $T 'enforce' 'block' @('ba.com')) (& $T 'enforce' 'allow' @('a.com'))) -and
    (Test-PolStricter 'websites' (& $TA 'block' @('x.com') @('orbit')) (& $TA 'block' @('x.com') @('orbit', 'nse.com'))) -and
    -not (Test-PolStricter 'websites' (& $TA 'block' @('x.com') @('orbit', 'nse.com')) (& $TA 'block' @('x.com') @('orbit'))))
Emit 'websites: Firefox match patterns (subdomains, scheme, path, exact host, IP, port dropped)' ((ConvertTo-PolFirefoxPattern 'youtube.com') -ceq '*://*.youtube.com/*' -and (ConvertTo-PolFirefoxPattern 'https://x.com/p') -ceq 'https://*.x.com/p*' -and
    (ConvertTo-PolFirefoxPattern '.exact.com') -ceq '*://exact.com/*' -and (ConvertTo-PolFirefoxPattern 'host.in:8443/login') -ceq '*://*.host.in/login*' -and (ConvertTo-PolFirefoxPattern '192.168.1.1') -ceq '*://192.168.1.1/*' -and
    (ConvertTo-PolFirefoxPattern 'httpbin.org') -ceq '*://*.httpbin.org/*' -and (ConvertTo-PolFirefoxPattern 'https-portal.in/x') -ceq '*://*.https-portal.in/x*' -and $null -eq (ConvertTo-PolFirefoxPattern '') -and $null -eq (ConvertTo-PolFirefoxPattern ':8443'))
# C21.3: a hung tool is ended after the timeout (the output is read asynchronously, the wait comes first)
$sw = [Diagnostics.Stopwatch]::StartNew(); $msg = ''
try { [void](Invoke-PolExe 'ping.exe' '-n 30 127.0.0.1' 1500) } catch { $msg = $_.Exception.Message }
$sw.Stop()
Emit 'C21.3 Invoke-PolExe: a tool that does not finish is ended at the timeout and reported (not after 30 s)' ($msg -match 'did not finish' -and $sw.Elapsed.TotalSeconds -lt 10) ("{0:N1} s: $msg" -f $sw.Elapsed.TotalSeconds)
$ok = Invoke-PolExe 'cmd.exe' '/c echo hello'
Emit 'C21.3 Invoke-PolExe: a normal call returns its exit code and text' ($ok.Code -eq 0 -and $ok.Out -eq 'hello') "$($ok.Code) '$($ok.Out)'"
$bad = Invoke-PolExe 'cmd.exe' '/c echo oops 1>&2 & exit 3'
Emit 'C21.3 Invoke-PolExe: a failing call returns its exit code and error text' ($bad.Code -eq 3 -and $bad.Out -match 'oops') "$($bad.Code) '$($bad.Out)'"
# A key another program guards (360 Total Security on DESKTOP-I0ICHHL, 19 Oct): the error names the value and the likely cause.
$aclName = 'OrbitPolicyTest-acl' + [guid]::NewGuid().ToString('N').Substring(0, 6)
$aclCtx = New-OrbitPolicyContext -Root "HKCU\Software\$aclName" -DataDir (Join-Path $env:TEMP $aclName)
$hk = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey("Software\$aclName\SOFTWARE\Policies\Microsoft\Edge")
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
$deny = New-Object Security.AccessControl.RegistryAccessRule($me, [Security.AccessControl.RegistryRights]::SetValue, [Security.AccessControl.AccessControlType]::Deny)
$acl = $hk.GetAccessControl(); $acl.AddAccessRule($deny); $hk.SetAccessControl($acl); $hk.Close()
$msg = ''
try { Write-OrbitRegValue $aclCtx 'SOFTWARE\Policies\Microsoft\Edge' 'DownloadRestrictions' 'DWord' 3 } catch { $msg = $_.Exception.Message }
$hk = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey("Software\$aclName\SOFTWARE\Policies\Microsoft\Edge", [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree, [Security.AccessControl.RegistryRights]::ChangePermissions)
$acl = $hk.GetAccessControl(); [void]$acl.RemoveAccessRule($deny); $hk.SetAccessControl($acl); $hk.Close()
[Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree("Software\$aclName", $false)
Emit 'a refused write names the value and says another program may guard it' ($msg -like 'SOFTWARE\Policies\Microsoft\Edge\DownloadRestrictions: *' -and $msg -match 'protected by another program') $msg
'@
    $unitFile = Join-Path $Root 'unit.ps1'
    [IO.File]::WriteAllText($unitFile, $unit, (New-Object Text.UTF8Encoding($true)))
    $u = Invoke-Child $unitFile @($Agent)
    $seen = 0
    foreach ($l in ($u.Out -split "`n")) {
        $parts = $l.Trim() -split '\|', 3   # not $p: PowerShell names ignore case, and $P is the path table
        if ($parts.Count -eq 3 -and ($parts[0] -eq 'PASS' -or $parts[0] -eq 'FAIL')) { $seen++; Add-Result $parts[1] ($parts[0] -eq 'PASS') $parts[2] }
    }
    if ($u.Code -ne 0 -or $seen -lt 25) { Add-Result 'function-level checks ran to the end' $false "exit $($u.Code), $seen results: $($u.Err)" }

    # ============================================================ 2. every setting, every value (5 runs, then all off)
    Reset-Test
    Set-Facts
    $initial = Get-Snapshot
    for ($k = 0; $k -lt 5; $k++) {
        $s = @{}
        foreach ($n in $Values.Keys) {
            $v = $Values[$n][[Math]::Min($k, $Values[$n].Count - 1)]
            $s[$n] = @{ mode = 'enforce'; value = $v }
            if ($n -eq 'wifi_office_only' -and $v -eq 'on') { $s[$n].ssids = @('OFFICE-HO', 'OFFICE BR1') }
        }
        $r = Invoke-Engine (New-PolicyText $s)
        $notOk = @($Values.Keys | Where-Object { (Get-St $r $_) -ne 'ok' } | ForEach-Object { "$_=$(Get-St $r $_)" })
        Add-Result "run $($k + 1): every setting applied (state ok)" ($r.Code -eq 0 -and $notOk.Count -eq 0) (($notOk -join ', ') + ' ' + $r.Err)
        foreach ($n in $Values.Keys) {
            $v = $Values[$n][[Math]::Min($k, $Values[$n].Count - 1)]
            if ($k -gt 0 -and $Values[$n].Count -le $k) { continue }   # same value as the run before
            $bad = @(Test-Expected $n $v)
            Add-Result "writes: $n = $v" ($bad.Count -eq 0) ($bad -join '; ')
        }
        $sim = Get-Sim
        $wifiOn = ($k -ge 1)
        Add-Result "run $($k + 1): Wi-Fi filters (simulated netsh) $(if ($wifiOn) { 'allow 2 office networks + deny all' } else { 'none' })" (
            [bool]$sim.wlan.denyall -eq $wifiOn -and @($sim.wlan.allow).Count -eq $(if ($wifiOn) { 2 } else { 0 }))
        $rules = @($sim.applocker.rules)
        Add-Result "run $($k + 1): AppLocker rules (simulated) $(if ($wifiOn) { 'allow-all + one deny per program, enforced, AppIDSvc auto' } else { 'none' })" $(if ($wifiOn) {
                $rules.Count -gt 20 -and $sim.applocker.enforcement -eq 'Enabled' -and [int]$sim.appidsvc_start -eq 2 } else { $rules.Count -eq 0 })
        if ($k -eq 1) {
            $acts = @($r.Json.actions | ForEach-Object { $_.text })
            $sysPlanned = @($r.Json.actions | Where-Object { $_.kind -in @('service', 'wifi', 'applocker') -and $_.done -eq $false })
            Add-Result 'system changes outside HKLM are only planned (sc.exe, netsh, AppLocker listed, done=false)' (
                ($acts -contains 'sc.exe config icssvc start= disabled') -and ($acts -contains 'stop service icssvc') -and
                ($acts -contains 'netsh wlan add filter permission=allow ssid="OFFICE BR1" networktype=infrastructure') -and
                ($acts -contains 'netsh wlan add filter permission=denyall networktype=infrastructure') -and
                @($acts | Where-Object { $_ -like 'Set-AppLockerPolicy*' }).Count -eq 1 -and $sysPlanned.Count -ge 5) ("$($sysPlanned.Count) planned")
        }
    }
    $r = Invoke-Engine (New-PolicyText @{})
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    $sim = Get-Sim
    Add-Result 'all settings off: every value back to what the PC had (registry identical), filters and rules gone' ($r.Code -eq 0 -and $diff.Count -eq 0 -and -not [bool]$sim.wlan.denyall -and
        @($sim.wlan.allow).Count -eq 0 -and @($sim.applocker.rules).Count -eq 0 -and [int]$sim.appidsvc_start -eq 3 -and $sim.applocker.enforcement -eq 'NotConfigured') ($diff -join '; ')
    $before = [IO.File]::ReadAllText((Join-Path $Pd 'policy\before.json')).Trim()
    Add-Result 'all settings off: no before-values left' ($before -eq '{}') $before

    # ============================================================ 3. before-values with the PC's own values
    Reset-Test
    Set-TestValue $P.chrome 'DownloadRestrictions' 2
    Set-TestValue $P.disk 'Deny_Read' 1
    Set-TestValue $P.ts 'fDisableCdm' 0
    Set-TestValue $P.exp 'NoDriveTypeAutoRun' 145
    Set-TestValue $P.sys 'InactivityTimeoutSecs' 1200
    $initial = Get-Snapshot
    $r = Invoke-Engine (New-PolicyText @{ downloads = @{ mode = 'enforce'; value = 'block_all' }; usb_storage = @{ mode = 'enforce'; value = 'read_only' }
                                          rdp_drives = @{ mode = 'enforce'; value = 'blocked' }; autorun = @{ mode = 'enforce'; value = 'off' }; screen_lock = @{ mode = 'enforce'; value = '10' } })
    $bad = @(Test-Expected 'downloads' 'block_all') + @(Test-Expected 'usb_storage' 'read_only') + @(Test-Expected 'rdp_drives' 'blocked') + @(Test-Expected 'autorun' 'off') + @(Test-Expected 'screen_lock' '10')
    Add-Result 'enforce over the PC''s own values (own Deny_Read removed for read_only)' ($r.Code -eq 0 -and $bad.Count -eq 0) ($bad -join '; ')
    $r = Invoke-Engine (New-PolicyText @{})
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result 'off: the PC''s own values come back (DownloadRestrictions 2, Deny_Read 1, fDisableCdm 0, autorun 145, lock 20 min)' ($diff.Count -eq 0 -and (Get-TestValue $P.chrome 'DownloadRestrictions') -eq 2 -and
        (Get-TestValue $P.disk 'Deny_Read') -eq 1 -and (Get-TestValue $P.sys 'InactivityTimeoutSecs') -eq 1200) ($diff -join '; ')

    # ============================================================ 4. report mode changes nothing
    Reset-Test
    Set-TestValue $P.sys 'InactivityTimeoutSecs' 900
    $initial = Get-Snapshot
    $s = @{}; foreach ($n in $Values.Keys) { $s[$n] = @{ mode = 'report'; value = $Values[$n][-1] }; if ($n -eq 'wifi_office_only') { $s[$n].ssids = @('OFFICE-HO') } }
    $r = Invoke-Engine (New-PolicyText $s)
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    $sim = Get-Sim
    $notReport = @($Values.Keys | Where-Object { (Get-St $r $_) -ne 'report_only' })
    Add-Result 'report mode: nothing changed (registry, Wi-Fi, AppLocker), every setting report_only' ($diff.Count -eq 0 -and $notReport.Count -eq 0 -and -not [bool]$sim.wlan.denyall -and @($sim.applocker.rules).Count -eq 0) (($diff + $notReport) -join '; ')
    $rep = Invoke-Report
    $sl = $rep.Json.settings.screen_lock
    Add-Result 'report mode: orbit.policy shows required (would set) vs actual (now)' ($sl.state -eq 'report_only' -and $sl.required -eq '1' -and $sl.actual -eq '15' -and $sl.mode -eq 'report' -and
        "$($r.Json.states.screen_lock.detail)" -match 'would change: InactivityTimeoutSecs is 900, should be 60') "$($sl | ConvertTo-Json -Compress) / $($r.Json.states.screen_lock.detail)"

    # ============================================================ 5. unlock ends on the PC's clock
    Reset-Test
    $pol = New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } } -Unlocks @(@{ id = 12; setting = 'usb_storage'; until = '2026-10-04T10:30:00Z' })
    $r = Invoke-Engine $pol '2026-10-04T10:00:00Z'
    Add-Result 'unlock: setting off until the end time (nothing written)' ((Get-St $r 'usb_storage') -eq 'unlocked' -and $null -eq (Get-TestValue $P.disk 'Deny_Read')) "$(Get-St $r 'usb_storage')"
    $rep = Invoke-Report '2026-10-04T10:10:00Z'
    Add-Result 'unlock: orbit.policy lists it with state unlocked' ($rep.Json.settings.usb_storage.state -eq 'unlocked' -and @($rep.Json.unlocks).Count -eq 1 -and $rep.Json.unlocks[0].id -eq 12)
    $r = Invoke-Engine $null '2026-10-04T10:31:00Z' @('-Offline')
    $st = Get-State
    Add-Result 'unlock: re-applied by the PC''s own clock while the server is unreachable (not counted as drift)' ((Get-St $r 'usb_storage') -eq 'ok' -and (Get-TestValue $P.disk 'Deny_Read') -eq 1 -and
        @($st.settings.usb_storage.reapplies).Count -eq 0) "$(Get-St $r 'usb_storage')"

    # ============================================================ 6. stricter_allowed = false
    Reset-Test
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'read_only' }; downloads = @{ mode = 'enforce'; value = 'block_all' } })
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' }; downloads = @{ mode = 'enforce'; value = 'block_programs' }; cd_dvd = @{ mode = 'enforce'; value = 'blocked' } } -Stricter $false)
    $bad = @(Test-Expected 'usb_storage' 'read_only') + @(Test-Expected 'downloads' 'block_programs') + @(Test-Expected 'cd_dvd' 'allowed')
    Add-Result 'stricter_allowed false: stricter changes wait (usb stays read_only, cd_dvd not blocked), looser applies (downloads)' (
        (Get-St $r 'usb_storage') -eq 'waiting_window' -and (Get-St $r 'cd_dvd') -eq 'waiting_window' -and (Get-St $r 'downloads') -eq 'ok' -and $bad.Count -eq 0) ("$(Get-St $r 'usb_storage') $(Get-St $r 'cd_dvd') $(Get-St $r 'downloads') " + ($bad -join '; '))
    $rep = Invoke-Report
    Add-Result 'stricter_allowed false: orbit.policy says waiting_window with the new value as required' ($rep.Json.settings.usb_storage.state -eq 'waiting_window' -and $rep.Json.settings.usb_storage.required -eq 'blocked' -and $rep.Json.settings.usb_storage.actual -eq 'read_only')
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' }; downloads = @{ mode = 'enforce'; value = 'block_programs' }; cd_dvd = @{ mode = 'enforce'; value = 'blocked' } } -Stricter $true)
    $bad = @(Test-Expected 'usb_storage' 'blocked') + @(Test-Expected 'cd_dvd' 'blocked')
    Add-Result 'stricter_allowed true again: the waiting changes are applied' ((Get-St $r 'usb_storage') -eq 'ok' -and $bad.Count -eq 0) ($bad -join '; ')
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'read_only' } } -Stricter $false)
    Add-Result 'stricter_allowed false: an undo (cd_dvd off, usb looser) is applied at once' ((Get-St $r 'usb_storage') -eq 'ok' -and (Get-St $r 'cd_dvd') -eq 'off' -and @(Test-Expected 'cd_dvd' 'allowed').Count -eq 0 -and @(Test-Expected 'usb_storage' 'read_only').Count -eq 0)

    # ============================================================ 7. emergency pause
    Reset-Test
    $initial = Get-Snapshot
    $s = @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' }; tethering = @{ mode = 'enforce'; value = 'blocked' }; wifi_office_only = @{ mode = 'enforce'; value = 'on'; ssids = @('OFFICE-HO') }; screen_lock = @{ mode = 'enforce'; value = '5' } }
    $r = Invoke-Engine (New-PolicyText $s)
    $r = Invoke-Engine (New-PolicyText @{} -Paused $true -Stricter $false)
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    $sim = Get-Sim
    $notOff = @($Values.Keys | Where-Object { (Get-St $r $_) -ne 'off' })
    Add-Result 'pause: every restriction off and every value restored (even with stricter_allowed false)' ($diff.Count -eq 0 -and $notOff.Count -eq 0 -and -not [bool]$sim.wlan.denyall -and "$($r.Json.states.usb_storage.detail)" -match 'pause') (($diff + $notOff) -join '; ')
    $r = Invoke-Engine (New-PolicyText $s -Stricter $false)
    Add-Result 'after a pause on a Trading PC in market hours: re-enforcing waits for the window' ((Get-St $r 'usb_storage') -eq 'waiting_window' -and $null -eq (Get-TestValue $P.disk 'Deny_Read'))

    # ============================================================ 7b. O118: the status goes out right after a run that changed something
    Reset-Test
    $sf = Join-Path $Root 'status-out.json'
    $s = @{ downloads = @{ mode = 'enforce'; value = 'block_programs' }; usb_storage = @{ mode = 'enforce'; value = 'blocked' } }
    $polS = New-PolicyText $s; $polP = New-PolicyText @{} -Paused $true -Stricter $false
    $r = Invoke-Engine $polS -Extra @('-StatusOutFile', $sf)
    $sent = (Test-Path -LiteralPath $sf) -and ([IO.File]::ReadAllText($sf) | ConvertFrom-Json).policy_version -eq $r.Json.policy_version
    Add-Result 'status report: sent right after the run that applied a new policy (the collector''s report, same policy version)' $sent
    $logTxt = [IO.File]::ReadAllText((Join-Path $Pd 'policy\policy.log'))
    Add-Result 'status report: the log says it, and that browsers pick up the download rule when reopened' ($logTxt -match 'status report written' -and $logTxt -match 'browsers pick up the download rule when reopened')
    Remove-Item -LiteralPath $sf -Force -ErrorAction SilentlyContinue
    $r = Invoke-Engine $polS -Extra @('-StatusOutFile', $sf)
    Add-Result 'status report: a run that changed nothing sends nothing' (-not (Test-Path -LiteralPath $sf))
    $r = Invoke-Engine $polP -Extra @('-StatusOutFile', $sf)
    $pausedSent = (Test-Path -LiteralPath $sf) -and ([IO.File]::ReadAllText($sf) | ConvertFrom-Json).paused -eq $true
    Add-Result 'status report: an emergency pause is sent at once, with paused = true' $pausedSent
    Remove-Item -LiteralPath $sf -Force -ErrorAction SilentlyContinue
    $r = Invoke-Engine $polP -Extra @('-StatusOutFile', $sf)
    Add-Result 'status report: the same pause again sends nothing' (-not (Test-Path -LiteralPath $sf))
    Remove-Item -LiteralPath $sf -Force -ErrorAction SilentlyContinue
    $r = Invoke-Engine (New-PolicyText $s) -Extra @('-PlanOnly', '-StatusOutFile', $sf)
    Add-Result 'status report: -PlanOnly never sends' (-not (Test-Path -LiteralPath $sf))
    # ============================================================ 8. drift, re-apply, conflict, restart pending
    Reset-Test
    $pol = New-PolicyText @{ screen_lock = @{ mode = 'enforce'; value = '10' }; usb_storage = @{ mode = 'enforce'; value = 'blocked' } }
    $r = Invoke-Engine $pol
    $rep = Invoke-Report
    Add-Result 'restart pending: storage rules wait for a restart (same boot id)' ($rep.Json.settings.usb_storage.state -eq 'restart_pending' -and $rep.Json.settings.screen_lock.state -eq 'ok') $rep.Json.settings.usb_storage.state
    Set-Facts @{ boot_id = '8' }
    $rep = Invoke-Report
    Add-Result 'restart pending: ok after a restart (new boot id)' ($rep.Json.settings.usb_storage.state -eq 'ok') $rep.Json.settings.usb_storage.state
    Set-TestValue $P.sys 'InactivityTimeoutSecs' 900
    $rep = Invoke-Report
    $sl = $rep.Json.settings.screen_lock
    Add-Result 'drift: a value changed on the PC shows at once (actual 15, "InactivityTimeoutSecs is 900")' ($sl.state -eq 'drift' -and $sl.actual -eq '15' -and $sl.required -eq '10' -and "$($sl.detail)" -match 'InactivityTimeoutSecs is 900') ($sl | ConvertTo-Json -Compress)
    $r = Invoke-Engine $null $script:Now0 @('-Offline')
    $st = Get-State
    Add-Result 'drift: the next run puts it back (from the cached policy) and counts it' ((Get-TestValue $P.sys 'InactivityTimeoutSecs') -eq 600 -and @($st.settings.screen_lock.reapplies).Count -eq 1 -and (Get-St $r 'screen_lock') -eq 'ok')
    Add-Result 'cache: the server unreachable is reported, the cached policy version stays' ($st.policy_version -eq $r.Json.policy_version -and (@($r.Json.errors) -join ';') -match 'server not reachable.*cached policy stays')
    $rep = Invoke-Report
    Add-Result 'drift: ok again after the re-apply' ($rep.Json.settings.screen_lock.state -eq 'ok')
    foreach ($i in 1..2) { Set-TestValue $P.sys 'InactivityTimeoutSecs' (900 + $i); $r = Invoke-Engine $null ('2026-10-04T1{0}:00:00Z' -f $i) @('-Offline') }
    $rep = Invoke-Report '2026-10-04T12:05:00Z'
    Add-Result 'conflict: 3 re-applies in 24 h' ($rep.Json.settings.screen_lock.state -eq 'conflict' -and "$($rep.Json.settings.screen_lock.detail)" -match 're-applied 3 times') "$($rep.Json.settings.screen_lock.state) $($rep.Json.settings.screen_lock.detail)"
    $rep = Invoke-Report '2026-10-05T11:30:00Z'
    Add-Result 'conflict: clears when the re-applies are older than 24 h' ($rep.Json.settings.screen_lock.state -eq 'ok') $rep.Json.settings.screen_lock.state

    # A PC Helper update that adds a value to a setting (22 Oct: "blocked" USB also turns the USB storage drivers off):
    # its first write under the same profile is not drift; a later change on the PC is.
    Reset-Test
    $pol = New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } }
    $r = Invoke-Engine $pol
    $bfu = Join-Path $Pd 'policy\before.json'
    $old = [IO.File]::ReadAllText($bfu) | ConvertFrom-Json
    foreach ($id in @('svc:USBSTOR', 'svc:UASPStor')) { $old.usb_storage.PSObject.Properties.Remove($id) }   # as an older PC Helper left it
    [IO.File]::WriteAllText($bfu, ($old | ConvertTo-Json -Depth 6 -Compress))
    foreach ($s in @('USBSTOR', 'UASPStor')) { Set-TestValue "$($P.svc)\$s" 'Start' 3 }
    $r = Invoke-Engine $pol
    $st = Get-State
    Add-Result 'update adds a value: first write is not drift (drivers off, no re-apply counted)' ((Get-TestValue "$($P.svc)\USBSTOR" 'Start') -eq 4 -and (Get-TestValue "$($P.svc)\UASPStor" 'Start') -eq 4 -and
        @($st.settings.usb_storage.reapplies).Count -eq 0 -and (Get-St $r 'usb_storage') -eq 'ok') "$(Get-St $r 'usb_storage') reapplies=$(@($st.settings.usb_storage.reapplies).Count)"
    Set-TestValue "$($P.svc)\USBSTOR" 'Start' 3
    $r = Invoke-Engine $pol
    $st = Get-State
    Add-Result 'USB drivers turned back on by hand: put back and counted as drift' ((Get-TestValue "$($P.svc)\USBSTOR" 'Start') -eq 4 -and @($st.settings.usb_storage.reapplies).Count -eq 1) "reapplies=$(@($st.settings.usb_storage.reapplies).Count)"

    # ============================================================ 9. invalid entry keeps the last applied state
    Reset-Test
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'read_only' } })
    $bad = New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'Blocked' } }
    $r = Invoke-Engine $bad
    Add-Result 'an invalid value keeps the last applied state (read_only stays) and shows error' ((Get-St $r 'usb_storage') -eq 'error' -and @(Test-Expected 'usb_storage' 'read_only').Count -eq 0 -and (@($r.Json.errors) -join ';') -match "unknown value 'Blocked'")
    $r = Invoke-Engine (New-SignedText '{"format":2}')
    Add-Result 'a refused answer keeps the cached policy in force' ($r.Code -eq 0 -and @(Test-Expected 'usb_storage' 'read_only').Count -eq 0 -and (@($r.Json.errors) -join ';') -match 'policy refused')

    # ============================================================ 9b. integrity signature: only a policy the Orbit server signed is applied
    Reset-Test
    $initial = Get-Snapshot
    $good = New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'read_only' } }
    $r = Invoke-Engine $good
    Add-Result 'signature: a correctly signed policy is applied' ((Get-St $r 'usb_storage') -eq 'ok' -and @(Test-Expected 'usb_storage' 'read_only').Count -eq 0 -and -not ((@($r.Json.errors) -join ';') -match 'signature'))
    $tampered = $good.Replace('read_only', 'blocked')
    $r = Invoke-Engine $tampered
    Add-Result 'signature: a changed policy is refused (error "policy signature not valid"), the cached policy stays in force' ((@($r.Json.errors) -join ';') -match 'policy signature not valid' -and
        @(Test-Expected 'usb_storage' 'read_only').Count -eq 0 -and (Get-St $r 'usb_storage') -eq 'ok') (@($r.Json.errors) -join '; ')
    $plain = New-PolicyInner @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } }
    $r = Invoke-Engine $plain
    Add-Result 'signature: an unsigned policy (plain JSON, no sig) is never applied' ((@($r.Json.errors) -join ';') -match 'policy signature not valid.*no signature' -and @(Test-Expected 'usb_storage' 'read_only').Count -eq 0) (@($r.Json.errors) -join '; ')
    $noSig = (ConvertTo-Json -InputObject ([ordered]@{ policy = $plain; sig = '' }) -Compress)
    $r = Invoke-Engine $noSig
    Add-Result 'signature: an empty signature is refused' ((@($r.Json.errors) -join ';') -match 'policy signature not valid' -and @(Test-Expected 'usb_storage' 'read_only').Count -eq 0)
    $other = New-Object Security.Cryptography.RSACryptoServiceProvider(3072); $other.PersistKeyInCsp = $false
    $r = Invoke-Engine (New-SignedText $plain $other)
    Add-Result 'signature: a policy signed with another key is refused' ((@($r.Json.errors) -join ';') -match 'policy signature not valid.*does not match' -and @(Test-Expected 'usb_storage' 'read_only').Count -eq 0) (@($r.Json.errors) -join '; ')
    $r = Invoke-Engine ($good.Replace('"sig":"', '"sig":"AAAA'))
    Add-Result 'signature: a damaged signature is refused' ((@($r.Json.errors) -join ';') -match 'policy signature not valid' -and @(Test-Expected 'usb_storage' 'read_only').Count -eq 0)
    # The cached copy is verified too: a changed policy\policy.json is not applied (the file is a way in for a local admin tool or malware).
    $cache = Join-Path $Pd 'policy\policy.json'
    [IO.File]::WriteAllText($cache, ([IO.File]::ReadAllText($cache)).Replace('read_only', 'blocked'))
    Set-TestValue $P.sys 'InactivityTimeoutSecs' 900   # something to put back if the cache were used
    $r = Invoke-Engine $null $script:Now0 @('-Offline')
    Add-Result 'signature: a changed cache file is refused (read_only stays, nothing blocked)' ((@($r.Json.errors) -join ';') -match 'cached policy signature not valid' -and @(Test-Expected 'usb_storage' 'read_only').Count -eq 0 -and $null -eq (Get-TestValue $P.disk 'Deny_Read')) (@($r.Json.errors) -join '; ')
    # No key file on this PC: nothing is applied, on a clean PC nothing changes.
    Reset-Test
    Remove-Item -LiteralPath (Join-Path $Pd 'policy-pubkey.txt') -Force
    $initial = Get-Snapshot
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } })
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result 'signature: no policy-pubkey.txt -> a signed policy is not applied either, error says why' ($diff.Count -eq 0 -and (@($r.Json.errors) -join ';') -match 'policy signature not valid.*policy public key') ((@($r.Json.errors) -join '; ') + ($diff -join '; '))
    [IO.File]::WriteAllText((Join-Path $Pd 'policy-pubkey.txt'), '{"alg":"RSA-PKCS1-SHA256","n":"AQAB","e":"AQAB"}')
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } })
    Add-Result 'signature: a too short or damaged key file is refused' ((@($r.Json.errors) -join ';') -match 'policy signature not valid.*shorter than 3072' -and (Compare-Snapshot $initial (Get-Snapshot)).Count -eq 0) (@($r.Json.errors) -join '; ')
    Reset-Test
    $base = Get-Snapshot
    $r = Invoke-Engine $plain $script:Now0 @('-PlanOnly')
    Add-Result 'signature: -PlanOnly with -PolicyFile may preview a plain unsigned file (it changes nothing)' ($r.Code -eq 0 -and -not ((@($r.Json.errors) -join ';') -match 'signature') -and (Get-St $r 'usb_storage') -eq 'ok' -and (Compare-Snapshot $base (Get-Snapshot)).Count -eq 0) ("code $($r.Code) " + (@($r.Json.errors) -join '; ') + ' ' + (@(Compare-Snapshot $base (Get-Snapshot)) -join '; '))

    # ============================================================ 10. not supported
    Reset-Test
    Set-Facts @{ edition = 'Core'; home = $true; rdp_host = $false; wlan = $false; clip_direction = $false; bitlocker = $false }
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'read_only' }; cd_dvd = @{ mode = 'enforce'; value = 'blocked' }; rdp_drives = @{ mode = 'enforce'; value = 'blocked' }
                                          wifi_office_only = @{ mode = 'enforce'; value = 'on'; ssids = @('OFFICE-HO') }; downloads = @{ mode = 'enforce'; value = 'block_programs' } })
    Add-Result 'not supported: Home read_only, Home CD/DVD, not an RDP host, no Wi-Fi (browser policies still work)' ((Get-St $r 'usb_storage') -eq 'not_supported' -and (Get-St $r 'cd_dvd') -eq 'not_supported' -and
        (Get-St $r 'rdp_drives') -eq 'not_supported' -and (Get-St $r 'wifi_office_only') -eq 'not_supported' -and (Get-St $r 'downloads') -eq 'ok' -and $null -eq (Get-TestValue $P.disk 'Deny_Write'))
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } })
    Add-Result 'Home: blocked = USB storage drivers off (USBSTOR + UASPStor start 4), no access rules' ((Get-St $r 'usb_storage') -eq 'ok' -and (Get-TestValue "$($P.svc)\USBSTOR" 'Start') -eq 4 -and
        (Get-TestValue "$($P.svc)\UASPStor" 'Start') -eq 4 -and $null -eq (Get-TestValue $P.disk 'Deny_Read'))
    $rep = Invoke-Report
    Add-Result 'Home: orbit.policy shows blocked / ok (no restart needed for the driver fallback)' ($rep.Json.settings.usb_storage.state -eq 'ok' -and $rep.Json.settings.usb_storage.actual -eq 'blocked' -and $rep.Json.edition -eq 'Core')
    $r = Invoke-Engine (New-PolicyText @{})
    Add-Result 'Home: off puts the drivers back to start 3' ((Get-TestValue "$($P.svc)\USBSTOR" 'Start') -eq 3 -and (Get-TestValue "$($P.svc)\UASPStor" 'Start') -eq 3)
    Set-Facts @{ rdp_host = $true; clip_direction = $false; bitlocker = $false }
    $r = Invoke-Engine (New-PolicyText @{ rdp_clipboard = @{ mode = 'enforce'; value = 'text_in' }; usb_storage = @{ mode = 'enforce'; value = 'company_only' } })
    Add-Result 'not supported: per-direction clipboard on an old build, company pendrives without BitLocker' ((Get-St $r 'rdp_clipboard') -eq 'not_supported' -and (Get-St $r 'usb_storage') -eq 'not_supported' -and
        "$($r.Json.states.rdp_clipboard.detail)" -match 'KB5040437')

    # ============================================================ 11. Wi-Fi filters and AppLocker (simulated)
    Reset-Test
    $simFile = Join-Path $Pd 'policy\sim.json'
    New-Item -ItemType Directory -Path (Join-Path $Pd 'policy') -Force | Out-Null
    [IO.File]::WriteAllText($simFile, '{"wlan":{"denyall":false,"allow":["GUEST-OWN"]},"applocker":{"rules":[],"enforcement":"NotConfigured","foreign":false},"appidsvc_start":3,"processes":["AnyDesk","notepad","dropbox"]}')
    $r = Invoke-Engine (New-PolicyText @{ wifi_office_only = @{ mode = 'enforce'; value = 'on'; ssids = @('OFFICE-HO', 'OFFICE-BR1') }; remote_tools = @{ mode = 'enforce'; value = 'blocked' } })
    $sim = Get-Sim
    Add-Result 'Wi-Fi: office networks allowed, deny all on, the PC''s own allow filter kept' ([bool]$sim.wlan.denyall -and @($sim.wlan.allow).Count -eq 3)
    $r2 = Invoke-Engine (New-PolicyText @{ wifi_office_only = @{ mode = 'enforce'; value = 'on'; ssids = @('OFFICE-HO') }; remote_tools = @{ mode = 'enforce'; value = 'blocked' } })
    $sim = Get-Sim
    Add-Result 'Wi-Fi: a network dropped from the list loses only Orbit''s filter' ([bool]$sim.wlan.denyall -and (@($sim.wlan.allow) -contains 'GUEST-OWN') -and (@($sim.wlan.allow) -contains 'OFFICE-HO') -and (@($sim.wlan.allow) -notcontains 'OFFICE-BR1'))
    $blk = @($r.Json.actions | Where-Object { $_.kind -eq 'program' })
    Add-Result 'remote tools: a running AnyDesk is ended (simulated), notepad and Dropbox (cloud drives off) untouched' ($blk.Count -eq 1 -and $blk[0].text -match 'AnyDesk \(anydesk\.exe\)' -and $blk[0].done -eq $false)
    Add-Result 'remote tools: AppLocker deny rules + allow-all (simulated), state ok' ((Get-St $r 'remote_tools') -eq 'ok' -and $r.Json.applocker.active -eq $true -and @($sim.applocker.rules).Count -eq 52) "rules $(@($sim.applocker.rules).Count) (51 remote tools + allow-all)"
    $rep = Invoke-Report
    $b1 = @($rep.Json.blocked)
    $rep2 = Invoke-Report
    Add-Result 'blocked: the ended program is reported once (remote_tools), not again next time' ($b1.Count -ge 1 -and @($b1 | Where-Object { $_.setting -eq 'remote_tools' -and $_.what -match 'AnyDesk' }).Count -ge 1 -and @($rep2.Json.blocked).Count -eq 0) "$($b1.Count) then $(@($rep2.Json.blocked).Count)"
    Add-Result 'remote tools: orbit.policy actual blocked / ok' ($rep.Json.settings.remote_tools.state -eq 'ok' -and $rep.Json.settings.remote_tools.actual -eq 'blocked' -and $rep.Json.settings.wifi_office_only.actual -eq 'on')
    $r = Invoke-Engine (New-PolicyText @{ cloud_drives = @{ mode = 'report'; value = 'blocked' } })
    $sim = Get-Sim
    $st = Get-State
    Add-Result 'off: Orbit''s Wi-Fi filters and AppLocker rules removed, the PC''s own filter kept, AppIDSvc back to manual' (-not [bool]$sim.wlan.denyall -and @($sim.wlan.allow).Count -eq 1 -and $sim.wlan.allow[0] -eq 'GUEST-OWN' -and
        @($sim.applocker.rules).Count -eq 0 -and [int]$sim.appidsvc_start -eq 3)
    $rep = Invoke-Report
    Add-Result 'report mode: a running Dropbox is reported as "would be blocked"' (@($rep.Json.blocked | Where-Object { $_.what -match 'Dropbox.*would be blocked' -and $_.setting -eq 'cloud_drives' }).Count -eq 1)
    [IO.File]::WriteAllText($simFile, '{"wlan":{"denyall":false,"allow":[]},"applocker":{"rules":[],"enforcement":"Enabled","foreign":true},"appidsvc_start":2,"processes":[]}')
    $r = Invoke-Engine (New-PolicyText @{ remote_tools = @{ mode = 'enforce'; value = 'blocked' } })
    $sim = Get-Sim
    Add-Result 'AppLocker with the PC''s own rules: left alone, the program guard does the job' (@($sim.applocker.rules).Count -eq 0 -and $r.Json.applocker.active -eq $false -and "$($r.Json.states.remote_tools.detail)" -match 'rules of its own' -and (Get-St $r 'remote_tools') -eq 'ok')
    Set-Facts @{ applocker = $false }
    $r = Invoke-Engine (New-PolicyText @{ remote_tools = @{ mode = 'enforce'; value = 'blocked' } })
    $rep = Invoke-Report
    Add-Result 'no AppLocker (Home / old Windows 10): the program guard (heartbeat) keeps it ok' ((Get-St $r 'remote_tools') -eq 'ok' -and $rep.Json.settings.remote_tools.state -eq 'ok' -and "$($r.Json.states.remote_tools.detail)" -match 'not available')
    $rep = Invoke-Report '2026-10-04T10:10:00Z'
    Add-Result 'program guard not running (no heartbeat): orbit.policy shows drift' ($rep.Json.settings.remote_tools.state -eq 'drift') $rep.Json.settings.remote_tools.state

    # ============================================================ 11b. program lists and the hotspot (request 143)
    Reset-Test
    New-Item -ItemType Directory -Path (Join-Path $Pd 'policy') -Force | Out-Null
    [IO.File]::WriteAllText($simFile, '{"wlan":{"denyall":false,"allow":[]},"applocker":{"rules":[],"enforcement":"NotConfigured","foreign":false},"appidsvc_start":3,"processes":["AnyDesk","TeamViewer","notepad"],"process_files":[{"name":"helper2","original":"VPNTool.exe","product":"Office VPN"}]}')
    $own = @(@{ name = 'Office VPN tool'; exe = 'VPNTool.exe' }, @{ name = 'Notepad'; exe = 'notepad.exe' })
    $r = Invoke-Engine (New-PolicyText @{ remote_tools = @{ mode = 'enforce'; value = 'blocked'; items = @('anydesk'); custom = $own } })
    $sim = Get-Sim; $st = Get-State
    $ended = @($r.Json.actions | Where-Object { $_.kind -eq 'program' } | ForEach-Object { $_.text })
    Add-Result 'items: only the ticked AnyDesk is ended, TeamViewer (unticked) and notepad keep running' ((Get-St $r 'remote_tools') -eq 'ok' -and @($ended | Where-Object { $_ -match 'AnyDesk' }).Count -eq 1 -and @($ended | Where-Object { $_ -match 'TeamViewer|notepad' }).Count -eq 0) ($ended -join ' | ')
    Add-Result 'custom: the dashboard''s own program is ended, a renamed copy found by its original file name' (@($ended | Where-Object { $_ -match 'Office VPN tool \(vpntool\.exe\)' }).Count -eq 1) ($ended -join ' | ')
    Add-Result 'custom: AppLocker rules for the ticked and own programs only (allow-all + AnyDesk + own tool), Windows program refused' (@($sim.applocker.rules).Count -eq 3 -and (@($st.programs) -join ',') -eq 'anydesk,vpntool' -and (@($r.Json.errors) -join ';') -match "'notepad.exe' is a Windows or Orbit program") "rules $(@($sim.applocker.rules).Count), programs $(@($st.programs) -join ',')"
    $rep = Invoke-Report
    Add-Result 'items: orbit.policy says blocked / ok for the narrowed list' ($rep.Json.settings.remote_tools.state -eq 'ok' -and $rep.Json.settings.remote_tools.actual -eq 'blocked' -and @($rep.Json.blocked | Where-Object { $_.what -match 'Office VPN tool' -and $_.setting -eq 'remote_tools' }).Count -eq 1)
    $r = Invoke-Engine (New-PolicyText @{ remote_tools = @{ mode = 'enforce'; value = 'blocked' } })
    $sim = Get-Sim
    Add-Result 'items left out again: the full built-in list, the own tool''s AppLocker rule removed' (@($sim.applocker.rules).Count -eq 52 -and @($r.Json.actions | Where-Object { $_.kind -eq 'program' -and $_.text -match 'TeamViewer' }).Count -eq 1) "rules $(@($sim.applocker.rules).Count)"
    [IO.File]::WriteAllText($simFile, '{"wlan":{"denyall":false,"allow":[]},"applocker":{"rules":[],"enforcement":"NotConfigured","foreign":false},"appidsvc_start":3,"processes":["dropbox","megasync"]}')
    $r = Invoke-Engine (New-PolicyText @{ cloud_drives = @{ mode = 'report'; value = 'blocked'; items = @('dropbox') } })
    $rep = Invoke-Report
    Add-Result 'report mode: only the ticked Dropbox is "would be blocked", named in the setting''s line; MEGA (unticked) is not' (@($rep.Json.blocked | Where-Object { $_.what -match 'Dropbox.*would be blocked' }).Count -eq 1 -and @($rep.Json.blocked | Where-Object { $_.what -match 'MEGA' }).Count -eq 0 -and "$($r.Json.states.cloud_drives.detail)" -match 'seen running: Dropbox') "$($r.Json.states.cloud_drives.detail)"
    # The hotspot apart from tethering; an older server sends tethering only.
    Reset-Test
    $r = Invoke-Engine (New-PolicyText @{ tethering = @{ mode = 'enforce'; value = 'blocked' } })
    Add-Result 'an older server (tethering only): the hotspot is turned off as before (icssvc + SharedAccess disabled)' ((Get-St $r 'hotspot') -eq 'ok' -and (Get-TestValue "$($P.svc)\icssvc" 'Start') -eq 4 -and (Get-TestValue "$($P.svc)\SharedAccess" 'Start') -eq 4 -and (Get-TestValue $P.devinst 'DenyDeviceIDs') -eq 1) "hotspot=$(Get-St $r 'hotspot')"
    $r = Invoke-Engine (New-PolicyText @{ tethering = @{ mode = 'enforce'; value = 'blocked' }; hotspot = @{ mode = 'enforce'; value = 'allowed' } })
    Add-Result 'hotspot allowed, tethering blocked: the PC''s hotspot comes back, phone USB adapters stay blocked' ((Get-St $r 'hotspot') -eq 'ok' -and (Get-TestValue "$($P.svc)\icssvc" 'Start') -eq 3 -and (Get-TestValue $P.devinst 'DenyDeviceIDs') -eq 1)
    # The update from PC Helper 0.7.1: its state knows no hotspot and kept the services' before-values under tethering.
    Reset-Test
    $r = Invoke-Engine (New-PolicyText @{ tethering = @{ mode = 'enforce'; value = 'blocked' } })
    $bf = Join-Path $Pd 'policy\before.json'; $sf = Join-Path $Pd 'policy\state.json'
    $bj = [IO.File]::ReadAllText($bf) | ConvertFrom-Json
    # (Not $p as the loop variable: PowerShell names ignore case, and $P is the path table.)
    $teth = [ordered]@{}; foreach ($prop in @($bj.tethering.PSObject.Properties) + @($bj.hotspot.PSObject.Properties)) { $teth[$prop.Name] = $prop.Value }
    $oldBefore = [ordered]@{}; foreach ($prop in $bj.PSObject.Properties) { if ($prop.Name -ne 'hotspot') { $oldBefore[$prop.Name] = $prop.Value } }; $oldBefore['tethering'] = $teth
    [IO.File]::WriteAllText($bf, (ConvertTo-Json -InputObject $oldBefore -Depth 10 -Compress))
    $sj = [IO.File]::ReadAllText($sf) | ConvertFrom-Json
    $sj.settings.PSObject.Properties.Remove('hotspot'); $sj.accepted.PSObject.Properties.Remove('hotspot')
    [IO.File]::WriteAllText($sf, (ConvertTo-Json -InputObject $sj -Depth 12 -Compress))
    $r = Invoke-Engine (New-PolicyText @{ tethering = @{ mode = 'enforce'; value = 'blocked' }; hotspot = @{ mode = 'enforce'; value = 'blocked' } } @() $false $false)
    $bj = [IO.File]::ReadAllText($bf) | ConvertFrom-Json
    Add-Result 'update from 0.7.1 in market hours: the hotspot stays off (not held back as "stricter"), its before-values moved over' ((Get-St $r 'hotspot') -eq 'ok' -and (Get-TestValue "$($P.svc)\icssvc" 'Start') -eq 4 -and $null -ne $bj.hotspot.'svc:icssvc' -and $null -eq $bj.tethering.'svc:icssvc') "hotspot=$(Get-St $r 'hotspot')"
    $r = Invoke-Engine (New-PolicyText @{})
    Add-Result 'update from 0.7.1, then all off: the services'' own start types come back' ((Get-TestValue "$($P.svc)\icssvc" 'Start') -eq 3 -and (Get-TestValue "$($P.svc)\SharedAccess" 'Start') -eq 3 -and $null -eq (Get-TestValue $P.devinst 'DenyDeviceIDs'))

    # ============================================================ 12. -PlanOnly and -RestoreAll
    Reset-Test
    $initial = Get-Snapshot
    $s = @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' }; tethering = @{ mode = 'enforce'; value = 'blocked' }; wifi_office_only = @{ mode = 'enforce'; value = 'on'; ssids = @('OFFICE-HO') }
            remote_tools = @{ mode = 'enforce'; value = 'blocked' } }
    $r = Invoke-Engine (New-PolicyText $s) $script:Now0 @('-PlanOnly')
    $acts = @($r.Json.actions | ForEach-Object { $_.text })
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result '-PlanOnly: lists the registry, sc.exe, netsh and AppLocker changes; nothing done, no state written' ($diff.Count -eq 0 -and @($r.Json.actions | Where-Object { $_.done }).Count -eq 0 -and
        @($acts | Where-Object { $_ -like 'set HKCU\Software\OrbitPolicyTest-*Deny_Read = 1 (DWord)' }).Count -eq 1 -and ($acts -contains 'sc.exe config SharedAccess start= disabled') -and
        ($acts -contains 'netsh wlan add filter permission=allow ssid="OFFICE-HO" networktype=infrastructure') -and @($acts | Where-Object { $_ -like 'Set-AppLockerPolicy*' }).Count -eq 1 -and
        -not (Test-Path -LiteralPath (Join-Path $Pd 'policy\state.json'))) ($diff -join '; ')
    $r = Invoke-Engine (New-PolicyText $s)
    $r = Invoke-Engine $null $script:Now0 @('-RestoreAll')
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    $sim = Get-Sim
    $st = Get-State
    Add-Result '-RestoreAll (uninstall): every value, filter and rule back; program list empty' ($r.Code -eq 0 -and $diff.Count -eq 0 -and -not [bool]$sim.wlan.denyall -and @($sim.applocker.rules).Count -eq 0 -and @($st.programs).Count -eq 0 -and
        ([IO.File]::ReadAllText((Join-Path $Pd 'policy\before.json')).Trim() -eq '{}')) ($diff -join '; ')

    # ============================================================ 12b. the most permissive value never removes the PC's own setting
    Reset-Test
    Set-TestValue $P.exp 'NoDriveTypeAutoRun' 145
    Set-TestValue $P.chrome 'DownloadRestrictions' 2
    Set-TestValue $P.disk 'Deny_Write' 1
    $initial = Get-Snapshot
    $allowAll = @{ autorun = @{ mode = 'enforce'; value = 'allowed' }; downloads = @{ mode = 'enforce'; value = 'allowed' }; usb_storage = @{ mode = 'enforce'; value = 'allowed' } }
    $r = Invoke-Engine (New-PolicyText $allowAll)
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result 'allowed over the PC''s own values: nothing deleted or overwritten, state ok with a note' ($r.Code -eq 0 -and $diff.Count -eq 0 -and (Get-St $r 'autorun') -eq 'ok' -and (Get-St $r 'downloads') -eq 'ok' -and
        "$($r.Json.states.autorun.detail)" -match 'kept the PC''s own setting' -and "$($r.Json.states.downloads.detail)" -match 'kept the PC''s own setting') ($diff -join '; ')
    $rep = Invoke-Report
    Add-Result 'allowed over the PC''s own values: orbit.policy shows ok (not drift) with the note' ($rep.Json.settings.autorun.state -eq 'ok' -and $rep.Json.settings.downloads.state -eq 'ok' -and $rep.Json.settings.usb_storage.state -eq 'ok' -and
        "$($rep.Json.settings.autorun.detail)" -match 'kept the PC''s own setting') "$($rep.Json.settings.autorun.state) $($rep.Json.settings.autorun.detail)"
    $r = Invoke-Engine (New-PolicyText @{ autorun = @{ mode = 'enforce'; value = 'off' }; downloads = @{ mode = 'enforce'; value = 'block_all' }; usb_storage = @{ mode = 'enforce'; value = 'blocked' } })
    $r = Invoke-Engine (New-PolicyText $allowAll)
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result 'enforce then allowed: the PC''s own values are restored, values Orbit created are deleted' ($r.Code -eq 0 -and $diff.Count -eq 0 -and (Get-TestValue $P.exp 'NoDriveTypeAutoRun') -eq 145 -and $null -eq (Get-TestValue $P.exp 'NoAutorun') -and
        (Get-TestValue $P.chrome 'DownloadRestrictions') -eq 2 -and $null -eq (Get-TestValue $P.edge 'DownloadRestrictions') -and (Get-TestValue $P.disk 'Deny_Write') -eq 1 -and $null -eq (Get-TestValue $P.disk 'Deny_Read')) ($diff -join '; ')
    Reset-Test
    $initial = Get-Snapshot
    $r = Invoke-Engine (New-PolicyText $allowAll)
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result 'allowed on a clean PC: nothing written, state ok, no note' ((Get-St $r 'autorun') -eq 'ok' -and $diff.Count -eq 0 -and -not ("$($r.Json.states.autorun.detail)" -match 'kept')) ($diff -join '; ')

    # wifi_office_only: not added when it would cut the PC off the network
    Reset-Test
    $simFile = Join-Path $Pd 'policy\sim.json'
    New-Item -ItemType Directory -Path (Join-Path $Pd 'policy') -Force | Out-Null
    $wifi = New-PolicyText @{ wifi_office_only = @{ mode = 'enforce'; value = 'on'; ssids = @('OFFICE-HO', 'OFFICE-BR1') } }
    [IO.File]::WriteAllText($simFile, '{"wlan":{"denyall":false,"allow":[]},"net":{"wired":false,"ssid":"CAFE-GUEST"}}')
    $r = Invoke-Engine $wifi
    $sim = Get-Sim
    Add-Result 'Wi-Fi limit: no wired link and not on an office network -> no filters, waiting with a note' ((Get-St $r 'wifi_office_only') -eq 'waiting_window' -and -not [bool]$sim.wlan.denyall -and @($sim.wlan.allow).Count -eq 0 -and
        "$($r.Json.states.wifi_office_only.detail)" -match 'cut this PC off') "$(Get-St $r 'wifi_office_only') $($r.Json.states.wifi_office_only.detail)"
    [IO.File]::WriteAllText($simFile, '{"wlan":{"denyall":false,"allow":[]},"net":{"wired":false,"ssid":""}}')
    $r = Invoke-Engine $wifi
    Add-Result 'Wi-Fi limit: not connected to anything -> still waiting' ((Get-St $r 'wifi_office_only') -eq 'waiting_window' -and -not [bool](Get-Sim).wlan.denyall)
    [IO.File]::WriteAllText($simFile, '{"wlan":{"denyall":false,"allow":[]},"net":{"wired":false,"ssid":"OFFICE-BR1"}}')
    $r = Invoke-Engine $wifi
    $sim = Get-Sim
    Add-Result 'Wi-Fi limit: connected to an office network -> filters added' ((Get-St $r 'wifi_office_only') -eq 'ok' -and [bool]$sim.wlan.denyall -and @($sim.wlan.allow).Count -eq 2)
    $r = Invoke-Engine (New-PolicyText @{})
    [IO.File]::WriteAllText($simFile, '{"wlan":{"denyall":false,"allow":[]},"net":{"wired":true,"ssid":"CAFE-GUEST"}}')
    $r = Invoke-Engine $wifi
    $sim = Get-Sim
    Add-Result 'Wi-Fi limit: a working wired connection -> filters added' ((Get-St $r 'wifi_office_only') -eq 'ok' -and [bool]$sim.wlan.denyall -and @($sim.wlan.allow).Count -eq 2)
    $sim = Get-Sim; $sim.net.wired = $false; $sim.net.ssid = 'CAFE-GUEST'
    [IO.File]::WriteAllText($simFile, (ConvertTo-Json -InputObject $sim -Depth 6 -Compress))
    $r = Invoke-Engine $wifi
    Add-Result 'Wi-Fi limit: filters already in place stay (no re-check, still ok)' ((Get-St $r 'wifi_office_only') -eq 'ok' -and [bool](Get-Sim).wlan.denyall)
    $r = Invoke-Engine (New-PolicyText @{})
    $sim = Get-Sim
    Add-Result 'Wi-Fi limit: off removes Orbit''s filters' (-not [bool]$sim.wlan.denyall -and @($sim.wlan.allow).Count -eq 0)

    # ============================================================ 12c. reliability (security review C21)
    $bf = Join-Path $Pd 'policy\before.json'
    # C21.1: -RestoreAll exits 1 when a setting can't be restored; before.json keeps that record
    Reset-Test
    $r = Invoke-Engine (New-PolicyText @{ screen_lock = @{ mode = 'enforce'; value = '10' } })
    $badRec = '{"usb_storage":{"bad":{"kind":"reg","path":"' + ('a' * 300) + '","name":"v","existed":true,"type":"DWord","data":1,"delayed":false}}}'
    [IO.File]::WriteAllText($bf, $badRec)
    $r = Invoke-Engine $null $script:Now0 @('-RestoreAll')
    $st = Get-State
    Add-Result 'C21.1 -RestoreAll: a setting that can''t be restored -> exit 1, its record stays in before.json, state says error' ($r.Code -eq 1 -and ([IO.File]::ReadAllText($bf)).Contains('aaaaaaaaaa') -and
        @($r.Json.restore_failed) -contains 'usb_storage' -and $st.settings.usb_storage.state -eq 'error' -and "$($st.last_error)" -match 'usb_storage' -and
        ([IO.File]::ReadAllText((Join-Path $Pd 'policy\policy.log'))) -match 'NOT everything is undone') "code $($r.Code) $($r.Out)"
    [IO.File]::WriteAllText($bf, '{}')
    $r = Invoke-Engine $null $script:Now0 @('-RestoreAll')
    Add-Result 'C21.1 -RestoreAll: exit 0 again once nothing is left to undo' ($r.Code -eq 0 -and @($r.Json.restore_failed).Count -eq 0)
    $instText = [IO.File]::ReadAllText((Join-Path $Agent 'installer\Install-Orbit.ps1'))
    Add-Result 'C21.1 installer: a failed undo stops the uninstall (exit 3, before.json kept, -Force allowed with a warning)' ($instText -match 'Uninstall STOPPED' -and $instText -match 'UninstallStopped\) \{ exit 3' -and $instText -match 'if \(\$Force\)')

    # C21.2: before.json is on disk before the first write (a crash right after it loses nothing); .bak copy kept
    Reset-Test
    Set-TestValue $P.sys 'InactivityTimeoutSecs' 1200
    $probe = Join-Path $Root 'writeahead-probe.ps1'
    [IO.File]::WriteAllText($probe, @'
param($Engine, $Dir, $Reg, $Facts)
$ErrorActionPreference = 'Stop'
. $Engine -DataDir $Dir -RegistryRoot $Reg
New-Item -ItemType Directory -Path (Join-Path $Dir 'policy') -Force | Out-Null
$ctx = New-OrbitPolicyContext -Root $Reg -DataDir $Dir -FactsFile $Facts
$script:BeforeFile = Join-Path $Dir 'policy\before.json'
function Set-OrbitSlot { throw 'simulated crash at the first write' }
$d = Get-OrbitDesired -Setting 'screen_lock' -Value '10' -Facts $ctx.Facts -PolicyDir $ctx.PolicyDir
$b = [ordered]@{}
$msg = ''
try { [void](Set-OrbitSetting $ctx 'screen_lock' $d $b) } catch { $msg = $_.Exception.Message }
'crash=' + $msg
'saved=' + [IO.File]::ReadAllText($script:BeforeFile)
'@, (New-Object Text.UTF8Encoding($true)))
    $a = Invoke-Child $probe @($Engine, $Pd, $RegRoot, $FactsFile)
    Add-Result 'C21.2 write-ahead: before.json holds the PC''s own value although the first write crashed' ($a.Out -match 'crash=simulated crash' -and $a.Out -match 'saved=\{"screen_lock"' -and $a.Out -match '"data":1200') "$($a.Out) $($a.Err)"
    Reset-Test
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } })
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' }; screen_lock = @{ mode = 'enforce'; value = '10' } })
    Add-Result 'C21.2 before.json.bak: a copy of the last good file is kept' ((Test-Path -LiteralPath "$bf.bak") -and $null -ne ([IO.File]::ReadAllText("$bf.bak") | ConvertFrom-Json))

    # C21.10: a damaged before.json is restored from the .bak; when both are damaged the failure is stored and reported
    [IO.File]::WriteAllText($bf, '{"usb_storage": GARBAGE')
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' }; screen_lock = @{ mode = 'enforce'; value = '10' } })
    $okBefore = $null -ne ([IO.File]::ReadAllText($bf) | ConvertFrom-Json)
    Add-Result 'C21.10 a damaged before.json is replaced by the .bak copy and the run goes on (reported once)' ($r.Code -eq 0 -and $okBefore -and (@($r.Json.errors) -join ';') -match 'restored from the last good copy' -and (Get-St $r 'usb_storage') -eq 'ok') "$($r.Code) $($r.Out)"
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } })
    [IO.File]::WriteAllText($bf, '{"usb_storage": GARBAGE'); [IO.File]::WriteAllText("$bf.bak", 'also {bad')
    $before = Get-Snapshot
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'read_only' } })
    $st = Get-State
    $rep = Invoke-Report
    Add-Result 'C21.10 before.json and .bak both damaged: nothing changes, exit 1, state.json gets last_error, orbit.policy reports error' ($r.Code -eq 1 -and "$($r.Json.failed)" -match 'damaged' -and "$($st.last_error)" -match 'damaged' -and
        (Compare-Snapshot $before (Get-Snapshot)).Count -eq 0 -and $rep.Json.settings.usb_storage.state -eq 'error' -and "$($rep.Json.last_error)" -match 'damaged' -and "$($rep.Json.settings.usb_storage.detail)" -match 'engine failed') "$($r.Code) $($r.Out)"
    Remove-Item -LiteralPath "$bf.bak" -Force
    [IO.File]::WriteAllText($bf, '{}')
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } })
    $rep = Invoke-Report
    Add-Result 'C21.10 after the fix: the next run clears last_error' ($r.Code -eq 0 -and $null -eq (Get-State).last_error -and $null -eq $rep.Json.last_error)

    # C21.4: last_fetch_at / age in orbit.policy; 7 days of 404 -> originals back, "stopped"
    Reset-Test
    Set-TestValue $P.sys 'InactivityTimeoutSecs' 1200
    $initial = Get-Snapshot
    $enf = New-PolicyText @{ screen_lock = @{ mode = 'enforce'; value = '10' }; usb_storage = @{ mode = 'enforce'; value = 'blocked' } }
    $r = Invoke-Engine $enf
    $r = Invoke-Engine $null '2026-10-05T10:00:00Z' @('-SimulateStatus', '404')
    $rep = Invoke-Report '2026-10-05T10:00:00Z'
    Add-Result 'C21.4 a 404 for one day: the cached policy stays; orbit.policy shows last_fetch_at and the policy age (86400 s)' ((Get-TestValue $P.sys 'InactivityTimeoutSecs') -eq 600 -and $rep.Json.last_fetch_at -eq $script:Now0 -and
        $rep.Json.policy_age_seconds -eq 86400 -and $null -eq $rep.Json.stopped) "$($rep.Json.last_fetch_at) $($rep.Json.policy_age_seconds)"
    $r = Invoke-Engine $null '2026-10-13T10:00:00Z' @('-SimulateStatus', '403')
    $rep = Invoke-Report '2026-10-13T10:00:00Z'
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result 'C21.4 after 7 days of 404/403: the originals are restored and orbit.policy says "stopped: this PC is no longer known to Orbit"' ($diff.Count -eq 0 -and (Get-TestValue $P.sys 'InactivityTimeoutSecs') -eq 1200 -and
        "$($rep.Json.stopped)" -match 'no longer known to Orbit' -and $rep.Json.settings.usb_storage.state -eq 'off' -and (@($r.Json.errors) -join ';') -match 'no longer known to Orbit') (($diff + "$($rep.Json.stopped)") -join '; ')
    $r = Invoke-Engine $null '2026-10-13T11:00:00Z' @('-Offline')
    Add-Result 'C21.4 stopped stays stopped while the server is not reachable' ((Get-TestValue $P.sys 'InactivityTimeoutSecs') -eq 1200 -and (Get-St $r 'usb_storage') -eq 'off')
    $r = Invoke-Engine $enf '2026-10-14T10:00:00Z'
    $rep = Invoke-Report '2026-10-14T10:00:00Z'
    Add-Result 'C21.4 a good answer from the server ends "stopped" and the restrictions are enforced again' ((Get-TestValue $P.sys 'InactivityTimeoutSecs') -eq 600 -and $null -eq $rep.Json.stopped -and $rep.Json.settings.usb_storage.state -ne 'off')
    $readme = [IO.File]::ReadAllText((Join-Path $Agent 'README.md'))
    Add-Result 'C21.4 README documents the -RestoreAll emergency run' ($readme -match 'Orbit-Policy\.ps1 -RestoreAll' -and $readme -match '(?i)emergency')

    # C21.5: unlock end times follow the server's clock when the PC's clock is wrong
    Reset-Test
    $pol = New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } } -Unlocks @(@{ id = 31; setting = 'usb_storage'; until = '2026-10-04T10:30:00Z' })
    $r = Invoke-Engine $pol '2026-10-01T10:00:00Z'      # this PC's clock is 3 days behind the server (generated_at 2026-10-04T10:00:00Z)
    $rep = Invoke-Report '2026-10-01T10:00:00Z'
    Add-Result 'C21.5 a PC clock 3 days behind: the unlock is active, and orbit.policy reports the clock difference (259200 s)' ((Get-St $r 'usb_storage') -eq 'unlocked' -and $rep.Json.clock_skew_seconds -eq 259200) "$(Get-St $r 'usb_storage') $($rep.Json.clock_skew_seconds)"
    $r = Invoke-Engine $null '2026-10-01T10:40:00Z' @('-Offline')    # 40 minutes later on that clock = after the unlock's end on the server's clock
    Add-Result 'C21.5 the unlock ends 30 minutes after it was sent, not days later (restriction back on)' ((Get-St $r 'usb_storage') -eq 'ok' -and (Get-TestValue $P.disk 'Deny_Read') -eq 1) "$(Get-St $r 'usb_storage')"
    Reset-Test
    $r = Invoke-Engine $pol '2026-10-04T10:01:00Z'
    $rep = Invoke-Report '2026-10-04T10:01:00Z'
    Add-Result 'C21.5 a PC clock that is right: no difference reported, unlock follows the end time' ((Get-St $r 'usb_storage') -eq 'unlocked' -and $null -eq $rep.Json.clock_skew_seconds)

    # C21.12: "Apply now" while a run holds the lock leaves a marker; the run in progress goes through once more
    Reset-Test
    $r = Invoke-Engine (New-PolicyText @{ screen_lock = @{ mode = 'enforce'; value = '10' } })
    $lockPath = Join-Path $Pd 'policy\policy.lock'
    $marker = Join-Path $Pd 'policy\rerun.flag'
    $held = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    try { $r = Invoke-Engine (New-PolicyText @{ screen_lock = @{ mode = 'enforce'; value = '5' } }) } finally { $held.Dispose() }
    Add-Result 'C21.12 lock held: the run exits 0 without applying, and leaves rerun.flag' ($r.Code -eq 0 -and (Test-Path -LiteralPath $marker) -and (Get-TestValue $P.sys 'InactivityTimeoutSecs') -eq 600 -and
        ([IO.File]::ReadAllText((Join-Path $Pd 'policy\policy.log'))) -match 'will run once more') "code $($r.Code)"
    $r = Invoke-Engine (New-PolicyText @{ screen_lock = @{ mode = 'enforce'; value = '5' } })
    $runs = @(([IO.File]::ReadAllLines((Join-Path $Pd 'policy\policy.log')) | Where-Object { $_ -match 'policy run done' })).Count
    Add-Result 'C21.12 a run that finds rerun.flag at its end runs once more and removes it (never more than once)' ($r.Code -eq 0 -and -not (Test-Path -LiteralPath $marker) -and
        ([IO.File]::ReadAllText((Join-Path $Pd 'policy\policy.log'))) -match 'running once more' -and (Get-TestValue $P.sys 'InactivityTimeoutSecs') -eq 300 -and $runs -ge 3) "runs $runs"
    # a RestoreAll must not say "done" when a run holds the lock
    $held = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    try { $r = Invoke-Engine $null $script:Now0 @('-RestoreAll') } finally { $held.Dispose() }
    Add-Result 'C21.12 -RestoreAll while another run holds the lock: exit 1 (nothing undone), not a false "undone"' ($r.Code -eq 1 -and (Get-TestValue $P.sys 'InactivityTimeoutSecs') -eq 300) "code $($r.Code)"

    # C21.13: the sign-in run is skipped when the last run is under 2 minutes old
    Reset-Test
    $pol = New-PolicyText @{ screen_lock = @{ mode = 'enforce'; value = '10' } }
    $r = Invoke-Engine $pol '2026-10-04T10:00:00Z'
    $r = Invoke-Engine $pol '2026-10-04T10:01:00Z' @('-OnSignIn')
    $a1 = (Get-State).applied_at
    $r = Invoke-Engine $pol '2026-10-04T10:03:00Z' @('-OnSignIn')
    $a2 = (Get-State).applied_at
    Add-Result 'C21.13 sign-in run: skipped when the last run is under 2 minutes old, runs when it is older' ($a1 -eq '2026-10-04T10:00:00Z' -and $a2 -eq '2026-10-04T10:03:00Z' -and $r.Code -eq 0) "$a1 $a2"
    $instText = [IO.File]::ReadAllText((Join-Path $Agent 'installer\Install-Orbit.ps1'))
    Add-Result 'C21.13 installer: the sign-in trigger is its own task that passes -OnSignIn' ($instText -match "PolicySignInTaskName = 'Orbit Policy Sign-in'" -and $instText -match '-OnSignIn')

    # C21.11: an upgrade disables the policy tasks and waits for the run lock before replacing the files
    $copy = [regex]::Match($instText, '(?s)function Copy-OrbitFiles \{.*?\n\}').Value
    Add-Result 'C21.11 installer: Copy-OrbitFiles suspends the policy tasks (and waits for the lock) and enables them again in a finally' ($copy -match 'Suspend-OrbitPolicyTasks' -and $copy -match 'finally \{ if \(\$policyPaused\) \{ Resume-OrbitPolicyTasks' -and $instText -match '(?s)function Suspend-OrbitPolicyTasks.*policy\.lock')

    # ============================================================ 12d. websites: block list, allow only, undo, report mode
    Reset-Test
    $LB = "$($P.chrome)\URLBlocklist"; $LA = "$($P.chrome)\URLAllowlist"
    Set-TestValue $LB '1' 'own.example' 'String'   # the PC's own first entry: Orbit overwrites it and puts it back
    $initial = Get-Snapshot
    $W = { param($v, $sites, $allow, $mode = 'enforce') @{ websites = @{ mode = $mode; value = $v; sites = @($sites); always_allow = @($allow) } } }
    $r = Invoke-Engine (New-PolicyText (& $W 'block' @('youtube.com', 'facebook.com') @('orbit', 'mesh.orbit')))
    $bad = @()
    foreach ($b in @($P.chrome, $P.edge, $P.brave)) {
        if ((Get-TestValue "$b\URLBlocklist" '1') -ne 'youtube.com' -or (Get-TestValue "$b\URLBlocklist" '2') -ne 'facebook.com') { $bad += "$b blocklist" }
        if ((Get-TestValue "$b\URLAllowlist" '1') -ne 'orbit' -or (Get-TestValue "$b\URLAllowlist" '2') -ne 'mesh.orbit') { $bad += "$b allowlist" }
    }
    if ((Get-TestValue "$($P.firefox)\WebsiteFilter\Block" '1') -ne '*://*.youtube.com/*' -or (Get-TestValue "$($P.firefox)\WebsiteFilter\Block" '2') -ne '*://*.facebook.com/*') { $bad += 'firefox block' }
    if ((Get-TestValue "$($P.firefox)\WebsiteFilter\Exceptions" '1') -ne '*://*.orbit/*') { $bad += 'firefox exceptions' }
    Add-Result 'websites block list: Chrome / Edge / Brave URLBlocklist + URLAllowlist (Orbit always allowed), Firefox WebsiteFilter patterns' ($r.Code -eq 0 -and (Get-St $r 'websites') -eq 'ok' -and $bad.Count -eq 0) (($bad -join '; ') + ' ' + (Get-St $r 'websites'))
    $rep = Invoke-Report
    Add-Result 'websites: orbit.policy reports actual "block" and state ok' ($rep.Json.settings.websites.actual -eq 'block' -and $rep.Json.settings.websites.state -eq 'ok') "$($rep.Json.settings.websites.actual) $($rep.Json.settings.websites.state)"
    # Drift: someone removes the first entry.
    [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey("Software\$RegName\$LB", $true).DeleteValue('1')
    $rep = Invoke-Report
    Add-Result 'websites: a removed list entry shows as drift' ($rep.Json.settings.websites.state -eq 'drift') "$($rep.Json.settings.websites.state)"
    # The list shrinks and switches to allow only: stale entries go (back to what the PC had), the list is replaced.
    $r = Invoke-Engine (New-PolicyText (& $W 'allow' @('broker.in') @('orbit')))
    $bad = @()
    if ((Get-TestValue $LB '1') -ne '*' -or $null -ne (Get-TestValue $LB '2')) { $bad += 'blocklist is not just *' }
    if ((Get-TestValue $LA '1') -ne 'broker.in' -or (Get-TestValue $LA '2') -ne 'orbit' -or $null -ne (Get-TestValue $LA '3')) { $bad += 'allowlist' }
    if ((Get-TestValue "$($P.firefox)\WebsiteFilter\Block" '1') -ne '<all_urls>' -or $null -ne (Get-TestValue "$($P.firefox)\WebsiteFilter\Block" '2')) { $bad += 'firefox block' }
    $rep = Invoke-Report
    Add-Result 'websites allow only: * blocked, the listed sites and Orbit allowed, stale entries removed, actual "allow"' ((Get-St $r 'websites') -eq 'ok' -and $bad.Count -eq 0 -and $rep.Json.settings.websites.actual -eq 'allow') (($bad -join '; ') + ' ' + (Get-St $r 'websites'))
    # Undo: exactly what Orbit set goes, the PC's own entry comes back.
    $r = Invoke-Engine (New-PolicyText @{})
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result 'websites off: registry identical to before (the PC''s own URLBlocklist entry is back, nothing of Orbit''s is left)' ($r.Code -eq 0 -and $diff.Count -eq 0 -and (Get-TestValue $LB '1') -eq 'own.example') ($diff -join '; ')
    # Report mode changes nothing; an empty block list writes nothing.
    $r = Invoke-Engine (New-PolicyText (& $W 'allow' @('broker.in') @('orbit') 'report'))
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result 'websites report mode: nothing changed, state report_only' ($diff.Count -eq 0 -and (Get-St $r 'websites') -eq 'report_only') (($diff -join '; ') + ' ' + (Get-St $r 'websites'))
    $r = Invoke-Engine (New-PolicyText (& $W 'block' @() @('orbit')))
    $diff = Compare-Snapshot $initial (Get-Snapshot)
    Add-Result 'websites enforce with an empty block list: nothing written, state ok' ($diff.Count -eq 0 -and (Get-St $r 'websites') -eq 'ok') (($diff -join '; ') + ' ' + (Get-St $r 'websites'))
    $r = Invoke-Engine (New-PolicyText (& $W 'block' @('x.com') @('orbit')) -Stricter $true)
    $r2 = Invoke-Engine (New-PolicyText (& $W 'block' @('x.com', 'y.com') @('orbit')) -Stricter $false)
    Add-Result 'websites stricter_allowed false: a stricter list waits for the change window' ((Get-St $r2 'websites') -eq 'waiting_window') (Get-St $r2 'websites')
    $r = Invoke-Engine (New-PolicyText @{})

    # ============================================================ 13. guards
    $r = Invoke-Child $Engine @('-RegistryRoot', 'HKCU\Software\SomethingElse', '-DataDir', $Pd, '-Json', '-GuardSeconds', '0', '-Offline')
    Add-Result 'engine refuses any registry root other than HKLM or a test key' ($r.Code -ne 0 -and "$($r.Json.failed)" -match 'RegistryRoot must be')
    $r = Invoke-Child $Engine @('-DataDir', $Pd, '-FactsFile', $FactsFile, '-Json', '-GuardSeconds', '0')
    Add-Result 'engine on HKLM refuses test switches (-FactsFile) unless -PlanOnly' ($r.Code -eq 2)

    # ============================================================ 14. the collector's JSON (contract section 3)
    Reset-Test
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'read_only' }; screen_lock = @{ mode = 'enforce'; value = '10' } })
    $rep = Invoke-Report
    $j = $rep.Json
    $fields = @('v', 'agent', 'edition', 'policy_version', 'fetched_at', 'applied_at', 'paused', 'settings', 'unlocks', 'usb_devices', 'blocked', 'errors')
    $missing = @($fields | Where-Object { -not $j.PSObject.Properties[$_] })
    $states = @('ok', 'drift', 'conflict', 'restart_pending', 'waiting_window', 'report_only', 'unlocked', 'not_supported', 'error', 'off')
    $badSet = @($Values.Keys | Where-Object { $s = $j.settings.$_; -not $s -or $states -notcontains $s.state -or -not $s.PSObject.Properties['required'] -or -not $s.PSObject.Properties['actual'] -or -not $s.PSObject.Properties['detail'] -or @('off', 'report', 'enforce') -notcontains $s.mode })
    Add-Result 'orbit.policy: contract fields, all 15 settings with mode / required / actual / state / detail' ($rep.Code -eq 0 -and $missing.Count -eq 0 -and $badSet.Count -eq 0 -and $j.v -eq 1 -and $j.policy_version -match '^[0-9a-f]{16}$' -and
        $j.applied_at -eq $script:Now0 -and $j.fetched_at -eq $script:Now0 -and $rep.Out.Length -lt 60000 -and -not $rep.Err) (($missing + $badSet) -join ', ') + " $($rep.Out.Length) bytes $($rep.Err)"
    Add-Result 'orbit.policy: required / actual of enforced settings' ($j.settings.usb_storage.required -eq 'read_only' -and $j.settings.usb_storage.actual -eq 'read_only' -and $j.settings.screen_lock.actual -eq '10' -and $j.settings.cd_dvd.mode -eq 'off' -and $null -eq $j.settings.cd_dvd.required)
    $env:ORBIT_DATA_DIR = Join-Path $Root 'empty'
    New-Item -ItemType Directory -Path $env:ORBIT_DATA_DIR -Force | Out-Null
    $rep = Invoke-Child $Collector @()
    Add-Result 'orbit.policy on this PC without a policy (HKLM read-only): JSON, every setting off, no error' ($rep.Code -eq 0 -and $rep.Json.policy_version -eq '' -and @($rep.Json.settings.PSObject.Properties).Count -eq 18 -and -not $rep.Err) "$($rep.Out.Length) bytes $($rep.Err)"

    # ============================================================ 14b. the tray's files ("Ask IT for USB access", contract section 5)
    Reset-Test
    $tok = '5a' * 32
    $statusFile = Join-Path $Pd 'policy\usb-status.json'
    $tokenFile = Join-Path $Pd 'policy\request-token.txt'
    [IO.File]::WriteAllText((Join-Path $Pd 'installed.json'), '{"version":"0.3.0","role":"pc","dashboard":"https://orbit:8443","device_key":"TEST KEY/1"}')
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } } -Token $tok)
    $s = [IO.File]::ReadAllText($statusFile) | ConvertFrom-Json
    Add-Result 'tray files: request-token.txt holds the fresh token; usb-status.json says USB is blocked and a request can be sent' ($r.Code -eq 0 -and
        [IO.File]::ReadAllText($tokenFile) -ceq $tok -and $s.v -eq 1 -and $s.can_request -eq $true -and $s.usb.mode -eq 'enforce' -and $s.usb.value -eq 'blocked' -and
        $s.device_key -eq 'TEST KEY/1' -and $s.dashboard -eq 'https://orbit:8443' -and $null -eq $s.unlocked_until -and $s.updated_at -eq $script:Now0) ([IO.File]::ReadAllText($statusFile))
    $rep = Invoke-Report
    $leak = @(@((Join-Path $Pd 'policy\state.json'), (Join-Path $Pd 'policy\policy.log')) | Where-Object { (Test-Path -LiteralPath $_) -and [IO.File]::ReadAllText($_).Contains($tok) })
    Add-Result 'tray files: the token is never in state.json, policy.log or orbit.policy' ($leak.Count -eq 0 -and -not $rep.Out.Contains($tok)) ($leak -join ', ')
    $pol = New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'read_only' } } -Unlocks @(@{ id = 7; setting = 'usb_storage'; until = '2026-10-04T10:30:00Z' }) -Token ('6b' * 32)
    $r = Invoke-Engine $pol '2026-10-04T10:00:00Z'
    $s = [IO.File]::ReadAllText($statusFile) | ConvertFrom-Json
    Add-Result 'tray files: an unlock shows its end time (the tray says "USB unlocked until ...")' ($s.unlocked_until -eq '2026-10-04T10:30:00Z' -and $s.usb.state -eq 'unlocked' -and
        $s.usb.value -eq 'read_only' -and [IO.File]::ReadAllText($tokenFile) -ceq ('6b' * 32)) ([IO.File]::ReadAllText($statusFile))
    $r = Invoke-Engine $null '2026-10-04T10:31:00Z' @('-Offline')
    $s = [IO.File]::ReadAllText($statusFile) | ConvertFrom-Json
    Add-Result 'tray files: server unreachable: the token stays, the unlock ends on the PC''s clock' ([IO.File]::ReadAllText($tokenFile) -ceq ('6b' * 32) -and $null -eq $s.unlocked_until -and $s.can_request -eq $true)
    $cases = @(
        @('report mode', (New-PolicyText @{ usb_storage = @{ mode = 'report'; value = 'blocked' } } -Token $tok)),
        @('no programs from pendrives', (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'no_execute' } } -Token $tok)),
        @('emergency pause', (New-PolicyText @{} -Paused $true -Token $tok)))
    $wrong = @()
    foreach ($c in $cases) { [void](Invoke-Engine $c[1]); if ((([IO.File]::ReadAllText($statusFile)) | ConvertFrom-Json).can_request) { $wrong += $c[0] } }
    Add-Result 'tray files: no request while USB is not blocked (report mode, no_execute, pause)' ($wrong.Count -eq 0) ($wrong -join ', ')
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } })
    Add-Result 'tray files: a fresh answer without a token removes request-token.txt (the PC gets no policy any more)' (-not (Test-Path -LiteralPath $tokenFile) -and (Test-Path -LiteralPath $statusFile))
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } } -Token $tok)
    $r = Invoke-Engine $null $script:Now0 @('-RestoreAll')
    Add-Result 'tray files: -RestoreAll (uninstall) removes both' ($r.Code -eq 0 -and -not (Test-Path -LiteralPath $tokenFile) -and -not (Test-Path -LiteralPath $statusFile))
    Reset-Test
    $r = Invoke-Engine (New-PolicyText @{ usb_storage = @{ mode = 'enforce'; value = 'blocked' } } -Token $tok) $script:Now0 @('-PlanOnly')
    Add-Result 'tray files: -PlanOnly writes nothing' (-not (Test-Path -LiteralPath $tokenFile) -and -not (Test-Path -LiteralPath $statusFile))
    # The production ACLs, on throw-away files: Users read only, SYSTEM + Administrators full control, nothing inherited;
    # the policy folder gets "Users: traverse" once.
    $aclDir = Join-Path $Root 'acl'
    New-Item -ItemType Directory -Path $aclDir -Force | Out-Null
    $probe = Join-Path $Root 'acl-probe.ps1'
    [IO.File]::WriteAllText($probe, @'
param($Engine, $Dir)
. $Engine -DataDir $Dir -RegistryRoot 'HKCU\Software\OrbitPolicyTest-acl'
$f = Join-Path $Dir 'request-token.txt'
Write-OrbitUserFile $f ('7c' * 32) $true
$acl = [IO.File]::GetAccessControl($f)
$rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
$users = @($rules | Where-Object { $_.IdentityReference.Value -eq 'S-1-5-32-545' })
$full = @($rules | Where-Object { @('S-1-5-18', 'S-1-5-32-544') -contains $_.IdentityReference.Value -and ($_.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -eq [Security.AccessControl.FileSystemRights]::FullControl })
$write = [int]([Security.AccessControl.FileSystemRights]'WriteData, AppendData, WriteAttributes, WriteExtendedAttributes, Delete, ChangePermissions, TakeOwnership')
'file=' + [int]($acl.AreAccessRulesProtected -and $rules.Count -eq 3 -and $full.Count -eq 2 -and $users.Count -eq 1 -and (([int]$users[0].FileSystemRights) -band $write) -eq 0 -and [IO.File]::ReadAllText($f) -eq ('7c' * 32))
Grant-OrbitPolicyDirTraverse $Dir
Grant-OrbitPolicyDirTraverse $Dir
$d = (New-Object IO.DirectoryInfo($Dir)).GetAccessControl('Access')
$t = @($d.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]) | Where-Object { $_.IdentityReference.Value -eq 'S-1-5-32-545' })
'dir=' + [int]($t.Count -eq 1 -and ($t[0].FileSystemRights -band [Security.AccessControl.FileSystemRights]::Traverse) -and -not ($t[0].FileSystemRights -band [Security.AccessControl.FileSystemRights]::ListDirectory))
'@, (New-Object Text.UTF8Encoding($true)))
    $a = Invoke-Child $probe @($Engine, $aclDir)
    Add-Result 'tray files (production ACL): token file readable for Users only, SYSTEM + Administrators full control, protected' ($a.Out -match 'file=1') "$($a.Out) $($a.Err)"
    Add-Result 'tray files (production ACL): the policy folder gets "Users: traverse" once (no listing)' ($a.Out -match 'dir=1') "$($a.Out) $($a.Err)"

    # ============================================================ 14c. the copy report's file (clipboard_log, record-only)
    Reset-Test
    $clipFile = Join-Path $Pd 'policy\clipboard-log.json'
    $clipMode = { if (Test-Path -LiteralPath $clipFile) { [string](([IO.File]::ReadAllText($clipFile)) | ConvertFrom-Json).mode } else { '(none)' } }
    $initial = Get-Snapshot
    $r = Invoke-Engine (New-PolicyText @{})
    Add-Result 'copy report: no clipboard_log in the policy -> clipboard-log.json says metadata (the default)' ($r.Code -eq 0 -and (& $clipMode) -eq 'metadata') (& $clipMode)
    $r = Invoke-Engine (New-PolicyText @{ clipboard_log = @{ mode = 'enforce'; value = 'preview' } })
    $rep = Invoke-Report
    $cl = $rep.Json.settings.clipboard_log
    Add-Result 'copy report: enforce preview -> the file says preview, state ok, actual preview, no registry write' ((Get-St $r 'clipboard_log') -eq 'ok' -and (& $clipMode) -eq 'preview' -and
        $cl.state -eq 'ok' -and $cl.actual -eq 'preview' -and (Compare-Snapshot $initial (Get-Snapshot)).Count -eq 0) "$(Get-St $r 'clipboard_log') $(& $clipMode) $($cl | ConvertTo-Json -Compress)"
    $r = Invoke-Engine (New-PolicyText @{ clipboard_log = @{ mode = 'enforce'; value = 'off' } } -Stricter $false)
    Add-Result 'copy report: a change is never held back by the change window (record-only, not stricter)' ((Get-St $r 'clipboard_log') -eq 'ok' -and (& $clipMode) -eq 'off') "$(Get-St $r 'clipboard_log') $(& $clipMode)"
    $r = Invoke-Engine (New-PolicyText @{ clipboard_log = @{ mode = 'report'; value = 'preview' } })
    Add-Result 'copy report: report mode keeps the default (metadata) and says what would change' ((Get-St $r 'clipboard_log') -eq 'report_only' -and (& $clipMode) -eq 'metadata' -and
        "$($r.Json.states.clipboard_log.detail)" -match "from 'metadata' to 'preview'") "$(& $clipMode) $($r.Json.states.clipboard_log.detail)"
    $r = Invoke-Engine (New-PolicyText @{ clipboard_log = @{ mode = 'enforce'; value = 'preview' } } -Paused $true)
    Add-Result 'copy report: an emergency pause brings back the default' ((& $clipMode) -eq 'metadata') (& $clipMode)
    $r = Invoke-Engine (New-PolicyText @{ clipboard_log = @{ mode = 'enforce'; value = 'preview' } })
    [IO.File]::WriteAllText($clipFile, '{"v":1,"mode":"off"}')
    $rep = Invoke-Report
    Add-Result 'copy report: a changed file shows as drift in orbit.policy' ($rep.Json.settings.clipboard_log.state -eq 'drift' -and $rep.Json.settings.clipboard_log.actual -eq 'off') "$($rep.Json.settings.clipboard_log | ConvertTo-Json -Compress)"
    $r = Invoke-Engine $null $script:Now0 @('-RestoreAll')
    Add-Result 'copy report: -RestoreAll (uninstall) removes clipboard-log.json' ($r.Code -eq 0 -and -not (Test-Path -LiteralPath $clipFile))

    # ============================================================ 15. HTTPS fetch with the pinned CA (local Node server)
    $nodeExe = $null
    $nc = Get-Command node.exe -ErrorAction SilentlyContinue
    if ($nc) { $nodeExe = $nc.Source } elseif (Test-Path -LiteralPath 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64\node.exe') { $nodeExe = 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64\node.exe' }
    if (-not $nodeExe) { Add-Result 'HTTPS fetch (pinned CA)' $true 'skipped: Node not found' }
    else {
        Reset-Test
        $sha = [Security.Cryptography.HashAlgorithmName]::SHA256
        $curve = [Security.Cryptography.ECCurve]::CreateFromFriendlyName('nistP256')
        $now = [DateTimeOffset]::Now
        function New-TestCa([string]$Name) {
            $k = [Security.Cryptography.ECDsa]::Create($curve)
            $rq = New-Object Security.Cryptography.X509Certificates.CertificateRequest("CN=$Name", $k, $sha)
            $rq.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509BasicConstraintsExtension($true, $false, 0, $true)))
            $rq.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509KeyUsageExtension(([Security.Cryptography.X509Certificates.X509KeyUsageFlags]'KeyCertSign, CrlSign'), $true)))
            return $rq.CreateSelfSigned($now.AddDays(-1), $now.AddYears(1))
        }
        $ca = New-TestCa 'Orbit Policy Test Root'
        $otherCa = New-TestCa 'Other Test Root'
        $lk = [Security.Cryptography.ECDsa]::Create($curve)
        $lr = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=localhost', $lk, $sha)
        $san = New-Object Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder; $san.AddDnsName('localhost'); $lr.CertificateExtensions.Add($san.Build())
        $eku = New-Object Security.Cryptography.OidCollection; [void]$eku.Add((New-Object Security.Cryptography.Oid('1.3.6.1.5.5.7.3.1')))
        $lr.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension($eku, $false)))
        $leaf = [Security.Cryptography.X509Certificates.ECDsaCertificateExtensions]::CopyWithPrivateKey($lr.Create($ca, $now.AddDays(-1), $now.AddDays(30), [byte[]](1, 2, 3, 4, 5, 6)), $lk)
        $pfxPath = Join-Path $Root 'server.pfx'
        [IO.File]::WriteAllBytes($pfxPath, $leaf.Export([Security.Cryptography.X509Certificates.X509ContentType]::Pfx, 'orbit-test'))
        $identity = -join ((1..32) | ForEach-Object { '{0:x2}' -f (Get-Random -Maximum 256) })
        $served = Join-Path $Root 'served-policy.json'
        $policyText = New-PolicyText @{ clipboard_history = @{ mode = 'enforce'; value = 'off' } }
        [IO.File]::WriteAllText($served, $policyText)
        $js = @'
'use strict';
const https = require('https'); const fs = require('fs');
const [pfx, policyFile, identity] = process.argv.slice(2);
const send = (res, code, body) => { const b = typeof body === 'string' ? body : JSON.stringify(body); res.writeHead(code, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(b) }); res.end(b); };
const srv = https.createServer({ pfx: fs.readFileSync(pfx), passphrase: 'orbit-test', minVersion: 'TLSv1.2' }, (req, res) => {
  const url = new URL(req.url, 'https://localhost');
  if (url.pathname !== '/api/agent/policy') return send(res, 404, { code: 'not_found' });
  if ((req.headers.authorization || '') !== 'Orbit-Agent ' + identity) return send(res, 403, { detail: 'identity', code: 'agent_identity_mismatch' });
  if (url.searchParams.get('device_key') !== 'TEST KEY/1') return send(res, 404, { code: 'unknown_device' });
  return send(res, 200, fs.readFileSync(policyFile, 'utf8'));
});
srv.listen(0, '127.0.0.1', () => console.log('PORT ' + srv.address().port));
setTimeout(() => process.exit(0), 180000);
'@
        $jsFile = Join-Path $Root 'policy-test-server.js'
        [IO.File]::WriteAllText($jsFile, $js)
        $npsi = New-Object Diagnostics.ProcessStartInfo $nodeExe, ('"{0}" "{1}" "{2}" {3}' -f $jsFile, $pfxPath, $served, $identity)
        $npsi.UseShellExecute = $false; $npsi.RedirectStandardOutput = $true; $npsi.RedirectStandardError = $true; $npsi.CreateNoWindow = $true
        $node = [Diagnostics.Process]::Start($npsi)
        $portLine = $node.StandardOutput.ReadLine()
        if ($portLine -notmatch '^PORT (\d+)$') { Add-Result 'local HTTPS test server (Node)' $false "$portLine $($node.StandardError.ReadToEnd())" }
        else {
            $port = $Matches[1]
            function Set-Install([object]$Cert, [string]$Id) {
                [IO.File]::WriteAllBytes((Join-Path $Pf 'orbit-root-ca.crt'), $Cert.Export('Cert'))
                $inst = [ordered]@{ version = '0.3.0'; role = 'pc'; dashboard = "https://localhost:$port"; device_key = 'TEST KEY/1'; ca_thumbprint = $Cert.Thumbprint }
                [IO.File]::WriteAllText((Join-Path $Pd 'installed.json'), (ConvertTo-Json -InputObject $inst -Compress))
                [IO.File]::WriteAllText((Join-Path $Pd 'update-id.txt'), $Id)
            }
            Set-Install $ca $identity
            $r = Invoke-Engine $null
            $ver = (($policyText | ConvertFrom-Json).policy | ConvertFrom-Json).policy_version
            Add-Result 'HTTPS fetch: pinned CA + update identity -> policy applied and cached' ($r.Code -eq 0 -and $r.Json.policy_version -eq $ver -and (Get-St $r 'clipboard_history') -eq 'ok' -and
                (Get-TestValue $P.winsys 'AllowClipboardHistory') -eq 0 -and (Test-Path -LiteralPath (Join-Path $Pd 'policy\policy.json'))) "$($r.Json.policy_version) $(@($r.Json.errors) -join '; ') $($r.Err)"
            [IO.File]::WriteAllText($served, (New-PolicyText @{}))
            Set-Install $ca ('ab' * 32)
            $r = Invoke-Engine $null
            Add-Result 'HTTPS fetch: an identity the server refuses (403) keeps the cached policy' ($r.Json.policy_version -eq $ver -and (Get-TestValue $P.winsys 'AllowClipboardHistory') -eq 0 -and (@($r.Json.errors) -join ';') -match 'HTTP 403 \(agent_identity_mismatch\)') (@($r.Json.errors) -join '; ')
            Set-Install $otherCa $identity
            $r = Invoke-Engine $null
            Add-Result 'HTTPS fetch: a server certificate from another CA is refused (cached policy kept)' ($r.Json.policy_version -eq $ver -and (Get-TestValue $P.winsys 'AllowClipboardHistory') -eq 0 -and (@($r.Json.errors) -join ';') -match 'not reachable.*(pinned Orbit root CA|certificate chain)') (@($r.Json.errors) -join '; ')
            Set-Install $ca $identity
            $r = Invoke-Engine $null
            Add-Result 'HTTPS fetch: the new policy (all off) is applied once the server is trusted again' ($r.Json.policy_version -ne $ver -and $null -eq (Get-TestValue $P.winsys 'AllowClipboardHistory'))
        }
    }
} catch {
    Add-Result 'test run' $false ("{0} (line {1})" -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber)
} finally {
    if ($node -and -not $node.HasExited) { try { $node.Kill() } catch { } }
    Remove-Item Env:\ORBIT_DATA_DIR -ErrorAction SilentlyContinue
    if (-not $Keep) {
        try { [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree("Software\$RegName", $false) } catch { }
        Start-Sleep -Milliseconds 300
        Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
    } else { Write-Host "Kept: $Root and HKCU\Software\$RegName" }
    $left = @([Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Software').GetSubKeyNames() | Where-Object { $_ -eq $RegName })
    if (-not $Keep) { Add-Result 'test registry key removed' ($left.Count -eq 0) }
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
