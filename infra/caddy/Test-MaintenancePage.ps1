#Requires -Version 5.1
<#
.SYNOPSIS
    Checks what users see while the Orbit backend restarts (a deploy), with a real Caddy on this PC and a stand-in
    backend that is stopped and started. Changes nothing on the Orbit VM; no admin needed.

.DESCRIPTION
    Uses the real Caddyfile on free local ports (443 here belongs to IIS), once with MESH_TLS_MODE=internal and once
    with MESH_TLS_MODE=file (the live setting; needs -CertPython for a throw-away certificate).
    With the backend stand-in STOPPED:
      - office: "/" and other page paths give 503 with the "Orbit is being updated" page (and its own CSP);
      - office: /api/devices and /api/health give 503 JSON {"status":"updating",...} with Retry-After: 30;
      - outside door (8444, a PROXY line first as the door guard sends it): /api/health and Orbit Setup's calls give
        the same 503 JSON; the dashboard path is still 403;
      - the door's inside end (8445, PROXY line): the agent paths (/api/agent/...) give the 503 JSON; "/" is still 403.
    With the backend stand-in RUNNING: everything is normal again (200 from the backend, the dashboard page is served).
    Prints PASS/FAIL lines; exit code 0 when everything passed.
    Caddy: -CaddyExe, else C:\Users\<you>\tools\caddy\caddy.exe. Without Caddy the test says so and exits 0 (skipped).
    The door's CA certificate (a throw-away one) needs a Python with the cryptography package (-CertPython, default the
    repo's backend\.venv); without it the test is skipped. curl 8.2 or newer (--haproxy-clientip).

.EXAMPLE
    .\infra\caddy\Test-MaintenancePage.ps1
#>
[CmdletBinding()]
param(
    [string]$CaddyExe = (Join-Path $env:USERPROFILE 'tools\caddy\caddy.exe'),
    [string]$Python = 'python',
    [string]$CertPython
)

$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$Caddyfile = Join-Path $Here 'Caddyfile'
$script:Results = New-Object System.Collections.Generic.List[object]
function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Name = $Name; Ok = $Ok; Detail = $Detail })
    $tag = if ($Ok) { 'PASS' } else { 'FAIL' }
    Write-Host ("{0}  {1}  {2}" -f $tag, $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

if (-not (Test-Path -LiteralPath $CaddyExe)) {
    Write-Host "SKIPPED: Caddy not found ($CaddyExe). Get the official Windows build to run this test." -ForegroundColor Yellow
    exit 0
}
if (-not $CertPython) {
    $venvPy = Join-Path (Split-Path -Parent (Split-Path -Parent $Here)) 'backend\.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venvPy) { $CertPython = $venvPy }
}

function Get-FreePort {
    $l = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    $l.Start(); $p = $l.LocalEndpoint.Port; $l.Stop(); return $p
}

$Root = Join-Path $env:TEMP ("orbit-maint-test-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$procs = @()
$oldEnv = @{}
$backend = $null

function Start-Backend([int]$Port) {
    $stub = @'
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class H(BaseHTTPRequestHandler):
    def _answer(self):
        body = f"BACKEND {self.command} {self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer
    def log_message(self, *a):
        pass
s = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H)
print("ready", flush=True)
s.serve_forever()
'@
    $file = Join-Path $Root 'backend.py'
    [IO.File]::WriteAllText($file, $stub, (New-Object Text.UTF8Encoding($false)))
    $psi = New-Object Diagnostics.ProcessStartInfo($Python, ('"{0}" {1}' -f $file, $Port))
    $psi.UseShellExecute = $false; $psi.RedirectStandardOutput = $true; $psi.CreateNoWindow = $true
    $p = [Diagnostics.Process]::Start($psi)
    if ($p.StandardOutput.ReadLine() -ne 'ready') { throw 'the backend stand-in did not start' }
    return $p
}

function Invoke-Req([string]$Name, [int]$Port, [string]$Path, [string]$Method = 'GET', [switch]$Proxy) {
    # -Proxy: a PROXY protocol line first, as the door guard (8444) and the tunnel (8445) send it.
    $cargs = @('-sk', '-i', '--max-time', '10', '-X', $Method, '--resolve', "${Name}:${Port}:127.0.0.1")
    if ($Proxy) { $cargs += @('--haproxy-clientip', '203.0.113.9') }
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $out = @(& curl.exe @cargs "https://${Name}:$Port$Path" 2>$null)
    } finally { $ErrorActionPreference = $old }
    $text = $out -join "`n"
    $code = if ($text -match '^HTTP/\S+ (\d+)') { $Matches[1] } else { '000' }
    $parts = $text -split "`r?`n`r?`n", 2
    return [pscustomobject]@{ Code = $code; Headers = $parts[0]; Body = $(if ($parts.Count -gt 1) { $parts[1] } else { '' }) }
}

