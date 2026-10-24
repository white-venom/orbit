#Requires -Version 5.1
<#
.SYNOPSIS
    T7: the MeshCentral agent's health in orbit.inventory (collectors\MeshAgentStatus.ps1) and the updater's
    "Repair remote control" (updater.ps1 Invoke-OrbitMeshRepair). Changes nothing on this PC.

.DESCRIPTION
    Plain PowerShell (no Pester), runs as a normal user; temp folders only, deleted afterwards. No service, MeshCentral
    agent or network setting is touched: the functions that would are replaced.
      1. MeshAgentStatus.ps1: the group id hash (the same sample as backend\tests\test_remote_link.py), the .msh reader,
         the TCP check (a loopback listener), the Defender event parser and filter, the whole report with a fake
         service, and that the report never carries the group id or the server's certificate hash.
      2. inventory.ps1 for real (read-only): mesh_agent is there, with its fields, and fast.
      3. updater.ps1 (dot-sourced): a repair with a test signing key and a fake server: done; carried out once; refused
         for another server's agent; failed (without running anything) for a bad signature, a tampered zip, an
         unexpected address, a zip without exactly one MeshCentral agent, a file that is not a program; failed when the
         service does not run afterwards.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-MeshAgentStatus.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Root = Join-Path $env:TEMP ('orbit-mesh-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Ok = $Ok })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function Invoke-Unit([string]$Text, [string[]]$ArgList) {
    $f = Join-Path $Root ('unit-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.ps1')
    [IO.File]::WriteAllText($f, $Text, (New-Object Text.UTF8Encoding($true)))
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $f @ArgList 2>&1 } finally { $ErrorActionPreference = $old }
    $code = $LASTEXITCODE
    $seen = 0
    foreach ($l in @($out | ForEach-Object { "$_" })) {
        $p = $l.Trim() -split '\|', 3
        if ($p.Count -eq 3 -and ($p[0] -eq 'PASS' -or $p[0] -eq 'FAIL')) { $seen++; Add-Result $p[1] ($p[0] -eq 'PASS') $p[2] }
        elseif ($l.Trim()) { Write-Host "   $l" }
    }
    return [pscustomobject]@{ Code = $code; Seen = $seen }
}

# ---------------------------------------------------------------- 1. MeshAgentStatus.ps1
$unit1 = @'
param($Agent, $Root)
$env:ORBIT_DATA_DIR = Join-Path $Root 'data1'
New-Item -ItemType Directory -Path $env:ORBIT_DATA_DIR -Force | Out-Null
. (Join-Path $Agent 'collectors\OrbitCommon.ps1')
. (Join-Path $Agent 'collectors\MeshAgentStatus.ps1')
function Emit([string]$n, [bool]$ok, [string]$d = '') { '{0}|{1}|{2}' -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $n, $d }
$hex = '000102030405060708090A0B0C0D0E0F101112131415161718191A1B1C1D1E1F202122232425262728292A2B2C2D2E2F'

Emit 'group id hash: the backend''s sample (0x prefix, any case)' (((Get-OrbitMeshIdHash "0x$hex") -eq '68781a3a5497be50') -and ((Get-OrbitMeshIdHash $hex.ToLowerInvariant()) -eq '68781a3a5497be50'))
Emit 'group id hash: not hex, nothing' (($null -eq (Get-OrbitMeshIdHash 'mesh//abc')) -and ($null -eq (Get-OrbitMeshIdHash '')))

