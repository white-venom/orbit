#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit policy engine (agent 0.3.0): applies the restrictions set on the dashboard and keeps them in place.

.DESCRIPTION
    Runs as SYSTEM from the scheduled task "\Orbit\Orbit Policy" (at start-up, at every user sign-in and every 15
    minutes; "Apply now" on the dashboard starts the task). Windows PowerShell 5.1, no modules.
      1. Fetches GET <dashboard>/api/agent/policy?device_key=<key> over the updater's channel: HTTPS pinned to the Orbit
         root CA (C:\Program Files\Orbit\orbit-root-ca.crt, thumbprint in installed.json), the header
         "Authorization: Orbit-Agent <update identity>", no proxy, no redirects (docs/policy-contract.md section 2). The
         TLS pinning code is the updater's own C# helper (read from updater\updater.ps1, compiled once and cached).
      2. Checks the answer strictly (format 1, known keys and values only; anything unknown is ignored and reported)
         and caches the last good one in C:\ProgramData\Orbit\policy\policy.json (SYSTEM and Administrators only). When
         the server can't be reached the cached policy stays in force, and unlocks still end on this PC's own clock.
      3. Applies each setting per its mode through the fixed map in OrbitPolicy.Common.ps1: off = Orbit's changes are
         undone (the values the PC had before come back), report = nothing changes (the report says what would),
         enforce = the fixed registry values / service start types / Wi-Fi filters / AppLocker rules. The value each
         slot had before Orbit first managed it is kept in policy\before.json.
      4. stricter_allowed = false (a Trading PC in market hours or outside the change window): only changes that loosen
         are applied; stricter ones wait ("waiting_window"). An unlock ending, an undo or a pause is never held back.
      5. Drift: a value changed on the PC is put back at the next run and counted; 3 or more re-applies in 24 hours
         show as "conflict" (a local admin or a local Group Policy keeps changing it back).
      6. Remote tools / cloud drives: AppLocker deny rules where AppLocker can be used, plus the program guard, which
         stays running until the next run of the task and ends the named programs within seconds of their start.
      7. "Ask IT for USB access": writes policy\usb-status.json and policy\request-token.txt for the tray app (readable for
         Users; the token comes fresh with every answer and is never logged or reported; policy-contract section 5).
         The copy report: policy\clipboard-log.json tells the tray what to keep (clipboard_log: off | metadata |
         preview; metadata without an enforced value; docs/clipboard-report.md).
    The result goes to policy\state.json, which collectors\policy.ps1 (Zabbix key orbit.policy) reports.
    Log: C:\ProgramData\Orbit\policy\policy.log.

.PARAMETER RestoreAll
    Undo every change Orbit made (the uninstaller runs this before it removes the task).
.PARAMETER PlanOnly
    List every change this run would make (JSON on stdout) and change nothing. Safe as a normal user (with
    -PolicyFile to preview a policy file on this PC).
.PARAMETER RegistryRoot
    HKLM (default). Tests only: HKCU\Software\OrbitPolicyTest-<name>; every registry write goes there, and services,
    netsh, AppLocker and programs are only simulated (policy\sim.json).
.PARAMETER PolicyFile
    Tests and -PlanOnly: read the server's answer from this file instead of HTTPS (a missing file = server unreachable).
    The answer must be signed ({"policy","sig"}, verified with policy-pubkey.txt in the data folder); only -PlanOnly
    also accepts a plain unsigned policy file, because it changes nothing.
.PARAMETER Offline
    Tests: the server is unreachable (the cached policy is used).
.PARAMETER FactsFile
    Tests and -PlanOnly: JSON that overrides what was detected about this PC (edition, build, rdp_host, wlan, ...).
.PARAMETER NowUtc
    Tests and -PlanOnly: this PC's clock, e.g. 2026-10-04T12:00:00Z.
.PARAMETER GuardSeconds
    How long the program guard stays running after the run (default 840 = 14 minutes; the task runs every 15). 0 = no guard.
.PARAMETER OnSignIn
    Set by the sign-in task only: the run is skipped when the last run is under 2 minutes old (many users sign in to an
    RDP server within minutes; C21.13). Exit code of -RestoreAll: 0 = everything undone, 1 = something could not be undone
    (before.json and the engine stay; run it again as SYSTEM, e.g. through MeshCentral).
.PARAMETER SimulateStatus
    Tests: pretend the server answered with this HTTP status (e.g. 404).
.PARAMETER StatusOutFile
    Tests: write the immediate status report here instead of sending it to the server.
.PARAMETER Json
    Print a JSON summary (states, changes, errors) at the end.
.PARAMETER DataDir
    Default C:\ProgramData\Orbit. Only for tests.
.PARAMETER ProgramDir
    Default C:\Program Files\Orbit. Only for tests.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File "C:\Program Files\Orbit\policy\Orbit-Policy.ps1" -PlanOnly -PolicyFile .\policy.json
