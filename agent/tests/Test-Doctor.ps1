#Requires -Version 5.1
<#
.SYNOPSIS
    Tests Orbit Doctor (agent 0.7.3, doctor\Orbit-Doctor.ps1 + OrbitDoctor.Common.ps1) and its helpers
    (updater\OrbitTasks.ps1, updater\OrbitHosts.ps1, collectors\doctor.ps1) offline. No admin rights.

.DESCRIPTION
    Everything happens in a new %TEMP% folder (deleted afterwards; -Keep keeps it): a fake Program Files\Orbit with this
    repo's agent files, a fake ProgramData\Orbit, a throw-away RSA-3072 update key and root CA (made in memory, never in a
    certificate store), and a signed local copy (cache\<version>) built the way New-OrbitAgentPackage.ps1 builds one.
    The checks run in child PowerShell processes that load Orbit-Doctor.ps1 with -NoRun and these test folders; every
    service, task, network, clock and remote-control call goes to a stand-in. Nothing on this PC is changed.
    For each check: detect, repair, back-off, "never while an install runs", "a service a person disabled is only
    reported", and the market-hours wait.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File agent\tests\Test-Doctor.ps1
#>
[CmdletBinding()]
param([switch]$Keep, [switch]$Inner, [string]$Root, [string]$Scenario)

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

