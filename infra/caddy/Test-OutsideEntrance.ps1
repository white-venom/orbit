#Requires -Version 5.1
<#
.SYNOPSIS
    Checks the outside door for PCs on other networks (the Caddyfile's port-8444 door and its inside-only port 8445)
    with a real Caddy on this PC, against stand-in services. Changes nothing on the Orbit VM; no admin needed.

.DESCRIPTION
    1. "caddy validate" on the real Caddyfile (the VM's settings), also with MESH_TLS_MODE=file.
    2. A copy of the Caddyfile on free local ports (443 here belongs to IIS) with stand-ins for the backend, MeshCentral
       and the Zabbix web UI, a throw-away door CA and client certificates, then requests made the way the door guard
       hands them over (a PROXY protocol line first) with and without a client certificate:
       - door (8444): without a certificate only /api/health, Orbit Setup's enrollment and the certificate request
         reach the backend; the tunnel needs a certificate from the door CA (Caddy then sends its SHA-256); a foreign or
         expired certificate, another name (mesh.orbit), no name, or no PROXY line fail before anything is passed on;
         the dashboard, sign-in, /api/agent/ directly, MeshCentral and Zabbix never answer; the guard's block-list
         question passes only from 127.0.0.1; failed handshakes and refused requests land in the door logs with the
         caller's address;
       - inside end (8445): only with a PROXY line; the agent paths of "orbit" and "mesh.orbit" as before;
       - office (443): unchanged; the outside marks (X-Orbit-Entrance, X-Orbit-Door-Cert) are removed there.
    Prints PASS/FAIL lines; exit code 0 when everything passed.
    Caddy: -CaddyExe, else C:\Users\<you>\tools\caddy\caddy.exe (the official Windows build from github.com/caddyserver/caddy
    releases; check its SHA-512 against the release's checksums file). Without Caddy the test says so and exits 0.
    Python: -CertPython (needs the "cryptography" package), default the repo's backend\.venv.

.EXAMPLE
    .\infra\caddy\Test-OutsideEntrance.ps1
#>
[CmdletBinding()]
param(
    [string]$CaddyExe = (Join-Path $env:USERPROFILE 'tools\caddy\caddy.exe'),
    [string]$Python,
    [string]$CertPython
)

$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$Caddyfile = Join-Path $Here 'Caddyfile'
$Repo = Split-Path -Parent (Split-Path -Parent $Here)
$venvPy = Join-Path $Repo 'backend\.venv\Scripts\python.exe'
if (-not $CertPython -and (Test-Path -LiteralPath $venvPy)) { $CertPython = $venvPy }
if (-not $Python) { $Python = if ($CertPython) { $CertPython } else { 'python' } }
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
    Write-Host 'SKIPPED: no Python with the cryptography package (give -CertPython): the door needs test certificates.' -ForegroundColor Yellow
    exit 0
}

function Get-FreePort {
    $l = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    $l.Start(); $p = $l.LocalEndpoint.Port; $l.Stop(); return $p
}
function Invoke-Py([string]$Script, [string[]]$Arguments) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = @(& $CertPython -I $Script @Arguments 2>&1) } finally { $ErrorActionPreference = $old }
    return $out
}

$Root = Join-Path $env:TEMP ("orbit-outside-test-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$RootFwd = $Root.Replace('\', '/')
$procs = @()
$oldEnv = @{}
try {
    # ---- certificates: a stand-in for /opt/orbit/mesh-cert, the door CA, client certificates (good, foreign, expired)
    $gen = @'
import datetime, sys
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
out = sys.argv[1]
now = datetime.datetime.now(datetime.timezone.utc)
def save(name, cert, key=None):
    open(f"{out}/{name}.crt", "wb").write(cert.public_bytes(serialization.Encoding.PEM))
    if key is not None:
        open(f"{out}/{name}.key", "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
def ca(cn):
    k = ec.generate_private_key(ec.SECP256R1())
    n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    c = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=3650))
         .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(k, hashes.SHA256()))
    return k, c
def client(cak, cac, cn, start, end):
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    c = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])).issuer_name(cac.subject)
         .public_key(k.public_key()).serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(end)
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False).sign(cak, hashes.SHA256()))
    return k, c
