#Requires -Version 5.1
<#
.SYNOPSIS
    The whole outside door on this PC, end to end, with the real pieces: the door client (agent/updater/OrbitDoor.ps1)
    -> the door guard (infra/host/Orbit-DoorGuard.ps1) -> Caddy with the real Caddyfile -> the real backend (uvicorn)
    -> the tunnel -> Caddy's inside-only end -> the backend again (Orbit API) or a stand-in Zabbix server.
    No admin, no VirtualBox, nothing on the live system: everything on 127.0.0.x and free ports, keys and certificates
    in the current user's store (removed at the end).

.DESCRIPTION
    Checks:
      - the backend's door CA is made by "python -m app.door_ca init" (as the door-ca job does) and Caddy trusts it;
      - a PC Orbit knows (approved, with its update identity) gets its certificate through the guard and the door;
      - a "PC program" talking TLS to orbit through the relay reaches /api/health and /api/agent/... (inside end),
        never the dashboard; a "Zabbix agent" reaches the Zabbix stand-in; the backend counts the tunnels;
      - the guard asks for the block list (the backend shows it running);
      - a failed handshake at the door is read from Caddy's log and counted for the address;
      - Revoke on the dashboard API ends an open tunnel at once and new ones are refused; the client then drops its
        certificate and gets "revoked" when it asks again.
    Needs Caddy (-CaddyExe, default C:\Users\<you>\tools\caddy\caddy.exe) and the backend's .venv (-Python). Without
    Caddy the test is skipped (exit 0).
#>
[CmdletBinding()]
param(
    [string]$CaddyExe = (Join-Path $env:USERPROFILE 'tools\caddy\caddy.exe'),
    [string]$Python
)

$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$Repo = Split-Path -Parent (Split-Path -Parent $Here)
$Backend = Join-Path $Repo 'backend'
if (-not $Python) { $Python = Join-Path $Backend '.venv\Scripts\python.exe' }
$script:Results = New-Object System.Collections.Generic.List[object]
function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Name = $Name; Ok = $Ok; Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}
if (-not (Test-Path -LiteralPath $CaddyExe)) { Write-Host "SKIPPED: Caddy not found ($CaddyExe)." -ForegroundColor Yellow; exit 0 }
if (-not (Test-Path -LiteralPath $Python)) { Write-Host "SKIPPED: the backend's Python not found ($Python)." -ForegroundColor Yellow; exit 0 }
function Get-FreePort {
    $l = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    $l.Start(); $p = $l.LocalEndpoint.Port; $l.Stop(); return $p
}
function Wait-Port([string]$HostName, [int]$Port, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $c = New-Object Net.Sockets.TcpClient
        try { $c.Connect($HostName, $Port); return $true } catch { Start-Sleep -Milliseconds 300 } finally { $c.Close() }
    }
    return $false
}

