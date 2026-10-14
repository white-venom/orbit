#Requires -Version 5.1
<#
.SYNOPSIS
    Offline test of the outside door's guard (infra/host/Orbit-DoorGuard.ps1) and the host helpers that start and stop
    it (OrbitVM.Common.ps1). No admin, no VirtualBox, nothing on the live system: everything on 127.0.0.x.

.DESCRIPTION
    1. The host scripts parse.
    2. The guard's logic: the PROXY line, the block list answer (complete / incomplete / limits), admission (blocked,
       open connections per address, new connections per minute).
    3. A real guard process in front of a stand-in for the VM (Python): it hands connections over with the caller's
       address first; asks for the block list through the "door" from 127.0.0.1 with its counters; refuses a blocked
       address and an address over its limit before anything reaches the VM; closes a connection that sends nothing;
       closes connections when the VM doesn't answer.
    4. Start-OrbitDoorGuard / Get-OrbitDoorGuardProcess / Stop-OrbitDoorGuard (what the watchdog uses).
    Python: -Python, else the repo's backend\.venv (needs the "cryptography" package for the stand-in's certificate).
#>
[CmdletBinding()]
param([string]$Python)

$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$HostDir = Split-Path -Parent $Here
$Repo = Split-Path -Parent (Split-Path -Parent $HostDir)
if (-not $Python) { $Python = Join-Path $Repo 'backend\.venv\Scripts\python.exe' }
$script:Results = New-Object System.Collections.Generic.List[object]
function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Name = $Name; Ok = $Ok; Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}
function Get-FreePort {
    $l = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    $l.Start(); $p = $l.LocalEndpoint.Port; $l.Stop(); return $p
}

# ---- 1. parse
foreach ($f in 'Orbit-DoorGuard.ps1', 'OrbitVM.Common.ps1', 'Orbit-VMControl.ps1', 'Invoke-OrbitVMControl.ps1', 'Setup-OrbitHost.ps1', 'Test-OrbitDoor.ps1') {
    $tokens = $null; $errs = $null
    [void][Management.Automation.Language.Parser]::ParseFile((Join-Path $HostDir $f), [ref]$tokens, [ref]$errs)
    Add-Result "parse: $f" (@($errs).Count -eq 0) (@($errs | ForEach-Object { $_.Message }) -join '; ')
}

# ---- 2. the guard's logic (the C# type, compiled here)
. (Join-Path $HostDir 'Orbit-DoorGuard.ps1')
$G = [OrbitDoorGuard.Guard]
$c = New-Object Net.IPEndPoint([Net.IPAddress]::Parse('203.0.113.9'), 51515)
$l = New-Object Net.IPEndPoint([Net.IPAddress]::Parse('192.168.5.67'), 8444)
Add-Result 'PROXY line, IPv4' ($G::ProxyLine($c, $l) -eq "PROXY TCP4 203.0.113.9 192.168.5.67 51515 8444`r`n") $G::ProxyLine($c, $l)
$m = New-Object Net.IPEndPoint([Net.IPAddress]::Parse('::ffff:203.0.113.9'), 5)
$l6 = New-Object Net.IPEndPoint([Net.IPAddress]::Parse('::ffff:192.168.5.67'), 8444)
Add-Result 'PROXY line, IPv4 seen as IPv6 (mapped)' ($G::ProxyLine($m, $l6) -eq "PROXY TCP4 203.0.113.9 192.168.5.67 5 8444`r`n") $G::ProxyLine($m, $l6)

