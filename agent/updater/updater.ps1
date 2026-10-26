#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit agent updater: installs signed agent updates from the Orbit server.

.DESCRIPTION
    Runs as SYSTEM from the scheduled task "\Orbit\Orbit Agent Update" (every 15 minutes and after start-up).
    Windows PowerShell 5.1, no extra modules.

      1. Asks <dashboard>/api/agent/update-check (dashboard URL and device_key from installed.json) whether
         this PC should move to another version. It sends its random update identity (update-id.txt).
         TLS: the server certificate must chain to the Orbit root CA pinned at install time
         (C:\Program Files\Orbit\orbit-root-ca.crt, thumbprint in installed.json). Other CAs in the Windows
         store are not accepted for this channel. No proxy, no redirects.
      2. Downloads manifest.json + manifest.sig and verifies the RSA-3072 / SHA-256 signature with
         C:\Program Files\Orbit\update-pubkey.txt. Then the package SHA-256, then every file hash.
         Files that are not in the signed manifest, unsafe paths and missing files are refused.
      3. A lower version than the installed one is only accepted with a signed rollback authorization
         (rollback.json + rollback.sig) for exactly that package that has not expired.
      4. Stages the files in C:\ProgramData\Orbit\update\<version> (SYSTEM and Administrators only) and runs
         the package's own installer\Install-Orbit.ps1 -Upgrade (keeps role, server and settings).
      5. Reports started / updated / failed / rejected to <dashboard>/api/agent/report.
      6. After an update: runs the installed updater\SessionRelaunch.ps1, which restarts session helpers and tray
         icons still running the old code in signed-in (also disconnected) sessions. The new Install-Orbit.ps1
         already does this; here it is a safety net.
      7. "Repair remote control" (T7): when the check-in answer carries mesh_repair, reinstalls the
         MeshCentral agent from the SIGNED installer release the server names (see Invoke-OrbitMeshRepair).
      8. T12: the service watchdog (ServiceGuard.ps1, a backup of Orbit Live's every-minute check): stopped Orbit
         services start again, the MeshCentral agent keeps its "Orbit Remote" name, and queued watchdog events go to
         <dashboard>/api/agent/watchdog.
      9. Agent 0.7.3 (request 142): the verified package, manifest and signature of the last 2 versions stay in
         C:\ProgramData\Orbit\cache\<version> (the installed version's is fetched once when it is missing), for Orbit
         Doctor. The installer runs as its own one-time SYSTEM task "\Orbit\Orbit Install" (60 minutes at most), so it is
         never ended with this run; an install that is cut off is finished or rolled back by Orbit Doctor from the
         cache. Every run puts Orbit Doctor's task back when it is gone.
    Copied PCs (lab bug L10, agent 0.3.0): before every check the PC's own device key is compared with the one in
    installed.json. When that key is none of this PC's identity values, the PC was made from a disk image of another
    PC: CopyGuard.ps1 gives it its own identity (new update-id.txt, HostMetadata key, MeshCentral node id,
    installed.json copied_from) and logs "This PC is a copy of <key>: new Orbit identity made". The same repair runs
    when the server answers 409 identity_in_use (the update identity belongs to another device), then the check is
    repeated once with the new identity.
    Nothing that failed a check is ever run. On failure the old version stays and the same version is
    retried with a growing wait (15 min, 30 min, ... up to 24 h). Log: C:\ProgramData\Orbit\update.log.

.PARAMETER VerifyOnly
    Check in, download and verify, but do not install. Safe to run by hand as an administrator.
.PARAMETER IdentityCheck
    Only the copy check and one check-in (no wait, no download, no install, no Zabbix watchdog). Install-Orbit.ps1 runs
    it at the end of a normal install, so Orbit knows this PC's identity before Orbit Setup sends its details.
.PARAMETER NoJitter
    Skip the random 0-5 minute wait before the check (the scheduled task uses the wait so 150 PCs
    don't ask at the same second).
.PARAMETER ProgramDir
    Default C:\Program Files\Orbit. Only for tests.
.PARAMETER DataDir
    Default C:\ProgramData\Orbit. Only for tests.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File "C:\Program Files\Orbit\updater\updater.ps1" -VerifyOnly -NoJitter
#>
[CmdletBinding()]
param(
    [switch]$VerifyOnly,
    [switch]$NoJitter,
    [switch]$IdentityCheck,
    [string]$ProgramDir,
    [string]$DataDir,
    [ValidateRange(5, 28)][int]$MaxMinutes = 25
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

if (-not $ProgramDir) { $ProgramDir = Join-Path $env:ProgramFiles 'Orbit' }
if (-not $DataDir) { $DataDir = Join-Path $env:ProgramData 'Orbit' }
else { $env:ORBIT_DATA_DIR = $DataDir }   # OrbitCommon's compile cache follows the data folder

$script:LogFile   = Join-Path $DataDir 'update.log'
$script:StateFile = Join-Path $DataDir 'update-state.json'
$script:StageRoot = Join-Path $DataDir 'update'
$script:Deadline  = (Get-Date).AddMinutes($MaxMinutes)
$script:SigAlg    = 'RSA-PKCS1-SHA256'
$script:MaxManifestBytes = 1MB
$script:MaxSigBytes      = 16KB
$script:MaxPackageBytes  = 100MB
$script:MaxUnpackedBytes = 300MB
$script:RequiredFiles    = @('installer/Install-Orbit.ps1', 'updater/updater.ps1', 'VERSION')
$script:PathRe    = '^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$'
$script:VersionRe = '^\d{1,4}\.\d{1,4}\.\d{1,6}$'

. (Join-Path (Split-Path -Parent $PSScriptRoot) 'collectors\OrbitCommon.ps1')
# "Repair remote control" (T7) reads the MeshCentral agent's service and .msh with the inventory's functions.
$script:MeshStatusFile = Join-Path (Split-Path -Parent $PSScriptRoot) 'collectors\MeshAgentStatus.ps1'
if (Test-Path -LiteralPath $script:MeshStatusFile) { . $script:MeshStatusFile }
# Copied PCs (L10). A package without it (older than 0.3.0) still updates; the copy check is then skipped.
$script:CopyGuardFile = Join-Path $PSScriptRoot 'CopyGuard.ps1'
if (Test-Path -LiteralPath $script:CopyGuardFile) { . $script:CopyGuardFile }
# ---- T12: Orbit service names and the service watchdog (ServiceGuard.ps1). A package without it still updates. ----
$script:ServiceGuardFile = Join-Path $PSScriptRoot 'ServiceGuard.ps1'
if (Test-Path -LiteralPath $script:ServiceGuardFile) { . $script:ServiceGuardFile }
# ---- end T12 ----
# Agent 0.7.3: Orbit's tasks through the Task Scheduler's COM object (the one-time install task, Orbit Doctor's task).
$script:TasksFile = Join-Path $PSScriptRoot 'OrbitTasks.ps1'
if (Test-Path -LiteralPath $script:TasksFile) { . $script:TasksFile }
# Tests run the updater with their own -ProgramDir / -DataDir and fake device keys: then the copy repair never runs, so
# it can't touch this PC's real Zabbix config, MeshCentral agent or services (Test-CopiedPc.ps1 replaces those functions
# and sets $script:CopyHealInTests).
$script:UpdaterTestFolders = $PSBoundParameters.ContainsKey('ProgramDir') -or $PSBoundParameters.ContainsKey('DataDir')
$script:CopyHealInTests = $false

# ---------------------------------------------------------------- C# helpers (TLS pinning, HTTP, RSA)
$script:HelperSource = @'
using System;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;

namespace OrbitAgent {
    public class UpdateHttpResult {
        public int Status;
        public byte[] Body;
        public string RetryAfter;
        public string Error;
    }

    public static class UpdateHttp {
        public static X509Certificate2 PinnedCa;
        public static string LastTlsError;

        // Accepts only a certificate for the requested host name that chains to the pinned Orbit root CA.
        public static bool Validate(object sender, X509Certificate certificate, X509Chain chain, SslPolicyErrors errors) {
            LastTlsError = null;
            if (certificate == null || PinnedCa == null) { LastTlsError = "no server certificate or no pinned CA"; return false; }
            if ((errors & SslPolicyErrors.RemoteCertificateNotAvailable) != 0) { LastTlsError = "no server certificate"; return false; }
            if ((errors & SslPolicyErrors.RemoteCertificateNameMismatch) != 0) { LastTlsError = "certificate is for another host name"; return false; }
            using (X509Chain own = new X509Chain()) {
                own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
                own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
                own.ChainPolicy.ExtraStore.Add(PinnedCa);
                if (chain != null) {
                    foreach (X509ChainElement e in chain.ChainElements) { own.ChainPolicy.ExtraStore.Add(e.Certificate); }
                }
                own.Build(new X509Certificate2(certificate));
                foreach (X509ChainStatus s in own.ChainStatus) {
                    if (s.Status != X509ChainStatusFlags.NoError && s.Status != X509ChainStatusFlags.UntrustedRoot) {
                        LastTlsError = "certificate chain: " + s.Status; return false;
                    }
                }
                int n = own.ChainElements.Count;
                if (n < 2) { LastTlsError = "certificate is not issued by a CA"; return false; }
                X509Certificate2 root = own.ChainElements[n - 1].Certificate;
                if (!string.Equals(root.Thumbprint, PinnedCa.Thumbprint, StringComparison.OrdinalIgnoreCase)) {
                    LastTlsError = "certificate is not issued by the pinned Orbit root CA"; return false;
                }
                return true;
            }
        }

        public static UpdateHttpResult Send(string method, string url, string auth, byte[] body, long maxBytes, int timeoutMs) {
            UpdateHttpResult r = new UpdateHttpResult();
            try {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
                req.Method = method;
                req.Proxy = null;
                req.AllowAutoRedirect = false;
                req.KeepAlive = false;
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.UserAgent = "OrbitAgentUpdater";
                req.ServerCertificateValidationCallback = Validate;
                if (auth != null) { req.Headers["Authorization"] = auth; }
                if (body != null) {
                    req.ContentType = "application/json";
                    req.ContentLength = body.Length;
                    using (Stream s = req.GetRequestStream()) { s.Write(body, 0, body.Length); }
                }
                HttpWebResponse resp;
                try { resp = (HttpWebResponse)req.GetResponse(); }
                catch (WebException we) {
                    resp = we.Response as HttpWebResponse;
                    if (resp == null) {
                        r.Error = we.Status + ": " + we.Message + (LastTlsError != null ? " (" + LastTlsError + ")" : "");
                        return r;
                    }
                }
                using (resp) {
                    r.Status = (int)resp.StatusCode;
                    r.RetryAfter = resp.Headers["Retry-After"];
                    using (Stream s = resp.GetResponseStream())
                    using (MemoryStream ms = new MemoryStream()) {
                        byte[] buf = new byte[65536]; int read; long total = 0;
                        while ((read = s.Read(buf, 0, buf.Length)) > 0) {
                            total += read;
                            if (total > maxBytes) { r.Error = "response is larger than " + maxBytes + " bytes"; r.Status = 0; r.Body = null; return r; }
                            ms.Write(buf, 0, read);
                        }
                        r.Body = ms.ToArray();
                    }
                }
            } catch (Exception e) {
                r.Error = e.GetType().Name + ": " + e.Message;
            }
            return r;
        }

        public static bool VerifyRsaSha256(byte[] data, byte[] signature, byte[] modulus, byte[] exponent) {
            try {
                using (RSACryptoServiceProvider rsa = new RSACryptoServiceProvider()) {
                    rsa.PersistKeyInCsp = false;
                    RSAParameters p = new RSAParameters();
                    p.Modulus = modulus;
                    p.Exponent = exponent;
                    rsa.ImportParameters(p);
                    if (rsa.KeySize < 3072) { return false; }
                    return rsa.VerifyData(data, "SHA256", signature);
                }
            } catch { return false; }
        }
    }
}
'@

# ---------------------------------------------------------------- small helpers
function Write-UpdLog {
    param([string]$Message, [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    Write-Host $line
    try {
        if (-not (Test-Path -LiteralPath $DataDir)) { return }
        if ((Test-Path -LiteralPath $script:LogFile) -and (Get-Item -LiteralPath $script:LogFile).Length -gt 1MB) {
            Move-Item -LiteralPath $script:LogFile -Destination ($script:LogFile + '.1') -Force
        }
        Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8
    } catch { }
}

function Get-Prop {
    # Strict-mode safe property read from ConvertFrom-Json output.
    param($Object, [string]$Name)
    if ($null -eq $Object) { return $null }
    $p = $Object.PSObject.Properties[$Name]
    if ($p) { return $p.Value }
    return $null
}

function Test-OrbitVersionText { param([string]$Text) return ([string]$Text -match $script:VersionRe) }

function Compare-OrbitVersion {
    # -1 / 0 / 1 like a <=> b.
    param([string]$A, [string]$B)
    return ([version]$A).CompareTo([version]$B)
}

function Get-Sha256Hex {
    param([byte[]]$Bytes)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return (-join ($sha.ComputeHash($Bytes) | ForEach-Object { $_.ToString('x2') })) } finally { $sha.Dispose() }
}

function Get-FileSha256Hex {
    param([string]$Path)
    $sha = [Security.Cryptography.SHA256]::Create()
    $fs = [IO.File]::OpenRead($Path)
    try { return (-join ($sha.ComputeHash($fs) | ForEach-Object { $_.ToString('x2') })) } finally { $fs.Dispose(); $sha.Dispose() }
}

function ConvertFrom-OrbitJsonBytes {
    param([byte[]]$Bytes)
    $text = (New-Object Text.UTF8Encoding($false)).GetString($Bytes).TrimStart([char]0xFEFF)
    return ($text | ConvertFrom-Json)
}

function ConvertTo-OrbitUtc {
    param($Value)
    if ($null -eq $Value) { return $null }
    if ($Value -is [datetime]) { return $Value.ToUniversalTime() }
    $styles = [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal
    $d = [datetime]::MinValue
    if ([datetime]::TryParse([string]$Value, [Globalization.CultureInfo]::InvariantCulture, $styles, [ref]$d)) { return $d }
    return $null
}

function New-OrbitIdentity {
    $b = New-Object byte[] 32
    $rng = New-Object Security.Cryptography.RNGCryptoServiceProvider
    try { $rng.GetBytes($b) } finally { $rng.Dispose() }
    return (-join ($b | ForEach-Object { $_.ToString('x2') }))
}

# ---------------------------------------------------------------- trust material
function Read-OrbitPublicKey {
    # update-pubkey.txt: {"alg":"RSA-PKCS1-SHA256","key_id":"..","n":"<base64>","e":"<base64>"}
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { throw "No update public key at $Path (auto-update is off until the installer adds it)" }
    $k = ConvertFrom-OrbitJsonBytes ([IO.File]::ReadAllBytes($Path))
    if ((Get-Prop $k 'alg') -ne $script:SigAlg) { throw "Update public key is not $($script:SigAlg)" }
    $n = [Convert]::FromBase64String([string](Get-Prop $k 'n'))
    $e = [Convert]::FromBase64String([string](Get-Prop $k 'e'))
    $start = 0; while ($start -lt $n.Length - 1 -and $n[$start] -eq 0) { $start++ }
    $nTrim = [byte[]]($n[$start..($n.Length - 1)])
    $keyId = (Get-Sha256Hex $nTrim).Substring(0, 16)
    $given = [string](Get-Prop $k 'key_id')
    if ($given -and $given -ne $keyId) { throw 'Update public key: key_id does not match the key' }
    if ($nTrim.Length * 8 -lt 3072) { throw 'Update public key is shorter than 3072 bits' }
    return [pscustomobject]@{ KeyId = $keyId; Modulus = $nTrim; Exponent = $e }
}

function Test-OrbitSignature {
    # True when $SigBytes (manifest.sig / rollback.sig JSON) is a valid signature of $Data by $Key.
    param([byte[]]$Data, [byte[]]$SigBytes, $Key)
    try { $s = ConvertFrom-OrbitJsonBytes $SigBytes } catch { return $false }
    if ((Get-Prop $s 'alg') -ne $script:SigAlg) { return $false }
    if ((Get-Prop $s 'key_id') -ne $Key.KeyId) { return $false }
    try { $raw = [Convert]::FromBase64String([string](Get-Prop $s 'sig')) } catch { return $false }
    return [OrbitAgent.UpdateHttp]::VerifyRsaSha256($Data, $raw, $Key.Modulus, $Key.Exponent)
}

function Test-OrbitManifest {
    # Checks a signature-verified manifest object. Throws with the reason when it must be refused.
    param($Manifest, [string]$Version, [string]$CurrentVersion)
    if ((Get-Prop $Manifest 'format') -ne 1 -or (Get-Prop $Manifest 'product') -ne 'orbit-agent') { throw 'manifest is not an orbit-agent format 1 manifest' }
    if ((Get-Prop $Manifest 'version') -ne $Version) { throw "manifest is for version $(Get-Prop $Manifest 'version'), not $Version" }
    if ((Get-Prop $Manifest 'package') -ne "orbit-agent-$Version.zip") { throw 'manifest names another package file' }
    if ([string](Get-Prop $Manifest 'package_sha256') -notmatch '^[0-9a-f]{64}$') { throw 'manifest has no package SHA-256' }
    $min = [string](Get-Prop $Manifest 'min_installer_version')
    if ($min) {
        if (-not (Test-OrbitVersionText $min)) { throw "bad min_installer_version '$min'" }
        if ((Compare-OrbitVersion $CurrentVersion $min) -lt 0) { throw "this package needs agent $min or newer to update itself (installed $CurrentVersion); reinstall with Install-Orbit.ps1" }
    }
    $files = @(Get-Prop $Manifest 'files')
    if ($files.Count -eq 0) { throw 'manifest lists no files' }
    $map = @{}
    foreach ($f in $files) {
        $p = [string](Get-Prop $f 'path'); $h = [string](Get-Prop $f 'sha256')
        if ($p -notmatch $script:PathRe -or @($p -split '/') -contains '..') { throw "unsafe path in manifest: '$p'" }
        if ($h -notmatch '^[0-9a-f]{64}$') { throw "bad SHA-256 for $p" }
        $key = $p.ToLowerInvariant()
        if ($map.ContainsKey($key)) { throw "file listed twice: $p" }
        $map[$key] = [pscustomobject]@{ Path = $p; Sha256 = $h }
    }
    foreach ($r in $script:RequiredFiles) { if (-not $map.ContainsKey($r.ToLowerInvariant())) { throw "package misses $r" } }
    return $map
}

function Test-OrbitRollback {
    # A signed authorization to install $Version over a newer one. Throws when it doesn't hold.
    param($Doc, [string]$Version, [string]$ManifestSha256, [datetime]$NowUtc)
    if ((Get-Prop $Doc 'kind') -ne 'rollback' -or (Get-Prop $Doc 'product') -ne 'orbit-agent') { throw 'rollback.json is not a rollback authorization' }
    if ((Get-Prop $Doc 'version') -ne $Version) { throw 'rollback.json is for another version' }
    if ((Get-Prop $Doc 'manifest_sha256') -ne $ManifestSha256) { throw 'rollback.json is for another package' }
    $issued = ConvertTo-OrbitUtc (Get-Prop $Doc 'issued_at'); $expires = ConvertTo-OrbitUtc (Get-Prop $Doc 'expires_at')
    if ($null -eq $issued -or $null -eq $expires -or $expires -le $issued) { throw 'rollback.json has bad dates' }
    if (($expires - $issued).TotalDays -gt 31) { throw 'rollback.json is valid for more than 31 days' }
    if ($NowUtc -ge $expires) { throw "rollback authorization expired at $($expires.ToString('u'))" }
    if ($issued -gt $NowUtc.AddDays(1)) { throw 'rollback.json is issued in the future (check the PC clock)' }
}

function Expand-OrbitPackage {
    # Extracts only the files the signed manifest lists, into an empty $Dest, and checks every hash.
    param([string]$ZipPath, [string]$Dest, [hashtable]$FileMap)
    Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
    if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Recurse -Force }
    New-Item -ItemType Directory -Path $Dest -Force | Out-Null
    $root = [IO.Path]::GetFullPath($Dest).TrimEnd('\') + '\'
    $seen = @{}; $total = [long]0
    $zip = [IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        foreach ($entry in $zip.Entries) {
            $name = $entry.FullName.Replace('\', '/')
            if ($name.EndsWith('/') -and $entry.Length -eq 0) { continue }   # folder entry
            $key = $name.ToLowerInvariant()
            if (-not $FileMap.ContainsKey($key)) { throw "package contains a file the manifest does not list: '$name'" }
            if ($seen.ContainsKey($key)) { throw "package contains '$name' twice" }
            $seen[$key] = $true
            $total += $entry.Length
            if ($total -gt $script:MaxUnpackedBytes) { throw 'package unpacks to more than the allowed size' }
            $target = [IO.Path]::GetFullPath((Join-Path $Dest ($FileMap[$key].Path -replace '/', '\')))
            if (-not $target.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) { throw "unsafe path '$name'" }
            $dir = Split-Path -Parent $target
            if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $false)
        }
    } finally { $zip.Dispose() }
    foreach ($k in $FileMap.Keys) {
        $f = $FileMap[$k]
        $p = Join-Path $Dest ($f.Path -replace '/', '\')
        if (-not $seen.ContainsKey($k) -or -not (Test-Path -LiteralPath $p)) { throw "package misses $($f.Path)" }
        if ((Get-FileSha256Hex $p) -ne $f.Sha256) { throw "hash mismatch for $($f.Path)" }
    }
}

function Test-OrbitFileUrl {
    param([string]$Url, [string]$Version)
    return ($Url -match ('^/api/agent/files/' + [regex]::Escape($Version) + '/[A-Za-z0-9_-][A-Za-z0-9._-]*$'))
}

# ---------------------------------------------------------------- the local cache (agent 0.7.3, request 142)
# The verified package, manifest and signature of the last 2 versions stay in C:\ProgramData\Orbit\cache\<version>
# (SYSTEM and Administrators only, on Windows Security's allowed list). Orbit Doctor restores a damaged program file,
# finishes an interrupted install or rolls it back from there. Nothing is trusted because it is in the cache: every use
# verifies the signature, the package SHA-256 and each file's hash again (Get-OrbitCachedRelease, Expand-OrbitPackage).
$script:CacheKeep = 2
$script:CacheFillEveryHours = 24

function Get-OrbitReleaseCacheRoot { return (Join-Path $DataDir 'cache') }

function Get-OrbitCachedVersions {
    # The version folders in the cache, newest first by when they were saved.
    $root = Get-OrbitReleaseCacheRoot
    if (-not (Test-Path -LiteralPath $root)) { return @() }
    return @(Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -match $script:VersionRe } |
        Sort-Object LastWriteTimeUtc -Descending | ForEach-Object { $_.Name })
}

function Limit-OrbitReleaseCache {
    # Keeps the versions in -Keep (when cached) and the newest others, $script:CacheKeep in all; removes the rest.
    param([string[]]$Keep = @())
    $root = Get-OrbitReleaseCacheRoot
    $all = @(Get-OrbitCachedVersions)
    $stay = @($all | Where-Object { $Keep -contains $_ })
    foreach ($v in $all) { if ($stay.Count -ge $script:CacheKeep) { break }; if ($stay -notcontains $v) { $stay += $v } }
    foreach ($v in $all) {
        if ($stay -contains $v) { continue }
        try { Remove-Item -LiteralPath (Join-Path $root $v) -Recurse -Force -ErrorAction Stop } catch { }
    }
}

function Save-OrbitReleaseCache {
    # Writes one verified release (manifest.json, manifest.sig, orbit-agent-<version>.zip) to cache\<version>: into a
    # new folder first, then swapped in, so a cut-off write never leaves half a copy. Then trims the cache.
    param([Parameter(Mandatory = $true)][string]$Version, [Parameter(Mandatory = $true)][byte[]]$ManifestBytes,
        [Parameter(Mandatory = $true)][byte[]]$SigBytes, [Parameter(Mandatory = $true)][byte[]]$ZipBytes, [string[]]$Keep = @())
    if (-not (Test-OrbitVersionText $Version)) { throw "bad version '$Version'" }
    $root = Get-OrbitReleaseCacheRoot
    if (-not (Test-Path -LiteralPath $root)) { New-Item -ItemType Directory -Path $root -Force | Out-Null }
    $dir = Join-Path $root $Version
    $tmp = Join-Path $root ('{0}.new-{1}' -f $Version, [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $tmp -Force | Out-Null
    try {
        [IO.File]::WriteAllBytes((Join-Path $tmp 'manifest.json'), $ManifestBytes)
        [IO.File]::WriteAllBytes((Join-Path $tmp 'manifest.sig'), $SigBytes)
        [IO.File]::WriteAllBytes((Join-Path $tmp "orbit-agent-$Version.zip"), $ZipBytes)
        if ((Get-FileSha256Hex (Join-Path $tmp "orbit-agent-$Version.zip")) -ne (Get-Sha256Hex $ZipBytes)) { throw 'the cached package was changed while it was written (antivirus?)' }
        if (Test-Path -LiteralPath $dir) { Remove-Item -LiteralPath $dir -Recurse -Force }
        [IO.Directory]::Move($tmp, $dir)
    } finally {
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }
    }
    Limit-OrbitReleaseCache -Keep (@($Version) + @($Keep))
}

function Get-OrbitCachedRelease {
    # One cached version, verified again: the manifest signature with this PC's update key, the manifest itself and the
    # package's size and SHA-256. @{ Version; Dir; ZipPath; Manifest; FileMap }. Throws with the reason when it fails.
    param([Parameter(Mandatory = $true)][string]$Version, [Parameter(Mandatory = $true)]$Key)
    if (-not (Test-OrbitVersionText $Version)) { throw "bad version '$Version'" }
    $dir = Join-Path (Get-OrbitReleaseCacheRoot) $Version
    $zip = Join-Path $dir "orbit-agent-$Version.zip"
    foreach ($f in @('manifest.json', 'manifest.sig', "orbit-agent-$Version.zip")) {
        if (-not (Test-Path -LiteralPath (Join-Path $dir $f) -PathType Leaf)) { throw "no local copy of $Version ($f is missing)" }
    }
    $mb = [IO.File]::ReadAllBytes((Join-Path $dir 'manifest.json'))
    $sb = [IO.File]::ReadAllBytes((Join-Path $dir 'manifest.sig'))
    if ($mb.Length -gt $script:MaxManifestBytes -or $sb.Length -gt $script:MaxSigBytes) { throw "the local copy of $Version is too large" }
    if (-not (Test-OrbitSignature -Data $mb -SigBytes $sb -Key $Key)) { throw "the local copy of $Version is not signed with the Orbit update key" }
    $manifest = ConvertFrom-OrbitJsonBytes $mb
    $map = Test-OrbitManifest -Manifest $manifest -Version $Version -CurrentVersion $Version
    $len = (Get-Item -LiteralPath $zip).Length
    if ($len -ne [long](Get-Prop $manifest 'package_size')) { throw "the local package of $Version does not have the signed size" }
    if ((Get-FileSha256Hex $zip) -ne [string](Get-Prop $manifest 'package_sha256')) { throw "the local package of $Version does not match the signed SHA-256" }
    return [pscustomobject]@{ Version = $Version; Dir = $dir; ZipPath = $zip; Manifest = $manifest; FileMap = $map }
}

function Update-OrbitInstalledCache {
    # The installed version's verified copy, fetched once when the cache has none (a PC installed with the installer zip
    # never downloaded its own package). At most once a day. Returns cached | present | throttled | failed. Never throws.
    param([hashtable]$State, [string]$Version, $Key, [datetime]$NowUtc = [datetime]::UtcNow)
    try {
        try { [void](Get-OrbitCachedRelease -Version $Version -Key $Key); return 'present' } catch { }
        $last = ConvertTo-OrbitUtc $State['cache_fill_at']
        if ($last -and ($NowUtc - $last).TotalHours -lt $script:CacheFillEveryHours -and $last -le $NowUtc) { return 'throttled' }
        $State['cache_fill_at'] = $NowUtc.ToString('o')
        $base = "/api/agent/files/$Version"
        $mb = Get-OrbitFile "$base/manifest.json" $script:MaxManifestBytes
        $sb = Get-OrbitFile "$base/manifest.sig" $script:MaxSigBytes
        if (-not (Test-OrbitSignature -Data $mb -SigBytes $sb -Key $Key)) { throw 'manifest signature is not valid for the Orbit update key' }
        $manifest = ConvertFrom-OrbitJsonBytes $mb
        [void](Test-OrbitManifest -Manifest $manifest -Version $Version -CurrentVersion $Version)
        $zb = Get-OrbitFile "$base/orbit-agent-$Version.zip" $script:MaxPackageBytes -TimeoutSec 300
        if ($zb.Length -ne [long](Get-Prop $manifest 'package_size') -or (Get-Sha256Hex $zb) -ne [string](Get-Prop $manifest 'package_sha256')) { throw 'the package does not match the signed manifest' }
        Save-OrbitReleaseCache -Version $Version -ManifestBytes $mb -SigBytes $sb -ZipBytes $zb -Keep @($Version)
        Write-UpdLog "local copy of the installed version $Version kept for Orbit Doctor"
        return 'cached'
    } catch {
        Write-UpdLog "local copy of $($Version): $($_.Exception.Message) (tried again in a day)" 'WARN'
        return 'failed'
    }
}

function ConvertTo-OrbitStateTable {
    # A JSON object (or hashtable) as a hashtable, for changing a nested state entry.
    param($Object)
    $h = @{}
    if ($null -eq $Object) { return $h }
    if ($Object -is [hashtable]) { foreach ($k in $Object.Keys) { $h[$k] = $Object[$k] }; return $h }
    foreach ($p in $Object.PSObject.Properties) { $h[$p.Name] = $p.Value }
    return $h
}

function Invoke-OrbitInstallRun {
    # Install-Orbit.ps1 -Upgrade of the staged package as its own one-time SYSTEM task ("\Orbit\Orbit Install", 60
    # minutes at most: it goes on when this run ends). Waits until this run's own deadline. When the Task Scheduler can't
    # take the task, the installer runs as a child process, as before. @{ Done; Code; Via }.
    param([Parameter(Mandatory = $true)][string]$Stage, [Parameter(Mandatory = $true)][datetime]$StartedUtc)
    $inst = Join-Path $Stage 'installer\Install-Orbit.ps1'
    $until = $script:Deadline.AddSeconds(-30)
    if (Get-Command Start-OrbitInstallTask -ErrorAction SilentlyContinue) {
        $started = $null
        try { $started = Start-OrbitInstallTask -Script $inst -Arguments '-Upgrade' -WorkingDir $Stage }
        catch { Write-UpdLog "the install task could not be used ($($_.Exception.Message)); the installer runs inside this run" 'WARN' }
        if ($started -eq 'busy') { throw 'another Orbit install runs now (task "Orbit Install")' }
        if ($started -eq 'started') {
            $w = Wait-OrbitInstallTask -StartedUtc $StartedUtc -Until $until.ToUniversalTime()
            return @{ Done = [bool]$w.Done; Code = $w.Code; Via = 'task' }
        }
    }
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = $ps
    $psi.Arguments = ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -Upgrade' -f $inst)
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.WorkingDirectory = $Stage
    $proc = [Diagnostics.Process]::Start($psi)
    $waitMs = [int][Math]::Max(60000, ($script:Deadline - (Get-Date)).TotalMilliseconds)
    if (-not $proc.WaitForExit($waitMs)) { try { $proc.Kill() } catch { }; throw 'Install-Orbit.ps1 -Upgrade did not finish in time' }
    return @{ Done = $true; Code = $proc.ExitCode; Via = 'process' }
}

# ---------------------------------------------------------------- state
function Read-UpdState {
    $s = @{}
    try {
        if (Test-Path -LiteralPath $script:StateFile) {
            $o = [IO.File]::ReadAllText($script:StateFile) | ConvertFrom-Json
            foreach ($p in $o.PSObject.Properties) { $s[$p.Name] = $p.Value }
        }
    } catch { }
    return $s
}

function Save-UpdState {
    param([hashtable]$State)
    try { [IO.File]::WriteAllText($script:StateFile, (ConvertTo-Json -InputObject $State -Compress -Depth 4), (New-Object Text.UTF8Encoding($false))) } catch { }
}

function Get-NowIso { return [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture) }

# ---------------------------------------------------------------- server calls
function Invoke-OrbitCall {
    param([string]$Method, [string]$Path, [byte[]]$Body, [long]$MaxBytes = 1MB, [int]$TimeoutSec = 30)
    $left = [int]($script:Deadline - (Get-Date)).TotalSeconds
    if ($left -lt 5) { throw 'time limit reached' }
    $t = [Math]::Min($TimeoutSec, $left) * 1000
    return [OrbitAgent.UpdateHttp]::Send($Method, ($script:BaseUrl + $Path), $script:AuthHeader, $Body, $MaxBytes, $t)
}

function Get-OrbitFile {
    param([string]$Path, [long]$MaxBytes, [int]$TimeoutSec = 60)
    $r = Invoke-OrbitCall -Method GET -Path $Path -MaxBytes $MaxBytes -TimeoutSec $TimeoutSec
    if ($r.Error) { throw "download $Path failed: $($r.Error)" }
    if ($r.Status -ne 200) { throw "download $Path failed: HTTP $($r.Status)" }
    # The comma keeps the byte array whole (PowerShell would otherwise unroll it into the pipeline).
    return ,([byte[]]$r.Body)
}

function Send-OrbitReport {
    param([string]$Version, [string]$Target, [string]$Status, [string]$ErrorText)
    try {
        $body = [ordered]@{ device_key = $script:DeviceKey; version = $Version; target_version = $Target; status = $Status }
        if ($ErrorText) { $body.error = $ErrorText.Substring(0, [Math]::Min(1000, $ErrorText.Length)) }
        $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json -InputObject $body -Compress))
        $r = Invoke-OrbitCall -Method POST -Path '/api/agent/report' -Body $bytes -TimeoutSec 20
        if ($r.Error -or $r.Status -ne 204) { Write-UpdLog "report '$Status' not accepted: $($r.Error) HTTP $($r.Status)" 'WARN' }
    } catch { Write-UpdLog "report '$Status' failed: $($_.Exception.Message)" 'WARN' }
}

# ---------------------------------------------------------------- Zabbix watchdog
# The server sets zabbix_stale=true when this PC's Zabbix data is older than 20 minutes while the updater can
# clearly reach Orbit (so the PC is on and the Zabbix agent itself has stopped sending: the 34-hour gap of
# 27-28 Sep). Then the updater restarts the Zabbix Agent 2 service, at most once an hour. Windows PCs only: the
# Orbit VM is Linux and never runs this updater.
$script:ZabbixServiceName = 'Zabbix Agent 2'
$script:ZabbixRestartMinInterval = 60  # minutes

function Restart-OrbitZabbixService {
    # Restarts the Zabbix Agent 2 service. Tests dot-source the updater and override this. Returns $true on success.
    # T12: after the rename it is the service "OrbitMonitor" (ServiceGuard.ps1), else the MSI's "Zabbix Agent 2".
    $name = $script:ZabbixServiceName
    if (Get-Command Get-OrbitMonitorService -ErrorAction SilentlyContinue) {
        $m = Get-OrbitMonitorService
        if ($m) { $name = $m.Name }
    }
    $svc = Get-Service -Name $name -ErrorAction SilentlyContinue
    if (-not $svc) { return $false }
    Restart-Service -Name $name -Force -ErrorAction Stop
    return $true
}

# ---------------------------------------------------------------- T12: the service watchdog (a backup of Orbit Live's)
function Invoke-OrbitUpdaterWatchdog {
    # Every run as SYSTEM: Orbit's services are started again when stopped (ServiceGuard.ps1), the MeshCentral agent keeps
    # its Orbit name, and the watchdog's queued events go to Orbit (POST /api/agent/watchdog). Never fails the run.
    # Tests dot-source the updater and call it with their own -Send.
    param([scriptblock]$Send)
    if (-not (Get-Command Invoke-OrbitServiceGuard -ErrorAction SilentlyContinue)) { return }
    try {
        $g = Invoke-OrbitServiceGuard -DataDir $DataDir -FromUpdater
        foreach ($l in @($g.Lines)) { Write-UpdLog $l 'WARN' }
        [void](Set-OrbitMeshNames -Log { param($m, $l) Write-UpdLog $m $(if ($l) { $l } else { 'INFO' }) })
        if (-not $Send) {
            $Send = {
                param([byte[]]$Body)
                $r = Invoke-OrbitCall -Method POST -Path '/api/agent/watchdog' -Body $Body -TimeoutSec 20
                if ($r.Error) { return 0 }
                return $r.Status
            }
        }
        $s = Send-OrbitWatchdogQueue -DataDir $DataDir -DeviceKey $script:DeviceKey -Send $Send
        if ($s -eq 'failed') { Write-UpdLog 'watchdog: the queued events were not accepted; sent again next time' 'WARN' }
    } catch { Write-UpdLog "watchdog: $($_.Exception.Message)" 'WARN' }
}

function Invoke-OrbitZabbixWatchdog {
    # Returns 'restarted' | 'throttled' | 'no_service' | 'off'. Records the last restart time in the state file.
    param([hashtable]$State, [bool]$Stale, [datetime]$NowUtc)
    if (-not $Stale) { return 'off' }
    $last = ConvertTo-OrbitUtc $State['zabbix_restart_at']
    if ($last -and ($NowUtc - $last).TotalMinutes -lt $script:ZabbixRestartMinInterval) {
        Write-UpdLog 'watchdog: Zabbix data is stale but the agent was restarted within the hour; skipped'
        return 'throttled'
    }
    $ok = $false
    try { $ok = Restart-OrbitZabbixService } catch { Write-UpdLog "watchdog: restarting Zabbix Agent 2 failed: $($_.Exception.Message)" 'WARN' }
    $State['zabbix_restart_at'] = $NowUtc.ToString('o')
    Save-UpdState $State
    if (-not $ok) { Write-UpdLog 'watchdog: Zabbix Agent 2 service not found or did not restart' 'WARN'; return 'no_service' }
    Write-UpdLog 'watchdog: Zabbix data was stale; restarted the Zabbix Agent 2 service'
    return 'restarted'
}

# ---------------------------------------------------------------- Request 123: self-healing
# 1. The server answers heal=["remote"] when this PC's MeshCentral agent ("Orbit Remote", service key "Mesh Agent") has
#    not been connected for 15+ minutes while this updater reaches Orbit (WIN-OBU4J742GQC, 15 Oct: "Running" but stuck).
#    The updater restarts that service, at most once an hour. It doesn't touch the person at the PC.
# 2. A hung WMI provider (WmiPrvSE) stalls every WMI query, and with it this updater's run (SERVER sent nothing from
#    13 Oct). Each run first asks WMI one small question with a 15-second limit; when it times out, the WmiPrvSE
#    processes are stopped (Windows starts a fresh one at the next query), at most once an hour.
$script:HealMinInterval = 60  # minutes
$script:WmiTimeoutSec = 15
$script:HealCaps = ',self_heal'  # added to the check-in's caps (Get-OrbitCheckInExtras)

function Restart-OrbitRemoteService {
    # Tests dot-source the updater and override this. Returns $true on success.
    $svc = Get-Service -Name 'Mesh Agent' -ErrorAction SilentlyContinue
    if (-not $svc) { return $false }
    Restart-Service -Name 'Mesh Agent' -Force -ErrorAction Stop
    return $true
}

function Invoke-OrbitHeal {
    # Acts on the check-in's "heal" list. Returns 'restarted' | 'throttled' | 'no_service' | 'off'.
    param([hashtable]$State, [string[]]$Parts, [datetime]$NowUtc)
    if (-not ($Parts -contains 'remote')) { return 'off' }
    $last = ConvertTo-OrbitUtc $State['remote_restart_at']
    if ($last -and ($NowUtc - $last).TotalMinutes -lt $script:HealMinInterval) {
        Write-UpdLog 'self-heal: Orbit Remote is not connected but was restarted within the hour; skipped'
        return 'throttled'
    }
    $ok = $false
    try { $ok = Restart-OrbitRemoteService } catch { Write-UpdLog "self-heal: restarting Orbit Remote failed: $($_.Exception.Message)" 'WARN' }
    $State['remote_restart_at'] = $NowUtc.ToString('o')
    Save-UpdState $State
    if (-not $ok) { Write-UpdLog 'self-heal: the Orbit Remote service (Mesh Agent) was not found or did not restart' 'WARN'; return 'no_service' }
    Write-UpdLog 'self-heal: Orbit Remote was not connected to MeshCentral for 15+ minutes; restarted it'
    return 'restarted'
}

function Test-OrbitWmiResponds {
    # One small WMI question with a time limit. Tests override it. $true when WMI answered in time.
    try {
        # Agent 0.7.8: with a hard time limit (OrbitCommon Get-OrbitCim): a hung WMI answers "no" instead of freezing
        # the updater, and the hang is recorded for orbit.doctor.
        [void](Get-OrbitCim -ClassName Win32_OperatingSystem -Property Caption -TimeoutSec $script:WmiTimeoutSec)
        return $true
    } catch { return $false }
}

function Stop-OrbitWmiProvider {
    # Stops every WMI provider host; Windows starts a fresh one at the next query. Returns how many were stopped.
    $n = 0
    foreach ($p in @(Get-Process -Name WmiPrvSE -ErrorAction SilentlyContinue)) {
        try { Stop-Process -Id $p.Id -Force -ErrorAction Stop; $n++ } catch { }
    }
    return $n
}

function Invoke-OrbitWmiCheck {
    # Returns 'ok' | 'stopped' | 'throttled'. Never throws.
    param([hashtable]$State, [datetime]$NowUtc)
    if (Test-OrbitWmiResponds) { return 'ok' }
    $last = ConvertTo-OrbitUtc $State['wmi_reset_at']
    if ($last -and ($NowUtc - $last).TotalMinutes -lt $script:HealMinInterval) {
        Write-UpdLog "self-heal: WMI did not answer within $($script:WmiTimeoutSec) s, but it was reset within the hour; skipped" 'WARN'
        return 'throttled'
    }
    $n = 0
    try { $n = Stop-OrbitWmiProvider } catch { }
    $State['wmi_reset_at'] = $NowUtc.ToString('o')
    Save-UpdState $State
    Write-UpdLog "self-heal: WMI did not answer within $($script:WmiTimeoutSec) s; stopped $n WMI provider process(es) (Windows starts a fresh one)" 'WARN'
    return 'stopped'
}

function Invoke-OrbitUpdaterRelaunch {
    # After an update: session helpers and tray icons that still run the old code in signed-in sessions (RDP users stay
    # signed in for weeks) are restarted with the new files by the INSTALLED updater\SessionRelaunch.ps1, as a separate
    # PowerShell. Install-Orbit.ps1 (0.3.0+) already does it at the end of its run, so this second pass normally finds
    # nothing; it covers an installer that could not. Never fails the update. Tests dot-source the updater and call it.
    param([datetime]$SinceUtc)
    $relaunch = Join-Path $ProgramDir 'updater\SessionRelaunch.ps1'
    if (-not (Test-Path -LiteralPath $relaunch)) { return }
    try {
        $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $since = $SinceUtc.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
        # PS 5.1 turns a child's stderr into error records; with 'Stop' that would abort here.
        $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { $out = @(& $ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $relaunch -SinceUtc $since -OrbitProgramDir $ProgramDir 2>$null) }
        finally { $ErrorActionPreference = $old }
        foreach ($l in $out) { if ("$l".Trim()) { Write-UpdLog "$l" } }
    } catch { Write-UpdLog "session relaunch failed: $($_.Exception.Message)" 'WARN' }
}

# ---------------------------------------------------------------- Repair remote control (T7)
# Every check-in declares that this updater can repair (caps=mesh_repair) and sends the MeshCentral node id in the
# registry (mesh_node): the only node id Orbit links by itself, because it comes with this PC's update identity.
# An admin pressed "Repair remote control" (backend app/mesh_repair.py): this PC's MeshCentral agent is broken, so
# MeshCentral can't carry the repair. The check-in answer then has mesh_repair {id, version, release_url,
# release_signature_url, package_url, package: exe | zip, replace_unknown}, and the updater (SYSTEM) reinstalls the
# MeshCentral agent:
#   1. refuses when this PC's MeshCentral agent belongs to another server (its .msh names another host than
#      mesh.orbit): that is another tool's agent, and -fullinstall would replace it. An installed agent without a
#      readable .msh is replaced only when the admin chose "Replace anyway" (replace_unknown);
#   2. downloads release.json + release.sig and checks the signature with the update key (exactly like an update's
#      manifest), the product, version and file name; refuses a release older than this PC's own agent;
#   3. a release that names its MeshCentral agent (installer.meshagent: path, size, SHA-256) gets that one program,
#      checked against the signed size and SHA-256. An older release: the zip, checked against the signed size and
#      SHA-256, and the one agent/installer/bin/meshagent*.exe taken out of it. Either must be a Windows program; it
#      runs with -fullinstall (at most 5 minutes);
#   4. waits up to 60 s for the "Mesh Agent" service to run and reads its node id;
#   5. reports done / failed / refused to /api/agent/mesh-repair. A request is carried out once (update-state.json
#      mesh_repair_done); a lost result is sent again at the next check-in.
# Nothing that failed a check is run, and nothing but that one program is used.
$script:MaxRepairZipBytes = 200MB
$script:MaxMeshAgentBytes = 50MB
$script:MeshAgentEntryRe = '^agent/installer/bin/meshagent[^/]*\.exe$'

function Get-OrbitCheckInExtras {
    # "&caps=mesh_repair,self_heal[,zbx_unique]&mesh_node=<id>" for the update check (the node id only when the
    # registry has one).
    $q = '&caps=mesh_repair' + $script:HealCaps
    # Request 122: vouch for the unique Zabbix host name only while the config carries this PC's own suffix.
    try {
        if ((Get-Command Test-OrbitUniqueHostname -ErrorAction SilentlyContinue) -and
            (Test-OrbitUniqueHostname -ConfPath (Get-OrbitZabbixConfPath) -DeviceKey $script:DeviceKey)) {
            $q += ',zbx_unique'
        }
    } catch { }
    try {
        if (Get-Command Get-OrbitMeshNodeId -ErrorAction SilentlyContinue) {
            $n = Get-OrbitMeshNodeId
            if ($n) { $q += '&mesh_node=' + [uri]::EscapeDataString($n) }
        }
    } catch { }
    # O75 #4: the Zabbix host name the agent reports under (its "Hostname=" line), so Orbit picks the right host.
    try {
        $zh = Get-OrbitConfHostname
        if ($zh) { $q += '&zbx_host=' + [uri]::EscapeDataString($zh) }
    } catch { }
    return $q
}

function Get-OrbitConfHostname {
    # The "Hostname=" value of the installed zabbix_agent2.conf when it is a valid Zabbix host name (letters, digits,
    # '.', '-', '_', space; 1-128 characters), else $null (no conf, no such line, or a value Orbit would refuse).
    if (-not (Get-Command Get-OrbitZabbixConfPath -ErrorAction SilentlyContinue)) { return $null }
    $path = Get-OrbitZabbixConfPath
    if (-not $path -or -not (Test-Path -LiteralPath $path -PathType Leaf)) { return $null }
    $m = [regex]::Match([IO.File]::ReadAllText($path), '(?m)^Hostname=([^\r\n]*)')
    if (-not $m.Success) { return $null }
    $name = $m.Groups[1].Value.Trim()
    if ($name.Length -lt 1 -or $name.Length -gt 128 -or $name -notmatch '^[A-Za-z0-9._ -]+$') { return $null }
    return $name
}

function Send-OrbitPostInstallCheckIn {
    # O75 #5b: right after a successful install, tell Orbit the new version at once (one extra update-check call, no
    # retry, no loop) instead of waiting for the next scheduled check-in. The answer is ignored; a failure never
    # affects the update.
    param([Parameter(Mandatory = $true)][string]$Version)
    try {
        $q = ('/api/agent/update-check?device_key={0}&version={1}' -f [uri]::EscapeDataString($script:DeviceKey), $Version) + (Get-OrbitCheckInExtras)
        $r = Invoke-OrbitCall -Method GET -Path $q -TimeoutSec 20
        if ($r.Error -or $r.Status -ne 200) { Write-UpdLog "check-in after the update not accepted: $($r.Error) HTTP $($r.Status)" 'WARN' }
    } catch { Write-UpdLog "check-in after the update failed: $($_.Exception.Message)" 'WARN' }
}

function Write-OrbitMeshAgentExe {
    # The MeshCentral agent's bytes to $Dest\orbit-meshagent.exe (admin-only data folder). Throws when it is not a
    # Windows program.
    param([byte[]]$Bytes, [string]$Dest)
    if ($Bytes.Length -lt 2 -or $Bytes[0] -ne 0x4D -or $Bytes[1] -ne 0x5A) { throw 'the MeshCentral agent of the release is not a Windows program' }
    if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Recurse -Force }
    New-Item -ItemType Directory -Path $Dest -Force | Out-Null
    $exe = Join-Path $Dest 'orbit-meshagent.exe'
    [IO.File]::WriteAllBytes($exe, $Bytes)
    return $exe
}

function Test-OrbitRepairUrl {
    param([string]$Url, [string]$Version, [string]$Name)
    return ($Url -ceq ('/api/agent/mesh-repair/files/{0}/{1}' -f $Version, $Name))
}

function Get-OrbitRepairFile {
    # One repair file from the server (the same pinned channel as the update check). Tests replace Get-OrbitFile.
    param([string]$Url, [long]$MaxBytes, [int]$TimeoutSec = 60)
    $path = '{0}?device_key={1}' -f $Url, [uri]::EscapeDataString($script:DeviceKey)
    return ,([byte[]](Get-OrbitFile $path $MaxBytes -TimeoutSec $TimeoutSec))
}

function Expand-OrbitMeshAgent {
    # The one agent/installer/bin/meshagent*.exe of the installer zip, written to $Dest\orbit-meshagent.exe. Throws
    # when there is none, more than one, or it is not a Windows program.
    param([byte[]]$ZipBytes, [string]$Dest)
    Add-Type -AssemblyName System.IO.Compression
    $ms = New-Object IO.MemoryStream(, $ZipBytes)
    $zip = New-Object IO.Compression.ZipArchive($ms, [IO.Compression.ZipArchiveMode]::Read)
    try {
        $hits = @($zip.Entries | Where-Object { $_.FullName.Replace('\', '/') -imatch $script:MeshAgentEntryRe })
        if ($hits.Count -ne 1) { throw "the installer zip has $($hits.Count) MeshCentral agent programs (agent/installer/bin/meshagent*.exe), not 1" }
        $entry = $hits[0]
        if ($entry.Length -lt 2 -or $entry.Length -gt $script:MaxMeshAgentBytes) { throw 'the MeshCentral agent in the installer zip has an odd size' }
        if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Recurse -Force }
        New-Item -ItemType Directory -Path $Dest -Force | Out-Null
        $exe = Join-Path $Dest 'orbit-meshagent.exe'
        $in = $entry.Open()
        try {
            $out = [IO.File]::Create($exe)
            try { $in.CopyTo($out) } finally { $out.Dispose() }
        } finally { $in.Dispose() }
    } finally { $zip.Dispose(); $ms.Dispose() }
    $head = New-Object byte[] 2
    $fs = [IO.File]::OpenRead($exe)
    try { [void]$fs.Read($head, 0, 2) } finally { $fs.Dispose() }
    if ($head[0] -ne 0x4D -or $head[1] -ne 0x5A) { throw 'the MeshCentral agent in the installer zip is not a Windows program' }
    return $exe
}

function Install-OrbitMeshAgentExe {
    # "<exe> -fullinstall" (replaces an installed MeshCentral agent of the same server). Tests replace it.
    param([string]$Exe)
    $p = Start-Process -FilePath $Exe -ArgumentList '-fullinstall' -PassThru -WindowStyle Hidden
    if (-not $p.WaitForExit(300000)) { try { $p.Kill() } catch { }; throw 'the MeshCentral agent install did not finish in 5 minutes' }
    return $p.ExitCode
}

function Wait-OrbitMeshAgentRunning {
    # @{ Running; NodeId } after waiting up to $Seconds for the "Mesh Agent" service. Tests replace it.
    param([int]$Seconds = 60)
    $until = (Get-Date).AddSeconds($Seconds)
    do {
        $svc = Get-OrbitMeshServiceInfo
        if ($svc.State -eq 'running') { return [ordered]@{ Running = $true; NodeId = (Get-OrbitMeshNodeId) } }
        Start-Sleep -Seconds 3
    } while ((Get-Date) -lt $until)
    return [ordered]@{ Running = $false; NodeId = (Get-OrbitMeshNodeId) }
}

function Send-OrbitMeshRepairReport {
    # POST /api/agent/mesh-repair. True when the server took it. Tests replace it.
    param([string]$Id, [string]$Status, [string]$Detail, [string]$NodeId)
    try {
        $body = [ordered]@{ device_key = $script:DeviceKey; id = $Id; status = $Status }
        if ($Detail) { $body.detail = $Detail.Substring(0, [Math]::Min(1000, $Detail.Length)) }
        if ($NodeId) { $body.node_id = $NodeId }
        $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json -InputObject $body -Compress))
        $r = Invoke-OrbitCall -Method POST -Path '/api/agent/mesh-repair' -Body $bytes -TimeoutSec 20
        if ($r.Error -or $r.Status -ne 204) { Write-UpdLog "remote-control repair result not accepted: $($r.Error) HTTP $($r.Status)" 'WARN'; return $false }
        return $true
    } catch { Write-UpdLog "remote-control repair result not sent: $($_.Exception.Message)" 'WARN'; return $false }
}

function Invoke-OrbitMeshRepair {
    # Carries out one mesh_repair instruction. Returns done | failed | refused | skipped. Never throws.
    param($Offer, [hashtable]$State, $Key)
    $id = [string](Get-Prop $Offer 'id')
    $version = [string](Get-Prop $Offer 'version')
    if ($id -notmatch '^[0-9a-f]{16}$' -or -not (Test-OrbitVersionText $version)) { Write-UpdLog 'remote-control repair: the instruction is not valid; ignored' 'WARN'; return 'skipped' }
    if ([string]$State['mesh_repair_done'] -eq $id) {
        # Carried out before, but the server still asks: the result did not arrive. Send it again.
        if (-not [string]$State['mesh_repair_sent']) {
            if (Send-OrbitMeshRepairReport -Id $id -Status ([string]$State['mesh_repair_status']) -Detail ([string]$State['mesh_repair_detail']) -NodeId ([string]$State['mesh_repair_node'])) {
                $State['mesh_repair_sent'] = Get-NowIso; Save-UpdState $State
            }
        }
        return 'skipped'
    }
    $status = 'failed'; $detail = ''; $nodeId = $null
    $stage = Join-Path $DataDir 'mesh-repair'
    Write-UpdLog "remote-control repair asked: reinstalling the MeshCentral agent from installer $version"
    try {
        if (-not (Get-Command Read-OrbitMeshSettings -ErrorAction SilentlyContinue)) { throw 'collectors\MeshAgentStatus.ps1 is missing (update the Orbit agent)' }
        foreach ($pair in @(@('release_url', 'release.json'), @('release_signature_url', 'release.sig'))) {
            if (-not (Test-OrbitRepairUrl ([string](Get-Prop $Offer $pair[0])) $version $pair[1])) { throw "the server gave an unexpected address for $($pair[1])" }
        }
        # 1. Another tool's MeshCentral agent is never replaced; one Orbit can't identify only on the admin's choice.
        $svc = Get-OrbitMeshServiceInfo
        $msh = Read-OrbitMeshSettings -Path $(if ($svc.Exe) { [IO.Path]::ChangeExtension([string]$svc.Exe, '.msh') } else { $null })
        if ($msh.ServerHost -and $msh.ServerHost -ne $script:OrbitMeshHost) {
            $status = 'refused'
            throw "this PC's MeshCentral agent belongs to another server ($($msh.ServerHost)), not to Orbit's; remove that agent first if nobody needs it"
        }
        if ($svc.State -ne 'missing' -and -not $msh.ServerHost -and -not [bool](Get-Prop $Offer 'replace_unknown')) {
            $status = 'refused'
            throw "this PC's MeshCentral agent has no readable settings file (.msh), so it may belong to another remote tool; an admin can choose Replace anyway"
        }
        # 2. The signed release.
        $relBytes = Get-OrbitRepairFile (Get-Prop $Offer 'release_url') 64KB
        $sigBytes = Get-OrbitRepairFile (Get-Prop $Offer 'release_signature_url') $script:MaxSigBytes
        if (-not (Test-OrbitSignature -Data $relBytes -SigBytes $sigBytes -Key $Key)) { throw 'release.sig is not a valid signature of release.json for the Orbit update key' }
        $rel = ConvertFrom-OrbitJsonBytes $relBytes
        $inst = Get-Prop $rel 'installer'
        if ((Get-Prop $rel 'format') -ne 1 -or (Get-Prop $rel 'kind') -ne 'release' -or (Get-Prop $rel 'product') -ne 'orbit-agent' -or (Get-Prop $rel 'version') -ne $version) {
            throw "release.json is not the Orbit agent release $version"
        }
        if ((Get-Prop $inst 'filename') -ne "Orbit-Agent-Installer-$version.zip") { throw 'release.json names another installer file' }
        $mine = Get-InstalledVersion
        if ((Compare-OrbitVersion $version $mine) -lt 0) {
            $status = 'refused'
            throw "the server named installer $version, older than this PC's agent $mine"
        }
        # 3. The MeshCentral agent: alone when the signed release names it, else out of the signed zip.
        $ma = Get-Prop $inst 'meshagent'
        if ($ma) {
            if (-not (Test-OrbitRepairUrl ([string](Get-Prop $Offer 'package_url')) $version 'meshagent.exe')) { throw 'the server gave an unexpected address for meshagent.exe' }
            $size = [long]0; [void][long]::TryParse([string](Get-Prop $ma 'size'), [ref]$size)
            $sha = [string](Get-Prop $ma 'sha256')
            if ($size -le 1 -or $size -gt $script:MaxMeshAgentBytes -or $sha -notmatch '^[0-9a-f]{64}$') { throw 'release.json has no valid MeshCentral agent size or SHA-256' }
            $bytes = Get-OrbitRepairFile (Get-Prop $Offer 'package_url') $size -TimeoutSec 300
            if ($bytes.Length -ne $size) { throw 'the MeshCentral agent does not have the signed size' }
            if ((Get-Sha256Hex $bytes) -ne $sha) { throw 'the MeshCentral agent does not match the signed SHA-256' }
            $exe = Write-OrbitMeshAgentExe -Bytes $bytes -Dest $stage
        } else {
            if (-not (Test-OrbitRepairUrl ([string](Get-Prop $Offer 'package_url')) $version 'installer.zip')) { throw 'the server gave an unexpected address for installer.zip' }
            $size = [long]0; [void][long]::TryParse([string](Get-Prop $inst 'size'), [ref]$size)
            $sha = [string](Get-Prop $inst 'sha256')
            if ($size -le 0 -or $size -gt $script:MaxRepairZipBytes -or $sha -notmatch '^[0-9a-f]{64}$') { throw 'release.json has no valid installer size or SHA-256' }
            $zip = Get-OrbitRepairFile (Get-Prop $Offer 'package_url') $size -TimeoutSec 300
            if ($zip.Length -ne $size) { throw 'the installer zip does not have the signed size' }
            if ((Get-Sha256Hex $zip) -ne $sha) { throw 'the installer zip does not match the signed SHA-256' }
            $exe = Expand-OrbitMeshAgent -ZipBytes $zip -Dest $stage
        }
        $code = Install-OrbitMeshAgentExe -Exe $exe
        # 4. Its service runs.
        $run = Wait-OrbitMeshAgentRunning -Seconds 60
        $nodeId = $run.NodeId
        if (-not $run.Running) {
            throw "the MeshCentral agent was installed (exit $code) but its service does not run; an antivirus may block it (Windows Security > Protection history)"
        }
        $status = 'done'
        $detail = "MeshCentral agent reinstalled from installer $version (exit $code); its service runs"
        # Agent 0.7.3: the signed release's MeshCentral agent stays in the local cache, so Orbit Doctor can put a removed
        # agent back without the server (verified again against release.sig before it is used).
        if ($ma -and (Get-Command Save-OrbitMeshAgentCache -ErrorAction SilentlyContinue)) {
            try { Save-OrbitMeshAgentCache -DataDir $DataDir -Exe $exe -Source 'release' -Version $version -ReleaseBytes $relBytes -SigBytes $sigBytes }
            catch { Write-UpdLog "remote-control repair: the MeshCentral agent was not kept in the local cache: $($_.Exception.Message)" 'WARN' }
        }
    } catch {
        $detail = [string]$_.Exception.Message
        if ($status -ne 'refused') { $status = 'failed' }
    } finally {
        if (Test-Path -LiteralPath $stage) { try { Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction Stop } catch { } }
    }
    Write-UpdLog ("remote-control repair {0}: {1}" -f $status, $detail) $(if ($status -eq 'done') { 'INFO' } else { 'WARN' })
    $State['mesh_repair_done'] = $id
    $State['mesh_repair_status'] = $status
    $State['mesh_repair_detail'] = $detail
    $State['mesh_repair_node'] = $(if ($nodeId) { [string]$nodeId } else { '' })
    $State.Remove('mesh_repair_sent')
    if (Send-OrbitMeshRepairReport -Id $id -Status $status -Detail $detail -NodeId $nodeId) { $State['mesh_repair_sent'] = Get-NowIso }
    Save-UpdState $State
    return $status
}

function Get-InstallError {
    $log = Join-Path $DataDir 'install.log'
    if (-not (Test-Path -LiteralPath $log)) { return 'no install.log' }
    $err = @(Get-Content -LiteralPath $log -Tail 40 | Where-Object { $_ -match '\[ERROR\]' }) | Select-Object -Last 1
    if ($err) { return ([string]$err -replace '^\S+ \S+ \[ERROR\] ', '') }
    return 'see install.log'
}

function Get-InstalledVersion {
    $vf = Join-Path $ProgramDir 'version.txt'
    if (Test-Path -LiteralPath $vf) {
        $v = ([IO.File]::ReadAllText($vf)).Trim()
        if (Test-OrbitVersionText $v) { return $v }
    }
    $iv = [string](Get-Prop $script:Installed 'version')
    if (Test-OrbitVersionText $iv) { return $iv }
    return '0.0.0'
}

# ---------------------------------------------------------------- copied PCs (lab bug L10)
function Restart-OrbitCopyZabbix {
    # Restarts Zabbix Agent 2 after the HostMetadata key changed. Tests dot-source the updater and override it.
    [void](Restart-OrbitZabbixService)
}

function Invoke-OrbitUpdaterCopyCheck {
    # -ServerRefused: the server said 409 identity_in_use (this PC's update identity belongs to another device).
    # Otherwise: the key check (installed.json's key is none of this PC's identity values). Repairs a copied PC with
    # CopyGuard.ps1, reloads installed.json and the device key, and returns $true; $false when nothing was done.
    param([switch]$ServerRefused)
    if (-not (Get-Command Invoke-OrbitCopyHeal -ErrorAction SilentlyContinue)) { return $false }
    if ($script:UpdaterTestFolders -and -not $script:CopyHealInTests) { return $false }
    $facts = Get-OrbitIdentityFacts
    $old = Get-OrbitCopiedFrom -State $script:Installed -Facts $facts
    if (-not $old -and -not $ServerRefused) { return $false }
    $newKey = if ($old) { [string]$facts.DeviceKey } else { $null }
    $conf = Get-OrbitZabbixConfPath
    [void](Invoke-OrbitCopyHeal -DataDir $DataDir -OldKey $old -NewKey $newKey -ConfPath $conf `
            -Log { param($m, $l) Write-UpdLog $m $(if ($l) { $l } else { 'INFO' }) } -RestartZabbix { Restart-OrbitCopyZabbix })
    $script:Installed = Read-OrbitInstalledState -DataDir $DataDir
    if ($newKey) { $script:DeviceKey = $newKey }
    return $true
}

function Get-OrbitErrorCode {
    # The "code" of an Orbit API error body ({"detail": ..., "code": ...}), or ''.
    param($Result)
    try { return [string](Get-Prop (ConvertFrom-OrbitJsonBytes $Result.Body) 'code') } catch { return '' }
}

function Read-OrbitUpdateId {
    # update-id.txt (made when missing) -> the Authorization header. $null when the file is damaged.
    $idFile = Join-Path $DataDir 'update-id.txt'
    if (-not (Test-Path -LiteralPath $idFile)) { [IO.File]::WriteAllText($idFile, (New-OrbitIdentity), [Text.Encoding]::ASCII) }
    $identity = ([IO.File]::ReadAllText($idFile)).Trim()
    if ($identity -notmatch '^[0-9a-f]{64}$') { return $null }
    $script:AuthHeader = "Orbit-Agent $identity"
    return $script:AuthHeader
}

# ---------------------------------------------------------------- session helper files (agent 0.3.1)
function Update-OrbitHelperFiles {
    # What the session helpers need for their own update check (helper\OrbitSessionHelper.ps1, Invoke-HelperUpdateCheck):
    # - <ProgramDir>\helper-update.json {dashboard, device_key}: written here (SYSTEM), only read by users (Program Files).
    #   No secret: the helpers ask GET /api/agent/latest without an identity.
    # - <DataDir>\helper-trigger.txt: made here when missing; users may read and write it (not delete it, not change its
    #   rights). The helpers keep "last asked / last started" there. This script never reads its content; a file that is
    #   a link, a folder or larger than 4 KB is replaced by a fresh one.
    param([string]$Dashboard, [string]$DeviceKey)
    try {
        $hint = Join-Path $ProgramDir 'helper-update.json'
        $text = ConvertTo-Json -InputObject ([ordered]@{ dashboard = $Dashboard; device_key = $DeviceKey }) -Compress
        $old = $null
        if (Test-Path -LiteralPath $hint -PathType Leaf) { $old = [IO.File]::ReadAllText($hint) }
        if ($old -ne $text) { [IO.File]::WriteAllText($hint, $text, (New-Object Text.UTF8Encoding($false))) }
    } catch { Write-UpdLog "helper-update.json: $($_.Exception.Message)" 'WARN' }
    try {
        $marker = Join-Path $DataDir 'helper-trigger.txt'
        $item = Get-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue
        if ($item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.PSIsContainer -or $item.Length -gt 4KB)) {
            Remove-Item -LiteralPath $marker -Recurse -Force
            $item = $null
        }
        if (-not $item) {
            [IO.File]::WriteAllText($marker, '', [Text.Encoding]::ASCII)
            $acl = Get-Acl -LiteralPath $marker
            $users = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-545')
            $rights = [Security.AccessControl.FileSystemRights]'Read, Write, Synchronize'   # no Delete, no ChangePermissions
            $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($users, $rights, 'Allow')))
            Set-Acl -LiteralPath $marker -AclObject $acl
        }
    } catch { Write-UpdLog "helper-trigger.txt: $($_.Exception.Message)" 'WARN' }
}

# ---------------------------------------------------------------- an install that went on or was cut off (agent 0.7.3)
$script:PendingDoctorHours = 6   # how long an interrupted install waits for Orbit Doctor before it is dropped

function Test-OrbitInstallLockHeld {
    # $true while Install-Orbit.ps1 (agent 0.7.3+) runs: it holds C:\ProgramData\Orbit\install.lock. No WMI.
    $p = Join-Path $DataDir 'install.lock'
    if (-not (Test-Path -LiteralPath $p)) { return $false }
    try { $fs = [IO.File]::Open($p, 'Open', 'ReadWrite', 'None'); $fs.Dispose(); return $false } catch { return $true }
}

function Invoke-OrbitPendingSettle {
    # The "pending" marker of update-state.json {version, from, started_at, ...}: written before an install, removed once
    # its result is known. Returns running (the install still runs: skip this run) | waiting_doctor (it was cut off: Orbit
    # Doctor finishes it or rolls it back from the local copy; no new install meanwhile) | settled.
    param([Parameter(Mandatory = $true)][hashtable]$State, [Parameter(Mandatory = $true)][string]$Current, [datetime]$NowUtc = [datetime]::UtcNow)
    $p = ConvertTo-OrbitStateTable $State['pending']   # a JSON object from the file, or a table this run wrote
    $pv = [string]$p['version']
    $pStart = ConvertTo-OrbitUtc $p['started_at']
    $taskKnown = [bool](Get-Command Test-OrbitInstallTaskRunning -ErrorAction SilentlyContinue)
    if (($taskKnown -and (Test-OrbitInstallTaskRunning)) -or (Test-OrbitInstallLockHeld)) { Write-UpdLog "install of $pv still runs in its own task; skipped"; return 'running' }
    if (-not $taskKnown -and $pStart -and ($NowUtc - $pStart).TotalMinutes -lt 30) { Write-UpdLog "install of $pv started at $pStart is still recent; skipped"; return 'running' }
    if ($pv -eq $Current) {
        Write-UpdLog "install of $pv finished: updated"
        Send-OrbitReport -Version $Current -Target $pv -Status 'updated'
        Send-OrbitPostInstallCheckIn -Version $Current
        foreach ($k in @('failed_version', 'failures', 'next_try_at')) { $State.Remove($k) }
        $State['last_update_at'] = Get-NowIso
        $State.Remove('pending')
        Save-UpdState $State
        if ($pStart -and -not $script:UpdaterTestFolders) { Invoke-OrbitUpdaterRelaunch -SinceUtc $pStart }
        return 'settled'
    }
    if (-not $p['reported']) {
        Send-OrbitReport -Version $Current -Target $pv -Status 'failed' -ErrorText "install of $pv was interrupted"
        $p['reported'] = $true
    }
    $doctor = Test-Path -LiteralPath (Join-Path $ProgramDir 'doctor\Orbit-Doctor.ps1')
    $age = if ($pStart) { ($NowUtc - $pStart).TotalHours } else { 99 }
    if ($doctor -and $age -ge 0 -and $age -lt $script:PendingDoctorHours) {
        $State['pending'] = $p
        Save-UpdState $State
        Write-UpdLog "install of $pv was cut off (installed now $Current); Orbit Doctor finishes it or rolls it back from the local copy" 'WARN'
        return 'waiting_doctor'
    }
    $State.Remove('pending')
    Save-UpdState $State
    return 'settled'
}

# ---------------------------------------------------------------- main
function Invoke-OrbitUpdate {
    if (-not (Test-Path -LiteralPath $DataDir)) { Write-Host "No Orbit data folder ($DataDir); nothing to do."; return 0 }

    # One run at a time. A lock file in the admin-only data folder (a named mutex could be squatted by any user).
    $lockPath = Join-Path $DataDir 'update.lock'
    try { $lock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None') }
    catch { Write-UpdLog 'another update run is in progress; skipped'; return 0 }
    try {
        $installedFile = Join-Path $DataDir 'installed.json'
        if (-not (Test-Path -LiteralPath $installedFile)) { Write-UpdLog "no installed.json; auto-update is off" 'WARN'; return 0 }
        $script:Installed = [IO.File]::ReadAllText($installedFile) | ConvertFrom-Json
        $script:DeviceKey = [string](Get-Prop $script:Installed 'device_key')
        if (-not $script:DeviceKey) {
            $meta = [string](Get-Prop $script:Installed 'host_metadata')
            if ($meta -match '(^|;)key=([^;]+)') { $script:DeviceKey = $Matches[2] }
        }
        $base = [string](Get-Prop $script:Installed 'dashboard')
        if ($base -notmatch '^https://[A-Za-z0-9.-]+(:\d{1,5})?$') { Write-UpdLog "installed.json: bad dashboard address '$base'" 'ERROR'; return 1 }
        if (-not $script:DeviceKey) { Write-UpdLog 'installed.json has no device_key; auto-update is off' 'WARN'; return 0 }
        $script:BaseUrl = $base
        # Lab bug L10: installed with another PC's key = a copy of that PC's disk image: its own identity first.
        try { [void](Invoke-OrbitUpdaterCopyCheck) } catch { Write-UpdLog "copy check failed: $($_.Exception.Message)" 'WARN' }
        # The session helpers' update check needs the dashboard and this PC's key (agent 0.3.1).
        if (-not $IdentityCheck) { Update-OrbitHelperFiles -Dashboard $script:BaseUrl -DeviceKey $script:DeviceKey }
        # Agent 0.7.3: Orbit Doctor's task is put back when it is gone or disabled (also when Orbit can't be reached).
        if (-not $IdentityCheck -and -not $VerifyOnly -and -not $script:UpdaterTestFolders -and (Get-Command Repair-OrbitDoctorTask -ErrorAction SilentlyContinue)) {
            $dt = Repair-OrbitDoctorTask -ProgramDir $ProgramDir
            if ($dt -notin @('ok', 'no_doctor')) { Write-UpdLog "Orbit Doctor task: $dt" $(if ($dt -eq 'failed') { 'WARN' } else { 'INFO' }) }
        }

        $caPath = Join-Path $ProgramDir 'orbit-root-ca.crt'
        if (-not (Test-Path -LiteralPath $caPath)) { Write-UpdLog "no pinned Orbit root CA ($caPath); auto-update is off" 'WARN'; return 0 }
        $ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $caPath
        $pin = [string](Get-Prop $script:Installed 'ca_thumbprint')
        if ($pin -and $pin -ne $ca.Thumbprint) { Write-UpdLog "pinned CA file does not match installed.json ($pin)" 'ERROR'; return 1 }
        $pubPath = Join-Path $ProgramDir 'update-pubkey.txt'
        if (-not (Test-Path -LiteralPath $pubPath)) { Write-UpdLog "no update public key ($pubPath); auto-update is off" 'WARN'; return 0 }
        $key = Read-OrbitPublicKey $pubPath

        if (-not (Read-OrbitUpdateId)) { Write-UpdLog 'update-id.txt is damaged' 'ERROR'; return 1 }

        Import-OrbitType -Name 'OrbitAgent.UpdateHttp' -Source $script:HelperSource
        [OrbitAgent.UpdateHttp]::PinnedCa = $ca
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

        $state = Read-UpdState
        $nowUtc = [datetime]::UtcNow
        $current = Get-InstalledVersion

        # An install that went on after the last run (its own task, agent 0.7.3) or was cut off (reboot, killed task):
        # settle it first (Get-OrbitPendingAction).
        $installHold = $null
        if ($state['pending']) {
            $act = Invoke-OrbitPendingSettle -State $state -Current $current -NowUtc $nowUtc
            if ($act -eq 'running') { return 0 }
            if ($act -eq 'waiting_doctor') { $installHold = [string](ConvertTo-OrbitStateTable $state['pending'])['version'] }
        }
        $retryAt = ConvertTo-OrbitUtc $state['server_retry_at']
        if ($retryAt -and $nowUtc -lt $retryAt) { Write-UpdLog "server asked to wait until $($retryAt.ToString('u'))"; return 0 }

        if (-not $NoJitter -and -not $IdentityCheck) { Start-Sleep -Seconds (Get-Random -Minimum 0 -Maximum 300) }
        # Request 123: a hung WMI provider would stall this run (and every Orbit check on the PC); reset it first.
        # Never in test runs: a test on the dev PC must not stop its real WMI provider.
        if (-not $IdentityCheck -and -not $VerifyOnly -and -not $script:UpdaterTestFolders) {
            [void](Invoke-OrbitWmiCheck -State $state -NowUtc ([datetime]::UtcNow))
        }

        $q = ('/api/agent/update-check?device_key={0}&version={1}' -f [uri]::EscapeDataString($script:DeviceKey), $current) + (Get-OrbitCheckInExtras)
        $r = Invoke-OrbitCall -Method GET -Path $q -TimeoutSec 30
        if (-not $r.Error -and $r.Status -eq 409 -and (Get-OrbitErrorCode $r) -eq 'identity_in_use') {
            # L10: this PC's update identity belongs to another device (a copied disk image whose key check could not
            # tell, e.g. an older installer was run on the copy). Make this PC's own identity, then ask once more.
            Write-UpdLog 'the server says this PC''s update identity belongs to another PC (a copy of its disk image)' 'WARN'
            $healed = $false
            try { $healed = Invoke-OrbitUpdaterCopyCheck -ServerRefused } catch { Write-UpdLog "copy repair failed: $($_.Exception.Message)" 'ERROR' }
            if (-not $healed -or -not (Read-OrbitUpdateId)) { return 1 }
            $q = ('/api/agent/update-check?device_key={0}&version={1}' -f [uri]::EscapeDataString($script:DeviceKey), $current) + (Get-OrbitCheckInExtras)
            $r = Invoke-OrbitCall -Method GET -Path $q -TimeoutSec 30
        }
        if ($r.Error) { Write-UpdLog "update check failed: $($r.Error)" 'WARN'; return 1 }
        if ($r.Status -eq 429) {
            $wait = 600; [void][int]::TryParse([string]$r.RetryAfter, [ref]$wait)
            $state['server_retry_at'] = [datetime]::UtcNow.AddSeconds([Math]::Min([Math]::Max($wait, 60), 86400)).ToString('o')
            Save-UpdState $state
            Write-UpdLog "server is busy (429); next check after $wait s" 'WARN'; return 0
        }
        if ($r.Status -eq 403) { Write-UpdLog 'the server refused this PC''s update identity; a super admin can reset it on the Agent updates page' 'ERROR'; return 1 }
        if ($r.Status -ne 200) { Write-UpdLog "update check failed: HTTP $($r.Status)" 'WARN'; return 1 }
        $offer = ConvertFrom-OrbitJsonBytes $r.Body
        $state['last_check_at'] = Get-NowIso
        $state.Remove('server_retry_at')
        if ($IdentityCheck) {
            if ((Get-Prop $offer 'reason') -eq 'unknown_device') { Write-UpdLog 'identity check: Orbit does not know this PC yet (it appears after its first Zabbix report)' }
            else { Write-UpdLog 'identity check: Orbit accepts this PC''s identity' }
            Save-UpdState $state
            return 0
        }
        # Agent watchdog: restart the Zabbix agent if the server says its data went stale (runs even when there
        # is no update to install).
        [void](Invoke-OrbitZabbixWatchdog -State $state -Stale ([bool](Get-Prop $offer 'zabbix_stale')) -NowUtc ([datetime]::UtcNow))
        # Request 123: restart a stuck Orbit Remote when the server says it has not been connected for 15+ minutes.
        if (-not $VerifyOnly) { [void](Invoke-OrbitHeal -State $state -Parts @(Get-Prop $offer 'heal') -NowUtc ([datetime]::UtcNow)) }
        # "Repair remote control" (T7): an admin asked this PC to reinstall its MeshCentral agent. Before an
        # update, and never in -VerifyOnly; a failure never stops the update check.
        $repair = Get-Prop $offer 'mesh_repair'
        if ($repair -and -not $VerifyOnly) {
            try { [void](Invoke-OrbitMeshRepair -Offer $repair -State $state -Key $key) } catch { Write-UpdLog "remote-control repair: $($_.Exception.Message)" 'WARN' }
        }
        # ---- T12: the service watchdog (after a repair, so a reinstalled MeshCentral agent gets its Orbit name again) ----
        if (-not $VerifyOnly -and -not $script:UpdaterTestFolders) { Invoke-OrbitUpdaterWatchdog }
        # ---- end T12 ----
        if (-not (Get-Prop $offer 'update')) {
            Write-UpdLog ("no update (installed {0}, {1})" -f $current, (Get-Prop $offer 'reason'))
            # Agent 0.7.3: the installed version's verified copy for Orbit Doctor, when the cache has none.
            if (-not $VerifyOnly) { [void](Update-OrbitInstalledCache -State $state -Version $current -Key $key) }
            Save-UpdState $state
            return 0
        }

        $target = [string](Get-Prop $offer 'version')
        $kind = [string](Get-Prop $offer 'kind')
        if (-not (Test-OrbitVersionText $target)) { throw "server offered a bad version '$target'" }
        if ($installHold) { Write-UpdLog "update to $target offered, but the cut-off install of $installHold waits for Orbit Doctor; no new install now"; Save-UpdState $state; return 0 }
        $cmp = Compare-OrbitVersion $target $current
        if ($cmp -eq 0) { Write-UpdLog "server offered the installed version $target; nothing to do"; Save-UpdState $state; return 0 }
        if ($cmp -lt 0 -and $kind -ne 'rollback') { Write-UpdLog "refused: $target is older than $current and the offer is not a rollback" 'WARN'; Save-UpdState $state; return 0 }

        # Back off when the same version failed before.
        if ([string]$state['failed_version'] -eq $target) {
            $next = ConvertTo-OrbitUtc $state['next_try_at']
            if ($next -and $nowUtc -lt $next) { Write-UpdLog "$target failed before; next try after $($next.ToString('u'))"; Save-UpdState $state; return 0 }
        }

        $urls = @{}
        foreach ($n in @('manifest_url', 'signature_url', 'package_url', 'rollback_url', 'rollback_signature_url')) {
            $u = [string](Get-Prop $offer $n)
            if ($u -and -not (Test-OrbitFileUrl $u $target)) { throw "server gave an unexpected download address: $u" }
            $urls[$n] = $u
        }
        foreach ($n in @('manifest_url', 'signature_url', 'package_url')) { if (-not $urls[$n]) { throw "offer has no $n" } }

        $stage = Join-Path $script:StageRoot $target
        $status = 'failed'
        $keepStage = $false
        try {
            Write-UpdLog "update offered: $current -> $target ($kind)"
            # ---- verify: signature, manifest, rollback, package hash, every file
            $status = 'rejected'
            $manifestBytes = Get-OrbitFile $urls['manifest_url'] $script:MaxManifestBytes
            $sigBytes = Get-OrbitFile $urls['signature_url'] $script:MaxSigBytes
            if (-not (Test-OrbitSignature -Data $manifestBytes -SigBytes $sigBytes -Key $key)) { throw 'manifest signature is not valid for the Orbit update key' }
            $manifest = ConvertFrom-OrbitJsonBytes $manifestBytes
            $fileMap = Test-OrbitManifest -Manifest $manifest -Version $target -CurrentVersion $current
            if ($cmp -lt 0) {
                if (-not $urls['rollback_url'] -or -not $urls['rollback_signature_url']) { throw 'rollback offer without a rollback authorization' }
                $rbBytes = Get-OrbitFile $urls['rollback_url'] 64KB
                $rbSig = Get-OrbitFile $urls['rollback_signature_url'] $script:MaxSigBytes
                if (-not (Test-OrbitSignature -Data $rbBytes -SigBytes $rbSig -Key $key)) { throw 'rollback signature is not valid for the Orbit update key' }
                Test-OrbitRollback -Doc (ConvertFrom-OrbitJsonBytes $rbBytes) -Version $target -ManifestSha256 (Get-Sha256Hex $manifestBytes) -NowUtc ([datetime]::UtcNow)
            }
            $status = 'failed'
            $zipBytes = Get-OrbitFile $urls['package_url'] $script:MaxPackageBytes -TimeoutSec 300
            $status = 'rejected'
            if ($zipBytes.Length -ne [long](Get-Prop $manifest 'package_size')) { throw 'package size does not match the signed manifest' }
            if ((Get-Sha256Hex $zipBytes) -ne [string](Get-Prop $manifest 'package_sha256')) { throw 'package SHA-256 does not match the signed manifest' }
            if (-not (Test-Path -LiteralPath $script:StageRoot)) { New-Item -ItemType Directory -Path $script:StageRoot -Force | Out-Null }
            $zipPath = Join-Path $script:StageRoot "orbit-agent-$target.zip"
            [IO.File]::WriteAllBytes($zipPath, $zipBytes)
            Expand-OrbitPackage -ZipPath $zipPath -Dest $stage -FileMap $fileMap
            Remove-Item -LiteralPath $zipPath -Force
            $vText = ([IO.File]::ReadAllText((Join-Path $stage 'VERSION'))).Trim()
            if ($vText -ne $target) { throw "VERSION in the package says '$vText', not $target" }
            Write-UpdLog "verified $target (signature key $($key.KeyId), $($fileMap.Count) files)"
            $status = 'failed'
            # Agent 0.7.3: the verified release stays in the local cache (with the installed version's) for Orbit Doctor.
            try { Save-OrbitReleaseCache -Version $target -ManifestBytes $manifestBytes -SigBytes $sigBytes -ZipBytes $zipBytes -Keep @($current) }
            catch { Write-UpdLog "local copy of $target not kept: $($_.Exception.Message)" 'WARN' }

            if ($VerifyOnly) { Write-UpdLog "-VerifyOnly: $target verified and staged in $stage; not installed"; Save-UpdState $state; return 0 }

            # ---- install with the package's own installer, in its own one-time task (agent 0.7.3)
            $state['pending'] = @{ version = $target; from = $current; started_at = (Get-NowIso) }
            Save-UpdState $state
            Send-OrbitReport -Version $current -Target $target -Status 'started'
            $installStartedUtc = [datetime]::UtcNow   # helpers / tray icons started before this run the old files
            $run = Invoke-OrbitInstallRun -Stage $stage -StartedUtc $installStartedUtc
            if (-not $run.Done) {
                # It goes on in "\Orbit\Orbit Install" (60 minutes at most); the next run reports it (Invoke-OrbitPendingSettle).
                $keepStage = $true
                Write-UpdLog "Install-Orbit.ps1 -Upgrade of $target still runs in its own task (60 minutes at most); the next check reports the result"
                return 0
            }
            $code = $run.Code
            $now = Get-InstalledVersion
            $state.Remove('pending')
            if ($code -ne 0 -or $now -ne $target) { throw ("Install-Orbit.ps1 -Upgrade exited with {0} (installed now {1}): {2}" -f $code, $now, (Get-InstallError)) }
            Write-UpdLog "updated $current -> $target"
            Send-OrbitReport -Version $target -Target $target -Status 'updated'
            Send-OrbitPostInstallCheckIn -Version $target
            foreach ($k in @('failed_version', 'failures', 'next_try_at')) { $state.Remove($k) }
            $state['last_update_at'] = Get-NowIso
            Save-UpdState $state
            Invoke-OrbitUpdaterRelaunch -SinceUtc $installStartedUtc
            return 0
        } catch {
            $msg = $_.Exception.Message
            $failures = 1
            if ([string]$state['failed_version'] -eq $target) { $failures = [int]$state['failures'] + 1 }
            $waitMin = [Math]::Min(1440, 15 * [Math]::Pow(2, [Math]::Min(10, $failures - 1)))
            $state['failed_version'] = $target
            $state['failures'] = $failures
            $state['next_try_at'] = [datetime]::UtcNow.AddMinutes($waitMin).ToString('o')
            Save-UpdState $state
            Write-UpdLog ("{0} {1}: {2} (try {3}; next after {4} min)" -f $(if ($status -eq 'rejected') { 'REJECTED' } else { 'failed' }), $target, $msg, $failures, $waitMin) 'ERROR'
            Send-OrbitReport -Version (Get-InstalledVersion) -Target $target -Status $status -ErrorText $msg
            return 1
        } finally {
            # Keep nothing that did not pass, and nothing once installed (an install still running in its task keeps its
            # staged files; the local cache keeps the verified release itself).
            if (Test-Path -LiteralPath $script:StageRoot) {
                Get-ChildItem -LiteralPath $script:StageRoot -Force -ErrorAction SilentlyContinue |
                    Where-Object { -not ($VerifyOnly -and $status -ne 'rejected' -and $_.FullName -eq $stage) -and -not ($keepStage -and $_.FullName -eq $stage) } |
                    ForEach-Object { try { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction Stop } catch { } }
            }
        }
    } catch {
        Write-UpdLog ("updater error: {0} (line {1})" -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber) 'ERROR'
        return 1
    } finally {
        $lock.Dispose()
    }
}

# Dot-sourced (tests): define the functions only.
if ($MyInvocation.InvocationName -eq '.') { return }
$code = @(Invoke-OrbitUpdate)
exit ([int]$code[-1])
