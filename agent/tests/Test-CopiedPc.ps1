#Requires -Version 5.1
<#
.SYNOPSIS
    Lab bug L10: a PC copied from a disk image with Orbit installed. Checks the copy detection and the repair with faked
    device keys. Changes nothing on this PC.

.DESCRIPTION
    Plain PowerShell (no Pester), runs as a normal user; temp folders and a temp HKCU key only, deleted afterwards.
    No real service, Zabbix config or MeshCentral agent is touched: the functions that would are replaced.
      1. OrbitCommon.ps1: the device key rules (Get-OrbitIdentityFacts), "is this key this PC?" (a copy only when the
         installed key is none of this PC's values and every value could be read), copied_from / identity_renewed.
      2. updater\CopyGuard.ps1: HostMetadata key rewrite, new update identity, the MeshCentral node id reset
         (ResetNodeId=1 + service restart), the whole repair (installed.json, conf, log line).
      3. updater.ps1 (dot-sourced): the key check repairs a copy once; a 409 identity_in_use repairs it too; with test
         folders the repair never runs unless the test allows it.
      4. inventory.ps1 for real (read-only), with a temp installed.json: copied_from for another PC's key; nothing for
         this PC's own key; identity_renewed after a repair.
      5. Install-Orbit.ps1 (dot-sourced): loads CopyGuard and has its copy steps.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-CopiedPc.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Root = Join-Path $env:TEMP ('orbit-copied-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$RegKey = 'HKCU:\Software\OrbitCopiedPcTest-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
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

# ---------------------------------------------------------------- 1 + 2 + 3: functions, faked keys
$unit = @'
param($Agent, $Root, $RegKey)
$ErrorActionPreference = 'Stop'
function Emit([string]$n, [bool]$ok, [string]$d = '') { '{0}|{1}|{2}' -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $n, $d }
$pd = Join-Path $Root 'pd'; New-Item -ItemType Directory -Path $pd -Force | Out-Null
# The updater with test folders brings OrbitCommon.ps1 and CopyGuard.ps1 (functions only).
. (Join-Path $Agent 'updater\updater.ps1') -DataDir $pd -ProgramDir $pd

# ---- 1. identity rules
$bios = [pscustomobject]@{ SerialNumber = 'Default string' }
$prod = [pscustomobject]@{ UUID = '03FF0210-04E0-0506-9E06-850700080009' }
$board = [pscustomobject]@{ SerialNumber = 'Default string' }
$lab02 = Get-OrbitIdentityFacts -Bios $bios -Product $prod -BaseBoard $board -Macs @('08:00:27:AA:00:02', '08:00:27:BB:00:02') -NoQuery
Emit 'device key: placeholder BIOS serial -> SMBIOS UUID' (($lab02.DeviceKey -eq '03FF0210-04E0-0506-9E06-850700080009') -and ($lab02.Source -eq 'system_uuid') -and $lab02.Complete)
$real = Get-OrbitIdentityFacts -Bios ([pscustomobject]@{ SerialNumber = ' PF2ABC12 ' }) -Product $prod -BaseBoard $board -Macs @() -NoQuery
Emit 'device key: a real BIOS serial comes first (trimmed)' (($real.DeviceKey -eq 'PF2ABC12') -and ($real.Source -eq 'bios_serial'))
$macOnly = Get-OrbitIdentityFacts -Bios $bios -Product ([pscustomobject]@{ UUID = 'FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF' }) -BaseBoard $board -Macs @('08:00:27:AA:00:02') -NoQuery
Emit 'device key: no serial, no real UUID -> first MAC' (($macOnly.DeviceKey -eq '08:00:27:AA:00:02') -and ($macOnly.Source -eq 'mac'))

# LAB-04: a clone of LAB-02 with its own UUID and MACs.
$lab04 = Get-OrbitIdentityFacts -Bios $bios -Product ([pscustomobject]@{ UUID = 'A1B2C3D4-0000-1111-2222-333344445555' }) -BaseBoard $board -Macs @('08:00:27:CC:00:04') -NoQuery
$k02 = $lab02.DeviceKey
Emit 'own key is this PC (also in lower case / another spelling)' (((Test-OrbitKeyIsThisPc -Key $k02 -Facts $lab02) -eq $true) -and ((Test-OrbitKeyIsThisPc -Key $k02.ToLowerInvariant() -Facts $lab02) -eq $true) -and ((Test-OrbitKeyIsThisPc -Key (' ' + $k02 + ' ') -Facts $lab02) -eq $true))
Emit 'the original''s key is not the clone' ((Test-OrbitKeyIsThisPc -Key $k02 -Facts $lab04) -eq $false)
Emit 'a key from another source of this PC (MAC of a second card) is still this PC' ((Test-OrbitKeyIsThisPc -Key '08:00:27:bb:00:02' -Facts $lab02) -eq $true)
Emit 'a real BIOS serial recorded while today''s key is the UUID: still this PC' ((Test-OrbitKeyIsThisPc -Key 'PF2ABC12' -Facts $real) -eq $true)
Emit 'a placeholder key says nothing (no copy decision)' ($null -eq (Test-OrbitKeyIsThisPc -Key 'Default string' -Facts $lab04))
$partial = Get-OrbitIdentityFacts -Bios $null -Product ([pscustomobject]@{ UUID = 'A1B2C3D4-0000-1111-2222-333344445555' }) -BaseBoard $board -Macs @() -NoQuery
Emit 'not every identity value readable (WMI hiccup): no copy decision' ($null -eq (Test-OrbitKeyIsThisPc -Key 'PF2ABC12' -Facts $partial))

$state02 = [pscustomobject]@{ version = '0.2.6'; device_key = $k02; host_metadata = "orbit;pc;key=$k02" }
Emit 'copied_from: the original''s key on the clone' ((Get-OrbitCopiedFrom -State $state02 -Facts $lab04) -eq $k02)
Emit 'copied_from: nothing on the original itself' ($null -eq (Get-OrbitCopiedFrom -State $state02 -Facts $lab02))
$metaOnly = [pscustomobject]@{ version = '0.2.0'; host_metadata = "orbit;pc;key=$k02" }
Emit 'copied_from: an old installed.json with the key only in HostMetadata' ((Get-OrbitCopiedFrom -State $metaOnly -Facts $lab04) -eq $k02)
Emit 'copied_from: no installed.json, nothing' ($null -eq (Get-OrbitCopiedFrom -State $null -Facts $lab04))
$rep = Get-OrbitCopyReport -State $state02 -Facts $lab04
Emit 'inventory report on a clone not yet repaired' (($rep.copied_from -eq $k02) -and ($rep.identity_renewed -eq $false))
$healed = [pscustomobject]@{ device_key = $lab04.DeviceKey; copied_from = $k02 }
$rep = Get-OrbitCopyReport -State $healed -Facts $lab04
Emit 'inventory report after the repair: identity_renewed' (($rep.copied_from -eq $k02) -and ($rep.identity_renewed -eq $true))
$rep = Get-OrbitCopyReport -State $state02 -Facts $lab02
Emit 'inventory report on a normal PC: nothing' (($null -eq $rep.copied_from) -and ($rep.identity_renewed -eq $false))

# ---- 2. CopyGuard
$conf = "Server=`r`nServerActive=orbit:10051`r`nHostnameItem=system.hostname`r`nHostMetadata=orbit;pc;outside_checker;key=$k02`r`nHostInterface=10.0.2.15`r`n"
$new = Set-OrbitMetadataKey -Text $conf -Key 'A1B2C3D4-0000-1111-2222-333344445555'
Emit 'conf: key= replaced, other metadata and lines kept' (($new -match '(?m)^HostMetadata=orbit;pc;outside_checker;key=A1B2C3D4-0000-1111-2222-333344445555\r?$') -and ($new.Replace('A1B2C3D4-0000-1111-2222-333344445555', $k02) -eq $conf))
$noKey = "HostMetadata=orbit;pc`r`nHostInterface=10.0.2.15`r`n"
Emit 'conf: key= added when the line had none' ((Set-OrbitMetadataKey -Text $noKey -Key 'K-4') -eq "HostMetadata=orbit;pc;key=K-4`r`nHostInterface=10.0.2.15`r`n")
Emit 'metadata value: key replaced, unsafe characters dropped' ((Set-OrbitMetadataKey -Text "orbit;pc;key=$k02" -Key 'AB C/12;x') -eq 'orbit;pc;key=ABC12x')

# Request 122: a unique Zabbix host name. The expected value comes from the server's own rule (Python:
# backend/app/device_identity.py unique_host_name('HO-R1-PC05', 'A1B2C3D4-0000-1111-2222-333344445555')).
$kU = 'A1B2C3D4-0000-1111-2222-333344445555'
Emit 'unique name: the same as the server computes' ((Get-OrbitZabbixHostName -DeviceKey $kU -ComputerName 'HO-R1-PC05') -eq 'HO-R1-PC05-6c8744') (Get-OrbitZabbixHostName -DeviceKey $kU -ComputerName 'HO-R1-PC05')
Emit 'unique name: odd characters dropped, at most 128' (((Get-OrbitZabbixHostName -DeviceKey $kU -ComputerName 'PC #1/A') -eq 'PC1A-6c8744') -and ((Get-OrbitZabbixHostName -DeviceKey $kU -ComputerName ('X' * 200)).Length -le 128))
$uConf = "ServerActive=orbit:10051`r`nHostname=HO-R1-PC05-6c8744`r`nHostMetadata=orbit;pc;key=$kU`r`n"
$moved = Set-OrbitConfHostname -Text $uConf -DeviceKey 'K-NEW' -ComputerName 'HO-R1-PC05'
Emit 'unique name: a new key gets a new Hostname line, the rest stays' (($moved -match '(?m)^Hostname=HO-R1-PC05-[0-9a-f]{6}\r?$') -and ($moved -notmatch '6c8744') -and ($moved -match 'HostMetadata=orbit;pc;key='))
Emit 'unique name: an older conf (HostnameItem) is left as it is' ((Set-OrbitConfHostname -Text $conf -DeviceKey 'K-NEW') -eq $conf)
$uPath = Join-Path $Root 'unique.conf'
[IO.File]::WriteAllText($uPath, $uConf)
Emit 'vouch: the conf carries this PC''s own suffix' ((Test-OrbitUniqueHostname -ConfPath $uPath -DeviceKey $kU) -and -not (Test-OrbitUniqueHostname -ConfPath $uPath -DeviceKey 'K-OTHER'))
[IO.File]::WriteAllText($uPath, $conf)
Emit 'vouch: never for an older conf or a missing file' (-not (Test-OrbitUniqueHostname -ConfPath $uPath -DeviceKey $kU) -and -not (Test-OrbitUniqueHostname -ConfPath (Join-Path $Root 'none.conf') -DeviceKey $kU))

$idFile = Join-Path $pd 'update-id.txt'
[IO.File]::WriteAllText($idFile, ('ab' * 32))
Reset-OrbitUpdateIdentity -DataDir $pd
$id1 = [IO.File]::ReadAllText($idFile)
Emit 'new update identity: 64 hex digits, not the copied one' (($id1 -match '^[0-9a-f]{64}$') -and ($id1 -ne ('ab' * 32)))

# MeshCentral: a fake agent; the registry root is a temp HKCU key; the service restart is counted, never done.
$script:OrbitMeshRegistryRoot = $RegKey
$script:MeshRestarts = 0; $script:MeshSwitch = 0; $script:FakeMesh = $null
function Get-OrbitMeshAgent { return $script:FakeMesh }
function Invoke-OrbitMeshResetSwitch { param([string]$Exe) $script:MeshSwitch++; return 0 }
function Restart-OrbitMeshService { param([string]$Name) $script:MeshRestarts++ }
Emit 'MeshCentral reset: no agent installed, nothing done' (((Reset-OrbitMeshIdentity) -eq 'not_installed') -and $script:MeshRestarts -eq 0)
$script:FakeMesh = [pscustomobject]@{ Service = 'Mesh Agent'; Exe = 'C:\nowhere\MeshAgent.exe' }
$r = Reset-OrbitMeshIdentity
$flag = (Get-ItemProperty -LiteralPath (Join-Path $RegKey 'Mesh Agent') -Name ResetNodeId).ResetNodeId
Emit 'MeshCentral reset: -resetnodeid, ResetNodeId=1 (DWORD), service restarted' (($r -eq 'reset') -and $script:MeshSwitch -eq 1 -and $flag -eq 1 -and $script:MeshRestarts -eq 1) "$r flag=$flag"
function Restart-OrbitMeshService { param([string]$Name) throw 'access denied' }
Emit 'MeshCentral reset: a failure is reported, never thrown' ((Reset-OrbitMeshIdentity) -like 'failed*')
function Restart-OrbitMeshService { param([string]$Name) $script:MeshRestarts++ }

# The whole repair, the way the updater calls it.
$confPath = Join-Path $Root 'zabbix_agent2.conf'
[IO.File]::WriteAllText($confPath, $conf)
[IO.File]::WriteAllText((Join-Path $pd 'installed.json'), (ConvertTo-Json -Compress -InputObject ([ordered]@{ version = '0.2.6'; device_key = $k02; host_metadata = "orbit;pc;key=$k02"; dashboard = 'https://orbit:8443' })))
[IO.File]::WriteAllText($idFile, ('ab' * 32))
$script:Logs = New-Object System.Collections.Generic.List[string]; $script:ZbxRestarts = 0
$sum = Invoke-OrbitCopyHeal -DataDir $pd -OldKey $k02 -NewKey $lab04.DeviceKey -ConfPath $confPath -Log { param($m, $l) $script:Logs.Add("$l $m") } -RestartZabbix { $script:ZbxRestarts++ }
$st = [IO.File]::ReadAllText((Join-Path $pd 'installed.json')) | ConvertFrom-Json
Emit 'repair: installed.json has this PC''s key, copied_from, the new HostMetadata' (($st.device_key -eq $lab04.DeviceKey) -and ($st.copied_from -eq $k02) -and $st.copied_at -and $st.identity_renewed_at -and ($st.host_metadata -eq "orbit;pc;key=$($lab04.DeviceKey)") -and ($st.dashboard -eq 'https://orbit:8443'))
Emit 'repair: zabbix_agent2.conf key changed, Zabbix agent restarted once' (([IO.File]::ReadAllText($confPath) -match "key=$($lab04.DeviceKey)") -and $script:ZbxRestarts -eq 1 -and $sum.Conf -like 'changed*')
Emit 'repair: new update identity, MeshCentral node id reset' ((([IO.File]::ReadAllText($idFile)) -ne ('ab' * 32)) -and $sum.Mesh -eq 'reset')
Emit 'repair: log line "This PC is a copy of <key>: new Orbit identity made"' (@($script:Logs | Where-Object { $_ -like "*This PC is a copy of $($k02): new Orbit identity made*" }).Count -eq 1) ($script:Logs -join ' / ')

# ---- 3. updater
$script:FakeFacts = $lab04
function Get-OrbitIdentityFacts { return $script:FakeFacts }
function Get-OrbitZabbixConfPath { return $confPath }
function Restart-OrbitCopyZabbix { $script:ZbxRestarts++ }
[IO.File]::WriteAllText((Join-Path $pd 'installed.json'), (ConvertTo-Json -Compress -InputObject ([ordered]@{ version = '0.2.6'; device_key = $k02; host_metadata = "orbit;pc;key=$k02"; dashboard = 'https://orbit:8443' })))
[IO.File]::WriteAllText($confPath, $conf)
[IO.File]::WriteAllText($idFile, ('ab' * 32))
$script:Installed = Read-OrbitInstalledState -DataDir $pd
$script:DeviceKey = $k02
Emit 'updater: with test folders the repair never runs unless the test allows it' (((Invoke-OrbitUpdaterCopyCheck) -eq $false) -and ([IO.File]::ReadAllText($idFile) -eq ('ab' * 32)))
$script:CopyHealInTests = $true
$script:ZbxRestarts = 0; $script:MeshRestarts = 0
$did = Invoke-OrbitUpdaterCopyCheck
Emit 'updater: the key check repairs a copy (new key, new identity, conf, Mesh)' ($did -and ($script:DeviceKey -eq $lab04.DeviceKey) -and ([IO.File]::ReadAllText($idFile) -ne ('ab' * 32)) -and $script:ZbxRestarts -eq 1 -and $script:MeshRestarts -eq 1 -and ([string]$script:Installed.copied_from -eq $k02))
$id2 = [IO.File]::ReadAllText($idFile)
Emit 'updater: the next check finds its own key, nothing more is done' (((Invoke-OrbitUpdaterCopyCheck) -eq $false) -and ([IO.File]::ReadAllText($idFile) -eq $id2) -and $script:MeshRestarts -eq 1)
$did = Invoke-OrbitUpdaterCopyCheck -ServerRefused
Emit 'updater: 409 identity_in_use renews the identity (key and copied_from kept)' ($did -and ([IO.File]::ReadAllText($idFile) -ne $id2) -and ($script:DeviceKey -eq $lab04.DeviceKey) -and ([string]$script:Installed.copied_from -eq $k02) -and $script:MeshRestarts -eq 2)
$res = [pscustomobject]@{ Body = [Text.Encoding]::UTF8.GetBytes('{"detail":"x","code":"identity_in_use"}') }
Emit 'updater: reads the error code of a 409' ((Get-OrbitErrorCode $res) -eq 'identity_in_use')
Emit 'updater: Read-OrbitUpdateId sets the header from the new file' (((Read-OrbitUpdateId) -eq ("Orbit-Agent " + [IO.File]::ReadAllText($idFile).Trim())))
$script:FakeFacts = $lab02
$script:Installed = [pscustomobject]@{ device_key = $k02 }
Emit 'updater: the original PC is never touched' (((Invoke-OrbitUpdaterCopyCheck) -eq $false))
'@
$r = Invoke-Unit $unit @($Agent, $Root, $RegKey)
if ($r.Code -ne 0 -or $r.Seen -lt 30) { Add-Result 'function checks ran to the end' $false "exit $($r.Code), $($r.Seen) results" }

# ---------------------------------------------------------------- 4. inventory.ps1 for real (read-only)
try {
    $inv = Join-Path $Agent 'collectors\inventory.ps1'
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $data = Join-Path $Root 'inv'
    New-Item -ItemType Directory -Path $data -Force | Out-Null
    $oldData = $env:ORBIT_DATA_DIR; $env:ORBIT_DATA_DIR = $data
    try {
        $run = { $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'; try { (@(& $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $inv 2>$null) -join "`n") | ConvertFrom-Json } finally { $ErrorActionPreference = $old } }
        $j = & $run
        Add-Result 'inventory: no installed.json -> copied_from empty' (($null -eq $j.copied_from) -and ($j.identity_renewed -eq $false) -and [bool]$j.device_key) "key $($j.device_key)"
        $own = [string]$j.device_key
        [IO.File]::WriteAllText((Join-Path $data 'installed.json'), (ConvertTo-Json -Compress -InputObject ([ordered]@{ device_key = 'A1B2C3D4-0000-1111-2222-333344445555'; host_metadata = 'orbit;pc;key=A1B2C3D4-0000-1111-2222-333344445555' })))
        $j = & $run
        Add-Result 'inventory: installed with another PC''s key -> copied_from = that key' (($j.copied_from -eq 'A1B2C3D4-0000-1111-2222-333344445555') -and ($j.identity_renewed -eq $false) -and ($j.device_key -eq $own))
        [IO.File]::WriteAllText((Join-Path $data 'installed.json'), (ConvertTo-Json -Compress -InputObject ([ordered]@{ device_key = $own; copied_from = 'A1B2C3D4-0000-1111-2222-333344445555' })))
        $j = & $run
        Add-Result 'inventory: after the repair -> copied_from kept, identity_renewed' (($j.copied_from -eq 'A1B2C3D4-0000-1111-2222-333344445555') -and ($j.identity_renewed -eq $true))
        [IO.File]::WriteAllText((Join-Path $data 'installed.json'), (ConvertTo-Json -Compress -InputObject ([ordered]@{ device_key = $own.ToLowerInvariant() })))
        $j = & $run
        Add-Result 'inventory: this PC''s own key (another spelling) -> nothing' (($null -eq $j.copied_from) -and ($j.identity_renewed -eq $false))
    } finally { $env:ORBIT_DATA_DIR = $oldData }
} catch { Add-Result 'inventory run' $false $_.Exception.Message }

# ---------------------------------------------------------------- 5. installer
$unit2 = @'
param($Installer)
$ErrorActionPreference = 'Stop'
. $Installer
function Emit([string]$n, [bool]$ok, [string]$d = '') { '{0}|{1}|{2}' -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $n, $d }
$missing = @('Reset-OrbitUpdateIdentity', 'Reset-OrbitMeshIdentity', 'Invoke-OrbitIdentityCheckStep', 'Invoke-OrbitCopyMeshStep', 'Get-DeviceKey') |
    Where-Object { -not (Get-Command $_ -CommandType Function -ErrorAction SilentlyContinue) }
Emit 'installer: loads CopyGuard and has its copy steps' (@($missing).Count -eq 0) ($missing -join ', ')
Emit 'installer: nothing marked as copied when only dot-sourced' ($null -eq $script:CopiedFrom)
'@
$r = Invoke-Unit $unit2 @((Join-Path $Agent 'installer\Install-Orbit.ps1'))
if ($r.Code -ne 0 -or $r.Seen -lt 2) { Add-Result 'installer checks ran to the end' $false "exit $($r.Code), $($r.Seen) results" }

Remove-Item -LiteralPath $RegKey -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
