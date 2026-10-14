# Test-Live.ps1 - plain PowerShell tests for updater\OrbitLive.ps1 (the "Orbit Live" task) and the collector side of it
# (collectors\usb.ps1 -KeepPending). No Pester. Mocks only for the server and the collector, plus:
#   - a local HTTPS server (portable Node) with its own test CA: the real pinned-CA push, and a server of another CA refused;
#   - two real runs of usb.ps1 -KeepPending -NoSetup into a temp folder (read-only on this PC), one while the lock is held;
#   - a few seconds of the real watcher in a temp folder (it starts, logs, a second copy exits at once).
# Nothing on this PC is changed: no task, no service, no event log setting.
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File .\Test-Live.ps1

$ErrorActionPreference = 'Stop'
$agentDir = Split-Path -Parent $PSScriptRoot
$liveScript = Join-Path $agentDir 'updater\OrbitLive.ps1'
$usbScript = Join-Path $agentDir 'collectors\usb.ps1'
$Root = Join-Path $env:TEMP ('orbit-live-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$Pd = Join-Path $Root 'data'; $Pf = Join-Path $Root 'program'
New-Item -ItemType Directory -Path $Pd, $Pf, (Join-Path $Pd 'idle') -Force | Out-Null
$env:ORBIT_DATA_DIR = $Pd

. $usbScript -NoRun
. $liveScript -NoRun -DataDir $Pd -ProgramDir $Pf
$ErrorActionPreference = 'Stop'

$fail = 0
function Check { param([string]$Name, [bool]$Ok, $Info = '')
    if ($Ok) { Write-Host ("ok    {0}" -f $Name) } else { $script:fail++; Write-Host ("FAIL  {0}  {1}" -f $Name, $Info) -ForegroundColor Red }
}
function Utc { param([string]$s) return [datetime]::Parse($s, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal) }
function Ev { param([string]$Key, [string]$Kind = 'usb_connected') return [ordered]@{ kind = $Kind; at = '2026-10-12T09:00:00Z'; title = 't'; detail = [ordered]@{ class = 'storage'; name = 'Pen' }; key = $Key } }
function Json { param($Bytes) return ((New-Object Text.UTF8Encoding($false)).GetString($Bytes) | ConvertFrom-Json) }

$now = Utc '2026-10-12T09:00:30Z'

# ============================================================ 1. usb.ps1: pending + recent (pure)
$s = Split-UsbPending -Pending @((Ev 'a')) -Events @((Ev 'b'), (Ev 'c')) -MaxEvents 2
Check 'collector: a normal run prints up to MaxEvents and keeps only the overflow' ((@($s.out | ForEach-Object { $_.key }) -join ',') -eq 'a,b' -and (@($s.pending | ForEach-Object { $_.key }) -join ',') -eq 'c')
$s = Split-UsbPending -Pending @((Ev 'a')) -Events @((Ev 'b')) -MaxEvents 50 -KeepPending
Check 'collector: -KeepPending keeps every event pending for the next Zabbix run' ((@($s.out | ForEach-Object { $_.key }) -join ',') -eq 'a,b' -and (@($s.pending | ForEach-Object { $_.key }) -join ',') -eq 'a,b')
$s = Split-UsbPending -Pending @() -Events @() -MaxEvents 50
Check 'collector: nothing new -> nothing printed, nothing pending' (@($s.out).Count -eq 0 -and @($s.pending).Count -eq 0)

$old = @([pscustomobject]@{ at = '2026-10-12T08:50:00Z'; ev = [pscustomobject](Ev 'old') }, [pscustomobject]@{ at = '2026-10-12T09:00:00Z'; ev = [pscustomobject](Ev 'z1') })
$m = Merge-UsbRecent -Recent $old -Out @((Ev 'n1')) -NowUtc $now
Check 'collector: a Zabbix run prints only its own events and remembers them (2 minutes)' ((@($m.out | ForEach-Object { $_.key }) -join ',') -eq 'n1' -and (@($m.recent | ForEach-Object { $_.ev.key }) -join ',') -eq 'z1,n1')
$m = Merge-UsbRecent -Recent $old -Out @((Ev 'n1'), (Ev 'z1')) -NowUtc $now -KeepPending
Check 'collector: an Orbit Live run also prints what the Zabbix run printed a moment ago (once per key)' ((@($m.out | ForEach-Object { $_.key }) -join ',') -eq 'n1,z1') (@($m.out | ForEach-Object { $_.key }) -join ',')
$m = Merge-UsbRecent -Recent $old -Out @((Ev 'n1')) -NowUtc $now -KeepPending
Check 'collector: ... older than 2 minutes is not repeated' ((@($m.out | ForEach-Object { $_.key }) -join ',') -eq 'z1,n1')

$sf = Join-Path $Pd 'state\usb-state.json'
Save-UsbState $sf @{ snapshot_at = $now; boot_at = $now; present = @{}; seen_ghost = @{}; bookmarks = @{}; power_bm = 5; setup = $null; pending = @(); recent = @($m.recent) }
$rs = Read-UsbState $sf
Check 'collector: the state file keeps the recent list' ($rs -and (@($rs.recent | ForEach-Object { $_.ev.key }) -join ',') -eq 'z1,n1')
$l1 = Open-UsbStateLock -StateFile $sf -WaitMs 100
$l2 = Open-UsbStateLock -StateFile $sf -WaitMs 300
Check 'collector: one run at a time (the second waits, then gives up)' ($null -ne $l1 -and $null -eq $l2)
$l1.Dispose()
$l3 = Open-UsbStateLock -StateFile $sf -WaitMs 100
Check 'collector: the lock is free again after the run' ($null -ne $l3)
$l3.Dispose()

# ============================================================ 2. Orbit Live: pure parts
$r = Get-LiveReadyKinds -Dirty @{ usb = $true; sessions = $true; idle = $false } -LastSent @{ usb = $now.AddSeconds(-2) } -NowUtc $now -GapSeconds 5
Check 'rate: a kind sent 2 s ago waits 3 s more; another goes now' ((@($r.Ready) -join ',') -eq 'sessions' -and $r.WaitSeconds -eq 3) "$(@($r.Ready) -join ',') $($r.WaitSeconds)"
$r = Get-LiveReadyKinds -Dirty @{ usb = $false; sessions = $false; idle = $false } -LastSent @{} -NowUtc $now -GapSeconds 5
Check 'rate: nothing changed -> nothing to send' (@($r.Ready).Count -eq 0 -and $r.WaitSeconds -eq 0)

$files = @{ 2 = [pscustomobject]@{ user = 'PC\Ravi'; last_input_at = '2026-10-12T09:00:20Z' }; 3 = [pscustomobject]@{ user = 'PC\Amit'; last_input_at = '2026-10-12T08:50:00Z' } }
$a = Get-LiveIdleState -Files $files -NowUtc $now
Check 'idle: in use within 5 minutes, away after' ($a['2'] -eq 'pc\ravi|in_use' -and $a['3'] -eq 'pc\amit|away') ($a | ConvertTo-Json -Compress)
Check 'idle: the first look only remembers' (-not (Test-LiveIdleChanged $null $a))
Check 'idle: the same states again -> no push' (-not (Test-LiveIdleChanged $a (Get-LiveIdleState -Files $files -NowUtc $now.AddSeconds(20))))
Check 'idle: a user going away -> push' (Test-LiveIdleChanged $a (Get-LiveIdleState -Files $files -NowUtc $now.AddMinutes(6)))
Check 'idle: a session gone -> push' (Test-LiveIdleChanged $a (Get-LiveIdleState -Files @{ 2 = $files[2] } -NowUtc $now))

$ev = @(ConvertFrom-LiveUsbOutput '{"v":1,"events":[{"kind":"usb_connected","key":"k1","at":"x"},{"kind":"bsod","key":"k2"},{"kind":"usb_removed"}],"error":null}')
Check 'collector output: only USB events with a key' ($ev.Count -eq 1 -and $ev[0].key -eq 'k1')
Check 'collector output: busy / error / junk -> no events' (@(ConvertFrom-LiveUsbOutput '{"v":1,"events":[],"error":"busy: x"}').Count -eq 0 -and @(ConvertFrom-LiveUsbOutput 'junk').Count -eq 0 -and @(ConvertFrom-LiveUsbOutput '').Count -eq 0)

$b = Json (New-LivePushBody -DeviceKey 'KEY 1' -Kinds @('usb', 'idle', 'usb', 'shell') -UsbEvents @((Ev 'k1')) -NowUtc $now)
Check 'push body: device key, known kinds once each, time, USB events' ($b.device_key -eq 'KEY 1' -and (@($b.kinds) -join ',') -eq 'usb,idle' -and $b.at -eq '2026-10-12T09:00:30Z' -and @($b.usb.events).Count -eq 1 -and $b.usb.events[0].key -eq 'k1') ($b | ConvertTo-Json -Compress -Depth 6)
$b = Json (New-LivePushBody -DeviceKey 'K' -Kinds @('sessions') -NowUtc $now)
Check 'push body: one kind is still a list; no usb part without events' ((@($b.kinds) -join ',') -eq 'sessions' -and $b.kinds -is [array] -and -not $b.PSObject.Properties['usb'])
$many = @(1..40 | ForEach-Object { Ev "k$_" })
$b = Json (New-LivePushBody -DeviceKey 'K' -Kinds @('usb') -UsbEvents $many -NowUtc $now)
Check 'push body: at most 25 events, the newest' (@($b.usb.events).Count -eq 25 -and $b.usb.events[24].key -eq 'k40' -and $b.usb.events[0].key -eq 'k16')
$big = @(1..25 | ForEach-Object { $e = Ev "k$_"; $e.detail.name = ('x' * 4000); $e })
$bytes = New-LivePushBody -DeviceKey 'K' -Kinds @('usb') -UsbEvents $big -NowUtc $now
Check ("push body: never larger than the server takes ({0} bytes)" -f $bytes.Length) ($bytes.Length -le 60KB -and @((Json $bytes).usb.events).Count -ge 1)

# ============================================================ 3. the channel (installed.json, pinned CA, identity)
$sha = [Security.Cryptography.HashAlgorithmName]::SHA256
$curve = [Security.Cryptography.ECCurve]::CreateFromFriendlyName('nistP256')
$dto = [DateTimeOffset]::Now
function New-TestCa([string]$Name) {
    $k = [Security.Cryptography.ECDsa]::Create($curve)
    $rq = New-Object Security.Cryptography.X509Certificates.CertificateRequest("CN=$Name", $k, $sha)
    $rq.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509BasicConstraintsExtension($true, $false, 0, $true)))
    $rq.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509KeyUsageExtension(([Security.Cryptography.X509Certificates.X509KeyUsageFlags]'KeyCertSign, CrlSign'), $true)))
    return $rq.CreateSelfSigned($dto.AddDays(-1), $dto.AddYears(1))
}
$ca = New-TestCa 'Orbit Live Test Root'
$otherCa = New-TestCa 'Other Test Root'
$identity = -join ((1..32) | ForEach-Object { '{0:x2}' -f (Get-Random -Maximum 256) })
function Set-Install([object]$Cert, [string]$Id, [string]$Base = 'https://localhost:1', [string]$Pin = $null, [switch]$MetaKey) {
    [IO.File]::WriteAllBytes((Join-Path $Pf 'orbit-root-ca.crt'), $Cert.Export('Cert'))
    $inst = [ordered]@{ version = '0.3.1'; role = 'pc'; dashboard = $Base; ca_thumbprint = $(if ($Pin) { $Pin } else { $Cert.Thumbprint }) }
    if ($MetaKey) { $inst.host_metadata = 'orbit;pc;key=META KEY' } else { $inst.device_key = 'TEST KEY/1' }
    [IO.File]::WriteAllText((Join-Path $Pd 'installed.json'), (ConvertTo-Json -InputObject $inst -Compress))
    if ($Id) { [IO.File]::WriteAllText((Join-Path $Pd 'update-id.txt'), $Id) } else { Remove-Item -LiteralPath (Join-Path $Pd 'update-id.txt') -ErrorAction SilentlyContinue }
}
$c = Get-LiveChannel
Check 'channel: no installed.json -> no push' (-not $c.Ok -and $c.Error -match 'installed.json')
Set-Install $ca $identity
$c = Get-LiveChannel
Check 'channel: dashboard + pinned CA + update identity' ($c.Ok -and $c.Url -eq 'https://localhost:1/api/agent/push' -and $c.Key -eq 'TEST KEY/1' -and $c.Auth -eq "Orbit-Agent $identity" -and $c.Ca.Thumbprint -eq $ca.Thumbprint) $c.Error
Set-Install $ca $identity -MetaKey
Check 'channel: the key from HostMetadata (older installs)' ((Get-LiveChannel).Key -eq 'META KEY')
Set-Install $ca $identity -Pin $otherCa.Thumbprint
Check 'channel: a CA file that does not match installed.json -> no push' (-not (Get-LiveChannel).Ok)
Set-Install $ca $null
Check 'channel: no update identity yet -> no push' ((Get-LiveChannel).Error -match 'update identity')
Set-Install $ca 'not-hex'
Check 'channel: a damaged identity -> no push' ((Get-LiveChannel).Error -match 'damaged')
Set-Install $ca $identity -Base 'http://localhost:1'
Check 'channel: only https dashboard addresses' (-not (Get-LiveChannel).Ok)