#>
[CmdletBinding()]
param(
    [string]$DataDir,
    [string]$ProgramDir,
    [string]$RegistryRoot = 'HKLM',
    [string]$PolicyFile,
    [switch]$Offline,
    [string]$FactsFile,
    [string]$NowUtc,
    [ValidateRange(0, 900)][int]$GuardSeconds = 840,
    [switch]$PlanOnly,
    [switch]$RestoreAll,
    [switch]$OnSignIn,
    [ValidateRange(0, 599)][int]$SimulateStatus = 0,
    [switch]$Json,
    [string]$StatusOutFile
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

if (-not $ProgramDir) { $ProgramDir = Join-Path $env:ProgramFiles 'Orbit' }
if (-not $DataDir) { $DataDir = Join-Path $env:ProgramData 'Orbit' }
else { $env:ORBIT_DATA_DIR = $DataDir }   # OrbitCommon's compile cache follows the data folder

. (Join-Path (Split-Path -Parent $PSScriptRoot) 'collectors\OrbitCommon.ps1')
. (Join-Path $PSScriptRoot 'OrbitPolicy.Common.ps1')

$script:PolicyDir = Join-Path $DataDir 'policy'
$script:LogFile = Join-Path $script:PolicyDir 'policy.log'
$script:Errors = New-Object System.Collections.Generic.List[string]
$script:NewBlocked = New-Object System.Collections.Generic.List[object]
$script:Now = [datetime]::UtcNow
$script:TestRun = ($RegistryRoot -ne 'HKLM')
$script:FreshPolicy = $false   # this run got a fresh answer from the server (not the cache)
$script:PolFileInfo = @{}      # process id/name -> the file's original name and product name (the program guard)
$script:FreshToken = $null     # its request_token (the tray's "Ask IT for USB access"; never logged, never in state.json)
$script:ClockSkewSec = 0       # server time minus this PC's clock (from the last fresh answer's generated_at; C21.5)
$script:Stopped = $false       # 7 days of 404 / 403: this PC is not known to Orbit any more; the originals were put back (C21.4)
$script:BeforeFile = $null     # policy\before.json (saved before each first write, C21.2)
$script:BeforeLast = $null
$script:UnknownDays = 7
$script:ReportReason = $null   # O118: this run changed something (a new policy, a pause, an unlock, a write): send the status at once

# ---------------------------------------------------------------- small helpers
function Write-PolLog {
    param([string]$Message, [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    if (-not $Json) { Write-Host $line }
    if ($PlanOnly) { return }
    try {
        if (-not (Test-Path -LiteralPath $script:PolicyDir)) { return }
        if ((Test-Path -LiteralPath $script:LogFile) -and (Get-Item -LiteralPath $script:LogFile).Length -gt 1MB) {
            Move-Item -LiteralPath $script:LogFile -Destination ($script:LogFile + '.1') -Force
        }
        Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8
    } catch { }
}

function Add-PolError {
    param([string]$Text)
    if ($script:Errors.Count -lt 20 -and $script:Errors -notcontains $Text) { $script:Errors.Add((Get-PolClip $Text 250)) }
}

function Add-PolBlocked {
    param([string]$Setting, [string]$What, [datetime]$AtUtc = $script:Now)
    $script:NewBlocked.Add([ordered]@{ at = (ConvertTo-PolIso $AtUtc); setting = $Setting; what = (Get-PolClip $What 200) })
}

function Save-PolBlocked {
    # Appends blocked items to policy\blocked.json (numbered, so the collector reports each once); keeps 7 days / 200.
    param($Items)
    if (@($Items).Count -eq 0 -or $PlanOnly) { return }
    $file = Join-Path $script:PolicyDir 'blocked.json'
    $b = Read-PolJsonFile $file
    $seq = [long](Get-PolProp $b 'seq')
    $list = @(Get-PolProp $b 'items')
    foreach ($i in $Items) { $seq++; $list += [ordered]@{ seq = $seq; at = $i.at; setting = $i.setting; what = $i.what } }
    # The engine's own clock, the one the items are stamped with (-NowUtc in tests), not the wall clock.
    $cut = $script:Now.AddDays(-7)
    $list = @($list | Where-Object { $a = ConvertFrom-PolIso (Get-PolProp $_ 'at'); $a -and $a -gt $cut } | Select-Object -Last 200)
    Save-PolJsonFile $file ([ordered]@{ seq = $seq; items = $list })
}

function Get-PolSettingOf {
    # Which setting a blocked program name belongs to (the dashboard's own programs: from this run's list).
    param([string]$Name)
    if ($script:PolProgramInfo.Contains($Name)) { return [string]$script:PolProgramInfo[$Name]['setting'] }
    foreach ($set in $script:PolicyPrograms.Keys) { if ($script:PolicyPrograms[$set].Contains($Name)) { return $set } }
    return 'remote_tools'
}

function Get-PolProgramLabel {
    param([string]$Name)
    if ($script:PolProgramInfo.Contains($Name)) { return [string]$script:PolProgramInfo[$Name]['label'] }
    $set = Get-PolSettingOf $Name
    if ($script:PolicyPrograms[$set].Contains($Name)) { return ('{0} ({1}.exe)' -f $script:PolicyPrograms[$set][$Name], $Name) }
    return ('{0}.exe' -f $Name)
}

function Set-PolProgramInfo {
    # program name -> @{ setting; label } of this run's blocked programs (also kept in state.json for the program guard).
    param($Info)
    $script:PolProgramInfo = [ordered]@{}
    if ($null -eq $Info) { return }
    foreach ($k in @($Info.Keys)) {
        $v = $Info[$k]
        $script:PolProgramInfo[[string]$k] = [ordered]@{ setting = [string](Get-PolProp $v 'setting'); label = (Get-PolClip (Get-PolProp $v 'label') 120) }
    }
}
$script:PolProgramInfo = [ordered]@{}

# ---------------------------------------------------------------- before.json (C21.2, C21.10)
function Test-PolBeforeDamaged {
    # A before.json that has content but can't be read as JSON.
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    $t = ([IO.File]::ReadAllText($Path)).Trim()
    if ($t.Length -le 2) { return $false }
    $o = Read-PolJsonFile $Path
    return ($null -eq $o)
}

function Read-PolBefore {
    # The before-values: before.json, or its .bak copy when the main file is damaged (the good copy is then written back).
    # Throws when both are damaged: nothing is changed until it is fixed.
    param([string]$Path)
    $before = Read-PolJsonFile $Path
    if ($null -eq $before) { $before = [ordered]@{} }
    if (-not (Test-PolBeforeDamaged $Path)) { return $before }
    $bak = $Path + '.bak'
    if ((Test-Path -LiteralPath $bak) -and -not (Test-PolBeforeDamaged $bak)) {
        $b = Read-PolJsonFile $bak
        if ($null -eq $b) { $b = [ordered]@{} }
        Write-PolLog 'before.json was damaged; the last good copy (before.json.bak) is used' 'WARN'
        Add-PolError 'before.json was damaged; restored from the last good copy'
        if (-not $PlanOnly) { [IO.File]::Copy($bak, $Path, $true) }
        return $b
    }
    throw 'before.json is damaged and has no good .bak copy; nothing is changed until it is fixed (the values Orbit would restore are in it)'
}

function Save-PolBefore {
    # Atomic save of before.json (temp + replace); the replaced good file stays as before.json.bak. Called before the
    # first write of every slot and in a finally, so a crash or reboot never loses the PC's original values. Skips the
    # write when nothing changed since the last save.
    param($Before, $Ctx = $null)
    if ($PlanOnly -or ($Ctx -and $Ctx.PlanOnly) -or -not $script:BeforeFile) { return }
    $text = ConvertTo-Json -InputObject $Before -Depth 10 -Compress
    if ($text -ceq $script:BeforeLast) { return }
    $tmp = $script:BeforeFile + '.tmp'
    [IO.File]::WriteAllText($tmp, $text, (New-Object Text.UTF8Encoding($false)))
    if (Test-Path -LiteralPath $script:BeforeFile) {
        $bak = $(if (Test-PolBeforeDamaged $script:BeforeFile) { [NullString]::Value } else { $script:BeforeFile + '.bak' })
        [IO.File]::Replace($tmp, $script:BeforeFile, $bak)
    } else { [IO.File]::Move($tmp, $script:BeforeFile) }
    $script:BeforeLast = $text
}

# ---------------------------------------------------------------- the server's answer
function Get-OrbitHttpHelperSource {
    # The pinned-CA HTTPS client is the updater's own C# helper (one copy of the TLS pinning code). It is read from
    # updater\updater.ps1 next to this folder with the PowerShell parser; nothing in that file is run here.
    $p = Join-Path (Split-Path -Parent $PSScriptRoot) 'updater\updater.ps1'
    if (-not (Test-Path -LiteralPath $p)) { throw "no updater\updater.ps1 next to the policy folder ($p)" }
    $tokens = $null; $errs = $null
    $ast = [Management.Automation.Language.Parser]::ParseFile($p, [ref]$tokens, [ref]$errs)
    $a = $ast.Find({ param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -ieq '$script:HelperSource' }, $true)
    if (-not $a) { throw "updater.ps1 has no HTTPS helper" }
    $v = $a.Right.Find({ param($n) $n -is [Management.Automation.Language.StringConstantExpressionAst] }, $true)
    if (-not $v -or $v.Value -notmatch 'class UpdateHttp') { throw "updater.ps1's HTTPS helper was not found" }
    return $v.Value
}

function Get-OrbitPolicyAnswer {
    # GET /api/agent/policy. Returns @{ Ok; Status; Text; Error; RetryAfter }.
    if ($Offline) { return @{ Ok = $false; Status = 0; Error = 'server not reachable (-Offline)' } }
    if ($SimulateStatus -gt 0) { return @{ Ok = $false; Status = $SimulateStatus; Error = "HTTP $SimulateStatus (simulated)" } }
    if ($PolicyFile) {
        if (-not (Test-Path -LiteralPath $PolicyFile)) { return @{ Ok = $false; Status = 0; Error = "server not reachable (no $PolicyFile)" } }
        return @{ Ok = $true; Status = 200; Text = [IO.File]::ReadAllText($PolicyFile) }
    }
    $inst = Read-PolJsonFile (Join-Path $DataDir 'installed.json')
    if ($null -eq $inst) { return @{ Ok = $false; Status = 0; Error = 'no installed.json (Orbit is not fully installed)' } }
    $deviceKey = [string](Get-PolProp $inst 'device_key')
    if (-not $deviceKey) { $meta = [string](Get-PolProp $inst 'host_metadata'); if ($meta -match '(^|;)key=([^;]+)') { $deviceKey = $Matches[2] } }
    $base = [string](Get-PolProp $inst 'dashboard')
    if ($base -notmatch '^https://[A-Za-z0-9.-]+(:\d{1,5})?$') { return @{ Ok = $false; Status = 0; Error = "installed.json: bad dashboard address '$(Get-PolClip $base 60)'" } }
    if (-not $deviceKey) { return @{ Ok = $false; Status = 0; Error = 'installed.json has no device_key' } }
    $caPath = Join-Path $ProgramDir 'orbit-root-ca.crt'
    if (-not (Test-Path -LiteralPath $caPath)) { return @{ Ok = $false; Status = 0; Error = "no pinned Orbit root CA ($caPath)" } }
    $ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $caPath
    $pin = [string](Get-PolProp $inst 'ca_thumbprint')
    if ($pin -and $pin -ne $ca.Thumbprint) { return @{ Ok = $false; Status = 0; Error = "pinned CA file does not match installed.json ($pin)" } }
    $idFile = Join-Path $DataDir 'update-id.txt'
    if (-not (Test-Path -LiteralPath $idFile)) { return @{ Ok = $false; Status = 0; Error = 'no update identity yet (update-id.txt; the updater creates it)' } }
    $identity = ([IO.File]::ReadAllText($idFile)).Trim()
    if ($identity -notmatch '^[0-9a-f]{64}$') { return @{ Ok = $false; Status = 0; Error = 'update-id.txt is damaged' } }

    Import-OrbitType -Name 'OrbitAgent.UpdateHttp' -Source (Get-OrbitHttpHelperSource)
    [OrbitAgent.UpdateHttp]::PinnedCa = $ca
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $url = '{0}/api/agent/policy?device_key={1}' -f $base, [uri]::EscapeDataString($deviceKey)
    $r = [OrbitAgent.UpdateHttp]::Send('GET', $url, "Orbit-Agent $identity", $null, $script:PolicyMaxBytes, 30000)
    if ($r.Error) { return @{ Ok = $false; Status = 0; Error = "server not reachable: $($r.Error)" } }
    $text = ''
    if ($r.Body) { $text = (New-Object Text.UTF8Encoding($false)).GetString($r.Body) }
    if ($r.Status -ne 200) {
        $code = ''
        try { $code = [string](Get-PolProp ($text | ConvertFrom-Json) 'code') } catch { }
        return @{ Ok = $false; Status = $r.Status; Error = ('HTTP {0}{1}' -f $r.Status, $(if ($code) { " ($(Get-PolClip $code 40))" } else { '' })); RetryAfter = $r.RetryAfter }
    }
    return @{ Ok = $true; Status = 200; Text = $text }
}

function ConvertFrom-OrbitServerPolicy {
    # The server's signed answer (or the cache file, which holds the same text) -> @{ Policy; Errors}. Only a policy signed
    # by the Orbit server (policy-pubkey.txt in the data folder) is parsed; an unsigned or changed one is never applied.
    # Exception: -PlanOnly with -PolicyFile (a preview that changes nothing) also reads a plain, unsigned policy file.
    param([string]$Text)
    if ($PlanOnly -and $PolicyFile -and $Text -and $Text -notmatch '"sig"\s*:') { return (ConvertFrom-OrbitPolicyText $Text) }
    return (ConvertFrom-OrbitSignedPolicy $Text (Join-Path $DataDir 'policy-pubkey.txt'))
}

function Get-OrbitPolicyInput {
    # The policy to apply: the server's fresh answer, else the cached one, else $null (nothing known: keep what is applied).
    param($Ctx, $State)
    $cacheFile = Join-Path $Ctx.PolicyDir 'policy.json'
    $retryAt = ConvertFrom-PolIso (Get-PolProp $State 'server_retry_at')
    $ans = $null
    $script:ClockSkewSec = [int](Get-PolProp $State 'clock_skew_seconds')
    $script:Stopped = [bool](Get-PolProp $State 'stopped_at')
    if ($retryAt -and $script:Now -lt $retryAt -and -not $PolicyFile -and -not $Offline) {
        Add-PolError "the server asked to wait until $(ConvertTo-PolIso $retryAt); the cached policy stays in force"
    } else { $ans = Get-OrbitPolicyAnswer }
    if ($ans -and $ans.Ok) {
        $parsed = ConvertFrom-OrbitServerPolicy $ans.Text
        foreach ($e in $parsed.Errors) { Add-PolError $e }
        if ($parsed.Policy) {
            $State['server_retry_at'] = $null
            $State['fetched_at'] = ConvertTo-PolIso $script:Now
            $State['unknown_since'] = $null; $State['stopped_at'] = $null; $script:Stopped = $false
            # The server's clock (C21.5): unlock end times are server times; this PC's clock may be wrong. A difference
            # under 2 minutes is noise (the server may have built the answer a moment ago) and is not corrected.
            $gen = ConvertFrom-PolIso $parsed.Policy.generated_at
            if ($gen) {
                $sk = [int][Math]::Round(($gen - $script:Now).TotalSeconds)
                if ([Math]::Abs($sk) -lt 120) { $sk = 0 }
                $script:ClockSkewSec = $sk
                $State['clock_skew_seconds'] = $sk
                if ([Math]::Abs($sk) -ge 300) { Write-PolLog ("this PC's clock differs from the server's by {0} s; unlock end times follow the server" -f $sk) 'WARN' }
            }
            if (-not $Ctx.PlanOnly) {
                $tmp = $cacheFile + '.tmp'
                [IO.File]::WriteAllText($tmp, $ans.Text, (New-Object Text.UTF8Encoding($false)))
                if (Test-Path -LiteralPath $cacheFile) { [IO.File]::Replace($tmp, $cacheFile, [NullString]::Value) } else { [IO.File]::Move($tmp, $cacheFile) }
            }
            Write-PolLog ("policy {0} fetched (profile '{1}', paused {2}, stricter_allowed {3}, {4} setting(s), {5} unlock(s))" -f $parsed.Policy.policy_version,
                $parsed.Policy.profile, $parsed.Policy.paused, $parsed.Policy.stricter_allowed, $parsed.Policy.settings.Count, @($parsed.Policy.unlocks).Count)
            $script:FreshPolicy = $true
            $script:FreshToken = $parsed.Policy.request_token
            return $parsed.Policy
        }
        Write-PolLog ('the server''s policy was refused: ' + ($parsed.Errors -join '; ')) 'ERROR'
    } elseif ($ans) {
        if ($ans.Status -eq 429) {
            $wait = 600; [void][int]::TryParse([string]$ans.RetryAfter, [ref]$wait)
            $State['server_retry_at'] = ConvertTo-PolIso ($script:Now.AddSeconds([Math]::Min([Math]::Max($wait, 60), 86400)))
        }
        if ($ans.Status -eq 404 -or $ans.Status -eq 403) {
            # The server doesn't know this PC (deleted device, changed device key, reinstall): after N days the originals come back.
            if (-not (ConvertFrom-PolIso (Get-PolProp $State 'unknown_since'))) { $State['unknown_since'] = ConvertTo-PolIso $script:Now }
            $since = ConvertFrom-PolIso (Get-PolProp $State 'unknown_since')
            if (-not $State['stopped_at'] -and $since -and ($script:Now - $since).TotalDays -ge $script:UnknownDays) {
                $State['stopped_at'] = ConvertTo-PolIso $script:Now; $script:Stopped = $true
                Write-PolLog "the server has answered $($ans.Status) for $($script:UnknownDays) days: this PC is no longer known to Orbit; restrictions are removed" 'WARN'
            }
        }
        Add-PolError "policy fetch: $($ans.Error); the cached policy stays in force"
        Write-PolLog "policy fetch: $($ans.Error)" 'WARN'
    }
    if ($script:Stopped) {
        Add-PolError 'stopped: this PC is no longer known to Orbit (the server has refused it for 7 days); the restrictions are removed'
        return [ordered]@{ format = 1; policy_version = ''; generated_at = $null; profile = $null; paused = $false; stricter_allowed = $true
                           settings = [ordered]@{}; unlocks = @(); request_token = $null }
    }
    if (Test-Path -LiteralPath $cacheFile) {
        $parsed = ConvertFrom-OrbitServerPolicy ([IO.File]::ReadAllText($cacheFile))   # the cache is verified again: a changed file is not applied
        if ($parsed.Policy) { return $parsed.Policy }
        foreach ($e in $parsed.Errors) { if ($e -like 'policy signature not valid*') { Add-PolError "cached $e" } }
        Add-PolError 'the cached policy is damaged; the applied state is kept'
    }
    return $null
}

# ---------------------------------------------------------------- apply / restore one setting
function Set-OrbitSetting {
    # Applies one setting's desired map. The value a slot had before Orbit first managed it is recorded once (also when
    # it already matched), so an undo brings back exactly that. The most permissive value (Desired.Permissive) writes
    # nothing: only what Orbit changed earlier is put back, and a value the PC had before Orbit is never removed.
    # Returns @{ Writes; Rewrites (writes to a value Orbit had already managed: only these can be drift); Restart;
    # Kept (the PC's own value stays); Waiting (a reason text when the change was held back) }.
    param($Ctx, [string]$Setting, $Desired, $Before)
    if (-not $Before.Contains($Setting)) { $Before[$Setting] = [ordered]@{} }
    $rec = $Before[$Setting]
    $writes = 0; $rewrites = 0; $restart = $false; $waiting = $null
    $ids = @{}
    if (-not $Desired.Permissive) {
        foreach ($slot in $Desired.Slots) {
            $ids[$slot.Id] = $true
            $known = $rec.Contains($slot.Id)
            if (-not $known) { $rec[$slot.Id] = New-PolBeforeRecord $Ctx $slot }
            if (Test-OrbitSlotMatch $slot (Read-OrbitRegValue $Ctx $slot.Path $slot.Name)) { continue }
            Save-PolBefore $Before $Ctx   # write-ahead: the PC's own value is on disk before Orbit changes it
            Set-OrbitSlot $Ctx $Setting $slot $slot.Data $slot.Type
            $writes++
            if ($known) { $rewrites++ }   # a value new to this setting (e.g. after a PC Helper update) is not drift
            if ($Desired.Restart) { $restart = $true }
        }
    }
    if ($null -ne $Desired.Wlan) {
        # Allow the office networks first, then "deny all": the PC is never cut from an allowed network in between.
        $w = Get-OrbitWlanState $Ctx
        if (-not $w.Ok) { throw $w.Error }
        $needAdd = (-not $w.DenyAll) -or (@(@($Desired.Wlan) | Where-Object { $w.Allow -cnotcontains $_ }).Count -gt 0)
        if ($needAdd) {
            $safe = Test-OrbitNetworkSafeForWifiLimit $Ctx @($Desired.Wlan)
            if (-not $safe.Ok) {
                # Nothing is added; filters Orbit added earlier stay as they are.
                $waiting = $safe.Detail
                foreach ($k in @($rec.Keys)) { if ($k -like 'wlan:*') { $ids[$k] = $true } }
            }
        }
    }
    if ($null -ne $Desired.Wlan -and -not $waiting) {
        foreach ($s in @($Desired.Wlan)) {
            $id = "wlan:allow:$s"; $ids[$id] = $true
            $known = $rec.Contains($id)
            if (-not $known) { $rec[$id] = [ordered]@{ kind = 'wlan'; filter = 'allow'; ssid = $s; existed = ($w.Allow -ccontains $s) } }
            if ($w.Allow -cnotcontains $s) {
                Save-PolBefore $Before $Ctx
                Invoke-OrbitNetsh $Ctx $Setting ('wlan add filter permission=allow ssid="{0}" networktype=infrastructure' -f $s) 'allow' $s $true
                $writes++; if ($known) { $rewrites++ }; $w = Get-OrbitWlanState $Ctx
            }
        }
        $id = 'wlan:denyall'; $ids[$id] = $true
        $known = $rec.Contains($id)
        if (-not $known) { $rec[$id] = [ordered]@{ kind = 'wlan'; filter = 'denyall'; ssid = $null; existed = [bool]$w.DenyAll } }
        if (-not $w.DenyAll) { Save-PolBefore $Before $Ctx; Invoke-OrbitNetsh $Ctx $Setting 'wlan add filter permission=denyall networktype=infrastructure' 'denyall' $null $true; $writes++; if ($known) { $rewrites++ } }
    }
    # Orbit's earlier changes this value no longer needs go back to what the PC had ("deny all" first).
    foreach ($id in @(@($rec.Keys) | Where-Object { -not $ids.ContainsKey($_) } | Sort-Object { if ($_ -eq 'wlan:denyall') { 0 } else { 1 } })) {
        $r = $rec[$id]
        if ((Restore-OrbitRecord $Ctx $Setting $r) -and [string]$r['kind'] -ne 'wlan' -and ([string]$r['path']).StartsWith($script:PolRsd, [StringComparison]::OrdinalIgnoreCase)) { $restart = $true }
        $rec.Remove($id)
    }
    if ($rec.Count -eq 0) { $Before.Remove($Setting) }
    $kept = $false
    if ($Desired.Permissive) {
        # The PC has its own value that differs from the permissive one (another admin's or an older setting): it stays.
        foreach ($slot in $Desired.Slots) {
            if ($slot.NoActual) { continue }
            $cur = Read-OrbitRegValue $Ctx $slot.Path $slot.Name
            if ($cur.Exists -and -not (Test-OrbitSlotMatch $slot $cur)) { $kept = $true; break }
        }
    }
    return @{ Writes = $writes; Rewrites = $rewrites; Restart = $restart; Kept = $kept; Waiting = $waiting }
}

function Restore-OrbitSetting {
    # Undoes every change Orbit made for one setting. Returns @{ Changed; Restart }. A record is dropped only once it
    # is restored, so a failure is retried at the next run.
    param($Ctx, [string]$Setting, $Before)
    $out = @{ Changed = 0; Restart = $false }
    if (-not $Before.Contains($Setting)) { return $out }
    $rec = $Before[$Setting]
    foreach ($id in @(@($rec.Keys) | Sort-Object { if ($_ -eq 'wlan:denyall') { 0 } else { 1 } })) {
        $r = $rec[$id]
        if (Restore-OrbitRecord $Ctx $Setting $r) {
            $out.Changed++
            if ([string]$r['kind'] -ne 'wlan' -and ([string]$r['path']).StartsWith($script:PolRsd, [StringComparison]::OrdinalIgnoreCase)) { $out.Restart = $true }
        }
        $rec.Remove($id)
    }
    $Before.Remove($Setting)
    if ($out.Changed -gt 0) { Write-PolLog "$Setting`: Orbit's changes undone ($($out.Changed) value(s) back to what the PC had)" }
    return $out
}

# ---------------------------------------------------------------- AppLocker
$script:PolAppLockerDescription = 'Set by the Orbit agent (restrictions)'
function Update-PolAppLockerXml {
    # Orbit's rules in the Exe collection of a local AppLocker policy: its old ones out, the wanted ones in.
    param([xml]$Doc, $Want, [string[]]$Universe, [string]$Enforcement)
    $root = $Doc.DocumentElement
    $coll = $null
    foreach ($c in @($root.ChildNodes)) { if ($c.NodeType -eq 'Element' -and $c.LocalName -eq 'RuleCollection' -and $c.GetAttribute('Type') -eq 'Exe') { $coll = $c } }
    if (-not $coll) { $coll = $Doc.CreateElement('RuleCollection'); $coll.SetAttribute('Type', 'Exe'); [void]$root.AppendChild($coll) }
    foreach ($r in @($coll.ChildNodes)) { if ($r.NodeType -eq 'Element' -and $Universe -contains $r.GetAttribute('Id')) { [void]$coll.RemoveChild($r) } }
    foreach ($id in $Want.Keys) {
        $w = $Want[$id]
        $e = $Doc.CreateElement('FilePathRule')
        $e.SetAttribute('Id', $id); $e.SetAttribute('Name', $w.Name); $e.SetAttribute('Description', $script:PolAppLockerDescription)
        $e.SetAttribute('UserOrGroupSid', 'S-1-1-0'); $e.SetAttribute('Action', $w.Action)
        $cond = $Doc.CreateElement('Conditions'); $p = $Doc.CreateElement('FilePathCondition'); $p.SetAttribute('Path', $w.Path)
        [void]$cond.AppendChild($p); [void]$e.AppendChild($cond); [void]$coll.AppendChild($e)
    }
    $coll.SetAttribute('EnforcementMode', $Enforcement)
}

function Sync-OrbitAppLocker {
    # AppLocker deny rules for the programs of the enforced settings (remote_tools / cloud_drives) plus one "allow all
    # other programs" rule (a collection with any rule blocks everything it doesn't allow). Used only when the PC's
    # local AppLocker policy has no rules of its own: an existing allow-list is never widened. The program guard runs
    # in any case. $Programs: program name -> label (the blocked programs of those settings, request 143: only the
    # ticked ones and the dashboard's own). Returns @{ Active; Sets; Detail }.
    param($Ctx, [string[]]$Sets, $Before, $Programs = $null)
    $Sets = @($Sets | Where-Object { $_ } | Select-Object -Unique)
    if ($null -eq $Programs -or $Sets.Count -eq 0) { $Programs = [ordered]@{} }
    if ($Programs.Count -eq 0) { $Sets = @() }
    $hadOrbit = $Before.Contains('_applocker')
    if ($Sets.Count -eq 0 -and -not $hadOrbit) { return @{ Active = $false; Sets = @(); Detail = $null } }
    if (-not $Ctx.Facts.applocker) {
        return @{ Active = $false; Sets = @(); Detail = 'AppLocker is not available on this PC: the Orbit program guard ends these programs' }
    }
    $want = Get-PolAppLockerRules $Programs
    # Orbit's own rules: every id its built-in lists can make, the ones wanted now (the dashboard's own programs), and
    # (on a real PC) any rule with Orbit's description, so a program taken off the dashboard's list loses its rule too.
    $universe = @(Get-PolAllAppLockerIds) + @($want.Keys)
    $label = $(if ($Sets.Count) { $Sets -join '+' } else { 'remote_tools' })
    try {
        $doc = $null
        if ($Ctx.Production) {
            Import-Module AppLocker -ErrorAction Stop
            $doc = New-Object Xml.XmlDocument
            $doc.LoadXml([string](Get-AppLockerPolicy -Local -Xml -ErrorAction Stop))
            $present = @(); $foreign = 0; $enforcement = 'NotConfigured'
            foreach ($c in @($doc.DocumentElement.ChildNodes)) {
                if ($c.NodeType -ne 'Element' -or $c.GetAttribute('Type') -ne 'Exe') { continue }
                if ($c.GetAttribute('EnforcementMode')) { $enforcement = $c.GetAttribute('EnforcementMode') }
                foreach ($r in @($c.ChildNodes)) {
                    if ($r.NodeType -ne 'Element') { continue }
                    if ($r.GetAttribute('Description') -ceq $script:PolAppLockerDescription -and $universe -notcontains $r.GetAttribute('Id')) { $universe += $r.GetAttribute('Id') }
                    if ($universe -contains $r.GetAttribute('Id')) { $present += $r.GetAttribute('Id') } else { $foreign++ }
                }
            }
            $svc = Get-Service -Name 'AppIDSvc' -ErrorAction SilentlyContinue
            $svcRunning = ($svc -and $svc.Status -eq 'Running')
            $startNow = Get-PolLmValue 'SYSTEM\CurrentControlSet\Services\AppIDSvc' 'Start'
        } else {
            # Simulated: the rules in sim.json are Orbit's own (another admin's rules are the "foreign" flag).
            foreach ($id in @($Ctx.Sim.applocker['rules'])) { if ($id -and $universe -notcontains $id) { $universe += $id } }
            $present = @($Ctx.Sim.applocker['rules'] | Where-Object { $universe -contains $_ })
            $foreign = $(if ([bool]$Ctx.Sim.applocker['foreign']) { 1 } else { 0 })
            $enforcement = [string]$Ctx.Sim.applocker['enforcement']
            $startNow = [int]$Ctx.Sim['appidsvc_start']
            $svcRunning = ($startNow -eq 2)
        }
        $wantIds = @($want.Keys)
        if ($foreign -gt 0 -and $wantIds.Count -gt 0) {
            $wantIds = @(); $want = [ordered]@{}   # never mix Orbit's "allow all" into someone else's allow-list
            $foreignNote = 'this PC has AppLocker rules of its own; Orbit leaves AppLocker alone and its program guard ends these programs'
        } else { $foreignNote = $null }
        $same = ($present.Count -eq $wantIds.Count) -and (@($wantIds | Where-Object { $present -notcontains $_ }).Count -eq 0)
        if ($same -and ($wantIds.Count -eq 0 -or ($enforcement -eq 'Enabled' -and $svcRunning))) {
            if ($wantIds.Count -eq 0 -and $hadOrbit) { $Before.Remove('_applocker') }
            return @{ Active = ($wantIds.Count -gt 0); Sets = $(if ($wantIds.Count) { $Sets } else { @() }); Detail = $foreignNote }
        }
        if (-not $hadOrbit -and $wantIds.Count -gt 0) {
            $Before['_applocker'] = [ordered]@{ enforcement = $enforcement; appidsvc_start = $(if ($null -ne $startNow) { [int]$startNow } else { 3 }) }
        }
        $b = $Before['_applocker']
        $newEnf = 'Enabled'
        if ($wantIds.Count -eq 0) { $newEnf = $(if ($b -and [string]$b['enforcement']) { [string]$b['enforcement'] } else { 'NotConfigured' }); if ($present.Count -eq 0) { $newEnf = $enforcement } }
        Add-PolAction $Ctx $label 'applocker' ('Set-AppLockerPolicy (local): Exe rules {0} -> {1} Orbit rule(s), enforcement {2}' -f $present.Count, $wantIds.Count, $newEnf) $true
        $startWant = $(if ($wantIds.Count -gt 0) { 2 } elseif ($b) { [int]$b['appidsvc_start'] } else { $null })
        if ($null -ne $startWant) { Add-PolAction $Ctx $label 'service' ('sc.exe config AppIDSvc start= {0}' -f (Get-PolStartWord $startWant $false)) $true }
        if ($Ctx.PlanOnly) { return @{ Active = $false; Sets = @(); Detail = 'planned only' } }
        Save-PolBefore $Before $Ctx
        if ($Ctx.Production) {
            $changed = $false
            if ($present.Count -gt 0 -or $wantIds.Count -gt 0) {
                Update-PolAppLockerXml -Doc $doc -Want $want -Universe $universe -Enforcement $newEnf
                $file = Join-Path $Ctx.PolicyDir 'applocker.xml'
                $doc.Save($file)
                try { Set-AppLockerPolicy -XmlPolicy $file -ErrorAction Stop } finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
                $changed = $true
            }
            if ($null -ne $startWant -and ($null -eq $startNow -or [int]$startNow -ne $startWant)) {
                $r = Invoke-PolExe 'sc.exe' ('config AppIDSvc start= {0}' -f (Get-PolStartWord $startWant $false))
                if ($r.Code -ne 0) {
                    # Newer Windows builds protect the Application Identity service once it has run ("access denied",
                    # lab 22 Oct, request 141). Its start type then stays as it is, which is harmless: without Orbit's
                    # rules AppLocker blocks nothing, and with them the service only has to run.
                    $svcAuto = ([int](Get-PolLmValue 'SYSTEM\CurrentControlSet\Services\AppIDSvc' 'Start') -eq 2)
                    if ($wantIds.Count -gt 0 -and -not ($svcRunning -or $svcAuto)) { throw ('sc.exe config AppIDSvc failed: ' + (Get-PolClip $r.Out 120)) }
                    Write-PolLog ('AppIDSvc start type left as it is (Windows refused the change: ' + (Get-PolClip $r.Out 80) + ')') 'WARN'
                }
            }
            if ($wantIds.Count -gt 0) { Start-Service -Name 'AppIDSvc' -ErrorAction Stop }
            if ($changed) {
                # Windows uses a changed local AppLocker policy only from the next policy refresh: in the lab a removed
                # rule kept blocking until then (22 Oct, request 141). Refresh the computer policy now.
                try {
                    $g = Invoke-PolExe 'gpupdate.exe' '/target:computer /force' 120000
                    if ($g.Code -ne 0) { Write-PolLog ('policy refresh after the AppLocker change failed: ' + (Get-PolClip $g.Out 120)) 'WARN' }
                } catch { Write-PolLog ('policy refresh after the AppLocker change failed: ' + $_.Exception.Message) 'WARN' }
            }
        } else {
            $Ctx.Sim.applocker['rules'] = $wantIds
            $Ctx.Sim.applocker['enforcement'] = $newEnf
            if ($null -ne $startWant) { $Ctx.Sim['appidsvc_start'] = $startWant }
        }
        if ($wantIds.Count -eq 0) { $Before.Remove('_applocker') }
        Write-PolLog ("AppLocker: {0} Orbit rule(s) for {1}" -f $wantIds.Count, $label)
        return @{ Active = ($wantIds.Count -gt 0); Sets = $(if ($wantIds.Count) { $Sets } else { @() }); Detail = $foreignNote }
    } catch {
        Write-PolLog ('AppLocker could not be set: ' + $_.Exception.Message) 'WARN'
        return @{ Active = $false; Sets = @(); Detail = 'AppLocker could not be set (' + (Get-PolClip $_.Exception.Message 120) + '): the Orbit program guard ends these programs' }
    }
}

# ---------------------------------------------------------------- programs
function Get-PolRunningPrograms {
    # Running processes whose name is on the list (outside HKLM: the simulated list in sim.json, nothing real is touched).
    param($Ctx, [string[]]$Names)
    $out = @()
    if (@($Names).Count -eq 0) { return $out }
    if (-not $Ctx.Production) {
        foreach ($n in @($Ctx.Sim['processes'])) { $l = ([string]$n).ToLowerInvariant(); if ($Names -contains $l) { $out += @{ Name = $l; Pid = 0; Process = $null } } }
        # Renamed copies in the simulation: @{ name; original; product } (the file's version information).
        foreach ($f in @($Ctx.Sim['process_files'])) {
            if ($null -eq $f) { continue }
            $k = Resolve-PolProgramName ([string](Get-PolProp $f 'name')) ([string](Get-PolProp $f 'original')) ([string](Get-PolProp $f 'product')) $Names
            if ($k) { $out += @{ Name = $k; Pid = 0; Process = $null } }
        }
        return $out
    }
    if ($script:PolFileInfo.Count -gt 4000) { $script:PolFileInfo.Clear() }
    foreach ($p in [Diagnostics.Process]::GetProcesses()) {
        $n = $p.ProcessName.ToLowerInvariant()
        $k = $null
        if ($Names -contains $n) { $k = $n }
        else {
            # The file's own name and product name, read once per process (a renamed or portable copy, request 141).
            $id = '{0}/{1}' -f $p.Id, $n
            if (-not $script:PolFileInfo.ContainsKey($id)) {
                $info = @('', '')
                try { $vi = $p.MainModule.FileVersionInfo; $info = @([string]$vi.OriginalFilename, [string]$vi.ProductName) } catch { }
                $script:PolFileInfo[$id] = $info
            }
            $info = $script:PolFileInfo[$id]
            if ($info[0] -or $info[1]) { $k = Resolve-PolProgramName $n $info[0] $info[1] $Names }
        }
        if ($k) { $out += @{ Name = $k; Pid = $p.Id; Process = $p } } else { $p.Dispose() }
    }
    return $out
}

function Stop-PolPrograms {
    # Ends the named programs that run now and lists each as blocked.
    param($Ctx, [string[]]$Names)
    foreach ($r in @(Get-PolRunningPrograms $Ctx $Names)) {
        $setting = Get-PolSettingOf $r.Name
        $label = Get-PolProgramLabel $r.Name
        Add-PolAction $Ctx $setting 'program' ('end {0}, process {1}' -f $label, $r.Pid) $true
        if ($Ctx.PlanOnly) { continue }
        if ($Ctx.Production) {
            try { $r.Process.Kill() } catch { Write-PolLog "could not end $label (process $($r.Pid)): $($_.Exception.Message)" 'WARN'; continue } finally { $r.Process.Dispose() }
        }
        Write-PolLog "ended $label (process $($r.Pid))"
        Add-PolBlocked $setting $label
    }
}

function Invoke-OrbitProgramGuard {
    # Stays running until shortly before the next run of the task and ends the named programs within seconds of their
    # start: the backstop to AppLocker, and the only block where AppLocker can't be used. It re-reads the list from
    # state.json every 30 s (a newer run may have changed it) and writes a heartbeat (guard.json) every minute.
    param([int]$Seconds)
    $guardLock = $null
    $waitUntil = (Get-Date).AddSeconds(60)
    while (-not $guardLock) {
        try { $guardLock = [IO.File]::Open((Join-Path $script:PolicyDir 'guard.lock'), 'OpenOrCreate', 'ReadWrite', 'None') }
        catch {
            if ((Get-Date) -gt $waitUntil) { Write-PolLog 'program guard: the previous one is still running; it keeps going'; return }
            Start-Sleep -Seconds 2
        }
    }
    $ctx = @{ Production = $true; PlanOnly = $false; Actions = (New-Object System.Collections.Generic.List[object]) }
    try {
        $end = (Get-Date).AddSeconds($Seconds)
        $names = @(); $loaded = [datetime]::MinValue; $beat = [datetime]::MinValue
        $pending = New-Object System.Collections.Generic.List[object]
        Write-PolLog "program guard started for $Seconds s"
        while ((Get-Date) -lt $end) {
            if (((Get-Date) - $loaded).TotalSeconds -ge 30) {
                $st = Read-PolJsonFile (Join-Path $script:PolicyDir 'state.json')
                $names = @(Get-PolProp $st 'programs')
                Set-PolProgramInfo (Get-PolProp $st 'program_info')
                $loaded = Get-Date
                if ($names.Count -eq 0) { break }
            }
            if (((Get-Date) - $beat).TotalSeconds -ge 60) {
                try { Save-PolJsonFile (Join-Path $script:PolicyDir 'guard.json') ([ordered]@{ at = (ConvertTo-PolIso ([datetime]::UtcNow)); names = $names; pid = $PID }) } catch { }
                $beat = Get-Date
            }
            foreach ($r in @(Get-PolRunningPrograms $ctx $names)) {
                $label = Get-PolProgramLabel $r.Name
                try { $r.Process.Kill(); Write-PolLog "program guard: ended $label (process $($r.Pid))" }
                catch { Write-PolLog "program guard: could not end $label`: $($_.Exception.Message)" 'WARN'; continue }
                finally { $r.Process.Dispose() }
                $pending.Add([ordered]@{ at = (ConvertTo-PolIso ([datetime]::UtcNow)); setting = (Get-PolSettingOf $r.Name); what = $label })
            }
            if ($pending.Count -gt 0) {
                $lock = $null
                try { $lock = [IO.File]::Open((Join-Path $script:PolicyDir 'policy.lock'), 'OpenOrCreate', 'ReadWrite', 'None'); Save-PolBlocked $pending.ToArray(); $pending.Clear() }
                catch { } finally { if ($lock) { $lock.Dispose() } }
            }
            Start-Sleep -Seconds 3
        }
    } finally {
        $guardLock.Dispose()
        Write-PolLog 'program guard stopped'
    }
}

# ---------------------------------------------------------------- the tray's files ("Ask IT for USB access")
# The tray app (Orbit.exe) runs as the signed-in user and can't read installed.json or the update identity (admins
# only). Two small files in the policy folder are readable for Users (SYSTEM and Administrators full control, nothing
# inherited; the policy folder gets "Users: traverse" like the data folder):
#   usb-status.json    is USB storage blocked here, until when it is unlocked, the dashboard address, the device key
#   request-token.txt  the token the tray sends as "Authorization: Orbit-Request <token>" (docs/policy-contract.md
#                      section 5). A fresh one comes with every policy answer; it only proves "someone on this PC".
#   clipboard-log.json what the tray's copy report keeps: {"v":1,"mode":"off|metadata|preview","updated_at":...}
$script:TrayStatusFile = 'usb-status.json'
$script:TrayTokenFile = 'request-token.txt'
$script:UsbRequestable = @('read_only', 'company_only', 'blocked')

function New-OrbitUsersReadSecurity {
    $sec = New-Object Security.AccessControl.FileSecurity
    $sec.SetAccessRuleProtection($true, $false)
    foreach ($e in @(@('S-1-5-18', 'FullControl'), @('S-1-5-32-544', 'FullControl'), @('S-1-5-32-545', 'ReadAndExecute, Synchronize'))) {
        $sid = New-Object Security.Principal.SecurityIdentifier($e[0])
        $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid, [Security.AccessControl.FileSystemRights]$e[1], 'Allow')))
    }
    return $sec
}

