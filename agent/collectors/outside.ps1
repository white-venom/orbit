# outside.ps1 - Zabbix key orbit.outside (every 2 min, only on the outside-checker PC)
# One branch PC with its own broadband checks the head office's static IPs "from outside".
# Targets come from C:\ProgramData\Orbit\outside-targets.json (written by Install-Orbit.ps1 -OutsideChecker):
#   [{"ip":"203.0.113.10","ports":[443,3389]}, ...]      (a plain "203.0.113.10" string also works)
# For each IP, all in parallel: ICMP echo (2 tries, 800 ms each) and a TCP connect to each port (1 s).
# The whole run is bounded (-TotalMs, default 7000) and never hangs. No admin rights needed.
# Output (compact JSON):
#   {"checked_at":"..Z","source_public_ip":"198.51.100.7"|null,
#    "targets":[{"ip":"203.0.113.10","ping_ok":true,"ping_ms":14|null,"ports":[{"port":443,"open":true}]}]}
# source_public_ip is best effort (HTTPS GET https://api.ipify.org, 2 s); null when it fails.
# No targets file -> {"checked_at":..,"source_public_ip":null,"targets":[],"error":"no targets file"} and no network traffic.

param(
    [string]$TargetsFile,
    [switch]$SkipPublicIp,
    [int]$TotalMs = 7000
)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$MaxTargets = 32
$MaxPortsPerTarget = 8
$PingTries = 2
$PingTimeoutMs = 800
$TcpTimeoutMs = 1000
$PublicIpUrl = 'https://api.ipify.org'
$PublicIpTimeoutMs = 2000

$src = @'
using System;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Net.NetworkInformation;
using System.Threading.Tasks;

namespace OrbitAgent {
public static class OutsideCheck {
    public static string PublicIp;

    static async Task<long> PingAsync(string ip, int tries, int ms) {
        for (int i = 0; i < tries; i++) {
            try {
                using (var p = new Ping()) {
                    var r = await p.SendPingAsync(IPAddress.Parse(ip), ms);
                    if (r.Status == IPStatus.Success) return r.RoundtripTime;
                }
            } catch { }
        }
        return -1;
    }

    static async Task<long> TcpAsync(string ip, int port, int ms) {
        var addr = IPAddress.Parse(ip);
        var c = new TcpClient(addr.AddressFamily);
        try {
            var t = c.ConnectAsync(addr, port);
            // Observe a late failure so it is never reported as unobserved.
            Task observer = t.ContinueWith(x => { var ignored = x.Exception; }, TaskContinuationOptions.OnlyOnFaulted);
            var done = await Task.WhenAny(t, Task.Delay(ms));
            return (done == t && t.Status == TaskStatus.RanToCompletion && c.Connected) ? 1 : 0;
        } catch { return 0; }
        finally { try { c.Close(); } catch { } }
    }

    static string GetPublicIp(string url, int ms) {
        try {
            ServicePointManager.SecurityProtocol = ServicePointManager.SecurityProtocol | SecurityProtocolType.Tls12;
            var req = (HttpWebRequest)WebRequest.Create(url);
            req.Proxy = null;
            req.Timeout = ms; req.ReadWriteTimeout = ms;
            req.AllowAutoRedirect = false;
            req.UserAgent = "OrbitAgent";
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var sr = new StreamReader(resp.GetResponseStream())) {
                var body = sr.ReadToEnd().Trim();
                IPAddress a;
                if (resp.StatusCode == HttpStatusCode.OK && body.Length <= 45 && IPAddress.TryParse(body, out a)) return a.ToString();
            }
        } catch { }
        return null;
    }