$meshDir = Join-Path $Root 'Mesh Agent'
New-Item -ItemType Directory -Path $meshDir -Force | Out-Null
$exe = Join-Path $meshDir 'MeshAgent.exe'
[IO.File]::WriteAllBytes($exe, [byte[]](0x4D, 0x5A, 0, 0))
$mshPath = Join-Path $meshDir 'MeshAgent.msh'
[IO.File]::WriteAllText($mshPath, "MeshName=Orbit`r`nMeshType=2`r`nMeshID=0x$hex`r`nignoreProxyFile=1`r`nServerID=ABCDEF0123456789ABCDEF`r`nMeshServer=wss://mesh.orbit:8443/agent.ashx`r`n")
$m = Read-OrbitMeshSettings -Path $mshPath
Emit '.msh: server, port, group name and hash' (($m.Found -eq $true) -and ($m.ServerHost -eq 'mesh.orbit') -and ($m.ServerPort -eq 8443) -and ($m.MeshName -eq 'Orbit') -and ($m.MeshIdHash -eq '68781a3a5497be50'))
$other = Join-Path $Root 'other.msh'
[IO.File]::WriteAllText($other, "MeshServer=wss://RMM.Example.com/agent.ashx,wss://backup.example.com/agent.ashx`nMeshName=Helpdesk")
$o = Read-OrbitMeshSettings -Path $other
Emit '.msh: another server (first of a list, default port 443, lower case)' (($o.ServerHost -eq 'rmm.example.com') -and ($o.ServerPort -eq 443) -and ($null -eq $o.MeshIdHash))
$none = Read-OrbitMeshSettings -Path (Join-Path $Root 'missing.msh')
Emit '.msh: missing file' (($none.Found -eq $false) -and ($null -eq $none.ServerHost))

# The TCP check against a loopback listener.
$l = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
$l.Start()
$port = $l.LocalEndpoint.Port
$r = Complete-OrbitTcpCheck -Check (Start-OrbitTcpCheck -HostName '127.0.0.1' -Port $port) -TimeoutMs 3000
Emit 'tcp: an open port' (($r.Ok -eq $true) -and ($null -ne $r.Ms)) "$($r.Ms) ms"
$l.Stop()
$sw = [Diagnostics.Stopwatch]::StartNew()
$r = Complete-OrbitTcpCheck -Check (Start-OrbitTcpCheck -HostName '127.0.0.1' -Port $port) -TimeoutMs 3000
Emit 'tcp: a closed port is false, within 3 s' (($r.Ok -eq $false) -and ($sw.ElapsedMilliseconds -lt 3600)) "$($sw.ElapsedMilliseconds) ms"
Emit 'tcp: no host or a bad port is false at once' ((Complete-OrbitTcpCheck -Check (Start-OrbitTcpCheck -HostName '' -Port 0)).Ok -eq $false)
Emit 'tcp: not checked is null' ($null -eq (Complete-OrbitTcpCheck -Check $null).Ok)

# Defender events (their XML as Windows gives it; the Data names are the same in every language).
function New-FakeEvent([int]$Id, [string]$Threat, [string]$Path, [datetime]$At, [string]$Action = '') {
    $xml = "<Event xmlns='http://schemas.microsoft.com/win/2004/08/events/event'><System><EventID>$Id</EventID></System><EventData>" +
        "<Data Name='Product Name'>Microsoft Defender Antivirus</Data><Data Name='Threat Name'>$Threat</Data>" +
        "<Data Name='Path'>$Path</Data><Data Name='Action Name'>$Action</Data><Data Name='Unused'></Data></EventData></Event>"
    $e = [pscustomobject]@{ Id = $Id; TimeCreated = $At; Xml = $xml }
    $e | Add-Member -MemberType ScriptMethod -Name ToXml -Value { $this.Xml }
    return $e
}
Emit 'event path: the agent folder or its program names' ((Test-OrbitMeshPath 'file:_C:\Program Files\Mesh Agent\MeshAgent.exe' 'C:\Program Files\Mesh Agent') -and
    (Test-OrbitMeshPath 'file:_D:\Tools\MeshService64.exe' '') -and (Test-OrbitMeshPath 'file:_C:\ProgramData\Orbit\orbit-meshagent.exe' '') -and
    -not (Test-OrbitMeshPath 'file:_C:\Users\a\Downloads\game.exe' 'C:\Program Files\Mesh Agent'))