function Grant-OrbitPolicyDirTraverse {
    # Users may pass through the policy folder (not list it), like the data folder above it. Production only.
    param([string]$Dir)
    $users = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-545')
    $di = New-Object IO.DirectoryInfo($Dir)
    $acl = $di.GetAccessControl([Security.AccessControl.AccessControlSections]::Access)
    foreach ($r in $acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier])) {
        if ($r.IdentityReference -eq $users -and $r.AccessControlType -eq 'Allow' -and ($r.FileSystemRights -band [Security.AccessControl.FileSystemRights]::Traverse)) { return }
    }
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($users, [Security.AccessControl.FileSystemRights]'Traverse, ReadAttributes, Synchronize', 'None', 'None', 'Allow')))
    $di.SetAccessControl($acl)
}

function Write-OrbitUserFile {
    # Writes next to the file and swaps it in (a reader never sees half a file); in production the file is readable
    # for Users and writable only by SYSTEM and Administrators.
    param([string]$Path, [string]$Text, [bool]$Production)
    $tmp = $Path + '.tmp'
    [IO.File]::WriteAllText($tmp, $Text, (New-Object Text.UTF8Encoding($false)))
    if ($Production) { [IO.File]::SetAccessControl($tmp, (New-OrbitUsersReadSecurity)) }
    if (Test-Path -LiteralPath $Path) { [IO.File]::Replace($tmp, $Path, [NullString]::Value) } else { [IO.File]::Move($tmp, $Path) }
    if ($Production) { [IO.File]::SetAccessControl($Path, (New-OrbitUsersReadSecurity)) }
}

