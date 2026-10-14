# OrbitVM.Common.ps1
# Shared helpers for the Orbit host scripts. Dot-source it:  . "$PSScriptRoot\OrbitVM.Common.ps1"
# Used by New-OrbitVM.ps1 (operator) and Orbit-VMControl.ps1 (runs as the orbitsvc account).
# Needs VirtualBox 7.1 or later (the option names below are the 7.1+ spellings).

Set-StrictMode -Version 2.0

# Host ports forwarded into the VM (guest ports are always 443/10051/514/162/22/8444).
# Host 443 is NOT used: IIS on this PC serves RD Web Access / RD Gateway on 443 (http.sys). Orbit uses 8443.
# "outside" is the outside door for PCs on other networks (Caddy's 8444 site, docs/setup/outside-door-safety.md).
# Since request 71 it is bound to 127.0.0.1 only (18444 / Alt 19444): the door guard (Orbit-DoorGuard.ps1) owns the
# public side (8444 / Alt 9444, $OrbitDoorPorts below), the port the office firewall forwards to, and hands each
# connection over with the caller's real address. Only rules in $OrbitLoopbackRules are bound to 127.0.0.1.
# Only ONE VM may own a port set at a time.
$script:OrbitPortSets = @{
    Main = [ordered]@{ https = 8443; zabbix = 10051; syslog = 514;  traps = 162;  ssh = 2222; outside = 18444 }
    Alt  = [ordered]@{ https = 9443; zabbix = 20051; syslog = 5514; traps = 5162; ssh = 2223; outside = 19444 }
}
$script:OrbitGuestPorts = [ordered]@{ https = 443; zabbix = 10051; syslog = 514; traps = 162; ssh = 22; outside = 8444 }
$script:OrbitRuleProto  = [ordered]@{ https = 'tcp'; zabbix = 'tcp'; syslog = 'udp'; traps = 'udp'; ssh = 'tcp'; outside = 'tcp' }
$script:OrbitLoopbackRules = @('ssh', 'outside')
# The door guard's public port per port set (the office firewall forwards its one public port here).
$script:OrbitDoorPorts = @{ Main = 8444; Alt = 9444 }

function Get-OrbitRuleHostIp([string]$Rule) {
    if ($script:OrbitLoopbackRules -contains $Rule) { return '127.0.0.1' }
    return ''
}

$script:OrbitVmDefaults = @{
    # 6 GB, not 8: the host is also an RDP server and has only ~9.5 GB free (2026-09-25).
    'orbit-test' = @{ Cpus = 4; MemoryMB = 6144;  DiskGB = 100 }
    'orbit-live' = @{ Cpus = 6; MemoryMB = 10240; DiskGB = 150 }
}

function Get-OrbitVBoxManage {
    [CmdletBinding()]
    param([switch]$AllowMissing)
    $dir = $null
    try {
        $dir = (Get-ItemProperty -Path 'HKLM:\SOFTWARE\Oracle\VirtualBox' -Name InstallDir -ErrorAction Stop).InstallDir
    } catch { $dir = $null }
    if (-not $dir) { $dir = Join-Path $env:ProgramFiles 'Oracle\VirtualBox\' }
    $exe = Join-Path $dir 'VBoxManage.exe'
    if (-not (Test-Path -LiteralPath $exe)) {
        if ($AllowMissing) { return 'VBoxManage.exe' }
        throw "VBoxManage.exe not found at '$exe'. Is VirtualBox installed (Setup-OrbitHost.ps1)?"
    }
    return $exe
}

function Invoke-OrbitVBox {
    <#
      Runs VBoxManage and returns its combined output as one string.
      Throws on a non-zero exit code unless -IgnoreExitCode. With -DryRun it only prints the command.
      The last exit code is kept in $script:OrbitLastVBoxExit.
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [switch]$IgnoreExitCode,
        [switch]$DryRun
    )
    if ($DryRun) {
        Write-Host ("  [DRY-RUN] VBoxManage " + ($Arguments -join ' ')) -ForegroundColor Cyan
        $script:OrbitLastVBoxExit = 0
        return ''
    }
    $exe = Get-OrbitVBoxManage
    # PS 5.1 turns native stderr into error records; keep them as plain text instead.
    $oldPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $exe @Arguments 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $oldPref
    }
    $text = (@($out) | ForEach-Object { "$_" }) -join "`n"
    $script:OrbitLastVBoxExit = $code
    # COM could not reach VirtualBox at all. Never hide this behind -IgnoreExitCode: callers would read it
    # as "no VMs" / "not registered". For orbitsvc it means the VirtualBox COM launch permission is missing
    # (Setup-OrbitHost.ps1 step 'COM launch permission').
    if ($code -ne 0 -and $text -match 'Failed to create the VirtualBox object|E_ACCESSDENIED') {
        throw ("VBoxManage cannot reach VirtualBox as $env:USERNAME (COM access denied): $text")
    }
    if ($code -ne 0 -and -not $IgnoreExitCode) {
        throw ("VBoxManage " + ($Arguments -join ' ') + " failed (exit $code): $text")
    }
    return $text
}

