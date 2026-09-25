# internet.ps1 - Zabbix key orbit.internet (every 60s)
# Prints exactly one of: internet_ok | lan_only | offline   (contract enum internet_state)
#   offline     : no usable IPv4 address, or neither the default gateway nor anything outside answers
#   lan_only    : gateway answers (ICMP or ARP) but fewer than 2 of the 3 outside checks pass
#   internet_ok : at least 2 of 3 independent outside checks pass
# Outside checks (run in parallel, each <= 1.5 s, whole script bounded):
#   1. TCP 443 to 1.1.1.1   2. TCP 443 to 8.8.8.8
#   3. HTTP GET http://www.msftconnecttest.com/connecttest.txt == "Microsoft Connect Test"
# Checks go direct (no proxy), so a PC that reaches the internet only through a web proxy shows lan_only.
# Use -Detail to print a JSON breakdown instead (for troubleshooting). Read-only.

param([switch]$Detail, [int]$TimeoutMs = 1500)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$src = @'
using System;
using System.Net;
using System.Net.Sockets;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
using System.Threading.Tasks;

namespace OrbitAgent {
public static class NetCheck {
    [DllImport("iphlpapi.dll", ExactSpelling = true)]
    static extern int SendARP(uint destIp, uint srcIp, byte[] macAddr, ref uint physAddrLen);

    public static bool Tcp(string ip, int port, int ms) {
        try {
            using (var c = new TcpClient()) {
                var t = c.ConnectAsync(IPAddress.Parse(ip), port);
                return t.Wait(ms) && c.Connected;
            }
        } catch { return false; }
    }

    public static bool Http(string url, string expect, int ms) {
        try {
            var req = (HttpWebRequest)WebRequest.Create(url);
            req.Proxy = null;
            req.Timeout = ms; req.ReadWriteTimeout = ms;
            req.AllowAutoRedirect = false;
            req.UserAgent = "OrbitAgent";
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var sr = new System.IO.StreamReader(resp.GetResponseStream())) {
                var body = sr.ReadToEnd();
                return resp.StatusCode == HttpStatusCode.OK && body.Trim() == expect;
            }
        } catch { return false; }
    }

    public static bool Ping(string ip, int ms) {
        try { using (var p = new Ping()) { return p.Send(ip, ms).Status == IPStatus.Success; } }
        catch { return false; }
    }

    public static bool Arp(string ip) {
        try {
            var bytes = IPAddress.Parse(ip).GetAddressBytes();
            uint dest = BitConverter.ToUInt32(bytes, 0);
            var mac = new byte[6]; uint len = 6;
            return SendARP(dest, 0, mac, ref len) == 0 && len > 0;
        } catch { return false; }
    }

    // Returns [tcp1, tcp2, http, gwPing, gwArp] (1 = pass). Never waits longer than totalMs.
    public static int[] Run(string gateway, int eachMs, int totalMs) {
        var tasks = new Task<bool>[5];
        tasks[0] = Task.Run(() => Tcp("1.1.1.1", 443, eachMs));
        tasks[1] = Task.Run(() => Tcp("8.8.8.8", 443, eachMs));
        tasks[2] = Task.Run(() => Http("http://www.msftconnecttest.com/connecttest.txt", "Microsoft Connect Test", eachMs));
        tasks[3] = Task.Run(() => gateway != null && Ping(gateway, Math.Min(eachMs, 800)));
        tasks[4] = Task.Run(() => gateway != null && Arp(gateway));
        try { Task.WaitAll(tasks, totalMs); } catch { }
        var r = new int[5];
        for (int i = 0; i < 5; i++) {
            var t = tasks[i];
            r[i] = (t.Status == TaskStatus.RanToCompletion && t.Result) ? 1 : 0;
        }
        return r;
    }
}
}
'@

$state = 'offline'
$info = [ordered]@{ ip = $null; gateway = $null; checks = $null }
try {
    # Usable IPv4 + default gateway from interfaces that are up.
    $ip = $null; $gw = $null
    foreach ($nic in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
        if ($nic.OperationalStatus -ne 'Up') { continue }
        if ($nic.NetworkInterfaceType -eq 'Loopback' -or $nic.NetworkInterfaceType -eq 'Tunnel') { continue }
        $p = $nic.GetIPProperties()
        $v4 = @($p.UnicastAddresses | Where-Object { $_.Address.AddressFamily -eq 'InterNetwork' -and -not $_.Address.ToString().StartsWith('169.254.') })
        if ($v4.Count -eq 0) { continue }
        $g = @($p.GatewayAddresses | Where-Object { $_.Address.AddressFamily -eq 'InterNetwork' -and $_.Address.ToString() -ne '0.0.0.0' })
        if (-not $ip) { $ip = $v4[0].Address.ToString() }
        if ($g.Count -gt 0 -and -not $gw) { $ip = $v4[0].Address.ToString(); $gw = $g[0].Address.ToString() }
    }
    $info.ip = $ip; $info.gateway = $gw

    if ($ip) {
        Import-OrbitType -Name 'OrbitAgent.NetCheck' -Source $src
        $r = [OrbitAgent.NetCheck]::Run($gw, $TimeoutMs, $TimeoutMs + 200)
        $outside = $r[0] + $r[1] + $r[2]
        $gwOk = ($r[3] + $r[4]) -gt 0
        $info.checks = [ordered]@{ tcp_1_1_1_1 = [bool]$r[0]; tcp_8_8_8_8 = [bool]$r[1]; http_msft = [bool]$r[2]; gateway_ping = [bool]$r[3]; gateway_arp = [bool]$r[4] }
        if ($outside -ge 2) { $state = 'internet_ok' }
        elseif ($gwOk -or $outside -ge 1) { $state = 'lan_only' }
        else { $state = 'offline' }
    }
} catch {
    $state = 'offline'
    $info.error = $_.Exception.Message
}

if ($Detail) { $info.state = $state; Write-OrbitJson $info }
else { [Console]::Out.Write($state) }
