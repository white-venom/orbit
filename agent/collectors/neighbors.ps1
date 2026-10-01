# neighbors.ps1 - Zabbix key orbit.neighbors (every 15 min, agent 0.2.4)
# The PC's IPv4 neighbour (ARP) table on its physical network cards: the other devices it has talked to on its own
# LANs, each with its MAC address. The Orbit backend merges the tables of all approved PCs into network discovery
# ("Unknown devices" on the Pending page). That works although the Orbit VM sits behind VirtualBox NAT, where a scan
# from the VM can't tell real devices from empty addresses.
#
# Output: {"collected_at":"...","source":"api","neighbors":[{"ip":"192.168.5.1","mac":"00:09:0F:AA:BB:CC",
#          "state":"reachable","interface":"Ethernet"}]}
#   state: reachable (confirmed in the last minute or so) | stale (learned earlier, not confirmed since; Probe and
#          Delay count as stale) | permanent (a static entry). Unreachable and incomplete entries are skipped.
# Skipped: broadcast, multicast, 0.0.0.0, link-local, the PC's own addresses, addresses outside the card's subnet,
# MACs that are all zero / broadcast / multicast, and virtual / VPN adapters (a Hyper-V vEthernet card counts only
# when it has a default gateway, i.e. it is the host's real LAN card behind an external switch).
# At most -Max entries (reachable first). Read-only, no network traffic, works as a normal user.
#
# Source: GetIpNetTable2 (iphlpapi, the data behind Get-NetNeighbor without loading the NetTCPIP module; compiled
# once and cached like the other collectors). Fallback: arp.exe -a (no reachability there: dynamic = stale).

param([int]$Max = 1024, [switch]$ForceArp)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$src = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

namespace OrbitAgent {
public static class Neighbors {
    [DllImport("iphlpapi.dll", ExactSpelling = true)]
    static extern int GetIpNetTable2(ushort family, out IntPtr table);
    [DllImport("iphlpapi.dll", ExactSpelling = true)]
    static extern void FreeMibTable(IntPtr memory);

    // MIB_IPNET_TABLE2: NumEntries (ULONG), then MIB_IPNET_ROW2[] at offset 8 (the rows hold a ULONG64).
    // MIB_IPNET_ROW2, 88 bytes: Address SOCKADDR_INET @0 (family @0, IPv4 address @4), InterfaceIndex @28,
    // InterfaceLuid @32, PhysicalAddress[32] @40, PhysicalAddressLength @72, State @76, Flags @80, ReachabilityTime @84.
    const int RowSize = 88;

    // One line per IPv4 entry: "ip|mac|state|ifIndex" (mac "AA:BB:..", state = NL_NEIGHBOR_STATE 0..6).
    public static string[] Read() {
        IntPtr table;
        int rc = GetIpNetTable2(2, out table);   // AF_INET
        if (rc != 0) throw new System.ComponentModel.Win32Exception(rc);
        try {
            int n = Marshal.ReadInt32(table);
            var rows = new List<string>(n);
            long first = table.ToInt64() + 8;
            var ip = new byte[4];
            for (int i = 0; i < n; i++) {
                IntPtr r = new IntPtr(first + (long)i * RowSize);
                if (Marshal.ReadInt16(r) != 2) continue;
                Marshal.Copy(new IntPtr(r.ToInt64() + 4), ip, 0, 4);
                int ifIndex = Marshal.ReadInt32(r, 28);
                int macLen = Marshal.ReadInt32(r, 72);
                int state = Marshal.ReadInt32(r, 76);
                string mac = "";
                if (macLen > 0 && macLen <= 32) {
                    var m = new byte[macLen];
                    Marshal.Copy(new IntPtr(r.ToInt64() + 40), m, 0, macLen);
                    mac = BitConverter.ToString(m).Replace('-', ':');
                }
                rows.Add(string.Format("{0}.{1}.{2}.{3}|{4}|{5}|{6}", ip[0], ip[1], ip[2], ip[3], mac, state, ifIndex));
            }
            return rows.ToArray();
        } finally { FreeMibTable(table); }
    }
}
}
'@

# IPv4 math in [long]: PowerShell 5.1 reads 0xFFFFFFFF as the Int32 -1.
$U32 = [long]4294967295
function ConvertTo-IpUInt([string]$Ip) {
    $b = [System.Net.IPAddress]::Parse($Ip).GetAddressBytes()
    return ([long]$b[0] -shl 24) -bor ([long]$b[1] -shl 16) -bor ([long]$b[2] -shl 8) -bor [long]$b[3]
}