function Write-T([string]$Name, [bool]$Ok, [string]$Detail = '') {
    Write-Output ('{0}|{1}|{2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, ([string]$Detail -replace '[\r\n|]+', ' '))
}

if ($Inner) {
    # ==================================================================== inside a child process
    $fx = [IO.File]::ReadAllText((Join-Path $Root 'fixture.json')) | ConvertFrom-Json
    $pf = [string]$fx.pf; $pd = [string]$fx.pd; $hostsPath = [string]$fx.hosts
    if ($Scenario -eq 'engine') {
        # The installed updater files differ from the signed copy: the run uses the local copy and the files check heals.
        $sg = Join-Path $pf 'updater\ServiceGuard.ps1'
        Add-Content -LiteralPath $sg -Value '# changed after install'
    }
    . (Join-Path $Agent 'doctor\Orbit-Doctor.ps1') -NoRun -ProgramDir $pf -DataDir $pd -HostsFile $hostsPath

    # ---------------------------------------------------------------- stand-ins (after the load: they win)
    $script:Calls = New-Object System.Collections.Generic.List[string]
    $script:Svc = @{}
    function New-Svc([string]$Name, [string]$Status, [string]$Start, [string]$Display, [string]$Image = '') {
        $script:Svc[$Name] = @{ Name = $Name; Exists = $true; Status = $Status; StartType = $Start; Display = $Display; Image = $Image }
    }
    function Get-OrbitServiceState { param([string]$Name)
        if ($script:Svc.ContainsKey($Name)) { return $script:Svc[$Name].Clone() }
        return @{ Name = $Name; Exists = $false; Status = $null; StartType = $null; Display = $null; Image = $null }
    }
    function Invoke-OrbitSc { param([string[]]$ArgList)
        $script:Calls.Add('sc ' + ($ArgList -join ' '))
        if ($ArgList[0] -eq 'config' -and $ArgList[2] -eq 'start=' -and $script:Svc.ContainsKey($ArgList[1])) { $script:Svc[$ArgList[1]].StartType = $ArgList[3] }
        return @{ Code = 0; Out = '[SC] SUCCESS' }
    }
    function Start-OrbitService { param([string]$Name, [int]$Seconds = 30)
        $script:Calls.Add("start $Name")
        if (-not $script:Svc.ContainsKey($Name) -or $script:Svc[$Name].StartType -eq 'disabled') { return $false }
        $script:Svc[$Name].Status = 'Running'; return $true
    }
    function Start-OrbitServiceGuarded { param([string]$Name, [int]$Seconds = 30)
        $script:Calls.Add("guardstart $Name"); $script:Svc[$Name].Status = 'Running'; return 'started'
    }
    $script:Changes = @{}
    function Get-DoctorServiceChanges { param([string]$Display) if ($script:Changes.ContainsKey($Display)) { return @($script:Changes[$Display]) } return @() }
    function Resolve-OrbitAccount { param([string]$Sid) if ($Sid) { return 'OFFICE\amit' } return $null }
    $script:Answers = @{}
    $script:ServerDate = $null
    function Test-DoctorOrbitAt { param([string]$Ip, [int]$Port)
        $script:Calls.Add("probe $Ip")
        if ($script:Answers.ContainsKey($Ip)) { return @{ Ok = $true; Date = $script:ServerDate; Error = $null } }
        return @{ Ok = $false; Date = $null; Error = 'no answer' }
    }
    $script:Tasks = @{}
    function Get-OrbitTaskInfo { param([string]$Name)
        if ($script:Tasks.ContainsKey($Name)) { return $script:Tasks[$Name].Clone() }
        return @{ Exists = $false; Enabled = $false; State = 'missing'; LastResult = $null; LastRunUtc = $null; Xml = $null; Sddl = $null }
    }
    $script:RegisterThrows = $false
    function Register-OrbitTaskXml { param([string]$Name, [string]$Xml)
        if ($script:RegisterThrows) { throw 'Access is denied' }
        $script:Calls.Add("register $Name")
        $script:Tasks[$Name] = @{ Exists = $true; Enabled = $true; State = 'ready'; LastResult = 267011; LastRunUtc = $null; Xml = $Xml; Sddl = 'O:BAG:SYD:(A;;FA;;;SY)' }
    }
    function Set-OrbitTaskEnabled { param([string]$Name, [bool]$Enabled = $true) $script:Calls.Add("enable $Name"); $script:Tasks[$Name].Enabled = $Enabled }
    function Set-OrbitTaskSddl { param([string]$Name, [string]$Sddl) $script:Calls.Add("sddl $Name $Sddl") }
    function Start-OrbitTaskNow { param([string]$Name) $script:Calls.Add("run $Name"); $script:Tasks[$Name].State = 'running' }
    $script:Mesh = [ordered]@{ State = 'running'; StartType = 'auto'; Exe = (Join-Path $Root 'mesh\MeshAgent.exe') }
    function Get-OrbitMeshServiceInfo { param([string]$Name) return $script:Mesh }
    $script:MeshRuns = $true
    function Install-OrbitMeshAgentExe { param([string]$Exe) $script:Calls.Add("meshinstall $Exe"); if ($script:MeshRuns) { $script:Mesh.State = 'running' }; return 0 }
    function Wait-OrbitMeshAgentRunning { param([int]$Seconds = 60) return [ordered]@{ Running = ($script:Mesh.State -eq 'running'); NodeId = $null } }
    function Set-OrbitMeshNames { param([scriptblock]$Log, [string]$ServerHost) $script:Calls.Add('meshnames'); return 'set' }
    $script:Connected = $true
    function Test-DoctorMeshConnected { param($Msh) return $script:Connected }
    function Restart-OrbitRemoteService { $script:Calls.Add('meshrestart'); return $true }
    function Restart-OrbitZabbixService { $script:Calls.Add('zbxrestart'); return $true }
    $script:Resync = @{ Code = 0; Out = 'The command completed successfully.' }
    function Invoke-DoctorTimeResync { $script:Calls.Add('w32tm'); return $script:Resync }
    $script:Ist = [datetime]'2026-10-21T10:00:00'   # a Wednesday, 10:00 IST
    function Get-DoctorIstNow { return $script:Ist }
    $script:AgentBusy = $false
    function Test-OrbitAgentBusy { return $script:AgentBusy }
    $script:WmiOk = $true
    function Test-OrbitWmiResponds { return $script:WmiOk }
    function Stop-OrbitWmiProvider { $script:Calls.Add('wmistop'); return 2 }

    function Reset-Doc {
        $script:Calls.Clear()
        $script:DoctorState = New-DoctorState
        $script:DoctorCtx = New-DoctorContext
        Update-DoctorTrust
    }
    function Get-Queue { try { return @(([IO.File]::ReadAllText((Join-Path $pd 'watchdog.json')) | ConvertFrom-Json).queue) } catch { return @() } }
    function Clear-Queue { Remove-Item -LiteralPath (Join-Path $pd 'watchdog.json') -Force -ErrorAction SilentlyContinue }
    function Get-Hash([string]$Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
    function Set-PolicyState([object]$Allowed, [int]$AgeMinutes = 1, [int]$Skew = 0) {
        New-Item -ItemType Directory -Path (Join-Path $pd 'policy') -Force | Out-Null
        $o = [ordered]@{ fetched_at = [datetime]::UtcNow.AddMinutes(-$AgeMinutes).ToString('yyyy-MM-ddTHH:mm:ssZ'); stricter_allowed = $Allowed; clock_skew_seconds = $Skew }
        [IO.File]::WriteAllText((Join-Path $pd 'policy\state.json'), (ConvertTo-Json $o -Compress))
    }
    function Remove-PolicyState { Remove-Item -LiteralPath (Join-Path $pd 'policy\state.json') -Force -ErrorAction SilentlyContinue }

    Import-OrbitType -Name 'OrbitAgent.UpdateHttp' -Source $script:HelperSource

    if ($Scenario -eq 'engine') {
        Write-T 'engine: the installed updater file differs from the signed copy -> this run uses the verified local copy' (
            $script:DoctorEngine.From -match 'local copy of 9\.1\.0' -and @($script:DoctorEngine.Replaced) -contains 'updater/ServiceGuard.ps1' -and
            (Test-Path (Join-Path $pd 'update\doctor-engine\updater\ServiceGuard.ps1'))) "$($script:DoctorEngine.From) / $(@($script:DoctorEngine.Replaced) -join ',')"
        Reset-Doc
        $r = Invoke-DoctorCheckFiles
        $want = [string]($fx.hashes.PSObject.Properties['updater/serviceguard.ps1'].Value)
        Write-T 'engine: the files check puts the installed copy right from the local copy' ($r.Status -eq 'repaired' -and (Get-Hash (Join-Path $pf 'updater\ServiceGuard.ps1')) -eq $want -and $r.Detail -match 'ServiceGuard') "$($r.Status) $($r.Detail)"
        return
    }

    Write-T 'engine: the installed files match the signed copy -> they are used' ($script:DoctorEngine.From -match 'installed files \(they match 9\.1\.0\)') $script:DoctorEngine.From
    Write-T 'test folders: the safe stand-ins are in place before the test ones' ($script:DoctorTestFolders -eq $true)

    # ---------------------------------------------------------------- a. data files
    Reset-Doc
    $r = Invoke-DoctorCheckData
    Write-T 'data: healthy -> ok, .bak copies made (installed.json, update-id.txt, the key, the CA)' ($r.Status -eq 'ok' -and
        (Test-Path (Join-Path $pd 'installed.json.bak')) -and (Test-Path (Join-Path $pd 'update-id.txt.bak')) -and
        (Test-Path (Join-Path $pd 'doctor\backup\update-pubkey.txt')) -and (Test-Path (Join-Path $pd 'doctor\backup\orbit-root-ca.crt'))) "$($r.Status) $($r.Detail)"
    $instText = [IO.File]::ReadAllText((Join-Path $pd 'installed.json'))
    [IO.File]::WriteAllText((Join-Path $pd 'installed.json'), '{"version": "9.1.0", broken')
    Remove-Item -LiteralPath (Join-Path $pd 'update-id.txt') -Force
    Reset-Doc
    $r = Invoke-DoctorCheckData
    Write-T 'data: a damaged installed.json and a deleted update-id.txt come back from their .bak copies' ($r.Status -eq 'repaired' -and
        [IO.File]::ReadAllText((Join-Path $pd 'installed.json')) -eq $instText -and ([IO.File]::ReadAllText((Join-Path $pd 'update-id.txt'))).Trim() -eq [string]$fx.update_id) "$($r.Status) $($r.Detail)"
    [IO.File]::WriteAllText((Join-Path $pf 'orbit-root-ca.crt'), 'not a certificate')
    Remove-Item -LiteralPath (Join-Path $pd 'doctor\backup\orbit-root-ca.crt') -Force
    Reset-Doc
    $r = Invoke-DoctorCheckData
    Write-T 'data: a damaged pinned CA without a backup comes back from the verified local copy (thumbprint checked)' ($r.Status -eq 'repaired' -and $r.Detail -match 'local copy' -and
        (New-Object Security.Cryptography.X509Certificates.X509Certificate2 (Join-Path $pf 'orbit-root-ca.crt')).Thumbprint -eq [string]$fx.thumb) "$($r.Status) $($r.Detail)"
    [IO.File]::WriteAllText((Join-Path $pd 'installed.json'), 'x'); [IO.File]::WriteAllText((Join-Path $pd 'installed.json.bak'), 'y')
    Reset-Doc
    $t0 = [datetime]::UtcNow
    $r = Invoke-DoctorCheckData
    Set-DoctorOutcome -Check 'data' -Result $r -NowUtc $t0
    $next = ConvertTo-OrbitUtc $script:DoctorState.checks['data'].next_at
    Write-T 'data: installed.json and its .bak both damaged -> failed, back-off 15 minutes' ($r.Status -eq 'failed' -and $r.Detail -match 'no good copy' -and [int]($next - $t0).TotalMinutes -eq 15) "$($r.Status) $($next)"
    [IO.File]::WriteAllText((Join-Path $pd 'installed.json'), $instText); [IO.File]::WriteAllText((Join-Path $pd 'installed.json.bak'), $instText)

    # ---------------------------------------------------------------- back-off steps
    Reset-Doc
    $t0 = [datetime]::UtcNow
    $waits = @()
    for ($i = 1; $i -le 5; $i++) {
        Set-DoctorOutcome -Check 'hosts' -Result (New-DoctorResult 'failed' 'x') -NowUtc $t0
        $waits += [int]((ConvertTo-OrbitUtc $script:DoctorState.checks['hosts'].next_at) - $t0).TotalMinutes
    }
    $inBack = Test-DoctorBackoff -Check 'hosts' -NowUtc $t0.AddMinutes(10)
    Set-DoctorOutcome -Check 'hosts' -Result (New-DoctorResult 'repaired' 'fixed') -NowUtc $t0
    Write-T 'back-off: 15 min, 1 h, 4 h, then 24 h; a repair ends it' (($waits -join ',') -eq '15,60,240,1440,1440' -and $inBack -and -not (Test-DoctorBackoff -Check 'hosts' -NowUtc $t0.AddMinutes(10))) ($waits -join ',')
    Set-DoctorOutcome -Check 'files' -Result (New-DoctorResult 'failed' 'x') -NowUtc ([datetime]::UtcNow)
    $res = Invoke-DoctorChecks -Only @('files')
    Write-T 'back-off: a check that waits is skipped by the run (listed as backoff)' ($res['files'] -eq 'backoff') "$($res['files'])"

    # ---------------------------------------------------------------- b. program files
    Reset-Doc
    $r = Invoke-DoctorCheckFiles
    Write-T 'files: everything matches the signed manifest -> ok' ($r.Status -eq 'ok') "$($r.Status) $($r.Detail)"
    Remove-Item -LiteralPath (Join-Path $pf 'collectors\ips.ps1') -Force
    Add-Content -LiteralPath (Join-Path $pf 'helper\OrbitSessionHelper.ps1') -Value '# changed'
    $r = Invoke-DoctorCheckFiles
    Write-T 'files: a missing and a changed file come back from the verified local copy' ($r.Status -eq 'repaired' -and
        (Get-Hash (Join-Path $pf 'collectors\ips.ps1')) -eq [string]$fx.hashes.'collectors/ips.ps1' -and
        (Get-Hash (Join-Path $pf 'helper\OrbitSessionHelper.ps1')) -eq [string]$fx.hashes.'helper/orbitsessionhelper.ps1' -and
        -not (Test-Path (Join-Path $pd 'update\doctor-9.1.0'))) "$($r.Status) $($r.Detail)"
    $zip = Join-Path $pd 'cache\9.1.0\orbit-agent-9.1.0.zip'
    $zipBytes = [IO.File]::ReadAllBytes($zip)
    $bad = [byte[]]$zipBytes.Clone(); $bad[100] = $bad[100] -bxor 0xFF
    [IO.File]::WriteAllBytes($zip, $bad)
    Remove-Item -LiteralPath (Join-Path $pf 'collectors\ips.ps1') -Force
    $r = Invoke-DoctorCheckFiles
    Write-T 'files: a local copy that does not match its signature is never used and is removed (the updater fetches it again)' ($r.Status -eq 'failed' -and
        -not (Test-Path (Join-Path $pd 'cache\9.1.0')) -and -not (Test-Path (Join-Path $pf 'collectors\ips.ps1'))) "$($r.Status) $($r.Detail)"
    $r = Invoke-DoctorCheckFiles
    Write-T 'files: no local copy of the installed version yet -> skipped' ($r.Status -eq 'skipped' -and $r.Detail -match 'no local copy') "$($r.Status) $($r.Detail)"
    Copy-Item -LiteralPath (Join-Path $Root 'cache-9.1.0') -Destination (Join-Path $pd 'cache\9.1.0') -Recurse
    [void](Invoke-DoctorCheckFiles)

    # ---------------------------------------------------------------- c. the hosts line
    $other = "127.0.0.1`tlocalhost`r`n10.1.1.1`tprinter # office printer"
    [IO.File]::WriteAllText($hostsPath, "$other`r`n127.0.0.2`torbit mesh.orbit zabbix.orbit n8n.orbit`t# orbit-agent (added by the Orbit installer)`r`n")
    Reset-Doc; $script:Answers = @{ '127.0.0.2' = $true }
    $r = Invoke-DoctorCheckHosts
    Write-T 'hosts: the line points at an address that answers as Orbit -> ok' ($r.Status -eq 'ok' -and $script:DoctorCtx.OrbitReachable -eq $true) "$($r.Status) $($r.Detail)"
    [IO.File]::WriteAllText($hostsPath, "$other`r`n")
    Reset-Doc
    $r = Invoke-DoctorCheckHosts
    $txt = [IO.File]::ReadAllText($hostsPath)
    Write-T 'hosts: a missing line comes back for the installed address that answers; other lines stay' ($r.Status -eq 'repaired' -and
        (Get-OrbitHostsIp -HostsFile $hostsPath) -eq '127.0.0.2' -and $txt -match 'office printer' -and $txt -match 'localhost') "$($r.Status) $($r.Detail)"
    [IO.File]::WriteAllText($hostsPath, "$other`r`n10.9.9.9`torbit mesh.orbit zabbix.orbit n8n.orbit`t# orbit-agent (old)`r`n")
    Reset-Doc; $script:Answers = @{ '192.168.72.67' = $true }
    $r = Invoke-DoctorCheckHosts
    Write-T 'hosts: the line points at a dead address -> moved to the office address that answers' ($r.Status -eq 'repaired' -and (Get-OrbitHostsIp -HostsFile $hostsPath) -eq '192.168.72.67') "$($r.Status) $($r.Detail)"
    Reset-Doc; $script:Answers = @{}
    $before = [IO.File]::ReadAllText($hostsPath)
    $r = Invoke-DoctorCheckHosts
    Write-T 'hosts: nothing answers -> failed (back-off), the line is left as it is' ($r.Status -eq 'failed' -and [IO.File]::ReadAllText($hostsPath) -eq $before -and $script:DoctorCtx.OrbitReachable -eq $false) "$($r.Status) $($r.Detail)"
    [IO.File]::WriteAllText($hostsPath, "$other`r`n")
    Reset-Doc
    $r = Invoke-DoctorCheckHosts
    Write-T 'hosts: nothing answers and the line is missing -> it points at the installed address again' ($r.Status -eq 'repaired' -and (Get-OrbitHostsIp -HostsFile $hostsPath) -eq '127.0.0.2') "$($r.Status) $($r.Detail)"
    $door = [IO.File]::Open((Join-Path $pd 'door.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try { Reset-Doc; $script:Answers = @{}; $script:Calls.Clear(); $r = Invoke-DoctorCheckHosts } finally { $door.Dispose() }
    Write-T 'hosts: while the outside door runs (door.lock) the line is the door''s -> skipped, nothing probed' ($r.Status -eq 'skipped' -and $script:Calls.Count -eq 0) "$($r.Status)"
    $inst = [IO.File]::ReadAllText((Join-Path $pd 'installed.json')) | ConvertFrom-Json
    $inst | Add-Member -NotePropertyName public_ip -NotePropertyValue '203.0.113.7' -Force
    [IO.File]::WriteAllText((Join-Path $pd 'installed.json'), (ConvertTo-Json $inst -Compress))
    [IO.File]::WriteAllText($hostsPath, "127.0.0.1`torbit mesh.orbit zabbix.orbit n8n.orbit`t# orbit-agent (Orbit door to 203.0.113.7)`r`n")
    Reset-Doc
    $r = Invoke-DoctorCheckHosts
    Write-T 'hosts: the names on 127.0.0.1 on a PC with a public address -> left to Orbit Door' ($r.Status -eq 'skipped' -and (Get-OrbitHostsIp -HostsFile $hostsPath) -eq '127.0.0.1') "$($r.Status)"
    [IO.File]::WriteAllText((Join-Path $pd 'installed.json'), $instText)

    # ---------------------------------------------------------------- d. tasks
    Reset-Doc
    $r = Invoke-DoctorCheckTasks
    Write-T 'tasks: no saved copies yet -> skipped' ($r.Status -eq 'skipped') "$($r.Status)"
    $script:Tasks = @{
        'Orbit Live' = @{ Exists = $true; Enabled = $true; State = 'running'; LastResult = 0; LastRunUtc = $null; Xml = '<?xml version="1.0"?><Task><Actions><Exec><Command>live</Command></Exec></Actions></Task>'; Sddl = 'O:BAG:SYD:(A;;FA;;;SY)' }
        'Orbit Agent Update' = @{ Exists = $true; Enabled = $true; State = 'ready'; LastResult = 0; LastRunUtc = $null; Xml = '<?xml version="1.0"?><Task><Actions><Exec><Command>upd</Command></Exec></Actions></Task>'; Sddl = 'O:BAG:SYD:(A;;FA;;;SY)(A;;GRGX;;;BU)' }
        'Orbit Policy' = @{ Exists = $true; Enabled = $true; State = 'ready'; LastResult = 0; LastRunUtc = $null; Xml = '<?xml version="1.0"?><Task><Actions><Exec><Command>pol</Command></Exec></Actions></Task>'; Sddl = $null }
    }
    $n = Save-OrbitTaskBackups -DataDir $pd
    Write-T 'tasks: the installer''s backups: XML and security descriptor of every Orbit task that exists' ($n -eq 3 -and (Test-Path (Join-Path $pd 'doctor\tasks\Orbit Agent Update.sddl')) -and
        @(Get-OrbitTaskBackupNames -DataDir $pd).Count -eq 3) "$n"
    Reset-Doc
    $r = Invoke-DoctorCheckTasks
    Write-T 'tasks: all there and enabled -> ok' ($r.Status -eq 'ok') "$($r.Status) $($r.Detail)"
    $script:Tasks.Remove('Orbit Agent Update'); $script:Tasks['Orbit Policy'].Enabled = $false
    Reset-Doc
    $r = Invoke-DoctorCheckTasks
    Write-T 'tasks: a deleted task is re-created from its saved XML (with its security descriptor), a disabled one turned on' ($r.Status -eq 'repaired' -and
        $script:Calls -contains 'register Orbit Agent Update' -and $script:Calls -contains 'sddl Orbit Agent Update O:BAG:SYD:(A;;FA;;;SY)(A;;GRGX;;;BU)' -and
        $script:Calls -contains 'enable Orbit Policy' -and $script:Tasks['Orbit Agent Update'].Xml -match 'upd') "$($r.Status) $($r.Detail)"
    $script:Tasks.Remove('Orbit Live'); $script:RegisterThrows = $true
    Reset-Doc
    $r = Invoke-DoctorCheckTasks
    $script:RegisterThrows = $false
    Write-T 'tasks: a task that can''t be re-created -> failed (back-off)' ($r.Status -eq 'failed' -and $r.Detail -match 'Orbit Live') "$($r.Status) $($r.Detail)"

    # ---------------------------------------------------------------- e. the monitoring service
    $zdir = Join-Path $Root 'zbx'
    New-Item -ItemType Directory -Path $zdir -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $zdir 'OrbitMonitor.exe'), 'zabbix copy'); [IO.File]::WriteAllText((Join-Path $zdir 'zabbix_agent2.exe'), 'zabbix')
    $monImage = '"{0}\OrbitMonitor.exe" -c "{0}\zabbix_agent2.conf" -f=false' -f $zdir
    $legImage = '"{0}\zabbix_agent2.exe" -c "{0}\zabbix_agent2.conf" -f=false' -f $zdir
    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Running' 'auto' 'Orbit Monitor' $monImage
    Reset-Doc
    $r = Invoke-DoctorCheckMonitor
    Write-T 'monitor: OrbitMonitor runs -> ok' ($r.Status -eq 'ok') "$($r.Status)"
    # WIN-LPVG9A2P1IB: both left disabled by a rename that was cut off.
    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Stopped' 'disabled' 'Orbit Monitor' $monImage; New-Svc 'Zabbix Agent 2' 'Stopped' 'disabled' 'Zabbix Agent 2' $legImage
    $script:Changes = @{ 'Orbit Monitor' = @(@{ TimeUtc = [datetime]::UtcNow.AddHours(-30); Sid = 'S-1-5-18'; To = 'disabled' }); 'Zabbix Agent 2' = @(@{ TimeUtc = [datetime]::UtcNow.AddHours(-30); Sid = 'S-1-5-18'; To = 'disabled' }) }
    Clear-Queue; Reset-Doc
    $r = Invoke-DoctorCheckMonitor
    [void](Invoke-DoctorChecks -Only @('tasks'))   # queues the run's events (none from tasks; the monitor one is in the context)
    $q = @(Get-Queue)
    Write-T 'monitor: both services left disabled by Orbit (7040 as SYSTEM) -> OrbitMonitor turned on and started, the other stays off' ($r.Status -eq 'repaired' -and
        $script:Svc['OrbitMonitor'].StartType -eq 'auto' -and $script:Svc['OrbitMonitor'].Status -eq 'Running' -and $script:Svc['Zabbix Agent 2'].StartType -eq 'disabled' -and
        $script:Calls -contains 'sc config OrbitMonitor start= auto') "$($r.Status) $($r.Detail) | $($script:Calls -join ';')"
    Write-T 'monitor: the repair goes to Orbit as a known watchdog event (service_restarted, monitor)' ($q.Count -ge 1 -and [string]$q[-1].kind -eq 'service_restarted' -and [string]$q[-1].what -eq 'monitor' -and [string]$q[-1].detail -match '^Orbit Doctor:') "$($q.Count)"
    $wd = Read-OrbitWatchdogState -DataDir $pd
    Write-T 'monitor: Orbit''s own start-type change is noted, so the watchdog never reports it as someone else''s' (@($wd.Own | Where-Object { $_.display -eq 'Orbit Monitor' }).Count -ge 1)
    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Stopped' 'disabled' 'Orbit Monitor' $monImage
    $script:Changes = @{ 'Orbit Monitor' = @(@{ TimeUtc = [datetime]::UtcNow.AddHours(-2); Sid = 'S-1-5-21-1-2-3-1001'; To = 'disabled' }) }
    Clear-Queue; Reset-Doc
    $r = Invoke-DoctorCheckMonitor
    Write-T 'monitor: disabled by a person -> only reported (who did it), never turned on' ($r.Status -eq 'reported' -and $r.Detail -match 'OFFICE\\amit' -and
        $script:Svc['OrbitMonitor'].StartType -eq 'disabled' -and @($script:Calls | Where-Object { $_ -like 'sc *' -or $_ -like 'start *' }).Count -eq 0) "$($r.Status) $($r.Detail)"
    $script:Changes = @{}
    # ---------------------------------------------------------------- e2. agent 0.7.4: a stuck monitor process -> the side-step, once
    $origSc = ${function:Invoke-OrbitSc}; $origGuard = ${function:Start-OrbitServiceGuarded}
    function Invoke-OrbitSc { param([string[]]$ArgList)
        $script:Calls.Add('sc ' + ($ArgList -join ' '))
        $n = $ArgList[1]
        if ($ArgList[0] -eq 'create') { New-Svc $n 'Stopped' 'auto' $n ('"{0}"' -f $ArgList[3]) }
        if ($ArgList[0] -eq 'delete') { [void]$script:Svc.Remove($n) }
        if ($ArgList[0] -eq 'config' -and $script:Svc.ContainsKey($n)) { for ($i = 2; $i + 1 -lt $ArgList.Count; $i += 2) { if ($ArgList[$i] -eq 'start=') { $script:Svc[$n].StartType = $ArgList[$i + 1] } } }
        return @{ Code = 0; Out = '[SC] SUCCESS' }
    }
    function Start-OrbitServiceGuarded { param([string]$Name, [int]$Seconds = 30) $script:Calls.Add("guardstart $Name"); return 'failed' }
    $zconf = Join-Path $zdir 'zabbix_agent2.conf'
    [IO.File]::WriteAllText($zconf, "Hostname=x`r`nPersistentBufferFile=C:\ProgramData\Orbit\zabbix_agent2.buffer.db`r`n")
    $script:ProcsNow = @([pscustomobject]@{ Id = 3524; ProcessName = 'OrbitMonitor' })
    function Get-OrbitMonitorProcesses { return @($script:ProcsNow) }
    $script:BootNow = [datetime]::UtcNow.AddHours(-30)
    function Get-OrbitBootUtc { return $script:BootNow }
    Remove-Item -LiteralPath (Get-OrbitSidestepFile $pd) -Force -ErrorAction SilentlyContinue
    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'StopPending' 'auto' 'Orbit Monitor' $monImage
    $script:Calls.Clear(); Clear-Queue; Reset-Doc
    $r1 = Invoke-DoctorCheckMonitor     # first look: waits
    $r2 = Invoke-DoctorCheckMonitor     # still stopped at the second look: start fails, process stuck -> side-step
    [void](Invoke-DoctorChecks -Only @('tasks'))
    $q = @(Get-Queue)
    $mk = Read-OrbitSidestep -DataDir $pd
    Write-T 'monitor: STOP_PENDING with an unkillable process -> side-step (fresh Zabbix Agent 2 with its own buffer), reported once, marker written' (
        $r1.Status -eq 'waiting' -and $r2.Status -eq 'repaired' -and $r2.Detail -match 'side-step' -and $mk -and $script:Svc['OrbitMonitor'].StartType -eq 'disabled' -and
        $script:Svc['Zabbix Agent 2'].Status -eq 'Running' -and ([IO.File]::ReadAllText($zconf) -match 'buffer2\.db') -and
        $q.Count -ge 1 -and [string]$q[-1].kind -eq 'service_restarted' -and [string]$q[-1].detail -match 'side-step') "$($r1.Status) $($r2.Status) $($r2.Detail)"
    $creates = @($script:Calls | Where-Object { $_ -like 'sc create*' }).Count
    $script:Svc['Zabbix Agent 2'].Status = 'Stopped'; $script:Svc['Zabbix Agent 2'].StartType = 'disabled'
    $script:Svc['OrbitMonitor'].StartType = 'auto'; $script:Svc['OrbitMonitor'].Status = 'StopPending'
    Reset-Doc; $script:DoctorState.monitor.stopped_at = (Get-Date).AddMinutes(-6).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    $r3 = Invoke-DoctorCheckMonitor
    Write-T 'monitor: the side-step is never done twice (marker present -> reported as failed, nothing created again)' (
        $r3.Status -eq 'failed' -and @($script:Calls | Where-Object { $_ -like 'sc create*' }).Count -eq 0) "$($r3.Status) $($r3.Detail)"
    # Windows restarted: the process is gone, the normal setup comes back
    $script:Svc['Zabbix Agent 2'].StartType = 'auto'; $script:Svc['Zabbix Agent 2'].Status = 'Running'
    $script:Svc['OrbitMonitor'].StartType = 'disabled'; $script:Svc['OrbitMonitor'].Status = 'Stopped'
    $script:ProcsNow = @(); $script:BootNow = [datetime]::UtcNow.AddMinutes(-10)
    Clear-Queue; Reset-Doc
    $r4 = Invoke-DoctorCheckMonitor
    Write-T 'monitor: after a restart of Windows the side-step is undone (OrbitMonitor runs under its name, the extra service and the marker are gone, config back)' (
        $r4.Status -eq 'repaired' -and $script:Svc['OrbitMonitor'].Status -eq 'Running' -and $script:Svc['OrbitMonitor'].StartType -eq 'auto' -and -not $script:Svc.ContainsKey('Zabbix Agent 2') -and
        -not (Read-OrbitSidestep -DataDir $pd) -and ([IO.File]::ReadAllText($zconf) -notmatch 'buffer2')) "$($r4.Status) $($r4.Detail)"
    Set-Item Function:\Invoke-OrbitSc $origSc; Set-Item Function:\Start-OrbitServiceGuarded $origGuard
    function Get-OrbitMonitorProcesses { return @() }
    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Stopped' 'disabled' 'Orbit Monitor' $monImage   # as before this block
    Clear-Queue; Reset-Doc   # (watchdog.json holds Orbit's own-change list too)
    $r = Invoke-DoctorCheckMonitor
    Write-T 'monitor: disabled and nobody can tell who did it -> only reported' ($r.Status -eq 'reported' -and $r.Detail -match "can't tell" -and $script:Svc['OrbitMonitor'].StartType -eq 'disabled') "$($r.Status) $($r.Detail)"
    $script:Svc = @{}; New-Svc 'Zabbix Agent 2' 'Stopped' 'disabled' 'Zabbix Agent 2' $legImage
    Add-OrbitOwnChange -DataDir $pd -Display 'Zabbix Agent 2' -AtUtc ([datetime]::UtcNow.AddHours(-3))
    Reset-Doc
    $r = Invoke-DoctorCheckMonitor
    Write-T 'monitor: no event left, but Orbit''s own list says Orbit disabled it -> turned on and started' ($r.Status -eq 'repaired' -and $script:Svc['Zabbix Agent 2'].Status -eq 'Running') "$($r.Status) $($r.Detail)"
    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Stopped' 'auto' 'Orbit Monitor' $monImage
    Reset-Doc
    $r1 = Invoke-DoctorCheckMonitor
    $r2 = Invoke-DoctorCheckMonitor
    Write-T 'monitor: Automatic but stopped -> looked at again at the next run, then started (two looks)' ($r1.Status -eq 'waiting' -and $r2.Status -eq 'repaired' -and
        @($script:Calls | Where-Object { $_ -eq 'guardstart OrbitMonitor' }).Count -eq 1) "$($r1.Status) $($r2.Status)"
    # Both gone: reinstall from the local copy and the local MSI, after the market closes on a Trading PC.
    $script:Svc = @{}
    $msiDir = Join-Path $pd 'cache\monitor'; New-Item -ItemType Directory -Path $msiDir -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $msiDir 'zabbix_agent2-7.0.31-windows-amd64-openssl.msi'), 'msi')
    Set-PolicyState -Allowed $false
    Reset-Doc
    $r = Invoke-DoctorCheckMonitor
    Write-T 'monitor: both services gone on a Trading PC in market hours -> the reinstall waits (no install started)' ($r.Status -eq 'waiting' -and $r.Detail -match 'Trading PC' -and
        @($script:Calls | Where-Object { $_ -like 'run *' }).Count -eq 0 -and $script:DoctorState.trading_seen) "$($r.Status) $($r.Detail)"
    Set-PolicyState -Allowed $true
    Reset-Doc
    $r = Invoke-DoctorCheckMonitor
    $it = $script:Tasks['Orbit Install']
    Write-T 'monitor: both services gone, outside market hours -> the installed version''s installer runs from the local copy with the local MSI (task "Orbit Install", 60 min)' ($r.Status -eq 'repaired' -and
        $script:Calls -contains 'run Orbit Install' -and $it.Xml -match 'update\\9\.1\.0\\installer\\Install-Orbit\.ps1' -and $it.Xml -match '-Upgrade -ZabbixMsiPath' -and
        $it.Xml -match 'PT60M' -and (Test-Path (Join-Path $pd 'update\9.1.0\installer\Install-Orbit.ps1'))) "$($r.Status) $($r.Detail)"
    $r = Invoke-DoctorCheckMonitor
    Write-T 'monitor: while that install runs -> waiting' ($r.Status -eq 'waiting') "$($r.Status)"
    $script:Tasks['Orbit Install'].State = 'ready'; $script:Tasks['Orbit Install'].LastResult = 1
    $r = Invoke-DoctorCheckMonitor
    Write-T 'monitor: the reinstall ended and still no service -> failed (back-off)' ($r.Status -eq 'failed' -and $null -eq $script:DoctorState.install_run) "$($r.Status) $($r.Detail)"
    # The market-hours rule when the policy is old: the default change window on a PC seen as a Trading PC.
    Set-PolicyState -Allowed $true -AgeMinutes 300
    Reset-Doc; $script:DoctorState.trading_seen = $true
    $script:Ist = [datetime]'2026-10-21T10:00:00'; $h1 = Get-DoctorMarketHold
    $script:Ist = [datetime]'2026-10-21T02:00:00'; $h2 = Get-DoctorMarketHold
    $script:Ist = [datetime]'2026-10-24T11:00:00'; $h3 = Get-DoctorMarketHold
    $script:DoctorState.trading_seen = $false; $script:Ist = [datetime]'2026-10-21T10:00:00'; $h4 = Get-DoctorMarketHold
    Write-T 'market hours: an old policy on a Trading PC -> waits weekdays 08:00-23:45 IST, not at night or on Saturday; a normal PC never waits' ($h1.Hold -and -not $h2.Hold -and -not $h3.Hold -and -not $h4.Hold) "$($h1.Hold) $($h2.Hold) $($h3.Hold) $($h4.Hold)"
    Remove-PolicyState

    # ---------------------------------------------------------------- e3. agent 0.7.9: a monitor that is Running but hung
    # The real process list (read only, no WMI): this test process and its parent are in it.
    $sw = [Diagnostics.Stopwatch]::StartNew()
    Import-OrbitType -Name 'OrbitAgent.ProcTree' -Source $script:DoctorProcTreeSource
    $rows = @([OrbitAgent.ProcTree]::List())
    $ms = $sw.ElapsedMilliseconds
    $mine = @($rows | Where-Object { ($_ -split '\|')[0] -eq [string]$PID })
    $parent = [string]@(Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$PID" -Property ParentProcessId -OperationTimeoutSec 15)[0].ParentProcessId
    Write-T 'monitor_hung: the process tree is read without WMI (Toolhelp): this process, its parent, powershell.exe' ($rows.Count -gt 10 -and $mine.Count -eq 1 -and
        ($mine[0] -split '\|')[1] -eq $parent -and ($mine[0] -split '\|')[2] -ieq 'powershell.exe') "$($rows.Count) processes in $ms ms; $($mine -join ',') parent $parent"
    $script:UpNow = 7200.0
    function Get-OrbitUptimeSeconds { return $script:UpNow }
    $script:Wake = $null
    function Get-DoctorLastWakeUtc { return $script:Wake }
    $script:MonPid = 4242
    function Get-DoctorMonitorPid { param([string]$Name) return $script:MonPid }
    $script:Starts = @{}
    function Get-DoctorProcessStartUtc { param([int]$Id) if ($script:Starts.ContainsKey($Id)) { return $script:Starts[$Id] } return $null }
    $script:Table = @()
    function Get-DoctorProcessTable { return @($script:Table) }
    $script:CmdLines = @{}
    function Get-DoctorProcessCommandLine { param([int]$Id) if ($script:CmdLines.ContainsKey($Id)) { return $script:CmdLines[$Id] } return $null }
    function Stop-DoctorProcess { param([int]$Id, [datetime]$StartUtc) $script:Calls.Add("kill $Id"); return $true }
    $script:StopOk = $true
    function Stop-DoctorMonitorService { param([string]$Name, [int]$Seconds = 30)
        $script:Calls.Add("stop $Name"); if ($script:StopOk -and $script:Svc.ContainsKey($Name)) { $script:Svc[$Name].Status = 'Stopped' }; return $script:StopOk
    }
    $hbFile = Join-Path $pd 'collector-heartbeat'
    function Set-Heartbeat([double]$AgeMin, [double]$UpAgeMin = -1) {
        if ($UpAgeMin -lt 0) { $UpAgeMin = $AgeMin }
        $at = [datetime]::UtcNow.AddMinutes(-$AgeMin)
        [IO.File]::WriteAllText($hbFile, ('{0} {1} inventory' -f $at.ToString('yyyy-MM-ddTHH:mm:ssZ'), ($script:UpNow - $UpAgeMin * 60).ToString([Globalization.CultureInfo]::InvariantCulture)))
        [IO.File]::SetLastWriteTimeUtc($hbFile, $at)
    }
    function Set-Tree([double]$MonitorAgeMin = 120) {
        # OrbitMonitor 4242 -> cmd.exe 5000 -> powershell 5001 (inventory, 6 min), 5002 (no command line: tree only, 5 min),
        # 5003 (idle, 1 min: too young), 5004 (not a collector); powershell 6001 under explorer (someone's own, with a
        # collectors-like path); powershell 6002 that names 4242 as parent but is older than the monitor (a reused id).
        $n = [datetime]::UtcNow
        $script:Starts = @{ 4242 = $n.AddMinutes(-$MonitorAgeMin); 5000 = $n.AddMinutes(-6); 5001 = $n.AddMinutes(-6); 5002 = $n.AddMinutes(-5); 5003 = $n.AddMinutes(-1)
            5004 = $n.AddMinutes(-7); 700 = $n.AddHours(-5); 6001 = $n.AddMinutes(-30); 6002 = $n.AddMinutes(-$MonitorAgeMin - 60) }
        $script:Table = @(@{ Id = 4242; ParentId = 600; Name = 'OrbitMonitor.exe' }, @{ Id = 5000; ParentId = 4242; Name = 'cmd.exe' },
            @{ Id = 5001; ParentId = 5000; Name = 'powershell.exe' }, @{ Id = 5002; ParentId = 5000; Name = 'powershell.exe' }, @{ Id = 5003; ParentId = 5000; Name = 'powershell.exe' },
            @{ Id = 5004; ParentId = 5000; Name = 'powershell.exe' }, @{ Id = 700; ParentId = 600; Name = 'explorer.exe' }, @{ Id = 6001; ParentId = 700; Name = 'powershell.exe' },
            @{ Id = 6002; ParentId = 4242; Name = 'powershell.exe' })
        $script:CmdLines = @{ 5001 = 'powershell.exe -NoProfile -File "C:\Program Files\Orbit\collectors\inventory.ps1"'; 5003 = 'powershell.exe -File "C:\Program Files\Orbit\collectors\idle.ps1"'
            5004 = 'powershell.exe -Command Get-Date'; 6001 = 'powershell.exe -File "C:\Users\amit\Orbit\collectors\mine.ps1"'; 6002 = 'powershell.exe -File "C:\Program Files\Orbit\collectors\ips.ps1"' }
    }
    function Get-Kills { return @($script:Calls | Where-Object { $_ -like 'kill *' } | ForEach-Object { [int]($_ -replace '^kill ', '') } | Sort-Object) }
    function Get-Count([string]$Like) { return @($script:Calls | Where-Object { $_ -like $Like }).Count }

    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Running' 'auto' 'Orbit Monitor' $monImage
    Set-Tree; Set-Heartbeat 12; Clear-Queue; Reset-Doc
    $r = Invoke-DoctorCheckMonitorHung
    [void](Invoke-DoctorChecks -Only @('tasks'))
    $q = @(Get-Queue)
    $k = Get-Kills
    Write-T 'monitor_hung: Running but no collector for 12 minutes -> WMI providers stopped, the restart called once (stop + start), recorded' ($r.Status -eq 'repaired' -and
        (Get-Count 'wmistop') -eq 1 -and (Get-Count 'stop OrbitMonitor') -eq 1 -and (Get-Count 'guardstart OrbitMonitor') -eq 1 -and $script:Svc['OrbitMonitor'].Status -eq 'Running' -and
        @($script:DoctorState.hung.times).Count -eq 1 -and $r.Detail -match '12 minutes') "$($r.Status) $($r.Detail) | $($script:Calls -join ';')"
    Write-T 'monitor_hung: only the monitor''s own old collectors are ended (by command line, or by the tree when WMI does not answer); never a young one, another PowerShell, a reused id' (
        ($k -join ',') -eq '5001,5002') ($k -join ',')
    Write-T 'monitor_hung: the restart goes to Orbit as a watchdog event (service_restarted, monitor)' ($q.Count -ge 1 -and [string]$q[-1].kind -eq 'service_restarted' -and
        [string]$q[-1].what -eq 'monitor' -and [string]$q[-1].detail -match 'hung') "$($q.Count)"
    $script:Calls.Clear()
    $r2 = Invoke-DoctorCheckMonitorHung   # the same minute: still silent (the fake start time did not move)
    Write-T 'monitor_hung: hung again within 15 minutes -> waiting, no second restart' ($r2.Status -eq 'waiting' -and (Get-Count 'stop *') -eq 0 -and (Get-Count 'wmistop') -eq 0) "$($r2.Status) $($r2.Detail)"
    $script:DoctorState.hung.last_restart_at = [datetime]::UtcNow.AddMinutes(-20).ToString('yyyy-MM-ddTHH:mm:ssZ')
    $script:Calls.Clear()
    $r3 = Invoke-DoctorCheckMonitorHung
    Write-T 'monitor_hung: hung again after 20 minutes -> restarted again' ($r3.Status -eq 'repaired' -and (Get-Count 'stop OrbitMonitor') -eq 1 -and @($script:DoctorState.hung.times).Count -eq 2) "$($r3.Status)"
    # The daily cap: 24 restarts in 24 hours -> only reported (one alert), no restart.
    $script:DoctorState.hung.times = @(1..24 | ForEach-Object { [datetime]::UtcNow.AddMinutes(-30 * $_).ToString('yyyy-MM-ddTHH:mm:ssZ') })
    $script:DoctorState.hung.last_restart_at = [datetime]::UtcNow.AddMinutes(-30).ToString('yyyy-MM-ddTHH:mm:ssZ')
    $script:Calls.Clear(); Clear-Queue; $script:DoctorCtx.Events.Clear()
    $r4 = Invoke-DoctorCheckMonitorHung
    $r5 = Invoke-DoctorCheckMonitorHung
    [void](Invoke-DoctorChecks -Only @('tasks'))
    Write-T 'monitor_hung: 24 restarts in 24 hours (the daily cap) -> only reported, one alert, no restart' ($r4.Status -eq 'reported' -and $r5.Status -eq 'reported' -and
        (Get-Count 'stop *') -eq 0 -and (Get-Count 'wmistop') -eq 0 -and @(Get-Queue).Count -eq 1 -and [string]@(Get-Queue)[0].kind -eq 'service_down') "$($r4.Status) $($r4.Detail) | $(@(Get-Queue).Count)"
    $script:DoctorState.hung.times = @(1..24 | ForEach-Object { [datetime]::UtcNow.AddHours(-25).ToString('yyyy-MM-ddTHH:mm:ssZ') })
    $script:Calls.Clear()
    $r6 = Invoke-DoctorCheckMonitorHung
    Write-T 'monitor_hung: restarts older than 24 hours no longer count' ($r6.Status -eq 'repaired' -and @($script:DoctorState.hung.times).Count -eq 1) "$($r6.Status)"
    # Nothing to do.
    $script:Svc['OrbitMonitor'].Status = 'Running'
    $none = @()
    Reset-Doc; Set-Tree; Set-Heartbeat 1
    $none += , @('fresh heartbeat (1 minute)', (Invoke-DoctorCheckMonitorHung), 'ok')
    Set-Heartbeat 15 1   # the clock was set forward: 15 minutes on the wall clock, 1 minute since start-up
    $none += , @('the clock set forward (wall 15 min, counter 1 min)', (Invoke-DoctorCheckMonitorHung), 'ok')
    Set-Heartbeat 12; $script:UpNow = 300.0; Set-Heartbeat 12
    $none += , @('Windows started 5 minutes ago', (Invoke-DoctorCheckMonitorHung), 'skipped')
    $script:UpNow = 7200.0; Set-Heartbeat 12; $script:Wake = [datetime]::UtcNow.AddMinutes(-3)
    $none += , @('woke from sleep 3 minutes ago', (Invoke-DoctorCheckMonitorHung), 'skipped')
    $script:Wake = $null; $script:AgentBusy = $true
    $none += , @('the updater or installer runs', (Invoke-DoctorCheckMonitorHung), 'skipped')
    $script:AgentBusy = $false; Set-Tree 4
    $none += , @('the monitor started 4 minutes ago', (Invoke-DoctorCheckMonitorHung), 'skipped')
    Set-Tree 30; Set-Heartbeat 40
    $none += , @('no collector since the monitor started (30 min ago; heartbeat 40 min old)', (Invoke-DoctorCheckMonitorHung), 'skipped')
    $script:MonPid = 0; Set-Tree; Set-Heartbeat 12
    $none += , @('the monitor''s start time can''t be read', (Invoke-DoctorCheckMonitorHung), 'skipped')
    $script:MonPid = 4242; $script:Svc['OrbitMonitor'].Status = 'Stopped'
    $none += , @('the monitor is stopped (the monitor check''s job)', (Invoke-DoctorCheckMonitorHung), 'skipped')
    $script:Svc['OrbitMonitor'].Status = 'Running'; Remove-Item -LiteralPath $hbFile -Force
    $none += , @('no heartbeat file (before 0.7.9)', (Invoke-DoctorCheckMonitorHung), 'skipped')
    $bad = @($none | Where-Object { $_[1].Status -ne $_[2] } | ForEach-Object { "$($_[0]): $($_[1].Status) $($_[1].Detail)" })
    Write-T ('monitor_hung: no repair when the heartbeat is fresh, the clock jumped, just booted, just woke, an install runs, just started, no collector since start, no start time, stopped, no file ({0} cases)' -f $none.Count) (
        $bad.Count -eq 0 -and (Get-Count 'stop *') -eq 0 -and (Get-Count 'kill *') -eq 0 -and (Get-Count 'wmistop') -eq 0) ($bad -join ' / ')
    # A restart of ours after which the monitor ran no collector at all -> reported once (no loop).
    Reset-Doc; Set-Tree 30; Set-Heartbeat 40
    $script:DoctorState.hung.last_restart_at = $script:Starts[4242].AddSeconds(-5).ToString('yyyy-MM-ddTHH:mm:ssZ')
    $r = Invoke-DoctorCheckMonitorHung
    Write-T 'monitor_hung: restarted by the doctor but no collector since -> reported (left to the server), never restarted again' ($r.Status -eq 'reported' -and (Get-Count 'stop *') -eq 0) "$($r.Status) $($r.Detail)"
    # The restart fails -> failed and the doctor's back-off (the check is then skipped as "backoff").
    $script:StopOk = $false
    Reset-Doc; Set-Tree; Set-Heartbeat 12
    $rs = Invoke-DoctorChecks -Only @('monitor_hung')
    $rs2 = Invoke-DoctorChecks -Only @('monitor_hung')
    Write-T 'monitor_hung: the restart fails -> failed with the back-off (15 min), not a loop; the check name maps to its function' ([string]$rs['monitor_hung'] -eq 'failed' -and
        [string]$rs2['monitor_hung'] -eq 'backoff' -and (Get-Count 'stop OrbitMonitor') -eq 1 -and @($script:DoctorState.repairs | Where-Object { $_.check -eq 'monitor_hung' -and -not $_.ok }).Count -eq 1) "$($rs['monitor_hung']) $($rs2['monitor_hung'])"
    $script:StopOk = $true
    # The side-step is used when the service is "Zabbix Agent 2" after a side-step: ServiceGuard picks it.
    $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Stopped' 'disabled' 'Orbit Monitor' $monImage; New-Svc 'Zabbix Agent 2' 'Running' 'auto' 'Zabbix Agent 2' $legImage
    Reset-Doc; Set-Tree; Set-Heartbeat 12
    $r = Invoke-DoctorCheckMonitorHung
    Write-T 'monitor_hung: after a side-step the running "Zabbix Agent 2" is the one restarted' ($r.Status -eq 'repaired' -and (Get-Count 'stop Zabbix Agent 2') -eq 1 -and (Get-Count 'stop OrbitMonitor') -eq 0) "$($r.Status) $($r.Detail)"
    # State survives a save and a read (times, last restart).
    Save-DoctorState
    $back = Read-DoctorState
    Write-T 'monitor_hung: its restarts are kept in state.json' (@($back.hung.times).Count -eq 1 -and $back.hung.last_restart_at) "$(@($back.hung.times).Count)"
    Remove-Item -LiteralPath $hbFile -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $pd 'doctor\state.json') -Force -ErrorAction SilentlyContinue
    $script:UpNow = 3600.0; $script:Svc = @{}; Clear-Queue

    # ---------------------------------------------------------------- f. Orbit Remote
    $meshDir = Join-Path $Root 'mesh'; New-Item -ItemType Directory -Path $meshDir -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $meshDir 'MeshAgent.msh'), "MeshName=Orbit`r`nMeshServer=wss://mesh.orbit:8443/agent.ashx`r`n")
    $script:Mesh = [ordered]@{ State = 'running'; StartType = 'auto'; Exe = (Join-Path $meshDir 'MeshAgent.exe') }
    Reset-Doc; $script:Connected = $true
    $r = Invoke-DoctorCheckRemote
    Write-T 'remote: running and connected -> ok' ($r.Status -eq 'ok' -and $r.Detail -eq 'connected') "$($r.Status) $($r.Detail)"
    $script:Connected = $false; $script:DoctorCtx.OrbitReachable = $false
    $r = Invoke-DoctorCheckRemote
    Write-T 'remote: not connected while Orbit itself does not answer -> nothing restarted' ($r.Status -eq 'ok' -and $script:Calls -notcontains 'meshrestart') "$($r.Status)"
    $script:DoctorCtx.OrbitReachable = $true
    $rs = @(); for ($i = 0; $i -lt 6; $i++) { $rs += (Invoke-DoctorCheckRemote).Status }
    Write-T 'remote: runs but not connected -> restarted after 2 runs, twice at most, then reported as stuck (Repair remote control)' (($rs -join ',') -eq 'waiting,repaired,waiting,repaired,waiting,reported' -and
        @($script:Calls | Where-Object { $_ -eq 'meshrestart' }).Count -eq 2 -and $script:DoctorState.mesh.stuck) ($rs -join ',')
    $script:Connected = $true
    $r = Invoke-DoctorCheckRemote
    Write-T 'remote: connected again -> the count starts again' ($r.Status -eq 'ok' -and [int]$script:DoctorState.mesh.heals -eq 0 -and -not $script:DoctorState.mesh.stuck)
    [IO.File]::WriteAllText((Join-Path $meshDir 'MeshAgent.msh'), "MeshServer=wss://remote.example.com:443/agent.ashx`r`n")
    $script:Connected = $false; Reset-Doc; $script:DoctorCtx.OrbitReachable = $true
    $r = Invoke-DoctorCheckRemote
    Write-T 'remote: another server''s MeshCentral agent -> never touched' ($r.Status -eq 'skipped' -and $script:Calls.Count -eq 0) "$($r.Status) $($r.Detail)"
    [IO.File]::WriteAllText((Join-Path $meshDir 'MeshAgent.msh'), "MeshServer=wss://mesh.orbit:8443/agent.ashx`r`n")
    # Gone: put back from the local copy.
    $script:Mesh = [ordered]@{ State = 'missing'; StartType = $null; Exe = (Join-Path $meshDir 'MeshAgent.exe') }
    Reset-Doc
    $r = Invoke-DoctorCheckRemote
    Write-T 'remote: removed and no local copy -> failed (Repair remote control on the dashboard)' ($r.Status -eq 'failed' -and $r.Detail -match 'no local copy') "$($r.Status) $($r.Detail)"
    $fakeExe = Join-Path $Root 'meshagent64-Orbit.exe'
    [IO.File]::WriteAllBytes($fakeExe, [byte[]](0x4D, 0x5A, 1, 2, 3, 4))
    $sv = Save-OrbitMeshAgentCache -DataDir $pd -Exe $fakeExe -Source 'installer' -Version '9.1.0'
    Clear-Queue; Reset-Doc
    $r = Invoke-DoctorCheckRemote
    [void](Invoke-DoctorChecks -Only @('tasks'))
    $q = @(Get-Queue)
    Write-T 'remote: removed -> reinstalled from the checked local copy, named "Orbit Remote", reported as service_restarted remote' ($sv -eq 'saved' -and $r.Status -eq 'repaired' -and
        @($script:Calls | Where-Object { $_ -like 'meshinstall *cache\remote\orbit-meshagent.exe' }).Count -eq 1 -and $script:Calls -contains 'meshnames' -and
        $q.Count -ge 1 -and [string]$q[-1].what -eq 'remote') "$($r.Status) $($r.Detail)"
    $script:Mesh.State = 'missing'
    [IO.File]::WriteAllBytes((Join-Path $pd 'cache\remote\orbit-meshagent.exe'), [byte[]](0x4D, 0x5A, 9, 9, 9, 9))
    Reset-Doc
    $r = Invoke-DoctorCheckRemote
    Write-T 'remote: a local copy changed after it was kept -> never run' ($r.Status -eq 'failed' -and $r.Detail -match 'changed since' -and @($script:Calls | Where-Object { $_ -like 'meshinstall *' }).Count -eq 0) "$($r.Status) $($r.Detail)"
    $relDoc = [ordered]@{ format = 1; kind = 'release'; product = 'orbit-agent'; version = '9.1.0'; installer = [ordered]@{ filename = 'Orbit-Agent-Installer-9.1.0.zip'; meshagent = [ordered]@{ path = 'agent/installer/bin/meshagent64-Orbit.exe'; size = 6; sha256 = (Get-Sha256Hex ([IO.File]::ReadAllBytes($fakeExe))) } } }
    $relBytes = (New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json $relDoc -Compress -Depth 5))
    $relSig = (New-Object Text.UTF8Encoding($false)).GetBytes([string](& (Join-Path $Root 'sign.ps1') $relBytes))
    [void](Save-OrbitMeshAgentCache -DataDir $pd -Exe $fakeExe -Source 'release' -Version '9.1.0' -ReleaseBytes $relBytes -SigBytes $relSig)
    Reset-Doc
    $c1 = Get-DoctorMeshAgentCache
    [IO.File]::WriteAllBytes((Join-Path $pd 'cache\remote\release.json'), (New-Object Text.UTF8Encoding($false)).GetBytes(((ConvertTo-Json $relDoc -Compress -Depth 5) -replace '9\.1\.0', '9.1.1')))
    $c2 = Get-DoctorMeshAgentCache
    Write-T 'remote: a copy from a signed repair release is checked against release.sig; a changed release.json is refused' ($c1.Ok -and -not $c2.Ok -and $c2.Why -match 'release.sig') "$($c1.Ok) $($c2.Why)"
    $inst = [IO.File]::ReadAllText((Join-Path $pd 'installed.json')) | ConvertFrom-Json
    $inst | Add-Member -NotePropertyName skip_mesh -NotePropertyValue $true -Force
    [IO.File]::WriteAllText((Join-Path $pd 'installed.json'), (ConvertTo-Json $inst -Compress))
    Reset-Doc
    $r = Invoke-DoctorCheckRemote
    Write-T 'remote: a PC installed without remote control on purpose -> skipped' ($r.Status -eq 'skipped') "$($r.Status)"
    [IO.File]::WriteAllText((Join-Path $pd 'installed.json'), $instText)

    # ---------------------------------------------------------------- g. an install that was cut off
    $script:Tasks.Remove('Orbit Install')
    Remove-Item -LiteralPath (Join-Path $pd 'update-state.json') -Force -ErrorAction SilentlyContinue
    Reset-Doc
    $r = Invoke-DoctorCheckInstall
    Write-T 'install: nothing pending -> ok' ($r.Status -eq 'ok') "$($r.Status)"
    function Set-Pending([hashtable]$P) { $st = Read-UpdState; $st['pending'] = $P; Save-UpdState $st }
    $old = [datetime]::UtcNow.AddMinutes(-40).ToString('yyyy-MM-ddTHH:mm:ssZ')
    Set-Pending @{ version = '9.2.0'; from = '9.1.0'; started_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ') }
    Reset-Doc
    $r = Invoke-DoctorCheckInstall
    Write-T 'install: started a moment ago -> waiting' ($r.Status -eq 'waiting') "$($r.Status)"
    Set-Pending @{ version = '9.2.0'; from = '9.1.0'; started_at = $old; reported = $true }
    Set-PolicyState -Allowed $false
    Reset-Doc
    $r = Invoke-DoctorCheckInstall
    Write-T 'install: cut off on a Trading PC in market hours -> waits for the close' ($r.Status -eq 'waiting' -and $r.Detail -match 'market' -and @($script:Calls | Where-Object { $_ -like 'run *' }).Count -eq 0) "$($r.Status) $($r.Detail)"
    Remove-PolicyState
    Reset-Doc
    $r = Invoke-DoctorCheckInstall
    $p = ConvertTo-OrbitStateTable (Read-UpdState)['pending']
    Write-T 'install: cut off -> resumed from the verified local copy of the target (task "Orbit Install"), even with no rollout offered' ($r.Status -eq 'repaired' -and
        [int]$p['resumes'] -eq 1 -and $script:Tasks['Orbit Install'].Xml -match 'update\\9\.2\.0\\installer\\Install-Orbit\.ps1(&quot;|")? -Upgrade') "$($r.Status) $($r.Detail)"
    $script:Tasks['Orbit Install'].State = 'ready'
    $p['started_at'] = $old; Set-Pending $p
    Reset-Doc; [void](Invoke-DoctorCheckInstall)
    $p = ConvertTo-OrbitStateTable (Read-UpdState)['pending']; $p['started_at'] = $old; Set-Pending $p
    $script:Tasks['Orbit Install'].State = 'ready'
    Reset-Doc
    $r = Invoke-DoctorCheckInstall
    $p = ConvertTo-OrbitStateTable (Read-UpdState)['pending']
    Write-T 'install: after 2 resumes that did not finish -> rolled back to the version before from its local copy' ($r.Status -eq 'repaired' -and $r.Detail -match 'rolling back to 9\.1\.0' -and
        [bool]$p['rolled_back'] -and $script:Tasks['Orbit Install'].Xml -match 'update\\9\.1\.0\\') "$($r.Status) $($r.Detail)"
    $p['started_at'] = $old; Set-Pending $p
    Reset-Doc
    $r = Invoke-DoctorCheckInstall
    Write-T 'install: the version before runs again after the rollback -> the marker is cleared' ($r.Status -eq 'repaired' -and -not (Read-UpdState)['pending']) "$($r.Status) $($r.Detail)"
    Set-Pending @{ version = '9.3.0'; from = '9.0.5'; started_at = $old; reported = $true }
    Reset-Doc
    $r = Invoke-DoctorCheckInstall
    Write-T 'install: no local copy of either version -> failed, the marker is dropped (the updater tries again)' ($r.Status -eq 'failed' -and -not (Read-UpdState)['pending']) "$($r.Status) $($r.Detail)"

    # ---------------------------------------------------------------- h. the clock (agent 0.7.9) and WMI
    # The real measure (3 requests through the stand-in): the median of the server's Date against each round trip.
    Reset-Doc; $script:Answers = @{ '127.0.0.2' = $true }; $script:ServerDate = [datetime]::UtcNow.AddSeconds(177)
    $mr = Measure-DoctorClockSkew -Ip '127.0.0.2'
    $script:ServerDate = $null; $script:Answers = @{}
    Write-T 'clock: the skew is the median of 3 requests to Orbit (Date header against the round trip)' ($mr -and $mr.Samples -eq 3 -and $mr.Skew -ge 176 -and $mr.Skew -le 179 -and
        $mr.ServerYear -ge 2026 -and $mr.Spread -lt 2) "$($mr.Skew) s, $($mr.Samples) samples, spread $($mr.Spread)"
    $script:SkewQ = New-Object System.Collections.ArrayList
    function Measure-DoctorClockSkew { param([string]$Ip, [int]$Port = 0, [int]$Count = 3)
        $script:Calls.Add('measure'); if ($script:SkewQ.Count -eq 0) { return $null }; $x = $script:SkewQ[0]; $script:SkewQ.RemoveAt(0); return $x
    }
    function M([double]$S, [int]$Year = 2026, [double]$Spread = 0.4, [int]$N = 3) { return @{ Skew = $S; Spread = $Spread; Samples = $N; ServerYear = $Year } }
    function Set-Q { $script:SkewQ.Clear(); foreach ($x in $args) { [void]$script:SkewQ.Add($x) } }
    $script:SetTo = $null
    function Set-DoctorSystemClock { param([datetime]$Utc) $script:Calls.Add('setclock'); $script:SetTo = $Utc; return $true }
    function Reset-Clock([string]$Status = 'Running', [string]$Start = 'manual') {
        Reset-Doc; $script:DoctorCtx.OrbitIp = '127.0.0.2'; $script:SetTo = $null
        [void]$script:Svc.Remove('W32Time'); if ($Status) { New-Svc 'W32Time' $Status $Start 'Windows Time' }
    }
    function Get-Count([string]$Like) { return @($script:Calls | Where-Object { $_ -like $Like }).Count }
    Reset-Clock; Set-Q (M 20)
    $r = Invoke-DoctorCheckClock
    Write-T 'clock: Windows Time runs (Manual, trigger start) and 20 s off -> ok, nothing changed' ($r.Status -eq 'ok' -and (Get-Count 'w32tm') -eq 0 -and (Get-Count 'sc *') -eq 0 -and
        (Get-Count 'setclock') -eq 0 -and $script:DoctorState.clock.skew -eq 20) "$($r.Status) $($r.Detail)"
    Reset-Clock 'Stopped' 'manual'; Set-Q (M 20)
    $r = Invoke-DoctorCheckClock
    Write-T 'clock: Windows Time stopped (DESKTOP-FK0LGJE) -> set to Automatic and started' ($r.Status -eq 'repaired' -and $script:Calls -contains 'sc config W32Time start= auto' -and
        $script:Calls -contains 'start W32Time' -and $script:Svc['W32Time'].Status -eq 'Running' -and $r.Detail -match 'Stopped \(manual\)') "$($r.Status) $($r.Detail)"
    Reset-Clock 'Stopped' 'disabled'; Set-Q (M 5)
    $r = Invoke-DoctorCheckClock
    Write-T 'clock: Windows Time disabled -> set to Automatic and started' ($r.Status -eq 'repaired' -and $script:Svc['W32Time'].StartType -eq 'auto' -and $script:Svc['W32Time'].Status -eq 'Running') "$($r.Status) $($r.Detail)"
    Reset-Clock $null; Set-Q (M 5)
    $r = Invoke-DoctorCheckClock
    Write-T 'clock: no Windows Time service -> failed (reported with back-off)' ($r.Status -eq 'failed' -and $r.Detail -match 'not installed') "$($r.Status) $($r.Detail)"
    Reset-Clock; Set-Q (M 177) (M 0.4)
    $r = Invoke-DoctorCheckClock
    Write-T 'clock: 3 minutes slow -> w32tm /resync, measured again (0.4 s) -> repaired, the clock not set by Orbit' ($r.Status -eq 'repaired' -and (Get-Count 'w32tm') -eq 1 -and
        (Get-Count 'setclock') -eq 0 -and $script:DoctorState.clock.skew -eq 0.4 -and $script:DoctorState.clock.fixed_at) "$($r.Status) $($r.Detail)"
    Reset-Clock; Set-Q (M 177) (M 177) (M 0.3)
    $t0 = [datetime]::UtcNow
    $r = Invoke-DoctorCheckClock
    $log = [IO.File]::ReadAllText((Join-Path $pd 'doctor\doctor.log'))
    Write-T 'clock: the resync does not help (no internet) -> set from the Orbit server''s time (now + 177 s), before/after logged' ($r.Status -eq 'repaired' -and (Get-Count 'setclock') -eq 1 -and
        $script:SetTo -and [Math]::Abs(($script:SetTo - $t0).TotalSeconds - 177) -lt 5 -and $script:DoctorState.clock.set_at -and $script:DoctorState.clock.skew -eq 0.3 -and
        $log -match 'setting this PC''s clock from the Orbit server''s time' -and $log -match 'clock: now .* 0\.3 s off') "$($r.Status) $($r.Detail)"
    $script:Calls.Clear(); Set-Q (M 177) (M 177)
    $r = Invoke-DoctorCheckClock   # the same state: set less than an hour ago
    Write-T 'clock: off again within the hour -> failed (back-off), the clock is not set again' ($r.Status -eq 'failed' -and (Get-Count 'setclock') -eq 0 -and $r.Detail -match 'within the hour') "$($r.Status) $($r.Detail)"
    Reset-Clock; $script:Resync = @{ Code = -2147023834; Out = 'The computer did not resync because no time data was available.' }; Set-Q (M -150) (M 0.2)
    $r = Invoke-DoctorCheckClock
    $script:Resync = @{ Code = 0; Out = 'ok' }
    Write-T 'clock: the resync fails (2.5 min fast) -> set from the Orbit server''s time, backwards' ($r.Status -eq 'repaired' -and (Get-Count 'setclock') -eq 1 -and $script:SetTo -lt [datetime]::UtcNow.AddSeconds(-140)) "$($r.Status) $($r.Detail)"
    $insane = @()
    foreach ($case in @(@('server year 2020', (M 177 -Year 2020)), @('samples 9 s apart', (M 177 -Spread 9)), @('one sample only', (M 177 -N 1)), @('more than 24 hours', (M 90000)))) {
        Reset-Clock; Set-Q $case[1] $case[1]
        $rr = Invoke-DoctorCheckClock
        if ($rr.Status -ne 'failed' -or (Get-Count 'setclock') -ne 0) { $insane += "$($case[0]): $($rr.Status) $($rr.Detail)" }
    }
    Write-T 'clock: a server time that does not look right (year < 2026, spread >= 5 s, one sample, > 24 h) -> failed, the clock never touched' ($insane.Count -eq 0) ($insane -join ' / ')
    Reset-Clock; Set-Q (M 177) (M 177)
    $script:DoctorState.clock.set_at = [datetime]::UtcNow.AddMinutes(-10).ToString('yyyy-MM-ddTHH:mm:ssZ')
    $rs = Invoke-DoctorChecks -Only @('clock'); $rs2 = Invoke-DoctorChecks -Only @('clock')
    Write-T 'clock: set 10 minutes ago and off again -> failed, then the check waits (backoff)' ([string]$rs['clock'] -eq 'failed' -and [string]$rs2['clock'] -eq 'backoff' -and (Get-Count 'setclock') -eq 0) "$($rs['clock']) $($rs2['clock'])"
    Reset-Clock; Set-PolicyState -Allowed $true -Skew 400
    $r = Invoke-DoctorCheckClock
    Write-T 'clock: no fresh measure, the policy engine''s (400 s) counts -> w32tm /resync, never a clock set without a fresh server time' ($r.Status -eq 'repaired' -and (Get-Count 'w32tm') -eq 1 -and (Get-Count 'setclock') -eq 0) "$($r.Status) $($r.Detail)"
    Remove-PolicyState; Reset-Clock
    $r = Invoke-DoctorCheckClock
    Write-T 'clock: nothing to compare with -> skipped' ($r.Status -eq 'skipped') "$($r.Status)"
    Save-DoctorState
    Write-T 'clock: the last measure and fix are kept in state.json' ((Read-DoctorState).clock.ContainsKey('skew')) ''
    $script:WmiOk = $false; Reset-Doc
    $r = Invoke-DoctorCheckWmi
    $r2 = Invoke-DoctorCheckWmi
    $script:WmiOk = $true
    Write-T 'wmi: WMI does not answer -> its providers are stopped (the updater''s check), at most once an hour' ($r.Status -eq 'repaired' -and $r2.Status -eq 'waiting' -and
        @($script:Calls | Where-Object { $_ -eq 'wmistop' }).Count -eq 1) "$($r.Status) $($r2.Status)"

    # ---------------------------------------------------------------- never while an install runs; the whole run
    Remove-Item -LiteralPath (Join-Path $pf 'collectors\ips.ps1') -Force
    $il = [IO.File]::Open((Join-Path $pd 'install.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try { $rc = Invoke-OrbitDoctor } finally { $il.Dispose() }
    $st = Read-DoctorState
    Write-T 'safety: while an install runs (install.lock) the run does nothing (busy), not even a file restore' ($rc -eq 0 -and $st.last_result -eq 'busy' -and -not (Test-Path (Join-Path $pf 'collectors\ips.ps1'))) "$($st.last_result)"
    $ul = [IO.File]::Open((Join-Path $pd 'update.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try { $rc = Invoke-OrbitDoctor } finally { $ul.Dispose() }
    Write-T 'safety: while the updater runs (update.lock) -> busy' ((Read-DoctorState).last_result -eq 'busy' -and -not (Test-Path (Join-Path $pf 'collectors\ips.ps1')))
    $script:AgentBusy = $true
    $b = Test-DoctorInstallBusy
    $script:AgentBusy = $false
    $script:Tasks['Orbit Install'] = @{ Exists = $true; Enabled = $true; State = 'running'; LastResult = 267009; LastRunUtc = $null; Xml = 'x'; Sddl = $null }
    $b2 = Test-DoctorInstallBusy
    $script:Tasks.Remove('Orbit Install')
    Write-T 'safety: an installer or updater process, or the install task running, also count as busy' ($b.Busy -and $b2.Busy) "$($b.Why) / $($b2.Why)"
    [IO.File]::WriteAllText($hostsPath, "127.0.0.2`torbit mesh.orbit zabbix.orbit n8n.orbit`t# orbit-agent (test)`r`n")
    $script:Answers = @{ '127.0.0.2' = $true }; $script:Svc = @{}; New-Svc 'OrbitMonitor' 'Running' 'auto' 'Orbit Monitor' $monImage; New-Svc 'W32Time' 'Running' 'manual' 'Windows Time'
    $script:Mesh = [ordered]@{ State = 'running'; StartType = 'auto'; Exe = (Join-Path $meshDir 'MeshAgent.exe') }; $script:Connected = $true
    Remove-Item -LiteralPath (Join-Path $pd 'doctor\state.json') -Force -ErrorAction SilentlyContinue
    $rc = Invoke-OrbitDoctor
    $st = Read-DoctorState
    $log = [IO.File]::ReadAllText((Join-Path $pd 'doctor\doctor.log'))
    Write-T 'run: a whole run repairs the missing file, saves state.json (result, checks) and logs to doctor\doctor.log' ($rc -eq 0 -and $st.last_result -eq 'repaired' -and
        (Test-Path (Join-Path $pf 'collectors\ips.ps1')) -and [string]$st.checks['files'].last -eq 'repaired' -and [string]$st.checks['hosts'].last -eq 'ok' -and
        $log -match 'files: repaired') "$rc $($st.last_result) $(@($st.checks.Keys) -join ',')"
    $rc = Invoke-OrbitDoctor
    Write-T 'run: the next run finds nothing to do -> ok' ((Read-DoctorState).last_result -eq 'ok') "$((Read-DoctorState).last_result)"

    # ---------------------------------------------------------------- the scheduled task definitions (OrbitTasks.ps1)
    $x = [xml](New-OrbitTaskXml -Description 'Orbit: test & <check>' -Arguments '-File "C:\Program Files\Orbit\doctor\Orbit-Doctor.ps1"' -TimeLimit 'PT10M' -BootDelay 'PT3M' -RepeatMinutes 5)
    $ns = New-Object Xml.XmlNamespaceManager($x.NameTable); $ns.AddNamespace('t', 'http://schemas.microsoft.com/windows/2004/02/mit/task')
    $get = { param($p) $n = $x.SelectSingleNode($p, $ns); if ($n) { $n.InnerText } else { $null } }
    Write-T 'task XML: SYSTEM, 3 min after start-up, every 5 min, 10 min at most, one run at a time, escaped text' ((& $get '//t:Principal/t:UserId') -eq 'S-1-5-18' -and
        (& $get '//t:BootTrigger/t:Delay') -eq 'PT3M' -and (& $get '//t:TimeTrigger/t:Repetition/t:Interval') -eq 'PT5M' -and (& $get '//t:Settings/t:ExecutionTimeLimit') -eq 'PT10M' -and
        (& $get '//t:Settings/t:MultipleInstancesPolicy') -eq 'IgnoreNew' -and (& $get '//t:RegistrationInfo/t:Description') -eq 'Orbit: test & <check>' -and
        (& $get '//t:Exec/t:Command') -match 'WindowsPowerShell\\v1\.0\\powershell\.exe$')
    $dpf = Join-Path $Root 'pf-doctor'; New-Item -ItemType Directory -Path (Join-Path $dpf 'doctor') -Force | Out-Null
    $o1 = Repair-OrbitDoctorTask -ProgramDir $dpf
    [IO.File]::WriteAllText((Join-Path $dpf 'doctor\Orbit-Doctor.ps1'), '#')
    $script:Tasks.Remove('Orbit Doctor')
    $o2 = Repair-OrbitDoctorTask -ProgramDir $dpf
    $o3 = Repair-OrbitDoctorTask -ProgramDir $dpf
    $script:Tasks['Orbit Doctor'].Enabled = $false
    $o4 = Repair-OrbitDoctorTask -ProgramDir $dpf
    $script:Tasks['Orbit Doctor'].Xml = 'runs C:\elsewhere\Orbit-Doctor.ps1'
    $o5 = Repair-OrbitDoctorTask -ProgramDir $dpf
    $script:RegisterThrows = $true; $script:Tasks.Remove('Orbit Doctor')
    $o6 = Repair-OrbitDoctorTask -ProgramDir $dpf
    $script:RegisterThrows = $false
    Write-T 'Doctor task: no Doctor -> nothing; gone -> created; there -> ok; disabled -> on; other path -> updated; can''t -> failed (never throws)' (
        (@($o1, $o2, $o3, $o4, $o5, $o6) -join ',') -eq 'no_doctor,created,ok,enabled,updated,failed') (@($o1, $o2, $o3, $o4, $o5, $o6) -join ',')
    $script:Tasks['Orbit Install'] = @{ Exists = $true; Enabled = $true; State = 'running'; LastResult = 267009; LastRunUtc = $null; Xml = 'x'; Sddl = $null }
    $s1 = Start-OrbitInstallTask -Script 'C:\x\Install-Orbit.ps1' -Arguments '-Upgrade'
    $t0 = [datetime]::UtcNow.AddSeconds(-2)
    $w1 = Wait-OrbitInstallTask -StartedUtc $t0 -Until ([datetime]::UtcNow) -PollSeconds 0
    $script:Tasks['Orbit Install'].State = 'ready'; $script:Tasks['Orbit Install'].LastResult = 0; $script:Tasks['Orbit Install'].LastRunUtc = [datetime]::UtcNow
    $w2 = Wait-OrbitInstallTask -StartedUtc $t0 -Until ([datetime]::UtcNow) -PollSeconds 0
    Write-T 'install task: one at a time (busy while one runs); the wait sees it running, then its exit code' ($s1 -eq 'busy' -and -not $w1.Done -and $w2.Done -and $w2.Code -eq 0) "$s1 $($w1.Done) $($w2.Done) $($w2.Code)"
    return
}

# ======================================================================== outside: build the fixture, run the children
$Root = Join-Path $env:TEMP ('orbit-doctor-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]
function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}
function Invoke-Child([string]$Scen) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $PSCommandPath -Inner -Root $Root -Scenario $Scen 2>&1 } finally { $ErrorActionPreference = $old }
    $seen = 0
    foreach ($l in @($out | ForEach-Object { "$_" })) {
        $p = $l.Trim() -split '\|', 3
        if ($p.Count -eq 3 -and ($p[0] -eq 'PASS' -or $p[0] -eq 'FAIL')) { Add-Result $p[1] ($p[0] -eq 'PASS') $p[2]; $seen++ }
        elseif ($l -match 'Exception|error|at line' -and $l -notmatch '^\d{4}-\d\d-\d\d ') { Write-Host "   $l" -ForegroundColor DarkYellow }
    }
    if ($LASTEXITCODE -ne 0 -or $seen -eq 0) { Add-Result "child run '$Scen' ended cleanly" $false "exit $LASTEXITCODE, $seen results" }
}

try {
    # ------------------------------------------------------------ 1. parser
    $bad = @()
    foreach ($f in @('doctor\Orbit-Doctor.ps1', 'doctor\OrbitDoctor.Common.ps1', 'updater\OrbitTasks.ps1', 'updater\OrbitHosts.ps1', 'collectors\doctor.ps1', 'updater\updater.ps1', 'installer\Install-Orbit.ps1', 'updater\OrbitLive.ps1', 'updater\OrbitDoor.ps1')) {
        $errs = $null; $tok = $null
        [void][Management.Automation.Language.Parser]::ParseFile((Join-Path $Agent $f), [ref]$tok, [ref]$errs)
        if ($errs -and @($errs).Count) { $bad += ('{0}: {1}' -f $f, @($errs)[0].Message) }
    }
    $errs = $null; $tok = $null; [void][Management.Automation.Language.Parser]::ParseFile($PSCommandPath, [ref]$tok, [ref]$errs); if ($errs -and @($errs).Count) { $bad += "Test-Doctor.ps1: $(@($errs)[0].Message)" }
    Add-Result 'Orbit Doctor and the changed scripts parse' ($bad.Count -eq 0) ($bad -join '; ')

    # ------------------------------------------------------------ 2. a throw-away update key and root CA (in memory only)
    $rsa = New-Object Security.Cryptography.RSACryptoServiceProvider(3072)
    $rsa.PersistKeyInCsp = $false
    $par = $rsa.ExportParameters($false)
    $sha = [Security.Cryptography.SHA256]::Create()
    $hex = { param([byte[]]$b) -join ($sha.ComputeHash($b) | ForEach-Object { $_.ToString('x2') }) }
    $keyId = (& $hex $par.Modulus).Substring(0, 16)
    $pubJson = ConvertTo-Json -Compress -InputObject ([ordered]@{ alg = 'RSA-PKCS1-SHA256'; key_id = $keyId; n = [Convert]::ToBase64String($par.Modulus); e = [Convert]::ToBase64String($par.Exponent) })
    $sign = { param([byte[]]$Data) ConvertTo-Json -Compress -InputObject ([ordered]@{ alg = 'RSA-PKCS1-SHA256'; key_id = $keyId; sig = [Convert]::ToBase64String($rsa.SignData($Data, 'SHA256')) }) }
    # The children sign a release.json with the same key: a small signer script (the private key stays in this folder).
    $xmlKey = $rsa.ToXmlString($true)
    [IO.File]::WriteAllText((Join-Path $Root 'sign.ps1'), ("param([byte[]]`$Data)`n`$r = New-Object Security.Cryptography.RSACryptoServiceProvider; `$r.PersistKeyInCsp = `$false; `$r.FromXmlString('{0}')`n" -f $xmlKey) +
        ("ConvertTo-Json -Compress -InputObject ([ordered]@{{ alg = 'RSA-PKCS1-SHA256'; key_id = '{0}'; sig = [Convert]::ToBase64String(`$r.SignData(`$Data, 'SHA256')) }})" -f $keyId))
    $caKey = New-Object Security.Cryptography.RSACryptoServiceProvider(2048)
    $caKey.PersistKeyInCsp = $false
    $req = New-Object Security.Cryptography.X509Certificates.CertificateRequest('CN=Orbit Doctor Test Root', $caKey, [Security.Cryptography.HashAlgorithmName]::SHA256, [Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $cert = $req.CreateSelfSigned([DateTimeOffset]::Now.AddDays(-1), [DateTimeOffset]::Now.AddYears(1))
    $caBytes = $cert.Export([Security.Cryptography.X509Certificates.X509ContentType]::Cert)
    Add-Result 'a throw-away RSA-3072 update key and a root CA made in memory (no certificate store)' ($par.Modulus.Length -eq 384 -and $caBytes.Length -gt 100)

    # ------------------------------------------------------------ 3. the package (the way New-OrbitAgentPackage.ps1 builds it)
    $files = [ordered]@{}
    foreach ($sub in @('collectors', 'helper', 'updater', 'policy', 'doctor')) {
        foreach ($f in @(Get-ChildItem -LiteralPath (Join-Path $Agent $sub) -Filter '*.ps1' -File | Sort-Object Name)) { $files["$sub/$($f.Name)"] = [IO.File]::ReadAllBytes($f.FullName) }
    }
    $files['installer/Install-Orbit.ps1'] = [IO.File]::ReadAllBytes((Join-Path $Agent 'installer\Install-Orbit.ps1'))
    $files['installer/update-pubkey.txt'] = (New-Object Text.UTF8Encoding($false)).GetBytes($pubJson)
    $files['installer/bin/orbit-root-ca.crt'] = $caBytes
    Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
    function New-TestRelease([string]$Version, [string]$Dir) {
        $all = [ordered]@{ 'VERSION' = [Text.Encoding]::ASCII.GetBytes("$Version`n") }
        foreach ($k in $files.Keys) { $all[$k] = $files[$k] }
        New-Item -ItemType Directory -Path $Dir -Force | Out-Null
        $zipPath = Join-Path $Dir "orbit-agent-$Version.zip"
        $fs = [IO.File]::Open($zipPath, 'CreateNew', 'ReadWrite', 'None')
        $entries = @()
        try {
            $z = New-Object IO.Compression.ZipArchive -ArgumentList $fs, ([IO.Compression.ZipArchiveMode]::Create), $false
            try {
                foreach ($k in $all.Keys) {
                    $e = $z.CreateEntry($k, [IO.Compression.CompressionLevel]::Optimal); $s = $e.Open()
                    try { $s.Write($all[$k], 0, $all[$k].Length) } finally { $s.Dispose() }
                    $entries += [ordered]@{ path = $k; sha256 = (& $hex $all[$k]); size = $all[$k].Length }
                }
            } finally { $z.Dispose() }
        } finally { $fs.Dispose() }
        $zb = [IO.File]::ReadAllBytes($zipPath)
        $man = [ordered]@{ format = 1; product = 'orbit-agent'; version = $Version; min_installer_version = '0.2.0'; package = "orbit-agent-$Version.zip"
            package_sha256 = (& $hex $zb); package_size = $zb.Length; files = [object[]]$entries }
        try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch { }
        $mb = (New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json -InputObject $man -Depth 5))
        [IO.File]::WriteAllBytes((Join-Path $Dir 'manifest.json'), $mb)
        [IO.File]::WriteAllText((Join-Path $Dir 'manifest.sig'), (& $sign $mb))
    }

    # ------------------------------------------------------------ 4. the fake install
    $pf = Join-Path $Root 'pf'; $pd = Join-Path $Root 'pd'
    New-Item -ItemType Directory -Path $pf, $pd -Force | Out-Null
    foreach ($sub in @('collectors', 'helper', 'updater', 'policy', 'doctor')) {
        New-Item -ItemType Directory -Path (Join-Path $pf $sub) -Force | Out-Null
        Copy-Item -Path (Join-Path $Agent "$sub\*.ps1") -Destination (Join-Path $pf $sub)
    }
    [IO.File]::WriteAllText((Join-Path $pf 'VERSION'), "9.1.0`n", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $pf 'version.txt'), '9.1.0')
    [IO.File]::WriteAllBytes((Join-Path $pf 'update-pubkey.txt'), $files['installer/update-pubkey.txt'])
    [IO.File]::WriteAllBytes((Join-Path $pf 'orbit-root-ca.crt'), $caBytes)
    $uid = -join ((1..32) | ForEach-Object { '{0:x2}' -f (Get-Random -Maximum 256) })
    [IO.File]::WriteAllText((Join-Path $pd 'update-id.txt'), $uid, [Text.Encoding]::ASCII)
    $inst = [ordered]@{ version = '9.1.0'; role = 'pc'; server_ip = '127.0.0.2'; public_ip = ''; dashboard = 'https://orbit:8443'; device_key = 'TEST-DOCTOR-1'; ca_thumbprint = $cert.Thumbprint }
    [IO.File]::WriteAllText((Join-Path $pd 'installed.json'), (ConvertTo-Json $inst -Compress))
    New-TestRelease '9.1.0' (Join-Path $pd 'cache\9.1.0')
    New-TestRelease '9.2.0' (Join-Path $pd 'cache\9.2.0')
    Copy-Item -LiteralPath (Join-Path $pd 'cache\9.1.0') -Destination (Join-Path $Root 'cache-9.1.0') -Recurse
    $hosts = Join-Path $Root 'hosts'
    [IO.File]::WriteAllText($hosts, "127.0.0.1`tlocalhost`r`n")
    $hashes = [ordered]@{}
    foreach ($k in $files.Keys) { $hashes[$k.ToLowerInvariant()] = (& $hex $files[$k]) }
    $fx = [ordered]@{ pf = $pf; pd = $pd; hosts = $hosts; update_id = $uid; thumb = $cert.Thumbprint; hashes = $hashes }
    [IO.File]::WriteAllText((Join-Path $Root 'fixture.json'), (ConvertTo-Json $fx -Depth 4))

    # ------------------------------------------------------------ 5. the checks (child processes)
    Invoke-Child 'main'
    # The engine scenario starts from a fresh copy of the installed files.
    foreach ($sub in @('updater')) { Copy-Item -Path (Join-Path $Agent "$sub\*.ps1") -Destination (Join-Path $pf $sub) -Force }
    Remove-Item -LiteralPath (Join-Path $pd 'doctor') -Recurse -Force -ErrorAction SilentlyContinue
    Invoke-Child 'engine'

    # ------------------------------------------------------------ 6. the orbit.doctor item
    $state = Join-Path $Root 'state-item.json'
    $future = [datetime]::UtcNow.AddHours(1).ToString('o')
    [IO.File]::WriteAllText($state, (ConvertTo-Json -Depth 6 -Compress -InputObject ([ordered]@{
        last_run_at = '2026-10-22T10:00:00Z'; last_result = 'repaired'; version = '0.7.3'; engine = 'the installed files'
        checks = [ordered]@{ files = [ordered]@{ last = 'repaired'; fails = 0 }; hosts = [ordered]@{ last = 'failed'; fails = 2; next_at = $future; detail = 'Orbit does not answer' } }
        repairs = @(1..12 | ForEach-Object { [ordered]@{ at = '2026-10-22T10:00:00Z'; check = 'files'; ok = $true; detail = "r$_" } })
        reported = @([ordered]@{ at = '2026-10-22T10:00:00Z'; check = 'monitor'; detail = 'disabled by OFFICE\amit' })
        mesh = [ordered]@{ stuck = $true }
        clock = [ordered]@{ skew = -12.5; measured_at = '2026-10-22T10:00:00Z'; fixed_at = '2026-10-22T09:30:00Z'; set_at = $null }
        hung = [ordered]@{ times = @([datetime]::UtcNow.AddHours(-1).ToString('yyyy-MM-ddTHH:mm:ssZ'), [datetime]::UtcNow.AddHours(-30).ToString('yyyy-MM-ddTHH:mm:ssZ')); last_restart_at = '2026-10-22T09:00:00Z' } })))
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $j = (& $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $Agent 'collectors\doctor.ps1') -StateFile $state 2>$null) -join '' } finally { $ErrorActionPreference = $old }
    $o = $j | ConvertFrom-Json
    Add-Result 'orbit.doctor: last run, checks, the waiting ones (back-off), the newest 10 repairs, what was only reported, remote stuck, hung-monitor restarts (24 h, last), clock skew and fix' ($o.doctor -and $o.last_result -eq 'repaired' -and
        $o.checks.hosts -eq 'failed' -and @($o.backoff).Count -eq 1 -and $o.backoff[0].check -eq 'hosts' -and $o.backoff[0].fails -eq 2 -and @($o.repairs).Count -eq 10 -and
        $o.repairs[-1].detail -eq 'r12' -and @($o.reported).Count -eq 1 -and $o.remote_stuck -eq $true -and $j.Length -lt 8000 -and
        $o.monitor_hung_24h -eq 1 -and $o.monitor_hung_last_at -eq '2026-10-22T09:00:00Z' -and $o.clock_skew_seconds -eq -12.5 -and $o.clock_fixed_at -eq '2026-10-22T09:30:00Z') $j.Substring(0, [Math]::Min(160, $j.Length))
    try { $j2 = (& $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $Agent 'collectors\doctor.ps1') -StateFile (Join-Path $Root 'none.json') 2>$null) -join '' } finally { $ErrorActionPreference = $old }
    Add-Result 'orbit.doctor: before the first run -> doctor=false, no clock values' (($j2 | ConvertFrom-Json).doctor -eq $false -and $null -eq ($j2 | ConvertFrom-Json).clock_skew_seconds) $j2

    # ------------------------------------------------------------ 7. wiring: conf, template, installer, updater, Live, package
    $conf = [IO.File]::ReadAllText((Join-Path $Agent 'zabbix\zabbix_agent2.d\orbit.conf'))
    $tpl = [IO.File]::ReadAllText((Join-Path (Split-Path -Parent $Agent) 'infra\zabbix\orbit-windows-template.yaml'))
    $blk = [regex]::Match($tpl, '(?ms)^\s+key: orbit\.doctor\s*$.*?(?=^\s+- uuid:|^\s+tags:\s*$)').Value
    Add-Result 'orbit.doctor: in orbit.conf (full powershell.exe path), in the template "Orbit Doctor" (5m, 30s, 7d, text) that "Orbit Windows" links' (
        $conf -match '(?m)^UserParameter=orbit\.doctor,C:\\Windows\\System32\\WindowsPowerShell\\v1\.0\\powershell\.exe .*\\collectors\\doctor\.ps1"\s*$' -and
        $blk -match 'delay: 5m' -and $blk -match 'timeout: 30s' -and $blk -match 'history: 7d' -and $blk -match 'value_type: TEXT' -and
        $tpl -match "(?ms)template: 'Orbit Windows'.*?templates:\s*\r?\n\s+- name: 'Orbit Doctor'")
    $instText = [IO.File]::ReadAllText((Join-Path $Agent 'installer\Install-Orbit.ps1'))
    Add-Result 'installer: copies the doctor folder, registers the Doctor task, saves the task backups, holds install.lock, keeps the MSI and the MeshCentral agent' (
        $instText -match "ProgramSubdirs = @\('collectors', 'helper', 'updater', 'policy', 'doctor'\)" -and $instText -match 'Register-OrbitDoctorTaskStep' -and
        $instText -match 'Save-OrbitTaskBackups -DataDir' -and $instText -match "InstallLockFile = Join-Path \`$DataDir 'install\.lock'" -and
        $instText -match 'Save-OrbitMonitorMsiCache -Msi' -and $instText -match "Save-OrbitMeshAgentCache -DataDir \`$DataDir -Exe \`$mx -Source 'installer'" -and
        $instText -match '\$DoctorTaskName, \$InstallTaskName, \$HelperTaskName')
    $upd = [IO.File]::ReadAllText((Join-Path $Agent 'updater\updater.ps1'))
    $live = [IO.File]::ReadAllText((Join-Path $Agent 'updater\OrbitLive.ps1'))
    Add-Result 'updater and Orbit Live put the Doctor task back; the updater installs through the task "Orbit Install"' ($upd -match 'Repair-OrbitDoctorTask -ProgramDir' -and
        $upd -match 'Invoke-OrbitInstallRun -Stage' -and $live -match 'Invoke-LiveDoctorTaskCheck -NowUtc' -and $live -match 'Repair-OrbitDoctorTask -ProgramDir')
    $pkg = [IO.File]::ReadAllText((Join-Path (Split-Path -Parent $Agent) 'infra\tools\New-OrbitAgentPackage.ps1'))
    $zipTool = [IO.File]::ReadAllText((Join-Path (Split-Path -Parent $Agent) 'infra\tools\New-OrbitInstallerZip.ps1'))
    Add-Result 'the update package and the installer zip carry the doctor folder' ($pkg -match "Add-PkgFolder 'doctor'" -and $zipTool -match "'zabbix', 'doctor'")
    $ver = ([IO.File]::ReadAllText((Join-Path $Agent 'VERSION'))).Trim()
    $common = [IO.File]::ReadAllText((Join-Path $Agent 'collectors\OrbitCommon.ps1'))
    Add-Result "version $ver in VERSION, OrbitCommon.ps1 and Install-Orbit.ps1" ($ver -eq '0.7.9' -and $common -match "OrbitVersion = '0\.7\.9'" -and $instText -match "OrbitVersion   = '0\.7\.9'") $ver
} catch {
    Add-Result 'test run' $false ("{0} (line {1})" -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber)
} finally {
    if (-not $Keep) { Start-Sleep -Milliseconds 300; Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue }
    else { Write-Host "Kept: $Root" }
}

$fail = @($script:Results | Where-Object { $_.Result -eq 'FAIL' }).Count
Write-Host ''
Write-Host ("Result: {0} passed, {1} failed" -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
