#Requires -Version 5.1
<#
.SYNOPSIS
    Checks the outside entrance for PCs on other networks (the Caddyfile's port-8444 sites) with a real Caddy on this
    PC, against stand-in services. Changes nothing on the Orbit VM; no admin needed.

.DESCRIPTION
    1. "caddy validate" on the real Caddyfile (the VM's settings).
    2. A copy of the Caddyfile on free local ports (443 here belongs to IIS) with stand-ins for the backend,
       MeshCentral and the Zabbix web UI, then requests with the Orbit names (curl --resolve, so TLS gets SNI):
       - outside (8444): Orbit Setup's routes and /api/agent/* reach the backend; the dashboard page, sign-in, other
         API routes, tricks like /api/agent/../auth/login, MeshCentral's web UI and agent downloads, and Zabbix do not;
       - office (443): unchanged, the dashboard page and every API route still work.
    Prints PASS/FAIL lines; exit code 0 when everything passed.
    Caddy: -CaddyExe, else C:\Users\<you>\tools\caddy\caddy.exe (the official Windows build from
    github.com/caddyserver/caddy releases; check its SHA-512 against the release's checksums file). Without Caddy the
    test says so and exits 0 (skipped).

.EXAMPLE
    .\infra\caddy\Test-OutsideEntrance.ps1
#>
[CmdletBinding()]
param(
    [string]$CaddyExe = (Join-Path $env:USERPROFILE 'tools\caddy\caddy.exe'),
    [string]$Python = 'python',
    # A Python with the "cryptography" package, for the throw-away mesh.orbit certificate of the MESH_TLS_MODE=file
    # check (the live setting). Default: the repo's backend\.venv. Without one that check is skipped.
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

function Get-FreePort {
    $l = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    $l.Start(); $p = $l.LocalEndpoint.Port; $l.Stop(); return $p
}

$Root = Join-Path $env:TEMP ("orbit-outside-test-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$procs = @()
$oldEnv = @{}
try {
    # Caddy keeps its local CA and certificates under XDG_DATA_HOME: a throw-away folder, never the user's profile.
    $envVars = @{
        ORBIT_SITE_NAME = 'orbit'; ORBIT_HOST_IPS = '127.0.0.1'; MESH_SITE_NAME = 'mesh.orbit'; ZABBIX_SITE_NAME = 'zabbix.orbit'
        N8N_SITE_NAME = 'n8n.orbit'; MESH_TLS_MODE = 'internal'; XDG_DATA_HOME = (Join-Path $Root 'data'); XDG_CONFIG_HOME = (Join-Path $Root 'config')
    }
    foreach ($k in $envVars.Keys) { $oldEnv[$k] = [Environment]::GetEnvironmentVariable($k, 'Process'); [Environment]::SetEnvironmentVariable($k, $envVars[$k], 'Process') }

    # ---- 1. the real Caddyfile is valid
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $v = & $CaddyExe validate --config $Caddyfile --adapter caddyfile 2>&1 } finally { $ErrorActionPreference = $old }
    Add-Result 'caddy validate: the Caddyfile (with the outside entrance) is valid' ($LASTEXITCODE -eq 0) $(if ($LASTEXITCODE -ne 0) { ($v | Select-Object -Last 3) -join ' ' })

    # ---- 1b. the same with MESH_TLS_MODE=file, as on the live VM (both mesh.orbit sites load one certificate file)
    if (-not $CertPython) {
        $venvPy = Join-Path (Split-Path -Parent (Split-Path -Parent $Here)) 'backend\.venv\Scripts\python.exe'
        if (Test-Path -LiteralPath $venvPy) { $CertPython = $venvPy }
    }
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
        if (($g -join ' ') -match 'ok') {
            $fileCfg = Join-Path $Root 'Caddyfile.filemode'
            [IO.File]::WriteAllText($fileCfg, ([IO.File]::ReadAllText($Caddyfile).Replace('/etc/caddy/mesh-cert/', ($certDir.Replace('\', '/') + '/'))), (New-Object Text.UTF8Encoding($false)))
            [Environment]::SetEnvironmentVariable('MESH_TLS_MODE', 'file', 'Process')
            $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
            try { $v2 = & $CaddyExe validate --config $fileCfg --adapter caddyfile 2>&1 } finally { $ErrorActionPreference = $old; [Environment]::SetEnvironmentVariable('MESH_TLS_MODE', 'internal', 'Process') }
            Add-Result 'caddy validate: also with MESH_TLS_MODE=file (the live setting; a test certificate)' ($LASTEXITCODE -eq 0) $(if ($LASTEXITCODE -ne 0) { ($v2 | Select-Object -Last 3) -join ' ' })
        } else { Add-Result 'caddy validate with MESH_TLS_MODE=file: test certificate made' $false ($g -join ' ') }
    } else {
        Write-Host 'SKIPPED: the MESH_TLS_MODE=file check (no Python with the cryptography package; give -CertPython).' -ForegroundColor Yellow
    }

    # ---- 2. stand-ins: each answers "<NAME> <METHOD> <path as received>"
    $pBackend = Get-FreePort; $pMesh = Get-FreePort; $pZabbix = Get-FreePort
    $stub = @'
import sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

def handler(name):
    class H(BaseHTTPRequestHandler):
        def _answer(self):
            mark = self.headers.get("X-Orbit-Entrance")
            body = (f"{name} {self.command} {self.path}" + (f" entrance={mark}" if mark is not None else "")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer
        def log_message(self, *a):
            pass
    return H

servers = [ThreadingHTTPServer(("127.0.0.1", int(p)), handler(n)) for n, p in zip(("BACKEND", "MESH", "ZABBIX"), sys.argv[1:4])]
for s in servers:
    threading.Thread(target=s.serve_forever, daemon=True).start()
print("ready", flush=True)
threading.Event().wait()
'@
    $stubFile = Join-Path $Root 'stubs.py'
    [IO.File]::WriteAllText($stubFile, $stub, (New-Object Text.UTF8Encoding($false)))
    $psi = New-Object Diagnostics.ProcessStartInfo($Python, ('"{0}" {1} {2} {3}' -f $stubFile, $pBackend, $pMesh, $pZabbix))
    $psi.UseShellExecute = $false; $psi.RedirectStandardOutput = $true; $psi.CreateNoWindow = $true
    $stubProc = [Diagnostics.Process]::Start($psi); $procs += $stubProc
    if ($stubProc.StandardOutput.ReadLine() -ne 'ready') { throw 'the stand-in services did not start' }

    # ---- 3. the Caddyfile on local ports, upstreams pointed at the stand-ins (nothing else changed)
    $pOffice = Get-FreePort; $pOutside = Get-FreePort; $pHttp = Get-FreePort
    $ui = Join-Path $Root 'ui'; New-Item -ItemType Directory -Path $ui | Out-Null
    [IO.File]::WriteAllText((Join-Path $ui 'index.html'), '<html>ORBIT-DASHBOARD</html>')
    $text = [IO.File]::ReadAllText($Caddyfile)
    $orig = $text
    $text = $text.Replace("`tskip_install_trust", "`tskip_install_trust`n`tadmin off`n`thttps_port $pOffice`n`thttp_port $pHttp")
    $text = $text.Replace(':8444 {', ":$pOutside {")
    $text = $text.Replace('orbit-backend:8000', "127.0.0.1:$pBackend").Replace('meshcentral:4430', "127.0.0.1:$pMesh").Replace('zabbix-web:8080', "127.0.0.1:$pZabbix")
    $text = $text.Replace('root * /srv/orbit-ui', "root * `"$($ui.Replace('\', '/'))`"")
    if ($text -eq $orig -or $text.Contains(':8444 {') -or $text.Contains('orbit-backend:8000')) { throw 'the test could not adapt the Caddyfile (its layout changed?)' }
    $testFile = Join-Path $Root 'Caddyfile'
    [IO.File]::WriteAllText($testFile, $text, (New-Object Text.UTF8Encoding($false)))
    $cpsi = New-Object Diagnostics.ProcessStartInfo($CaddyExe, ('run --config "{0}" --adapter caddyfile' -f $testFile))
    $cpsi.UseShellExecute = $false; $cpsi.RedirectStandardError = $true; $cpsi.RedirectStandardOutput = $true; $cpsi.CreateNoWindow = $true
    foreach ($k in $envVars.Keys) { $cpsi.EnvironmentVariables[$k] = $envVars[$k] }
    $caddy = [Diagnostics.Process]::Start($cpsi); $procs += $caddy
    $caddyLog = New-Object System.Collections.Concurrent.ConcurrentQueue[string]
    $null = Register-ObjectEvent -InputObject $caddy -EventName ErrorDataReceived -Action { if ($EventArgs.Data) { $Event.MessageData.Enqueue($EventArgs.Data) } } -MessageData $caddyLog
    $caddy.BeginErrorReadLine(); $caddy.BeginOutputReadLine()

    function Invoke-Req([string]$Name, [int]$Port, [string]$Path, [string]$Method = 'GET', [string]$HostHeader) {
        # TLS gets the name as SNI (--resolve). -HostHeader sends another Host, e.g. "orbit:8443" as the PCs do when
        # the office firewall forwards public 8443 to 8444.
        $url = "https://${Name}:$Port$Path"
        $cargs = @('-sk', '--path-as-is', '--max-time', '10', '-X', $Method, '--resolve', "${Name}:${Port}:127.0.0.1", '-o', '-', '-w', "`n%{http_code}")
        if ($HostHeader) { $cargs += @('-H', "Host: $HostHeader") }
        $cargs += $url
        $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { $out = @(& curl.exe @cargs 2>$null) } finally { $ErrorActionPreference = $old }
        $code = if ($out.Count) { $out[-1] } else { '000' }
        $body = if ($out.Count -gt 1) { ($out[0..($out.Count - 2)] -join "`n") } else { '' }
        return [pscustomobject]@{ Code = $code; Body = $body }
    }

    # Wait until Caddy answers (it makes its local CA and certificates on the first start).
    $deadline = (Get-Date).AddSeconds(40)
    do { Start-Sleep -Milliseconds 500; $r = Invoke-Req 'orbit' $pOffice '/api/health' } until ($r.Code -eq '200' -or (Get-Date) -gt $deadline -or $caddy.HasExited)
    if ($r.Code -ne '200') {
        $log = @(); $line = $null; while ($caddyLog.TryDequeue([ref]$line)) { $log += $line }
        throw ("Caddy did not start: " + (($log | Select-Object -Last 5) -join ' | '))
    }

    # ---- 4. outside (agents only)
    $through = @(
        @('GET', '/api/health'), @('GET', '/api/setup/info?code=K7P4QXM2'), @('GET', '/api/setup/package?code=K7P4QXM2'), @('POST', '/api/setup/enroll'),
        @('GET', '/api/agent/update-check?key=x'), @('POST', '/api/agent/report'), @('GET', '/api/agent/files/0.2.6/orbit-agent-0.2.6.zip'),
        @('GET', '/api/agent/details'), @('POST', '/api/agent/details'), @('POST', '/api/agent/screenshots'), @('GET', '/api/agent/packages/download?token=x')
    )
    foreach ($t in $through) {
        $r = Invoke-Req 'orbit' $pOutside $t[1] $t[0]
        Add-Result "outside: $($t[0]) $($t[1]) reaches the backend, marked outside" ($r.Code -eq '200' -and $r.Body -eq "BACKEND $($t[0]) $($t[1]) entrance=outside") "$($r.Code) $($r.Body)"
    }
    # The mark can't be changed from outside (the backend keeps outside requests in their own rate-limit buckets).
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $spoof = @(& curl.exe -sk --max-time 10 --resolve "orbit:${pOutside}:127.0.0.1" -H 'X-Orbit-Entrance: office' "https://orbit:$pOutside/api/health" 2>$null) -join ' ' } finally { $ErrorActionPreference = $old }
    Add-Result 'outside: a client''s own X-Orbit-Entrance is replaced by "outside"' ($spoof -eq 'BACKEND GET /api/health entrance=outside') $spoof
    # Through the office firewall the PCs still say "orbit:8443" / "mesh.orbit:8443" (public port 8443 -> 8444 here).
    $r = Invoke-Req 'orbit' $pOutside '/api/health' 'GET' 'orbit:8443'
    Add-Result 'outside: Host orbit:8443 (as forwarded by the office firewall) reaches the backend' ($r.Body -eq 'BACKEND GET /api/health entrance=outside') "$($r.Code) $($r.Body)"
    $r = Invoke-Req 'orbit' $pOutside '/' 'GET' 'orbit:8443'
    Add-Result 'outside: Host orbit:8443 still gets no dashboard page' ($r.Code -eq '403' -and $r.Body -notmatch 'ORBIT-DASHBOARD') "$($r.Code) $($r.Body)"
    $r = Invoke-Req 'mesh.orbit' $pOutside '/agent.ashx' 'GET' 'mesh.orbit:8443'
    Add-Result 'outside: Host mesh.orbit:8443 reaches MeshCentral''s agent connection' ($r.Body -eq 'MESH GET /agent.ashx') "$($r.Code) $($r.Body)"
    $r = Invoke-Req 'mesh.orbit' $pOutside '/' 'GET' 'mesh.orbit:8443'
    Add-Result 'outside: Host mesh.orbit:8443 still gets no MeshCentral web UI' ($r.Body -notmatch 'MESH') "$($r.Code) $($r.Body)"
    $blocked = @(
        @('GET', '/'), @('GET', '/index.html'), @('GET', '/devices/5'), @('POST', '/api/auth/login'), @('GET', '/api/auth/me'), @('GET', '/api/devices'),
        @('GET', '/api/overview'), @('GET', '/api/agent-updates'), @('POST', '/api/agent-updates/releases'), @('GET', '/api/agent-installer/download?token=x'),
        @('GET', '/api/setup/download-info'), @('GET', '/api/setup/Orbit-Setup.exe'), @('GET', '/api/agent'), @('GET', '/api/agentx/details'),
        @('POST', '/api/agent/../auth/login'), @('GET', '/api/setup/info/../../devices')
    )
    foreach ($t in $blocked) {
        $r = Invoke-Req 'orbit' $pOutside $t[1] $t[0]
        Add-Result "outside: $($t[0]) $($t[1]) is refused" ($r.Code -eq '403' -and $r.Body -notmatch 'BACKEND|ORBIT-DASHBOARD') "$($r.Code) $($r.Body)"
    }
    # An encoded ../ either stops at Caddy or reaches the backend still under /api/agent/ (the backend then has no such route).
    $r = Invoke-Req 'orbit' $pOutside '/api/agent/%2e%2e/auth/login' 'POST'
    Add-Result 'outside: an encoded ../ never turns into /api/auth/login' (($r.Code -eq '403') -or ($r.Body -like 'BACKEND POST /api/agent/*')) "$($r.Code) $($r.Body)"
    # No Orbit name (a browser on https://<public IP>:8443 sends the IP as Host): no site matches, so Caddy answers an
    # empty page. Nothing is passed on. (Check the forward with the name instead: docs/setup/outside-networks.md.)
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $ipOut = @(& curl.exe -sk --max-time 10 -o - -w "`n%{http_code}" "https://127.0.0.1:$pOutside/api/health" 2>$null) } finally { $ErrorActionPreference = $old }
    Add-Result 'outside: the IP as Host gets an empty answer (nothing passed on)' ((($ipOut | Where-Object { $_ -ne '' }) -join ' ') -eq '200') ($ipOut -join ' ')

    foreach ($p in '/agent.ashx', '/meshrelay.ashx?id=abc&nodeid=x') {
        $r = Invoke-Req 'mesh.orbit' $pOutside $p
        Add-Result "outside: MeshCentral agents: $p is passed" ($r.Code -eq '200' -and $r.Body -eq "MESH GET $p") "$($r.Code) $($r.Body)"
    }
    foreach ($p in '/', '/login', '/meshagents?id=4&meshid=x', '/control.ashx', '/devicefile.ashx') {
        $r = Invoke-Req 'mesh.orbit' $pOutside $p
        Add-Result "outside: MeshCentral's $p is not served" ($r.Code -eq '404' -and $r.Body -notmatch 'MESH') "$($r.Code) $($r.Body)"
    }
    $r = Invoke-Req 'zabbix.orbit' $pOutside '/'
    Add-Result 'outside: the Zabbix web UI is not served' ($r.Body -notmatch 'ZABBIX') "$($r.Code) $($r.Body)"

    # ---- 5. office (unchanged)
    $r = Invoke-Req 'orbit' $pOffice '/'
    Add-Result 'office: the dashboard page is served' ($r.Code -eq '200' -and $r.Body -match 'ORBIT-DASHBOARD') "$($r.Code)"
    $r = Invoke-Req 'orbit' $pOffice '/api/auth/login' 'POST'
    Add-Result 'office: the sign-in API is passed (not marked outside)' ($r.Body -eq 'BACKEND POST /api/auth/login') "$($r.Code) $($r.Body)"
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $forged = @(& curl.exe -sk --max-time 10 --resolve "orbit:${pOffice}:127.0.0.1" -H 'X-Orbit-Entrance: outside' "https://orbit:$pOffice/api/health" 2>$null) -join ' ' } finally { $ErrorActionPreference = $old }
    Add-Result 'office: a forged X-Orbit-Entrance is removed' ($forged -eq 'BACKEND GET /api/health') $forged
    $r = Invoke-Req 'mesh.orbit' $pOffice '/login'
    Add-Result 'office: MeshCentral''s web UI is passed' ($r.Body -eq 'MESH GET /login') "$($r.Code) $($r.Body)"
    $r = Invoke-Req 'zabbix.orbit' $pOffice '/'
    Add-Result 'office: the Zabbix web UI is passed' ($r.Body -eq 'ZABBIX GET /') "$($r.Code) $($r.Body)"
} catch {
    Add-Result 'test run' $false $_.Exception.Message
} finally {
    foreach ($p in $procs) { try { if (-not $p.HasExited) { $p.Kill() } } catch { } }
    Get-EventSubscriber -ErrorAction SilentlyContinue | Unregister-Event -ErrorAction SilentlyContinue
    foreach ($k in $oldEnv.Keys) { [Environment]::SetEnvironmentVariable($k, $oldEnv[$k], 'Process') }
    Start-Sleep -Milliseconds 300
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