# ============================================================ 4. push results (mock server)
Set-Install $ca $identity
$script:Sent = New-Object System.Collections.ArrayList
$script:Answer = @{ Status = 200; Error = $null; RetryAfter = $null }
$script:Sender = { param($Url, $Auth, [byte[]]$Body) [void]$script:Sent.Add(@{ Url = $Url; Auth = $Auth; Body = (Json $Body) }); return $script:Answer }
$script:PushBlockedUntil = [datetime]::MinValue
Check 'push: 200 -> sent' ((Invoke-LivePush -Kinds @('sessions') -NowUtc $now) -eq 'sent' -and $script:Sent[0].Auth -eq "Orbit-Agent $identity")
$script:Answer = @{ Status = 429; Error = $null; RetryAfter = '120' }
Check 'push: 429 -> waits the Retry-After' ((Invoke-LivePush -Kinds @('idle') -NowUtc $now) -eq 'throttled' -and $script:PushBlockedUntil -eq $now.AddSeconds(120))
$n = $script:Sent.Count
Check 'push: while waiting nothing is sent' ((Invoke-LivePush -Kinds @('idle') -NowUtc $now.AddSeconds(60)) -eq 'blocked' -and $script:Sent.Count -eq $n)
$script:PushBlockedUntil = [datetime]::MinValue
$script:Answer = @{ Status = 403; Error = $null; RetryAfter = $null }
Check 'push: refused (403) -> 10 minutes' ((Invoke-LivePush -Kinds @('idle') -NowUtc $now) -eq 'refused' -and $script:PushBlockedUntil -eq $now.AddMinutes(10))
$script:PushBlockedUntil = [datetime]::MinValue
$script:Answer = @{ Status = 0; Error = 'ConnectFailure: unable to connect'; RetryAfter = $null }
Check 'push: network error -> 30 s, never a retry loop' ((Invoke-LivePush -Kinds @('idle') -NowUtc $now) -eq 'failed' -and $script:PushBlockedUntil -eq $now.AddSeconds(30))
$script:Sender = { throw 'boom' }
$script:PushBlockedUntil = [datetime]::MinValue
Check 'push: an exception is a failed push, not a crash' ((Invoke-LivePush -Kinds @('idle') -NowUtc $now) -eq 'failed')