$events = @(
    (New-FakeEvent 1116 'Trojan:Win32/Other' 'file:_C:\Users\a\x.exe' ([datetime]'2026-10-12T10:00:00Z')),
    (New-FakeEvent 1117 'HackTool:Win64/Meshagent!MSR' "file:_$meshDir\MeshAgent.exe; process:_pid:4321" ([datetime]'2026-10-11T08:00:00Z') 'Quarantine'),
    (New-FakeEvent 1116 'HackTool:Win64/Meshagent!MSR' "file:_$meshDir\MeshAgent.exe" ([datetime]'2026-10-11T07:59:00Z'))
)
$hit = Get-OrbitMeshDefenderHit -Folder $meshDir -Events $events
Emit 'defender: the newest detection of the agent, not another file' (($hit.Log -eq 'ok') -and ($hit.Hit.threat -eq 'HackTool:Win64/Meshagent!MSR') -and ($hit.Hit.action -eq 'Quarantine') -and ($hit.Hit.at -eq '2026-10-11T08:00:00Z')) ("{0} {1} {2}" -f $hit.Hit.threat, $hit.Hit.action, $hit.Hit.at)
$clean = Get-OrbitMeshDefenderHit -Folder $meshDir -Events @()
Emit 'defender: no events, no hit' (($clean.Log -eq 'ok') -and ($null -eq $clean.Hit))
$bad = [pscustomobject]@{ Id = 1116; TimeCreated = (Get-Date) }
$bad | Add-Member -MemberType ScriptMethod -Name ToXml -Value { '<not xml' }
Emit 'defender: an odd event is skipped, never thrown' ($null -eq (Get-OrbitMeshDefenderHit -Folder $meshDir -Events @($bad)).Hit)

# The whole report, with a fake service and no network.
$svc = [ordered]@{ State = 'running'; StartType = 'auto'; Exe = $exe }
$s = Get-OrbitMeshAgentStatus -State ([pscustomobject]@{ dashboard = 'https://orbit:9443' }) -Service $svc -Events $events -SkipNetwork
Emit 'report: service, program file and .msh' (($s.service -eq 'running') -and ($s.start_type -eq 'auto') -and ($s.exe -eq $true) -and ($s.msh -eq $true))
Emit 'report: Orbit''s server and group (hash only)' (($s.server_host -eq 'mesh.orbit') -and ($s.server_port -eq 8443) -and ($s.server_ours -eq $true) -and ($s.mesh_id_hash -eq '68781a3a5497be50') -and ($s.mesh_name -eq 'Orbit'))
Emit 'report: the server of the .msh is checked; skipped here' (($s.checked_host -eq 'mesh.orbit') -and ($s.checked_port -eq 8443) -and ($null -eq $s.reachable))
Emit 'report: the Defender detection' (($s.defender.threat -eq 'HackTool:Win64/Meshagent!MSR') -and ($s.defender_log -eq 'ok'))
$json = ConvertTo-Json -InputObject $s -Compress -Depth 4
Emit 'report: never the group id or the certificate hash' (($json -notmatch $hex) -and ($json -notmatch $hex.ToLowerInvariant()) -and ($json -notmatch 'ABCDEF0123456789ABCDEF') -and ($json -notmatch 'MeshID|ServerID'))
Remove-Item -LiteralPath $mshPath
$s = Get-OrbitMeshAgentStatus -State ([pscustomobject]@{ dashboard = 'https://orbit:9443' }) -Service $svc -Events @() -SkipNetwork
Emit 'report without .msh: Orbit''s own server and the dashboard port are checked' (($s.msh -eq $false) -and ($null -eq $s.server_host) -and ($null -eq $s.server_ours) -and ($s.checked_port -eq 9443))
$skip = Get-OrbitMeshAgentStatus -State ([pscustomobject]@{ dashboard = 'https://orbit:8443'; skip_mesh = $true }) -Service $svc -Events @() -SkipNetwork
Emit 'report: installed without MeshCentral on purpose (installed.json skip_mesh)' (($skip.skipped -eq $true) -and ($s.skipped -eq $false))
$gone = Get-OrbitMeshAgentStatus -State $null -Service ([ordered]@{ State = 'running'; StartType = 'auto'; Exe = (Join-Path $Root 'nowhere\MeshAgent.exe') }) -Events @() -SkipNetwork
Emit 'report: program file gone (an antivirus?)' (($gone.exe -eq $false) -and ($gone.msh -eq $false) -and ($gone.checked_port -eq 8443))
$missing = Get-OrbitMeshServiceInfo -Name ('Orbit-Test-NoSuchService-' + [guid]::NewGuid().ToString('N').Substring(0, 6))
Emit 'service info: no such service' (($missing.State -eq 'missing') -and ($null -eq $missing.StartType))
Emit 'node id: none in a missing key' ($null -eq (Get-OrbitMeshNodeId -Key 'HKCU:\Software\OrbitNoSuchKey'))
'@
$r1 = Invoke-Unit $unit1 @('-Agent', $Agent, '-Root', $Root)
if ($r1.Seen -lt 20) { Add-Result 'unit 1 ran to the end' $false "exit $($r1.Code), $($r1.Seen) results" }

