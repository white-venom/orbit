#Requires -Version 5.1
<#
.SYNOPSIS
    On the Orbit host: is the outside door up and safe? Run it after a host restart, a VM restart or a deploy
    (docs/setup/outside-door-safety.md). Read-only; no admin; sends a few requests to this host only.

.DESCRIPTION
    Checks:
      1. control\door.json says the door is on, and the door guard runs (its pid file and process).
      2. The guard listens on the public port (8444; Alt 9444) and the VM's own door port (18444) answers on 127.0.0.1
         ONLY, not on the LAN addresses (nothing can go around the guard).
      3. Through the guard, without a certificate: /api/health answers (the stack is up and the door works), the
         dashboard and the tunnel are refused (403), MeshCentral's name gets nothing.
      4. Straight to 127.0.0.1:18444 without the guard's PROXY line: the connection is dropped (Caddy accepts only the
         guard's connections).
      5. The office side still answers: https://<LAN IP>:8443/api/health.
    -WithStatus also asks orbitsvc for "door-status" (VM rule, guard log) through Invoke-OrbitVMControl.ps1.

.EXAMPLE
    .\infra\host\Test-OrbitDoor.ps1
    .\infra\host\Test-OrbitDoor.ps1 -PortSet Alt -WithStatus
#>
[CmdletBinding()]
param(
    [ValidateSet('Main', 'Alt')][string]$PortSet = 'Main',
    [string]$VmRoot = 'E:\Orbit-VM',
    [string[]]$LanAddresses = @('192.168.5.67', '192.168.72.67'),
    [switch]$WithStatus
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'OrbitVM.Common.ps1')
$script:Results = New-Object System.Collections.Generic.List[object]
function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Name = $Name; Ok = $Ok; Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

$doorPort = $script:OrbitDoorPorts[$PortSet]
$vmDoor = $script:OrbitPortSets[$PortSet]['outside']
$https = $script:OrbitPortSets[$PortSet]['https']
$control = Join-Path $VmRoot 'control'

# ---- 1. turned on, guard running
$cfg = Get-OrbitDoorConfig -ControlDir $control
Add-Result 'the door is turned on (control\door.json)' ([bool]($cfg -and $cfg.enabled)) $(if ($cfg) { "changed $($cfg.changedAt) by $($cfg.changedBy)" } else { 'never turned on: Invoke-OrbitVMControl.ps1 -Action door-on' })
$g = Get-OrbitDoorGuardProcess -ControlDir $control
$since = ''
if ($g) { try { $since = " since $($g.StartTime)" } catch { } }   # another account's process: no start time for us
Add-Result 'the door guard runs' ([bool]$g) $(if ($g) { "pid $($g.Id)$since" } else { "see $VmRoot\logs\doorguard.log; the watchdog starts it within a minute while the door is on" })

# ---- 2. ports
Add-Result "the guard listens on port $doorPort" (Test-OrbitPortListening -Port $doorPort)
Add-Result "the VM's door port $vmDoor answers on 127.0.0.1" (Test-OrbitPortListening -Port $vmDoor)
foreach ($ip in $LanAddresses) {
    Add-Result "...and not on $ip (nothing goes around the guard)" (-not (Test-OrbitPortListening -Port $vmDoor -HostName $ip))
}

# ---- 3 and 4. requests (TLS, the name "orbit", no client certificate)
$src = @'
using System;
using System.IO;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Text;
namespace OrbitDoorCheck {
    public static class Probe {
        // "<status> <body>" or "refused: <why>".
        public static string Get(string host, int port, string sni, string path, string proxyLine) {
            using (var tcp = new TcpClient()) {
                try {
                    var ar = tcp.BeginConnect(host, port, null, null);
                    if (!ar.AsyncWaitHandle.WaitOne(5000)) return "refused: no TCP answer";
                    tcp.EndConnect(ar);
                    tcp.ReceiveTimeout = 8000; tcp.SendTimeout = 8000;
                    var ns = tcp.GetStream();
                    if (proxyLine != null) { byte[] p = Encoding.ASCII.GetBytes(proxyLine); ns.Write(p, 0, p.Length); }
                    using (var ssl = new SslStream(ns, false, delegate { return true; })) {
                        ssl.AuthenticateAsClient(sni, null, SslProtocols.Tls12, false);
                        byte[] req = Encoding.ASCII.GetBytes("GET " + path + " HTTP/1.1\r\nHost: " + sni + ":8443\r\nConnection: close\r\n\r\n");
                        ssl.Write(req, 0, req.Length);
                        var ms = new MemoryStream(); byte[] buf = new byte[8192]; int n;
                        while ((n = ssl.Read(buf, 0, buf.Length)) > 0) ms.Write(buf, 0, n);
                        string all = Encoding.UTF8.GetString(ms.ToArray());
                        if (all.Length == 0) return "refused: closed without an answer";
                        int sep = all.IndexOf("\r\n\r\n", StringComparison.Ordinal);
                        string status = all.Split(' ')[1];
                        return status + " " + (sep < 0 ? "" : all.Substring(sep + 4).Trim());
                    }
                } catch (Exception e) { return "refused: " + (e.InnerException != null ? e.InnerException.Message : e.Message); }
            }
        }
    }
}
'@
if (-not ('OrbitDoorCheck.Probe' -as [type])) { Add-Type -TypeDefinition $src -Language CSharp }
$P = [OrbitDoorCheck.Probe]
$r = $P::Get('127.0.0.1', $doorPort, 'orbit', '/api/health', $null)
Add-Result 'through the guard: /api/health answers (the stack is up)' ($r -match '^200 .*"status"') $r
foreach ($t in @(@('/', 'the dashboard'), @('/api/auth/me', 'the dashboard API'), @('/api/door/tunnel?to=web', 'the tunnel without a certificate'), @('/api/agent/update-check', 'the agent API without the tunnel'))) {
    $r = $P::Get('127.0.0.1', $doorPort, 'orbit', $t[0], $null)
    Add-Result "through the guard: $($t[1]) is refused" ($r -match '^(403|421) ' -or $r -match '^refused') $r
}
$r = $P::Get('127.0.0.1', $doorPort, 'mesh.orbit', '/', $null)
Add-Result 'through the guard: MeshCentral''s name gets nothing' ($r -notmatch '(?i)meshcentral|<html') $r
$r = $P::Get('127.0.0.1', $vmDoor, 'orbit', '/api/health', $null)
Add-Result "straight to 127.0.0.1:$vmDoor without the guard's PROXY line: dropped" ($r -match '^refused') $r

# ---- 5. the office side
$ok = $false; $detail = ''
foreach ($ip in $LanAddresses) {
    $r = $P::Get($ip, $https, 'orbit', '/api/health', $null)
    $detail = "${ip}: $r"
    if ($r -match '^200 ') { $ok = $true; break }
}
Add-Result "the office side answers (https://<LAN IP>:$https/api/health)" $ok $detail

if ($WithStatus) {
    Write-Host ''
    & (Join-Path $PSScriptRoot 'Invoke-OrbitVMControl.ps1') -Action door-status -VmRoot $VmRoot | Out-Null
}

$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ''
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