# ============================================================ 4b. T1b "check now": the push answer starts the update task
$enc = New-Object Text.UTF8Encoding($false)
$script:UpdateStarts = 0
$script:UpdateStarter = { $script:UpdateStarts++ }
$script:LastUpdateStart = [datetime]::MinValue
$script:Sender = { param($Url, $Auth, [byte[]]$Body) return $script:Answer }
$script:PushBlockedUntil = [datetime]::MinValue
$script:Answer = @{ Status = 200; Error = $null; RetryAfter = $null; Body = $enc.GetBytes('{"stored":0,"update_waiting":false}') }
Check 'check now: no update waiting -> the update task is not started' ((Invoke-LivePush -Kinds @('idle') -NowUtc $now) -eq 'sent' -and $script:UpdateStarts -eq 0)
$script:Answer.Body = $enc.GetBytes('{"stored":0,"update_waiting":true}')
Check 'check now: update_waiting -> the update task starts at once' ((Invoke-LivePush -Kinds @('idle') -NowUtc $now) -eq 'sent' -and $script:UpdateStarts -eq 1)
[void](Invoke-LivePush -Kinds @('idle') -NowUtc $now.AddMinutes(5))
$five = $script:UpdateStarts
[void](Invoke-LivePush -Kinds @('idle') -NowUtc $now.AddMinutes(11))
Check 'check now: at most once every 10 minutes' ($five -eq 1 -and $script:UpdateStarts -eq 2) "$five $($script:UpdateStarts)"
Check 'check now: an answer that is not JSON, or an older server without the field, starts nothing' (-not (Test-LiveUpdateWaiting $enc.GetBytes('junk')) -and -not (Test-LiveUpdateWaiting $enc.GetBytes('{"stored":1}')) -and -not (Test-LiveUpdateWaiting $null))
$script:UpdateStarter = { throw 'no such task' }
$script:LastUpdateStart = [datetime]::MinValue
Check 'check now: a task that cannot start is a log line, not a crash' ((Start-LiveUpdateCheck -NowUtc $now) -eq 'failed')
$script:UpdateStarter = $null
Check 'the session guard is loaded next to Orbit Live (SessionGuard.ps1)' ([bool](Get-Command Invoke-OrbitSessionGuard -ErrorAction SilentlyContinue))

