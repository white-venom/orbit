#Requires -Version 5.1
<#
.SYNOPSIS
    Proof for the firewall team: scans the office's public address from OUTSIDE the office and shows what the outside
    door answers (docs/setup/outside-door-safety.md). Read-only; sends a handful of requests; no admin needed.

.DESCRIPTION
    Run it on a PC on another network (home broadband, a branch line, a phone hotspot, a lab VM): never inside the
    office (there the office firewall may answer differently). It checks:
      1. Ports: the door port (default 8443) is open; the others in -OtherPorts are closed (or filtered).
      2. Without a certificate (as anyone on the internet):
         - /api/health answers {"status":"ok"} (it is Orbit), and nothing else of use:
         - the dashboard page, its sign-in, its API, the PC programs' API and the tunnel are refused (403);
         - MeshCentral's and Zabbix's web pages are not there (other names get nothing).
      3. With a self-made certificate (not signed by Orbit): the TLS handshake fails, or nothing is passed on.
    Every line prints PASS or FAIL; the summary at the end is what to show the firewall team.
    With -OrbitRootCa (the orbit-root-ca.crt from the Orbit installer) it also checks that the certificate the door
    shows is Orbit's.

.PARAMETER PublicAddress
    The office's public IP (or name) the firewall forwards, e.g. 115.241.72.138.
.PARAMETER Port
    The forwarded public port (8443).
.PARAMETER OtherPorts
    Ports that must NOT answer on that address, as a list or one text with commas ("22,80,3389"; default: 22 80 443
    3389 8080 8444 10051 5432 4430 2222).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Test-OrbitDoorFromOutside.ps1 -PublicAddress 115.241.72.138
#>
[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Mandatory = $true)][string]$PublicAddress,
    [ValidateRange(1, 65535)][int]$Port = 8443,
    [string[]]$OtherPorts = @('22', '80', '443', '3389', '8080', '8444', '10051', '5432', '4430', '2222'),
    [string]$OrbitRootCa,
    [ValidateRange(500, 60000)][int]$TimeoutMs = 6000
)

$ErrorActionPreference = 'Stop'
# "22,80" (one text, as powershell -File passes it) or a list: the port numbers.
$OtherPortNumbers = @($OtherPorts | ForEach-Object { "$_" -split '[,;\s]+' } | Where-Object { $_ -match '^\d{1,5}$' } | ForEach-Object { [int]$_ } | Where-Object { $_ -ge 1 -and $_ -le 65535 })
$script:Results = New-Object System.Collections.Generic.List[object]
function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Name = $Name; Ok = $Ok; Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

$src = @'
using System;
using System.IO;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;

namespace OrbitDoorScan {
    public sealed class Answer {
        public string Kind;      // http | refused (TLS handshake failed / closed) | closed (no TCP)
        public int Status;
        public string Body = "";
        public string Error;
        public string ServerSubject, ServerIssuer;
        public bool ChainsToPin;   // the door's certificate chains to Scan.Pin (Orbit's root CA), when one is given
    }

    public static class Scan {
        public static X509Certificate2 Pin;

        static bool ChainsTo(X509Certificate2 leaf, X509Chain sent, X509Certificate2 pin) {
            if (leaf == null || pin == null) return false;
            using (var own = new X509Chain()) {
                own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
                own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
                own.ChainPolicy.ExtraStore.Add(pin);
                if (sent != null) foreach (X509ChainElement e in sent.ChainElements) own.ChainPolicy.ExtraStore.Add(e.Certificate);
                own.Build(leaf);
                int n = own.ChainElements.Count;
                return n >= 2 && string.Equals(own.ChainElements[n - 1].Certificate.Thumbprint, pin.Thumbprint, StringComparison.OrdinalIgnoreCase);
            }
        }
        public static bool TcpOpen(string host, int port, int timeoutMs) {
            using (var c = new TcpClient()) {
                try {
                    var ar = c.BeginConnect(host, port, null, null);
                    if (!ar.AsyncWaitHandle.WaitOne(timeoutMs)) return false;
                    c.EndConnect(ar);
                    return true;
                } catch (Exception) { return false; }
            }
        }