# ---------------------------------------------------------------- 2. inventory.ps1 for real (read-only)
$env:ORBIT_DATA_DIR = Join-Path $Root 'data2'
New-Item -ItemType Directory -Path $env:ORBIT_DATA_DIR -Force | Out-Null
$ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$sw = [Diagnostics.Stopwatch]::StartNew()
$old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
try { $text = (& $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $Agent 'collectors\inventory.ps1') 2>$null) -join "`n" } finally { $ErrorActionPreference = $old }
$sw.Stop()
$inv = $null
try { $inv = $text | ConvertFrom-Json } catch { }
$ma = if ($inv -and $inv.PSObject.Properties['mesh_agent']) { $inv.mesh_agent } else { $null }
$fields = @('service', 'start_type', 'exe', 'msh', 'server_host', 'server_port', 'server_ours', 'mesh_name', 'mesh_id_hash', 'checked_host', 'checked_port', 'reachable', 'connect_ms', 'defender', 'defender_log', 'checked_at')
$missingFields = @($fields | Where-Object { -not ($ma -and $ma.PSObject.Properties[$_]) })
Add-Result 'inventory: mesh_agent with every field' ($null -ne $ma -and $missingFields.Count -eq 0) $(if ($ma) { "service=$($ma.service) exe=$($ma.exe) server=$($ma.server_host) reachable=$($ma.reachable) defender_log=$($ma.defender_log)" } else { 'no mesh_agent' })
Add-Result 'inventory: no group id or certificate hash in the output' ($text -notmatch 'MeshID|ServerID|"mesh_id"')
Add-Result 'inventory: still inside the 15 s item timeout' ($sw.ElapsedMilliseconds -lt 15000) "$($sw.ElapsedMilliseconds) ms"

# ---------------------------------------------------------------- 3. the updater's repair
$unit3 = @'
param($Agent, $Root)
$ErrorActionPreference = 'Stop'
function Emit([string]$n, [bool]$ok, [string]$d = '') { '{0}|{1}|{2}' -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $n, $d }
$pd = Join-Path $Root 'pd3'; New-Item -ItemType Directory -Path $pd -Force | Out-Null
. (Join-Path $Agent 'updater\updater.ps1') -DataDir $pd -ProgramDir $pd
Import-OrbitType -Name 'OrbitAgent.UpdateHttp' -Source $script:HelperSource
$script:DeviceKey = 'KEY-T7-TEST'
$script:Installed = $null   # Invoke-OrbitUpdate reads installed.json; no file here: version.txt or 0.0.0

