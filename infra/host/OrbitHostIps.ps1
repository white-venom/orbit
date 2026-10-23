#Requires -Version 5.1
<#
.SYNOPSIS
    The Orbit PC's own private IPv4 addresses, for ORBIT_HOST_IPS (dot-sourced by Update-OrbitVM.ps1).

.DESCRIPTION
    The dashboard answers by IP only on the addresses listed in ORBIT_HOST_IPS (infra/docker-compose.yml, caddy).
    A new office cable (a new subnet on this PC) needs its address there, or https://<that address>:8443 shows an empty
    page. Get-OrbitHostIps reads them at each deploy:
      - only private addresses (10/8, 172.16/12, 192.168/16); never 169.254.* or 127.*;
      - only adapters that are Up with a real cable (a hardware adapter): not VirtualBox, vEthernet (Hyper-V), TAP or
        loopback adapters;
      - the -First address (default 192.168.5.67) stays first when the PC has it; the rest follow in address order.
    The answer is "a, b, c" (comma and space), or '' when nothing could be read (the caller then keeps the old value).
    Select-OrbitHostIps takes plain records so a test can feed it without a network.
#>

function Test-OrbitPrivateIpv4([string]$Ip) {
    $o = $Ip.Split('.')
    if ($o.Count -ne 4) { return $false }
    foreach ($x in $o) { if ($x -notmatch '^\d{1,3}$' -or [int]$x -gt 255) { return $false } }
    $a = [int]$o[0]; $b = [int]$o[1]
    if ($a -eq 127) { return $false }
    if ($a -eq 169 -and $b -eq 254) { return $false }
    return ($a -eq 10) -or ($a -eq 192 -and $b -eq 168) -or ($a -eq 172 -and $b -ge 16 -and $b -le 31)
}

function Select-OrbitHostIps([object[]]$Records, [string]$First = '192.168.5.67') {
    # Each record: IPAddress, Description (adapter), Hardware ($true for a physical adapter), Up ($true when connected).
    $skip = 'VirtualBox|vEthernet|Hyper-V|TAP|Loopback|Virtual|VPN|Host-Only|Tunnel|Pseudo'
    $found = New-Object System.Collections.Generic.List[string]
    foreach ($r in $Records) {
        if (-not $r.Up -or -not $r.Hardware) { continue }
        if ([string]$r.Description -match $skip) { continue }
        $ip = [string]$r.IPAddress
        if (-not (Test-OrbitPrivateIpv4 $ip)) { continue }
        if (-not $found.Contains($ip)) { $found.Add($ip) }
    }
    if ($found.Count -eq 0) { return '' }
    $sorted = @($found | Sort-Object { [Version]$_ })
    $ordered = @()
    if ($sorted -contains $First) { $ordered += $First }
    $ordered += @($sorted | Where-Object { $_ -ne $First })
    return ($ordered -join ', ')
}

function Get-OrbitHostIps([string]$First = '192.168.5.67') {
    try {
        $adapters = @(Get-NetAdapter -ErrorAction Stop)
        $records = foreach ($a in $adapters) {
            foreach ($ip in @(Get-NetIPAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue)) {
                if ($ip.AddressState -and [string]$ip.AddressState -ne 'Preferred') { continue }
                [pscustomobject]@{
                    IPAddress   = [string]$ip.IPAddress
                    Description = ([string]$a.Name + ' ' + [string]$a.InterfaceDescription)
                    Hardware    = [bool]$a.HardwareInterface
                    Up          = ([string]$a.Status -eq 'Up')
                }
            }
        }
        return (Select-OrbitHostIps @($records) $First)
    } catch {
        return ''
    }
}
