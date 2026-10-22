# OrbitSigner.Common.ps1
# Shared by Install-OrbitSigner.ps1, Orbit-Signer.ps1 and infra\host\tests\Test-OrbitSigner.ps1 (request 138).
# Dot-source it. Windows PowerShell 5.1, no modules.
#
# What lives where (all DPAPI CurrentUser: only this Windows user on this PC can open them):
#   <SecretsDir>\orbit-signer-key.dpapi    the signer's RSA-3072 private key (the browser encrypts the signing
#                                           passphrase for it with RSA-OAEP SHA-256; only this PC can decrypt it)
#   <SecretsDir>\orbit-signer-token.dpapi  the token the Orbit server gave at pairing (the server keeps only its hash)
#   <SecretsDir>\orbit-signer.json         settings, no secrets (server address, CA path, folders)
# The update signing key itself stays where it always was (orbit-agent-signing.key.dpapi, New-OrbitRelease.ps1).

Set-StrictMode -Version 2.0
Add-Type -AssemblyName System.Security
Add-Type -AssemblyName System.Core

$script:OrbitSignerVersion = '1.0.0'
$script:OrbitSignerKeyFile = 'orbit-signer-key.dpapi'
$script:OrbitSignerTokenFile = 'orbit-signer-token.dpapi'
$script:OrbitSignerConfigFile = 'orbit-signer.json'
$script:OrbitSignerTaskName = 'Orbit Signer'
$script:OrbitSignerEntropy = [Text.Encoding]::UTF8.GetBytes('Orbit Signer 1')

if (-not ('OrbitSignerHttp' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;

public class OrbitSignerResult {
    public int Status;
    public string Body;
    public string Error;
}

public static class OrbitSignerHttp {
    public static X509Certificate2 PinnedCa;
    public static string LastTlsError;

    // Accepts only a certificate for the requested host name whose chain ends in the pinned Orbit root CA
    // (the same check as the agent's updater and Clear-OrbitLabData.ps1).
    public static bool Validate(object sender, X509Certificate cert, X509Chain chain, SslPolicyErrors errors) {
        LastTlsError = null;
        if (cert == null || PinnedCa == null) { LastTlsError = "no server certificate or no pinned CA"; return false; }
        if ((errors & SslPolicyErrors.RemoteCertificateNotAvailable) != 0) { LastTlsError = "no server certificate"; return false; }
        if ((errors & SslPolicyErrors.RemoteCertificateNameMismatch) != 0) { LastTlsError = "certificate is for another host name"; return false; }
        using (X509Chain own = new X509Chain()) {
            own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
            own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
            own.ChainPolicy.ExtraStore.Add(PinnedCa);
            if (chain != null) { foreach (X509ChainElement e in chain.ChainElements) own.ChainPolicy.ExtraStore.Add(e.Certificate); }
            own.Build(new X509Certificate2(cert));
            foreach (X509ChainStatus st in own.ChainStatus) {
                if (st.Status != X509ChainStatusFlags.NoError && st.Status != X509ChainStatusFlags.UntrustedRoot) {
                    LastTlsError = "certificate chain: " + st.Status; return false;
                }
            }
            int n = own.ChainElements.Count;
            if (n < 2) { LastTlsError = "certificate is not issued by a CA"; return false; }
            if (!string.Equals(own.ChainElements[n - 1].Certificate.Thumbprint, PinnedCa.Thumbprint, StringComparison.OrdinalIgnoreCase)) {
                LastTlsError = "certificate is not issued by the pinned Orbit root CA"; return false;
            }
            return true;
        }
    }

    static HttpWebRequest Make(string method, string url, string auth, int timeoutMs) {
        HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
        req.Method = method;
        req.Proxy = null;
        req.AllowAutoRedirect = false;
        req.KeepAlive = false;
        req.Timeout = timeoutMs;
        req.ReadWriteTimeout = timeoutMs;
        req.UserAgent = "OrbitSigner";
        req.Accept = "application/json";
        if (url.StartsWith("https://", StringComparison.OrdinalIgnoreCase)) req.ServerCertificateValidationCallback = Validate;
        if (auth != null) req.Headers["Authorization"] = auth;
        return req;
    }

    static OrbitSignerResult Read(HttpWebRequest req) {
        OrbitSignerResult r = new OrbitSignerResult();
        HttpWebResponse resp;
        try { resp = (HttpWebResponse)req.GetResponse(); }
        catch (WebException we) {
            resp = we.Response as HttpWebResponse;
            if (resp == null) { r.Error = we.Status + ": " + we.Message + (LastTlsError != null ? " (" + LastTlsError + ")" : ""); return r; }
        }
        using (resp) {
            r.Status = (int)resp.StatusCode;
            using (StreamReader sr = new StreamReader(resp.GetResponseStream())) {
                char[] buf = new char[1024 * 1024];
                int n = sr.ReadBlock(buf, 0, buf.Length);
                r.Body = new string(buf, 0, n);
            }
        }
        return r;
    }

    public static OrbitSignerResult Send(string method, string url, string auth, string json, int timeoutMs) {
        try {
            HttpWebRequest req = Make(method, url, auth, timeoutMs);
            if (json != null) {
                byte[] body = new System.Text.UTF8Encoding(false).GetBytes(json);
                req.ContentType = "application/json";
                req.ContentLength = body.Length;
                using (Stream s = req.GetRequestStream()) { s.Write(body, 0, body.Length); }
            }
            return Read(req);
        } catch (Exception e) {
            OrbitSignerResult r = new OrbitSignerResult(); r.Error = e.GetType().Name + ": " + e.Message; return r;
        }
    }

    // Streams a file as application/octet-stream (the release bundle, about 40 MB).
    public static OrbitSignerResult SendFile(string url, string auth, string path, int timeoutMs) {
        try {
            HttpWebRequest req = Make("POST", url, auth, timeoutMs);
            req.ContentType = "application/octet-stream";
            req.AllowWriteStreamBuffering = false;
            using (FileStream f = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read)) {
                req.ContentLength = f.Length;
                using (Stream s = req.GetRequestStream()) { f.CopyTo(s, 1024 * 1024); }
            }
            return Read(req);
        } catch (Exception e) {
            OrbitSignerResult r = new OrbitSignerResult(); r.Error = e.GetType().Name + ": " + e.Message; return r;
        }
    }
}
'@
}