function Get-OrbitVBoxVersion {
    $raw = Invoke-OrbitVBox -Arguments @('--version')
    $m = [regex]::Match($raw, '(\d+)\.(\d+)\.(\d+)')
    if (-not $m.Success) { throw "Could not read the VirtualBox version from '$raw'." }
    return [version]("{0}.{1}.{2}" -f $m.Groups[1].Value, $m.Groups[2].Value, $m.Groups[3].Value)
}

function Assert-OrbitVBoxVersion {
    $v = Get-OrbitVBoxVersion
    if ($v -lt [version]'7.1.0') { throw "VirtualBox $v found; Orbit scripts need 7.1 or later." }
    return $v
}

function Get-OrbitVmInfo {
    # Returns a hashtable of 'showvminfo --machinereadable', or $null if the VM is not registered for this user.
    param([Parameter(Mandatory = $true)][string]$Name)
    $raw = Invoke-OrbitVBox -Arguments @('showvminfo', $Name, '--machinereadable') -IgnoreExitCode
    if ($script:OrbitLastVBoxExit -ne 0) { return $null }
    $info = @{}
    foreach ($line in ($raw -split "`r?`n")) {
        $m = [regex]::Match($line, '^\s*"?([^"=]+)"?=(.*)$')
        if (-not $m.Success) { continue }
        $key = $m.Groups[1].Value
        $val = $m.Groups[2].Value.Trim()
        if ($val.Length -ge 2 -and $val.StartsWith('"') -and $val.EndsWith('"')) { $val = $val.Substring(1, $val.Length - 2) }
        $info[$key] = $val
    }
    return $info
}

function Get-OrbitVmState {
    param([Parameter(Mandatory = $true)][string]$Name)
    $info = Get-OrbitVmInfo -Name $Name
    if ($null -eq $info) { return 'notregistered' }
    if ($info.ContainsKey('VMState')) { return $info['VMState'] }
    return 'unknown'
}

function Get-OrbitVmList {
    param([switch]$Running)
    $cmd = 'vms'
    if ($Running) { $cmd = 'runningvms' }
    $raw = Invoke-OrbitVBox -Arguments @('list', $cmd) -IgnoreExitCode
    $names = @()
    foreach ($line in ($raw -split "`r?`n")) {
        $m = [regex]::Match($line, '^"(.+)"\s+\{[0-9a-fA-F-]+\}')
        if ($m.Success) { $names += $m.Groups[1].Value }
    }
    return $names
}

function Get-OrbitVmHostPorts {
    # Returns objects {Rule, Proto, HostIp, HostPort} for the NAT port forwards of NIC 1.
    param([Parameter(Mandatory = $true)][hashtable]$Info)
    $list = @()
    foreach ($k in $Info.Keys) {
        if ($k -notmatch '^Forwarding\(\d+\)$') { continue }
        $parts = $Info[$k] -split ','
        if ($parts.Count -lt 6) { continue }
        $list += [pscustomobject]@{ Rule = $parts[0]; Proto = $parts[1]; HostIp = $parts[2]; HostPort = [int]$parts[3] }
    }
    return $list
}