# mesh.orbit's fixed certificate (MESH_TLS_MODE=file)
mk = rsa.generate_private_key(public_exponent=65537, key_size=2048)
mn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mesh.orbit")])
mc = (x509.CertificateBuilder().subject_name(mn).issuer_name(mn).public_key(mk.public_key()).serial_number(x509.random_serial_number())
      .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
      .add_extension(x509.SubjectAlternativeName([x509.DNSName("mesh.orbit")]), critical=False).sign(mk, hashes.SHA256()))
open(f"{out}/mesh-cert/mesh.crt", "wb").write(mc.public_bytes(serialization.Encoding.PEM))
open(f"{out}/mesh-cert/mesh.key", "wb").write(mk.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
dk, dc = ca("Orbit outside door CA")
save("door/door-ca", dc)
k, c = client(dk, dc, "Orbit door LAPTOP-1", now - datetime.timedelta(days=1), now + datetime.timedelta(days=90))
save("good", c, k)
print("GOODFP", c.fingerprint(hashes.SHA256()).hex())
ok, oc = ca("Some other CA")
k, c = client(ok, oc, "evil", now - datetime.timedelta(days=1), now + datetime.timedelta(days=90))
save("foreign", c, k)
k, c = client(dk, dc, "old", now - datetime.timedelta(days=100), now - datetime.timedelta(days=10))
save("expired", c, k)
print("ok")
'@
    foreach ($d in 'mesh-cert', 'door', 'logs', 'ui') { New-Item -ItemType Directory -Path (Join-Path $Root $d) | Out-Null }
    $genFile = Join-Path $Root 'gen.py'
    [IO.File]::WriteAllText($genFile, $gen, (New-Object Text.UTF8Encoding($false)))
    $g = Invoke-Py $genFile @($RootFwd)
    $goodFp = (($g | Where-Object { "$_" -match '^GOODFP ' }) -replace '^GOODFP ', '')
    if (($g -join ' ') -notmatch '\bok\b' -or -not $goodFp) { throw "test certificates: $($g -join ' ')" }

    # Caddy keeps its local CA and certificates under XDG_DATA_HOME: a throw-away folder, never the user's profile.
    $envVars = @{
        ORBIT_SITE_NAME = 'orbit'; ORBIT_HOST_IPS = '127.0.0.1'; MESH_SITE_NAME = 'mesh.orbit'; ZABBIX_SITE_NAME = 'zabbix.orbit'
        N8N_SITE_NAME = 'n8n.orbit'; MESH_TLS_MODE = 'internal'; XDG_DATA_HOME = (Join-Path $Root 'data'); XDG_CONFIG_HOME = (Join-Path $Root 'config')
    }
    foreach ($k in $envVars.Keys) { $oldEnv[$k] = [Environment]::GetEnvironmentVariable($k, 'Process'); [Environment]::SetEnvironmentVariable($k, $envVars[$k], 'Process') }

    # ---- 1. the real Caddyfile is valid (door files at their VM paths swapped for the test ones)
    $orig = [IO.File]::ReadAllText($Caddyfile)
    $paths = $orig.Replace('/etc/caddy/door/door-ca.crt', "$RootFwd/door/door-ca.crt").Replace('/var/log/orbit-door/', "$RootFwd/logs/")
    $validateFile = Join-Path $Root 'Caddyfile.validate'
    [IO.File]::WriteAllText($validateFile, $paths, (New-Object Text.UTF8Encoding($false)))
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $v = & $CaddyExe validate --config $validateFile --adapter caddyfile 2>&1 } finally { $ErrorActionPreference = $old }
    Add-Result 'caddy validate: the Caddyfile (with the outside door) is valid' ($LASTEXITCODE -eq 0) $(if ($LASTEXITCODE -ne 0) { ($v | Select-Object -Last 3) -join ' ' })
    $fileCfg = Join-Path $Root 'Caddyfile.filemode'
    [IO.File]::WriteAllText($fileCfg, $paths.Replace('/etc/caddy/mesh-cert/', "$RootFwd/mesh-cert/"), (New-Object Text.UTF8Encoding($false)))
    [Environment]::SetEnvironmentVariable('MESH_TLS_MODE', 'file', 'Process')
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $v2 = & $CaddyExe validate --config $fileCfg --adapter caddyfile 2>&1 } finally { $ErrorActionPreference = $old; [Environment]::SetEnvironmentVariable('MESH_TLS_MODE', 'internal', 'Process') }
    Add-Result 'caddy validate: also with MESH_TLS_MODE=file (the live setting; a test certificate)' ($LASTEXITCODE -eq 0) $(if ($LASTEXITCODE -ne 0) { ($v2 | Select-Object -Last 3) -join ' ' })

    # ---- 2. stand-ins: each answers "<NAME> <METHOD> <path as received>" plus the Orbit marks it got
    $pBackend = Get-FreePort; $pMesh = Get-FreePort; $pZabbix = Get-FreePort
    $stub = @'
import sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

def handler(name):
    class H(BaseHTTPRequestHandler):
        def _answer(self):
            body = f"{name} {self.command} {self.path}"
            for header, label in (("X-Orbit-Entrance", "entrance"), ("X-Orbit-Door-Cert", "cert")):
                v = self.headers.get(header)
                if v is not None:
                    body += f" {label}={v}"
            body = body.encode()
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
    $psi = New-Object Diagnostics.ProcessStartInfo($Python, ('-I "{0}" {1} {2} {3}' -f $stubFile, $pBackend, $pMesh, $pZabbix))
    $psi.UseShellExecute = $false; $psi.RedirectStandardOutput = $true; $psi.CreateNoWindow = $true
    $stubProc = [Diagnostics.Process]::Start($psi); $procs += $stubProc
    if ($stubProc.StandardOutput.ReadLine() -ne 'ready') { throw 'the stand-in services did not start' }

    # ---- 3. the Caddyfile on local ports, upstreams pointed at the stand-ins (nothing else changed)
    $pOffice = Get-FreePort; $pDoor = Get-FreePort; $pInside = Get-FreePort; $pHttp = Get-FreePort
    [IO.File]::WriteAllText((Join-Path $Root 'ui\index.html'), '<html>ORBIT-DASHBOARD</html>')
    $text = $paths
    $text = $text.Replace("`tskip_install_trust", "`tskip_install_trust`n`tadmin off`n`thttps_port $pOffice`n`thttp_port $pHttp")
    $text = $text.Replace(':8444 {', ":$pDoor {").Replace(':8445 {', ":$pInside {")
    $text = $text.Replace('orbit-backend:8000', "127.0.0.1:$pBackend").Replace('meshcentral:4430', "127.0.0.1:$pMesh").Replace('zabbix-web:8080', "127.0.0.1:$pZabbix")
    $text = $text.Replace('root * /srv/orbit-ui', "root * `"$RootFwd/ui`"")
    if ($text -eq $orig -or $text.Contains(':8444 {') -or $text.Contains(':8445 {') -or $text.Contains('orbit-backend:8000') -or $text.Contains('/etc/caddy/door/')) {
        throw 'the test could not adapt the Caddyfile (its layout changed?)'
    }
    $testFile = Join-Path $Root 'Caddyfile'
    [IO.File]::WriteAllText($testFile, $text, (New-Object Text.UTF8Encoding($false)))
    $cpsi = New-Object Diagnostics.ProcessStartInfo($CaddyExe, ('run --config "{0}" --adapter caddyfile' -f $testFile))
    $cpsi.UseShellExecute = $false; $cpsi.RedirectStandardError = $true; $cpsi.RedirectStandardOutput = $true; $cpsi.CreateNoWindow = $true
    foreach ($k in $envVars.Keys) { $cpsi.EnvironmentVariables[$k] = $envVars[$k] }
    $caddy = [Diagnostics.Process]::Start($cpsi); $procs += $caddy
    $caddyLog = New-Object System.Collections.Concurrent.ConcurrentQueue[string]
    $null = Register-ObjectEvent -InputObject $caddy -EventName ErrorDataReceived -Action { if ($EventArgs.Data) { $Event.MessageData.Enqueue($EventArgs.Data) } } -MessageData $caddyLog
    $caddy.BeginErrorReadLine(); $caddy.BeginOutputReadLine()

    # ---- the probe: one Python run for a list of requests (PROXY line, TLS name, client certificate, Host, path)
    $probe = @'
import json, os, socket, ssl, sys
root, specs = sys.argv[1], json.load(open(sys.argv[2], encoding="utf-8"))
out = []
for s in specs:
    r = {"name": s["name"]}
    try:
        sock = socket.create_connection(("127.0.0.1", s["port"]), timeout=10)
        if s.get("proxy"):
            ip, port = s["proxy"].rsplit(":", 1)
            sock.sendall(f"PROXY TCP4 {ip} 127.0.0.1 {port} {s['port']}\r\n".encode())
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        if s.get("cert"):
            ctx.load_cert_chain(f"{root}/{s['cert']}.crt", f"{root}/{s['cert']}.key")
        try:
            t = ctx.wrap_socket(sock, server_hostname=s.get("sni"))
            host = s.get("host") or f"{s.get('sni')}:{s['port']}"
            body = s.get("body", "").encode()
            head = f"{s.get('method', 'GET')} {s['path']} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\nContent-Length: {len(body)}\r\n"
            for k, v in (s.get("headers") or {}).items():
                head += f"{k}: {v}\r\n"
            t.sendall(head.encode() + b"\r\n" + body)
            data = b""
            while True:
                try:
                    chunk = t.recv(65536)
                except (ssl.SSLError, OSError) as e:
                    if not data:
                        raise
                    break
                if not chunk:
                    break
                data += chunk
            if not data:
                r.update(kind="handshake_failed", error="closed without an answer")
            else:
                head, _, payload = data.partition(b"\r\n\r\n")
                status = int(head.split(b" ", 2)[1])
                r.update(kind="http", status=status, body=payload.decode("utf-8", "replace").strip())
        except ssl.SSLError as e:
            r.update(kind="handshake_failed", error=str(e))
        except (ConnectionResetError, ConnectionAbortedError) as e:
            r.update(kind="reset", error=str(e))
    except Exception as e:
        r.update(kind="error", error=f"{type(e).__name__}: {e}")
    out.append(r)
json.dump(out, open(sys.argv[3], "w", encoding="utf-8"))
'@
    $probeFile = Join-Path $Root 'probe.py'
    [IO.File]::WriteAllText($probeFile, $probe, (New-Object Text.UTF8Encoding($false)))
    function Invoke-Probes([object[]]$Specs) {
        $in = Join-Path $Root ('specs-' + [guid]::NewGuid().ToString('N') + '.json')
        $outFile = $in + '.out'
        [IO.File]::WriteAllText($in, (ConvertTo-Json -InputObject @($Specs) -Depth 5), (New-Object Text.UTF8Encoding($false)))
        $r = Invoke-Py $probeFile @($RootFwd, $in, $outFile)
        if (-not (Test-Path -LiteralPath $outFile)) { throw "probe failed: $($r -join ' ')" }
        $res = @{}
        foreach ($x in (Get-Content -LiteralPath $outFile -Raw | ConvertFrom-Json)) { $res[$x.name] = $x }
        return $res
    }
    function Show($x) {
        if ($null -eq $x) { return 'no result' }
        if ($x.kind -eq 'http') { return "$($x.status) $($x.body)" }
        return "$($x.kind): $($x.error)"
    }
    $PC = '203.0.113.9:51515'
    $secretId = ('7f' * 32)   # a PC's update identity in the Authorization header: must never reach the door log
    function DoorReq([string]$Name, [string]$Path, [string]$Method = 'GET', [string]$Cert, [hashtable]$Extra = @{}) {
        $h = @{ name = $Name; port = $pDoor; proxy = $PC; sni = 'orbit'; host = 'orbit:8443'; path = $Path; method = $Method; cert = $Cert }
        foreach ($k in $Extra.Keys) { $h[$k] = $Extra[$k] }
        return $h
    }

    # Wait until Caddy answers on the office port (it makes its local CA and certificates on the first start).
    $deadline = (Get-Date).AddSeconds(40)
    do {
        Start-Sleep -Milliseconds 500
        $w = Invoke-Probes @(@{ name = 'up'; port = $pOffice; sni = 'orbit'; path = '/api/health' })
    } until (($w['up'].kind -eq 'http' -and $w['up'].status -eq 200) -or (Get-Date) -gt $deadline -or $caddy.HasExited)
    if (-not ($w['up'].kind -eq 'http' -and $w['up'].status -eq 200)) {
        $log = @(); $line = $null; while ($caddyLog.TryDequeue([ref]$line)) { $log += $line }
        throw ("Caddy did not start: " + (($log | Select-Object -Last 5) -join ' | '))
    }

    # ---- 4. the door (8444)
    $specs = @(
        (DoorReq 'enroll health' '/api/health'), (DoorReq 'enroll info' '/api/setup/info?code=K7P4QXM2'), (DoorReq 'enroll package' '/api/setup/package?code=K7P4QXM2'),
        (DoorReq 'enroll enroll' '/api/setup/enroll' 'POST' $null @{ headers = @{ Authorization = "Orbit-Agent $secretId" } }),
        (DoorReq 'enroll cert' '/api/door/certificate' 'POST' $null @{ headers = @{ Authorization = "Orbit-Agent $secretId" } }),
        (DoorReq 'nocert tunnel' '/api/door/tunnel?to=web'), (DoorReq 'nocert agent' '/api/agent/update-check?device_key=x'),
        (DoorReq 'nocert dash' '/'), (DoorReq 'nocert index' '/index.html'), (DoorReq 'nocert login' '/api/auth/login' 'POST'),
        (DoorReq 'nocert devices' '/api/devices'), (DoorReq 'nocert status' '/api/door/status'), (DoorReq 'nocert guard' '/api/door/guard'),
        (DoorReq 'nocert trick' '/api/setup/info/../../devices'), (DoorReq 'nocert trick2' '/api/door/tunnel/../../auth/login' 'POST'),
        (DoorReq 'nocert agent dl' '/api/agent/files/0.3.2/orbit-agent-0.3.2.zip'), (DoorReq 'nocert installer' '/api/setup/Orbit-Setup.exe'),
        (DoorReq 'cert tunnel' '/api/door/tunnel?to=web' 'GET' 'good'), (DoorReq 'cert zabbix' '/api/door/tunnel?to=zabbix' 'GET' 'good'),
        (DoorReq 'cert dash' '/' 'GET' 'good'), (DoorReq 'cert agent' '/api/agent/update-check' 'GET' 'good'),
        (DoorReq 'cert login' '/api/auth/login' 'POST' 'good'), (DoorReq 'cert enroll' '/api/setup/enroll' 'POST' 'good'),
        (DoorReq 'foreign cert' '/api/door/tunnel?to=web' 'GET' 'foreign'), (DoorReq 'expired cert' '/api/door/tunnel?to=web' 'GET' 'expired'),
        (DoorReq 'foreign cert health' '/api/health' 'GET' 'foreign'),
        (DoorReq 'mesh name' '/agent.ashx' 'GET' 'good' @{ sni = 'mesh.orbit'; host = 'mesh.orbit:8443' }),
        (DoorReq 'mesh name nocert' '/agent.ashx' 'GET' $null @{ sni = 'mesh.orbit'; host = 'mesh.orbit:8443' }),
        (DoorReq 'zabbix name' '/' 'GET' $null @{ sni = 'zabbix.orbit'; host = 'zabbix.orbit:8443' }),
        (DoorReq 'bypass tunnel' '/api/door/tunnel?to=web' 'GET' $null @{ sni = 'mesh.orbit'; host = 'orbit:8443' }),
        (DoorReq 'bypass tunnel cert' '/api/door/tunnel?to=web' 'GET' 'good' @{ sni = 'zabbix.orbit'; host = 'orbit:8443' }),
        (DoorReq 'no sni' '/api/health' 'GET' $null @{ sni = $null; host = 'orbit:8443' }),
        (DoorReq 'host mismatch' '/api/health' 'GET' 'good' @{ host = 'mesh.orbit:8443' }),
        (DoorReq 'no proxy' '/api/health' 'GET' $null @{ proxy = $null }),
        (DoorReq 'spoof cert' '/api/health' 'GET' $null @{ headers = @{ 'X-Orbit-Door-Cert' = ('a' * 64); 'X-Orbit-Entrance' = 'office' } }),
        (DoorReq 'spoof cert2' '/api/door/tunnel?to=web' 'GET' $null @{ headers = @{ 'X-Orbit-Door-Cert' = $goodFp } }),
        (DoorReq 'spoof certwith' '/api/door/tunnel?to=web' 'GET' 'good' @{ headers = @{ 'X-Orbit-Door-Cert' = ('b' * 64) } }),
        (DoorReq 'guard local' '/api/door/guard?v=1' 'GET' $null @{ proxy = '127.0.0.1:0' }),
        (DoorReq 'guard wrong host ip' '/api/door/guard?v=1' 'GET' $null @{ proxy = '127.0.0.2:0' })
    )
    $r = Invoke-Probes $specs
    $outside = 'entrance=outside'
    foreach ($n in 'health', 'info', 'package', 'enroll', 'cert') {
        $x = $r["enroll $n"]
        Add-Result "door, no certificate: $n reaches the backend, marked outside, no certificate mark" ($x.kind -eq 'http' -and $x.status -eq 200 -and $x.body -like "BACKEND * $outside" -and $x.body -notmatch 'cert=') (Show $x)
    }
    foreach ($n in 'tunnel', 'agent', 'dash', 'index', 'login', 'devices', 'status', 'guard', 'trick', 'trick2', 'agent dl', 'installer') {
        $x = $r["nocert $n"]
        Add-Result "door, no certificate: '$n' is refused (403, nothing passed on)" ($x.kind -eq 'http' -and $x.status -eq 403 -and $x.body -notmatch 'BACKEND|ORBIT-DASHBOARD|MESH|ZABBIX') (Show $x)
    }
    foreach ($n in 'tunnel', 'zabbix') {
        $x = $r["cert $n"]
        Add-Result "door, with the PC's certificate: the $n tunnel reaches the backend with the certificate's SHA-256" ($x.kind -eq 'http' -and $x.body -like "BACKEND GET /api/door/tunnel?to=* $outside cert=$goodFp") (Show $x)
    }
    foreach ($n in 'dash', 'agent', 'login') {
        $x = $r["cert $n"]
        Add-Result "door, with a certificate: '$n' is still refused (only the tunnel)" ($x.kind -eq 'http' -and $x.status -eq 403 -and $x.body -notmatch 'BACKEND|ORBIT-DASHBOARD') (Show $x)
    }
    $x = $r['cert enroll']
    Add-Result 'door, with a certificate: Orbit Setup''s enrollment still works (no certificate mark there)' ($x.kind -eq 'http' -and $x.body -eq "BACKEND POST /api/setup/enroll $outside") (Show $x)
    foreach ($n in 'foreign cert', 'expired cert', 'foreign cert health') {
        $x = $r[$n]
        Add-Result "door: $n fails in the TLS handshake (nothing answers)" ($x.kind -in @('handshake_failed', 'reset')) (Show $x)
    }
    foreach ($n in 'mesh name', 'mesh name nocert', 'zabbix name') {
        $x = $r[$n]
        Add-Result "door: $n gets nothing (no site for that name on the door; nothing passed on)" (($x.kind -in @('handshake_failed', 'reset')) -or ($x.kind -eq 'http' -and $x.body -eq '' -and $x.status -ne 101)) (Show $x)
    }
    foreach ($n in 'bypass tunnel', 'bypass tunnel cert') {
        $x = $r[$n]
        Add-Result "door: $n with another TLS name is refused (421: the door's paths need the name orbit)" ($x.kind -eq 'http' -and $x.status -eq 421 -and $x.body -notmatch 'BACKEND') (Show $x)
    }
    foreach ($n in 'no sni', 'host mismatch') {
        $x = $r[$n]
        Add-Result "door: $n is refused (421, nothing passed on)" ($x.kind -eq 'http' -and $x.status -eq 421 -and $x.body -notmatch 'BACKEND') (Show $x)
    }
    $x = $r['no proxy']
    Add-Result 'door: a connection without the PROXY line (not from the door guard) is dropped before TLS' ($x.kind -in @('reset', 'handshake_failed', 'error')) (Show $x)
    $x = $r['spoof cert']
    Add-Result 'door: a client''s own X-Orbit-Door-Cert / X-Orbit-Entrance are replaced' ($x.kind -eq 'http' -and $x.body -eq "BACKEND GET /api/health $outside") (Show $x)
    $x = $r['spoof cert2']
    Add-Result 'door: naming a certificate in a header without presenting it opens nothing' ($x.kind -eq 'http' -and $x.status -eq 403 -and $x.body -notmatch 'BACKEND') (Show $x)
    $x = $r['spoof certwith']
    Add-Result 'door: with a certificate, a header naming another one is overwritten' ($x.kind -eq 'http' -and $x.body -like "* cert=$goodFp" -and $x.body -notmatch ('b' * 64)) (Show $x)
    $x = $r['guard local']
    Add-Result 'door: the guard''s block-list question passes from 127.0.0.1' ($x.kind -eq 'http' -and $x.body -like "BACKEND GET /api/door/guard?v=1 $outside") (Show $x)
    $x = $r['guard wrong host ip']
    Add-Result 'door: ...and from no other address' ($x.kind -eq 'http' -and $x.status -eq 403 -and $x.body -notmatch 'BACKEND') (Show $x)

    # The door logs: the caller's real address (from the PROXY line) for failed handshakes and refused requests.
    Start-Sleep -Milliseconds 800
    $tls = Get-Content -LiteralPath (Join-Path $Root 'logs\tls.log') -Raw -ErrorAction SilentlyContinue
    Add-Result 'door log: failed handshakes with the caller''s address (tls.log)' ($tls -match 'TLS handshake error from 203\.0\.113\.9:51515: .*(certificate|x509)') (([string]$tls).Split("`n") | Select-Object -First 1)
    $acc = @(Get-Content -LiteralPath (Join-Path $Root 'logs\access.log') -ErrorAction SilentlyContinue | ForEach-Object { try { $_ | ConvertFrom-Json } catch { } })
    $refused = @($acc | Where-Object { $_.status -eq 403 -and $_.request.remote_ip -eq '203.0.113.9' -and $_.request.uri -eq '/' })
    $okLine = @($acc | Where-Object { $_.status -eq 200 -and $_.request.uri -eq '/api/health' })
    Add-Result 'door log: every request with the caller''s address and the answer (access.log)' ($refused.Count -ge 1 -and $okLine.Count -ge 1) ("{0} lines" -f $acc.Count)
    $raw = Get-Content -LiteralPath (Join-Path $Root 'logs\access.log') -Raw -ErrorAction SilentlyContinue
    $sent = @($acc | Where-Object { $_.request.uri -in @('/api/setup/enroll', '/api/door/certificate') })
    Add-Result 'door log: the PCs'' identity (Authorization header) is never written to it' ($sent.Count -ge 2 -and $raw -notmatch $secretId) ("{0} lines with the header" -f $sent.Count)

    # ---- 5. the inside end (8445): only with the PROXY line, agent paths only
    $IN = '203.0.113.9:0'
    function InReq([string]$Name, [string]$Sni, [string]$Path, [string]$Method = 'GET', [hashtable]$Extra = @{}) {
        $h = @{ name = $Name; port = $pInside; proxy = $IN; sni = $Sni; host = "${Sni}:8443"; path = $Path; method = $Method }
        foreach ($k in $Extra.Keys) { $h[$k] = $Extra[$k] }
        return $h
    }
    $specs = @(
        (InReq 'in health' 'orbit' '/api/health'), (InReq 'in check' 'orbit' '/api/agent/update-check?key=x'), (InReq 'in report' 'orbit' '/api/agent/report' 'POST'),
        (InReq 'in shot' 'orbit' '/api/agent/screenshots' 'POST'), (InReq 'in enroll' 'orbit' '/api/setup/enroll' 'POST'),
        (InReq 'in dash' 'orbit' '/'), (InReq 'in login' 'orbit' '/api/auth/login' 'POST'), (InReq 'in devices' 'orbit' '/api/devices'),
        (InReq 'in tunnel' 'orbit' '/api/door/tunnel?to=web'), (InReq 'in cert' 'orbit' '/api/door/certificate' 'POST'),
        (InReq 'in trick' 'orbit' '/api/agent/../auth/login' 'POST'), (InReq 'in exe' 'orbit' '/api/setup/Orbit-Setup.exe'),
        (InReq 'in mesh agent' 'mesh.orbit' '/agent.ashx'), (InReq 'in mesh relay' 'mesh.orbit' '/meshrelay.ashx?id=abc&nodeid=x'),
        (InReq 'in mesh ui' 'mesh.orbit' '/'), (InReq 'in mesh login' 'mesh.orbit' '/login'), (InReq 'in mesh dl' 'mesh.orbit' '/meshagents?id=4&meshid=x'),
        (InReq 'in zabbix' 'zabbix.orbit' '/'),
        (InReq 'in spoof' 'orbit' '/api/agent/update-check' 'GET' @{ headers = @{ 'X-Orbit-Door-Cert' = $goodFp; 'X-Orbit-Entrance' = 'office' } }),
        (InReq 'in no proxy' 'orbit' '/api/health' 'GET' @{ proxy = $null })
    )
    $r = Invoke-Probes $specs
    foreach ($n in 'health', 'check', 'report', 'shot', 'enroll') {
        $x = $r["in $n"]
        Add-Result "inside end: the PC's own call '$n' reaches the backend, marked outside" ($x.kind -eq 'http' -and $x.status -eq 200 -and $x.body -like "BACKEND * $outside") (Show $x)
    }
    foreach ($n in 'dash', 'login', 'devices', 'tunnel', 'cert', 'trick', 'exe') {
        $x = $r["in $n"]
        Add-Result "inside end: '$n' is refused" ($x.kind -eq 'http' -and $x.status -eq 403 -and $x.body -notmatch 'BACKEND|ORBIT-DASHBOARD') (Show $x)
    }
    foreach ($n in 'agent', 'relay') {
        $x = $r["in mesh $n"]
        Add-Result "inside end: MeshCentral's $n connection is passed" ($x.kind -eq 'http' -and $x.body -like 'MESH GET /*') (Show $x)
    }
    foreach ($n in 'ui', 'login', 'dl') {
        $x = $r["in mesh $n"]
        Add-Result "inside end: MeshCentral's '$n' is not served" ($x.kind -eq 'http' -and $x.status -eq 404 -and $x.body -notmatch 'MESH') (Show $x)
    }
    $x = $r['in zabbix']
    Add-Result 'inside end: the Zabbix web UI is not served' (-not ($x.kind -eq 'http' -and $x.body -match 'ZABBIX')) (Show $x)
    $x = $r['in spoof']
    Add-Result 'inside end: a PC''s own X-Orbit-Door-Cert is removed, the mark is "outside"' ($x.kind -eq 'http' -and $x.body -eq "BACKEND GET /api/agent/update-check $outside") (Show $x)
    $x = $r['in no proxy']
    Add-Result 'inside end: a connection without the PROXY line is dropped' ($x.kind -in @('reset', 'handshake_failed', 'error')) (Show $x)
    $tls2 = Get-Content -LiteralPath (Join-Path $Root 'logs\tls.log') -Raw -ErrorAction SilentlyContinue
    Add-Result 'inside end: its handshake errors carry port 0 (never counted as attacks)' ($tls2 -notmatch 'from 203\.0\.113\.9:0: .*certificate') ''

    # ---- 6. office (443): unchanged
    $specs = @(
        @{ name = 'off dash'; port = $pOffice; sni = 'orbit'; path = '/' },
        @{ name = 'off login'; port = $pOffice; sni = 'orbit'; path = '/api/auth/login'; method = 'POST' },
        @{ name = 'off forged'; port = $pOffice; sni = 'orbit'; path = '/api/door/tunnel?to=web'; headers = @{ 'X-Orbit-Entrance' = 'outside'; 'X-Orbit-Door-Cert' = $goodFp } },
        @{ name = 'off mesh'; port = $pOffice; sni = 'mesh.orbit'; path = '/login' },
        @{ name = 'off zabbix'; port = $pOffice; sni = 'zabbix.orbit'; path = '/' },
        @{ name = 'off proxy'; port = $pOffice; sni = 'orbit'; path = '/api/health'; proxy = $PC }
    )
    $r = Invoke-Probes $specs
    $x = $r['off dash']; Add-Result 'office: the dashboard page is served' ($x.kind -eq 'http' -and $x.status -eq 200 -and $x.body -match 'ORBIT-DASHBOARD') (Show $x)
    $x = $r['off login']; Add-Result 'office: the sign-in API is passed (not marked outside)' ($x.body -eq 'BACKEND POST /api/auth/login') (Show $x)
    $x = $r['off forged']; Add-Result 'office: forged X-Orbit-Entrance and X-Orbit-Door-Cert are removed (no tunnel from inside)' ($x.body -eq 'BACKEND GET /api/door/tunnel?to=web') (Show $x)
    $x = $r['off mesh']; Add-Result 'office: MeshCentral''s web UI is passed' ($x.body -eq 'MESH GET /login') (Show $x)
    $x = $r['off zabbix']; Add-Result 'office: the Zabbix web UI is passed' ($x.body -eq 'ZABBIX GET /') (Show $x)
    $x = $r['off proxy']; Add-Result 'office: no PROXY protocol there (a PROXY line is not taken as an address)' ($x.kind -ne 'http' -or $x.body -notmatch '203\.0\.113\.9') (Show $x)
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
