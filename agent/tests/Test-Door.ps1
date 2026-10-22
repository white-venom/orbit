#Requires -Version 5.1
<#
.SYNOPSIS
    Offline test of the PC's outside-door client (agent/updater/OrbitDoor.ps1) against a stand-in door
    (agent/tests/door_test_server.py). No admin: keys and certificates go into the current user's store (-UserStore)
    and are removed at the end; the hosts file is a temp copy.

.DESCRIPTION
    1. The script parses and its C# compiles.
    2. Keys: a new RSA key that can't be exported, its certificate request, a certificate installed with the key,
       found again, a certificate for another key refused, everything removed.
    3. The hosts line: the installer's Orbit line is replaced, other lines stay, nothing changes when nothing differs.
    4. installed.json: the public address (public_ip, or a server_ip that is not an office address), the pinned CA.
    5. Against the stand-in door: the certificate request (identity sent, certificate installed), the relay
       (127.0.0.1 -> TLS with the PC's certificate -> WebSocket; data both ways; the door's ping answered; masked
       frames), a refused tunnel (its code noted), the door closing a tunnel with 4403, a certificate the door's TLS
       refuses (counted), and one door step: "revoked" -> the certificate is dropped and asked for again; the Orbit
       names point at 127.0.0.1 once there is a certificate.
    Python: -Python, else the repo's backend\.venv (needs the "cryptography" package).
#>
[CmdletBinding()]
param([string]$Python)

$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$AgentDir = Split-Path -Parent $Here
$Repo = Split-Path -Parent $AgentDir
if (-not $Python) { $Python = Join-Path $Repo 'backend\.venv\Scripts\python.exe' }
$script:Results = New-Object System.Collections.Generic.List[object]
function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Name = $Name; Ok = $Ok; Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}
function Get-FreePort {
    $l = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    $l.Start(); $p = $l.LocalEndpoint.Port; $l.Stop(); return $p
}

