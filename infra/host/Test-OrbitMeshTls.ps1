#Requires -Version 5.1
<#
.SYNOPSIS
    Read-only check of MeshCentral's agent certificate check (docs/security-review.md, N1).
    Operator 'sujeet', no admin. Changes nothing.

.DESCRIPTION
    1. From this PC: the TLS certificate served for <MeshName> on <HostIp>:<HttpsPort>, which is what the
       MeshCentral agents see (subject, names, issuer, expiry, key type, SHA-384).
    2. In the VM: copies infra/vm/orbit-meshtls-check.sh and runs it with sudo (the guest password comes from
       the DPAPI file in <VmRoot>\secrets and is sent base64-encoded on stdin; it is never shown). It reports the
       fixed certificate in /opt/orbit/mesh-cert, MeshCentral's config (certUrl, ignoreAgentHashCheck,
       force2factor) in the file and in the running container, MeshCentral's log lines about the certificate and
       about agents rejected with a bad certificate hash, and which agents connected since MeshCentral's last start.
    Ends with "RESULT: OK" (exit 0) or "RESULT: PROBLEM" with the reasons (exit 1).

    Healthy: the certificate seen from this PC is RSA, names only <MeshName>, is signed by the Orbit root CA and
    equals the fixed file; MeshCentral has certUrl set, ignoreAgentHashCheck false, and logged the same SHA-384
    ("Loaded web certificate"); no "bad web cert hash" after that; the agents show "connected".
    Rollback if agents stay away: in the VM, sudo orbit-mesh-hashcheck off

.EXAMPLE
    .\Test-OrbitMeshTls.ps1
    .\Test-OrbitMeshTls.ps1 -HostIp 192.168.72.67
#>
[CmdletBinding()]
param(
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [int]$SshPort = 2222,
    [string]$VmRoot = 'E:\Orbit-VM',
    [string]$HostIp = '192.168.5.67',
    [int]$HttpsPort = 8443,
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9.-]*$')][string]$MeshName = 'mesh.orbit',
    [int]$AgentGraceMinutes = 5
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
# $PSScriptRoot is empty inside param() defaults under 'powershell.exe -File' (PS 5.1): set paths here.
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Key = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519'
$SshArgs = @('-o', 'BatchMode=yes', '-p', "$SshPort", '-i', $Key)
$problems = New-Object System.Collections.Generic.List[string]
$notes = New-Object System.Collections.Generic.List[string]

function Section([string]$m) { Write-Host ""; Write-Host "== $m" -ForegroundColor White }
function Show([string]$label, $value) { Write-Host ("   {0,-34}: {1}" -f $label, $value) }

function Get-ServedCertificate([string]$ip, [int]$port, [string]$sni) {
    $tcp = New-Object Net.Sockets.TcpClient
    try {
        $ar = $tcp.BeginConnect($ip, $port, $null, $null)
        if (-not $ar.AsyncWaitHandle.WaitOne(5000)) { throw "no answer from ${ip}:$port" }
        $tcp.EndConnect($ar)
        # Accept any certificate here: this only reads it. The checks below decide whether it is the right one.
        $accept = [Net.Security.RemoteCertificateValidationCallback] { param($s, $c, $ch, $e) $true }
        $ssl = New-Object Net.Security.SslStream($tcp.GetStream(), $false, $accept)
        try {
            $ssl.AuthenticateAsClient($sni, $null, [Security.Authentication.SslProtocols]::Tls12, $false)
            return New-Object Security.Cryptography.X509Certificates.X509Certificate2($ssl.RemoteCertificate)
        } finally { $ssl.Dispose() }
    } finally { $tcp.Close() }
}

