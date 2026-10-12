#Requires -Version 5.1
<#
.SYNOPSIS
    Checks, from the PC you run it on, whether a firewall's HTTPS admin address is reachable and ready for Orbit.
    Windows PowerShell 5.1, no admin, nothing to install. Read-only: it changes nothing anywhere.

.DESCRIPTION
    Run it on the Orbit server (192.168.5.67), because that is the address the firewall will see.
    Steps:
      1. Ping.            (A firewall may block ping on purpose; that alone is not a failure.)
      2. TCP port         (default 443).
      3. TLS handshake    and the certificate's SHA-256 fingerprint. With -Fingerprint it is compared (colons and
                          upper/lower case do not matter).
      4. -Api (optional)  asks for the REST API token (typed hidden, never printed, never saved) and calls
                          GET /api/v2/monitor/system/status. Answers in plain words: 200 works, 401 bad token,
                          403 trusted host / profile, or timeout.
    The last line is one VERDICT saying who must fix what. Exit code 0 only when everything asked for passed.

.PARAMETER Address
    The firewall's management IP or name, e.g. 192.168.22.200 or 192.168.5.1.
.PARAMETER Port
    HTTPS admin port. Default 443 (FortiGate: "get system global | grep admin-sport").
.PARAMETER Fingerprint
    Expected certificate SHA-256, any format (AA:BB:.. or aabb.. or with spaces).
.PARAMETER Api
    Also test the REST API with a token you type in.
.PARAMETER SelfTest
    Offline check of the script's own logic (no network). Exit code 0 when all pass.

.EXAMPLE
    .\Test-OrbitFirewall.ps1 -Address 192.168.5.1
.EXAMPLE
    .\Test-OrbitFirewall.ps1 -Address 192.168.22.200 -Fingerprint "AB:CD:..." -Api
#>
[CmdletBinding()]
param(
    [string]$Address,
    [ValidateRange(1, 65535)][int]$Port = 443,
    [string]$Fingerprint,
    [switch]$Api,
    [switch]$SelfTest,
    [int]$TimeoutSeconds = 6
)

$ErrorActionPreference = 'Stop'

# ---------- pure helpers (also used by -SelfTest) ----------

function ConvertTo-PlainFingerprint([string]$Text) {
    if ([string]::IsNullOrWhiteSpace($Text)) { return '' }
    return (($Text -replace '[^0-9A-Fa-f]', '').ToUpperInvariant())
}

function Format-Fingerprint([string]$Plain) {
    return ((($Plain -split '(?<=\G.{2})(?=.)') -join ':'))
}

# Plain-words meaning of an API HTTP result. $Code is the HTTP status, or 0 for "no answer".
function Get-ApiMeaning([int]$Code, [string]$Detail = '') {
    switch ($Code) {
        200 { return 'API works: the token is valid and this PC is an allowed trusted host.' }
        401 { return 'Bad token: the firewall refused the API key (typed wrong, expired, or a new key was generated).' }
        403 { return 'Refused (403): this PC is not in the API admin''s trusted hosts, or the admin''s profile cannot read system status.' }
        404 { return 'Not found (404): this is not a FortiOS 7.x REST API (wrong device or wrong port).' }
        0   { return ('No answer from the API' + $(if ($Detail) { ': ' + $Detail } else { '' }) + '.') }
        default { return "Unexpected HTTP $Code from the API." }
    }
}

# One verdict line from the collected results. $S keys: PingOk, TcpOk, TlsOk, FpChecked, FpOk, ApiChecked, ApiCode.
function Get-Verdict($S) {
    if (-not $S.TcpOk) {
        if (-not $S.PingOk) {
            return 'FIREWALL / NETWORK TEAM: this PC cannot reach the firewall at all (no ping, no TCP). Add the route and the firewall policy, or use the 192.168.5.x management address (docs/setup/fortigate-orbit-access.md, option A or B).'
        }
        return 'FIREWALL TEAM: the address answers ping but the HTTPS port is closed to this PC. Add https to the interface''s allowaccess (and check the admin port), see docs/setup/fortigate-orbit-access.md.'
    }
    if (-not $S.TlsOk) {
        return 'FIREWALL TEAM: the port is open but there is no HTTPS answer. Check the admin port number and that it is the HTTPS admin port, not another service.'
    }
    if ($S.FpChecked -and -not $S.FpOk) {
        return 'ORBIT ADMIN: the certificate is not the expected one. Wrong device, or the firewall has a new certificate: compare with the firewall team and copy the new fingerprint.'
    }
    if ($S.ApiChecked) {
        switch ([int]$S.ApiCode) {
            200 { return 'ALL GOOD: reachable, HTTPS answers, and the API token works. Orbit can use this firewall.' }
            401 { return 'FIREWALL TEAM: network is fine, but the API token is wrong. Generate a new key (execute api-user generate-key) and send it to the Orbit admin.' }
            403 { return 'FIREWALL TEAM: network is fine, but the API admin refuses this PC. Set trusthost to 192.168.5.67/32 and check the admin profile.' }
            0   { return 'FIREWALL TEAM: HTTPS opens but the API call timed out. Check the admin''s trusted host and any policy that drops the reply.' }
            default { return "FIREWALL TEAM: network is fine, but the API answered HTTP $($S.ApiCode). See docs/setup/fortigate-orbit-access.md." }
        }
    }
    return 'OK so far: reachable and HTTPS answers. Run again with -Api to test the token.'
}