function Get-OrbitUsbTrayStatus {
    # usb-status.json from this run's state: what is in force for usb_storage (before unlocks), and its unlock.
    param($State)
    $acc = Get-PolProp (Get-PolProp $State 'accepted') 'usb_storage'
    $set = Get-PolProp (Get-PolProp $State 'settings') 'usb_storage'
    $mode = [string](Get-PolProp $acc 'mode'); if (-not $mode) { $mode = 'off' }
    $value = Get-PolProp $acc 'value'
    $st = [string](Get-PolProp $set 'state'); if (-not $st) { $st = 'off' }
    $paused = [bool](Get-PolProp $State 'paused')
    $until = $null
    foreach ($u in @(Get-PolProp $State 'unlocks')) {
        if ($null -eq $u -or [string](Get-PolProp $u 'setting') -cne 'usb_storage') { continue }
        $t = ConvertFrom-PolIso (Get-PolProp $u 'until')
        if ($t -and $t -gt $script:Now.AddSeconds($script:ClockSkewSec) -and ($null -eq $until -or $t -gt $until)) { $until = $t }
    }
    if ($until) { $until = $until.AddSeconds(-$script:ClockSkewSec) }   # shown in this PC's own clock
    $inst = Read-PolJsonFile (Join-Path $DataDir 'installed.json')
    $key = [string](Get-PolProp $inst 'device_key')
    if (-not $key) { $meta = [string](Get-PolProp $inst 'host_metadata'); if ($meta -match '(^|;)key=([^;]+)') { $key = $Matches[2] } }
    $dash = [string](Get-PolProp $inst 'dashboard')
    if ($dash -notmatch '^https://[A-Za-z0-9.-]+(:\d{1,5})?$') { $dash = $null }
    $can = (-not $paused) -and $mode -eq 'enforce' -and ($script:UsbRequestable -ccontains [string]$value) -and (@('not_supported', 'error', 'off') -notcontains $st)
    return [ordered]@{
        v = 1; updated_at = (ConvertTo-PolIso $script:Now); device_key = $(if ($key) { $key } else { $null }); dashboard = $dash
        usb = [ordered]@{ mode = $mode; value = $(if ($mode -eq 'off') { $null } else { $value }); state = $st }
        can_request = [bool]$can; unlocked_until = $(if ($until) { ConvertTo-PolIso $until } else { $null })
    }
}