$Root = Join-Path $env:TEMP ('orbit-door-e2e-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$RootFwd = $Root.Replace('\', '/')
foreach ($d in 'ca', 'pub', 'logs', 'ui', 'pc-data', 'pc-program', 'vmroot', 'caddy-data', 'caddy-config') { New-Item -ItemType Directory -Path (Join-Path $Root $d) -Force | Out-Null }
$procs = @()
$oldEnv = @{}
$madeThumbs = New-Object System.Collections.Generic.List[string]
$relays = @()
$state = $null
try {
    $pBackend = Get-FreePort; $pOffice = Get-FreePort; $pDoor = Get-FreePort; $pInside = Get-FreePort; $pHttp = Get-FreePort
    $pZabbix = Get-FreePort; $pMesh = Get-FreePort; $pGuard = Get-FreePort; $pLocalZbx = Get-FreePort
    $identity = 'cd' * 32
    $deviceKey = 'KEY-E2E-DOOR-1'

    # ---- the backend: CA (as the door-ca job), database with one approved PC, then uvicorn
    $env1 = @{
        ORBIT_ENV = 'dev'; ORBIT_DATABASE_URL = "sqlite:///$RootFwd/orbit.db"; ORBIT_SECRET_KEY = 'e2e-door-test-secret-key-0123456789abcdef'
        ORBIT_AUTO_MIGRATE = 'false'; ORBIT_AUTO_SEED = 'false'; ORBIT_DATA_SOURCE = 'demo'; ORBIT_CONTROL_LOOPS = 'false'
        ORBIT_REFRESH_SECONDS = '0'; ORBIT_DOOR_CA_DIR = "$RootFwd/ca"; ORBIT_DOOR_PUB_DIR = "$RootFwd/pub"; ORBIT_DOOR_LOG_DIR = "$RootFwd/logs"
        ORBIT_DOOR_WEB_TARGET = "127.0.0.1:$pInside"; ORBIT_DOOR_ZABBIX_TARGET = "127.0.0.1:$pZabbix"; ORBIT_DOOR_LOOP = 'true'
        # This test runs on 127.0.0.x: count those addresses too (on the VM, 127.0.0.0/8 and the NAT are never counted).
        ORBIT_DOOR_IGNORE_NETS = '10.0.2.0/24'; ORBIT_POLICY_KEY_DIR = "$RootFwd/policy-key"; ORBIT_PUBLIC_URL = "https://orbit:$pOffice"
        PYTHONIOENCODING = 'utf-8'; PYTHONPATH = $Backend
    }
    foreach ($k in $env1.Keys) { $oldEnv[$k] = [Environment]::GetEnvironmentVariable($k, 'Process'); [Environment]::SetEnvironmentVariable($k, $env1[$k], 'Process') }
    Push-Location $Backend
    try {
        $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        $ca = @(& $Python -m app.door_ca init --ca-dir "$RootFwd/ca" --pub-dir "$RootFwd/pub" 2>&1)
        $seed = @'
import sys
from sqlalchemy import select
from app.config import get_settings
from app.db import Base, make_engine, make_sessionmaker
from app import door_models  # noqa: F401 (the door tables)
from app.models import AgentUpdateStatus, Branch, Device, Room
from app.setup import identity_hash
s = get_settings()
engine = make_engine(s.database_url)
Base.metadata.create_all(engine)
with make_sessionmaker(engine)() as db:
    b = Branch(name="Branch 2", code="BR2"); db.add(b); db.flush()
    r = Room(branch_id=b.id, name="Floor 1", code="F1"); db.add(r); db.flush()
    d = Device(device_key=sys.argv[1], serial=sys.argv[1], hostname="LAPTOP-E2E", type="pc", state="approved", discovered_by="agent", room_id=r.id)
    db.add(d); db.flush()
    db.add(AgentUpdateStatus(device_id=d.id, secret_hash=identity_hash(sys.argv[2]), checks=0, last_ip=""))
    db.commit()
    print("device", d.id)
'@
        $seedFile = Join-Path $Root 'seed.py'
        [IO.File]::WriteAllText($seedFile, $seed, (New-Object Text.UTF8Encoding($false)))
        $sd = @(& $Python $seedFile $deviceKey $identity 2>&1)
        $ErrorActionPreference = $old
    } finally { Pop-Location }
    Add-Result 'door CA made by "python -m app.door_ca init" (the door-ca job)' (($ca -join ' ') -match 'made a new door CA' -and (Test-Path (Join-Path $Root 'pub\door-ca.crt'))) ($ca -join ' ')
    $deviceId = [int](($sd | Where-Object { "$_" -match '^device (\d+)$' } | ForEach-Object { $Matches[1] }) | Select-Object -First 1)
    if (-not $deviceId) { throw "seed failed: $($sd -join ' ')" }

    $upsi = New-Object Diagnostics.ProcessStartInfo($Python, ("-m uvicorn app.main:app --host 127.0.0.1 --port $pBackend --proxy-headers --forwarded-allow-ips 127.0.0.1 --log-level warning"))
    $upsi.WorkingDirectory = $Backend; $upsi.UseShellExecute = $false; $upsi.CreateNoWindow = $true
    $upsi.RedirectStandardError = $true; $upsi.RedirectStandardOutput = $true
    foreach ($k in $env1.Keys) { $upsi.EnvironmentVariables[$k] = $env1[$k] }
    $uv = [Diagnostics.Process]::Start($upsi); $procs += $uv
    $uvErr = New-Object System.Collections.Concurrent.ConcurrentQueue[string]
    $null = Register-ObjectEvent -InputObject $uv -EventName ErrorDataReceived -Action { if ($EventArgs.Data) { $Event.MessageData.Enqueue($EventArgs.Data) } } -MessageData $uvErr
    $uv.BeginErrorReadLine(); $uv.BeginOutputReadLine()

    # ---- stand-ins: Zabbix (echo) and MeshCentral (unused here)
    $stub = @'
import socket, sys, threading
def echo(c):
    with c:
        while True:
            d = c.recv(65536)
            if not d:
                return
            c.sendall(b"ZBX:" + d)
srv = socket.socket(); srv.bind(("127.0.0.1", int(sys.argv[1]))); srv.listen(16)
print("ready", flush=True)
while True:
    c, _ = srv.accept()
    threading.Thread(target=echo, args=(c,), daemon=True).start()
'@
    $stubFile = Join-Path $Root 'zabbix.py'
    [IO.File]::WriteAllText($stubFile, $stub, (New-Object Text.UTF8Encoding($false)))
    $zpsi = New-Object Diagnostics.ProcessStartInfo($Python, ('-I "{0}" {1}' -f $stubFile, $pZabbix))
    $zpsi.UseShellExecute = $false; $zpsi.RedirectStandardOutput = $true; $zpsi.CreateNoWindow = $true
    $zb = [Diagnostics.Process]::Start($zpsi); $procs += $zb
    if ($zb.StandardOutput.ReadLine() -ne 'ready') { throw 'the Zabbix stand-in did not start' }

    # ---- Caddy with the real Caddyfile on local ports
    [IO.File]::WriteAllText((Join-Path $Root 'ui\index.html'), '<html>ORBIT-DASHBOARD</html>')
    $text = [IO.File]::ReadAllText((Join-Path $Repo 'infra\caddy\Caddyfile'))
    $text = $text.Replace("`tskip_install_trust", "`tskip_install_trust`n`tadmin off`n`thttps_port $pOffice`n`thttp_port $pHttp")
    $text = $text.Replace(':8444 {', ":$pDoor {").Replace(':8445 {', ":$pInside {")
    $text = $text.Replace('/etc/caddy/door/door-ca.crt', "$RootFwd/pub/door-ca.crt").Replace('/var/log/orbit-door/', "$RootFwd/logs/")
    $text = $text.Replace('orbit-backend:8000', "127.0.0.1:$pBackend").Replace('meshcentral:4430', "127.0.0.1:$pMesh").Replace('zabbix-web:8080', "127.0.0.1:$pMesh")
    $text = $text.Replace('root * /srv/orbit-ui', "root * `"$RootFwd/ui`"")
    $cf = Join-Path $Root 'Caddyfile'
    [IO.File]::WriteAllText($cf, $text, (New-Object Text.UTF8Encoding($false)))
    $cenv = @{ ORBIT_SITE_NAME = 'orbit'; ORBIT_HOST_IPS = '127.0.0.1'; MESH_SITE_NAME = 'mesh.orbit'; ZABBIX_SITE_NAME = 'zabbix.orbit'; N8N_SITE_NAME = 'n8n.orbit'
        MESH_TLS_MODE = 'internal'; XDG_DATA_HOME = (Join-Path $Root 'caddy-data'); XDG_CONFIG_HOME = (Join-Path $Root 'caddy-config') }
    $cpsi = New-Object Diagnostics.ProcessStartInfo($CaddyExe, ('run --config "{0}" --adapter caddyfile' -f $cf))
    $cpsi.UseShellExecute = $false; $cpsi.RedirectStandardError = $true; $cpsi.RedirectStandardOutput = $true; $cpsi.CreateNoWindow = $true
    foreach ($k in $cenv.Keys) { $cpsi.EnvironmentVariables[$k] = $cenv[$k] }
    $caddy = [Diagnostics.Process]::Start($cpsi); $procs += $caddy
    $null = $caddy.StandardError.ReadToEndAsync(); $null = $caddy.StandardOutput.ReadToEndAsync()
    if (-not (Wait-Port '127.0.0.1' $pBackend 60)) { $e = @(); $l = $null; while ($uvErr.TryDequeue([ref]$l)) { $e += $l }; throw "the backend did not start: $(($e | Select-Object -Last 5) -join ' | ')" }
    if (-not (Wait-Port '127.0.0.1' $pOffice 40)) { throw 'Caddy did not start' }
    $rootCrt = Join-Path $Root 'caddy-data\caddy\pki\authorities\local\root.crt'
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline -and -not (Test-Path -LiteralPath $rootCrt)) { Start-Sleep -Milliseconds 300 }
    Copy-Item -LiteralPath $rootCrt -Destination (Join-Path $Root 'pc-program\orbit-root-ca.crt')
    Copy-Item -LiteralPath $rootCrt -Destination (Join-Path $Root 'vmroot\orbit-root-ca.crt')
    $rootCa = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $rootCrt

    # ---- the door guard in front (127.0.0.2 = "the office's public address" here)
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    New-Item -ItemType Directory -Path (Join-Path $Root 'vmroot\control') -Force | Out-Null
    Copy-Item -LiteralPath $rootCrt -Destination (Join-Path $Root 'vmroot\control\orbit-root-ca.crt')
    $gargs = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -ListenAddress 127.0.0.2 -ListenPort {1} -UpstreamPort {2} -VmRoot "{3}" -RunSeconds 600 -PollSeconds 2' -f (Join-Path $Repo 'infra\host\Orbit-DoorGuard.ps1'), $pGuard, $pDoor, (Join-Path $Root 'vmroot')
    $guard = Start-Process -FilePath $ps -ArgumentList $gargs -WindowStyle Hidden -PassThru; $procs += $guard
    if (-not (Wait-Port '127.0.0.2' $pGuard 40)) { throw 'the door guard did not start' }

    # ---- the PC: the door client's functions with this PC's settings (outside the office)
    $pcData = Join-Path $Root 'pc-data'
    [IO.File]::WriteAllText((Join-Path $pcData 'update-id.txt'), $identity)
    $inst = [ordered]@{ version = '0.3.2'; server_ip = '127.0.0.2'; public_ip = '127.0.0.2'; dashboard = "https://orbit:$pGuard"; server_active = "orbit:$pLocalZbx"
        device_key = $deviceKey; ca_thumbprint = $rootCa.Thumbprint }
    [IO.File]::WriteAllText((Join-Path $pcData 'installed.json'), (ConvertTo-Json $inst))
    . (Join-Path $Repo 'agent\updater\OrbitDoor.ps1') -NoRun -UserStore -DataDir $pcData -ProgramDir (Join-Path $Root 'pc-program') -HostsFile (Join-Path $Root 'hosts') -OfficeServers @('127.0.0.9')
    Import-DoorType
    $cfg = Get-DoorConfig
    if (-not $cfg.Ok) { throw "PC config: $($cfg.Error)" }
    [OrbitDoorClient.Door]::PinnedCa = $cfg.Ca
    Add-Result 'the PC sees the door as Orbit (through the guard, pinned TLS)' ([OrbitDoorClient.Door]::IsOrbit('127.0.0.2', $pGuard, 8000))
    Add-Result 'the PC is outside (no office address answers)' ($null -eq (Find-OfficeServer -Config $cfg -TimeoutMs 800))

    $state = @{}
    $relays = @(New-DoorRelays -Config $cfg)
    $st = Invoke-DoorStep -Config $cfg -State $state -Relays $relays
    if ($state['thumbprint']) { $madeThumbs.Add([string]$state['thumbprint']) }
    Add-Result 'the PC gets its door certificate from the real backend (scope full)' ($st -eq 'issued' -and $state['scope'] -eq 'full' -and $relays[0].Certificate) "$st $($state['last_error'])"
    Add-Result 'the Orbit names point at 127.0.0.1' ((Get-DoorHostsIp) -eq '127.0.0.1')

    # A "PC program" (the updater, Orbit Live, the tray...): TLS to orbit through the relay, pinned to Orbit's root.
    function Invoke-Program([string]$Path, [int]$Port = $pGuard) {
        $a = [OrbitDoorClient.Door]::Request('127.0.0.1', $Port, 'orbit', 'GET', $Path, $null, $null, $null, 15000)
        return $a
    }
    $a = Invoke-Program '/api/health'
    Add-Result 'a PC program reaches Orbit''s /api/health through the tunnel' ($a.Status -eq 200 -and $a.Text -match '"status":"ok"') "$($a.Status) $($a.Error) $($a.Text)"
    $a = Invoke-Program '/api/agent/update-check?device_key=x&version=0.3.2'
    Add-Result 'a PC program reaches /api/agent/ (the backend answers: no identity sent)' ($a.Status -eq 401 -and $a.Text -match 'agent_auth_required') "$($a.Status) $($a.Text)"
    $a = Invoke-Program '/'
    Add-Result 'through the tunnel the dashboard is still refused (inside end: agents only)' ($a.Status -eq 403 -and $a.Text -notmatch 'ORBIT-DASHBOARD') "$($a.Status)"
    $a = Invoke-Program '/api/auth/me'
    Add-Result 'through the tunnel the dashboard API is refused' ($a.Status -eq 403) "$($a.Status)"

    # A "Zabbix agent": plain TCP to 127.0.0.1:<zabbix port> -> the tunnel -> the Zabbix stand-in.
    $zc = New-Object Net.Sockets.TcpClient('127.0.0.1', $pLocalZbx)
    $zc.ReceiveTimeout = 10000
    $zs = $zc.GetStream()
    $msg = [Text.Encoding]::ASCII.GetBytes('ZBXD-hello')
    $zs.Write($msg, 0, $msg.Length)
    $buf = New-Object byte[] 64
    $n = $zs.Read($buf, 0, 64)
    Add-Result 'a Zabbix agent reaches the Zabbix server through the same door (no second port)' ([Text.Encoding]::ASCII.GetString($buf, 0, $n) -eq 'ZBX:ZBXD-hello') ([Text.Encoding]::ASCII.GetString($buf, 0, $n))

    # The dashboard side: sign in on the office port, look at the door.
    $jar = Join-Path $Root 'cookies.txt'
    function Invoke-Api([string]$Method, [string]$Path, [string]$Body) {
        $cargs = @('-sk', '--max-time', '15', '-c', $jar, '-b', $jar, '--resolve', "orbit:${pOffice}:127.0.0.1", '-X', $Method, '-H', 'Content-Type: application/json', '-w', "`n%{http_code}")
        if ($Body) { $bf = Join-Path $Root 'body.json'; [IO.File]::WriteAllText($bf, $Body); $cargs += @('--data-binary', "@$bf") }
        $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { $out = @(& curl.exe @cargs "https://orbit:$pOffice$Path" 2>$null) } finally { $ErrorActionPreference = $old }
        $code = [int]$out[-1]
        $txt = if ($out.Count -gt 1) { ($out[0..($out.Count - 2)] -join "`n") } else { '' }
        $json = $null; try { $json = $txt | ConvertFrom-Json } catch { }
        return [pscustomobject]@{ Code = $code; Text = $txt; Json = $json }
    }
    $r = Invoke-Api 'POST' '/api/auth/login' '{"username":"admin","password":"orbit-admin-123"}'
    Add-Result 'dashboard: sign in (office port)' ($r.Code -eq 200) "$($r.Code)"
    Start-Sleep -Seconds 3   # the guard has asked for its list by now
    $s = Invoke-Api 'GET' '/api/door/status'
    Add-Result 'dashboard: the door is ready, the guard reports, 1 PC with a certificate' ($s.Code -eq 200 -and $s.Json.ready -and $s.Json.guard.running -and $s.Json.certificates.active -eq 1) "$($s.Code) guard=$($s.Json.guard.running) active=$($s.Json.certificates.active)"
    $card = Invoke-Api 'GET' "/api/devices/$deviceId/door"
    Add-Result 'dashboard: the PC''s card shows the certificate and its use' ($card.Json.state -eq 'active' -and $card.Json.certificates[0].uses -ge 2) "$($card.Json.state) uses=$($card.Json.certificates[0].uses)"

    # A failed handshake at the door (a certificate from another CA) is read from Caddy's log and counted.
    $bad = @'
import datetime, socket, ssl, sys
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
k = ec.generate_private_key(ec.SECP256R1())
n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "not a door certificate")])
now = datetime.datetime.now(datetime.timezone.utc)
c = x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key()).serial_number(1).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1)).sign(k, hashes.SHA256())
open(sys.argv[2] + "/bad.crt", "wb").write(c.public_bytes(serialization.Encoding.PEM))
open(sys.argv[2] + "/bad.key", "wb").write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
ctx.load_cert_chain(sys.argv[2] + "/bad.crt", sys.argv[2] + "/bad.key")
try:
    t = ctx.wrap_socket(socket.create_connection(("127.0.0.2", int(sys.argv[1])), timeout=5), server_hostname="orbit")
    t.sendall(b"GET /api/door/tunnel?to=web HTTP/1.1\r\nHost: orbit\r\n\r\n"); print("answer", t.recv(100))
