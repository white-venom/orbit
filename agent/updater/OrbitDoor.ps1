#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit Door: lets a PC on another network (a branch line, home broadband) reach Orbit through the office's ONE
    forwarded port, with this PC's own certificate (request 71, docs/setup/outside-door-safety.md).

.DESCRIPTION
    Runs as SYSTEM from the scheduled task "\Orbit\Orbit Door" (at start-up, and every 5 minutes it is started again
    when it is not running). Windows PowerShell 5.1, no modules.

    Each start it decides where this PC is:
      - office: one of Orbit's office addresses (192.168.5.67, 192.168.72.67) answers as Orbit (TLS pinned to the
        Orbit root CA, /api/health). If the Orbit names point at 127.0.0.1 (the PC was outside), they point at that
        office address again. Then it ends: nothing runs in the office.
      - office address that stopped answering (request 137: office networks are cabled straight into the Orbit PC, so
        Orbit has one address per office network and they can change): it looks for the address that answers as
        Orbit: the known ones first (built in + the ones this PC found before, in orbit-servers.json), those on this
        PC's own network first. When none answers and none is on this PC's own network, it searches its own network
        (private /22 to /30 only, at most every 30 minutes) for a machine that answers on Orbit's port, and checks each
        as Orbit (pinned TLS). The Orbit names then point at the address found; it is kept for next time.
      - no public address (installed.json has no public_ip and the PC was installed in the office): it ends.
      - outside: everything below, until the office answers again (checked every 2 minutes) or this file changes
        (an update; the task starts the new copy).

    Outside:
      1. Its door certificate. A new key is made in the Windows machine store (CNG, Microsoft Software Key Storage
         Provider, NOT exportable; only SYSTEM and Administrators can use it), and a certificate request goes to
         https://<public address>:8443/api/door/certificate with the PC's update identity (update-id.txt, the same
         identity its updater uses). Orbit signs it when the PC is approved, waits on Pending, or enrolled with an
         install code (then only its monitoring data passes until approval). The certificate goes into
         LocalMachine\My (friendly name "Orbit door"). It is renewed 30 days before its end, and replaced when Orbit no
         longer accepts it (revoked: Orbit then refuses a new one until IT allows it again).
      2. The relay: 127.0.0.1:8443 (Alt 9443) and 127.0.0.1:10051 (Alt 20051). Each connection an Orbit program opens
         there (the updater, Orbit Live, the tray, Orbit Setup's "Change details", screenshots and software downloads,
         the MeshCentral agent, the Zabbix agent) is carried in its own tunnel: TLS to the office's public address
         with this PC's certificate, then a WebSocket to /api/door/tunnel?to=web|zabbix. The programs' own TLS (to
         "orbit" and "mesh.orbit", pinned as in the office) and Zabbix's own encryption run inside, unchanged.
      3. The hosts file: the Orbit names (orbit, mesh.orbit, zabbix.orbit, n8n.orbit) point at 127.0.0.1 while the
         relay runs (the installer's line, same tag). Before the first certificate they keep the public address.
    The office's public address is only ever reached on its one forwarded port, and only Orbit's certificate (chained
    to the pinned Orbit root CA, name "orbit") is accepted there.

    State: C:\ProgramData\Orbit\door\door.json. Log: C:\ProgramData\Orbit\door.log (512 KB, one old copy).

.PARAMETER Uninstall
    Removes this PC's door certificates and their keys (the installer's -Uninstall calls it), then ends.
.PARAMETER NoRun
    Tests: load the functions only.
.PARAMETER UserStore
    Tests: keys and certificates in the current user's store instead of the machine's.