function Resolve-OrbitPortSet {
    # Auto: orbit-live -> Main. orbit-test -> Main while orbit-live does not exist yet, else Alt.
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [ValidateSet('Auto', 'Main', 'Alt')][string]$PortSet = 'Auto',
        [Parameter(Mandatory = $true)][string]$VmRoot
    )
    if ($PortSet -ne 'Auto') { return $PortSet }
    if ($Name -eq 'orbit-live') { return 'Main' }
    if (Test-Path -LiteralPath (Join-Path $VmRoot 'VMs\orbit-live')) { return 'Alt' }
    return 'Main'
}

function Set-OrbitNatRules {
    # Replaces the Orbit NAT port-forward rules on NIC 1. The VM must be powered off.
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][ValidateSet('Main', 'Alt')][string]$PortSet,
        [switch]$DryRun
    )
    $set = $script:OrbitPortSets[$PortSet]
    if (-not $DryRun) {
        $info = Get-OrbitVmInfo -Name $Name
        if ($null -eq $info) { throw "VM '$Name' is not registered for this user." }
        foreach ($r in (Get-OrbitVmHostPorts -Info $info)) {
            Invoke-OrbitVBox -Arguments @('modifyvm', $Name, '--nat-pf1', 'delete', $r.Rule) -IgnoreExitCode | Out-Null
        }
    }
    foreach ($rule in $set.Keys) {
        $hostIp = Get-OrbitRuleHostIp $rule   # SSH and the door's inside end only from this host
        $spec = '{0},{1},{2},{3},,{4}' -f $rule, $script:OrbitRuleProto[$rule], $hostIp, $set[$rule], $script:OrbitGuestPorts[$rule]
        Invoke-OrbitVBox -Arguments @('modifyvm', $Name, "--nat-pf1=$spec") -DryRun:$DryRun | Out-Null
    }
}

function Add-OrbitNatRulesLive {
    # Adds the Orbit NAT rules that a RUNNING VM lacks (e.g. "outside", added on 2026-10-06), without a restart:
    # "VBoxManage controlvm <vm> natpf1 <spec>". Rules that exist keep their ports; nothing is deleted.
    # Returns the names of the rules it added (empty when nothing was missing).
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][ValidateSet('Main', 'Alt')][string]$PortSet,
        [switch]$DryRun
    )
    $set = $script:OrbitPortSets[$PortSet]
    $have = @()
    if (-not $DryRun) {
        $info = Get-OrbitVmInfo -Name $Name
        if ($null -eq $info) { throw "VM '$Name' is not registered for this user." }
        $have = @(Get-OrbitVmHostPorts -Info $info)
    }
    $added = @()
    foreach ($rule in $set.Keys) {
        if (@($have | Where-Object { $_.Rule -eq $rule }).Count -gt 0) { continue }
        $proto = $script:OrbitRuleProto[$rule]
        $taken = @($have | Where-Object { $_.Proto -eq $proto -and $_.HostPort -eq $set[$rule] })
        if ($taken.Count -gt 0) { throw ("Host port {0}/{1} is already forwarded by rule '{2}'." -f $proto, $set[$rule], $taken[0].Rule) }
        $hostIp = Get-OrbitRuleHostIp $rule
        $spec = '{0},{1},{2},{3},,{4}' -f $rule, $proto, $hostIp, $set[$rule], $script:OrbitGuestPorts[$rule]
        Invoke-OrbitVBox -Arguments @('controlvm', $Name, 'natpf1', $spec) -DryRun:$DryRun | Out-Null
        $added += $rule
    }
    return $added
}