function Save-OrbitTrayFiles {
    # After a run: usb-status.json and clipboard-log.json (what the tray's copy report keeps: off | metadata | preview)
    # always; request-token.txt only after a fresh answer (the new token, or removed when the server sent none: the PC
    # gets no policy any more). -Remove (uninstall / restore-all): all three go.
    param($Ctx, $State, [switch]$Remove)
    $statusPath = Join-Path $script:PolicyDir $script:TrayStatusFile
    $tokenPath = Join-Path $script:PolicyDir $script:TrayTokenFile
    $clipPath = Join-Path $script:PolicyDir $script:ClipboardLogFile
    try {
        if ($Remove) {
            foreach ($f in @($statusPath, $tokenPath, $clipPath)) { if (Test-Path -LiteralPath $f) { Remove-Item -LiteralPath $f -Force } }
            return
        }
        if ($Ctx.Production) { Grant-OrbitPolicyDirTraverse $script:PolicyDir }
        $doc = Get-OrbitUsbTrayStatus $State
        Write-OrbitUserFile $statusPath (ConvertTo-Json -InputObject $doc -Depth 4 -Compress) $Ctx.Production
        $clip = [ordered]@{ v = 1; mode = (Get-OrbitClipboardLevel $State); updated_at = (ConvertTo-PolIso $script:Now) }
        Write-OrbitUserFile $clipPath (ConvertTo-Json -InputObject $clip -Compress) $Ctx.Production
        if ($script:FreshPolicy) {
            if ($script:FreshToken) { Write-OrbitUserFile $tokenPath ([string]$script:FreshToken) $Ctx.Production }
            elseif (Test-Path -LiteralPath $tokenPath) { Remove-Item -LiteralPath $tokenPath -Force }
        } elseif ($script:Stopped -and (Test-Path -LiteralPath $tokenPath)) { Remove-Item -LiteralPath $tokenPath -Force }
    } catch {
        Add-PolError ('the tray''s files (USB request, copy report) could not be written: ' + (Get-PolClip $_.Exception.Message 150))
        Write-PolLog ('tray files: ' + $_.Exception.Message) 'WARN'
    }
}