$t = New-Object OrbitDoorGuard.Guard -ArgumentList '127.0.0.1', 1, '127.0.0.1', 2, (Join-Path $env:TEMP 'orbit-guard-unit.log'), 'test'
$now = [datetime]::UtcNow
$epoch = [long]($now - [datetime]'1970-01-01Z').TotalSeconds
$n = $t.ApplyList("orbit-door-guard 1`nnow $epoch`nlimit per_ip_open 2`nlimit per_ip_per_minute 3`nblock 198.51.100.7 $($epoch + 600)`nblock 198.51.100.8 $($epoch - 5)`nend`n", $now)
Add-Result 'block list: blocks in force are taken, ended ones dropped, limits read' ($n -eq 1 -and $t.PerIpOpen -eq 2 -and $t.PerIpPerMinute -eq 3) "n=$n open=$($t.PerIpOpen) rate=$($t.PerIpPerMinute)"
$threw = $false; try { [void]$t.ApplyList("orbit-door-guard 1`nblock 198.51.100.9 $($epoch + 600)`n", $now) } catch { $threw = $true }
Add-Result 'block list: an incomplete answer is refused (the old list stays)' ($threw -and $t.IsBlocked('198.51.100.7', $now) -and -not $t.IsBlocked('198.51.100.9', $now))
$threw = $false; try { [void]$t.ApplyList("<html>login</html>", $now) } catch { $threw = $true }
Add-Result 'block list: something else than the guard answer is refused' $threw
Add-Result 'admission: a blocked address is refused' ($t.Admit('198.51.100.7', $now) -eq 'blocked')
$a1 = $t.Admit('198.51.100.20', $now); $a2 = $t.Admit('198.51.100.20', $now); $a3 = $t.Admit('198.51.100.20', $now)
Add-Result 'admission: open connections per address' ($null -eq $a1 -and $null -eq $a2 -and $a3 -eq 'open') "$a1/$a2/$a3"
$t.Release('198.51.100.20'); $a4 = $t.Admit('198.51.100.20', $now); $t.Release('198.51.100.20'); $t.Release('198.51.100.20')
$a5 = $t.Admit('198.51.100.20', $now)
Add-Result 'admission: new connections per minute' ($null -eq $a4 -and $a5 -eq 'rate') "$a4/$a5"
$threw = $false; $msg = ''; try { [void]$t.Ask('orbit', 500) } catch { $threw = $true; $msg = $_.Exception.Message }
Add-Result 'L8: without the pinned Orbit root CA no block list is asked for or loaded' ($threw -and $msg -match 'pinned') $msg
Add-Result 'L9/M4: default limits (50 open per address; a branch of ~60 PCs fits the per-minute limit)' ((New-Object OrbitDoorGuard.Guard -ArgumentList '127.0.0.1', 1, '127.0.0.1', 2, (Join-Path $env:TEMP 'orbit-guard-unit2.log'), 'test') | ForEach-Object { $_.PerIpOpen -eq 50 -and $_.PerIpPerMinute -ge 1200 -and $_.NeverBlockOpen -ge 200 })
$u = New-Object OrbitDoorGuard.Guard -ArgumentList '127.0.0.1', 1, '127.0.0.1', 2, (Join-Path $env:TEMP 'orbit-guard-unit3.log'), 'test'
[void]$u.ApplyList("orbit-door-guard 1`nnow $epoch`nlimit per_ip_open 2`nlimit per_ip_per_minute 3`nlimit never_block_open 6`nneverblock 198.51.100.64/28`nneverblock 203.0.113.5`nneverblock 0.0.0.0/0`nend`n", $now)
$nb = 1..5 | ForEach-Object { $u.Admit('198.51.100.70', $now) }
$nb6 = 1..2 | ForEach-Object { $u.Admit('198.51.100.70', $now) }
$one = $u.Admit('203.0.113.5', $now)
$plain = 1..3 | ForEach-Object { $u.Admit('192.0.2.9', $now) }
$other = $u.Admit('203.0.113.6', $now)
Add-Result 'M4: never-block addresses skip the per-minute limit (higher open cap); others do not; /0 is ignored' (@($nb | Where-Object { $null -ne $_ }).Count -eq 0 -and $null -eq $nb6[0] -and $nb6[1] -eq 'open' -and $null -eq $one -and $plain[2] -eq 'open' -and $null -eq $other) "$($nb -join ',')/$($nb6 -join ',')/$one/$($plain -join ',')/$other"
$q = $t.ReportQuery()
Add-Result 'report: counters and the refused addresses go with the question' ($q -match '^v=test&port=1&up=\d+&open=\d+&accepted=3&refused=2&blocked=1&top=' -and $q -match '198\.51\.100\.20%3A2') $q
Add-Result 'report: the refused list starts again after each report' ($t.ReportQuery() -notmatch 'top=')