# ============================================================ 4c. T12: watchdog reports over the push channel
Check 'the service watchdog is loaded next to Orbit Live (ServiceGuard.ps1)' ([bool](Get-Command Invoke-OrbitServiceGuard -ErrorAction SilentlyContinue))
$script:WatchdogCalls = New-Object System.Collections.ArrayList
$script:WatchdogSender = { param($Url, $Auth, [byte[]]$Body) [void]$script:WatchdogCalls.Add(@{ Url = $Url; Auth = $Auth; Body = (Json $Body) }); 204 }
$code = Send-LiveWatchdog -Body ((New-Object Text.UTF8Encoding($false)).GetBytes('{"device_key":"K","events":[]}'))
Check 'watchdog report: POST <dashboard>/api/agent/watchdog with the update identity' ($code -eq 204 -and $script:WatchdogCalls[0].Url -eq 'https://localhost:1/api/agent/watchdog' -and $script:WatchdogCalls[0].Auth -eq "Orbit-Agent $identity")
$script:NextGuard = [datetime]::MinValue
function Invoke-OrbitSessionGuard { param($ProgramDir, $DataDir, $NowUtc) return @{ Lines = @('session guard: test line'); Started = @([pscustomobject]@{ User = 'PC\Lata'; Kind = 'tray'; Count = 3; SessionId = 2 }) } }
[void](Invoke-LiveSessionGuard -NowUtc $now)
$q = @((Read-OrbitWatchdogState -DataDir $Pd).Queue)
Check 'session guard: a PC Helper start is queued for Orbit (user, how often today)' ($q.Count -eq 1 -and $q[0].kind -eq 'app_restarted' -and $q[0].what -eq 'tray' -and $q[0].user -eq 'PC\Lata' -and $q[0].count -eq 3)
$s = Send-OrbitWatchdogQueue -DataDir $Pd -DeviceKey 'TEST KEY/1' -Send { param([byte[]]$Body) Send-LiveWatchdog -Body $Body }
$lastBody = $script:WatchdogCalls[$script:WatchdogCalls.Count - 1].Body
Check 'watchdog report: the queue goes out and is emptied' ($s -eq 'sent' -and $lastBody.device_key -eq 'TEST KEY/1' -and @($lastBody.events).Count -eq 1 -and @((Read-OrbitWatchdogState -DataDir $Pd).Queue).Count -eq 0)
$script:WatchdogSender = $null