except Exception as e:
    print("refused", type(e).__name__)
'@
    $badFile = Join-Path $Root 'bad.py'
    [IO.File]::WriteAllText($badFile, $bad, (New-Object Text.UTF8Encoding($false)))
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $bo = @(& $Python -I $badFile $pGuard $RootFwd 2>&1)
    $ErrorActionPreference = $old
    Add-Result 'a foreign certificate is refused at the door (TLS handshake)' (($bo -join ' ') -match 'refused') ($bo -join ' ')
    $deadline = (Get-Date).AddSeconds(25)
    do { Start-Sleep -Seconds 2; $s = Invoke-Api 'GET' '/api/door/status' } until ($s.Json.refused_24h -ge 1 -or (Get-Date) -gt $deadline)
    $reasons = @($s.Json.top_refused | ForEach-Object { $_.reasons | ForEach-Object { $_.reason } })
    Add-Result 'the backend read it from Caddy''s log and counted it for the address' ($s.Json.refused_24h -ge 1 -and $reasons -contains 'bad_certificate') "refused_24h=$($s.Json.refused_24h) $($reasons -join ',')"

    # The scan the firewall team runs from outside (infra/tools/Test-OrbitDoorFromOutside.ps1), here against the guard.
    $closed1 = Get-FreePort; $closed2 = Get-FreePort
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $scan = @(& $ps -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Repo 'infra\tools\Test-OrbitDoorFromOutside.ps1') -PublicAddress 127.0.0.2 -Port $pGuard -OtherPorts "$closed1,$closed2" -OrbitRootCa $rootCrt 2>&1)
    $scanExit = $LASTEXITCODE
    $ErrorActionPreference = $old
    Add-Result 'the outside scan script passes against the door (only the door answers; nothing useful without a certificate)' ($scanExit -eq 0) $(if ($scanExit -eq 0) { ($scan | Where-Object { "$_" -match '^Result' }) -join '' } else { (@($scan | Where-Object { "$_" -match '^FAIL' }) + @($scan | Select-Object -Last 4)) -join ' | ' })

    # Revoke: an open tunnel ends at once; new ones are refused; the client drops its certificate.
    $zs.Write($msg, 0, $msg.Length); [void]$zs.Read($buf, 0, 64)   # the Zabbix tunnel is still open
    $r = Invoke-Api 'POST' "/api/devices/$deviceId/door/revoke" '{"reason":"E2E test: laptop lost"}'
    Add-Result 'dashboard: Revoke' ($r.Code -eq 200 -and $r.Json.state -eq 'revoked') "$($r.Code) $($r.Text)"
    $t0 = Get-Date
    $closed = $false
    try { $zs.ReadTimeout = 10000; $closed = ($zs.Read($buf, 0, 64) -le 0) } catch { $closed = $true }
    $took = ((Get-Date) - $t0).TotalSeconds
    Add-Result 'the open Zabbix tunnel was closed by the revoke (not after a timeout)' ($closed -and $took -lt 5) ("{0:N1} s" -f $took)
    $zc.Close()
    $a = Invoke-Program '/api/health'
    Add-Result 'new tunnels are refused after the revoke' ($a.Status -ne 200) "$($a.Status) $($a.Error)"
    Start-Sleep -Milliseconds 500
    $st2 = Invoke-DoorStep -Config $cfg -State $state -Relays $relays
    Add-Result 'the client drops its certificate and is told "revoked" when it asks again' ($st2 -eq 'revoked' -and -not $state['thumbprint']) "$st2 $($state['last_error']) $($state['dropped_why'])"
    $s = Invoke-Api 'GET' '/api/alerts?status=open'
    $al = @($s.Json | ForEach-Object { if ($_.PSObject.Properties['items']) { $_.items } else { $_ } } | Where-Object { $_.rule -eq 'door.revoked_use' })
    Add-Result 'Alerts: "a revoked PC tried to use the outside door" (critical)' ($al.Count -ge 1 -and $al[0].severity -eq 'critical') "$($s.Code) $($al.Count)"
} catch {
    Add-Result 'test run' $false ($_.Exception.Message + ' @ ' + $_.InvocationInfo.ScriptLineNumber)
} finally {
    foreach ($r in $relays) { try { $r.Stop() } catch { } }
    foreach ($p in $procs) { try { if (-not $p.HasExited) { $p.Kill() } } catch { } }
    Get-EventSubscriber -ErrorAction SilentlyContinue | Unregister-Event -ErrorAction SilentlyContinue
    if ('OrbitDoorClient.Keys' -as [type]) {
        foreach ($t in [OrbitDoorClient.Keys]::AllDoorThumbprints($false)) { try { [OrbitDoorClient.Keys]::Remove($t, $null, $false) } catch { } }
        # The keys of the in-memory state (current and pending), and of the saved one.
        $keys = @()
        if ($state) { $keys += @($state['key_name'], $state['pending_key']) }
        try { $st0 = Read-DoorState; if ($st0) { foreach ($k in 'key_name', 'pending_key') { if ($st0.PSObject.Properties[$k]) { $keys += $st0.$k } } } } catch { }
        foreach ($k in @($keys | Where-Object { $_ } | Select-Object -Unique)) { try { [OrbitDoorClient.Keys]::Remove($null, [string]$k, $false) } catch { } }
    }
    foreach ($k in $oldEnv.Keys) { [Environment]::SetEnvironmentVariable($k, $oldEnv[$k], 'Process') }
    Start-Sleep -Milliseconds 500
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
