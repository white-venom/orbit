# linecheck.ps1 - Zabbix key orbit.linecheck[<targets>] (every 30 s, only on a line-checker PC)
# The primary check of the trading lines: the Orbit host can't reach the trading gateways (they are only
# routed on the trading network), so a PC/server on that network pings them and reports through its
# normal agent connection.
# Targets, first match wins:
#   1. -Targets "ip1,ip2" - the item parameter. The template passes the host macro {$ORBIT.LINE.TARGETS},
#      which the Orbit backend sets when a line is saved with "Checked from: <this device>", so a changed
#      IP reaches the PC within seconds, without a reinstall.
#   2. C:\ProgramData\Orbit\line-targets.json (manual fallback): ["172.19.10.1", "172.19.10.2"]
#      (or [{"ip":"172.19.10.1"}, ...])
# For each IP, all IPs in parallel: 5 ICMP echoes, 200 ms apart, 1000 ms timeout each.
# The whole run is bounded (-TotalMs, default 8000) and never hangs. No admin rights needed.
# Output (compact JSON):
#   {"checked_at":"..Z","targets":[{"ip":"172.19.10.1","ok":1,"sent":5,"received":5,"loss_pct":0,
#     "avg_ms":4.2|null,"max_ms":7|null}]}
# ok is 1 when at least one echo came back, else 0 (numbers, so Zabbix dependent items need no conversion).
# No targets file -> {"checked_at":..,"targets":[],"error":"no targets file"} and no network traffic.

param(
    [string]$Targets,
    [string]$TargetsFile,
    [int]$Count = 5,
    [int]$IntervalMs = 200,
    [int]$TimeoutMs = 1000,
    [int]$TotalMs = 8000
)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$MaxTargets = 16

$src = @'
using System;
using System.Collections.Generic;
using System.Net;
using System.Net.NetworkInformation;
using System.Threading.Tasks;

namespace OrbitAgent {
public static class LineCheck {
    // Returns the round-trip times (ms) of the echoes that came back; the list is shared with the caller.
    static async Task Series(string ip, int count, int intervalMs, int timeoutMs, List<long> rtts) {
        var addr = IPAddress.Parse(ip);
        for (int i = 0; i < count; i++) {
            try {
                using (var p = new Ping()) {
                    var r = await p.SendPingAsync(addr, timeoutMs);
                    if (r.Status == IPStatus.Success) { lock (rtts) { rtts.Add(r.RoundtripTime); } }
                }
            } catch { }
            if (i < count - 1) await Task.Delay(intervalMs);
        }
    }

    // One row per IP: [received, sum ms, max ms]. Echoes that did not finish within totalMs count as lost.
    public static long[][] Run(string[] ips, int count, int intervalMs, int timeoutMs, int totalMs) {
        var lists = new List<long>[ips.Length];
        var jobs = new Task[ips.Length];
        for (int i = 0; i < ips.Length; i++) {
            lists[i] = new List<long>();
            jobs[i] = Series(ips[i], count, intervalMs, timeoutMs, lists[i]);
        }
        try { Task.WaitAll(jobs, totalMs); } catch { }
        var r = new long[ips.Length][];
        for (int i = 0; i < ips.Length; i++) {
            long n, sum = 0, max = 0;
            lock (lists[i]) {
                n = lists[i].Count;
                foreach (var v in lists[i]) { sum += v; if (v > max) max = v; }
            }
            r[i] = new long[] { n, sum, max };
        }
        return r;
    }
}
}
'@

$result = [ordered]@{ checked_at = (Get-OrbitNowIso); targets = @() }
try {
    if (-not $TargetsFile) { $TargetsFile = Join-Path (Get-OrbitDataDir) 'line-targets.json' }
    # An unresolved macro ("{$ORBIT.LINE.TARGETS}") or an empty parameter means: use the file.
    $fromParam = @()
    if ($Targets -and $Targets -notmatch '[{}$]') { $fromParam = @($Targets -split '[\s,;]+' | Where-Object { $_ }) }
    if ($fromParam.Count -eq 0 -and -not (Test-Path -LiteralPath $TargetsFile)) {
        $result.error = 'no targets file'
    } else {
        # Valid IPv4 addresses only, duplicates dropped, capped count.
        $raw = if ($fromParam.Count -gt 0) { $fromParam } else { ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($TargetsFile)) }
        $ips = New-Object System.Collections.Generic.List[string]
        foreach ($t in @($raw)) {
            if ($null -eq $t) { continue }
            $text = if ($t -is [string]) { $t } elseif ($t.PSObject.Properties['ip']) { [string]$t.ip } else { $null }
            $addr = $null
            if (-not $text -or -not [Net.IPAddress]::TryParse($text.Trim(), [ref]$addr)) { continue }
            if ($addr.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) { continue }
            $ip = $addr.ToString()
            if ($ips.Contains($ip)) { continue }
            $ips.Add($ip)
            if ($ips.Count -ge $MaxTargets) { break }
        }
        if ($ips.Count -gt 0) {
            $Count = [Math]::Max(1, [Math]::Min(10, $Count))
            Import-OrbitType -Name 'OrbitAgent.LineCheck' -Source $src
            $r = [OrbitAgent.LineCheck]::Run($ips.ToArray(), $Count, $IntervalMs, $TimeoutMs, $TotalMs)
            $out = New-Object System.Collections.ArrayList
            for ($i = 0; $i -lt $ips.Count; $i++) {
                $n = [long]$r[$i][0]
                [void]$out.Add([ordered]@{
                    ip = $ips[$i]
                    ok = $(if ($n -gt 0) { 1 } else { 0 })
                    sent = $Count
                    received = [int]$n
                    loss_pct = [Math]::Round((($Count - $n) * 100.0) / $Count, 1)
                    avg_ms = $(if ($n -gt 0) { [Math]::Round([double]$r[$i][1] / $n, 1) } else { $null })
                    max_ms = $(if ($n -gt 0) { [long]$r[$i][2] } else { $null })
                })
            }
            $result.targets = $out
        }
    }
} catch {
    $result.error = $_.Exception.Message
}

Write-OrbitJson $result