    // ips[i]/ports[i] describe job i: port 0 = ping, otherwise a TCP connect.
    // Result per job: ping -> round-trip ms or -1; tcp -> 1 open / 0 closed. Unfinished jobs -> -1 / 0.
    public static long[] Run(string[] ips, int[] ports, int pingTries, int pingMs, int tcpMs, int totalMs, string ipUrl, int ipMs) {
        PublicIp = null;
        var jobs = new Task<long>[ips.Length];
        for (int i = 0; i < ips.Length; i++) {
            string ip = ips[i]; int port = ports[i];
            jobs[i] = port == 0 ? PingAsync(ip, pingTries, pingMs) : TcpAsync(ip, port, tcpMs);
        }
        Task<string> pub = null;
        if (!string.IsNullOrEmpty(ipUrl)) pub = Task.Run(() => GetPublicIp(ipUrl, ipMs));

        var all = new Task[jobs.Length + (pub == null ? 0 : 1)];
        Array.Copy(jobs, all, jobs.Length);
        if (pub != null) all[jobs.Length] = pub;
        try { Task.WaitAll(all, totalMs); } catch { }

        var r = new long[jobs.Length];
        for (int i = 0; i < jobs.Length; i++) {
            var t = jobs[i];
            if (t.Status == TaskStatus.RanToCompletion) r[i] = t.Result;
            else r[i] = ports[i] == 0 ? -1 : 0;
        }
        if (pub != null && pub.Status == TaskStatus.RanToCompletion) PublicIp = pub.Result;
        return r;
    }
}
}
'@

$result = [ordered]@{ checked_at = (Get-OrbitNowIso); source_public_ip = $null; targets = @() }
try {
    if (-not $TargetsFile) { $TargetsFile = Join-Path (Get-OrbitDataDir) 'outside-targets.json' }
    if (-not (Test-Path -LiteralPath $TargetsFile)) {
        $result.error = 'no targets file'
    } else {
        # Read and validate the target list: valid IPs only, ports 1-65535, capped counts, duplicates merged.
        $raw = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($TargetsFile))
        $targets = New-Object System.Collections.ArrayList
        $seen = @{}
        foreach ($t in $raw) {
            if ($null -eq $t) { continue }
            $ipText = $null; $portList = @()
            if ($t -is [string]) { $ipText = $t }
            else {
                if ($t.PSObject.Properties['ip']) { $ipText = [string]$t.ip }
                if ($t.PSObject.Properties['ports'] -and $null -ne $t.ports) { $portList = @($t.ports) }
            }
            $addr = $null
            if (-not $ipText -or -not [Net.IPAddress]::TryParse($ipText.Trim(), [ref]$addr)) { continue }
            $ip = $addr.ToString()
            if ($seen.ContainsKey($ip)) { continue }
            $ports = @()
            foreach ($p in $portList) {
                $n = 0
                if ([int]::TryParse([string]$p, [ref]$n) -and $n -ge 1 -and $n -le 65535 -and $ports -notcontains $n) { $ports += $n }
            }
            if ($ports.Count -gt $MaxPortsPerTarget) { $ports = @($ports[0..($MaxPortsPerTarget - 1)]) }
            $seen[$ip] = $true
            [void]$targets.Add([pscustomobject]@{ Ip = $ip; Ports = $ports })
            if ($targets.Count -ge $MaxTargets) { break }
        }

        if ($targets.Count -gt 0) {
            $jobIps = New-Object System.Collections.Generic.List[string]
            $jobPorts = New-Object System.Collections.Generic.List[int]
            foreach ($t in $targets) {
                $jobIps.Add($t.Ip); $jobPorts.Add(0)
                foreach ($p in $t.Ports) { $jobIps.Add($t.Ip); $jobPorts.Add([int]$p) }
            }
            Import-OrbitType -Name 'OrbitAgent.OutsideCheck' -Source $src
            $url = if ($SkipPublicIp) { '' } else { $PublicIpUrl }
            $r = [OrbitAgent.OutsideCheck]::Run($jobIps.ToArray(), $jobPorts.ToArray(), $PingTries, $PingTimeoutMs, $TcpTimeoutMs, $TotalMs, $url, $PublicIpTimeoutMs)
            $result.source_public_ip = [OrbitAgent.OutsideCheck]::PublicIp

            $out = New-Object System.Collections.ArrayList
            $j = 0
            foreach ($t in $targets) {
                $ms = [long]$r[$j]; $j++
                $portsOut = New-Object System.Collections.ArrayList
                foreach ($p in $t.Ports) {
                    [void]$portsOut.Add([ordered]@{ port = [int]$p; open = ([long]$r[$j] -eq 1) }); $j++
                }
                [void]$out.Add([ordered]@{
                    ip = $t.Ip
                    ping_ok = ($ms -ge 0)
                    ping_ms = $(if ($ms -ge 0) { [int]$ms } else { $null })
                    ports = $portsOut
                })
            }
            $result.targets = $out
        }
    }
} catch {
    $result.error = $_.Exception.Message
}

Write-OrbitJson $result