        // A throw-away client certificate that Orbit never signed (re-imported so Windows can use its key in TLS).
        public static X509Certificate2 SelfMade() {
            using (RSA rsa = RSA.Create()) {
                rsa.KeySize = 2048;
                var req = new CertificateRequest("CN=not signed by Orbit", rsa, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
                req.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension(new OidCollection { new Oid("1.3.6.1.5.5.7.3.2") }, false));
                using (var c = req.CreateSelfSigned(DateTimeOffset.UtcNow.AddDays(-1), DateTimeOffset.UtcNow.AddDays(1)))
                    return new X509Certificate2(c.Export(X509ContentType.Pfx, "x"), "x", X509KeyStorageFlags.Exportable);
            }
        }

        public static Answer Get(string host, int port, string sni, string path, X509Certificate2 clientCert, int timeoutMs) {
            var a = new Answer();
            TcpClient tcp = new TcpClient();
            try {
                var ar = tcp.BeginConnect(host, port, null, null);
                if (!ar.AsyncWaitHandle.WaitOne(timeoutMs)) { a.Kind = "closed"; a.Error = "no TCP answer"; return a; }
                tcp.EndConnect(ar);
                tcp.ReceiveTimeout = timeoutMs; tcp.SendTimeout = timeoutMs;
                X509Certificate2 seen = null;
                bool pinned = false;
                var ssl = new SslStream(tcp.GetStream(), false,
                    delegate(object s, X509Certificate cert, X509Chain chain, SslPolicyErrors e) {
                        if (cert != null) { seen = new X509Certificate2(cert); pinned = ChainsTo(seen, chain, Pin); }
                        return true;   // the scan only looks; the door decides
                    },
                    clientCert == null ? null : (LocalCertificateSelectionCallback)delegate(object s, string t, X509CertificateCollection l, X509Certificate r, string[] i) { return clientCert; });
                try {
                    ssl.AuthenticateAsClient(sni ?? "", clientCert == null ? null : new X509CertificateCollection(new X509Certificate[] { clientCert }), SslProtocols.Tls12, false);
                } catch (Exception e) {
                    a.Kind = "refused"; a.Error = "TLS handshake failed: " + (e.InnerException != null ? e.InnerException.Message : e.Message);
                    return a;
                }
                if (seen != null) { a.ServerSubject = seen.Subject; a.ServerIssuer = seen.Issuer; a.ChainsToPin = pinned; }
                string host_ = sni ?? host;
                byte[] req = Encoding.ASCII.GetBytes("GET " + path + " HTTP/1.1\r\nHost: " + host_ + ":" + port + "\r\nUser-Agent: OrbitDoorScan\r\nConnection: close\r\n\r\n");
                try {
                    ssl.Write(req, 0, req.Length); ssl.Flush();
                    var ms = new MemoryStream();
                    byte[] buf = new byte[8192]; int n;
                    while ((n = ssl.Read(buf, 0, buf.Length)) > 0) { ms.Write(buf, 0, n); if (ms.Length > 262144) break; }
                    string all = Encoding.UTF8.GetString(ms.ToArray());
                    if (all.Length == 0) { a.Kind = "refused"; a.Error = "closed without an answer"; return a; }
                    int sep = all.IndexOf("\r\n\r\n", StringComparison.Ordinal);
                    string head = sep < 0 ? all : all.Substring(0, sep);
                    a.Body = sep < 0 ? "" : all.Substring(sep + 4).Trim();
                    string[] st = head.Split(' ');
                    a.Kind = "http";
                    a.Status = st.Length > 1 ? int.Parse(st[1]) : 0;
                } catch (Exception e) {
                    a.Kind = "refused"; a.Error = "closed: " + e.Message;
                }
                return a;
            } catch (Exception e) {
                a.Kind = "closed"; a.Error = e.Message; return a;
            } finally { tcp.Close(); }
        }
    }
}
'@
if (-not ('OrbitDoorScan.Scan' -as [type])) { Add-Type -TypeDefinition $src -Language CSharp -ReferencedAssemblies System.Core }
$S = [OrbitDoorScan.Scan]
if ($OrbitRootCa) { [OrbitDoorScan.Scan]::Pin = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $OrbitRootCa }
# Run on this host itself (a test), the guard's own question legitimately passes from 127.0.0.1: not checked then.
$fromHere = $PublicAddress -match '^127\.' -or $PublicAddress -eq 'localhost'