# ---------------------------------------------------------------- one run
function Invoke-OrbitPolicyApply {
    param($Ctx, $State, $Before)
    $now = $script:Now
    $policy = Get-OrbitPolicyInput $Ctx $State
    $oldSettings = Get-PolProp $State 'settings'
    $oldAccepted = Get-PolProp $State 'accepted'
    $stricterAllowed = $true; $paused = $false; $unlocks = @()
    if ($policy) { $stricterAllowed = [bool]$policy.stricter_allowed; $paused = [bool]$policy.paused; $unlocks = @($policy.unlocks) }
    else { $unlocks = @(Get-PolProp $State 'unlocks'); $paused = [bool](Get-PolProp $State 'paused') }
    # Unlocks end by the server's clock (C21.5): this PC's clock plus the skew seen at the last fresh answer.
    $unlockNow = $now.AddSeconds($script:ClockSkewSec)
    $active = @($unlocks | Where-Object { $u = ConvertFrom-PolIso (Get-PolProp $_ 'until'); $u -and $u -gt $unlockNow })

    $newSettings = [ordered]@{}; $newAccepted = [ordered]@{}
    $programSets = @(); $programNames = @(); $wouldNames = @(); $programInfo = [ordered]@{}; $wouldInfo = [ordered]@{}
    # PC Helper before 0.7.2 ran the PC's own hotspot under tethering (request 143): its before-values move to hotspot
    # once, so the PC's own service start types still come back on an undo, and nothing is switched back and forth.
    if ($Before.Contains('tethering') -and -not $Before.Contains('hotspot')) {
        $moved = [ordered]@{}
        foreach ($id in @($Before['tethering'].Keys)) { if ($id -like 'svc:*') { $moved[$id] = $Before['tethering'][$id]; $Before['tethering'].Remove($id) } }
        if ($moved.Count -gt 0) { $Before['hotspot'] = $moved; if ($Before['tethering'].Count -eq 0) { $Before.Remove('tethering') } }
    }
    foreach ($name in $script:PolicySettings.Keys) {
        $prev = Get-PolProp $oldSettings $name
        $accRec = Get-PolProp $oldAccepted $name
        $prevAsk = $prev
        if ($name -eq 'hotspot' -and $null -eq $prev -and $null -eq $accRec) {
            # The first run after the update: the hotspot starts from what tethering had in force (never weaker).
            $accRec = Get-PolProp $oldAccepted 'tethering'; $prevAsk = Get-PolProp $oldSettings 'tethering'
        }
        $prevAcc = ConvertTo-PolTarget $accRec
        $prevTarget = $(if ($prev) { ConvertTo-PolTarget (Get-PolProp $prev 'target') } else { $null })
        $lastAsked = $(if ($prevAsk) { New-PolTarget ([string](Get-PolProp $prevAsk 'mode')) (Get-PolProp $prevAsk 'required') @(Get-PolProp $prevAsk 'ssids') @(Get-PolProp $prevAsk 'allow') (Get-PolProp $prevAsk 'items') @(Get-PolProp $prevAsk 'custom') } else { $null })
        $invalid = $null
        if ($policy) {
            $e = $policy.settings[$name]
            if ($null -eq $e) { $asked = New-PolTarget 'off' }
            elseif ($e.Contains('invalid')) { $invalid = [string]$e['why']; $asked = $(if ($lastAsked) { $lastAsked } else { $prevAcc }) }
            else { $asked = $e }
        } else {
            # No policy known at all (never fetched, no cache): keep what is applied, report what was asked before.
            $asked = $(if ($lastAsked) { $lastAsked } else { New-PolTarget 'off' })
        }
        if ($script:PolicyModes -cnotcontains $asked.mode) { $asked = New-PolTarget 'off' }
        $req = $(if ($invalid -or -not $policy) { $prevAcc } else { $asked })
        if ($paused) { $req = New-PolTarget 'off' }
        $waiting = (-not $stricterAllowed) -and (Test-PolStricter $name $req $prevAcc)
        $acc = $(if ($waiting) { $prevAcc } else { $req })
        $unlock = @($active | Where-Object { (Get-PolProp $_ 'setting') -ceq $name } | Sort-Object { ConvertFrom-PolIso (Get-PolProp $_ 'until') } -Descending) | Select-Object -First 1
        $eff = $(if ($unlock) { New-PolTarget 'off' } else { $acc })

        $st = 'off'; $detail = $null; $writes = 0; $rewrites = 0; $restart = $false; $desired = $null
        try {
            if ($eff.mode -eq 'enforce') {
                $desired = Get-OrbitDesired -Setting $name -Value $eff.value -Ssids @($eff.ssids) -Allow @($eff.allow) -Facts $Ctx.Facts -PolicyDir $Ctx.PolicyDir -Target $eff
                if (-not $desired.Supported) {
                    $r = Restore-OrbitSetting $Ctx $name $Before
                    $st = 'not_supported'; $detail = $desired.Detail; $restart = $r.Restart
                } else {
                    $r = Set-OrbitSetting $Ctx $name $desired $Before
                    $writes = $r.Writes; $rewrites = $r.Rewrites; $restart = $r.Restart
                    $st = 'ok'; $detail = $desired.Detail
                    if ($r.Kept) { $detail = $(if ($detail) { "$detail; " } else { '' }) + 'kept the PC''s own setting' }
                    if ($r.Waiting) { $st = 'waiting_window'; $detail = $r.Waiting }
                    if (@($desired.Programs).Count -gt 0) {
                        $programSets += $desired.AppLockerSet; $programNames += $desired.Programs
                        foreach ($n in @($desired.ProgramLabels.Keys)) { if (-not $programInfo.Contains($n)) { $programInfo[$n] = [ordered]@{ setting = $name; label = $desired.ProgramLabels[$n] } } }
                    }
                }
            } else {
                $r = Restore-OrbitSetting $Ctx $name $Before
                $restart = $r.Restart
                $st = $(if ($eff.mode -eq 'report') { 'report_only' } else { 'off' })
                if ($st -eq 'report_only') {
                    $dd = Get-OrbitDesired -Setting $name -Value $eff.value -Ssids @($eff.ssids) -Allow @($eff.allow) -Facts $Ctx.Facts -PolicyDir $Ctx.PolicyDir -Target $eff
                    if (-not $dd.Supported) { $detail = 'not supported here: ' + $dd.Detail }
                    else { $detail = Get-OrbitWouldChange $Ctx $dd $name $State $now }
                    if (@($dd.Programs).Count -gt 0) {
                        $wouldNames += $dd.Programs
                        foreach ($n in @($dd.ProgramLabels.Keys)) { if (-not $wouldInfo.Contains($n)) { $wouldInfo[$n] = [ordered]@{ setting = $name; label = $dd.ProgramLabels[$n] } } }
                    }
                }
            }
        } catch {
            $st = 'error'; $detail = 'applying failed: ' + (Get-PolClip $_.Exception.Message 200)
            Add-PolError "$name`: $detail"
            Write-PolLog "$name`: $detail" 'ERROR'
        }
        if ($invalid -and $st -ne 'error') { $st = 'error'; $detail = "the dashboard's entry is not valid ($invalid); the last applied state is kept" }
        if ($waiting -and $st -ne 'error') { $st = 'waiting_window'; $detail = 'a stricter change waits for the change window; in force now: ' + (Format-PolTarget $acc) }
        if ($unlock -and $st -ne 'error') {
            $st = 'unlocked'; $detail = 'unlocked until ' + (Get-PolProp $unlock 'until')
            $dd = Get-OrbitDesired -Setting $name -Value $acc.value -Facts $Ctx.Facts -PolicyDir $Ctx.PolicyDir
            if ($acc.mode -eq 'enforce' -and $dd.Restart) { $detail += ' (Windows may need a re-plug or a restart to allow it)' }
        }
        if ($paused -and $st -ne 'error') { $st = 'off'; $detail = 'emergency pause: Orbit''s restrictions are off' }
        if ($script:Stopped -and $st -ne 'error') { $st = 'off'; $detail = 'stopped: this PC is no longer known to Orbit; the restrictions are removed' }

        # Drift: the same target as last run, applied OK then, and still a value Orbit had already set had to be
        # written again (a value new to the setting, e.g. after a PC Helper update, is a first write, not drift).
        $reapplies = @(@(Get-PolProp $prev 'reapplies') | Where-Object { $c = ConvertFrom-PolIso $_; $c -and ($now - $c).TotalHours -lt 24 })
        if ($st -eq 'ok' -and $rewrites -gt 0 -and $prevTarget -and (Test-PolSameTarget $prevTarget $eff) -and [bool](Get-PolProp $prev 'applied_ok')) {
            $reapplies += ConvertTo-PolIso $now
            Write-PolLog ("{0}: changed on this PC; put back ({1} time(s) in 24 h)" -f $name, $reapplies.Count) 'WARN'
        }
        $restartBoot = Get-PolProp $prev 'restart_boot'
        if ($restart) { $restartBoot = [string]$Ctx.Facts.boot_id }
        $changedAt = Get-PolProp $prev 'changed_at'
        if ($writes -gt 0 -or $restart -or -not (Test-PolSameTarget $prevTarget $eff)) { $changedAt = ConvertTo-PolIso $now }
        $newSettings[$name] = [ordered]@{
            mode = $asked.mode; required = $asked.value; ssids = @($asked.ssids); allow = @($asked.allow)
            target = $eff; state = $st; detail = $(if ($detail) { Get-PolClip $detail 250 } else { $null })
            applied_ok = ($st -eq 'ok'); restart_boot = $restartBoot; reapplies = $reapplies; changed_at = $changedAt
        }
        if ($null -ne (Get-PolProp $asked 'items')) { $newSettings[$name]['items'] = [string](Get-PolProp $asked 'items') }
        $askedCustom = @(Get-PolProp $asked 'custom' | Where-Object { $null -ne $_ })
        if ($askedCustom.Count -gt 0) { $newSettings[$name]['custom'] = $askedCustom }
        $newAccepted[$name] = $acc
    }

    # Programs: AppLocker where possible, and the program guard; anything running now is ended. Labels of this run's
    # programs (the dashboard's own ones included) for the reports and the guard.
    $programNames = @($programNames | Select-Object -Unique)
    $applockerPrograms = [ordered]@{}
    foreach ($n in $programNames) { $applockerPrograms[$n] = $(if ($programInfo.Contains($n)) { $programInfo[$n]['label'] } else { "$n.exe" }) }
    $allInfo = [ordered]@{}
    foreach ($n in @($wouldInfo.Keys)) { $allInfo[$n] = $wouldInfo[$n] }
    foreach ($n in @($programInfo.Keys)) { $allInfo[$n] = $programInfo[$n] }
    Set-PolProgramInfo $allInfo
    $al = Sync-OrbitAppLocker $Ctx $programSets $Before $applockerPrograms
    foreach ($set in @($programSets | Select-Object -Unique)) {
        $s = $newSettings[$set]
        if ($s.state -eq 'ok' -and -not $s.detail) {
            if ($al.Active -and @($al.Sets) -contains $set) { $s.detail = 'Orbit program guard, plus AppLocker rules where this Windows edition enforces them' }
            elseif ($al.Detail) { $s.detail = Get-PolClip $al.Detail 250 }
        }
    }
    Stop-PolPrograms $Ctx $programNames
    # Report mode: programs that would be blocked, once a day per program.
    $seen = Get-PolProp $State 'would_seen'; if ($null -eq $seen) { $seen = [ordered]@{} }
    $seenNew = [ordered]@{}
    foreach ($k in @($seen.Keys)) { $t = ConvertFrom-PolIso $seen[$k]; if ($t -and ($now - $t).TotalHours -lt 24) { $seenNew[$k] = $seen[$k] } }
    $running = [ordered]@{}
    foreach ($r in @(Get-PolRunningPrograms $Ctx @($wouldNames | Select-Object -Unique))) {
        $set = Get-PolSettingOf $r.Name
        if (-not $running.Contains($set)) { $running[$set] = @() }
        $label = Get-PolProgramLabel $r.Name
        if ($running[$set] -notcontains $label) { $running[$set] += $label }
        if ($seenNew.Contains($r.Name)) { continue }
        Add-PolBlocked $set ($label + ' (would be blocked)')
        $seenNew[$r.Name] = ConvertTo-PolIso $now
    }
    # Which listed program is running now goes into the setting's line too (the Compliance tab shows it).
    foreach ($set in @($running.Keys)) {
        $s = $newSettings[$set]
        if ($s -and $s.state -eq 'report_only') { $s.detail = Get-PolClip ((@($s.detail, ('seen running: ' + ($running[$set] -join ', '))) | Where-Object { $_ }) -join '; ') 250 }
    }

    $State['v'] = 1
    $State['agent'] = $script:OrbitVersion
    if ($policy) {
        $State['policy_version'] = $policy.policy_version; $State['profile'] = $policy.profile
        $State['stricter_allowed'] = $stricterAllowed
    }
    $State['paused'] = $paused
    $State['stopped'] = $(if ($script:Stopped) { 'stopped: this PC is no longer known to Orbit' } else { $null })
    $State['last_error'] = $null; $State['last_run_failed_at'] = $null
    $State['applied_at'] = ConvertTo-PolIso $now
    $State['accepted'] = $newAccepted
    $State['settings'] = $newSettings
    $State['unlocks'] = @($active | ForEach-Object { [ordered]@{ id = (Get-PolProp $_ 'id'); setting = (Get-PolProp $_ 'setting'); until = (Get-PolProp $_ 'until') } })
    $State['applocker'] = [ordered]@{ active = [bool]$al.Active; sets = @($al.Sets); detail = $al.Detail }
    $State['programs'] = $programNames
    $State['program_info'] = $programInfo
    $State['would_seen'] = $seenNew
    $f = $Ctx.Facts
    $State['facts'] = [ordered]@{ edition = $f.edition; home = $f.home; build = $f.build; ubr = $f.ubr; role = $f.role; rdp_host = $f.rdp_host
                                 wlan = $f.wlan; applocker = $f.applocker; bitlocker = $f.bitlocker; boot_id = $f.boot_id }
}