#>
[CmdletBinding()]
param(
    [string]$ProgramDir,
    [string]$DataDir,
    [string]$HostsFile,
    [string[]]$OfficeServers = @('192.168.5.67', '192.168.72.67'),
    [ValidateRange(5, 600)][int]$TickSeconds = 15,
    [ValidateRange(30, 3600)][int]$OfficeCheckSeconds = 120,
    [switch]$Uninstall,
    [switch]$NoRun,
    [switch]$UserStore
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

if (-not $ProgramDir) { $ProgramDir = Join-Path $env:ProgramFiles 'Orbit' }
if (-not $DataDir) { $DataDir = Join-Path $env:ProgramData 'Orbit' }
else { $env:ORBIT_DATA_DIR = $DataDir }   # OrbitCommon's compile cache follows the data folder
if (-not $HostsFile) { $HostsFile = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts' }

$common = Join-Path (Split-Path -Parent $PSScriptRoot) 'collectors\OrbitCommon.ps1'
if (Test-Path -LiteralPath $common) { . $common }

$script:DoorDir = Join-Path $DataDir 'door'
$script:StateFile = Join-Path $script:DoorDir 'door.json'
$script:LogFile = Join-Path $DataDir 'door.log'
$script:ServersFile = Join-Path $DataDir 'orbit-servers.json'   # the Orbit addresses this PC found by itself (request 137)
$script:ScanEveryMinutes = 30
$script:ScanAfterFails = 3        # a search only after 3 runs in a row (about 15 minutes) found no Orbit
$script:ScanJitterSeconds = 120   # and after a random wait, so the PCs of one network don't all search at once
$script:KeepLearned = 8
$script:InstalledServerIp = $null
$script:HostNames = @('orbit', 'mesh.orbit', 'zabbix.orbit', 'n8n.orbit')
$script:HostsTag = '# orbit-agent'
$script:Sni = 'orbit'
$script:RenewDays = 30
$script:EnrollEverySeconds = 300   # while Orbit says "not yet": one request every 5 minutes
$script:LastLogged = @{}
$script:Machine = -not $UserStore
$script:StartedUtc = [datetime]::UtcNow
$script:DoorVersion = '1.0.0'
if (Get-Variable -Name OrbitVersion -Scope Script -ErrorAction SilentlyContinue) { $script:DoorVersion = [string]$script:OrbitVersion }

# ---------------------------------------------------------------- C#: TLS, HTTP, WebSocket tunnel, relay, keys
$script:DoorSource = @'
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace OrbitDoorClient {
    public sealed class HttpAnswer {
        public int Status;
        public Dictionary<string, string> Headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        public byte[] Body = new byte[0];
        public string Error;          // no HTTP answer (network, TLS)
        public bool TlsRefused;       // the TLS handshake failed (e.g. the door refused this certificate)
        public string Text { get { return Encoding.UTF8.GetString(Body ?? new byte[0]); } }
    }

    public static class Door {
        public static X509Certificate2 PinnedCa;
        public static string UserAgent = "OrbitDoor";
        [ThreadStatic] static string tlsWhy;

        // Only Orbit's certificate: for the name "orbit", chained to the pinned Orbit root CA.
        public static bool Validate(object sender, X509Certificate certificate, X509Chain chain, SslPolicyErrors errors) {
            tlsWhy = null;
            if (certificate == null || PinnedCa == null) { tlsWhy = "no server certificate or no pinned CA"; return false; }
            if ((errors & SslPolicyErrors.RemoteCertificateNameMismatch) != 0) { tlsWhy = "the certificate is for another name"; return false; }
            using (X509Chain own = new X509Chain()) {
                own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
                own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
                own.ChainPolicy.ExtraStore.Add(PinnedCa);
                if (chain != null) foreach (X509ChainElement e in chain.ChainElements) own.ChainPolicy.ExtraStore.Add(e.Certificate);
                own.Build(new X509Certificate2(certificate));
                foreach (X509ChainStatus s in own.ChainStatus) {
                    if (s.Status != X509ChainStatusFlags.NoError && s.Status != X509ChainStatusFlags.UntrustedRoot) { tlsWhy = "certificate chain: " + s.Status; return false; }
                }
                int n = own.ChainElements.Count;
                if (n < 2 || !string.Equals(own.ChainElements[n - 1].Certificate.Thumbprint, PinnedCa.Thumbprint, StringComparison.OrdinalIgnoreCase)) {
                    tlsWhy = "not issued by the pinned Orbit root CA"; return false;
                }
                return true;
            }
        }

        // TLS to host:port with SNI "orbit", this PC's certificate when given. Throws; tlsRefused = the handshake failed.
        public static SslStream Connect(string host, int port, string sni, X509Certificate2 clientCert, int timeoutMs, out TcpClient tcp, out bool tlsRefused) {
            tlsRefused = false;
            tcp = new TcpClient(AddressFamily.InterNetwork);
            var ar = tcp.BeginConnect(host, port, null, null);
            if (!ar.AsyncWaitHandle.WaitOne(timeoutMs)) { tcp.Close(); throw new IOException("no answer from " + host + ":" + port + " (timed out)"); }
            tcp.EndConnect(ar);
            tcp.NoDelay = true;
            tcp.Client.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.KeepAlive, true);
            tcp.ReceiveTimeout = timeoutMs; tcp.SendTimeout = timeoutMs;
            X509CertificateCollection certs = null;
            LocalCertificateSelectionCallback pick = null;
            if (clientCert != null) {
                certs = new X509CertificateCollection(new X509Certificate[] { clientCert });
                pick = delegate(object s, string target, X509CertificateCollection local, X509Certificate remote, string[] issuers) { return clientCert; };
            }
            var ssl = new SslStream(tcp.GetStream(), false, Validate, pick);
            try {
                ssl.AuthenticateAsClient(sni, certs, SslProtocols.Tls12, false);
            } catch (Exception e) {
                tlsRefused = tlsWhy == null;   // our own check passed (or never ran): the server ended the handshake
                string why = tlsWhy;
                try { ssl.Dispose(); } catch (Exception) { }
                tcp.Close();
                throw new IOException("secure connection to " + host + ":" + port + " failed: " + (why ?? (e.InnerException != null ? e.InnerException.Message : e.Message)));
            }
            return ssl;
        }

        // ------------------------------------------------------------------ plain HTTP/1.1 over the door
        public static HttpAnswer Request(string host, int port, string sni, string method, string path, string authorization,
                                         byte[] jsonBody, X509Certificate2 clientCert, int timeoutMs) {
            var a = new HttpAnswer();
            TcpClient tcp = null; SslStream ssl = null;
            try {
                bool refused;
                ssl = Connect(host, port, sni, clientCert, timeoutMs, out tcp, out refused);
                var sb = new StringBuilder();
                sb.Append(method).Append(' ').Append(path).Append(" HTTP/1.1\r\n");
                sb.Append("Host: ").Append(sni).Append(':').Append(port.ToString(CultureInfo.InvariantCulture)).Append("\r\n");
                sb.Append("User-Agent: ").Append(UserAgent).Append("\r\nAccept: application/json\r\nConnection: close\r\n");
                if (authorization != null) sb.Append("Authorization: ").Append(authorization).Append("\r\n");
                if (jsonBody != null) sb.Append("Content-Type: application/json\r\nContent-Length: ").Append(jsonBody.Length.ToString(CultureInfo.InvariantCulture)).Append("\r\n");
                sb.Append("\r\n");
                byte[] head = Encoding.ASCII.GetBytes(sb.ToString());
                ssl.Write(head, 0, head.Length);
                if (jsonBody != null) ssl.Write(jsonBody, 0, jsonBody.Length);
                ssl.Flush();
                ReadAnswer(ssl, a, 1024 * 1024, true);
            } catch (IOException e) {
                if (a.Status == 0) { a.Error = e.Message; a.TlsRefused = e.Message.Contains("secure connection"); }
            } catch (Exception e) {
                if (a.Status == 0) a.Error = e.GetType().Name + ": " + e.Message;
            } finally {
                if (ssl != null) try { ssl.Dispose(); } catch (Exception) { }
                if (tcp != null) try { tcp.Close(); } catch (Exception) { }
            }
            return a;
        }

        static string ReadLine(Stream s) {
            var b = new List<byte>();
            while (true) {
                int c = s.ReadByte();
                if (c < 0) { if (b.Count == 0) return null; break; }
                if (c == '\n') break;
                if (b.Count > 16384) throw new IOException("header line too long");
                b.Add((byte)c);
            }
            if (b.Count > 0 && b[b.Count - 1] == '\r') b.RemoveAt(b.Count - 1);
            return Encoding.ASCII.GetString(b.ToArray());
        }

        // Status line + headers (+ the body when readBody). Throws when there is no HTTP answer.
        public static void ReadAnswer(Stream s, HttpAnswer a, int maxBody, bool readBody) {
            string status = ReadLine(s);
            if (status == null || !status.StartsWith("HTTP/1.", StringComparison.Ordinal)) throw new IOException("no HTTP answer");
            string[] parts = status.Split(' ');
            a.Status = parts.Length > 1 ? int.Parse(parts[1], CultureInfo.InvariantCulture) : 0;
            string line;
            int count = 0;
            while (!string.IsNullOrEmpty(line = ReadLine(s))) {
                if (++count > 100) throw new IOException("too many headers");
                int i = line.IndexOf(':');
                if (i > 0) a.Headers[line.Substring(0, i).Trim()] = line.Substring(i + 1).Trim();
            }
            if (!readBody) return;
            ReadAnswerBody(s, a, maxBody);
        }

        // The body of an answer whose headers ReadAnswer already read.
        public static void ReadAnswerBody(Stream s, HttpAnswer a, int maxBody) {
            var ms = new MemoryStream();
            string te, cl;
            if (a.Headers.TryGetValue("Transfer-Encoding", out te) && te.ToLowerInvariant().Contains("chunked")) {
                while (true) {
                    string sz = ReadLine(s);
                    if (sz == null) break;
                    int n = int.Parse(sz.Split(';')[0].Trim(), NumberStyles.HexNumber, CultureInfo.InvariantCulture);
                    if (n == 0) { ReadLine(s); break; }
                    if (ms.Length + n > maxBody) throw new IOException("answer too large");
                    Copy(s, ms, n);
                    ReadLine(s);
                }
            } else if (a.Headers.TryGetValue("Content-Length", out cl)) {
                int n = int.Parse(cl, CultureInfo.InvariantCulture);
                if (n > maxBody) throw new IOException("answer too large");
                Copy(s, ms, n);
            } else {
                byte[] buf = new byte[8192]; int r;
                while ((r = s.Read(buf, 0, buf.Length)) > 0) { ms.Write(buf, 0, r); if (ms.Length > maxBody) throw new IOException("answer too large"); }
            }
            a.Body = ms.ToArray();
        }

        static void Copy(Stream s, Stream to, int n) {
            byte[] buf = new byte[8192];
            while (n > 0) {
                int r = s.Read(buf, 0, Math.Min(buf.Length, n));
                if (r <= 0) throw new IOException("the answer ended early");
                to.Write(buf, 0, r);
                n -= r;
            }
        }

        // An address answers as Orbit (pinned TLS, GET /api/health = 200): the office check.
        public static bool IsOrbit(string host, int port, int timeoutMs) {
            HttpAnswer a = Request(host, port, "orbit", "GET", "/api/health", null, null, null, timeoutMs);
            return a.Error == null && a.Status == 200;
        }

        // The hosts that accept a TCP connection on port within timeoutMs (tried together, 64 at a time). Only a
        // first filter: each one found is then checked as Orbit with IsOrbit.
        public static string[] OpenOn(string[] hosts, int port, int timeoutMs) {
            var open = new List<string>();
            for (int i = 0; i < hosts.Length; i += 64) {
                int n = Math.Min(64, hosts.Length - i);
                var clients = new TcpClient[n];
                var waits = new IAsyncResult[n];
                for (int k = 0; k < n; k++) {
                    clients[k] = new TcpClient(AddressFamily.InterNetwork);
                    try { waits[k] = clients[k].BeginConnect(hosts[i + k], port, null, null); } catch (Exception) { waits[k] = null; }
                }
                DateTime end = DateTime.UtcNow.AddMilliseconds(timeoutMs);
                for (int k = 0; k < n; k++) {
                    try {
                        if (waits[k] != null) {
                            int left = (int)Math.Max(0, (end - DateTime.UtcNow).TotalMilliseconds);
                            if (waits[k].AsyncWaitHandle.WaitOne(left)) { clients[k].EndConnect(waits[k]); open.Add(hosts[i + k]); }
                        }
                    } catch (Exception) { }
                    try { clients[k].Close(); } catch (Exception) { }
                }
            }
            return open.ToArray();
        }
    }

    // ------------------------------------------------------------------ one WebSocket tunnel
    public sealed class Tunnel : IDisposable {
        const string Guid = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
        TcpClient tcp;
        Stream s;
        readonly object sendLock = new object();
        readonly RandomNumberGenerator rng = RandomNumberGenerator.Create();
        public int CloseCode;

        // Opens wss://door/api/door/tunnel?to=<target>. Null and `denied` filled when the door refuses it.
        public static Tunnel Open(string host, int port, string sni, X509Certificate2 cert, string target, int timeoutMs, HttpAnswer denied) {
            TcpClient tcp; bool refused;
            SslStream ssl;
            try { ssl = Door.Connect(host, port, sni, cert, timeoutMs, out tcp, out refused); }
            catch (IOException e) { denied.Error = e.Message; denied.TlsRefused = e.Message.Contains("secure connection"); return null; }
            try {
                byte[] keyBytes = new byte[16];
                using (var r = RandomNumberGenerator.Create()) r.GetBytes(keyBytes);
                string key = Convert.ToBase64String(keyBytes);
                string req = "GET /api/door/tunnel?to=" + target + " HTTP/1.1\r\nHost: " + sni + ":" + port.ToString(CultureInfo.InvariantCulture) +
                             "\r\nUser-Agent: " + Door.UserAgent + "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: " + key +
                             "\r\nSec-WebSocket-Version: 13\r\n\r\n";
                byte[] rb = Encoding.ASCII.GetBytes(req);
                ssl.Write(rb, 0, rb.Length);
                ssl.Flush();
                var a = new HttpAnswer();
                Door.ReadAnswer(ssl, a, 64 * 1024, false);
                if (a.Status != 101) {
                    denied.Status = a.Status;
                    denied.Headers = a.Headers;
                    try { Door.ReadAnswerBody(ssl, denied, 64 * 1024); } catch (Exception) { }
                    ssl.Dispose(); tcp.Close();
                    return null;
                }
                string accept;
                string want;
                using (var sha = SHA1.Create()) want = Convert.ToBase64String(sha.ComputeHash(Encoding.ASCII.GetBytes(key + Guid)));
                if (!a.Headers.TryGetValue("Sec-WebSocket-Accept", out accept) || accept != want) throw new IOException("bad WebSocket answer");
                tcp.ReceiveTimeout = 0; tcp.SendTimeout = 60000;
                var t = new Tunnel();
                t.tcp = tcp; t.s = ssl;
                return t;
            } catch (Exception e) {
                denied.Error = e.Message;
                try { ssl.Dispose(); } catch (Exception) { }
                tcp.Close();
                return null;
            }
        }

        void SendFrame(int opcode, byte[] data, int off, int n) {
            byte[] mask = new byte[4];
            rng.GetBytes(mask);
            int head = 2 + (n < 126 ? 0 : n < 65536 ? 2 : 8) + 4;
            byte[] f = new byte[head + n];
            f[0] = (byte)(0x80 | opcode);
            int p;
            if (n < 126) { f[1] = (byte)(0x80 | n); p = 2; }
            else if (n < 65536) { f[1] = 0x80 | 126; f[2] = (byte)(n >> 8); f[3] = (byte)n; p = 4; }
            else { f[1] = 0x80 | 127; long ln = n; for (int i = 0; i < 8; i++) f[2 + i] = (byte)(ln >> (56 - 8 * i)); p = 10; }
            Buffer.BlockCopy(mask, 0, f, p, 4); p += 4;
            for (int i = 0; i < n; i++) f[p + i] = (byte)(data[off + i] ^ mask[i & 3]);
            lock (sendLock) { s.Write(f, 0, f.Length); s.Flush(); }
        }

        public void Send(byte[] data, int off, int n) { SendFrame(2, data, off, n); }

        public void Close(int code) {
            try { SendFrame(8, new byte[] { (byte)(code >> 8), (byte)code }, 0, 2); } catch (Exception) { }
        }

        static void ReadExact(Stream s, byte[] b, int n) {
            int got = 0;
            while (got < n) { int r = s.Read(b, got, n - got); if (r <= 0) throw new EndOfStreamException(); got += r; }
        }

        // The next data message (binary or text), or null when the tunnel ended (CloseCode set when the door closed it).
        public byte[] Receive() {
            var msg = new MemoryStream();
            byte[] h = new byte[2];
            while (true) {
                try { ReadExact(s, h, 2); } catch (Exception) { return null; }
                bool fin = (h[0] & 0x80) != 0;
                int op = h[0] & 0x0F;
                long len = h[1] & 0x7F;
                byte[] ext;
                if (len == 126) { ext = new byte[2]; ReadExact(s, ext, 2); len = (ext[0] << 8) | ext[1]; }
                else if (len == 127) { ext = new byte[8]; ReadExact(s, ext, 8); len = 0; for (int i = 0; i < 8; i++) len = (len << 8) | ext[i]; }
                if (len > 16 * 1024 * 1024) return null;
                byte[] mask = null;
                if ((h[1] & 0x80) != 0) { mask = new byte[4]; ReadExact(s, mask, 4); }
                byte[] payload = new byte[len];
                ReadExact(s, payload, (int)len);
                if (mask != null) for (int i = 0; i < payload.Length; i++) payload[i] ^= mask[i & 3];
                if (op == 8) { CloseCode = payload.Length >= 2 ? (payload[0] << 8) | payload[1] : 1005; try { Close(1000); } catch (Exception) { } return null; }
                if (op == 9) { try { SendFrame(10, payload, 0, payload.Length); } catch (Exception) { return null; } continue; }
                if (op == 10) continue;
                msg.Write(payload, 0, payload.Length);
                if (fin) return msg.ToArray();
            }
        }

        public void Dispose() {
            try { s.Dispose(); } catch (Exception) { }
            try { tcp.Close(); } catch (Exception) { }
        }
    }

    // ------------------------------------------------------------------ the local relay (127.0.0.1)
    public sealed class Relay {
        public readonly int LocalPort;
        public readonly string Target;
        public string DoorHost;
        public int DoorPort;
        public string Sni = "orbit";
        public volatile X509Certificate2 Certificate;
        TcpListener listener;
        volatile bool stopping;
        public long Opened, Failed;
        public int TlsRefusedInRow;      // the door refused this PC's certificate in the handshake, in a row
        public string LastDenyCode;      // the door's answer code (door_revoked, door_unknown_certificate, ...)
        public int LastDenyStatus;
        public string LastError;
        public DateTime LastOk = DateTime.MinValue;
        int open;

        public Relay(int localPort, string target) { LocalPort = localPort; Target = target; }

        public void Start() {
            listener = new TcpListener(IPAddress.Loopback, LocalPort);
            listener.ExclusiveAddressUse = true;
            listener.Start(128);
            Task.Run(() => Accept());
        }

        public void Stop() { stopping = true; try { listener.Stop(); } catch (Exception) { } }

        public int OpenNow { get { return open; } }

        async Task Accept() {
            while (!stopping) {
                TcpClient c = null;
                try { c = await listener.AcceptTcpClientAsync().ConfigureAwait(false); } catch (Exception) { }
                if (c == null) { if (stopping) return; await Task.Delay(200).ConfigureAwait(false); continue; }
                var t = Task.Run(() => Handle(c));
            }
        }

        void Handle(TcpClient local) {
            Interlocked.Increment(ref open);
            Tunnel t = null;
            try {
                X509Certificate2 cert = Certificate;
                if (cert == null) { LastError = "no door certificate yet"; Interlocked.Increment(ref Failed); return; }
                var denied = new HttpAnswer();
                t = Tunnel.Open(DoorHost, DoorPort, Sni, cert, Target, 15000, denied);
                if (t == null) {
                    Interlocked.Increment(ref Failed);
                    if (denied.TlsRefused) {
                        // The door's TLS refused this certificate 3 times in a row: stop using it at once (the door
                        // counts refused attempts per address, and a branch shares one address).
                        if (Interlocked.Increment(ref TlsRefusedInRow) >= 3) Certificate = null;
                    } else if (denied.Status > 0) {
                        TlsRefusedInRow = 0;
                        LastDenyStatus = denied.Status;
                        LastDenyCode = Code(denied.Text);
                        if (IsFinal(LastDenyCode)) Certificate = null;   // the door step drops it and asks again
                    }
                    LastError = denied.Error ?? ("HTTP " + denied.Status + " " + (LastDenyCode ?? ""));
                    return;
                }
                TlsRefusedInRow = 0;
                LastOk = DateTime.UtcNow;
                Interlocked.Increment(ref Opened);
                local.NoDelay = true;
                NetworkStream ls = local.GetStream();
                Tunnel tt = t;
                var up = Task.Run(() => {
                    byte[] buf = new byte[16384];
                    try {
                        int n;
                        while ((n = ls.Read(buf, 0, buf.Length)) > 0) tt.Send(buf, 0, n);
                    } catch (Exception) { }
                    tt.Close(1000);
                });
                try {
                    byte[] m;
                    while ((m = tt.Receive()) != null) ls.Write(m, 0, m.Length);
                } catch (Exception) { }
                if (tt.CloseCode == 4403) { LastDenyCode = "door_closed_by_orbit"; LastDenyStatus = 403; Certificate = null; }
                try { local.Client.Shutdown(SocketShutdown.Both); } catch (Exception) { }
                up.Wait(5000);
            } catch (Exception e) {
                LastError = e.Message;
            } finally {
                if (t != null) t.Dispose();
                try { local.Close(); } catch (Exception) { }
                Interlocked.Decrement(ref open);
            }
        }

        // Answers that won't change by trying again with this certificate.
        public static bool IsFinal(string code) {
            return code == "door_revoked" || code == "door_unknown_certificate" || code == "door_expired" || code == "door_certificate_required";
        }

        public static string Code(string json) {
            if (string.IsNullOrEmpty(json)) return null;
            int i = json.IndexOf("\"code\"", StringComparison.Ordinal);
            if (i < 0) return null;
            int a = json.IndexOf('"', json.IndexOf(':', i) + 1);
            int b = a < 0 ? -1 : json.IndexOf('"', a + 1);
            return a < 0 || b < 0 ? null : json.Substring(a + 1, b - a - 1);
        }
    }

    // ------------------------------------------------------------------ the PC's key and certificate
    public static class Keys {
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct CRYPT_KEY_PROV_INFO {
            public string pwszContainerName;
            public string pwszProvName;
            public uint dwProvType;
            public uint dwFlags;
            public uint cProvParam;
            public IntPtr rgProvParam;
            public uint dwKeySpec;
        }
        [DllImport("crypt32.dll", SetLastError = true)]
        static extern bool CertSetCertificateContextProperty(IntPtr pCertContext, uint dwPropId, uint dwFlags, ref CRYPT_KEY_PROV_INFO pvData);
        const uint CERT_KEY_PROV_INFO_PROP_ID = 2;
        const uint NCRYPT_MACHINE_KEY_FLAG = 0x20;
        const string Ksp = "Microsoft Software Key Storage Provider";

        // A new RSA 2048 key, NOT exportable, in the machine store (machine) or the user's (tests). Returns its name.
        public static string NewKey(bool machine) {
            string name = "Orbit-Door-" + Guid.NewGuid().ToString("N");
            var p = new CngKeyCreationParameters();
            p.Provider = new CngProvider(Ksp);
            p.ExportPolicy = CngExportPolicies.None;
            p.KeyUsage = CngKeyUsages.Signing;
            p.KeyCreationOptions = machine ? CngKeyCreationOptions.MachineKey : CngKeyCreationOptions.None;
            p.Parameters.Add(new CngProperty("Length", BitConverter.GetBytes(2048), CngPropertyOptions.None));
            using (CngKey k = CngKey.Create(CngAlgorithm.Rsa, name, p)) { }
            return name;
        }

        static CngKey OpenKey(string name, bool machine) {
            return CngKey.Open(name, new CngProvider(Ksp), machine ? CngKeyOpenOptions.MachineKey : CngKeyOpenOptions.None);
        }

        public static bool KeyExists(string name, bool machine) {
            try { return CngKey.Exists(name, new CngProvider(Ksp), machine ? CngKeyOpenOptions.MachineKey : CngKeyOpenOptions.None); } catch (Exception) { return false; }
        }

        // PKCS#10 request (PEM) signed with the key; Orbit takes only the public key from it.
        public static string Csr(string keyName, bool machine, string commonName) {
            using (CngKey k = OpenKey(keyName, machine))
            using (var rsa = new RSACng(k)) {
                var req = new CertificateRequest(new X500DistinguishedName("CN=" + commonName.Replace(",", " ").Replace("=", " ")), rsa, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
                byte[] der = req.CreateSigningRequest();
                return "-----BEGIN CERTIFICATE REQUEST-----\n" + Convert.ToBase64String(der, Base64FormattingOptions.InsertLineBreaks).Replace("\r\n", "\n") + "\n-----END CERTIFICATE REQUEST-----\n";
            }
        }

        // The signed certificate into LocalMachine\My (or CurrentUser\My), tied to the key. Returns its thumbprint.
        public static string Install(byte[] certDer, string keyName, bool machine) {
            var cert = new X509Certificate2(certDer);
            using (CngKey k = OpenKey(keyName, machine))
            using (var rsa = new RSACng(k)) {
                var pub = cert.GetRSAPublicKey();
                if (pub == null) throw new CryptographicException("the certificate has no RSA key");
                RSAParameters a = pub.ExportParameters(false), b = rsa.ExportParameters(false);
                if (Convert.ToBase64String(a.Modulus) != Convert.ToBase64String(b.Modulus)) throw new CryptographicException("the certificate is not for this PC's key");
            }
            var info = new CRYPT_KEY_PROV_INFO();
            info.pwszContainerName = keyName;
            info.pwszProvName = Ksp;
            info.dwProvType = 0;
            info.dwFlags = machine ? NCRYPT_MACHINE_KEY_FLAG : 0;
            info.dwKeySpec = 0;
            if (!CertSetCertificateContextProperty(cert.Handle, CERT_KEY_PROV_INFO_PROP_ID, 0, ref info))
                throw new CryptographicException(Marshal.GetLastWin32Error());
            cert.FriendlyName = "Orbit door";
            using (var store = new X509Store(StoreName.My, machine ? StoreLocation.LocalMachine : StoreLocation.CurrentUser)) {
                store.Open(OpenFlags.ReadWrite);
                store.Add(cert);
            }
            return cert.Thumbprint;
        }

        public static X509Certificate2 Find(string thumbprint, bool machine) {
            if (string.IsNullOrEmpty(thumbprint)) return null;
            using (var store = new X509Store(StoreName.My, machine ? StoreLocation.LocalMachine : StoreLocation.CurrentUser)) {
                store.Open(OpenFlags.ReadOnly);
                foreach (X509Certificate2 c in store.Certificates.Find(X509FindType.FindByThumbprint, thumbprint, false))
                    if (c.HasPrivateKey) return c;
            }
            return null;
        }

        // Removes the certificate (by thumbprint, when given) and the key (by name, when given).
        public static void Remove(string thumbprint, string keyName, bool machine) {
            if (!string.IsNullOrEmpty(thumbprint)) {
                using (var store = new X509Store(StoreName.My, machine ? StoreLocation.LocalMachine : StoreLocation.CurrentUser)) {
                    store.Open(OpenFlags.ReadWrite);
                    foreach (X509Certificate2 c in store.Certificates.Find(X509FindType.FindByThumbprint, thumbprint, false)) store.Remove(c);
                }
            }
            if (!string.IsNullOrEmpty(keyName) && KeyExists(keyName, machine)) {
                using (CngKey k = OpenKey(keyName, machine)) k.Delete();
            }
        }

        // Every "Orbit door" certificate in the store (the uninstall removes them all).
        public static string[] AllDoorThumbprints(bool machine) {
            var list = new List<string>();
            using (var store = new X509Store(StoreName.My, machine ? StoreLocation.LocalMachine : StoreLocation.CurrentUser)) {
                store.Open(OpenFlags.ReadOnly);
                foreach (X509Certificate2 c in store.Certificates) if (c.FriendlyName == "Orbit door") list.Add(c.Thumbprint);
            }
            return list.ToArray();
        }
    }
}
'@

# ---------------------------------------------------------------- log
function Write-DoorLog {
    param([string]$Message, [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    try {
        if (-not (Test-Path -LiteralPath $DataDir)) { return }
        if ((Test-Path -LiteralPath $script:LogFile) -and (Get-Item -LiteralPath $script:LogFile).Length -gt 512KB) {
            Move-Item -LiteralPath $script:LogFile -Destination ($script:LogFile + '.1') -Force
        }
        Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8
    } catch { }
}

function Write-DoorLogOnce {
    # The same problem once per -Minutes: a PC that can't reach Orbit for a day writes a few lines, not thousands.
    param([string]$Key, [string]$Message, [string]$Level = 'WARN', [int]$Minutes = 60)
    $now = [datetime]::UtcNow
    if ($script:LastLogged.ContainsKey($Key) -and ($now - $script:LastLogged[$Key]).TotalMinutes -lt $Minutes) { return }
    $script:LastLogged[$Key] = $now
    Write-DoorLog $Message $Level
}

function Import-DoorType {
    # Compiled once and cached like OrbitCommon's Import-OrbitType (this source needs System.Core). As SYSTEM a DLL is
    # only ever loaded from a folder normal users can't write (C:\ProgramData\Orbit\cache), else compiled in memory.
    if ('OrbitDoorClient.Door' -as [type]) { return }
    $refs = @('System.Core', 'System.Numerics')
    $cache = $null
    if (Get-Command Get-OrbitCacheDir -ErrorAction SilentlyContinue) {
        $c = Get-OrbitCacheDir
        $isSystem = [Security.Principal.WindowsIdentity]::GetCurrent().IsSystem
        if ((-not $isSystem) -or [bool]$env:ORBIT_DATA_DIR -or $c.StartsWith((Join-Path $env:ProgramData 'Orbit'), [StringComparison]::OrdinalIgnoreCase)) { $cache = $c }
    }
    if ($cache) {
        $sha = [Security.Cryptography.SHA256]::Create()
        $hash = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($script:DoorSource))[0..7] | ForEach-Object { $_.ToString('x2') })
        $dll = Join-Path $cache "OrbitDoorClient-$hash.dll"
        if (Test-Path -LiteralPath $dll) { try { Add-Type -Path $dll; return } catch { } }
        $tmp = Join-Path $cache ("OrbitDoorClient-{0}.{1}.build.dll" -f $hash, [guid]::NewGuid().ToString('N'))
        try {
            Add-Type -TypeDefinition $script:DoorSource -Language CSharp -ReferencedAssemblies $refs -OutputAssembly $tmp -OutputType Library
            if (-not ('OrbitDoorClient.Door' -as [type])) { Add-Type -Path $tmp }
            try { Copy-Item -LiteralPath $tmp -Destination $dll -Force } catch { }
            return
        } catch { }
    }
    Add-Type -TypeDefinition $script:DoorSource -Language CSharp -ReferencedAssemblies $refs
}

# ---------------------------------------------------------------- settings of this PC
function Get-DoorConfig {
    # installed.json + the pinned CA + the update identity -> @{ Ok; Error; DeviceKey; Identity; Ca; HttpsPort; ZabbixPort;
    # PublicIp; ServerIp }. Read again on every start (an update may change the address).
    $fail = { param($why) return @{ Ok = $false; Error = $why } }
    $inst = $null
    try { $inst = [IO.File]::ReadAllText((Join-Path $DataDir 'installed.json')) | ConvertFrom-Json } catch { return (& $fail 'no installed.json') }
    $get = { param($n) $p = $inst.PSObject.Properties[$n]; if ($p -and $null -ne $p.Value) { [string]$p.Value } else { '' } }
    $key = & $get 'device_key'
    if (-not $key) { $meta = & $get 'host_metadata'; if ($meta -match '(^|;)key=([^;]+)') { $key = $Matches[2] } }
    if (-not $key) { return (& $fail 'installed.json has no device_key') }
    $https = 8443
    if ((& $get 'dashboard') -match ':(\d{2,5})$') { $https = [int]$Matches[1] }
    $zbx = 10051
    if ((& $get 'server_active') -match ':(\d{2,5})$') { $zbx = [int]$Matches[1] }
    $server = & $get 'server_ip'
    $public = & $get 'public_ip'
    # A private server_ip (e.g. Orbit's address on a cabled office network, found by Setup; request 137) is an office
    # address, never the public one, and counts as a known Orbit address.
    $script:InstalledServerIp = $null
    if ($server -and (Test-DoorPrivateIp $server)) { $script:InstalledServerIp = $server }
    if (-not $public -and $server -and ($OfficeServers -notcontains $server) -and -not (Test-DoorPrivateIp $server)) { $public = $server }
    $caPath = Join-Path $ProgramDir 'orbit-root-ca.crt'
    if (-not (Test-Path -LiteralPath $caPath)) { return (& $fail "no pinned Orbit root CA ($caPath)") }
    $ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $caPath
    $pin = & $get 'ca_thumbprint'
    if ($pin -and $pin -ne $ca.Thumbprint) { return (& $fail "pinned CA file does not match installed.json ($pin)") }
    $idFile = Join-Path $DataDir 'update-id.txt'
    $identity = $null
    if (Test-Path -LiteralPath $idFile) { $identity = ([IO.File]::ReadAllText($idFile)).Trim() }
    if ($identity -and $identity -notmatch '^[0-9a-fA-F]{32,128}$') { $identity = $null }
    return @{ Ok = $true; Error = $null; DeviceKey = $key; Identity = $identity; Ca = $ca; HttpsPort = $https; ZabbixPort = $zbx
        PublicIp = $public; ServerIp = $server; Hostname = $env:COMPUTERNAME }
}

function Read-DoorState {
    try { if (Test-Path -LiteralPath $script:StateFile) { return ([IO.File]::ReadAllText($script:StateFile) | ConvertFrom-Json) } } catch { }
    return $null
}

function Save-DoorState {
    param([hashtable]$State)
    if (-not (Test-Path -LiteralPath $script:DoorDir)) { New-Item -ItemType Directory -Path $script:DoorDir -Force | Out-Null }
    $State['updated_at'] = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    $enc = New-Object Text.UTF8Encoding($false)
    $tmp = $script:StateFile + '.tmp'
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $State -Depth 4), $enc)
    Move-Item -LiteralPath $tmp -Destination $script:StateFile -Force
}