function Remove-OrbitNatRuleLive {
    # Removes one Orbit NAT rule from a RUNNING VM without a restart ("controlvm <vm> natpf1 delete <rule>").
    # Only "outside" may go this way (undo for PCs on other networks); the office rules stay. Returns $true when removed.
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][ValidateSet('outside')][string]$Rule,
        [switch]$DryRun
    )
    if (-not $DryRun) {
        $info = Get-OrbitVmInfo -Name $Name
        if ($null -eq $info) { throw "VM '$Name' is not registered for this user." }
        if (@(Get-OrbitVmHostPorts -Info $info | Where-Object { $_.Rule -eq $Rule }).Count -eq 0) { return $false }
    }
    Invoke-OrbitVBox -Arguments @('controlvm', $Name, 'natpf1', 'delete', $Rule) -DryRun:$DryRun | Out-Null
    return $true
}

function Set-OrbitDoorRuleLive {
    # The outside door (request 71): makes the running VM's "outside" rule the loopback one of the port set
    # (127.0.0.1:18444 / Alt 19444 -> 8444), so that only the door guard reaches the door and the guard can own the
    # public port. An older rule (any address, host 8444 from 6 Oct) is replaced; no restart. Returns what it did.
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][ValidateSet('Main', 'Alt')][string]$PortSet,
        [switch]$DryRun
    )
    $want = $script:OrbitPortSets[$PortSet]['outside']
    $spec = 'outside,tcp,127.0.0.1,{0},,{1}' -f $want, $script:OrbitGuestPorts['outside']
    if ($DryRun) { Invoke-OrbitVBox -Arguments @('controlvm', $Name, 'natpf1', $spec) -DryRun | Out-Null; return 'dry-run' }
    $info = Get-OrbitVmInfo -Name $Name
    if ($null -eq $info) { throw "VM '$Name' is not registered for this user." }
    $have = @(Get-OrbitVmHostPorts -Info $info | Where-Object { $_.Rule -eq 'outside' })
    if ($have.Count -gt 0 -and $have[0].HostIp -eq '127.0.0.1' -and $have[0].HostPort -eq $want) { return "rule 'outside' already 127.0.0.1:$want" }
    $clash = @(Get-OrbitVmHostPorts -Info $info | Where-Object { $_.Rule -ne 'outside' -and $_.Proto -eq 'tcp' -and $_.HostPort -eq $want })
    if ($clash.Count -gt 0) { throw ("Host port tcp/{0} is already forwarded by rule '{1}'." -f $want, $clash[0].Rule) }
    if ($have.Count -gt 0) { Invoke-OrbitVBox -Arguments @('controlvm', $Name, 'natpf1', 'delete', 'outside') | Out-Null }
    Invoke-OrbitVBox -Arguments @('controlvm', $Name, 'natpf1', $spec) | Out-Null
    return "rule 'outside' is now 127.0.0.1:$want -> $($script:OrbitGuestPorts['outside'])"
}

function Get-OrbitDoorConfig {
    # control\door.json: { enabled, vm, portSet, listenPort, upstreamPort, changedAt, changedBy }. $null when absent.
    param([Parameter(Mandatory = $true)][string]$ControlDir)
    $f = Join-Path $ControlDir 'door.json'
    if (-not (Test-Path -LiteralPath $f)) { return $null }
    try { return (Get-Content -LiteralPath $f -Raw | ConvertFrom-Json) } catch { return $null }
}

function Get-OrbitDoorGuardProcess {
    # The running door guard (from control\door-guard.pid, checked against the process start time), or $null.
    param([Parameter(Mandatory = $true)][string]$ControlDir)
    $f = Join-Path $ControlDir 'door-guard.pid'
    if (-not (Test-Path -LiteralPath $f)) { return $null }
    try {
        $saved = Get-Content -LiteralPath $f -Raw | ConvertFrom-Json
        $p = Get-Process -Id ([int]$saved.pid) -ErrorAction Stop
    } catch { return $null }
    $started = $null
    try { $started = $p.StartTime.ToUniversalTime().ToString('o') } catch { }
    if ($started) { if ($started -ne [string]$saved.started) { return $null } }
    elseif ($p.ProcessName -ne 'powershell') { return $null }   # another account's process (the operator's check): by name
    return $p
}