Write-Host "Outside door scan of ${PublicAddress}:$Port, $(Get-Date -Format 'yyyy-MM-dd HH:mm') from $env:COMPUTERNAME" -ForegroundColor Cyan

# ---- 1. ports
Add-Result "port $Port (the door) is open" ($S::TcpOpen($PublicAddress, $Port, $TimeoutMs))
foreach ($p in $OtherPortNumbers) {
    if ($p -eq $Port) { continue }
    Add-Result "port $p is closed" (-not $S::TcpOpen($PublicAddress, $p, [Math]::Min($TimeoutMs, 3000)))
}

# ---- 2. without a certificate
$h = $S::Get($PublicAddress, $Port, 'orbit', '/api/health', $null, $TimeoutMs)
Add-Result 'no certificate: /api/health answers as Orbit' ($h.Kind -eq 'http' -and $h.Status -eq 200 -and $h.Body -match '"status"') "$($h.Kind) $($h.Status) $($h.Body)$($h.Error)"
if ($h.ServerSubject) { Write-Host "      the door's certificate: $($h.ServerSubject), issued by $($h.ServerIssuer)" -ForegroundColor Gray }
if ($OrbitRootCa) {
    Add-Result 'the door shows Orbit''s certificate (chained to orbit-root-ca.crt)' ($h.ChainsToPin) $h.ServerIssuer
}
$refused = @(
    @('/', 'the dashboard page'), @('/index.html', 'the dashboard page'), @('/api/auth/login', 'the dashboard sign-in'),
    @('/api/auth/me', 'the dashboard API'), @('/api/devices', 'the device list'), @('/api/door/status', 'the door panel'),
    @('/api/agent/update-check?device_key=x&version=0.0.1', 'the PC programs'' API'), @('/api/door/tunnel?to=web', 'the tunnel'),
    @('/api/door/guard', 'the guard''s list'), @('/api/setup/Orbit-Setup.exe', 'the Setup download')
)
foreach ($r in $refused) {
    if ($fromHere -and $r[0] -eq '/api/door/guard') { continue }
    $a = $S::Get($PublicAddress, $Port, 'orbit', $r[0], $null, $TimeoutMs)
    $ok = ($a.Kind -ne 'http') -or ($a.Status -in @(403, 404, 405, 421) -and $a.Body -notmatch '<html|"items"|"username"')
    Add-Result "no certificate: $($r[1]) ($($r[0])) is refused" $ok "$($a.Kind) $($a.Status) $($a.Error)"
}
foreach ($n in @('mesh.orbit', 'zabbix.orbit', 'n8n.orbit', $null)) {
    $a = $S::Get($PublicAddress, $Port, $n, '/', $null, $TimeoutMs)
    $label = if ($n) { "the name $n" } else { 'no name (a browser on https://<IP>)' }
    $ok = ($a.Kind -ne 'http') -or ($a.Body -eq '' -or $a.Status -in @(403, 404, 421))
    $ok = $ok -and ($a.Body -notmatch '(?i)meshcentral|zabbix|n8n|<html')
    Add-Result "no certificate: $label gets nothing" $ok "$($a.Kind) $($a.Status) $($a.Error)"
}

# ---- 3. a self-made certificate
$mine = $S::SelfMade()
foreach ($p in @('/api/door/tunnel?to=web', '/api/door/tunnel?to=zabbix')) {
    $a = $S::Get($PublicAddress, $Port, 'orbit', $p, $mine, $TimeoutMs)
    Add-Result "a self-made certificate: $p gets nothing" (($a.Kind -ne 'http') -or ($a.Status -ne 101 -and $a.Status -ne 200)) "$($a.Kind) $($a.Status) $($a.Error)"
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if (-not $fail) {
    Write-Host "Summary for the firewall team: only port $Port answers on $PublicAddress. Without an Orbit PC certificate it answers only a health check and Orbit Setup's enrollment (an install code is needed); the dashboard, MeshCentral and Zabbix are not reachable; a certificate Orbit did not sign is refused." -ForegroundColor Green
}
if ($fail) { exit 1 }
exit 0