# ============================================================ 5. one step of the loop (mock collector + server)
$script:Sent.Clear()
$script:Answer = @{ Status = 200; Error = $null; RetryAfter = $null }
$script:Sender = { param($Url, $Auth, [byte[]]$Body) [void]$script:Sent.Add(@{ Url = $Url; Auth = $Auth; Body = (Json $Body) }); return $script:Answer }
$script:PushBlockedUntil = [datetime]::MinValue
$script:UsbRuns = 0
$script:UsbOut = '{"v":1,"events":[{"kind":"usb_connected","at":"2026-10-12T09:00:29Z","title":"t","detail":{"class":"storage"},"key":"usb:connected:0781:aa:1"}],"error":null}'
$script:UsbRunner = { $script:UsbRuns++; return $script:UsbOut }
$idleFiles = @{ 2 = [pscustomobject]@{ user = 'PC\Ravi'; last_input_at = '2026-10-12T09:00:20Z' } }
$readIdle = { return $idleFiles }
$st = New-LiveState
$none = @{ usb = $false; sessions = $false; idle = $false }
$r = Invoke-LiveStep -State $st -Hits $none -NowUtc $now -ReadIdle $readIdle
Check 'step: the first idle look only remembers (no push)' ($null -eq $r -and $script:Sent.Count -eq 0 -and $null -ne $st.IdlePrev)
$r = Invoke-LiveStep -State $st -Hits @{ usb = $true; sessions = $false; idle = $false } -NowUtc $now.AddSeconds(1) -ReadIdle $readIdle
$p = if ($script:Sent.Count) { $script:Sent[$script:Sent.Count - 1].Body } else { $null }
Check 'step: a plug -> the collector runs at once and its events go in the push' ($r -eq 'sent' -and $script:UsbRuns -eq 1 -and $p -and (@($p.kinds) -join ',') -eq 'usb' -and $p.usb.events[0].key -eq 'usb:connected:0781:aa:1') ($p | ConvertTo-Json -Compress -Depth 6)
$r = Invoke-LiveStep -State $st -Hits @{ usb = $true; sessions = $false; idle = $false } -NowUtc $now.AddSeconds(3) -ReadIdle $readIdle
Check 'step: another plug 2 s later waits (at most one push per kind every 5 s)' ($null -eq $r -and $script:UsbRuns -eq 1 -and $st.Dirty.usb -and $st.WaitSeconds -eq 3) "$r $($st.WaitSeconds)"
$r = Invoke-LiveStep -State $st -Hits @{ usb = $false; sessions = $true; idle = $false } -NowUtc $now.AddSeconds(7) -ReadIdle $readIdle
$p = $script:Sent[$script:Sent.Count - 1].Body
Check 'step: ... then goes together with the next change' ($r -eq 'sent' -and $script:UsbRuns -eq 2 -and (@($p.kinds) -join ',') -eq 'usb,sessions') (@($p.kinds) -join ',')
$script:UsbOut = '{"v":1,"events":[],"error":null}'
$n = $script:Sent.Count
$r = Invoke-LiveStep -State $st -Hits @{ usb = $true; sessions = $false; idle = $false } -NowUtc $now.AddSeconds(20) -ReadIdle $readIdle
Check 'step: a device change with no new USB event (e.g. Bluetooth) sends nothing' ($null -eq $r -and $script:UsbRuns -eq 3 -and $script:Sent.Count -eq $n)
$idleFiles = @{}
$r = Invoke-LiveStep -State $st -Hits @{ usb = $false; sessions = $false; idle = $true } -NowUtc $now.AddSeconds(40) -ReadIdle $readIdle
Check 'step: a session that went away -> an idle push' ($r -eq 'sent' -and (@($script:Sent[$script:Sent.Count - 1].Body.kinds) -join ',') -eq 'idle')
$n = $script:Sent.Count
$r = Invoke-LiveStep -State $st -Hits @{ usb = $false; sessions = $false; idle = $true } -NowUtc $now.AddSeconds(45) -ReadIdle $readIdle
Check 'step: idle files are read at most every 15 s (a file written every 30 s is no push)' ($null -eq $r -and $script:Sent.Count -eq $n -and $st.IdleDirty)
$script:UsbRunner = $null; $script:Sender = $null