function Start-OrbitDoorGuard {
    # Starts Orbit-DoorGuard.ps1 (next to this file) as a separate hidden process and records it. Returns the process.
    param(
        [Parameter(Mandatory = $true)][string]$VmRoot,
        [Parameter(Mandatory = $true)][int]$ListenPort,
        [Parameter(Mandatory = $true)][int]$UpstreamPort
    )
    $control = Join-Path $VmRoot 'control'
    $guardScript = Join-Path $PSScriptRoot 'Orbit-DoorGuard.ps1'
    if (-not (Test-Path -LiteralPath $guardScript)) { throw "Missing $guardScript (copy it from infra\host)." }
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $argLine = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -VmRoot "{1}" -ListenPort {2} -UpstreamPort {3}' -f $guardScript, $VmRoot, $ListenPort, $UpstreamPort
    $p = Start-Process -FilePath $ps -ArgumentList $argLine -WindowStyle Hidden -PassThru
    $rec = [ordered]@{ pid = $p.Id; started = $p.StartTime.ToUniversalTime().ToString('o'); listenPort = $ListenPort; upstreamPort = $UpstreamPort }
    Set-Content -LiteralPath (Join-Path $control 'door-guard.pid') -Value ($rec | ConvertTo-Json -Compress) -Encoding UTF8
    return $p
}

function Stop-OrbitDoorGuard {
    param([Parameter(Mandatory = $true)][string]$ControlDir)
    $p = Get-OrbitDoorGuardProcess -ControlDir $ControlDir
    if ($p) { try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch { } }
    Remove-Item -LiteralPath (Join-Path $ControlDir 'door-guard.pid') -Force -ErrorAction SilentlyContinue
    return [bool]$p
}

function Test-OrbitPortListening {
    # True when something on this host accepts TCP connections on 127.0.0.1:$Port within $TimeoutMs.
    param([Parameter(Mandatory = $true)][int]$Port, [int]$TimeoutMs = 1500, [string]$HostName = '127.0.0.1')
    $c = New-Object Net.Sockets.TcpClient
    try {
        $ar = $c.BeginConnect($HostName, $Port, $null, $null)
        if (-not $ar.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
        $c.EndConnect($ar)
        return $true
    } catch { return $false } finally { $c.Close() }
}

function Test-OrbitPortConflict {
    # Returns a list of host ports that VM $Name would use and that another RUNNING VM already uses.
    param([Parameter(Mandatory = $true)][string]$Name)
    $mine = Get-OrbitVmInfo -Name $Name
    if ($null -eq $mine) { return @() }
    $myPorts = Get-OrbitVmHostPorts -Info $mine
    $conflicts = @()
    foreach ($other in (Get-OrbitVmList -Running)) {
        if ($other -eq $Name) { continue }
        $oi = Get-OrbitVmInfo -Name $other
        if ($null -eq $oi) { continue }
        foreach ($p in (Get-OrbitVmHostPorts -Info $oi)) {
            foreach ($q in $myPorts) {
                if ($p.Proto -eq $q.Proto -and $p.HostPort -eq $q.HostPort) {
                    $conflicts += ('{0}/{1} (used by {2})' -f $q.Proto, $q.HostPort, $other)
                }
            }
        }
    }
    return $conflicts
}

function Write-OrbitLog {
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string]$Message)
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    try {
        if ((Test-Path -LiteralPath $Path) -and ((Get-Item -LiteralPath $Path).Length -gt 5MB)) {
            Move-Item -LiteralPath $Path -Destination ($Path + '.1') -Force
        }
    } catch { }
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $env:USERNAME, $Message
    Add-Content -LiteralPath $Path -Value $line -Encoding UTF8
    Write-Host $line
}

function Write-OrbitUtf8NoBom {
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string]$Text)
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Text, $enc)
}