function ConvertTo-DoorHashtable {
    param($Object)
    $h = @{}
    if ($null -eq $Object) { return $h }
    foreach ($p in $Object.PSObject.Properties) { $h[$p.Name] = $p.Value }
    return $h
}

# ---------------------------------------------------------------- the hosts file (the installer's line, same tag)
function Get-DoorHostsIp {
    # The address the Orbit names point at now (the installer's tagged line), or $null.
    if (-not (Test-Path -LiteralPath $HostsFile)) { return $null }
    foreach ($l in [IO.File]::ReadAllLines($HostsFile)) {
        if ($l -match [regex]::Escape($script:HostsTag)) {
            $tok = @(($l -replace '#.*$', '').Trim() -split '\s+')
            if ($tok.Count -ge 2 -and $tok -contains 'orbit') { return $tok[0] }
        }
    }
    return $null
}

function Set-DoorHostsIp {
    # One line "<ip>  orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent (...)", like the installer's; other lines
    # stay. Written only when it changes. Returns $true when it changed.
    param([Parameter(Mandatory = $true)][string]$Ip, [string]$Why = 'Orbit door')
    $lines = @()
    if (Test-Path -LiteralPath $HostsFile) { $lines = @([IO.File]::ReadAllLines($HostsFile)) }
    $keep = @()
    foreach ($l in $lines) {
        if ($l -match [regex]::Escape($script:HostsTag)) { continue }
        $body = ($l -replace '#.*$', '').Trim()
        if ($body) {
            $tok = @($body -split '\s+')
            if ($tok.Count -ge 2) {
                $names = @($tok[1..($tok.Count - 1)])
                if (@($names | Where-Object { $script:HostNames -notcontains $_.ToLowerInvariant() }).Count -eq 0) { continue }
            }
        }
        $keep += $l
    }
    while ($keep.Count -gt 0 -and -not $keep[$keep.Count - 1].Trim()) { $keep = @($keep | Select-Object -First ($keep.Count - 1)) }
    $keep += ("{0}`t{1}`t{2} ({3})" -f $Ip, ($script:HostNames -join ' '), $script:HostsTag, $Why)
    $new = ($keep -join "`r`n") + "`r`n"
    $old = ''
    if (Test-Path -LiteralPath $HostsFile) { $old = [IO.File]::ReadAllText($HostsFile) }
    if ($new -eq $old) { return $false }
    if (Test-Path -LiteralPath $HostsFile) {
        $attr = (Get-Item -LiteralPath $HostsFile -Force).Attributes
        if ($attr -band [IO.FileAttributes]::ReadOnly) { Set-ItemProperty -LiteralPath $HostsFile -Name Attributes -Value ($attr -bxor [IO.FileAttributes]::ReadOnly) }
    }
    [IO.File]::WriteAllText($HostsFile, $new, [Text.Encoding]::ASCII)
    try { Clear-DnsClientCache -ErrorAction Stop } catch { }
    Write-DoorLog "hosts: $($script:HostNames -join ' ') -> $Ip ($Why)"
    return $true
}