# ============================================================ 6. the real pinned HTTPS push (local Node server)
$nodeExe = $null
$nc = Get-Command node.exe -ErrorAction SilentlyContinue
if ($nc) { $nodeExe = $nc.Source } elseif (Test-Path -LiteralPath 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64\node.exe') { $nodeExe = 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64\node.exe' }
if (-not $nodeExe) { Write-Host 'skip  HTTPS push (Node not found)' }
else {
    $lk = [Security.Cryptography.ECDsa]::Create($curve)
    $lr = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=localhost', $lk, $sha)
    $san = New-Object Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder; $san.AddDnsName('localhost'); $lr.CertificateExtensions.Add($san.Build())
    $eku = New-Object Security.Cryptography.OidCollection; [void]$eku.Add((New-Object Security.Cryptography.Oid('1.3.6.1.5.5.7.3.1')))
    $lr.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension($eku, $false)))
    $leaf = [Security.Cryptography.X509Certificates.ECDsaCertificateExtensions]::CopyWithPrivateKey($lr.Create($ca, $dto.AddDays(-1), $dto.AddDays(30), [byte[]](1, 2, 3, 4, 5, 6)), $lk)
    $pfx = Join-Path $Root 'server.pfx'
    [IO.File]::WriteAllBytes($pfx, $leaf.Export([Security.Cryptography.X509Certificates.X509ContentType]::Pfx, 'orbit-test'))
    $got = Join-Path $Root 'got.json'
    $js = @'