# ---- 3. a real guard in front of a stand-in VM
$Root = Join-Path $env:TEMP ('orbit-guard-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$procs = @()
try {
    if (-not (Test-Path -LiteralPath $Python)) { throw "Python not found ($Python); give -Python" }
    $stub = @'
import datetime, socket, ssl, sys, threading, time
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
root = sys.argv[1]
key = ec.generate_private_key(ec.SECP256R1())
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "orbit")])
now = datetime.datetime.now(datetime.timezone.utc)
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("orbit")]), critical=False).sign(key, hashes.SHA256()))
open(root + "/stub.crt", "wb").write(cert.public_bytes(serialization.Encoding.PEM))
open(root + "/stub.key", "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(root + "/stub.crt", root + "/stub.key")
lock = threading.Lock()
def note(fname, text):
    with lock:
        with open(root + "/" + fname, "a", encoding="utf-8") as f:
            f.write(text + "\n")
def read_line(c):
    b = b""
    while not b.endswith(b"\r\n") and len(b) < 200:
        ch = c.recv(1)
        if not ch:
            return None
        b += ch
    return b[:-2].decode("ascii", "replace")
def handle(c):
    try:
        line = read_line(c)
        if line is None:
            return
        if line.startswith("PROXY TCP4 127.0.0.1 127.0.0.1 0 "):
            s = ctx.wrap_socket(c, server_side=True)
            req = b""
            while b"\r\n\r\n" not in req:
                d = s.recv(4096)
                if not d:
                    return
                req += d
            note("queries.log", req.split(b"\r\n")[0].decode())
            t = int(time.time())
            body = f"orbit-door-guard 1\nnow {t}\nlimit per_ip_open 3\nlimit per_ip_per_minute 600\nneverblock 127.0.0.6/32\nblock 127.0.0.2 {t + 600}\nend\n".encode()
            s.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
            s.close()
            return
        note("proxies.log", line)
        while True:
            d = c.recv(65536)
            if not d:
                return
            c.sendall(d)
    except OSError:
        pass
    finally:
        try:
            c.close()
        except OSError:
            pass
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.bind(("127.0.0.1", 0))
srv.listen(64)
print("ready", srv.getsockname()[1], flush=True)
while True:
    c, _ = srv.accept()
    threading.Thread(target=handle, args=(c,), daemon=True).start()
'@
    $stubFile = Join-Path $Root 'stub.py'
    [IO.File]::WriteAllText($stubFile, $stub, (New-Object Text.UTF8Encoding($false)))
    $psi = New-Object Diagnostics.ProcessStartInfo($Python, ('-I "{0}" "{1}"' -f $stubFile, $Root.Replace('\', '/')))
    $psi.UseShellExecute = $false; $psi.RedirectStandardOutput = $true; $psi.CreateNoWindow = $true
    $vm = [Diagnostics.Process]::Start($psi); $procs += $vm
    $ready = $vm.StandardOutput.ReadLine()
    if ($ready -notmatch '^ready (\d+)$') { throw "the stand-in VM did not start ($ready)" }
    $upPort = [int]$Matches[1]
    $listen = Get-FreePort
    $vmRoot = Join-Path $Root 'vmroot'
    New-Item -ItemType Directory -Path (Join-Path $vmRoot 'control') -Force | Out-Null
    # The stand-in's certificate is the pinned "Orbit root CA" (the guard loads no list without the pin file).
    Copy-Item -LiteralPath (Join-Path $Root 'stub.crt') -Destination (Join-Path $vmRoot 'control\orbit-root-ca.crt')
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $gargs = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -ListenAddress 127.0.0.1 -ListenPort {1} -UpstreamPort {2} -VmRoot "{3}" -RunSeconds 90 -PollSeconds 1 -FirstByteSeconds 2' -f (Join-Path $HostDir 'Orbit-DoorGuard.ps1'), $listen, $upPort, $vmRoot
    $gp = Start-Process -FilePath $ps -ArgumentList $gargs -WindowStyle Hidden -PassThru
    $procs += $gp
    . (Join-Path $HostDir 'OrbitVM.Common.ps1')
    $deadline = (Get-Date).AddSeconds(40)
    while ((Get-Date) -lt $deadline -and -not (Test-OrbitPortListening -Port $listen)) { Start-Sleep -Milliseconds 300 }
    Add-Result 'the guard listens' (Test-OrbitPortListening -Port $listen)
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline -and -not (Test-Path -LiteralPath (Join-Path $Root 'queries.log'))) { Start-Sleep -Milliseconds 300 }
    Start-Sleep -Seconds 2   # the block list is applied
    $qs = @(Get-Content -LiteralPath (Join-Path $Root 'queries.log') -ErrorAction SilentlyContinue)
    Add-Result 'it asks for the block list through the door, from 127.0.0.1, with its counters' ($qs.Count -ge 1 -and $qs[0] -match "^GET /api/door/guard\?v=1\.0\.0&port=$listen&up=\d+&open=\d+&accepted=\d+&refused=\d+&blocked=\d+ HTTP/1\.1$") ($qs | Select-Object -First 1)

    function Open-Conn([string]$From) {
        $s = New-Object Net.Sockets.Socket([Net.Sockets.AddressFamily]::InterNetwork, [Net.Sockets.SocketType]::Stream, [Net.Sockets.ProtocolType]::Tcp)
        $s.Bind((New-Object Net.IPEndPoint([Net.IPAddress]::Parse($From), 0)))
        $s.ReceiveTimeout = 5000
        $s.Connect('127.0.0.1', $listen)
        return $s
    }
    function Get-Echo($s, [string]$Text) {
        $b = [Text.Encoding]::ASCII.GetBytes($Text)
        [void]$s.Send($b)
        $buf = New-Object byte[] 256
        try { $n = $s.Receive($buf); return [Text.Encoding]::ASCII.GetString($buf, 0, $n) } catch { return "error: $($_.Exception.InnerException.Message)" }
    }
    function Test-Closed($s, [int]$WithinMs) {
        $s.ReceiveTimeout = $WithinMs
        $buf = New-Object byte[] 16
        try { $n = $s.Receive($buf); return ($n -eq 0) } catch [Net.Sockets.SocketException] { return ($_.Exception.SocketErrorCode -ne 'TimedOut') } catch { return ($_.Exception.InnerException -is [Net.Sockets.SocketException] -and $_.Exception.InnerException.SocketErrorCode -ne 'TimedOut') }
    }

    $s1 = Open-Conn '127.0.0.1'
    $echo = Get-Echo $s1 'hello door'
    $s1.Close()
    Start-Sleep -Milliseconds 300
    $px = @(Get-Content -LiteralPath (Join-Path $Root 'proxies.log') -ErrorAction SilentlyContinue)
    Add-Result 'a connection reaches the VM with the caller''s address first' ($echo -eq 'hello door' -and $px.Count -ge 1 -and $px[-1] -match "^PROXY TCP4 127\.0\.0\.1 127\.0\.0\.1 \d+ $listen$") "$echo | $($px | Select-Object -Last 1)"

    $before = $px.Count
    $s2 = Open-Conn '127.0.0.2'
    $closed = Test-Closed $s2 3000
    $s2.Close()
    Start-Sleep -Milliseconds 300
    $after = @(Get-Content -LiteralPath (Join-Path $Root 'proxies.log') -ErrorAction SilentlyContinue).Count
    Add-Result 'a blocked address is cut off before anything reaches the VM' ($closed -and $after -eq $before) "closed=$closed lines $before->$after"

    $held = @()
    foreach ($i in 1..3) { $h = Open-Conn '127.0.0.3'; [void](Get-Echo $h "x$i"); $held += $h }
    $s4 = Open-Conn '127.0.0.3'
    $closed4 = Test-Closed $s4 3000
    $s4.Close()
    $held | ForEach-Object { $_.Close() }
    Add-Result 'an address over its open-connection limit is refused (limit from Orbit: 3)' $closed4

    # A never-block address (a branch) isn't held to the plain per-address open limit of 3.
    $held6 = @(); $echoes6 = @()
    foreach ($i in 1..5) { $h = Open-Conn '127.0.0.6'; $echoes6 += (Get-Echo $h "n$i"); $held6 += $h }
    $held6 | ForEach-Object { $_.Close() }
    Add-Result 'a never-block address (Orbit''s list) gets the higher open cap, not the plain limit of 3' (@($echoes6 | Where-Object { $_ -match '^n\d$' }).Count -eq 5) ($echoes6 -join ',')

    $s5 = Open-Conn '127.0.0.4'
    $t0 = Get-Date
    $closed5 = Test-Closed $s5 8000
    $took = ((Get-Date) - $t0).TotalSeconds
    $s5.Close()
    Add-Result 'a connection that sends nothing is closed (first-byte limit 2 s in this test)' ($closed5 -and $took -lt 6) ("{0:N1} s" -f $took)

    $vm.Kill(); Start-Sleep -Milliseconds 500
    $s6 = Open-Conn '127.0.0.5'
    $closed6 = Test-Closed $s6 8000
    $s6.Close()
    Add-Result 'with the VM down a connection is closed (nothing else answers)' $closed6
    $log = Get-Content -LiteralPath (Join-Path $vmRoot 'logs\doorguard.log') -Raw -ErrorAction SilentlyContinue
    Add-Result 'the guard logs to <VmRoot>\logs\doorguard.log' ($log -match 'Door guard 1\.0\.0 listening on 127\.0\.0\.1:' -and $log -match 'refused 127\.0\.0\.3') ''
    try { $gp.Kill() } catch { }

    # ---- 4. what the watchdog uses
    $control = Join-Path $vmRoot 'control'
    New-Item -ItemType Directory -Path $control -Force | Out-Null
    $port2 = Get-FreePort
    $p = Start-OrbitDoorGuard -VmRoot $vmRoot -ListenPort $port2 -UpstreamPort $upPort
    $procs += $p
    $deadline = (Get-Date).AddSeconds(40)
    while ((Get-Date) -lt $deadline -and -not (Test-OrbitPortListening -Port $port2)) { Start-Sleep -Milliseconds 300 }
    $found = Get-OrbitDoorGuardProcess -ControlDir $control
    Add-Result 'Start-OrbitDoorGuard: the guard runs and is found again by its pid file' ((Test-OrbitPortListening -Port $port2) -and $found -and $found.Id -eq $p.Id)
    $stopped = Stop-OrbitDoorGuard -ControlDir $control
    Start-Sleep -Milliseconds 800
    Add-Result 'Stop-OrbitDoorGuard: stopped, port closed, pid file gone' ($stopped -and -not (Test-OrbitPortListening -Port $port2) -and -not (Test-Path (Join-Path $control 'door-guard.pid')))
    Add-Result 'Get-OrbitDoorGuardProcess: nothing when no guard runs' ($null -eq (Get-OrbitDoorGuardProcess -ControlDir $control))
    $cfgJson = '{"enabled": true, "vm": "orbit-test", "portSet": "Main", "listenPort": 8444, "upstreamPort": 18444}'
    Set-Content -LiteralPath (Join-Path $control 'door.json') -Value $cfgJson
    $cfg = Get-OrbitDoorConfig -ControlDir $control
    Add-Result 'door.json is read' ($cfg.enabled -and $cfg.listenPort -eq 8444 -and $cfg.upstreamPort -eq 18444)
    Add-Result 'port sets: the VM rule "outside" is on 127.0.0.1 only, the guard owns 8444 / 9444' (
        $script:OrbitPortSets.Main.outside -eq 18444 -and $script:OrbitPortSets.Alt.outside -eq 19444 -and
        $script:OrbitDoorPorts.Main -eq 8444 -and $script:OrbitDoorPorts.Alt -eq 9444 -and
        (Get-OrbitRuleHostIp 'outside') -eq '127.0.0.1' -and (Get-OrbitRuleHostIp 'https') -eq '')
} catch {
    Add-Result 'test run' $false $_.Exception.Message
} finally {
    foreach ($p in $procs) { try { if (-not $p.HasExited) { $p.Kill() } } catch { } }
    Start-Sleep -Milliseconds 500
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