# ---------------------------------------------------------------- where is this PC?
function Test-DoorTcp {
    # Something accepts a TCP connection on HostName:Port within TimeoutMs (no TLS; the quick office check).
    param([string]$HostName, [int]$Port, [int]$TimeoutMs = 1500)
    $c = New-Object Net.Sockets.TcpClient
    try {
        $ar = $c.BeginConnect($HostName, $Port, $null, $null)
        if (-not $ar.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
        $c.EndConnect($ar)
        return $true
    } catch { return $false } finally { $c.Close() }
}

# ---------------------------------------------------------------- Orbit's office addresses (request 137)
function Test-DoorIp {
    param([string]$Text)
    $ip = $null
    return ($Text -match '^\d{1,3}(\.\d{1,3}){3}$' -and [Net.IPAddress]::TryParse($Text, [ref]$ip))
}

function Test-DoorPrivateIp {
    param([string]$Ip)
    return ((Test-DoorIp $Ip) -and ($Ip -match '^10\.' -or $Ip -match '^192\.168\.' -or $Ip -match '^172\.(1[6-9]|2[0-9]|3[01])\.'))
}

function ConvertTo-DoorUInt32 {
    param([string]$Ip)
    $b = ([Net.IPAddress]::Parse($Ip)).GetAddressBytes()
    return ([uint32]$b[0] * 16777216) + ([uint32]$b[1] * 65536) + ([uint32]$b[2] * 256) + [uint32]$b[3]
}

function ConvertFrom-DoorUInt32 {
    param([uint32]$Value)
    return '{0}.{1}.{2}.{3}' -f [math]::Floor($Value / 16777216), ([math]::Floor($Value / 65536) % 256), ([math]::Floor($Value / 256) % 256), ($Value % 256)
}

function Get-DoorLocalNetworks {
    # This PC's IPv4 addresses with their prefix length (connected cards only; no 127.x, no 169.254.x).
    $out = @()
    try {
        foreach ($n in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            if ([string]$n.OperationalStatus -ne 'Up' -or [string]$n.NetworkInterfaceType -eq 'Loopback') { continue }
            foreach ($u in $n.GetIPProperties().UnicastAddresses) {
                if ([string]$u.Address.AddressFamily -ne 'InterNetwork' -or $null -eq $u.IPv4Mask) { continue }
                $s = $u.Address.ToString()
                if ($s -like '127.*' -or $s -like '169.254.*') { continue }
                $bits = 0
                foreach ($b in $u.IPv4Mask.GetAddressBytes()) { for ($i = 7; $i -ge 0; $i--) { if ($b -band (1 -shl $i)) { $bits++ } } }
                if ($bits -eq 0) { continue }
                $out += [pscustomobject]@{ ip = $s; prefix = $bits }
            }
        }
    } catch { }
    return $out
}

function Get-DoorPrefixMask {
    param([int]$Prefix)
    if ($Prefix -le 0) { return [uint32]0 }
    return [uint32]([math]::Pow(2, 32) - [math]::Pow(2, 32 - $Prefix))
}

function Test-DoorSameNetwork {
    # $Ip is on one of the networks in $Local (Get-DoorLocalNetworks).
    param([string]$Ip, [object[]]$Local)
    if (-not (Test-DoorIp $Ip)) { return $false }
    $v = ConvertTo-DoorUInt32 $Ip
    foreach ($l in @($Local)) {
        $m = Get-DoorPrefixMask ([int]$l.prefix)
        if (((ConvertTo-DoorUInt32 ([string]$l.ip)) -band $m) -eq ($v -band $m)) { return $true }
    }
    return $false
}

function Get-DoorScanHosts {
    # The other addresses of this PC's own networks to search for Orbit: private networks of /22 to /30 only (at most
    # 1022 addresses each, 2048 in all). -AnyRange: tests (127.x).
    param([object[]]$Local, [switch]$AnyRange)
    $hosts = New-Object System.Collections.Generic.List[string]
    $own = @($Local | ForEach-Object { [string]$_.ip })
    foreach ($l in @($Local)) {
        $p = [int]$l.prefix
        if ($p -lt 22 -or $p -gt 30) { continue }
        $ip = [string]$l.ip
        if (-not (Test-DoorPrivateIp $ip) -and -not $AnyRange) { continue }
        $m = Get-DoorPrefixMask $p
        $net = (ConvertTo-DoorUInt32 $ip) -band $m
        $count = [uint32][math]::Pow(2, 32 - $p)
        for ($k = [uint32]1; $k -lt ($count - 1) -and $hosts.Count -lt 2048; $k++) {
            $h = ConvertFrom-DoorUInt32 ([uint32]($net + $k))
            if ($own -notcontains $h -and -not $hosts.Contains($h)) { $hosts.Add($h) }
        }
    }
    return $hosts.ToArray()
}

function Read-DoorServers {
    try { if (Test-Path -LiteralPath $script:ServersFile) { return ([IO.File]::ReadAllText($script:ServersFile) | ConvertFrom-Json) } } catch { }
    return $null
}

function Get-DoorServersField {
    param($Json, [string]$Name, $Default = $null)
    if ($Json -and $Json.PSObject.Properties[$Name]) { return $Json.$Name }
    return $Default
}

function Save-DoorServers {
    # orbit-servers.json: learned (newest first), scanned_at, fails (runs in a row without Orbit). A field not given
    # keeps its value.
    param([object[]]$Learned, [string]$ScannedAt, [int]$Fails = -1, [switch]$KeepLearned, [switch]$KeepScanned)
    $j = Read-DoorServers
    if ($KeepLearned) { $Learned = @(Get-DoorServersField $j 'learned' @()) }
    if ($KeepScanned) { $ScannedAt = [string](Get-DoorServersField $j 'scanned_at' '') }
    if ($Fails -lt 0) { $Fails = [int](Get-DoorServersField $j 'fails' 0) }
    $enc = New-Object Text.UTF8Encoding($false)
    $tmp = $script:ServersFile + '.tmp'
    $body = [ordered]@{ learned = @($Learned); scanned_at = $(if ($ScannedAt) { $ScannedAt } else { $null }); fails = $Fails }
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $body -Depth 4), $enc)
    Move-Item -LiteralPath $tmp -Destination $script:ServersFile -Force
}

