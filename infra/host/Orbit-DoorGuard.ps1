#Requires -Version 5.1
<#
.SYNOPSIS
    The outside door's guard on the Orbit host (request 71, docs/setup/outside-door-safety.md).

.DESCRIPTION
    The office firewall forwards ONE public port to this host's port 8444 (Alt: 9444). This program owns that port.
    For every connection it:
      1. refuses it at once (no TLS, no answer) when the address is blocked: Orbit's automatic blocks (after repeated
         refused attempts, longer each time; read from Orbit every 10 s) or this guard's own limits (too many open
         connections or new connections per minute from one address, or in total);
      2. otherwise hands it to the Orbit VM (VirtualBox NAT rule "outside", 127.0.0.1:18444 / Alt 19444 -> Caddy 8444)
         with one PROXY protocol line first, so Orbit sees the caller's real address. Behind the VM's NAT every caller
         would otherwise look the same, and per-address limits would be impossible. Caddy refuses connections without
         that line, so nothing reaches the door around this guard.
    It never reads or changes what flows through (TLS is end to end between the PC and Caddy).
    A connection that sends nothing within 10 s, or moves no data either way for 10 minutes, is closed.

    It asks Orbit for the block list through the door itself (https://orbit/api/door/guard, from 127.0.0.1: Caddy lets
    only this host ask) and sends its counters with the question (shown on the Firewalls page). When Orbit can't be
    reached it keeps the last list; blocks end at their own time.

    Started and kept running by the scheduled task "\Orbit\Orbit VM autostart" (Orbit-VMControl.ps1 -Action Watchdog,
    as orbitsvc) while control\door.json says the door is on. Turn it on or off: Invoke-OrbitVMControl.ps1 -Action
    door-on | door-off. Without this guard running, port 8444 is closed: the door is shut, office PCs are untouched.
    Log: <VmRoot>\logs\doorguard.log (5 MB, one old copy).

.PARAMETER ListenPort
    The host port the office firewall forwards to (8444; Alt 9444).
.PARAMETER UpstreamPort
    The VM's NAT rule "outside" on 127.0.0.1 (18444; Alt 19444).
.PARAMETER CaFile
    Orbit's root CA (orbit-root-ca.crt) to check Orbit's certificate when asking for the block list. Default:
    <VmRoot>\control\orbit-root-ca.crt when it exists. REQUIRED: without it the guard loads no block list at all (any
    program on this host can talk to 127.0.0.1:18444 and could feed it a made-up list or tiny limits); it then only
    applies its own limits. An optional control\door-guard.secret (same text as the backend's ORBIT_DOOR_GUARD_SECRET)
    is sent with the question, so a local program can't pose as the guard towards Orbit either.
.PARAMETER RunSeconds
    Tests: stop after this many seconds (0 = run until stopped).
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 65535)][int]$ListenPort = 8444,
    [ValidateRange(1, 65535)][int]$UpstreamPort = 18444,
    [string]$ListenAddress = '0.0.0.0',
    [string]$UpstreamHost = '127.0.0.1',
    [string]$VmRoot,
    [string]$CaFile,
    [string]$SniName = 'orbit',
    [ValidateRange(0, 86400)][int]$RunSeconds = 0,
    [ValidateRange(1, 600)][int]$PollSeconds = 10,
    [ValidateRange(1, 300)][int]$FirstByteSeconds = 10,
    [ValidateRange(5, 86400)][int]$IdleSeconds = 600,
    [string]$LogFile
)

$ErrorActionPreference = 'Stop'
$ScriptDir = $PSScriptRoot
if (-not $ScriptDir) { $ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $VmRoot) { $VmRoot = Split-Path -Parent $ScriptDir }
if (-not $LogFile) { $LogFile = Join-Path $VmRoot 'logs\doorguard.log' }
if (-not $CaFile) {
    $c = Join-Path $VmRoot 'control\orbit-root-ca.crt'
    if (Test-Path -LiteralPath $c) { $CaFile = $c }
}
$GuardVersion = '1.0.0'