# A test signing key (RSA 3072, like the real one) and an attacker's key.
$rsa = New-Object Security.Cryptography.RSACryptoServiceProvider(3072)
$evil = New-Object Security.Cryptography.RSACryptoServiceProvider(3072)
$kp = $rsa.ExportParameters($false)
$key = [pscustomobject]@{ KeyId = 'testkey000000000'; Modulus = $kp.Modulus; Exponent = $kp.Exponent }
function Get-SigBytes([byte[]]$Data, $Signer) {
    $sig = $Signer.SignData($Data, 'SHA256')
    $doc = [ordered]@{ alg = 'RSA-PKCS1-SHA256'; key_id = 'testkey000000000'; sig = [Convert]::ToBase64String($sig) }
    return ,([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $doc -Compress)))
}
function New-ZipBytes([hashtable]$Entries) {
    Add-Type -AssemblyName System.IO.Compression
    $ms = New-Object IO.MemoryStream
    $z = New-Object IO.Compression.ZipArchive($ms, [IO.Compression.ZipArchiveMode]::Create, $true)
    foreach ($k in $Entries.Keys) { $e = $z.CreateEntry($k); $s = $e.Open(); $b = [byte[]]$Entries[$k]; $s.Write($b, 0, $b.Length); $s.Dispose() }
    $z.Dispose()
    return ,($ms.ToArray())
}
$base = '/api/agent/mesh-repair/files/0.3.3'
$script:Files = @{}
function Set-Release([byte[]]$Zip, $Signer = $rsa, [string]$Version = '0.3.3') {
    $rel = [ordered]@{ format = 1; kind = 'release'; product = 'orbit-agent'; version = $Version; update = [ordered]@{ manifest_sha256 = ('0' * 64) }
        installer = [ordered]@{ filename = "Orbit-Agent-Installer-$Version.zip"; size = $Zip.Length; sha256 = (Get-Sha256Hex $Zip) } }
    $relBytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $rel -Compress -Depth 4))
    $script:Files["$base/release.json"] = $relBytes
    $script:Files["$base/release.sig"] = Get-SigBytes $relBytes $Signer
    $script:Files["$base/installer.zip"] = $Zip
}
$program = [byte[]](@(0x4D, 0x5A) + @(1..200 | ForEach-Object { 7 }))
$goodZip = New-ZipBytes @{ 'agent/VERSION' = [Text.Encoding]::ASCII.GetBytes('0.3.3'); 'agent/installer/bin/meshagent64-Orbit.exe' = $program; 'agent/installer/bin/orbit-zabbix.psk' = [Text.Encoding]::ASCII.GetBytes('00' * 32) }

# The fakes: the server's files, the install, the service, the report.
$script:Downloads = New-Object System.Collections.ArrayList
function Get-OrbitFile { param([string]$Path, [long]$MaxBytes, [int]$TimeoutSec = 60)
    [void]$script:Downloads.Add($Path)
    $u = $Path.Split('?')[0]
    if ($Path -notmatch '\?device_key=KEY-T7-TEST$') { throw "download $u failed: no device key" }
    if (-not $script:Files.ContainsKey($u)) { throw "download $u failed: HTTP 404" }
    $b = [byte[]]$script:Files[$u]
    if ($b.Length -gt $MaxBytes) { throw "download $u failed: response is larger than $MaxBytes bytes" }
    return ,$b
}
$script:Installs = New-Object System.Collections.ArrayList
function Install-OrbitMeshAgentExe { param([string]$Exe) [void]$script:Installs.Add([IO.File]::ReadAllBytes($Exe).Length); return 0 }
$script:Running = $true
function Wait-OrbitMeshAgentRunning { param([int]$Seconds = 60) return [ordered]@{ Running = $script:Running; NodeId = ('node//' + ('N' * 43)) } }
$script:Reports = New-Object System.Collections.ArrayList
function Send-OrbitMeshRepairReport { param([string]$Id, [string]$Status, [string]$Detail, [string]$NodeId)
    [void]$script:Reports.Add([pscustomobject]@{ Id = $Id; Status = $Status; Detail = $Detail; NodeId = $NodeId }); return $true }