'use strict';
const https = require('https'); const fs = require('fs');
const [pfx, identity, gotFile] = process.argv.slice(2);
const send = (res, code, body) => { const b = JSON.stringify(body); res.writeHead(code, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(b) }); res.end(b); };
const srv = https.createServer({ pfx: fs.readFileSync(pfx), passphrase: 'orbit-test', minVersion: 'TLSv1.2' }, (req, res) => {
  let body = '';
  req.on('data', (c) => { body += c; });
  req.on('end', () => {
    if (req.method !== 'POST' || req.url !== '/api/agent/push') return send(res, 404, { code: 'not_found' });
    if ((req.headers.authorization || '') !== 'Orbit-Agent ' + identity) return send(res, 403, { code: 'agent_identity_mismatch' });
    if (!(req.headers['content-type'] || '').startsWith('application/json')) return send(res, 415, { code: 'unsupported_media_type' });
    fs.writeFileSync(gotFile, body);
    return send(res, 200, { stored: 0 });
  });
});
srv.listen(0, '127.0.0.1', () => console.log('PORT ' + srv.address().port));
setTimeout(() => process.exit(0), 120000);
'@
    $jsFile = Join-Path $Root 'live-test-server.js'
    [IO.File]::WriteAllText($jsFile, $js)
    $npsi = New-Object Diagnostics.ProcessStartInfo $nodeExe, ('"{0}" "{1}" {2} "{3}"' -f $jsFile, $pfx, $identity, $got)
    $npsi.UseShellExecute = $false; $npsi.RedirectStandardOutput = $true; $npsi.RedirectStandardError = $true; $npsi.CreateNoWindow = $true
    $node = [Diagnostics.Process]::Start($npsi)
    try {
        $portLine = $node.StandardOutput.ReadLine()
        if ($portLine -notmatch '^PORT (\d+)$') { Check 'local HTTPS test server (Node)' $false "$portLine $($node.StandardError.ReadToEnd())" }
        else {
            $port = $Matches[1]
            Set-Install $ca $identity -Base "https://localhost:$port"
            $script:PushBlockedUntil = [datetime]::MinValue
            $r = Invoke-LivePush -Kinds @('usb', 'sessions') -UsbEvents @((Ev 'k-https')) -NowUtc ([datetime]::UtcNow)
            $body = if (Test-Path -LiteralPath $got) { [IO.File]::ReadAllText($got) | ConvertFrom-Json } else { $null }
            Check 'HTTPS: pinned CA + update identity -> the server gets the push' ($r -eq 'sent' -and $body -and $body.device_key -eq 'TEST KEY/1' -and (@($body.kinds) -join ',') -eq 'usb,sessions' -and $body.usb.events[0].key -eq 'k-https') "$r"
            Remove-Item -LiteralPath $got -ErrorAction SilentlyContinue
            Set-Install $ca ('ab' * 32) -Base "https://localhost:$port"
            $script:PushBlockedUntil = [datetime]::MinValue
            Check 'HTTPS: an identity the server refuses -> refused, waits 10 minutes' ((Invoke-LivePush -Kinds @('idle')) -eq 'refused' -and -not (Test-Path -LiteralPath $got))
            Set-Install $otherCa $identity -Base "https://localhost:$port"
            $script:PushBlockedUntil = [datetime]::MinValue
            $sw = [Diagnostics.Stopwatch]::StartNew()
            $r = Invoke-LivePush -Kinds @('idle')
            Check 'HTTPS: a server certificate from another CA is refused (nothing sent)' ($r -eq 'failed' -and -not (Test-Path -LiteralPath $got)) "$r"
            Set-Install $ca $identity -Base 'https://localhost:9'
            $script:PushBlockedUntil = [datetime]::MinValue
            $sw.Restart()
            $r = Invoke-LivePush -Kinds @('idle')
            Check ("HTTPS: nobody listening -> failed within the 3 s timeout ({0} ms)" -f $sw.ElapsedMilliseconds) ($r -eq 'failed' -and $sw.ElapsedMilliseconds -lt 6000)
        }
    } finally { try { $node.Kill() } catch { } }
}