function Get-OrbitSignerProp {
    # Strict-mode safe property read from ConvertFrom-Json output.
    param($Object, [string]$Name, $Default = $null)
    if ($null -eq $Object) { return $Default }
    $p = $Object.PSObject.Properties[$Name]
    if ($p -and $null -ne $p.Value) { return $p.Value }
    return $Default
}

function Test-OrbitSignerLoopback([string]$Url) {
    return $Url -match '^http://(127\.0\.0\.1|localhost)(:\d+)?(/|$)'
}

function Initialize-OrbitSignerTrust {
    # https: pins the Orbit root CA. Plain http is only accepted for 127.0.0.1 (the tests' fake server).
    param([string]$Server, [string]$CaPath)
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    if ($Server -match '^https://') {
        if (-not $CaPath -or -not (Test-Path -LiteralPath $CaPath)) { throw "Orbit root CA not found: $CaPath (use -CaPath)." }
        [OrbitSignerHttp]::PinnedCa = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($CaPath)
        return
    }
    if (-not (Test-OrbitSignerLoopback $Server)) { throw "The Orbit address must start with https:// ($Server)." }
}

function Invoke-OrbitSignerApi {
    # One JSON call. Never throws for an HTTP error: returns Status (0 = no answer), Json (parsed or $null), Raw, Error.
    param([string]$Server, [string]$Path, $Body = $null, [string]$Token, [int]$TimeoutMs = 30000)
    $json = if ($null -ne $Body) { ConvertTo-Json -InputObject $Body -Depth 6 -Compress } else { '{}' }
    $auth = if ($Token) { "Orbit-Signer $Token" } else { $null }
    $r = [OrbitSignerHttp]::Send('POST', $Server.TrimEnd('/') + $Path, $auth, $json, $TimeoutMs)
    $parsed = $null
    if ($r.Body) { try { $parsed = $r.Body | ConvertFrom-Json } catch { $parsed = $null } }
    return [pscustomobject]@{ Status = $r.Status; Json = $parsed; Raw = $r.Body; Error = $r.Error }
}

function Get-OrbitSignerApiError($Response) {
    # A plain reason from an API answer: the server's "detail", else the transport error.
    if ($Response.Status -eq 0) { return "No answer from the Orbit server: $($Response.Error)" }
    $detail = Get-OrbitSignerProp $Response.Json 'detail'
    if ($detail -is [string] -and $detail) { return "$detail (HTTP $($Response.Status))" }
    return "The Orbit server answered HTTP $($Response.Status)."
}

# ---------------------------------------------------------------- DPAPI files

function Save-OrbitSignerSecret {
    param([string]$Path, [byte[]]$Data)
    $blob = [Security.Cryptography.ProtectedData]::Protect($Data, $script:OrbitSignerEntropy, 'CurrentUser')
    [IO.File]::WriteAllText($Path, [Convert]::ToBase64String($blob))
}