$meshDir = Join-Path $Root 'Mesh Agent 3'; New-Item -ItemType Directory -Path $meshDir -Force | Out-Null
$script:FakeSvc = [ordered]@{ State = 'stopped'; StartType = 'auto'; Exe = (Join-Path $meshDir 'MeshAgent.exe') }
function Get-OrbitMeshServiceInfo { param([string]$Name) return $script:FakeSvc }
[IO.File]::WriteAllText((Join-Path $meshDir 'MeshAgent.msh'), "MeshServer=wss://mesh.orbit:8443/agent.ashx`r`n")

$n = 0
function New-Offer { $script:n++; return [pscustomobject]@{ id = ('{0:x16}' -f (0x1000 + $script:n)); version = '0.3.3'; release_url = "$base/release.json"; release_signature_url = "$base/release.sig"; package_url = "$base/installer.zip" } }
$state = @{}

Set-Release $goodZip
$offer = New-Offer
$r = Invoke-OrbitMeshRepair -Offer $offer -State $state -Key $key
$last = $script:Reports[$script:Reports.Count - 1]
Emit 'repair: done, the one program from the signed zip was installed' (($r -eq 'done') -and ($script:Installs.Count -eq 1) -and ($script:Installs[0] -eq $program.Length)) "$r $($last.Detail)"
Emit 'repair: the result with the new node id was reported' (($last.Id -eq $offer.id) -and ($last.Status -eq 'done') -and ($last.NodeId -eq ('node//' + ('N' * 43))))
Emit 'repair: nothing left in the data folder' (-not (Test-Path -LiteralPath (Join-Path $pd 'mesh-repair')))
Emit 'repair: every download carries the device key' (@($script:Downloads | Where-Object { $_ -notmatch '\?device_key=KEY-T7-TEST$' }).Count -eq 0)
$r = Invoke-OrbitMeshRepair -Offer $offer -State $state -Key $key
Emit 'repair: the same request is carried out once' (($r -eq 'skipped') -and ($script:Installs.Count -eq 1))
$state.Remove('mesh_repair_sent')
$before = $script:Reports.Count
[void](Invoke-OrbitMeshRepair -Offer $offer -State $state -Key $key)
Emit 'repair: a lost result is sent again' (($script:Reports.Count -eq $before + 1) -and ($script:Installs.Count -eq 1))

function Test-Failed([string]$Name, [string]$Expect, [string]$Status = 'failed') {
    $count = $script:Installs.Count
    $r = Invoke-OrbitMeshRepair -Offer (New-Offer) -State $state -Key $key
    $last = $script:Reports[$script:Reports.Count - 1]
    Emit $Name (($r -eq $Status) -and ($script:Installs.Count -eq $count) -and ($last.Status -eq $Status) -and ($last.Detail -like "*$Expect*")) "$r $($last.Detail)"
}
Set-Release $goodZip $evil
Test-Failed 'repair: a release signed with another key is refused' 'not a valid signature'
Set-Release $goodZip
$script:Files["$base/installer.zip"] = New-ZipBytes @{ 'agent/installer/bin/meshagent64-Orbit.exe' = [byte[]](0x4D, 0x5A, 9) }
Test-Failed 'repair: a zip that is not the signed one is refused' 'signed size'
$tampered = [byte[]]$goodZip.Clone(); $tampered[$tampered.Length - 30] = $tampered[$tampered.Length - 30] -bxor 0xFF
$script:Files["$base/installer.zip"] = $tampered
Test-Failed 'repair: a zip with other bytes (same size) is refused' 'SHA-256'
Set-Release (New-ZipBytes @{ 'agent/VERSION' = [byte[]](48) })
Test-Failed 'repair: a zip without the MeshCentral agent' 'has 0 MeshCentral agent programs'
Set-Release (New-ZipBytes @{ 'agent/installer/bin/meshagent64-Orbit.exe' = $program; 'agent/installer/bin/meshagent32.exe' = $program })
Test-Failed 'repair: a zip with two MeshCentral agents' 'has 2 MeshCentral agent programs'
Set-Release (New-ZipBytes @{ 'agent/installer/bin/meshagent64-Orbit.exe' = [Text.Encoding]::ASCII.GetBytes('#!/bin/sh') })
Test-Failed 'repair: a file that is not a Windows program is never run' 'not a Windows program'
Set-Release $goodZip
$o = New-Offer; $o.package_url = 'https://evil.example/agent.zip'
$installCount = $script:Installs.Count   # (not $installs: PowerShell names ignore case, that is $script:Installs)
$r = Invoke-OrbitMeshRepair -Offer $o -State $state -Key $key
Emit 'repair: an unexpected download address is refused' (($r -eq 'failed') -and ($script:Installs.Count -eq $installCount) -and ($script:Reports[$script:Reports.Count - 1].Detail -like '*unexpected address*'))
$script:Running = $false
$script:Downloads.Clear()
$r = Invoke-OrbitMeshRepair -Offer (New-Offer) -State $state -Key $key
Emit 'repair: installed but its service does not run = failed, with the antivirus hint' (($r -eq 'failed') -and ($script:Reports[$script:Reports.Count - 1].Detail -like '*does not run*antivirus*'))
$script:Running = $true
[IO.File]::WriteAllText((Join-Path $meshDir 'MeshAgent.msh'), "MeshServer=wss://rmm.example.com:443/agent.ashx`r`n")
$script:Downloads.Clear()
Test-Failed 'repair: another server''s MeshCentral agent is never replaced' 'belongs to another server (rmm.example.com)' 'refused'
Emit 'repair: refused before downloading anything' ($script:Downloads.Count -eq 0)