# ---------------------------------------------------------------- 1. what the agents see
Section "1. Certificate served for $MeshName on ${HostIp}:$HttpsPort (what the agents see)"
$served = $null; $servedSha = ''
try {
    $served = Get-ServedCertificate $HostIp $HttpsPort $MeshName
    $sha = [Security.Cryptography.SHA384]::Create()
    $servedSha = -join ($sha.ComputeHash($served.RawData) | ForEach-Object { $_.ToString('x2') })
    $sanExt = @($served.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.17' })
    $san = if ($sanExt.Count -gt 0) { $sanExt[0].Format($false) } else { '(none)' }
    $keyType = $served.PublicKey.Oid.FriendlyName
    $keyBits = ''
    if ($keyType -eq 'RSA') { try { $keyBits = " $($served.PublicKey.Key.KeySize) bit" } catch { $keyBits = '' } }
    $chain = New-Object Security.Cryptography.X509Certificates.X509Chain
    $chain.ChainPolicy.RevocationMode = [Security.Cryptography.X509Certificates.X509RevocationMode]::NoCheck
    $trusted = $chain.Build($served)
    Show 'Subject' $served.Subject
    Show 'Names (SAN)' $san
    Show 'Issuer' $served.Issuer
    Show 'Valid until' $served.NotAfter.ToString('yyyy-MM-dd HH:mm')
    Show 'Key' "$keyType$keyBits"
    Show 'SHA-384' $servedSha
    Show 'Trusted by this Windows user' $(if ($trusted) { 'yes' } else { 'no (Orbit root CA not installed here; the agents do not need it)' })
    if ($keyType -ne 'RSA') { $problems.Add("mesh.orbit serves an $keyType certificate: that is Caddy's own short-lived one, not the fixed RSA certificate") }
    elseif ($served.NotAfter -lt (Get-Date).AddDays(30)) { $problems.Add("the fixed certificate expires on $($served.NotAfter.ToString('yyyy-MM-dd')); deploy again (bootstrap.sh renews it 60 days before)") }
    if ($san -notmatch [regex]::Escape($MeshName)) { $problems.Add("the served certificate does not name $MeshName") }
} catch {
    $problems.Add("could not read the certificate from ${HostIp}:${HttpsPort}: $($_.Exception.Message)")
}

# ---------------------------------------------------------------- 2. the VM side
Section "2. Inside the VM ($Name): fixed certificate, MeshCentral config, log and agents"
$lines = @()
try {
    & scp -o BatchMode=yes -P $SshPort -i $Key (Join-Path $Repo 'infra\vm\orbit-meshtls-check.sh') 'orbit@127.0.0.1:~/orbit-meshtls-check.sh' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'scp failed' }
    $pwFile = Join-Path $VmRoot "secrets\$Name-guest-password.dpapi"
    if (-not (Test-Path -LiteralPath $pwFile)) { throw "guest password file not found: $pwFile" }
    $sec = ConvertTo-SecureString -String (Get-Content -LiteralPath $pwFile -Raw).Trim()
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { $pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
    try {
        $lines = @([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh @SshArgs orbit@127.0.0.1 "tr -d '\r' < ~/orbit-meshtls-check.sh > ~/.omt.sh && bash ~/.omt.sh '$MeshName'; rm -f ~/.omt.sh ~/orbit-meshtls-check.sh")
    } finally { $pw = $null }
    if ($LASTEXITCODE -ne 0 -and $lines.Count -eq 0) { throw "ssh failed (exit $LASTEXITCODE)" }
} catch {
    $problems.Add("could not check inside the VM: $($_.Exception.Message)")
}

$kv = @{}
$log = New-Object System.Collections.Generic.List[string]
$agents = New-Object System.Collections.Generic.List[string]
foreach ($l in $lines) {
    $t = "$l".TrimEnd()
    if ($t -match '^LOG: (.*)$') { $log.Add($Matches[1]) }
    elseif ($t -match '^AGENT: (.*)$') { $agents.Add($Matches[1]) }
    elseif ($t -match '^([A-Z0-9_]+): ?(.*)$' -and -not $kv.ContainsKey($Matches[1])) { $kv[$Matches[1]] = $Matches[2] }
}
function V([string]$k) { if ($kv.ContainsKey($k)) { return $kv[$k] } else { return '' } }
function VS([string]$k) { $v = V $k; if ($v) { return $v } else { return '(not set)' } }

if ($lines.Count -gt 0) {
    Show 'Fixed certificate file' (V 'FIXED_CERT')
    if ((V 'FIXED_CERT') -eq 'present') {
        Show '  SHA-384' (V 'FIXED_SHA384')
        Show '  valid until' (V 'FIXED_NOT_AFTER')
        Show '  names' (V 'FIXED_SAN')
        Show '  signed by the Orbit root CA' (V 'FIXED_SIGNED_BY_ORBIT_ROOT')
        Show '  key file (mode, owner)' (V 'FIXED_KEY_FILE')
    }
    Show 'Caddy TLS mode (.env / running)' ("{0} / {1}" -f (VS 'ENV_MESH_TLS_MODE'), (VS 'CADDY_ENV_MESH_TLS_MODE'))
    Show 'Served inside the VM, SHA-384' (VS 'SERVED_IN_VM_SHA384')
    Show 'Agent hash check (.env)' (VS 'ENV_MESH_AGENT_HASH_CHECK')
    Show 'Config file: certUrl' (VS 'CONF_FILE_CERTURL')
    Show 'Config file: ignoreAgentHashCheck' (VS 'CONF_FILE_IGNOREAGENTHASHCHECK')
    Show 'Config file: force2factor' (VS 'CONF_FILE_FORCE2FACTOR')
    Show 'Running MeshCentral sees that file' (VS 'CONF_RUNNING_SAME_AS_FILE')
    Show 'MeshCentral' ("{0}, version {1}, started {2}, {3} open connections" -f (V 'MC_STATE'), (V 'MC_VERSION'), (V 'MC_STARTED'), (V 'MC_TCP_CONNECTIONS'))

    Write-Host ""
    Write-Host "   MeshCentral log since its last start (certificate and agent lines):"
    if ($log.Count -eq 0) { Write-Host "     (none)" } else { $log | ForEach-Object { Write-Host "     $_" } }
    Write-Host ""
    Write-Host "   Agents (name | state | last event | address):"
    if ($agents.Count -eq 0) { Write-Host "     (none)" } else { $agents | ForEach-Object { Write-Host "     $_" } }

    # ---- checks
    $fixedSha = V 'FIXED_SHA384'
    if ((V 'FIXED_CERT') -ne 'present') { $problems.Add('the fixed certificate /opt/orbit/mesh-cert/mesh.crt does not exist (deploy with Update-OrbitVM.ps1)') }
    elseif ($servedSha -and $servedSha -ne $fixedSha) { $problems.Add('mesh.orbit does not serve the fixed certificate (Caddy still in internal mode, or not restarted)') }
    if ((V 'FIXED_CERT') -eq 'present' -and (V 'FIXED_SIGNED_BY_ORBIT_ROOT') -ne 'yes') { $problems.Add('the fixed certificate is not signed by the Orbit root CA') }
    $inVm = V 'SERVED_IN_VM_SHA384'
    if ($servedSha -and $inVm -and $servedSha -ne $inVm) { $problems.Add('the certificate seen from this PC differs from the one Caddy serves inside the VM (something in between answers for mesh.orbit)') }
    if ((V 'ENV_MESH_AGENT_HASH_CHECK') -eq 'off') { $problems.Add('the rollback is active: MESH_AGENT_HASH_CHECK=off (turn it on: sudo orbit-mesh-hashcheck on)') }
    if ((V 'CONF_FILE_CERTURL') -in @('', '-')) { $problems.Add('MeshCentral config has no certUrl') }
    if ((V 'CONF_FILE_IGNOREAGENTHASHCHECK') -notin @('false', 'not set')) { $problems.Add("MeshCentral config has ignoreAgentHashCheck = $(VS 'CONF_FILE_IGNOREAGENTHASHCHECK')") }
    if ((V 'CONF_RUNNING_SAME_AS_FILE') -ne 'yes') { $problems.Add('MeshCentral still runs with an older config file (restart it: sudo orbit-compose restart meshcentral)') }
    if (@($log | Where-Object { $_ -match 'hash checking is being skipped' }).Count -gt 0) { $problems.Add('MeshCentral logged "Agent hash checking is being skipped" at its last start') }

    # The certificate MeshCentral expects = the last "SHA384 cert hash" after its last load.
    $lastLoad = -1; $loadedSha = ''; $lastFail = -1
    for ($i = 0; $i -lt $log.Count; $i++) {
        if ($log[$i] -match 'Loaded web certificate') { $lastLoad = $i }
        elseif ($log[$i] -match 'SHA384 cert hash:\s*([0-9a-f]+)') { $loadedSha = $Matches[1] }
        elseif ($log[$i] -match 'Failed to load web certificate') { $lastFail = $i }
    }
    if ($lastLoad -lt 0) { $problems.Add('MeshCentral has not loaded the certificate from Caddy since its start (no "Loaded web certificate" line)') }
    elseif ($servedSha -and $loadedSha -ne $servedSha) { $problems.Add("MeshCentral expects another certificate (SHA-384 $loadedSha)") }
    if ($lastFail -gt $lastLoad) { $notes.Add('MeshCentral could not read the certificate from Caddy at its last try (normal right after a VM start; it retries when an agent connects)') }
    $badBefore = 0; $badAfter = 0
    for ($i = 0; $i -lt $log.Count; $i++) {
        if ($log[$i] -match 'bad web cert hash') { if ($i -lt $lastLoad) { $badBefore++ } else { $badAfter++ } }
    }
    if ($badBefore -gt 0) { $notes.Add("$badBefore agent connection(s) were held with a bad certificate hash before MeshCentral read the certificate (normal after a VM start: they reconnect)") }
    if ($badAfter -gt 0) { $problems.Add("$badAfter agent connection(s) were rejected with a bad certificate hash AFTER MeshCentral read the certificate (wrong certificate, or someone in between)") }

    $connected = @($agents | Where-Object { $_ -match '\|\s*connected\s*\|' }).Count
    $uptimeMin = 0
    if ((V 'MC_STARTED_EPOCH') -match '^\d+$' -and (V 'NOW_EPOCH') -match '^\d+$') { $uptimeMin = [math]::Floor(([long](V 'NOW_EPOCH') - [long](V 'MC_STARTED_EPOCH')) / 60) }
    if ($agents.Count -gt 0 -and $connected -eq 0) {
        if ($uptimeMin -lt $AgentGraceMinutes) { $problems.Add("no agent has connected yet; MeshCentral started $uptimeMin min ago - wait a few minutes and run this again") }
        else { $problems.Add("no agent has connected since MeshCentral started $uptimeMin min ago (rollback: sudo orbit-mesh-hashcheck off)") }
    }
    if ($connected -gt 0) { $notes.Add("$connected of $($agents.Count) known agents connected since MeshCentral's last start") }
    if ((V 'CONF_FILE_FORCE2FACTOR') -ne 'true') { $notes.Add('MeshCentral does not force 2-step verification yet (passwordRequirements.force2factor)') }
}

# ---------------------------------------------------------------- result
Section 'Result'
foreach ($n in $notes) { Write-Host "   note: $n" }
if ($problems.Count -eq 0) {
    Write-Host 'RESULT: OK - agents only accept the fixed mesh.orbit certificate, and MeshCentral checks it' -ForegroundColor Green
    exit 0
}
foreach ($p in $problems) { Write-Host "   - $p" -ForegroundColor Yellow }
Write-Host "RESULT: PROBLEM ($($problems.Count))" -ForegroundColor Red
exit 1