function Invoke-OrbitRestoreAllRun {
    # Undo everything Orbit changed (uninstall): every recorded before-value, Orbit's AppLocker rules, the program list.
    # Returns the list of settings that could not be undone (empty = everything is back); their records stay in $Before
    # (C21.1). A failed restore ends the run with exit code 1.
    param($Ctx, $State, $Before)
    $failed = New-Object System.Collections.Generic.List[string]
    foreach ($name in @(@($Before.Keys) | Where-Object { $_ -ne '_applocker' })) {
        try { [void](Restore-OrbitSetting $Ctx $name $Before) }
        catch {
            $failed.Add($name)
            Add-PolError "$name`: undo failed: $($_.Exception.Message)"; Write-PolLog "$name`: undo failed: $($_.Exception.Message)" 'ERROR'
        }
    }
    $al = Sync-OrbitAppLocker $Ctx @() $Before
    if ($Before.Contains('_applocker')) { $failed.Add('_applocker'); Add-PolError "AppLocker: undo failed: $($al.Detail)"; Write-PolLog "AppLocker: undo failed: $($al.Detail)" 'ERROR' }
    $off = [ordered]@{}
    foreach ($name in $script:PolicySettings.Keys) {
        $bad = ($failed -contains $name)
        $off[$name] = [ordered]@{ mode = 'off'; required = $null; ssids = @(); target = (New-PolTarget 'off'); state = $(if ($bad) { 'error' } else { 'off' })
                                  detail = $(if ($bad) { 'the undo failed; the original values are kept in before.json' } else { 'restrictions removed (Orbit uninstall)' })
                                  applied_ok = $false; restart_boot = $null; reapplies = @(); changed_at = (ConvertTo-PolIso $script:Now) }
    }
    $State['settings'] = $off
    $State['accepted'] = [ordered]@{}
    $State['programs'] = @()
    $State['program_info'] = [ordered]@{}
    $State['applocker'] = [ordered]@{ active = [bool]$al.Active; sets = @($al.Sets); detail = $al.Detail }
    $State['applied_at'] = ConvertTo-PolIso $script:Now
    if ($failed.Count -gt 0) {
        $State['last_error'] = 'restore-all failed for: ' + ($failed -join ', ')
        $State['last_run_failed_at'] = ConvertTo-PolIso $script:Now
        Write-PolLog ('restore-all: NOT everything is undone; failed: ' + ($failed -join ', ') + '. before.json is kept; run -RestoreAll again') 'ERROR'
    } else { Write-PolLog 'restore-all: every Orbit restriction undone' }
    return $failed.ToArray()
}

function Write-PolFailureState {
    # The engine failed outside a single setting: say so in state.json (last_error), so orbit.policy reports "error" and
    # the dashboard stops showing the last good state as if all were well (C21.10). Best effort; never throws.
    param([string]$Message)
    if ($PlanOnly) { return }
    try {
        $stateFile = Join-Path $script:PolicyDir 'state.json'
        $st = Read-PolJsonFile $stateFile; if ($null -eq $st) { $st = [ordered]@{} }
        $st['last_error'] = Get-PolClip $Message 250
        $st['last_run_failed_at'] = ConvertTo-PolIso $script:Now
        $st['errors'] = @($script:Errors.ToArray() + @((Get-PolClip $Message 250)) | Select-Object -Unique | Select-Object -First 20)
        Save-PolJsonFile $stateFile $st
    } catch { Write-PolLog ('could not store the failure in state.json: ' + $_.Exception.Message) 'WARN' }
}

function Open-PolRunLock {
    try { return [IO.File]::Open((Join-Path $script:PolicyDir 'policy.lock'), 'OpenOrCreate', 'ReadWrite', 'None') } catch { return $null }
}

function Invoke-OrbitPolicyPass {
    # One run of the engine while the run lock is held. Returns @{ Exit; Programs; Ctx }.
    $script:Errors.Clear(); $script:NewBlocked.Clear(); $script:FreshPolicy = $false; $script:FreshToken = $null
    $script:BeforeFile = $null; $script:BeforeLast = $null
    $programs = @(); $ctx = $null; $before = $null; $beforeReady = $false; $exit = 0; $jsonOut = $null
    try {
        $ctx = New-OrbitPolicyContext -Root $RegistryRoot -DataDir $DataDir -PlanOnly:$PlanOnly -FactsFile $FactsFile
        if ($ctx.Production -and -not $PlanOnly) {
            # Firefox's locked download folder for "block all": inherits the data folder's ACL (SYSTEM and Administrators).
            $nd = Join-Path $script:PolicyDir 'no-downloads'
            if (-not (Test-Path -LiteralPath $nd)) { New-Item -ItemType Directory -Path $nd -Force | Out-Null }
        }
        $stateFile = Join-Path $script:PolicyDir 'state.json'
        $beforeFile = Join-Path $script:PolicyDir 'before.json'
        $state = Read-PolJsonFile $stateFile; if ($null -eq $state) { $state = [ordered]@{} }
        $before = Read-PolBefore $beforeFile      # throws when before.json and its .bak are both damaged
        $beforeReady = $true
        if (-not $PlanOnly) { $script:BeforeFile = $beforeFile }
        $failed = @()
        $oldVer = [string](Get-PolProp $state 'policy_version'); $oldPaused = [bool](Get-PolProp $state 'paused')
        $oldUnlocks = (@(Get-PolProp $state 'unlocks') | Where-Object { $_ } | ForEach-Object { ($_ | ConvertTo-Json -Compress -Depth 4) }) -join '|'
        if ($RestoreAll) { $failed = @(Invoke-OrbitRestoreAllRun $ctx $state $before) }
        else { Invoke-OrbitPolicyApply $ctx $state $before | Out-Null }
        if ($failed.Count -gt 0) { $exit = 1 }
        $programs = @($state['programs'] | Where-Object { $_ })
        if (-not $PlanOnly) {
            $why = @()
            if ([string](Get-PolProp $state 'policy_version') -ne $oldVer) { $why += 'policy version changed' }
            if ([bool](Get-PolProp $state 'paused') -ne $oldPaused) { $why += $(if ([bool](Get-PolProp $state 'paused')) { 'emergency pause on' } else { 'emergency pause off' }) }
            $newUnlocks = (@(Get-PolProp $state 'unlocks') | Where-Object { $_ } | ForEach-Object { ($_ | ConvertTo-Json -Compress -Depth 4) }) -join '|'
            if ($newUnlocks -ne $oldUnlocks) { $why += 'unlock changed' }
            if (@($ctx.Actions | Where-Object { $_.done }).Count -gt 0) { $why += 'settings written' }
            if ($RestoreAll) { $why += 'restore-all' }
            if ($why.Count -gt 0) { $script:ReportReason = ($why -join ', '); Write-PolLog ('this run changed something (' + $script:ReportReason + ')') }
        }
        # The tray's "Ask IT for USB access" files (before errors are stored, so a failure shows in orbit.policy).
        if (-not $PlanOnly -and -not ($RestoreAll -and $failed.Count -gt 0)) { Save-OrbitTrayFiles $ctx $state -Remove:$RestoreAll }
        $state['errors'] = $script:Errors.ToArray()
        if (-not $PlanOnly) {
            Save-PolBefore $before
            Save-PolJsonFile $stateFile $state
            Save-PolBlocked $script:NewBlocked.ToArray()
            Save-PolSim $ctx
            # Outside HKLM the guard is never run (it would end real programs): a heartbeat stands in for it.
            if (-not $ctx.Production -and $programs.Count -gt 0) {
                Save-PolJsonFile (Join-Path $script:PolicyDir 'guard.json') ([ordered]@{ at = (ConvertTo-PolIso $script:Now); names = $programs; pid = 0; simulated = $true })
            }
        }
        $summary = @($state['settings'].Keys | ForEach-Object { '{0}={1}' -f $_, $state['settings'][$_].state }) -join ' '
        Write-PolLog ("{0} done{1}: {2}" -f $(if ($RestoreAll) { 'restore-all' } else { 'policy run' }), $(if ($PlanOnly) { ' (plan only)' } else { '' }), $summary)
        if (-not $PlanOnly -and @($ctx.Actions | Where-Object { $_.done -and $_.setting -eq 'downloads' }).Count -gt 0) {
            Write-PolLog 'downloads: the rule changed; browsers pick up the download rule when reopened' }
        if ($Json) {
            $states = [ordered]@{}
            foreach ($k in $state['settings'].Keys) { $s = $state['settings'][$k]; $states[$k] = [ordered]@{ state = $s.state; mode = $s.mode; required = $s.required; target = (Format-PolTarget $s.target); detail = $s.detail } }
            $jsonOut = ([ordered]@{ policy_version = [string](Get-PolProp $state 'policy_version'); states = $states; actions = $ctx.Actions.ToArray()
                                         errors = $script:Errors.ToArray(); applocker = $state['applocker']; programs = $programs
                                         restore_failed = @($failed); clock_skew_seconds = $script:ClockSkewSec })
        }
    } catch {
        $msg = $_.Exception.Message
        Write-PolLog ("policy run failed: {0} (line {1})" -f $msg, $_.InvocationInfo.ScriptLineNumber) 'ERROR'
        Write-PolFailureState $msg
        if ($Json) { $jsonOut = ([ordered]@{ failed = $msg; line = $_.InvocationInfo.ScriptLineNumber }) }
        $exit = 1
    } finally {
        # Whatever happened, the PC's original values reach the disk (C21.2).
        if ($beforeReady -and -not $PlanOnly) { try { Save-PolBefore $before } catch { Write-PolLog ('before.json could not be saved: ' + $_.Exception.Message) 'ERROR' } }
    }
    return @{ Exit = $exit; Programs = $programs; Ctx = $ctx; Json = $jsonOut }
}