# ---- the PC's own LAN cards: ifIndex -> name + IPv4 subnets
$virtualNic = 'VirtualBox|VMware|VPN|TAP-|TAP Adapter|Tunnel|Npcap|Loopback|Bluetooth|WAN Miniport|Fortinet|Forti|AnyConnect|WireGuard|OpenVPN|Sophos|GlobalProtect|ZeroTier|Tailscale|Hamachi|Wi-Fi Direct|Kernel Debug|Host-Only|WSL|Default Switch'
$lanTypes = @('Ethernet', 'GigabitEthernet', 'FastEthernetT', 'FastEthernetFx', 'Ethernet3Megabit', 'Wireless80211')
$cards = @{}
$own = @{}
foreach ($nic in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
    try {
        $props = $nic.GetIPProperties()
        foreach ($u in $props.UnicastAddresses) {
            if ($u.Address.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) { $own[$u.Address.ToString()] = $true }
        }
        if ($nic.OperationalStatus -ne [System.Net.NetworkInformation.OperationalStatus]::Up) { continue }
        if ($lanTypes -notcontains [string]$nic.NetworkInterfaceType) { continue }
        if ($nic.Description -match $virtualNic -or $nic.Name -match $virtualNic) { continue }
        $gw = @($props.GatewayAddresses | Where-Object { $_.Address.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork -and $_.Address.ToString() -ne '0.0.0.0' })
        # Hyper-V: the vEthernet card of an external switch carries the host's LAN address (it has the gateway);
        # internal / private switches don't.
        if ($nic.Description -match 'Hyper-V' -and $gw.Count -eq 0) { continue }
        $v4 = $null
        try { $v4 = $props.GetIPv4Properties() } catch { }
        if ($null -eq $v4) { continue }
        $nets = New-Object System.Collections.ArrayList
        foreach ($u in $props.UnicastAddresses) {
            $a = $u.Address
            if ($a.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) { continue }
            $s = $a.ToString()
            if ($s.StartsWith('169.254.')) { continue }
            $prefix = 0
            try { $prefix = [int]$u.PrefixLength } catch { }
            if ($prefix -lt 8 -or $prefix -gt 30) { continue }
            $mask = ($U32 -shl (32 - $prefix)) -band $U32
            $netAddr = (ConvertTo-IpUInt $s) -band $mask
            [void]$nets.Add(@{ Net = $netAddr; Mask = $mask; Bcast = ($netAddr -bor ((-bnot $mask) -band $U32)) })
        }
        if ($nets.Count -gt 0) { $cards[[int]$v4.Index] = @{ Name = $nic.Name; Nets = $nets } }
    } catch { }
}

# ---- read the table
$source = 'api'
$raw = @()
if (-not $ForceArp) {
    try {
        Import-OrbitType -Name 'OrbitAgent.Neighbors' -Source $src
        $raw = @([OrbitAgent.Neighbors]::Read())
    } catch { $source = 'arp' }
} else { $source = 'arp' }
if ($source -eq 'arp') {
    # arp.exe by its full path (collectors run as SYSTEM: no PATH lookup). "Interface: 192.168.5.67 --- 0x5" then
    # "  192.168.5.1   00-09-0f-aa-bb-cc   dynamic". The type word is translated on other Windows languages;
    # only "stat..." (static / statisch / statique) is told apart.
    $arp = Join-Path $env:SystemRoot 'System32\ARP.EXE'
    $if = -1
    $lines = @()
    try { $lines = @(& $arp -a 2>$null) } catch { }
    foreach ($l in $lines) {
        try {
            if ($l -match '^\S.*?\d+\.\d+\.\d+\.\d+\s+-+\s+0x([0-9a-fA-F]+)') { $if = [Convert]::ToInt32($Matches[1], 16); continue }
            if ($if -ge 0 -and $l -match '^\s+(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s+(\S+)') {
                $aIp = $Matches[1]; $aMac = $Matches[2].ToUpper().Replace('-', ':'); $aType = $Matches[3]
                $st = if ($aType -match '^(?i)stat') { 6 } else { 4 }
                $raw += ('{0}|{1}|{2}|{3}' -f $aIp, $aMac, $st, $if)
            }
        } catch { }
    }
}

# ---- filter
$stateNames = @{ 2 = 'stale'; 3 = 'stale'; 4 = 'stale'; 5 = 'reachable'; 6 = 'permanent' }   # 0 unreachable, 1 incomplete: skipped
$rank = @{ reachable = 0; stale = 1; permanent = 2 }
$seen = @{}
$rows = New-Object System.Collections.ArrayList
foreach ($line in $raw) {
    try {
        $p = ([string]$line).Split('|')
        if ($p.Count -ne 4) { continue }
        $ip = $p[0]; $mac = $p[1]; $state = 0; $ifIndex = -1
        if (-not [int]::TryParse($p[2], [ref]$state) -or -not [int]::TryParse($p[3], [ref]$ifIndex)) { continue }
        if (-not $stateNames.ContainsKey($state)) { continue }
        $card = $cards[$ifIndex]
        if ($null -eq $card) { continue }
        if ($mac -notmatch '^[0-9A-F]{2}(:[0-9A-F]{2}){5}$' -or $mac -eq '00:00:00:00:00:00') { continue }
        if (([Convert]::ToInt32($mac.Substring(0, 2), 16) -band 1) -ne 0) { continue }   # multicast / broadcast MAC
        if ($own.ContainsKey($ip) -or $ip -eq '0.0.0.0' -or $ip.StartsWith('169.254.')) { continue }
        $n = ConvertTo-IpUInt $ip
        if ($n -ge [long]3758096384) { continue }   # 224.0.0.0 and up: multicast, reserved, 255.255.255.255
        $inNet = $false
        foreach ($net in $card.Nets) {
            if (($n -band $net.Mask) -eq $net.Net -and $n -ne $net.Net -and $n -ne $net.Bcast) { $inNet = $true; break }
        }
        if (-not $inNet) { continue }
        $k = "$ip|$mac"
        if ($seen.ContainsKey($k)) { continue }
        $seen[$k] = $true
        [void]$rows.Add([pscustomobject]@{ ip = $ip; mac = $mac; state = $stateNames[$state]; interface = $card.Name; _n = $n })
    } catch { }
}

$sorted = @($rows | Sort-Object -Property @{ Expression = { $rank[$_.state] } }, @{ Expression = { $_._n } } | Select-Object -First ([Math]::Max(0, $Max)))
$out = New-Object System.Collections.ArrayList
foreach ($r in $sorted) { [void]$out.Add([ordered]@{ ip = $r.ip; mac = $r.mac; state = $r.state; interface = $r.interface }) }
Write-OrbitJson ([ordered]@{ collected_at = (Get-OrbitNowIso); source = $source; neighbors = $out.ToArray() })