# ============================================================ 7. the real collector with -KeepPending (read-only on this PC)
$ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$usbData = Join-Path $Root 'usbdata'
New-Item -ItemType Directory -Path $usbData -Force | Out-Null
function Invoke-Usb {
    $old = $env:ORBIT_DATA_DIR; $env:ORBIT_DATA_DIR = $usbData
    try { return (& $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $usbScript -KeepPending -NoSetup) -join '' } finally { $env:ORBIT_DATA_DIR = $old }
}
$o1 = Invoke-Usb
$j1 = $null; try { $j1 = $o1 | ConvertFrom-Json } catch { }
Check 'real collector -KeepPending: valid JSON, no error, state written' ($j1 -and $j1.v -eq 1 -and -not $j1.error -and (Test-Path -LiteralPath (Join-Path $usbData 'state\usb-state.json'))) $o1
$held = Open-UsbStateLock -StateFile (Join-Path $usbData 'state\usb-state.json') -WaitMs 100
try { $o2 = Invoke-Usb } finally { if ($held) { $held.Dispose() } }
$j2 = $null; try { $j2 = $o2 | ConvertFrom-Json } catch { }
Check 'real collector -KeepPending: while another run holds the state it gives up ("busy", no events)' ($j2 -and @($j2.events).Count -eq 0 -and [string]$j2.error -match '^busy') $o2

# ============================================================ 8. the real watcher for a few seconds (temp folder)
$liveData = Join-Path $Root 'livedata'
New-Item -ItemType Directory -Path (Join-Path $liveData 'idle') -Force | Out-Null
$args1 = ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -DataDir "{1}" -ProgramDir "{2}" -TickSeconds 1' -f $liveScript, $liveData, $Pf)
$p1 = Start-Process -FilePath $ps -ArgumentList $args1 -PassThru -WindowStyle Hidden
Start-Sleep -Seconds 6
$p2 = Start-Process -FilePath $ps -ArgumentList $args1 -PassThru -WindowStyle Hidden
$second = $p2.WaitForExit(15000)
$logText = ''; $lf = Join-Path $liveData 'live.log'
if (Test-Path -LiteralPath $lf) { $logText = [IO.File]::ReadAllText($lf) }
Check 'watcher: starts, logs, keeps running' (-not $p1.HasExited -and $logText -match 'Orbit Live .* started') $logText
Check 'watcher: a second copy exits at once (one copy at a time)' ($second -and $p2.ExitCode -eq 0)
$cpu = $p1.TotalProcessorTime.TotalSeconds
Start-Sleep -Seconds 5
$p1.Refresh()
$idleCpu = $p1.TotalProcessorTime.TotalSeconds - $cpu
Check ("watcher: nearly no CPU while nothing happens ({0:N2} s in 5 s)" -f $idleCpu) ($idleCpu -lt 0.5)
try { $p1.Kill() } catch { }
[void]$p1.WaitForExit(5000)

# ============================================================ 9. the installer registers and removes the task (text checks)
$inst = [IO.File]::ReadAllText((Join-Path $agentDir 'installer\Install-Orbit.ps1'))
$fn = [regex]::Match($inst, '(?s)function Register-OrbitLiveTask \{.*?\n\}').Value
Check 'installer: task "Orbit Live" runs the installed OrbitLive.ps1 with the full powershell.exe path, as SYSTEM' ($inst -match "LiveTaskName\s+= 'Orbit Live'" -and $fn -match "updater\\OrbitLive\.ps1" -and $fn -match '-Execute \$PowerShellExe' -and $fn -match "UserId 'S-1-5-18'")
Check 'installer: one copy, no time limit, below-normal priority, restarted every 5 minutes and at start-up' ($fn -match 'MultipleInstances IgnoreNew' -and $fn -match 'ExecutionTimeLimit \(\[TimeSpan\]::Zero\)' -and $fn -match 'Priority 7' -and $fn -match 'RepetitionInterval \(New-TimeSpan -Minutes 5\)' -and $fn -match 'AtStartup')
Check 'installer: registered with the other tasks (also on -Upgrade, before the update task''s early return)' ($inst -match '(?s)Register-OrbitPolicyTask\s*\r?\n\s*Register-OrbitLiveTask\s*\r?\n')
Check 'installer: -Uninstall stops and removes it' ($inst -match 'Stop-ScheduledTask -TaskPath \$TaskPath -TaskName \$LiveTaskName' -and $inst -match 'PolicySignInTaskName, \$LiveTaskName(, \$DoorTaskName)?\)\) \{' -and $inst -match "\*OrbitLive\.ps1\*")

Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
if ($fail -gt 0) { Write-Host "`n$fail FAILED" -ForegroundColor Red; exit 1 }
Write-Host "`nAll live tests passed"