$Root = Join-Path $env:TEMP ('orbit-door-client-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$DataDir = Join-Path $Root 'data'
$ProgDir = Join-Path $Root 'program'
$Hosts = Join-Path $Root 'hosts'
foreach ($d in $Root, $DataDir, $ProgDir) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
$procs = @()
$madeThumbs = New-Object System.Collections.Generic.List[string]
$madeKeys = New-Object System.Collections.Generic.List[string]
try {
    # ---- 1. parse + compile
    $tokens = $null; $errs = $null
    [void][Management.Automation.Language.Parser]::ParseFile((Join-Path $AgentDir 'updater\OrbitDoor.ps1'), [ref]$tokens, [ref]$errs)
    Add-Result 'OrbitDoor.ps1 parses' (@($errs).Count -eq 0) (@($errs | ForEach-Object { $_.Message }) -join '; ')
    . (Join-Path $AgentDir 'updater\OrbitDoor.ps1') -NoRun -UserStore -DataDir $DataDir -ProgramDir $ProgDir -HostsFile $Hosts
    Import-DoorType
    Add-Result 'its C# compiles' ([bool]('OrbitDoorClient.Relay' -as [type]))
    $K = [OrbitDoorClient.Keys]

    # ---- 1b. the installer: the "Orbit Door" task, its uninstall, public_ip in installed.json
    $inst = [IO.File]::ReadAllText((Join-Path $AgentDir 'installer\Install-Orbit.ps1'))
    $fn = [regex]::Match($inst, '(?s)function Register-OrbitDoorTask \{.*?\n\}').Value
    Add-Result 'installer: task "Orbit Door" runs the installed OrbitDoor.ps1 with the full powershell.exe path, as SYSTEM, every 5 minutes' ($inst -match "DoorTaskName\s+= 'Orbit Door'" -and $fn -match 'updater\\OrbitDoor\.ps1' -and $fn -match '-Execute \$PowerShellExe' -and $fn -match "UserId 'S-1-5-18'" -and $fn -match 'Minutes 5' -and $fn -match 'IgnoreNew')
    Add-Result 'installer: registered with the other tasks (also on -Upgrade)' ($inst -match '(?s)Register-OrbitLiveTask\s*\r?\n\s*Register-OrbitDoorTask\s*\r?\n')
    Add-Result 'installer: -Uninstall stops and removes it, ends its process and removes the door certificates' ($inst -match 'Stop-ScheduledTask -TaskPath \$TaskPath -TaskName \$DoorTaskName' -and $inst -match '\$LiveTaskName, \$DoorTaskName\)\) \{' -and $inst -match "\*OrbitDoor\.ps1\*" -and $inst -match '(?s)ForEach-Object \{ try \{ Stop-Process.*?\n\s*Invoke-OrbitDoorUninstall')
    Add-Result 'installer: installed.json keeps the public address (public_ip)' ($inst -match 'public_ip = \[string\]\(@\(Get-OrbitPublicServer\) \| Select-Object -First 1\)')

    # ---- 2. keys
    $key = $K::NewKey($false); $madeKeys.Add($key)
    Add-Result 'a new key exists' ($K::KeyExists($key, $false)) $key
    $cng = [Security.Cryptography.CngKey]::Open($key, (New-Object Security.Cryptography.CngProvider('Microsoft Software Key Storage Provider')))
    Add-Result 'the key can''t be exported' ($cng.ExportPolicy -eq [Security.Cryptography.CngExportPolicies]::None) ([string]$cng.ExportPolicy)
    $cng.Dispose()
    $csr = $K::Csr($key, $false, 'Orbit door TESTPC')
    $req = $null
    try { $req = [Convert]::FromBase64String(($csr -replace '-----[A-Z ]+-----', '' -replace '\s', '')) } catch { }
    Add-Result 'the certificate request is PEM' ($csr.StartsWith('-----BEGIN CERTIFICATE REQUEST-----') -and $req.Length -gt 200)

    # ---- 3. hosts
    [IO.File]::WriteAllText($Hosts, "# comment`r`n10.1.1.1`tprinter`r`n203.0.113.20`torbit mesh.orbit zabbix.orbit n8n.orbit`t# orbit-agent (added by the Orbit installer)`r`n192.168.1.5 orbit`r`n")
    $changed = Set-DoorHostsIp -Ip '127.0.0.1' -Why 'test'
    $text = [IO.File]::ReadAllText($Hosts)
    Add-Result 'hosts: the Orbit line points at 127.0.0.1, other lines stay' ($changed -and $text -match "(?m)^127\.0\.0\.1`torbit mesh\.orbit zabbix\.orbit n8n\.orbit`t# orbit-agent \(test\)" -and $text -match 'printer' -and $text -notmatch '203\.0\.113\.20' -and $text -notmatch '192\.168\.1\.5') $text
    Add-Result 'hosts: the address is read back' ((Get-DoorHostsIp) -eq '127.0.0.1')
    Add-Result 'hosts: nothing written when nothing changes' (-not (Set-DoorHostsIp -Ip '127.0.0.1' -Why 'test'))

    # ---- 5. the stand-in door (it makes the root CA the client pins)
    if (-not (Test-Path -LiteralPath $Python)) { throw "Python not found ($Python); give -Python" }
    $work = Join-Path $Root 'door'
    New-Item -ItemType Directory -Path $work | Out-Null
    $psi = New-Object Diagnostics.ProcessStartInfo($Python, ('-I "{0}" "{1}" 127.0.0.2' -f (Join-Path $Here 'door_test_server.py'), $work.Replace('\', '/')))
    $psi.UseShellExecute = $false; $psi.RedirectStandardOutput = $true; $psi.CreateNoWindow = $true
    $srv = [Diagnostics.Process]::Start($psi); $procs += $srv
    $ready = $srv.StandardOutput.ReadLine()
    if ($ready -notmatch '^ready (\d+)$') { throw "the stand-in door did not start ($ready)" }
    $doorPort = [int]$Matches[1]
    Copy-Item -LiteralPath (Join-Path $work 'root-ca.crt') -Destination (Join-Path $ProgDir 'orbit-root-ca.crt')
    $rootCa = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (Join-Path $ProgDir 'orbit-root-ca.crt')

    # ---- 4. installed.json
    $identity = 'ab' * 32
    [IO.File]::WriteAllText((Join-Path $DataDir 'update-id.txt'), $identity)
    $inst = [ordered]@{ version = '0.3.2'; server_ip = '127.0.0.2'; public_ip = ''; dashboard = "https://orbit:$doorPort"; server_active = 'orbit:10051'
        device_key = 'KEY-DOOR-TEST'; ca_thumbprint = $rootCa.Thumbprint }
    [IO.File]::WriteAllText((Join-Path $DataDir 'installed.json'), (ConvertTo-Json $inst))
    $cfg = Get-DoorConfig
    Add-Result 'installed.json: a server_ip that is not an office address is the public address' ($cfg.Ok -and $cfg.PublicIp -eq '127.0.0.2' -and $cfg.HttpsPort -eq $doorPort -and $cfg.ZabbixPort -eq 10051 -and $cfg.Identity -eq $identity) "$($cfg.PublicIp) $($cfg.HttpsPort) $($cfg.Error)"
    $inst.server_ip = '192.168.5.67'; $inst.public_ip = ''
    [IO.File]::WriteAllText((Join-Path $DataDir 'installed.json'), (ConvertTo-Json $inst))
    Add-Result 'installed.json: installed in the office without a public address: nothing to do' (-not (Get-DoorConfig).PublicIp)
    $inst.server_ip = '192.168.30.200'; $inst.public_ip = ''
    [IO.File]::WriteAllText((Join-Path $DataDir 'installed.json'), (ConvertTo-Json $inst))
    $c137 = Get-DoorConfig
    Add-Result 'installed.json: a private server_ip found by Setup on a cabled network is an office address, not the public one (request 137)' ($c137.Ok -and -not $c137.PublicIp -and @(Get-DoorKnownServers) -contains '192.168.30.200') "$($c137.PublicIp)"
    $inst.server_ip = '192.168.5.67'
    $inst.public_ip = '127.0.0.2'
    [IO.File]::WriteAllText((Join-Path $DataDir 'installed.json'), (ConvertTo-Json $inst))
    Add-Result 'installed.json: public_ip is used' ((Get-DoorConfig).PublicIp -eq '127.0.0.2')
    $inst.ca_thumbprint = 'AA' * 20
    [IO.File]::WriteAllText((Join-Path $DataDir 'installed.json'), (ConvertTo-Json $inst))
    Add-Result 'installed.json: a CA file that is not the pinned one is refused' (-not (Get-DoorConfig).Ok)
    $inst.ca_thumbprint = $rootCa.Thumbprint
    [IO.File]::WriteAllText((Join-Path $DataDir 'installed.json'), (ConvertTo-Json $inst))
    $cfg = Get-DoorConfig
    [OrbitDoorClient.Door]::PinnedCa = $cfg.Ca

    Add-Result 'office check: the door answers as Orbit (pinned TLS, /api/health)' ([OrbitDoorClient.Door]::IsOrbit('127.0.0.2', $doorPort, 5000))
    [OrbitDoorClient.Door]::PinnedCa = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (Join-Path $work 'door-ca.crt')
    Add-Result 'office check: another CA is not Orbit' (-not [OrbitDoorClient.Door]::IsOrbit('127.0.0.2', $doorPort, 5000))
    [OrbitDoorClient.Door]::PinnedCa = $cfg.Ca

    # The certificate request.
    $state = @{}
    [IO.File]::WriteAllText((Join-Path $work 'mode.txt'), 'waiting')
    $st = Request-DoorCertificate -Config $cfg -State $state
    Add-Result 'certificate: "not allowed yet" leaves the PC waiting (its key kept for the next try)' ($st -eq 'waiting' -and $state['pending_key'] -and -not $state['thumbprint']) "$st $($state['last_error'])"
    if ($state['pending_key']) { $madeKeys.Add([string]$state['pending_key']) }
    $pendingKey = [string]$state['pending_key']
    [IO.File]::WriteAllText((Join-Path $work 'mode.txt'), 'ok')
    $st = Request-DoorCertificate -Config $cfg -State $state
    if ($state['thumbprint']) { $madeThumbs.Add([string]$state['thumbprint']) }
    $cert = Get-DoorCertificate -State $state
    Add-Result 'certificate: issued with the same key, installed with it, found again' ($st -eq 'issued' -and $cert -and $cert.HasPrivateKey -and [string]$state['key_name'] -eq $pendingKey -and -not $state['pending_key'] -and $cert.FriendlyName -eq 'Orbit door') "$st $($state['last_error'])"
    $log = Get-Content -LiteralPath (Join-Path $work 'requests.log') -Raw
    Add-Result 'certificate: asked at /api/door/certificate with the name orbit' ($log -match "POST /api/door/certificate cert= host=orbit:$doorPort") ''
    $threw = $false
    try { [void]$K::Install($cert.RawData, $key, $false) } catch { $threw = $true }
    Add-Result 'a certificate for another key is refused' $threw

    # The relay: 127.0.0.1:<free> -> the door with the PC's certificate.
    $lp = Get-FreePort
    $relay = New-Object OrbitDoorClient.Relay -ArgumentList $lp, 'web'
    $relay.DoorHost = '127.0.0.2'; $relay.DoorPort = $doorPort; $relay.Certificate = $cert
    $relay.Start()
    function Send-Through([int]$Port, [byte[]]$Data, [int]$Expect) {
        $c = New-Object Net.Sockets.TcpClient('127.0.0.1', $Port)
        $c.ReceiveTimeout = 8000
        $s = $c.GetStream()
        $s.Write($Data, 0, $Data.Length)
        $got = New-Object IO.MemoryStream
        $buf = New-Object byte[] 65536
        try { while ($got.Length -lt $Expect) { $n = $s.Read($buf, 0, $buf.Length); if ($n -le 0) { break }; $got.Write($buf, 0, $n) } } catch { }
        $c.Close()
        return , $got.ToArray()
    }
    $big = New-Object byte[] 300000
    (New-Object Random 7).NextBytes($big)
    $back = Send-Through $lp $big $big.Length
    Add-Result 'relay: data goes both ways through the tunnel (300 KB, masked frames, the door''s ping answered)' ($back.Length -eq $big.Length -and [Convert]::ToBase64String($back) -eq [Convert]::ToBase64String($big)) "$($back.Length) bytes"
    Start-Sleep -Milliseconds 500
    $log = Get-Content -LiteralPath (Join-Path $work 'requests.log') -Raw
    Add-Result 'relay: the tunnel carries the PC''s certificate, the pong came back, no unmasked frame' ($log -match 'GET /api/door/tunnel\?to=web cert=[0-9a-f]{16}' -and $log -match 'pong True' -and $log -notmatch 'UNMASKED') ''
    $b = [Text.Encoding]::ASCII.GetBytes('close-me-4403')
    [void](Send-Through $lp $b 1)
    Start-Sleep -Milliseconds 300
    Add-Result 'relay: the door closing a tunnel with 4403 is noted, and the certificate is no longer used' ($relay.LastDenyCode -eq 'door_closed_by_orbit' -and $null -eq $relay.Certificate) ([string]$relay.LastDenyCode)
    $relay.LastDenyCode = $null
    $relay.Certificate = $cert
    [IO.File]::WriteAllText((Join-Path $work 'mode.txt'), 'revoked')
    [void](Send-Through $lp ([Text.Encoding]::ASCII.GetBytes('x')) 1)
    Add-Result 'relay: a refused tunnel''s code is noted, and the refused certificate is no longer used' ($relay.LastDenyCode -eq 'door_revoked' -and $relay.LastDenyStatus -eq 403 -and $null -eq $relay.Certificate) "$($relay.LastDenyCode) $($relay.LastDenyStatus)"
    $before = @(Get-Content -LiteralPath (Join-Path $work 'requests.log')).Count
    foreach ($i in 1..5) { [void](Send-Through $lp ([Text.Encoding]::ASCII.GetBytes('x')) 1) }
    $after = @(Get-Content -LiteralPath (Join-Path $work 'requests.log')).Count
    Add-Result 'relay: after a final "no" further connections never reach the door (no refused attempts piling up)' ($after -eq $before) "$before -> $after"
    $relay.Certificate = $cert
    [IO.File]::WriteAllText((Join-Path $work 'mode.txt'), 'ok')

    # A certificate the door's TLS refuses (signed by another CA): counted as a TLS refusal.
    $selfKey = $K::NewKey($false); $madeKeys.Add($selfKey)
    $rsa = New-Object Security.Cryptography.RSACng([Security.Cryptography.CngKey]::Open($selfKey, (New-Object Security.Cryptography.CngProvider('Microsoft Software Key Storage Provider'))))
    $creq = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=not from the door CA', $rsa, [Security.Cryptography.HashAlgorithmName]::SHA256, [Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $selfCert = $creq.CreateSelfSigned([DateTimeOffset]::UtcNow.AddDays(-1), [DateTimeOffset]::UtcNow.AddDays(5))
    $relay2 = New-Object OrbitDoorClient.Relay -ArgumentList (Get-FreePort), 'zabbix'
    $relay2.DoorHost = '127.0.0.2'; $relay2.DoorPort = $doorPort; $relay2.Certificate = $selfCert
    $relay2.Start()
    [void](Send-Through $relay2.LocalPort ([Text.Encoding]::ASCII.GetBytes('x')) 1)
    Add-Result 'relay: a certificate the door refuses in the TLS handshake is counted' ($relay2.TlsRefusedInRow -ge 1 -and $relay2.Certificate) ("{0} ({1})" -f $relay2.TlsRefusedInRow, $relay2.LastError)
    foreach ($i in 1..2) { [void](Send-Through $relay2.LocalPort ([Text.Encoding]::ASCII.GetBytes('x')) 1) }
    Add-Result 'relay: after 3 refusals in a row the certificate is no longer used' ($relay2.TlsRefusedInRow -ge 3 -and $null -eq $relay2.Certificate) ("{0}" -f $relay2.TlsRefusedInRow)
    $relay2.Stop()

    # One door step after a "revoked" answer: the certificate goes and is asked for again (refused while revoked).
    $relay.LastDenyCode = 'door_revoked'
    [IO.File]::WriteAllText((Join-Path $work 'mode.txt'), 'revoked')
    [IO.File]::WriteAllText($Hosts, "10.1.1.1`tprinter`r`n")
    $oldThumb = [string]$state['thumbprint']
    $s1 = Invoke-DoorStep -Config $cfg -State $state -Relays @($relay)
    if ($state['pending_key']) { $madeKeys.Add([string]$state['pending_key']) }
    Add-Result 'step: "revoked" drops the certificate and asks again (refused: revoked)' ($s1 -eq 'revoked' -and -not $state['thumbprint'] -and -not ($K::Find($oldThumb, $false)) -and $null -eq $relay.Certificate) "$s1 $($state['dropped_why'])"
    Add-Result 'step: without a certificate the Orbit names are not pointed at 127.0.0.1' ((Get-DoorHostsIp) -ne '127.0.0.1')
    [IO.File]::WriteAllText((Join-Path $work 'mode.txt'), 'ok')
    $state['asked_at'] = '2000-01-01T00:00:00Z'
    $s2 = Invoke-DoorStep -Config $cfg -State $state -Relays @($relay)
    if ($state['thumbprint']) { $madeThumbs.Add([string]$state['thumbprint']) }
    Add-Result 'step: allowed again -> a new certificate, handed to the relay, the Orbit names on 127.0.0.1' ($s2 -eq 'issued' -and $relay.Certificate -and (Get-DoorHostsIp) -eq '127.0.0.1') "$s2"
    $back = Send-Through $lp ([Text.Encoding]::ASCII.GetBytes('after')) 5
    Add-Result 'relay: works with the new certificate' ([Text.Encoding]::ASCII.GetString($back) -eq 'after')
    $relay.Stop()

    Save-DoorState -State $state
    Add-Result 'state file written' ((Read-DoorState).status -eq 'issued')
    Add-Result 'renewal: not due with 90 days left; due after renew_from' ((-not (Test-DoorRenewDue -State $state)) -and (Test-DoorRenewDue -State $state -NowUtc ([datetime]::UtcNow.AddDays(61))))

    # The main function in the office ("office" = the stand-in here): the cheap path, and back from outside.
    $OfficeServers = @('127.0.0.2')
    Add-Result 'quick check: TCP to an address that answers / does not' ((Test-DoorTcp -HostName '127.0.0.2' -Port $doorPort) -and -not (Test-DoorTcp -HostName '127.0.0.2' -Port (Get-FreePort) -TimeoutMs 800))
    [IO.File]::WriteAllText($Hosts, "127.0.0.2`torbit mesh.orbit zabbix.orbit n8n.orbit`t# orbit-agent (added by the Orbit installer)`r`n")
    $lockFile = Join-Path $DataDir 'door.lock'
    Remove-Item -LiteralPath $lockFile -Force -ErrorAction SilentlyContinue
    $rc = Invoke-OrbitDoor
    Add-Result 'in the office (the names on an office address that answers): ends at once, nothing loaded' ($rc -eq 0 -and -not (Test-Path -LiteralPath $lockFile) -and (Get-DoorHostsIp) -eq '127.0.0.2')
    [void](Set-DoorHostsIp -Ip '127.0.0.1' -Why 'test: was outside')
    $rc = Invoke-OrbitDoor
    Add-Result 'back in the office: the names point at the office address again, then it ends' ($rc -eq 0 -and (Get-DoorHostsIp) -eq '127.0.0.2') "$(Get-DoorHostsIp)"
    $OfficeServers = @('192.168.5.67', '192.168.72.67')

    # Request 137: office networks cabled into the Orbit PC. The PC finds Orbit's address on its own network.
    $l24 = @([pscustomobject]@{ ip = '192.168.2.40'; prefix = 24 })
    Add-Result 'office address: same network / other network' ((Test-DoorSameNetwork -Ip '192.168.2.67' -Local $l24) -and -not (Test-DoorSameNetwork -Ip '192.168.3.67' -Local $l24) -and -not (Test-DoorSameNetwork -Ip 'orbit' -Local $l24))
    $h24 = @(Get-DoorScanHosts -Local $l24)
    $h16 = @(Get-DoorScanHosts -Local @([pscustomobject]@{ ip = '10.1.2.3'; prefix = 16 }))
    $hPub = @(Get-DoorScanHosts -Local @([pscustomobject]@{ ip = '8.8.8.40'; prefix = 24 }))
    $h30 = @(Get-DoorScanHosts -Local @([pscustomobject]@{ ip = '172.16.0.1'; prefix = 30 }))
    Add-Result 'office address: search only the own private /22-/30 network, never this PC' ($h24.Count -eq 253 -and $h24 -notcontains '192.168.2.40' -and $h24[0] -eq '192.168.2.1' -and $h24[-1] -eq '192.168.2.254' -and $h16.Count -eq 0 -and $hPub.Count -eq 0 -and $h30.Count -eq 1 -and $h30[0] -eq '172.16.0.2') "/24 $($h24.Count), /16 $($h16.Count), public $($hPub.Count), /30 $($h30 -join ',')"
    Remove-Item -LiteralPath $script:ServersFile -Force -ErrorAction SilentlyContinue
    Save-DoorKnownServer '192.168.2.67'
    Save-DoorKnownServer '192.168.5.67'
    Save-DoorKnownServer '127.0.0.5'
    $knownNow = @(Get-DoorKnownServers)
    Add-Result 'office address: a found address is kept; built-in and 127.x are not stored' ($knownNow.Count -eq 3 -and $knownNow -contains '192.168.2.67' -and @((Read-DoorServers).learned).Count -eq 1) ($knownNow -join ', ')
    foreach ($n in 1..10) { Save-DoorKnownServer "192.168.9.$n" }
    $j = Read-DoorServers
    Add-Result 'office address: at most 8 kept, newest first' (@($j.learned).Count -eq 8 -and [string]$j.learned[0].ip -eq '192.168.9.10')
    $lst = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Parse('127.0.0.3'), 0)
    $lst.Start(); $lp3 = $lst.LocalEndpoint.Port
    $open = @([OrbitDoorClient.Door]::OpenOn([string[]]@('127.0.0.3', '127.0.0.4'), $lp3, 600))
    $lst.Stop()
    Add-Result 'office address: the quick TCP search finds the one that listens' ($open.Count -eq 1 -and $open[0] -eq '127.0.0.3') ($open -join ',')

    $offCfg = $cfg.Clone(); $offCfg.PublicIp = $null
    $script:InstalledServerIp = $null   # keep the live Orbit (192.168.5.67) out of these tests
    Remove-Item -LiteralPath $script:ServersFile -Force -ErrorAction SilentlyContinue
    $OfficeServers = @('127.0.0.9', '127.0.0.2')
    [void](Set-DoorHostsIp -Ip '127.0.0.9' -Why 'test: old address')
    $f1 = Invoke-DoorOfficeAddress -Config $offCfg -Current '127.0.0.9' -Local @()
    Add-Result 'office address: the old one is gone, another known one answers -> the names point at it' ($f1 -eq '127.0.0.2' -and (Get-DoorHostsIp) -eq '127.0.0.2') "$f1 / $(Get-DoorHostsIp)"
    $OfficeServers = @('127.0.0.9')
    $script:ScanJitterSeconds = 0
    Remove-Item -LiteralPath $script:ServersFile -Force -ErrorAction SilentlyContinue
    [void](Set-DoorHostsIp -Ip '127.0.0.9' -Why 'test: old address')
    $loc = @([pscustomobject]@{ ip = '127.0.0.1'; prefix = 29 })
    $fa = Invoke-DoorOfficeAddress -Config $offCfg -Current '127.0.0.9' -Local $loc -AnyRange
    $fb = Invoke-DoorOfficeAddress -Config $offCfg -Current '127.0.0.9' -Local $loc -AnyRange
    $sv = Read-DoorServers
    Add-Result 'office address: no search before 3 runs in a row without Orbit' ($null -eq $fa -and $null -eq $fb -and [int]$sv.fails -eq 2 -and -not $sv.scanned_at -and (Get-DoorHostsIp) -eq '127.0.0.9') "fails $($sv.fails)"
    $f2 = Invoke-DoorOfficeAddress -Config $offCfg -Current '127.0.0.9' -Local $loc -AnyRange
    $sv = Read-DoorServers
    Add-Result 'office address: the 3rd run searches the own network, finds Orbit, the names point at it' ($f2 -eq '127.0.0.2' -and (Get-DoorHostsIp) -eq '127.0.0.2' -and $sv.scanned_at -and [int]$sv.fails -eq 0) "$f2 / $(Get-DoorHostsIp) / fails $($sv.fails)"
    [void](Set-DoorHostsIp -Ip '127.0.0.9' -Why 'test: old address')
    $script:ScanAfterFails = 1
    $f3 = Invoke-DoorOfficeAddress -Config $offCfg -Current '127.0.0.9' -Local $loc -AnyRange
    Add-Result 'office address: the next search waits 30 minutes; the names are not changed meanwhile' ($null -eq $f3 -and (Get-DoorHostsIp) -eq '127.0.0.9')
    Remove-Item -LiteralPath $script:ServersFile -Force -ErrorAction SilentlyContinue
    $f4 = Invoke-DoorOfficeAddress -Config $offCfg -Current '127.0.0.9' -Local @([pscustomobject]@{ ip = '127.0.0.10'; prefix = 29 }) -AnyRange
    Add-Result 'office address: no search while a given address is on the own network (Orbit is only down)' ($null -eq $f4 -and -not (Read-DoorServers).scanned_at -and (Get-DoorHostsIp) -eq '127.0.0.9')
    # A learned address on the own network that stopped answering (Orbit's card there changed) does not block a search.
    Remove-Item -LiteralPath $script:ServersFile -Force -ErrorAction SilentlyContinue
    Save-DoorServers -Learned @([pscustomobject]@{ ip = '192.168.77.5'; found_at = '2026-10-01T00:00:00Z' }) -Fails 0
    $f5 = Find-OfficeServer -Config $offCfg -Scan -Local @([pscustomobject]@{ ip = '192.168.77.1'; prefix = 30 }) -TimeoutMs 800
    Add-Result 'office address: a stale learned address on the own network still lets the search run' ($null -eq $f5 -and (Read-DoorServers).scanned_at) "$f5"
    $script:ScanAfterFails = 3; $script:ScanJitterSeconds = 120
    $OfficeServers = @('192.168.5.67', '192.168.72.67')
    Remove-Item -LiteralPath $script:ServersFile -Force -ErrorAction SilentlyContinue

    # The uninstall removes every "Orbit door" certificate and key of this store.
    [void](Invoke-DoorUninstall)
    $left = @($K::AllDoorThumbprints($false))
    Add-Result 'uninstall: no Orbit door certificate left, the state folder is gone' ($left.Count -eq 0 -and -not (Test-Path -LiteralPath (Join-Path $DataDir 'door'))) "$($left.Count) left"
} catch {
    Add-Result 'test run' $false ($_.Exception.Message + ' @ ' + $_.InvocationInfo.ScriptLineNumber)
} finally {
    foreach ($p in $procs) { try { if (-not $p.HasExited) { $p.Kill() } } catch { } }
    if ('OrbitDoorClient.Keys' -as [type]) {
        foreach ($t in $madeThumbs) { try { [OrbitDoorClient.Keys]::Remove($t, $null, $false) } catch { } }
        foreach ($k in $madeKeys) { try { [OrbitDoorClient.Keys]::Remove($null, $k, $false) } catch { } }
    }
    Start-Sleep -Milliseconds 300
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