$Source = @'
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace OrbitDoorGuard {
    public sealed class Guard {
        // Limits; Orbit's answer may change them ("limit <name> <value>").
        // (Same numbers as backend/app/door.py GUARD_*: a branch of ~60 PCs behind one address opens ~1200 connections
        // a minute, one per Zabbix send. Addresses on Orbit's never-block list skip the rate limit and get NeverBlockOpen.)
        public int PerIpOpen = 50;
        public int PerIpPerMinute = 3000;
        public int NeverBlockOpen = 500;
        public int TotalOpen = 2000;
        public string GuardSecret = "";   // sent as X-Orbit-Guard with the block-list question (control\door-guard.secret)
        public int FirstByteSeconds = 10;
        public int IdleSeconds = 600;

        readonly IPAddress listenIp;
        readonly int listenPort;
        readonly string upstreamHost;
        readonly int upstreamPort;
        readonly string logPath;
        readonly string version;
        TcpListener listener;
        volatile bool stopping;
        readonly DateTime started = DateTime.UtcNow;

        readonly object gate = new object();
        readonly Dictionary<string, int> open = new Dictionary<string, int>();
        readonly Dictionary<string, Queue<DateTime>> recent = new Dictionary<string, Queue<DateTime>>();
        Dictionary<string, DateTime> blocked = new Dictionary<string, DateTime>();
        List<KeyValuePair<IPAddress, int>> neverBlock = new List<KeyValuePair<IPAddress, int>>();   // address + prefix length
        readonly Dictionary<string, int> refusedSince = new Dictionary<string, int>();   // since the last report
        int openTotal;
        long accepted, refusedLimit, refusedBlocked;
        long lastLogMinute;
        int limitLogged;

        public string LastPollError;
        public DateTime LastPollOk = DateTime.MinValue;

        public Guard(string listenAddress, int listenPort, string upstreamHost, int upstreamPort, string logPath, string version) {
            this.listenIp = IPAddress.Parse(listenAddress);
            this.listenPort = listenPort;
            this.upstreamHost = upstreamHost;
            this.upstreamPort = upstreamPort;
            this.logPath = logPath;
            this.version = version;
        }

        // ------------------------------------------------------------------ log
        readonly object logGate = new object();
        public void Log(string message) {
            string line = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture) + " " + message;
            lock (logGate) {
                try {
                    string dir = Path.GetDirectoryName(logPath);
                    if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir)) Directory.CreateDirectory(dir);
                    var fi = new FileInfo(logPath);
                    if (fi.Exists && fi.Length > 5 * 1024 * 1024) {
                        string old = logPath + ".1";
                        if (File.Exists(old)) File.Delete(old);
                        File.Move(logPath, old);
                    }
                    File.AppendAllText(logPath, line + Environment.NewLine, Encoding.UTF8);
                } catch (Exception) { }
            }
        }

        // ------------------------------------------------------------------ addresses
        public static string Key(IPAddress a) {
            if (a.IsIPv4MappedToIPv6) a = a.MapToIPv4();
            return a.ToString();
        }

        public static string ProxyLine(IPEndPoint client, IPEndPoint local) {
            IPAddress c = client.Address.IsIPv4MappedToIPv6 ? client.Address.MapToIPv4() : client.Address;
            IPAddress l = local.Address.IsIPv4MappedToIPv6 ? local.Address.MapToIPv4() : local.Address;
            if (c.AddressFamily == AddressFamily.InterNetwork && l.AddressFamily != AddressFamily.InterNetwork) l = IPAddress.Loopback;
            if (c.AddressFamily == AddressFamily.InterNetworkV6 && l.AddressFamily != AddressFamily.InterNetworkV6) l = IPAddress.IPv6Loopback;
            string fam = c.AddressFamily == AddressFamily.InterNetwork ? "TCP4" : "TCP6";
            return "PROXY " + fam + " " + c + " " + l + " " + client.Port.ToString(CultureInfo.InvariantCulture) + " " +
                   local.Port.ToString(CultureInfo.InvariantCulture) + "\r\n";
        }

        // Admission: null = let it in; else the reason it is refused.
        public string Admit(string ip, DateTime now) {
            lock (gate) {
                DateTime until;
                if (blocked.TryGetValue(ip, out until) && until > now) { refusedBlocked++; Count(ip); return "blocked"; }
                if (openTotal >= TotalOpen) { refusedLimit++; Count(ip); return "total"; }
                int n;
                open.TryGetValue(ip, out n);
                bool listed = IsNeverBlock(ip);
                if (n >= (listed ? NeverBlockOpen : PerIpOpen)) { refusedLimit++; Count(ip); return "open"; }
                if (!listed) {   // a branch's fixed address (never-block list) has no per-minute limit
                    Queue<DateTime> q;
                    if (!recent.TryGetValue(ip, out q)) { q = new Queue<DateTime>(); recent[ip] = q; }
                    while (q.Count > 0 && (now - q.Peek()).TotalSeconds >= 60) q.Dequeue();
                    if (q.Count >= PerIpPerMinute) { refusedLimit++; Count(ip); return "rate"; }
                    q.Enqueue(now);
                }
                open[ip] = n + 1;
                openTotal++;
                accepted++;
                return null;
            }
        }

        // Is this address (IPv4) inside one of Orbit's never-block entries? Call with `gate` held.
        bool IsNeverBlock(string ip) {
            if (neverBlock.Count == 0) return false;
            IPAddress a;
            if (!IPAddress.TryParse(ip, out a) || a.AddressFamily != AddressFamily.InterNetwork) return false;
            byte[] ab = a.GetAddressBytes();
            foreach (var net in neverBlock) {
                byte[] nb = net.Key.GetAddressBytes();
                int bits = net.Value, i = 0;
                bool same = true;
                for (; bits >= 8 && i < 4; bits -= 8, i++) if (ab[i] != nb[i]) { same = false; break; }
                if (same && bits > 0 && i < 4) { int mask = (0xFF << (8 - bits)) & 0xFF; if ((ab[i] & mask) != (nb[i] & mask)) same = false; }
                if (same) return true;
            }
            return false;
        }

        void Count(string ip) {
            int n;
            refusedSince.TryGetValue(ip, out n);
            if (refusedSince.Count < 10000 || n > 0) refusedSince[ip] = n + 1;
        }

        public void Release(string ip) {
            lock (gate) {
                int n;
                if (open.TryGetValue(ip, out n)) { if (n <= 1) open.Remove(ip); else open[ip] = n - 1; }
                if (openTotal > 0) openTotal--;
            }
        }

        public bool IsBlocked(string ip, DateTime now) {
            lock (gate) { DateTime u; return blocked.TryGetValue(ip, out u) && u > now; }
        }

        public int OpenNow { get { lock (gate) { return openTotal; } } }
        public int BlockedCount { get { lock (gate) { return blocked.Count; } } }

        void Prune(DateTime now) {
            lock (gate) {
                var drop = new List<string>();
                foreach (var kv in recent) {
                    while (kv.Value.Count > 0 && (now - kv.Value.Peek()).TotalSeconds >= 60) kv.Value.Dequeue();
                    if (kv.Value.Count == 0) drop.Add(kv.Key);
                }
                foreach (string k in drop) recent.Remove(k);
                var gone = new List<string>();
                foreach (var kv in blocked) if (kv.Value <= now) gone.Add(kv.Key);
                foreach (string k in gone) blocked.Remove(k);
            }
        }

        // ------------------------------------------------------------------ the block list (Orbit's answer)
        // "orbit-door-guard 1", "now <unix>", "limit <name> <n>", "block <ip> <unix until>", "end". Returns the number
        // of blocks; throws when the answer is not complete (the old list stays then).
        public int ApplyList(string text, DateTime now) {
            var lines = text.Replace("\r", "").Split('\n');
            if (lines.Length < 2 || lines[0].Trim() != "orbit-door-guard 1") throw new InvalidDataException("not a door guard answer");
            bool end = false;
            long serverNow = 0;
            var list = new Dictionary<string, DateTime>();
            var limits = new Dictionary<string, int>();
            var never = new List<KeyValuePair<IPAddress, int>>();
            foreach (string raw in lines) {
                string l = raw.Trim();
                if (l.Length == 0) continue;
                string[] p = l.Split(' ');
                if (p[0] == "end") { end = true; break; }
                if (p[0] == "neverblock" && p.Length == 2 && never.Count < 200) {
                    string[] cp = p[1].Split('/');
                    IPAddress na; int plen = 32;
                    if (IPAddress.TryParse(cp[0], out na) && na.AddressFamily == AddressFamily.InterNetwork &&
                        (cp.Length == 1 || (int.TryParse(cp[1], NumberStyles.Integer, CultureInfo.InvariantCulture, out plen) && plen >= 8 && plen <= 32)))
                        never.Add(new KeyValuePair<IPAddress, int>(na, plen));   // /0 to /7 are ignored: not a branch address
                    continue;
                }
                if (p[0] == "now" && p.Length == 2) long.TryParse(p[1], NumberStyles.Integer, CultureInfo.InvariantCulture, out serverNow);
                else if (p[0] == "limit" && p.Length == 3) {
                    int v;
                    if (int.TryParse(p[2], NumberStyles.Integer, CultureInfo.InvariantCulture, out v) && v > 0 && v < 1000000) limits[p[1]] = v;
                } else if (p[0] == "block" && p.Length == 3) {
                    IPAddress a; long until;
                    if (IPAddress.TryParse(p[1], out a) && long.TryParse(p[2], NumberStyles.Integer, CultureInfo.InvariantCulture, out until)) {
                        // The server's clock decides how long: convert "seconds left" to this PC's clock.
                        long left = serverNow > 0 ? until - serverNow : until - (long)(now - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
                        if (left > 0) list[Key(a)] = now.AddSeconds(Math.Min(left, 3650L * 86400));
                    }
                }
            }
            if (!end) throw new InvalidDataException("the answer is incomplete");
            lock (gate) {
                blocked = list;
                neverBlock = never;
                int v;
                if (limits.TryGetValue("never_block_open", out v)) NeverBlockOpen = v;
                if (limits.TryGetValue("per_ip_open", out v)) PerIpOpen = v;
                if (limits.TryGetValue("per_ip_per_minute", out v)) PerIpPerMinute = v;
                if (limits.TryGetValue("total_open", out v)) TotalOpen = v;
            }
            return list.Count;
        }

        // The question's query string: this guard's counters; the "top" addresses refused since the last report.
        public string ReportQuery() {
            var sb = new StringBuilder();
            lock (gate) {
                sb.Append("v=").Append(Uri.EscapeDataString(version));
                sb.Append("&port=").Append(listenPort.ToString(CultureInfo.InvariantCulture));
                sb.Append("&up=").Append(((long)(DateTime.UtcNow - started).TotalSeconds).ToString(CultureInfo.InvariantCulture));
                sb.Append("&open=").Append(openTotal.ToString(CultureInfo.InvariantCulture));
                sb.Append("&accepted=").Append(accepted.ToString(CultureInfo.InvariantCulture));
                sb.Append("&refused=").Append(refusedLimit.ToString(CultureInfo.InvariantCulture));
                sb.Append("&blocked=").Append(refusedBlocked.ToString(CultureInfo.InvariantCulture));
                var top = new List<KeyValuePair<string, int>>(refusedSince);
                top.Sort((a, b) => b.Value.CompareTo(a.Value));
                var parts = new List<string>();
                for (int i = 0; i < top.Count && i < 20; i++) parts.Add(top[i].Key + ":" + top[i].Value.ToString(CultureInfo.InvariantCulture));
                if (parts.Count > 0) sb.Append("&top=").Append(Uri.EscapeDataString(string.Join(",", parts.ToArray())));
                refusedSince.Clear();
            }
            return sb.ToString();
        }

        // ------------------------------------------------------------------ the question to Orbit (through the door)
        public static X509Certificate2 PinnedCa;
        public string Ask(string sni, int timeoutMs) {
            // Without the pinned Orbit root CA the answer can't be told from one a local process on this host made up
            // (anyone can talk to 127.0.0.1:18444 and send "limit total_open 1"): no list is loaded then. The guard
            // keeps its own limits and the last list it had (none at start).
            if (PinnedCa == null) throw new InvalidOperationException("no pinned Orbit root CA (control\\orbit-root-ca.crt): the block list is not loaded");
            using (var tcp = new TcpClient(AddressFamily.InterNetwork)) {
                var ar = tcp.BeginConnect(upstreamHost, upstreamPort, null, null);
                if (!ar.AsyncWaitHandle.WaitOne(timeoutMs)) throw new IOException("Orbit's door does not answer on " + upstreamHost + ":" + upstreamPort);
                tcp.EndConnect(ar);
                tcp.ReceiveTimeout = timeoutMs; tcp.SendTimeout = timeoutMs;
                NetworkStream ns = tcp.GetStream();
                byte[] head = Encoding.ASCII.GetBytes("PROXY TCP4 127.0.0.1 127.0.0.1 0 " + listenPort.ToString(CultureInfo.InvariantCulture) + "\r\n");
                ns.Write(head, 0, head.Length);
                using (var ssl = new SslStream(ns, false, ValidateOrbit)) {
                    ssl.AuthenticateAsClient(sni, null, SslProtocols.Tls12, false);
                    string req = "GET /api/door/guard?" + ReportQuery() + " HTTP/1.1\r\nHost: " + sni + "\r\nUser-Agent: OrbitDoorGuard/" + version +
                                 "\r\nAccept: text/plain\r\n" + (GuardSecret.Length > 0 ? "X-Orbit-Guard: " + GuardSecret + "\r\n" : "") + "Connection: close\r\n\r\n";
                    byte[] rb = Encoding.ASCII.GetBytes(req);
                    ssl.Write(rb, 0, rb.Length);
                    ssl.Flush();
                    var ms = new MemoryStream();
                    byte[] buf = new byte[16384];
                    int n;
                    while ((n = ssl.Read(buf, 0, buf.Length)) > 0) { ms.Write(buf, 0, n); if (ms.Length > 4 * 1024 * 1024) throw new IOException("answer too large"); }
                    string all = Encoding.UTF8.GetString(ms.ToArray());
                    int sep = all.IndexOf("\r\n\r\n", StringComparison.Ordinal);
                    if (sep < 0) throw new IOException("no HTTP answer");
                    string status = all.Substring(0, all.IndexOf("\r\n", StringComparison.Ordinal));
                    if (!status.Contains(" 200 ")) throw new IOException("Orbit answered: " + status);
                    string headers = all.Substring(0, sep).ToLowerInvariant();
                    string body = all.Substring(sep + 4);
                    if (headers.Contains("transfer-encoding: chunked")) body = Unchunk(body);
                    return body;
                }
            }
        }

        static string Unchunk(string s) {
            var sb = new StringBuilder();
            int i = 0;
            while (i < s.Length) {
                int eol = s.IndexOf("\r\n", i, StringComparison.Ordinal);
                if (eol < 0) break;
                int size = int.Parse(s.Substring(i, eol - i).Split(';')[0].Trim(), NumberStyles.HexNumber, CultureInfo.InvariantCulture);
                if (size == 0) break;
                sb.Append(s, eol + 2, Math.Min(size, s.Length - eol - 2));
                i = eol + 2 + size + 2;
            }
            return sb.ToString();
        }

        static bool ValidateOrbit(object sender, X509Certificate certificate, X509Chain chain, SslPolicyErrors errors) {
            if (certificate == null) return false;
            if (PinnedCa == null) return false;   // no pin: refuse (Ask does not even connect)
            if ((errors & SslPolicyErrors.RemoteCertificateNameMismatch) != 0) return false;
            using (var own = new X509Chain()) {
                own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
                own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
                own.ChainPolicy.ExtraStore.Add(PinnedCa);
                if (chain != null) foreach (X509ChainElement e in chain.ChainElements) own.ChainPolicy.ExtraStore.Add(e.Certificate);
                own.Build(new X509Certificate2(certificate));
                foreach (X509ChainStatus s in own.ChainStatus)
                    if (s.Status != X509ChainStatusFlags.NoError && s.Status != X509ChainStatusFlags.UntrustedRoot) return false;
                int n = own.ChainElements.Count;
                return n >= 1 && string.Equals(own.ChainElements[n - 1].Certificate.Thumbprint, PinnedCa.Thumbprint, StringComparison.OrdinalIgnoreCase);
            }
        }

        // ------------------------------------------------------------------ run
        public void Start() {
            listener = new TcpListener(listenIp, listenPort);
            listener.ExclusiveAddressUse = true;
            listener.Start(512);
            Log("Door guard " + version + " listening on " + listenIp + ":" + listenPort + ", to " + upstreamHost + ":" + upstreamPort);
            Task.Run(() => AcceptLoop());
        }

        public void Stop() {
            stopping = true;
            try { listener.Stop(); } catch (Exception) { }
        }

        async Task AcceptLoop() {
            while (!stopping) {
                TcpClient c = null;
                string failed = null;
                try { c = await listener.AcceptTcpClientAsync().ConfigureAwait(false); }
                catch (Exception e) { failed = e.Message; }
                if (c == null) {
                    if (stopping) return;
                    LogLimited("accept failed: " + failed);
                    await Task.Delay(200).ConfigureAwait(false);
                    continue;
                }
                var ignored = Handle(c);
            }
        }

        async Task Handle(TcpClient client) {
            var ep = (IPEndPoint)client.Client.RemoteEndPoint;
            var local = (IPEndPoint)client.Client.LocalEndPoint;
            string ip = Key(ep.Address);
            DateTime now = DateTime.UtcNow;
            string why = Admit(ip, now);
            if (why != null) {
                try { client.Client.LingerState = new LingerOption(true, 0); client.Close(); } catch (Exception) { }
                NoteRefused(why, ip, now);
                return;
            }
            TcpClient up = null;
            try {
                client.NoDelay = true;
                client.Client.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.KeepAlive, true);
                up = new TcpClient(AddressFamily.InterNetwork);
                up.NoDelay = true;
                var connect = up.ConnectAsync(upstreamHost, upstreamPort);
                if (await Task.WhenAny(connect, Task.Delay(5000)).ConfigureAwait(false) != connect) throw new IOException("the Orbit VM does not answer");
                await connect.ConfigureAwait(false);
                up.Client.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.KeepAlive, true);
                NetworkStream cs = client.GetStream();
                NetworkStream us = up.GetStream();
                byte[] head = Encoding.ASCII.GetBytes(ProxyLine(ep, local));
                await us.WriteAsync(head, 0, head.Length).ConfigureAwait(false);
                var activity = new long[] { DateTime.UtcNow.Ticks };
                var firstByte = new ManualResetEventSlim(false);
                Task a = Pump(cs, us, activity, firstByte);
                Task b = Pump(us, cs, activity, null);
                Task watch = Watch(activity, firstByte, a, b, ip);
                await Task.WhenAny(a, b, watch).ConfigureAwait(false);
            } catch (Exception e) {
                if (!stopping) LogLimited("connection from " + ip + " ended: " + e.Message);
            } finally {
                try { client.Close(); } catch (Exception) { }
                try { if (up != null) up.Close(); } catch (Exception) { }
                Release(ip);
            }
        }

        async Task Pump(Stream from, Stream to, long[] activity, ManualResetEventSlim firstByte) {
            byte[] buf = new byte[16384];
            try {
                while (true) {
                    int n = await from.ReadAsync(buf, 0, buf.Length).ConfigureAwait(false);
                    if (n <= 0) return;
                    if (firstByte != null) firstByte.Set();
                    Interlocked.Exchange(ref activity[0], DateTime.UtcNow.Ticks);
                    await to.WriteAsync(buf, 0, n).ConfigureAwait(false);
                }
            } catch (Exception) { }
        }

        async Task Watch(long[] activity, ManualResetEventSlim firstByte, Task a, Task b, string ip) {
            DateTime opened = DateTime.UtcNow;
            while (!a.IsCompleted && !b.IsCompleted && !stopping) {
                await Task.Delay(1000).ConfigureAwait(false);
                DateTime now = DateTime.UtcNow;
                if (!firstByte.IsSet && (now - opened).TotalSeconds >= FirstByteSeconds) return;
                if ((now - new DateTime(Interlocked.Read(ref activity[0]), DateTimeKind.Utc)).TotalSeconds >= IdleSeconds) return;
                if (IsBlocked(ip, now)) return;   // blocked while connected: cut it now
            }
        }

        void NoteRefused(string why, string ip, DateTime now) {
            if (why == "blocked") return;   // Orbit already knows: it made the block
            LogLimited("refused " + ip + " (" + (why == "rate" ? "too many new connections per minute" : why == "open" ? "too many open connections" : "too many connections in total") + ")");
        }

        // At most 20 lines a minute about single connections (a flood must not fill the disk).
        void LogLimited(string message) {
            long minute = DateTime.UtcNow.Ticks / TimeSpan.TicksPerMinute;
            if (Interlocked.Exchange(ref lastLogMinute, minute) != minute) Interlocked.Exchange(ref limitLogged, 0);
            if (Interlocked.Increment(ref limitLogged) <= 20) Log(message);
        }

        public void Tick(DateTime now) { Prune(now); }
    }
}
'@