# ---------- self test ----------

if ($SelfTest) {
    $script:fail = 0
    function Check([string]$Name, $Got, $Want) {
        $ok = ($Got -eq $Want)
        if (-not $ok) { $script:fail++ }
        Write-Host ("{0}  {1}" -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $Name) -ForegroundColor $(if ($ok) { 'Green' } else { 'Red' })
        if (-not $ok) { Write-Host "      got: $Got  want: $Want" -ForegroundColor Red }
    }
    Check 'fingerprint colons/case'  (ConvertTo-PlainFingerprint 'ab:CD:ef:01') 'ABCDEF01'
    Check 'fingerprint spaces'       (ConvertTo-PlainFingerprint ' ab cd ef 01 ') 'ABCDEF01'
    Check 'fingerprint empty'        (ConvertTo-PlainFingerprint '') ''
    Check 'fingerprint format'       (Format-Fingerprint 'ABCDEF01') 'AB:CD:EF:01'
    Check 'api 200 text'  ((Get-ApiMeaning 200) -like 'API works*') $true
    Check 'api 401 text'  ((Get-ApiMeaning 401) -like 'Bad token*') $true
    Check 'api 403 text'  ((Get-ApiMeaning 403) -like 'Refused (403)*') $true
    Check 'api timeout'   ((Get-ApiMeaning 0 'timed out') -like 'No answer*timed out.') $true
    $base = @{ PingOk = $true; TcpOk = $true; TlsOk = $true; FpChecked = $false; FpOk = $false; ApiChecked = $false; ApiCode = 0 }
    function With($o) { $c = $base.Clone(); foreach ($k in $o.Keys) { $c[$k] = $o[$k] }; return $c }
    Check 'verdict no route'   ((Get-Verdict (With @{ PingOk = $false; TcpOk = $false; TlsOk = $false })) -like '*cannot reach the firewall at all*') $true
    Check 'verdict port shut'  ((Get-Verdict (With @{ TcpOk = $false; TlsOk = $false })) -like '*HTTPS port is closed*') $true
    Check 'verdict no tls'     ((Get-Verdict (With @{ TlsOk = $false })) -like '*no HTTPS answer*') $true
    Check 'verdict fp wrong'   ((Get-Verdict (With @{ FpChecked = $true; FpOk = $false })) -like 'ORBIT ADMIN*') $true
    Check 'verdict api 200'    ((Get-Verdict (With @{ ApiChecked = $true; ApiCode = 200 })) -like 'ALL GOOD*') $true
    Check 'verdict api 401'    ((Get-Verdict (With @{ ApiChecked = $true; ApiCode = 401 })) -like '*token is wrong*') $true
    Check 'verdict api 403'    ((Get-Verdict (With @{ ApiChecked = $true; ApiCode = 403 })) -like '*refuses this PC*') $true
    Check 'verdict api timeout' ((Get-Verdict (With @{ ApiChecked = $true; ApiCode = 0 })) -like '*timed out*') $true
    Check 'verdict ping blocked but ok' ((Get-Verdict (With @{ PingOk = $false })) -like 'OK so far*') $true
    if ($script:fail -eq 0) { Write-Host 'Self-test: all passed.' -ForegroundColor Green; exit 0 }
    Write-Host "Self-test: $($script:fail) failed." -ForegroundColor Red; exit 1
}

# ---------- live checks ----------

if ([string]::IsNullOrWhiteSpace($Address)) {
    Write-Host 'Give the firewall address, e.g.  .\Test-OrbitFirewall.ps1 -Address 192.168.5.1' -ForegroundColor Yellow
    exit 2
}

# Accept the firewall's self-signed certificate for the handshake (we compare the fingerprint ourselves).
if (-not ('OrbitFwTrust' -as [type])) {
    Add-Type -TypeDefinition @'
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
public static class OrbitFwTrust {
    public static bool Any(object s, X509Certificate c, X509Chain ch, SslPolicyErrors e) { return true; }
    public static RemoteCertificateValidationCallback Callback() { return new RemoteCertificateValidationCallback(Any); }
}
'@
}
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch { }

$S = @{ PingOk = $false; TcpOk = $false; TlsOk = $false; FpChecked = $false; FpOk = $false; ApiChecked = $false; ApiCode = 0 }
function Say([string]$Tag, [string]$Text, [bool]$Ok) {
    Write-Host ("{0,-5} {1}" -f $Tag, $Text) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

Write-Host "Orbit firewall check: $Address port $Port (from $env:COMPUTERNAME)"

# 1. ping
try {
    $p = New-Object Net.NetworkInformation.Ping
    $r = $p.Send($Address, $TimeoutSeconds * 1000)
    $S.PingOk = ($r.Status -eq 'Success')
    if ($S.PingOk) { Say 'PING' "answers ($($r.RoundtripTime) ms)" $true }
    else { Say 'PING' "no answer ($($r.Status)). Some firewalls block ping on purpose; the TCP test decides." $false }
} catch { Say 'PING' "failed: $($_.Exception.InnerException.Message)" $false }

# 2. TCP
$client = New-Object Net.Sockets.TcpClient
try {
    $iar = $client.BeginConnect($Address, $Port, $null, $null)
    if ($iar.AsyncWaitHandle.WaitOne($TimeoutSeconds * 1000) -and $client.Connected) {
        $client.EndConnect($iar); $S.TcpOk = $true
        Say 'TCP' "port $Port is open" $true
    } else { Say 'TCP' "port $Port did not answer in $TimeoutSeconds s (blocked or no route)" $false }
} catch { Say 'TCP' "port $Port refused or unreachable: $($_.Exception.Message)" $false }

# 3. TLS + fingerprint
$seen = ''
if ($S.TcpOk) {
    try {
        $ssl = New-Object Net.Security.SslStream($client.GetStream(), $false, [OrbitFwTrust]::Callback())
        $ssl.ReadTimeout = $TimeoutSeconds * 1000; $ssl.WriteTimeout = $TimeoutSeconds * 1000
        $ssl.AuthenticateAsClient($Address)
        $cert = New-Object Security.Cryptography.X509Certificates.X509Certificate2($ssl.RemoteCertificate)
        $sha = [Security.Cryptography.SHA256]::Create()
        $seen = ($sha.ComputeHash($cert.RawData) | ForEach-Object { $_.ToString('X2') }) -join ''
        $S.TlsOk = $true
        Say 'TLS' "handshake OK ($($ssl.SslProtocol)), subject: $($cert.Subject)" $true
        Write-Host "      certificate SHA-256: $(Format-Fingerprint $seen)"
        if ($Fingerprint) {
            $S.FpChecked = $true
            $S.FpOk = ((ConvertTo-PlainFingerprint $Fingerprint) -eq $seen)
            if ($S.FpOk) { Say 'CERT' 'matches the fingerprint you gave' $true }
            else { Say 'CERT' 'does NOT match the fingerprint you gave' $false }
        }
        $ssl.Dispose()
    } catch { Say 'TLS' "handshake failed: $($_.Exception.Message)" $false }
}
$client.Close()

# 4. API (optional)
if ($Api -and $S.TlsOk) {
    $S.ApiChecked = $true
    $secure = Read-Host -Prompt 'REST API token (typed hidden, not shown, not saved)' -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    $token = $null
    try {
        $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
        $uri = "https://${Address}:${Port}/api/v2/monitor/system/status"
        $req = [Net.HttpWebRequest]::Create($uri)
        $req.Method = 'GET'
        $req.Timeout = $TimeoutSeconds * 1000
        $req.ServerCertificateValidationCallback = [OrbitFwTrust]::Callback()
        $req.Headers.Add('Authorization', "Bearer $token")
        $detail = ''
        try {
            $resp = $req.GetResponse(); $S.ApiCode = [int]$resp.StatusCode
            if ($S.ApiCode -eq 200) {
                $text = (New-Object IO.StreamReader($resp.GetResponseStream())).ReadToEnd()
                try { $j = $text | ConvertFrom-Json; $detail = "$($j.results.model_name) $($j.version)".Trim() } catch { }
            }
            $resp.Close()
        } catch [Net.WebException] {
            if ($_.Exception.Response) { $S.ApiCode = [int]$_.Exception.Response.StatusCode; $_.Exception.Response.Close() }
            else { $S.ApiCode = 0; $detail = $_.Exception.Status.ToString() }
        }
        $msg = Get-ApiMeaning $S.ApiCode $detail
        if ($detail -and $S.ApiCode -eq 200) { $msg += " ($detail)" }
        Say 'API' $msg ($S.ApiCode -eq 200)
    } finally {
        $token = $null
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
} elseif ($Api) {
    Write-Host 'API   skipped: no HTTPS answer to talk to.' -ForegroundColor Yellow
}

$verdict = Get-Verdict $S
$good = $verdict -like 'ALL GOOD*' -or $verdict -like 'OK so far*'
Write-Host ''
Write-Host "VERDICT: $verdict" -ForegroundColor $(if ($good) { 'Green' } else { 'Red' })
if ($good) { exit 0 } else { exit 1 }