function Test-Mode([string]$Mode, [string]$CertDir) {
    $label = "MESH_TLS_MODE=$Mode"
    [Environment]::SetEnvironmentVariable('MESH_TLS_MODE', $Mode, 'Process')
    $pBackend = Get-FreePort; $pOffice = Get-FreePort; $pOutside = Get-FreePort; $pInside = Get-FreePort; $pHttp = Get-FreePort
    $ui = Join-Path $Root "ui-$Mode"; New-Item -ItemType Directory -Path $ui | Out-Null
    [IO.File]::WriteAllText((Join-Path $ui 'index.html'), '<html>ORBIT-DASHBOARD</html>')
    $text = [IO.File]::ReadAllText($Caddyfile)
    $orig = $text
    $text = $text.Replace("`tskip_install_trust", "`tskip_install_trust`n`tadmin off`n`thttps_port $pOffice`n`thttp_port $pHttp")
    $text = $text.Replace(':8444 {', ":$pOutside {").Replace(':8445 {', ":$pInside {")
    $text = $text.Replace('/etc/caddy/door/door-ca.crt', $script:DoorCa.Replace('\', '/')).Replace('/var/log/orbit-door/', ($Root.Replace('\', '/') + '/logs-' + $Mode + '/'))
    $text = $text.Replace('orbit-backend:8000', "127.0.0.1:$pBackend")
    $text = $text.Replace('root * /srv/orbit-ui', "root * `"$($ui.Replace('\', '/'))`"")
    if ($CertDir) { $text = $text.Replace('/etc/caddy/mesh-cert/', ($CertDir.Replace('\', '/') + '/')) }
    if ($text -eq $orig -or $text.Contains(':8444 {') -or $text.Contains(':8445 {') -or $text.Contains('orbit-backend:8000') -or $text.Contains('/etc/caddy/door/')) { throw 'the test could not adapt the Caddyfile (its layout changed?)' }
    $testFile = Join-Path $Root "Caddyfile.$Mode"
    [IO.File]::WriteAllText($testFile, $text, (New-Object Text.UTF8Encoding($false)))
    $cpsi = New-Object Diagnostics.ProcessStartInfo($CaddyExe, ('run --config "{0}" --adapter caddyfile' -f $testFile))
    $cpsi.UseShellExecute = $false; $cpsi.RedirectStandardError = $true; $cpsi.RedirectStandardOutput = $true; $cpsi.CreateNoWindow = $true
    foreach ($k in $script:envVars.Keys) { $cpsi.EnvironmentVariables[$k] = [Environment]::GetEnvironmentVariable($k, 'Process') }
    $caddy = [Diagnostics.Process]::Start($cpsi); $script:procs += $caddy
    $null = $caddy.StandardError.ReadToEndAsync(); $null = $caddy.StandardOutput.ReadToEndAsync()
    try {
        # Backend DOWN from the start: nothing listens on $pBackend. Wait until Caddy answers.
        $deadline = (Get-Date).AddSeconds(40)
        do { Start-Sleep -Milliseconds 500; $r = Invoke-Req 'orbit' $pOffice '/api/health' } until ($r.Code -eq '503' -or (Get-Date) -gt $deadline -or $caddy.HasExited)
        Add-Result "$label backend down: Caddy answers" ($r.Code -eq '503') "$($r.Code)"

        $r = Invoke-Req 'orbit' $pOffice '/'
        Add-Result "$label backend down: / is 503 with the updating page" ($r.Code -eq '503' -and $r.Body -match 'Orbit is being updated' -and $r.Body -match 'This page comes back by itself' -and $r.Body -match '/api/health' -and $r.Headers -match 'text/html') "$($r.Code)"
        $r = Invoke-Req 'orbit' $pOffice '/devices/5'
        Add-Result "$label backend down: /devices/5 is 503 with the page" ($r.Code -eq '503' -and $r.Body -match 'Orbit is being updated') "$($r.Code)"
        Add-Result "$label backend down: the page has Retry-After and its own CSP, and no external URL" ($r.Headers -match '(?im)^retry-after: 30' -and $r.Headers -match "(?im)^content-security-policy: .*script-src 'unsafe-inline'" -and $r.Body -notmatch 'https?://') ''
        Add-Result "$label backend down: the page keeps its braces (CSS and script intact)" ($r.Body -match ':root \{' -and $r.Body -match 'setInterval\(check, 5000\)' -and $r.Body -notmatch '\\\{') ''
        foreach ($p in '/api/devices', '/api/health', '/api/auth/me') {
            $r = Invoke-Req 'orbit' $pOffice $p
            $ok = $r.Code -eq '503' -and $r.Headers -match '(?im)^retry-after: 30' -and $r.Headers -match 'application/json' -and $r.Body.Trim() -eq '{"status":"updating","detail":"Orbit is being updated. Try again in a minute."}'
            Add-Result "$label backend down: office $p is 503 JSON with Retry-After 30" $ok "$($r.Code) $($r.Body.Trim())"
        }
        foreach ($p in '/api/health', '/api/setup/info?code=K7P4QXM2') {
            $r = Invoke-Req 'orbit' $pOutside $p -Proxy
            $ok = $r.Code -eq '503' -and $r.Headers -match '(?im)^retry-after: 30' -and $r.Body.Trim() -eq '{"status":"updating","detail":"Orbit is being updated. Try again in a minute."}'
            Add-Result "$label backend down: outside door $p is 503 JSON" $ok "$($r.Code) $($r.Body.Trim())"
        }
        foreach ($p in '/api/agent/update-check?key=x', '/api/health') {
            $r = Invoke-Req 'orbit' $pInside $p -Proxy
            $ok = $r.Code -eq '503' -and $r.Headers -match '(?im)^retry-after: 30' -and $r.Body.Trim() -eq '{"status":"updating","detail":"Orbit is being updated. Try again in a minute."}'
            Add-Result "$label backend down: the door's inside end $p is 503 JSON" $ok "$($r.Code) $($r.Body.Trim())"
        }
        $r = Invoke-Req 'orbit' $pOutside '/' -Proxy
        Add-Result "$label backend down: outside / is still 403, no updating page" ($r.Code -eq '403' -and $r.Body -notmatch 'being updated') "$($r.Code)"
        $r = Invoke-Req 'orbit' $pOutside '/api/devices' -Proxy
        Add-Result "$label backend down: outside /api/devices is still 403" ($r.Code -eq '403') "$($r.Code)"
        $r = Invoke-Req 'orbit' $pInside '/' -Proxy
        Add-Result "$label backend down: the inside end's / is still 403" ($r.Code -eq '403' -and $r.Body -notmatch 'being updated') "$($r.Code)"

        # Backend UP: back to normal.
        $script:backend = Start-Backend $pBackend
        $r = Invoke-Req 'orbit' $pOffice '/api/health'
        Add-Result "$label backend up: office /api/health is 200 from the backend" ($r.Code -eq '200' -and $r.Body -match 'BACKEND GET /api/health') "$($r.Code)"
        $r = Invoke-Req 'orbit' $pOffice '/'
        Add-Result "$label backend up: / is the dashboard" ($r.Code -eq '200' -and $r.Body -match 'ORBIT-DASHBOARD' -and $r.Body -notmatch 'being updated') "$($r.Code)"
        $r = Invoke-Req 'orbit' $pInside '/api/agent/report' 'POST' -Proxy
        Add-Result "$label backend up: a tunnelled /api/agent/report reaches the backend" ($r.Code -eq '200' -and $r.Body -match 'BACKEND POST /api/agent/report') "$($r.Code)"
        $r = Invoke-Req 'orbit' $pOutside '/' -Proxy
        Add-Result "$label backend up: outside / is 403" ($r.Code -eq '403') "$($r.Code)"
    } finally {
        try { if (-not $caddy.HasExited) { $caddy.Kill() } } catch { }
        if ($script:backend) { try { if (-not $script:backend.HasExited) { $script:backend.Kill() } } catch { }; $script:backend = $null }
        Start-Sleep -Milliseconds 500
    }
}

try {
    $script:envVars = @{
        ORBIT_SITE_NAME = 'orbit'; ORBIT_HOST_IPS = '127.0.0.1'; MESH_SITE_NAME = 'mesh.orbit'; ZABBIX_SITE_NAME = 'zabbix.orbit'
        N8N_SITE_NAME = 'n8n.orbit'; MESH_TLS_MODE = 'internal'; XDG_DATA_HOME = (Join-Path $Root 'data'); XDG_CONFIG_HOME = (Join-Path $Root 'config')
    }
    foreach ($k in $script:envVars.Keys) { $oldEnv[$k] = [Environment]::GetEnvironmentVariable($k, 'Process'); [Environment]::SetEnvironmentVariable($k, $script:envVars[$k], 'Process') }

    # The door site needs its CA certificate (client_auth trust_pool): a throw-away one.
    if (-not $CertPython) {
        Write-Host 'SKIPPED: no Python with the cryptography package (give -CertPython): the door site needs a CA certificate.' -ForegroundColor Yellow
        exit 0
    }
    $script:DoorCa = Join-Path $Root 'door-ca.crt'
    $caGen = Join-Path $Root 'gen-door-ca.py'
    $caSrc = @'
import datetime, sys
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
k = ec.generate_private_key(ec.SECP256R1())
n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "door CA (test)")])
now = datetime.datetime.now(datetime.timezone.utc)
c = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key()).serial_number(x509.random_serial_number())
     .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
     .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(k, hashes.SHA256()))
open(sys.argv[1], "wb").write(c.public_bytes(serialization.Encoding.PEM))
print("ok")
'@
    [IO.File]::WriteAllText($caGen, $caSrc, (New-Object Text.UTF8Encoding($false)))
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $cg = @(& $CertPython -I $caGen $script:DoorCa.Replace('\', '/') 2>&1) } finally { $ErrorActionPreference = $old }
    if (($cg -join ' ') -notmatch 'ok') { throw "door CA for the test: $($cg -join ' ')" }

    Test-Mode 'internal' $null

    if ($CertPython) {
        $certDir = Join-Path $Root 'mesh-cert'
        New-Item -ItemType Directory -Path $certDir | Out-Null
        $gen = @'
import datetime, sys
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
out = sys.argv[1]
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mesh.orbit")])
now = datetime.datetime.now(datetime.timezone.utc)
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("mesh.orbit")]), critical=False)
        .sign(key, hashes.SHA256()))
open(out + "/mesh.crt", "wb").write(cert.public_bytes(serialization.Encoding.PEM))
open(out + "/mesh.key", "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
print("ok")
'@
        $genFile = Join-Path $Root 'gen-cert.py'
        [IO.File]::WriteAllText($genFile, $gen, (New-Object Text.UTF8Encoding($false)))
        $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { $g = @(& $CertPython $genFile $certDir.Replace('\', '/') 2>&1) } finally { $ErrorActionPreference = $old }
        if (($g -join ' ') -match 'ok') { Test-Mode 'file' $certDir } else { Add-Result 'MESH_TLS_MODE=file: test certificate made' $false ($g -join ' ') }
    } else {
        Write-Host 'SKIPPED: the MESH_TLS_MODE=file run (no Python with the cryptography package; give -CertPython).' -ForegroundColor Yellow
    }
} catch {
    Add-Result 'test run' $false $_.Exception.Message
} finally {
    foreach ($p in $procs) { try { if (-not $p.HasExited) { $p.Kill() } } catch { } }
    if ($backend) { try { if (-not $backend.HasExited) { $backend.Kill() } } catch { } }
    foreach ($k in $oldEnv.Keys) { [Environment]::SetEnvironmentVariable($k, $oldEnv[$k], 'Process') }
    Start-Sleep -Milliseconds 300
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