function Write-GuardLog([string]$m) {
    $line = '{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m
    try {
        $dir = Split-Path -Parent $LogFile
        if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
    } catch { }
}

# Dot-sourced by the tests: define the type only.
if ($MyInvocation.InvocationName -eq '.') {
    if (-not ('OrbitDoorGuard.Guard' -as [type])) { Add-Type -TypeDefinition $Source -Language CSharp }
    return
}

try {
    if (-not ('OrbitDoorGuard.Guard' -as [type])) { Add-Type -TypeDefinition $Source -Language CSharp }
} catch {
    Write-GuardLog "FAILED to compile the door guard: $($_.Exception.Message)"
    exit 2
}

if ($CaFile) {
    try { [OrbitDoorGuard.Guard]::PinnedCa = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $CaFile }
    catch { Write-GuardLog "Could not read the CA file $CaFile ($($_.Exception.Message)); asking without the check" }
}
$guard = New-Object OrbitDoorGuard.Guard -ArgumentList $ListenAddress, $ListenPort, $UpstreamHost, $UpstreamPort, $LogFile, $GuardVersion
$guard.FirstByteSeconds = $FirstByteSeconds
$guard.IdleSeconds = $IdleSeconds
try {
    $guard.Start()
} catch {
    Write-GuardLog "FAILED to listen on ${ListenAddress}:$ListenPort ($($_.Exception.Message)). Another program (or a second guard) has the port?"
    exit 3
}
if (-not [OrbitDoorGuard.Guard]::PinnedCa) { $guard.Log('No Orbit root CA file (control\orbit-root-ca.crt): the block list is NOT loaded (it could come from any local program). The guard keeps only its own limits. Copy orbit-root-ca.crt there.') }
$secretFile = Join-Path (Split-Path -Parent $LogFile | Split-Path -Parent) 'control\door-guard.secret'
if (Test-Path -LiteralPath $secretFile) {
    try { $guard.GuardSecret = ((Get-Content -LiteralPath $secretFile -Raw) -replace '[^\x21-\x7E]', '') } catch { $guard.Log("Could not read $secretFile ($($_.Exception.Message))") }
}

$deadline = if ($RunSeconds -gt 0) { (Get-Date).AddSeconds($RunSeconds) } else { [datetime]::MaxValue }
$failures = 0
try {
    while ((Get-Date) -lt $deadline) {
        $now = [datetime]::UtcNow
        $guard.Tick($now)
        try {
            $text = $guard.Ask($SniName, 5000)
            $n = $guard.ApplyList($text, [datetime]::UtcNow)
            if ($failures -gt 0) { $guard.Log("Orbit answers again ($n blocked addresses).") }
            $failures = 0
            $guard.LastPollOk = [datetime]::UtcNow
        } catch {
            $failures++
            # The first failure, then once every 30 tries (5 minutes): the VM may be starting or updating.
            if ($failures -eq 1 -or ($failures % 30) -eq 0) { $guard.Log("Could not read the block list ($failures in a row): $($_.Exception.Message). The last list stays.") }
        }
        Start-Sleep -Seconds $PollSeconds
    }
} finally {
    $guard.Stop()
    $guard.Log('Door guard stopped.')
}