# An agent Orbit can't identify (no readable .msh): only when the admin chose "Replace anyway".
Remove-Item -LiteralPath (Join-Path $meshDir 'MeshAgent.msh')
$script:FakeSvc.State = 'running'
Test-Failed 'repair: an agent without a readable .msh is not replaced by default' 'no readable settings file (.msh)' 'refused'
$o = New-Offer; $o | Add-Member -NotePropertyName replace_unknown -NotePropertyValue $true
Emit 'repair: ... unless the admin chose Replace anyway' ((Invoke-OrbitMeshRepair -Offer $o -State $state -Key $key) -eq 'done')
[IO.File]::WriteAllText((Join-Path $meshDir 'MeshAgent.msh'), "MeshServer=wss://mesh.orbit:8443/agent.ashx`r`n")

# Never a release older than this PC's own agent.
[IO.File]::WriteAllText((Join-Path $pd 'version.txt'), '0.3.4')
Test-Failed 'repair: a release older than this PC''s agent is refused' 'older than this PC''s agent 0.3.4' 'refused'
Remove-Item -LiteralPath (Join-Path $pd 'version.txt')

# Releases that name their MeshCentral agent (SHA-256 in release.json): that one program alone, never the zip.
function Set-ReleaseExe([byte[]]$Exe, [byte[]]$Served = $null) {
    $rel = [ordered]@{ format = 1; kind = 'release'; product = 'orbit-agent'; version = '0.3.3'; update = [ordered]@{ manifest_sha256 = ('0' * 64) }
        installer = [ordered]@{ filename = 'Orbit-Agent-Installer-0.3.3.zip'; size = $goodZip.Length; sha256 = (Get-Sha256Hex $goodZip)
            meshagent = [ordered]@{ path = 'agent/installer/bin/meshagent64-Orbit.exe'; size = $Exe.Length; sha256 = (Get-Sha256Hex $Exe) } } }
    $relBytes = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject $rel -Compress -Depth 5))
    $script:Files.Clear()
    $script:Files["$base/release.json"] = $relBytes
    $script:Files["$base/release.sig"] = Get-SigBytes $relBytes $rsa
    $script:Files["$base/meshagent.exe"] = $(if ($Served) { $Served } else { $Exe })
}
function New-ExeOffer { $o = New-Offer; $o.package_url = "$base/meshagent.exe"; $o | Add-Member -NotePropertyName package -NotePropertyValue 'exe'; return $o }
Set-ReleaseExe $program
$script:Downloads.Clear()
$count = $script:Installs.Count
$r = Invoke-OrbitMeshRepair -Offer (New-ExeOffer) -State $state -Key $key
Emit 'repair: the signed MeshCentral agent alone is installed' (($r -eq 'done') -and ($script:Installs.Count -eq $count + 1) -and (@($script:Downloads | Where-Object { $_ -like '*installer.zip*' }).Count -eq 0)) "$r"
$other = [byte[]]$program.Clone(); $other[10] = 9
Set-ReleaseExe $program $other
$count = $script:Installs.Count
$r = Invoke-OrbitMeshRepair -Offer (New-ExeOffer) -State $state -Key $key
Emit 'repair: a MeshCentral agent with other bytes than the signed SHA-256 is never run' (($r -eq 'failed') -and ($script:Installs.Count -eq $count) -and ($script:Reports[$script:Reports.Count - 1].Detail -like '*signed SHA-256*'))
Set-ReleaseExe $program
Test-Failed 'repair: the zip is not taken when the release names its agent' 'unexpected address for meshagent.exe'

