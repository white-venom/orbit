# ips.ps1 - Zabbix key orbit.ips (every 10m)
# All IPv4 and non-link-local IPv6 addresses per active interface. Feeds DeviceDetail.ips
# and DeviceSummary.primary_ip (first IPv4 entry that has a gateway).
# Uses .NET NetworkInterface (no WMI) so it is fast. Read-only.

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$nics = [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()
$rows = New-Object System.Collections.ArrayList

foreach ($nic in $nics) {
    if ($nic.OperationalStatus -ne [System.Net.NetworkInformation.OperationalStatus]::Up) { continue }
    $t = $nic.NetworkInterfaceType
    if ($t -eq [System.Net.NetworkInformation.NetworkInterfaceType]::Loopback -or
        $t -eq [System.Net.NetworkInformation.NetworkInterfaceType]::Tunnel) { continue }

    $props = $nic.GetIPProperties()
    $mac = $null
    $raw = $nic.GetPhysicalAddress().GetAddressBytes()
    if ($raw.Length -gt 0) { $mac = (($raw | ForEach-Object { $_.ToString('X2') }) -join ':') }

    $dhcp = $false
    try { $dhcp = [bool]$props.GetIPv4Properties().IsDhcpEnabled } catch { }

    $gw4 = $null; $gw6 = $null
    foreach ($g in $props.GatewayAddresses) {
        $a = $g.Address
        if ($a.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) {
            if (-not $gw4 -and $a.ToString() -ne '0.0.0.0') { $gw4 = $a.ToString() }
        } elseif (-not $gw6 -and -not $a.Equals([System.Net.IPAddress]::IPv6Any)) {
            $gw6 = ($a.ToString() -replace '%\d+$', '')
        }
    }

    foreach ($u in $props.UnicastAddresses) {
        $a = $u.Address
        $isV4 = $a.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork
        if (-not $isV4) {
            if ($a.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetworkV6) { continue }
            if ($a.IsIPv6LinkLocal -or $a.Equals([System.Net.IPAddress]::IPv6Loopback)) { continue }
        }
        $prefix = $null
        try { $prefix = [int]$u.PrefixLength } catch { }
        [void]$rows.Add([ordered]@{
            interface   = $nic.Name
            description = $nic.Description
            family      = if ($isV4) { 'ipv4' } else { 'ipv6' }
            ip          = ($a.ToString() -replace '%\d+$', '')
            prefix      = $prefix
            mac         = $mac
            gateway     = if ($isV4) { $gw4 } else { $gw6 }
            dhcp        = $dhcp
            apipa       = [bool]($isV4 -and $a.ToString().StartsWith('169.254.'))
            speed_mbps  = $(try { if ($nic.Speed -gt 0) { [int64]($nic.Speed / 1000000) } else { $null } } catch { $null })
        })
    }
}

# IPv4 with a gateway first, so the backend can take items[0] as primary_ip.
$sorted = @($rows | Sort-Object -Property @{ Expression = { if ($_.family -eq 'ipv4' -and $_.gateway) { 0 } elseif ($_.family -eq 'ipv4') { 1 } else { 2 } } }, @{ Expression = { $_.interface } })
Write-OrbitJson $sorted
