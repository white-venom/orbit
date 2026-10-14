# Test-LiveLeftovers.ps1 - plain PowerShell tests for the agent 0.3.2 additions to updater\OrbitLive.ps1 (docs/live-updates.md):
#   - lock / unlock: the Security log entries (4800 / 4801) as the orbit.logons entries collectors\logons.ps1 makes, queued
#     for the next "logons" push;
#   - the PC's details at registration: the push body, the triggers (start, Orbit Setup's details.json), the marker, and
#     every answer of the server (mock server and mock collectors);
#   - the installer's audit subcategory for lock / unlock: who owns it, updates, -Uninstall (mock auditpol).
# No Pester. Nothing on this PC is changed: no task, no service, no audit or event log setting.
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File .\Test-LiveLeftovers.ps1

$ErrorActionPreference = 'Stop'
$agentDir = Split-Path -Parent $PSScriptRoot
$liveScript = Join-Path $agentDir 'updater\OrbitLive.ps1'
$Root = Join-Path $env:TEMP ('orbit-live2-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$Pd = Join-Path $Root 'data'; $Pf = Join-Path $Root 'program'
New-Item -ItemType Directory -Path $Pd, $Pf, (Join-Path $Pd 'idle') -Force | Out-Null
$env:ORBIT_DATA_DIR = $Pd

. $liveScript -NoRun -DataDir $Pd -ProgramDir $Pf
$ErrorActionPreference = 'Stop'

$fail = 0
function Check { param([string]$Name, [bool]$Ok, $Info = '')
    if ($Ok) { Write-Host ("ok    {0}" -f $Name) } else { $script:fail++; Write-Host ("FAIL  {0}  {1}" -f $Name, $Info) -ForegroundColor Red }
}
function Utc { param([string]$s) return [datetime]::Parse($s, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal) }
function Json { param($Bytes) return ((New-Object Text.UTF8Encoding($false)).GetString($Bytes) | ConvertFrom-Json) }
function LockXml { param([int]$Id = 4800, [string]$User = 'ravi', [string]$Domain = 'OFFICE', [string]$LogonId = '0x3e7a1', [string]$Session = '2')
    return @"
<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System><Provider Name="Microsoft-Windows-Security-Auditing"/><EventID>$Id</EventID></System>
<EventData><Data Name="TargetUserSid">S-1-5-21-1-2-3-1001</Data><Data Name="TargetUserName">$User</Data><Data Name="TargetDomainName">$Domain</Data><Data Name="TargetLogonId">$LogonId</Data><Data Name="SessionId">$Session</Data></EventData></Event>
"@
}

$now = Utc '2026-10-13T09:00:30Z'

# ============================================================ 1. lock / unlock entries (pure)
$e = ConvertFrom-LiveLockEvent -Id 4800 -TimeUtc (Utc '2026-10-13T09:00:12Z') -Xml (LockXml)
Check 'lock: 4800 -> the orbit.logons entry (lock, user, domain, logon id, its Windows session; no type, no source)' ($e -and $e.at -eq '2026-10-13T09:00:12Z' -and $e.event -eq 'lock' -and $e.user -eq 'ravi' -and $e.domain -eq 'OFFICE' -and $e.logon_id -eq '0x3e7a1' -and $e.session_id -eq 2 -and $null -eq $e.logon_type -and $null -eq $e.source_ip -and $null -eq $e.source_host) ($e | ConvertTo-Json -Compress)
Check 'lock: the same keys in the same order as collectors\logons.ps1' ((@($e.Keys) -join ',') -eq 'at,event,user,domain,logon_type,source_ip,source_host,logon_id,session_id') (@($e.Keys) -join ',')
$u = ConvertFrom-LiveLockEvent -Id 4801 -TimeUtc (Utc '2026-10-13T09:05:00Z') -Xml (LockXml -Id 4801 -Domain '-' -LogonId '' -Session 'x')
Check 'unlock: 4801 -> unlock; "-", empty values and a session that is not a number are no value' ($u.event -eq 'unlock' -and $null -eq $u.domain -and $null -eq $u.logon_id -and $null -eq $u.session_id) ($u | ConvertTo-Json -Compress)
Check 'lock: system, machine (...$), DWM- and UMFD- accounts are left out' ($null -eq (ConvertFrom-LiveLockEvent -Id 4800 -TimeUtc $now -Xml (LockXml -User 'SYSTEM')) -and $null -eq (ConvertFrom-LiveLockEvent -Id 4800 -TimeUtc $now -Xml (LockXml -User 'PC01$')) -and $null -eq (ConvertFrom-LiveLockEvent -Id 4800 -TimeUtc $now -Xml (LockXml -User 'DWM-3')) -and $null -eq (ConvertFrom-LiveLockEvent -Id 4800 -TimeUtc $now -Xml (LockXml -User 'umfd-1')))
Check 'lock: another event id, no XML or broken XML -> nothing' ($null -eq (ConvertFrom-LiveLockEvent -Id 4624 -TimeUtc $now -Xml (LockXml)) -and $null -eq (ConvertFrom-LiveLockEvent -Id 4800 -TimeUtc $now -Xml '') -and $null -eq (ConvertFrom-LiveLockEvent -Id 4800 -TimeUtc $now -Xml '<Event'))
$logonsText = [IO.File]::ReadAllText((Join-Path $agentDir 'collectors\logons.ps1'))
Check 'lock: collectors\logons.ps1 maps 4800 / 4801 the same way (lock / unlock, no logon type, the session)' ($logonsText -match "4800 \{ \`$kind = 'lock'; \`$lt = \`$null \}" -and $logonsText -match "4801 \{ \`$kind = 'unlock'; \`$lt = \`$null \}" -and $logonsText -match 'session_id  = \$sessionId' -and $logonsText -match "Get-Data \`$r 'SessionId'")

# The queued event of the watcher (its EventRecord) -> the entry; the record is disposed.
$script:Disposed = 0
function FakeRecord([int]$Id, [string]$Xml, $Time) {
    $r = [pscustomobject]@{ Id = $Id; TimeCreated = $Time }
    $r | Add-Member -MemberType ScriptMethod -Name ToXml -Value ([scriptblock]::Create("return @'`n$Xml`n'@"))
    $r | Add-Member -MemberType ScriptMethod -Name Dispose -Value { $script:Disposed++ }
    return [pscustomobject]@{ SourceEventArgs = [pscustomobject]@{ EventRecord = $r } }
}
$l = Get-LiveLockRecord (FakeRecord 4800 (LockXml) ([datetime]'2026-10-13T14:30:12'))
Check 'watcher event: its record becomes the entry (local time -> UTC), the record is disposed' ($l -and $l.event -eq 'lock' -and $l.at -eq (ConvertTo-OrbitIso ([datetime]'2026-10-13T14:30:12').ToUniversalTime()) -and $script:Disposed -eq 1) ($l | ConvertTo-Json -Compress)
Check 'watcher event: no record (an EventException) -> nothing' ($null -eq (Get-LiveLockRecord ([pscustomobject]@{ SourceEventArgs = [pscustomobject]@{ EventRecord = $null } })))

# ============================================================ 2. the "logons" push (mock server)
$b = Json (New-LivePushBody -DeviceKey 'K' -Kinds @('logons', 'idle') -Logons @($e, $u) -NowUtc $now)
Check 'push body: kinds logons, the entries in "logons"' ((@($b.kinds) -join ',') -eq 'logons,idle' -and @($b.logons).Count -eq 2 -and $b.logons[0].event -eq 'lock' -and $b.logons[1].event -eq 'unlock') ($b | ConvertTo-Json -Compress -Depth 5)
$b = Json (New-LivePushBody -DeviceKey 'K' -Kinds @('idle') -Logons @($e) -NowUtc $now)
Check 'push body: no "logons" part without the kind' (-not $b.PSObject.Properties['logons'])
$b = Json (New-LivePushBody -DeviceKey 'K' -Kinds @('logons') -Logons @(@(1..70) | ForEach-Object { $x = [ordered]@{}; foreach ($k in $e.Keys) { $x[$k] = $e[$k] }; $x.logon_id = "0x$_"; $x }) -NowUtc $now)
Check 'push body: at most 50 entries, the newest' (@($b.logons).Count -eq 50 -and $b.logons[49].logon_id -eq '0x70' -and $b.logons[0].logon_id -eq '0x21')

$identity = 'ab' * 32
function Set-Install([string]$Key = 'TEST KEY/1') {
    $sha = [Security.Cryptography.HashAlgorithmName]::SHA256
    $k = [Security.Cryptography.ECDsa]::Create([Security.Cryptography.ECCurve]::CreateFromFriendlyName('nistP256'))
    $rq = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=Orbit Leftovers Test Root', $k, $sha)
    $ca = $rq.CreateSelfSigned([DateTimeOffset]::Now.AddDays(-1), [DateTimeOffset]::Now.AddYears(1))
    [IO.File]::WriteAllBytes((Join-Path $Pf 'orbit-root-ca.crt'), $ca.Export('Cert'))
    $inst = [ordered]@{ version = '0.3.2'; dashboard = 'https://orbit:8443'; ca_thumbprint = $ca.Thumbprint; device_key = $Key }
    [IO.File]::WriteAllText((Join-Path $Pd 'installed.json'), (ConvertTo-Json -InputObject $inst -Compress))
    [IO.File]::WriteAllText((Join-Path $Pd 'update-id.txt'), $identity)
}
Set-Install
$script:Sent = New-Object System.Collections.ArrayList
$script:Answer = @{ Status = 200; Error = $null; RetryAfter = $null; Body = [Text.Encoding]::UTF8.GetBytes('{"stored":0}') }
$script:Sender = { param($Url, $Auth, [byte[]]$Body) [void]$script:Sent.Add(@{ Url = $Url; Auth = $Auth; Body = (Json $Body) }); return $script:Answer }
$script:PushBlockedUntil = [datetime]::MinValue
$script:UsbRunner = { return '{"v":1,"events":[],"error":null}' }
$readIdle = { return @{} }
$st = New-LiveState
[void](Invoke-LiveStep -State $st -Hits @{ usb = $false; sessions = $false; idle = $false } -NowUtc $now -ReadIdle $readIdle)
$script:Sent.Clear()
$r = Invoke-LiveStep -State $st -Hits @{ usb = $false; sessions = $false; idle = $false; logons = $true; locks = @($e) } -NowUtc $now.AddSeconds(1) -ReadIdle $readIdle
$p = if ($script:Sent.Count) { $script:Sent[$script:Sent.Count - 1].Body } else { $null }
Check 'step: a lock -> one "logons" push with its entry at once' ($r -eq 'sent' -and $p -and (@($p.kinds) -join ',') -eq 'logons' -and @($p.logons).Count -eq 1 -and $p.logons[0].user -eq 'ravi' -and $st.Locks.Count -eq 0) ($p | ConvertTo-Json -Compress -Depth 5)
$r = Invoke-LiveStep -State $st -Hits @{ usb = $false; sessions = $false; idle = $false; logons = $true; locks = @($u) } -NowUtc $now.AddSeconds(2) -ReadIdle $readIdle
Check 'step: the unlock a second later waits (one push per kind every 5 s), kept in the queue' ($null -eq $r -and $st.Locks.Count -eq 1 -and $st.Dirty.logons)
$r = Invoke-LiveStep -State $st -Hits @{ usb = $false; sessions = $true; idle = $false } -NowUtc $now.AddSeconds(7) -ReadIdle $readIdle
$p = $script:Sent[$script:Sent.Count - 1].Body
Check '... then goes with the next change' ($r -eq 'sent' -and (@($p.kinds) -join ',') -eq 'sessions,logons' -and $p.logons[0].event -eq 'unlock' -and $st.Locks.Count -eq 0) (@($p.kinds) -join ',')
$n = $script:Sent.Count
$r = Invoke-LiveStep -State $st -Hits @{ usb = $false; sessions = $false; idle = $false; logons = $true; locks = @() } -NowUtc $now.AddSeconds(20) -ReadIdle $readIdle
Check 'step: a lock event that gave no entry (a system account) sends nothing' ($null -eq $r -and $script:Sent.Count -eq $n)
$old = @{ Dirty = @{ usb = $false; sessions = $false; idle = $false }; LastSent = @{}; IdlePrev = @{}; IdleCheckAt = $now; IdleDirty = $false; WaitSeconds = 0 }
$r = Invoke-LiveStep -State $old -Hits @{ usb = $false; sessions = $false; idle = $false; logons = $true; locks = @($e) } -NowUtc $now.AddSeconds(30) -ReadIdle $readIdle
Check 'step: a state made before this version (no queue yet) still works' ($r -eq 'sent' -and (@($script:Sent[$script:Sent.Count - 1].Body.kinds) -join ',') -eq 'logons')

# ============================================================ 3. the details body (pure)
$inv = '{"hostname":"DESKTOP-NEW42","device_key":"TEST KEY/1","cpu":"Intel","os":{"name":"Windows 11 Pro"},"monitors":[{"name":"Dell"}]}'
$ips = '[{"interface":"Ethernet","ip":"192.168.5.142","prefix":24}]'
$b = Json (New-LiveDetailsBody -DeviceKey 'TEST KEY/1' -InventoryJson $inv -IpsJson $ips -NowUtc $now)
Check 'details body: kinds [details], the inventory and ips as the collectors printed them' ((@($b.kinds) -join ',') -eq 'details' -and $b.device_key -eq 'TEST KEY/1' -and $b.at -eq '2026-10-13T09:00:30Z' -and $b.details.inventory.device_key -eq 'TEST KEY/1' -and $b.details.inventory.os.name -eq 'Windows 11 Pro' -and $b.details.ips[0].ip -eq '192.168.5.142') ($b | ConvertTo-Json -Compress -Depth 6)
$raw = (New-Object Text.UTF8Encoding($false)).GetString((New-LiveDetailsBody -DeviceKey 'TEST KEY/1' -InventoryJson "  $inv`r`n" -IpsJson $ips -NowUtc $now))
Check 'details body: the inventory text is used as it is (no round trip)' ($raw.Contains('"inventory":' + $inv + ',"ips":' + $ips + '}}'))
$b = Json (New-LiveDetailsBody -DeviceKey 'K' -InventoryJson $inv -IpsJson 'error: busy' -NowUtc $now)
Check 'details body: ips that are not a JSON list are left out' ($b -and -not $b.details.PSObject.Properties['ips'])
$bigIps = '[' + ((1..400 | ForEach-Object { '{"interface":"Ethernet ' + $_ + '","ip":"10.0.' + [math]::Floor($_ / 250) + '.' + ($_ % 250) + '","description":"' + ('x' * 120) + '"}' }) -join ',') + ']'
$bytes = New-LiveDetailsBody -DeviceKey 'K' -InventoryJson $inv -IpsJson $bigIps -NowUtc $now
Check ("details body: never larger than the server takes ({0} bytes; the ips part goes first)" -f $bytes.Length) ($bytes.Length -le 60KB -and -not (Json $bytes).details.PSObject.Properties['ips'])
$huge = '{"device_key":"K","pad":"' + ('y' * 70000) + '"}'
Check 'details body: an inventory too large alone -> nothing (Zabbix brings it)' ($null -eq (New-LiveDetailsBody -DeviceKey 'K' -InventoryJson $huge -IpsJson $ips -NowUtc $now))
Check 'details body: no inventory, not JSON, or no device_key -> nothing' ($null -eq (New-LiveDetailsBody -DeviceKey 'K' -InventoryJson '' -IpsJson $ips) -and $null -eq (New-LiveDetailsBody -DeviceKey 'K' -InventoryJson '{broken' -IpsJson $ips) -and $null -eq (New-LiveDetailsBody -DeviceKey 'K' -InventoryJson '{"cpu":"x"}' -IpsJson $ips) -and $null -eq (New-LiveDetailsBody -DeviceKey 'K' -InventoryJson '[1]' -IpsJson $ips))
Check 'details answer: the outcome word' ((Get-LiveDetailsOutcome ([Text.Encoding]::UTF8.GetBytes('{"stored":0,"details":"created"}'))) -eq 'created' -and (Get-LiveDetailsOutcome ([Text.Encoding]::UTF8.GetBytes('{"stored":0}'))) -eq '' -and (Get-LiveDetailsOutcome $null) -eq '' -and (Get-LiveDetailsOutcome ([Text.Encoding]::UTF8.GetBytes('junk'))) -eq '')

# ============================================================ 4. the details step (mock collectors + server)
function Answer([int]$Status, [string]$Text = '', [string]$RetryAfter = $null) { return @{ Status = $Status; Error = $null; RetryAfter = $RetryAfter; Body = $(if ($Text) { [Text.Encoding]::UTF8.GetBytes($Text) } else { $null }) } }
$script:Runs = @{ inventory = 0; ips = 0 }
$script:DetailsRunner = { param($Name) $script:Runs[$Name]++; if ($Name -eq 'inventory') { return $inv } else { return $ips } }
$script:Sent.Clear()
Remove-Item -LiteralPath $script:DetailsMarker, $script:SetupDetailsFile -ErrorAction SilentlyContinue
$ds = New-LiveDetailsState
$script:Answer = Answer 404 '{"code":"unknown_device"}'
$r = Invoke-LiveDetailsStep -State $ds -NowUtc $now
$p = if ($script:Sent.Count) { $script:Sent[0] } else { $null }
Check 'details: at the start -> the collectors run and the details go to /api/agent/push with the PC''s identity' ($p -and $p.Url -eq 'https://orbit:8443/api/agent/push' -and $p.Auth -eq "Orbit-Agent $identity" -and (@($p.Body.kinds) -join ',') -eq 'details' -and $p.Body.details.inventory.hostname -eq 'DESKTOP-NEW42' -and $script:Runs.inventory -eq 1 -and $script:Runs.ips -eq 1) ($p | ConvertTo-Json -Compress -Depth 6)
Check 'details: 404 (Orbit Setup has not sent the PC''s details yet) -> again in 30 s' ($r -eq 'not_enrolled' -and $ds.NextAt -eq $now.AddSeconds(30) -and -not $ds.Done) "$r $($ds.NextAt)"
Check 'details: nothing before then' ($null -eq (Invoke-LiveDetailsStep -State $ds -NowUtc $now.AddSeconds(10)) -and $script:Sent.Count -eq 1)
[void](Invoke-LiveDetailsStep -State $ds -NowUtc $now.AddSeconds(31))
[void](Invoke-LiveDetailsStep -State $ds -NowUtc $now.AddSeconds(152))
[void](Invoke-LiveDetailsStep -State $ds -NowUtc $now.AddSeconds(453))
Check 'details: after a few 404s it stops asking (each one counts as a failed check on the server)' ($script:Sent.Count -eq 4 -and $ds.NextAt -eq [datetime]::MaxValue -and $script:Runs.inventory -eq 1) "$($script:Sent.Count) $($ds.NextAt) $($script:Runs.inventory)"
Check 'details: the collectors ran once for these tries (the body is kept 10 minutes)' ($script:Runs.inventory -eq 1)
# Orbit Setup sends the PC's details (it writes details.json): the push goes at once.
[IO.File]::WriteAllText($script:SetupDetailsFile, '{"alias":"Accounts 42"}')
(Get-Item -LiteralPath $script:SetupDetailsFile).LastWriteTimeUtc = $now.AddSeconds(500)
$script:Answer = Answer 200 '{"stored":0,"details":"created"}'
$r = Invoke-LiveDetailsStep -State $ds -NowUtc $now.AddSeconds(501)
$m = Read-LiveDetailsMarker
Check 'details: details.json written by Orbit Setup -> pushed at once; "created" -> done, marker written' ($r -eq 'created' -and $ds.Done -and $script:Sent.Count -eq 5 -and $m.device_key -eq 'TEST KEY/1' -and $m.version -eq $script:OrbitVersion -and $m.outcome -eq 'created') "$r"
Check 'details: done -> nothing more' ($null -eq (Invoke-LiveDetailsStep -State $ds -NowUtc $now.AddSeconds(600)) -and $script:Sent.Count -eq 5)
(Get-Item -LiteralPath $script:SetupDetailsFile).LastWriteTimeUtc = $now.AddSeconds(700)
$r = Invoke-LiveDetailsStep -State $ds -NowUtc $now.AddSeconds(701)
Check 'details: Orbit Setup run again later -> the marker says Orbit has them (nothing sent)' ($r -eq 'known' -and $script:Sent.Count -eq 5) "$r"
$ds2 = New-LiveDetailsState
Check 'details: the next start of Orbit Live -> nothing sent (same key and version)' ((Invoke-LiveDetailsStep -State $ds2 -NowUtc $now.AddHours(13)) -eq 'known' -and $script:Sent.Count -eq 5)
$savedVersion = $script:OrbitVersion
$script:OrbitVersion = '9.9.9'
$script:Answer = Answer 200 '{"stored":0,"details":"known"}'
$r = Invoke-LiveDetailsStep -State (New-LiveDetailsState) -NowUtc $now.AddHours(14)
Check 'details: after an agent update (another version) -> sent once more' ($r -eq 'known' -and $script:Sent.Count -eq 6 -and (Read-LiveDetailsMarker).version -eq '9.9.9') "$r"
$script:OrbitVersion = $savedVersion
Remove-Item -LiteralPath $script:DetailsMarker -ErrorAction SilentlyContinue

$ds = New-LiveDetailsState
$script:Answer = Answer 200 '{"stored":0,"details":"waiting"}'
$results = @(0..5 | ForEach-Object { Invoke-LiveDetailsStep -State $ds -NowUtc $now.AddMinutes($_ * 1.1) })
Check 'details: "waiting" -> again a minute later, at most 5 times' ((@($results | Where-Object { $_ -eq 'waiting' })).Count -eq 5 -and $ds.Done -and -not (Test-Path -LiteralPath $script:DetailsMarker)) ($results -join ',')
$ds = New-LiveDetailsState
$script:Answer = Answer 429 '' '90'
Check 'details: 429 -> waits the Retry-After' ((Invoke-LiveDetailsStep -State $ds -NowUtc $now) -eq 'throttled' -and $ds.NextAt -eq $now.AddSeconds(90))
$ds = New-LiveDetailsState
$script:Answer = Answer 403 '{"code":"agent_identity_mismatch"}'
Check 'details: refused (403) -> no more tries until the next trigger' ((Invoke-LiveDetailsStep -State $ds -NowUtc $now) -eq 'refused' -and $ds.NextAt -eq [datetime]::MaxValue)
$ds = New-LiveDetailsState
$script:Answer = @{ Status = 0; Error = 'ConnectFailure'; RetryAfter = $null; Body = $null }
Check 'details: network error -> again in a minute' ((Invoke-LiveDetailsStep -State $ds -NowUtc $now) -eq 'failed' -and $ds.NextAt -eq $now.AddMinutes(1))
Check 'details: gives up 30 minutes after the trigger' ((Invoke-LiveDetailsStep -State $ds -NowUtc $now.AddMinutes(31)) -eq 'gave_up' -and $ds.Done)
$script:Sender = { throw 'boom' }
$ds = New-LiveDetailsState
Check 'details: an exception is a failed push, not a crash' ((Invoke-LiveDetailsStep -State $ds -NowUtc $now) -eq 'failed')
$script:Sender = { param($Url, $Auth, [byte[]]$Body) [void]$script:Sent.Add(@{ Url = $Url; Auth = $Auth; Body = (Json $Body) }); return $script:Answer }
$script:DetailsRunner = { param($Name) return 'not json' }
$ds = New-LiveDetailsState
$n = $script:Sent.Count
Check 'details: no usable inventory -> nothing sent' ((Invoke-LiveDetailsStep -State $ds -NowUtc $now) -eq 'no_inventory' -and $script:Sent.Count -eq $n -and $ds.Done)
Remove-Item -LiteralPath (Join-Path $Pd 'update-id.txt')
$ds = New-LiveDetailsState
Check 'details: no update identity yet -> nothing sent, asks again in a minute' ((Invoke-LiveDetailsStep -State $ds -NowUtc $now) -eq 'no_channel' -and $ds.NextAt -eq $now.AddMinutes(1))
Set-Install
$script:Sender = $null; $script:DetailsRunner = $null; $script:UsbRunner = $null

# ============================================================ 5. the real collectors (read-only on this PC)
$invText = Invoke-LiveCollectorText 'inventory'
$ipsText = Invoke-LiveCollectorText 'ips'
$bytes = New-LiveDetailsBody -DeviceKey 'REAL' -InventoryJson $invText -IpsJson $ipsText -NowUtc $now
Check ("real collectors: inventory.ps1 + ips.ps1 make a details push of this PC ({0} bytes)" -f $(if ($bytes) { $bytes.Length } else { 0 })) ($bytes -and $bytes.Length -le 60KB -and (Json $bytes).details.inventory.device_key) ($invText.Substring(0, [math]::Min(300, $invText.Length)))

# ============================================================ 6. the installer turns on the audit subcategory for lock / unlock
$instPath = Join-Path $agentDir 'installer\Install-Orbit.ps1'
$inst = [IO.File]::ReadAllText($instPath)
$tokens = $null; $errs = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($instPath, [ref]$tokens, [ref]$errs)
$names = @('Get-OrbitLockAuditFile', 'Get-OrbitLockAuditValue', 'Read-OrbitLockAuditState', 'Enable-OrbitLockAudit', 'Restore-OrbitLockAudit', 'Write-TextNoBom')
$fns = @($names | ForEach-Object { $n = $_; $ast.Find({ param($x) $x -is [Management.Automation.Language.FunctionDefinitionAst] -and $x.Name -eq $n }, $true) })
Check 'installer: the lock-audit functions exist and the script parses' (@($fns | Where-Object { $_ }).Count -eq $names.Count -and @($errs).Count -eq 0) (@($errs) -join '; ')
$liveFn = [regex]::Match($inst, '(?s)function Register-OrbitLiveTask \{.*?\n\}').Value
$unFn = [regex]::Match($inst, '(?s)function Invoke-Uninstall \{.*?\n\}').Value
Check 'installer: turned on with the Orbit Live task (also on -Upgrade); -Uninstall restores it' ($liveFn -match 'Enable-OrbitLockAudit' -and $unFn -match 'Restore-OrbitLockAudit')
$script:Logged = New-Object System.Collections.ArrayList
function Write-Log { param([string]$Message, [string]$Level = 'INFO') [void]$script:Logged.Add("$Level $Message") }
foreach ($f in $fns) { . ([scriptblock]::Create($f.Extent.Text)) }
$DataDir = Join-Path $Root 'auditdata'
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
$script:Calls = New-Object System.Collections.ArrayList
$mock = { param($Exe, [string[]]$Arguments) [void]$script:Calls.Add(($Exe + ' ' + ($Arguments -join ' '))); 0 }
$auditFile = Join-Path $DataDir 'lock-audit.json'
Enable-OrbitLockAudit -Native $mock -Read { 0 }
$st1 = [IO.File]::ReadAllText($auditFile) | ConvertFrom-Json
Check 'installer: off before -> only "Other Logon/Logoff Events" (by GUID), only Success, auditpol from System32; Orbit owns it' ($script:Calls.Count -eq 1 -and $script:Calls[0] -like '*\System32\auditpol.exe /set /subcategory:{0CCE921C-69AE-11D9-BED3-505054503030} /success:enable' -and $script:Calls[0] -notmatch 'failure' -and $st1.owned -eq $true -and $st1.before -eq 0) ($script:Calls -join ' | ')
Enable-OrbitLockAudit -Native $mock -Read { throw 'not read again' }
Check 'installer: an update turns it on again while Orbit owns it' ($script:Calls.Count -eq 2 -and $script:Calls[1] -like '*/success:enable')
Restore-OrbitLockAudit -Native $mock
Check 'installer: -Uninstall turns Success off again (Orbit had turned it on) and forgets it' ($script:Calls.Count -eq 3 -and $script:Calls[2] -like '*\System32\auditpol.exe /set /subcategory:{0CCE921C-69AE-11D9-BED3-505054503030} /success:disable' -and -not (Test-Path -LiteralPath $auditFile)) ($script:Calls -join ' | ')
$script:Calls.Clear()
Enable-OrbitLockAudit -Native $mock -Read { 1 }
$st2 = [IO.File]::ReadAllText($auditFile) | ConvertFrom-Json
Check 'installer: already on before Orbit -> left alone, not owned' ($script:Calls.Count -eq 0 -and $st2.owned -eq $false -and $st2.before -eq 1)
Enable-OrbitLockAudit -Native $mock -Read { 0 }
Restore-OrbitLockAudit -Native $mock
Check 'installer: ... never touched on an update or on -Uninstall' ($script:Calls.Count -eq 0 -and (Test-Path -LiteralPath $auditFile))
Remove-Item -LiteralPath $auditFile
Enable-OrbitLockAudit -Native $mock -Read { $null }
Check 'installer: the old setting unreadable -> turned on and owned' ($script:Calls.Count -eq 1 -and ([IO.File]::ReadAllText($auditFile) | ConvertFrom-Json).owned -eq $true)
Remove-Item -LiteralPath $auditFile
Enable-OrbitLockAudit -Native { 5 } -Read { 0 }
Check 'installer: auditpol failing is a warning, never a failed install (and nothing owned)' ($script:Logged[$script:Logged.Count - 1] -like 'WARN *exit 5*' -and -not (Test-Path -LiteralPath $auditFile))
Enable-OrbitLockAudit -Native { throw 'no auditpol' } -Read { 0 }
Check 'installer: ... also when auditpol is missing' ($script:Logged[$script:Logged.Count - 1] -like 'WARN *no auditpol*')
$v = Get-OrbitLockAuditValue
Check ("installer: the current setting can be read here, or is unknown without admin rights ({0})" -f $(if ($null -eq $v) { 'unknown' } else { $v })) ($null -eq $v -or @(0, 1, 2, 3) -contains $v)

Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
if ($fail -gt 0) { Write-Host "`n$fail FAILED" -ForegroundColor Red; exit 1 }
Write-Host "`nAll live leftovers tests passed"