function Send-OrbitPolicyStatus {
    # O118: right after a run that changed something, the PC sends the same report the orbit.policy item makes
    # (collectors\policy.ps1) to POST /api/agent/policy-status, so the dashboard does not wait for the next Zabbix
    # round (5 min item + 5 min server loop). Never throws; the regular report still comes and carries the same data.
    $reason = $script:ReportReason
    try {
        $col = Join-Path (Split-Path -Parent $PSScriptRoot) 'collectors\policy.ps1'
        if (-not (Test-Path -LiteralPath $col)) { Write-PolLog 'status report: no collectors\policy.ps1 next to the policy folder' 'WARN'; return }
        $cargs = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $col)
        if ($script:TestRun) {
            $cargs += @('-RegistryRoot', $RegistryRoot)
            if ($FactsFile) { $cargs += @('-FactsFile', $FactsFile) }
            if ($NowUtc) { $cargs += @('-NowUtc', $NowUtc) }
        }
        $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        # Agent 0.7.9: this run is not the monitor's, so it is not its heartbeat (OrbitCommon Write-OrbitHeartbeat).
        $env:ORBIT_NO_HEARTBEAT = '1'
        try { $text = ((& $psExe @cargs) | Out-String).Trim() } finally { Remove-Item Env:\ORBIT_NO_HEARTBEAT -ErrorAction SilentlyContinue }
        if (-not $text.StartsWith('{')) { Write-PolLog ('status report: the collector gave no report (' + (Get-PolClip $text 80) + ')') 'WARN'; return }
        if ($StatusOutFile) { [IO.File]::WriteAllText($StatusOutFile, $text, (New-Object Text.UTF8Encoding($false))); Write-PolLog ("status report written to the test file ($reason)"); return }
        if ($Offline -or $SimulateStatus -gt 0 -or $PolicyFile) { return }
        $inst = Read-PolJsonFile (Join-Path $DataDir 'installed.json')
        if ($null -eq $inst) { return }
        $deviceKey = [string](Get-PolProp $inst 'device_key')
        if (-not $deviceKey) { $meta = [string](Get-PolProp $inst 'host_metadata'); if ($meta -match '(^|;)key=([^;]+)') { $deviceKey = $Matches[2] } }
        $base = [string](Get-PolProp $inst 'dashboard')
        $caPath = Join-Path $ProgramDir 'orbit-root-ca.crt'
        $idFile = Join-Path $DataDir 'update-id.txt'
        if ($base -notmatch '^https://[A-Za-z0-9.-]+(:\d{1,5})?$' -or -not $deviceKey -or -not (Test-Path -LiteralPath $caPath) -or -not (Test-Path -LiteralPath $idFile)) {
            Write-PolLog 'status report: not sent (Orbit is not fully set up on this PC); the regular report carries it' 'WARN'; return
        }
        $ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $caPath
        $identity = ([IO.File]::ReadAllText($idFile)).Trim()
        if ($identity -notmatch '^[0-9a-f]{64}$') { return }
        Import-OrbitType -Name 'OrbitAgent.UpdateHttp' -Source (Get-OrbitHttpHelperSource)
        [OrbitAgent.UpdateHttp]::PinnedCa = $ca
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $url = '{0}/api/agent/policy-status?device_key={1}' -f $base, [uri]::EscapeDataString($deviceKey)
        $body = (New-Object Text.UTF8Encoding($false)).GetBytes($text)
        $r = [OrbitAgent.UpdateHttp]::Send('POST', $url, "Orbit-Agent $identity", $body, 64KB, 20000)
        if ($r.Error) { Write-PolLog ("status report: not sent ($($r.Error)); the regular report carries it") 'WARN' }
        elseif ($r.Status -eq 200) { Write-PolLog ("status report sent right away ($reason)") }
        else { Write-PolLog ("status report: the server answered HTTP $($r.Status); the regular report carries it") 'WARN' }
    } catch { Write-PolLog ('status report: ' + (Get-PolClip $_.Exception.Message 150)) 'WARN' }
}

function Invoke-OrbitPolicy {
    if (-not (Test-Path -LiteralPath $DataDir)) { if (-not $Json) { Write-Host "No Orbit data folder ($DataDir); nothing to do." }; return 0 }
    if (-not $PlanOnly -and -not (Test-Path -LiteralPath $script:PolicyDir)) { New-Item -ItemType Directory -Path $script:PolicyDir -Force | Out-Null }
    if ($NowUtc) {
        $t = ConvertFrom-PolIso $NowUtc
        if ($null -eq $t) { throw "-NowUtc '$NowUtc' is not a UTC time like 2026-10-04T12:00:00Z" }
        $script:Now = $t
    }
    # One run at a time: a lock file in the admin-only folder (a named mutex could be squatted by any user).
    $lock = $null
    $marker = Join-Path $script:PolicyDir 'rerun.flag'
    if (-not $PlanOnly) {
        $lock = Open-PolRunLock
        if (-not $lock -and $RestoreAll) {
            # An undo must not report "done" because another run was busy: wait for the lock (up to 60 s).
            $until = (Get-Date).AddSeconds(60)
            while (-not $lock -and (Get-Date) -lt $until) { Start-Sleep -Seconds 2; $lock = Open-PolRunLock }
            if (-not $lock) { Write-PolLog 'restore-all: another policy run holds the lock; nothing was undone' 'ERROR'; return 1 }
        } elseif (-not $lock) {
            # "Apply now" (or any run) while another run is busy: leave a marker, so the run in progress goes through
            # the policy once more when it ends (C21.12). A second try after a moment closes the gap at the very end.
            if (-not $OnSignIn) {
                try { [IO.File]::WriteAllText($marker, (ConvertTo-PolIso $script:Now)) } catch { }
                Start-Sleep -Seconds 2
                $lock = Open-PolRunLock
                if ($lock) { Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue }
            }
            if (-not $lock) { Write-PolLog $(if ($OnSignIn) { 'another policy run is in progress; sign-in run skipped' } else { 'another policy run is in progress; it will run once more when it ends' }); return 0 }
        }
    }
    # Sign-in storms on RDP servers (C21.13): the sign-in task skips when the last run is under 2 minutes old.
    if ($OnSignIn -and -not $PlanOnly) {
        $applied = ConvertFrom-PolIso (Get-PolProp (Read-PolJsonFile (Join-Path $script:PolicyDir 'state.json')) 'applied_at')
        if ($applied -and [Math]::Abs(($script:Now - $applied).TotalSeconds) -lt 120) {
            Write-PolLog 'sign-in run skipped: the last run is under 2 minutes old'
            if ($lock) { $lock.Dispose() }
            return 0
        }
    }
    $res = @{ Exit = 0; Programs = @(); Ctx = $null }
    try {
        for ($pass = 1; $pass -le 2; $pass++) {
            if ($pass -gt 1 -and -not $NowUtc) { $script:Now = [datetime]::UtcNow }
            $o = @(Invoke-OrbitPolicyPass); $res = $o[-1]
            if ($PlanOnly -or $RestoreAll -or $res.Exit -ne 0 -or -not (Test-Path -LiteralPath $marker)) { break }
            Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue
            Write-PolLog 'a run was asked for while this one was busy; running once more'
        }
        if ($RestoreAll -or $res.Exit -eq 0) { Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue }
    } finally {
        if ($lock) { $lock.Dispose() }
    }
    if ($script:ReportReason -and -not $PlanOnly -and ($StatusOutFile -or -not $script:TestRun)) { Send-OrbitPolicyStatus }
    if ($Json -and $res.Json) { Write-OrbitJson $res.Json -Depth 8 }
    if ($res.Exit -eq 0 -and $res.Programs.Count -gt 0 -and $res.Ctx.Production -and -not $PlanOnly -and -not $RestoreAll -and $GuardSeconds -gt 0) {
        Invoke-OrbitProgramGuard -Seconds $GuardSeconds
    }
    return $res.Exit
}

# Dot-sourced (tests): define the functions only.
if ($MyInvocation.InvocationName -eq '.') { return }
if (-not $script:TestRun -and -not $PlanOnly -and ($FactsFile -or $NowUtc -or $PolicyFile -or $Offline -or $SimulateStatus)) {
    [Console]::Error.WriteLine('-FactsFile, -NowUtc, -PolicyFile, -Offline and -SimulateStatus are for tests (a test -RegistryRoot) or -PlanOnly')
    exit 2
}
$code = @(Invoke-OrbitPolicy)
exit ([int]$code[-1])