# The check-in declares the capability and vouches for the registry's node id.
$zconf = Join-Path $Root 'zbx-checkin.conf'
function Get-OrbitZabbixConfPath { return $zconf }
function Get-OrbitMeshNodeId { return ('node//' + ('K' * 43)) }
Emit 'check-in: capabilities (repair, self-heal) and node id' ((Get-OrbitCheckInExtras) -eq ('&caps=mesh_repair,self_heal&mesh_node=' + [uri]::EscapeDataString('node//' + ('K' * 43))))
function Get-OrbitMeshNodeId { return $null }
Emit 'check-in: no node id, only the capabilities' ((Get-OrbitCheckInExtras) -eq '&caps=mesh_repair,self_heal')
# O75 #4: the Zabbix Hostname= goes along only when it is a valid host name.
[IO.File]::WriteAllText($zconf, "Server=`r`nHostname=PC 01-a1b2c3`r`nLogFile=x`r`n")
Emit 'check-in: the conf Hostname= is sent (escaped)' ((Get-OrbitCheckInExtras) -eq ('&caps=mesh_repair,self_heal&zbx_host=' + [uri]::EscapeDataString('PC 01-a1b2c3')))
[IO.File]::WriteAllText($zconf, "Server=`r`nHostnameItem=system.hostname`r`n")
Emit 'check-in: a conf without Hostname= sends no zbx_host' ((Get-OrbitCheckInExtras) -eq '&caps=mesh_repair,self_heal')
[IO.File]::WriteAllText($zconf, "Hostname=bad&name=1`r`n")
Emit 'check-in: an invalid Hostname= is not sent' ((Get-OrbitCheckInExtras) -eq '&caps=mesh_repair,self_heal')
[IO.File]::WriteAllText($zconf, ("Hostname=" + ('a' * 129) + "`r`n"))
Emit 'check-in: a Hostname= over 128 characters is not sent' ((Get-OrbitCheckInExtras) -eq '&caps=mesh_repair,self_heal')
Remove-Item -LiteralPath $zconf -Force
$bad = [pscustomobject]@{ id = 'nope'; version = '0.3.3' }
Emit 'repair: an instruction that is not valid is ignored' ((Invoke-OrbitMeshRepair -Offer $bad -State $state -Key $key) -eq 'skipped')
'@
$r3 = Invoke-Unit $unit3 @('-Agent', $Agent, '-Root', $Root)
if ($r3.Seen -lt 25) { Add-Result 'unit 3 ran to the end' $false "exit $($r3.Code), $($r3.Seen) results" }

Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
$failed = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ("`n{0} passed, {1} failed" -f ($script:Results.Count - $failed), $failed)
exit $(if ($failed -eq 0) { 0 } else { 1 })
