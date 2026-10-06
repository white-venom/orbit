# OrbitVM.Common.ps1
# Shared helpers for the Orbit host scripts. Dot-source it:  . "$PSScriptRoot\OrbitVM.Common.ps1"
# Used by New-OrbitVM.ps1 (operator) and Orbit-VMControl.ps1 (runs as the orbitsvc account).
# Needs VirtualBox 7.1 or later (the option names below are the 7.1+ spellings).

Set-StrictMode -Version 2.0

# Host ports forwarded into the VM (guest ports are always 443/10051/514/162/22/8444).
# Host 443 is NOT used: IIS on this PC serves RD Web Access / RD Gateway on 443 (http.sys). Orbit uses 8443.
# "outside" is the agents-only entrance for PCs on other networks (Caddy's 8444 site; the office firewall
# forwards its public 8443 there, docs/setup/outside-networks.md).
# Only ONE VM may own a port set at a time.
$script:OrbitPortSets = @{
    Main = [ordered]@{ https = 8443; zabbix = 10051; syslog = 514;  traps = 162;  ssh = 2222; outside = 8444 }
    Alt  = [ordered]@{ https = 9443; zabbix = 20051; syslog = 5514; traps = 5162; ssh = 2223; outside = 9444 }
}
$script:OrbitGuestPorts = [ordered]@{ https = 443; zabbix = 10051; syslog = 514; traps = 162; ssh = 22; outside = 8444 }
$script:OrbitRuleProto  = [ordered]@{ https = 'tcp'; zabbix = 'tcp'; syslog = 'udp'; traps = 'udp'; ssh = 'tcp'; outside = 'tcp' }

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
        $hostIp = ''
        if ($rule -eq 'ssh') { $hostIp = '127.0.0.1' }   # SSH only from this host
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
        $hostIp = ''
        if ($rule -eq 'ssh') { $hostIp = '127.0.0.1' }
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