function Get-DoorBuiltInServers {
    # The office addresses this PC was given: the built-in ones and the private server_ip of installed.json.
    $list = @($OfficeServers)
    if ($script:InstalledServerIp -and ($list -notcontains $script:InstalledServerIp)) { $list += $script:InstalledServerIp }
    return $list
}

function Get-DoorKnownServers {
    # The built-in office addresses, then the ones this PC found by itself (newest first).
    $list = New-Object System.Collections.Generic.List[string]
    foreach ($ip in @(Get-DoorBuiltInServers)) { if (-not $list.Contains($ip)) { $list.Add($ip) } }
    $j = Read-DoorServers
    if ($j -and $j.PSObject.Properties['learned']) {
        foreach ($s in @($j.learned)) {
            $ip = [string]$s.ip
            if ((Test-DoorIp $ip) -and $ip -notlike '127.*' -and -not $list.Contains($ip)) { $list.Add($ip) }
        }
    }
    return $list.ToArray()
}

function Save-DoorKnownServer {
    # Keeps an address that answered as Orbit for next time (the built-in ones are not stored) and ends the count of
    # runs without Orbit. Writes only on a change.
    param([string]$Ip)
    if (-not (Test-DoorIp $Ip)) { return }
    $j = Read-DoorServers
    $old = @(Get-DoorServersField $j 'learned' @())
    $fails = [int](Get-DoorServersField $j 'fails' 0)
    if ($Ip -like '127.*' -or (@(Get-DoorBuiltInServers) -contains $Ip) -or ($old.Count -gt 0 -and [string]$old[0].ip -eq $Ip)) {
        if ($fails -ne 0) { try { Save-DoorServers -KeepLearned -KeepScanned -Fails 0 } catch { } }
        return
    }
    $new = @([pscustomobject]@{ ip = $Ip; found_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ') })
    $new += @($old | Where-Object { [string]$_.ip -ne $Ip } | Select-Object -First ($script:KeepLearned - 1))
    try { Save-DoorServers -Learned $new -KeepScanned -Fails 0; Write-DoorLog "Orbit address kept for next time: $Ip" } catch { }
}

function Add-DoorFail {
    # One more run in a row without Orbit; returns the new count.
    $n = [int](Get-DoorServersField (Read-DoorServers) 'fails' 0) + 1
    try { Save-DoorServers -KeepLearned -KeepScanned -Fails $n } catch { }
    return $n
}

function Test-DoorScanDue {
    # At most one search of the own network every 30 minutes; the time is noted at once.
    param([datetime]$NowUtc = [datetime]::UtcNow)
    $at = [string](Get-DoorServersField (Read-DoorServers) 'scanned_at' '')
    if ($at) {
        try {
            $t = [datetime]::Parse($at, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal')
            if (($NowUtc - $t).TotalMinutes -lt $script:ScanEveryMinutes -and $t -le $NowUtc) { return $false }
        } catch { }
    }
    try { Save-DoorServers -KeepLearned -ScannedAt $NowUtc.ToString('yyyy-MM-ddTHH:mm:ssZ') } catch { return $false }
    return $true
}

function Get-DoorNeighbours {
    # Addresses this PC talked to lately (its neighbour cache), to try before searching the whole network.
    try {
        return @(Get-NetNeighbor -AddressFamily IPv4 -ErrorAction Stop |
            Where-Object { [string]$_.State -in @('Reachable', 'Stale', 'Delay', 'Probe', 'Permanent') } |
            ForEach-Object { [string]$_.IPAddress })
    } catch { return @() }
}

function Find-OfficeServer {
    # The first known office address that answers as Orbit (pinned TLS, /api/health), those on this PC's own network
    # first, or $null. With -Scan (request 137), when none answers and none of the addresses this PC was given is on its
    # own network (a learned one may be stale: Orbit's card on that network can change), the own network is searched:
    # only after 3 runs in a row without Orbit, at most every 30 minutes, after a random wait; the neighbour cache first,
    # then the whole network, 64 addresses at a time. An address that answers is kept (Save-DoorKnownServer).
    param([hashtable]$Config, [int]$TimeoutMs = 2500, [switch]$Scan, [object[]]$Local, [switch]$AnyRange)
    if ($null -eq $Local) { $Local = @(Get-DoorLocalNetworks) }
    $known = @(Get-DoorKnownServers)
    $near = @($known | Where-Object { Test-DoorSameNetwork -Ip $_ -Local $Local })
    $ordered = @($near) + @($known | Where-Object { $near -notcontains $_ })
    foreach ($ip in $ordered) {
        if ([OrbitDoorClient.Door]::IsOrbit($ip, $Config.HttpsPort, $TimeoutMs)) { Save-DoorKnownServer $ip; return $ip }
    }
    if (-not $Scan) { return $null }
    $fails = Add-DoorFail
    $given = @(Get-DoorBuiltInServers | Where-Object { Test-DoorSameNetwork -Ip $_ -Local $Local })
    if ($given.Count -gt 0) { return $null }   # Orbit is only down: its address on this network was given, not guessed
    if ($fails -lt $script:ScanAfterFails) { return $null }
    $hosts = @(Get-DoorScanHosts -Local $Local -AnyRange:$AnyRange)
    if ($hosts.Count -eq 0 -or -not (Test-DoorScanDue)) { return $null }
    if ($script:ScanJitterSeconds -gt 0) { Start-Sleep -Seconds (Get-Random -Minimum 0 -Maximum $script:ScanJitterSeconds) }
    $first = @(Get-DoorNeighbours | Where-Object { $hosts -contains $_ })
    $rest = @($hosts | Where-Object { $first -notcontains $_ })
    Write-DoorLog "no Orbit at the known addresses: looking on this PC's network ($($first.Count) recent neighbours, then $($rest.Count) addresses, TCP $($Config.HttpsPort))"
    $answered = 0
    foreach ($group in @(, $first) + @(, $rest)) {
        if (@($group).Count -eq 0) { continue }
        $open = @([OrbitDoorClient.Door]::OpenOn([string[]]@($group), [int]$Config.HttpsPort, 800))
        $answered += $open.Count
        foreach ($ip in @($open | Select-Object -First 16)) {
            if ([OrbitDoorClient.Door]::IsOrbit($ip, $Config.HttpsPort, $TimeoutMs)) {
                Write-DoorLog "Orbit found on this PC's network: $ip"
                Save-DoorKnownServer $ip
                return $ip
            }
        }
    }
    Write-DoorLog "no Orbit on this PC's network ($answered answered on TCP $($Config.HttpsPort), none as Orbit)" 'WARN'
    return $null
}

function Invoke-DoorOfficeAddress {
    # A PC installed in the office whose Orbit address stopped answering (request 137): find the address that answers
    # and point the Orbit names at it. Nothing changes while no address answers (e.g. Orbit is being updated).
    param([hashtable]$Config, [string]$Current, [object[]]$Local, [switch]$AnyRange)
    try { $lock = [IO.File]::Open((Join-Path $DataDir 'door.lock'), 'OpenOrCreate', 'ReadWrite', 'None') } catch { return $null }
    try {
        Import-DoorType
        [OrbitDoorClient.Door]::PinnedCa = $Config.Ca
        [OrbitDoorClient.Door]::UserAgent = "OrbitDoor/$script:DoorVersion"
        if ($Current -and $Current -notlike '127.*' -and [OrbitDoorClient.Door]::IsOrbit($Current, $Config.HttpsPort, 2500)) {
            Save-DoorKnownServer $Current
            return $Current
        }
        $found = Find-OfficeServer -Config $Config -Scan -Local $Local -AnyRange:$AnyRange
        if ($found) {
            if ($found -ne $Current) { [void](Set-DoorHostsIp -Ip $found -Why 'Orbit address on this network') }
            return $found
        }
        Write-DoorLogOnce 'office-none' "Orbit does not answer at $Current or at any known address; trying again in 5 minutes"
        return $null
    } finally { $lock.Dispose() }
}

# ---------------------------------------------------------------- the door certificate
function Get-DoorCertificate {
    # This PC's current door certificate from the store (with its key), or $null.
    param([hashtable]$State)
    if ($null -eq $State -or -not $State['thumbprint']) { return $null }
    try { return [OrbitDoorClient.Keys]::Find([string]$State['thumbprint'], $script:Machine) } catch { return $null }
}

function Remove-DoorCertificate {
    # The current certificate and key go (revoked, refused, replaced). State keeps the reason.
    param([hashtable]$State, [string]$Why)
    try { [OrbitDoorClient.Keys]::Remove([string]$State['thumbprint'], [string]$State['key_name'], $script:Machine) } catch { Write-DoorLog "could not remove the old certificate: $($_.Exception.Message)" 'WARN' }
    $State['thumbprint'] = $null; $State['key_name'] = $null; $State['not_after'] = $null; $State['fingerprint'] = $null
    $State['dropped_at'] = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ'); $State['dropped_why'] = $Why
    Write-DoorLog "door certificate dropped: $Why" 'WARN'
}

function Request-DoorCertificate {
    # Asks Orbit for a certificate (new key, or the pending one while Orbit says "not yet"). Returns the new state's
    # status: issued | waiting | revoked | refused | unreachable. Never throws.
    param([hashtable]$Config, [hashtable]$State, [datetime]$NowUtc = [datetime]::UtcNow)
    if (-not $Config.Identity) { $State['status'] = 'waiting'; $State['last_error'] = 'no update identity yet (update-id.txt)'; return 'waiting' }
    try {
        $keyName = [string]$State['pending_key']
        if (-not $keyName -or -not [OrbitDoorClient.Keys]::KeyExists($keyName, $script:Machine)) {
            $keyName = [OrbitDoorClient.Keys]::NewKey($script:Machine)
            $State['pending_key'] = $keyName
        }
        $csr = [OrbitDoorClient.Keys]::Csr($keyName, $script:Machine, "Orbit door $($Config.Hostname)")
    } catch {
        $State['last_error'] = "key: $($_.Exception.Message)"
        Write-DoorLogOnce 'key' "could not make the door key: $($_.Exception.Message)" 'ERROR'
        return 'refused'
    }
    $body = (New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json -InputObject ([ordered]@{ device_key = $Config.DeviceKey; csr = $csr }) -Compress))
    $a = [OrbitDoorClient.Door]::Request($Config.PublicIp, $Config.HttpsPort, $script:Sni, 'POST', '/api/door/certificate', "Orbit-Agent $($Config.Identity)", $body, $null, 20000)
    $State['asked_at'] = $NowUtc.ToString('yyyy-MM-ddTHH:mm:ssZ')
    if ($a.Error) {
        $State['last_error'] = $a.Error
        Write-DoorLogOnce 'unreachable' "the office's public address $($Config.PublicIp):$($Config.HttpsPort) can't be reached: $($a.Error)"
        return 'unreachable'
    }
    if ($a.Status -ne 200) {
        $code = [OrbitDoorClient.Relay]::Code($a.Text)
        $State['last_error'] = "HTTP $($a.Status) $code"
        $st = switch ($code) { 'door_revoked' { 'revoked' } 'door_not_allowed' { 'waiting' } 'agent_identity_unknown' { 'waiting' } default { 'refused' } }
        $State['status'] = $st
        Write-DoorLogOnce "cert-$code" "Orbit did not sign a door certificate yet: HTTP $($a.Status) $code" $(if ($st -eq 'revoked') { 'ERROR' } else { 'WARN' })
        return $st
    }
    try {
        $j = $a.Text | ConvertFrom-Json
        $pem = [string]$j.certificate
        $b64 = ($pem -replace '-----[A-Z ]+-----', '' -replace '\s', '')
        $thumb = [OrbitDoorClient.Keys]::Install([Convert]::FromBase64String($b64), $keyName, $script:Machine)
    } catch {
        $State['last_error'] = "install: $($_.Exception.Message)"
        Write-DoorLog "could not install the door certificate: $($_.Exception.Message)" 'ERROR'
        return 'refused'
    }
    # The new one works from now on; the old one (a renewal) goes.
    $oldThumb = [string]$State['thumbprint']; $oldKey = [string]$State['key_name']
    if ($oldThumb -and $oldThumb -ne $thumb) { try { [OrbitDoorClient.Keys]::Remove($oldThumb, $oldKey, $script:Machine) } catch { } }
    $State['thumbprint'] = $thumb
    $State['key_name'] = $keyName
    $State['pending_key'] = $null
    $State['fingerprint'] = [string]$j.fingerprint
    $State['serial'] = [string]$j.serial
    $State['not_after'] = [string]$j.not_after
    $State['renew_from'] = [string]$j.renew_from
    $State['scope'] = [string]$j.scope
    $State['status'] = 'issued'
    $State['last_error'] = $null
    $State['device_key'] = $Config.DeviceKey
    Write-DoorLog "door certificate issued (serial $($j.serial), until $($j.not_after), $($j.scope))"
    return 'issued'
}

function Test-DoorRenewDue {
    param([hashtable]$State, [datetime]$NowUtc = [datetime]::UtcNow)
    $rf = [string]$State['renew_from']
    if (-not $rf) { return $false }
    try { return $NowUtc -ge [datetime]::Parse($rf, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal') } catch { return $false }
}

# ---------------------------------------------------------------- one pass outside
function Invoke-DoorStep {
    # Makes sure there is a certificate (asks when needed, at most every 5 minutes while Orbit says "not yet"), hands
    # it to the relays, points the Orbit names at 127.0.0.1 once there is one, and reacts to what the door answered
    # the relays. Returns the state's status.
    param([hashtable]$Config, [hashtable]$State, [object[]]$Relays, [datetime]$NowUtc = [datetime]::UtcNow)
    $cert = Get-DoorCertificate -State $State
    if ($cert -and [string]$State['device_key'] -and [string]$State['device_key'] -ne $Config.DeviceKey) {
        Remove-DoorCertificate -State $State -Why 'this PC has another Orbit identity now'
        $cert = $null
    }
    # What the door said to the tunnels: a refused certificate is replaced.
    foreach ($r in $Relays) {
        $code = $r.LastDenyCode
        if ($cert -and ($code -in @('door_revoked', 'door_unknown_certificate', 'door_expired', 'door_closed_by_orbit') -or $r.TlsRefusedInRow -ge 3)) {
            $why = if ($r.TlsRefusedInRow -ge 3) { 'the door refused this certificate in the TLS handshake' } else { "the door answered $code" }
            Remove-DoorCertificate -State $State -Why $why
            $cert = $null
        }
        $r.LastDenyCode = $null
        $r.TlsRefusedInRow = 0
    }
    $due = (-not $cert) -or (Test-DoorRenewDue -State $State -NowUtc $NowUtc)
    if ($due) {
        $asked = [datetime]::MinValue
        if ($State['asked_at']) { try { $asked = [datetime]::Parse([string]$State['asked_at'], [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal') } catch { } }
        # A renewal: once an hour. No certificate: every 90 s in the first half hour (Orbit Setup sends the PC's details
        # a minute after the install), then every 5 minutes. Orbit allows 10 requests per PC in 10 minutes.
        $wait = if ($cert) { 3600 } elseif (($NowUtc - $script:StartedUtc).TotalMinutes -lt 30) { 90 } else { $script:EnrollEverySeconds }
        $justDropped = ([string]$State['status'] -eq 'issued') -and (-not $cert)
        if ((($NowUtc - $asked).TotalSeconds -ge $wait) -or $justDropped) {
            [void](Request-DoorCertificate -Config $Config -State $State -NowUtc $NowUtc)
            $cert = Get-DoorCertificate -State $State
        }
    }
    foreach ($r in $Relays) { $r.Certificate = $cert }
    if ($cert) {
        [void](Set-DoorHostsIp -Ip '127.0.0.1' -Why "Orbit door to $($Config.PublicIp)")
    }
    return [string]$State['status']
}

function New-DoorRelays {
    param([hashtable]$Config)
    $list = @()
    foreach ($pair in @(@($Config.HttpsPort, 'web'), @($Config.ZabbixPort, 'zabbix'))) {
        $r = New-Object OrbitDoorClient.Relay -ArgumentList ([int]$pair[0]), ([string]$pair[1])
        $r.DoorHost = $Config.PublicIp
        $r.DoorPort = $Config.HttpsPort
        $r.Sni = $script:Sni
        $r.Start()
        $list += $r
    }
    return $list
}

# ---------------------------------------------------------------- uninstall
function Invoke-DoorUninstall {
    Import-DoorType
    $n = 0
    $st = ConvertTo-DoorHashtable (Read-DoorState)
    foreach ($k in @('key_name', 'pending_key')) {
        if ($st[$k]) { try { [OrbitDoorClient.Keys]::Remove($null, [string]$st[$k], $script:Machine) } catch { } }
    }
    foreach ($t in [OrbitDoorClient.Keys]::AllDoorThumbprints($script:Machine)) {
        try { [OrbitDoorClient.Keys]::Remove($t, $null, $script:Machine); $n++ } catch { }
    }
    Remove-Item -LiteralPath $script:DoorDir -Recurse -Force -ErrorAction SilentlyContinue
    Write-DoorLog "uninstall: $n door certificate(s) and their keys removed"
    return 0
}

# ---------------------------------------------------------------- main
function Invoke-OrbitDoor {
    if (-not (Test-Path -LiteralPath $DataDir)) { return 0 }
    $cfg = Get-DoorConfig
    if (-not $cfg.Ok) { Write-DoorLogOnce 'config' "not started: $($cfg.Error)"; return 0 }
    # The usual case in the office, made cheap (this task starts every 5 minutes): the Orbit names point at a known
    # office address and it answers on Orbit's port. Nothing to compile, no TLS.
    $now = Get-DoorHostsIp
    if ($now -and (@(Get-DoorKnownServers) -contains $now) -and (Test-DoorTcp -HostName $now -Port $cfg.HttpsPort)) { return 0 }
    if (-not $cfg.PublicIp) {
        # Installed in the office, no public address: only the office address is looked after (request 137).
        [void](Invoke-DoorOfficeAddress -Config $cfg -Current $now)
        return 0
    }
    # One copy at a time. A lock file in the admin-only data folder (a named mutex could be squatted by any user).
    try { $lock = [IO.File]::Open((Join-Path $DataDir 'door.lock'), 'OpenOrCreate', 'ReadWrite', 'None') } catch { return 0 }
    $relays = @()
    try {
        Import-DoorType
        [OrbitDoorClient.Door]::PinnedCa = $cfg.Ca
        [OrbitDoorClient.Door]::UserAgent = "OrbitDoor/$script:DoorVersion"
        # The office first, the own network searched too (a laptop on a cabled office network, request 137).
        $office = Find-OfficeServer -Config $cfg -Scan
        if ($office) {
            # In the office: the Orbit names point at the office address, not at the relay or the public address (going
            # out and back in through the office firewall does not work everywhere), nor at an office address that no
            # longer answers.
            if ((Get-DoorHostsIp) -ne $office) { [void](Set-DoorHostsIp -Ip $office -Why 'in the office') }
            return 0
        }
        $self = Get-Item -LiteralPath $PSCommandPath
        $stamp = $self.LastWriteTimeUtc
        Write-DoorLog "Orbit Door $script:DoorVersion started: outside the office, door $($cfg.PublicIp):$($cfg.HttpsPort)"
        $state = ConvertTo-DoorHashtable (Read-DoorState)
        try { $relays = @(New-DoorRelays -Config $cfg) }
        catch { Write-DoorLog "could not open the local ports $($cfg.HttpsPort) / $($cfg.ZabbixPort): $($_.Exception.Message)" 'ERROR'; return 1 }
        $nextOffice = [datetime]::UtcNow.AddSeconds($OfficeCheckSeconds)
        while ($true) {
            $now = [datetime]::UtcNow
            try {
                $status = Invoke-DoorStep -Config $cfg -State $state -Relays $relays -NowUtc $now
                $state['mode'] = 'outside'
                Save-DoorState -State $state
                if ($status -ne 'issued') { Write-DoorLogOnce "status-$status" "door status: $status ($($state['last_error']))" 'WARN' 30 }
            } catch { Write-DoorLogOnce 'step' "step failed: $($_.Exception.Message)" 'ERROR' }
            if ($now -ge $nextOffice) {
                $nextOffice = $now.AddSeconds($OfficeCheckSeconds)
                $office = Find-OfficeServer -Config $cfg
                if ($office) {
                    Write-DoorLog "back in the office ($office answers): the door ends"
                    [void](Set-DoorHostsIp -Ip $office -Why 'in the office')
                    $state['mode'] = 'office'; Save-DoorState -State $state
                    break
                }
                try { if ((Get-Item -LiteralPath $PSCommandPath).LastWriteTimeUtc -ne $stamp) { Write-DoorLog 'updated: this copy ends, the task starts the new one'; break } } catch { }
            }
            Start-Sleep -Seconds $TickSeconds
        }
    } finally {
        foreach ($r in $relays) { try { $r.Stop() } catch { } }
        $lock.Dispose()
    }
    return 0
}

if ($NoRun) { return }
if ($Uninstall) { exit (Invoke-DoorUninstall) }
exit (Invoke-OrbitDoor)