function Read-OrbitSignerSecret {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $blob = [Convert]::FromBase64String(([IO.File]::ReadAllText($Path)).Trim())
    return [Security.Cryptography.ProtectedData]::Unprotect($blob, $script:OrbitSignerEntropy, 'CurrentUser')
}

function New-OrbitSignerKey {
    # A new RSA-3072 key pair. Returns @{ Xml (private, for the DPAPI file); N; E (base64, for the server) }.
    $rsa = New-Object Security.Cryptography.RSACryptoServiceProvider(3072)
    try {
        $rsa.PersistKeyInCsp = $false
        $p = $rsa.ExportParameters($false)
        return @{ Xml = $rsa.ToXmlString($true); N = [Convert]::ToBase64String($p.Modulus); E = [Convert]::ToBase64String($p.Exponent) }
    } finally { $rsa.Dispose() }
}

function Get-OrbitSignerKeyId([string]$NBase64) {
    # Like the server: the first 16 hex characters of the SHA-256 of the modulus bytes (leading zeros dropped).
    $n = [Convert]::FromBase64String($NBase64)
    $i = 0
    while ($i -lt $n.Length - 1 -and $n[$i] -eq 0) { $i++ }
    $bytes = New-Object byte[] ($n.Length - $i)
    [Array]::Copy($n, $i, $bytes, 0, $bytes.Length)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return (($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString('x2') }) -join '').Substring(0, 16) } finally { $sha.Dispose() }
}

function Get-OrbitSignerPublicKey {
    # The public half of the key in <SecretsDir> (for the tests and the interop check): @{ N; E }.
    param([string]$SecretsDir)
    $xml = Read-OrbitSignerSecret (Join-Path $SecretsDir $script:OrbitSignerKeyFile)
    if ($null -eq $xml) { throw 'The signer has no key (pair it first: Install-OrbitSigner.ps1 -PairCode ...).' }
    $rsa = New-Object Security.Cryptography.RSACryptoServiceProvider
    try {
        $rsa.PersistKeyInCsp = $false
        $rsa.FromXmlString([Text.Encoding]::UTF8.GetString($xml))
        $p = $rsa.ExportParameters($false)
        return @{ N = [Convert]::ToBase64String($p.Modulus); E = [Convert]::ToBase64String($p.Exponent) }
    } finally { $rsa.Dispose(); [Array]::Clear($xml, 0, $xml.Length) }
}

function Unprotect-OrbitSignerPassphrase {
    # The browser's RSA-OAEP SHA-256 ciphertext (base64) -> a SecureString ($null for an empty passphrase).
    # The clear bytes and characters are wiped at once; nothing is written anywhere.
    param([string]$SecretsDir, [string]$CipherBase64)
    $xml = Read-OrbitSignerSecret (Join-Path $SecretsDir $script:OrbitSignerKeyFile)
    if ($null -eq $xml) { throw 'The signer has no key (pair it again).' }
    $csp = New-Object Security.Cryptography.RSACryptoServiceProvider
    $cng = New-Object Security.Cryptography.RSACng
    $plain = $null; $chars = $null
    try {
        $csp.PersistKeyInCsp = $false
        $csp.FromXmlString([Text.Encoding]::UTF8.GetString($xml))
        $cng.ImportParameters($csp.ExportParameters($true))
        $plain = $cng.Decrypt([Convert]::FromBase64String($CipherBase64), [Security.Cryptography.RSAEncryptionPadding]::OaepSHA256)
        if ($plain.Length -eq 0) { return $null }
        $chars = [Text.Encoding]::UTF8.GetChars($plain)
        $secure = New-Object Security.SecureString
        foreach ($ch in $chars) { $secure.AppendChar($ch) }
        $secure.MakeReadOnly()
        return $secure
    } finally {
        if ($plain) { [Array]::Clear($plain, 0, $plain.Length) }
        if ($chars) { [Array]::Clear($chars, 0, $chars.Length) }
        [Array]::Clear($xml, 0, $xml.Length)
        $csp.Dispose(); $cng.Dispose()
    }
}

function Read-OrbitSignerConfig {
    param([string]$SecretsDir)
    $f = Join-Path $SecretsDir $script:OrbitSignerConfigFile
    if (-not (Test-Path -LiteralPath $f)) { return $null }
    return ([IO.File]::ReadAllText($f) | ConvertFrom-Json)
}

function Read-OrbitSignerToken {
    param([string]$SecretsDir)
    $raw = Read-OrbitSignerSecret (Join-Path $SecretsDir $script:OrbitSignerTokenFile)
    if ($null -eq $raw) { return $null }
    try { return [Text.Encoding]::UTF8.GetString($raw) } finally { [Array]::Clear($raw, 0, $raw.Length) }
}
