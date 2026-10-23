#Requires -Version 5.1
<#
.SYNOPSIS
    One-time setup of a PC whose user opens the Orbit dashboard (staff, admins).

.DESCRIPTION
    The office has no internal DNS, so a PC only knows the names "orbit" and "mesh.orbit" from its hosts file.
    PCs with PC Helper get that line from the installer; a staff member's PC without PC Helper does not, so
    https://orbit:8443 does not open and Remote shows "mesh.orbit could not be found".
    This script, run once as administrator on that PC:
      1. adds (or fixes) the hosts line  <Orbit IP> orbit mesh.orbit zabbix.orbit n8n.orbit # orbit-agent
         (192.168.72.67 when the PC is on 192.168.72.x, else 192.168.5.67, or -OrbitIp);
      2. trusts the Orbit root certificate (Local Computer > Trusted Root Certification Authorities), so the
         dashboard and the remote view open without a certificate warning;
      3. checks that https://orbit:8443 and https://mesh.orbit:8443 answer.
    Nothing else is installed or changed. Remove with -Remove.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Set-OrbitDashboardPC.ps1
#>
[CmdletBinding()]
param(
    [string]$OrbitIp,
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'

$RootPem = @'
-----BEGIN CERTIFICATE-----
MIIBojCCAUmgAwIBAgIQXiAWdmdT4TBGEz6ko4U1mzAKBggqhkjOPQQDAjAwMS4w
LAYDVQQDEyVDYWRkeSBMb2NhbCBBdXRob3JpdHkgLSAyMDI2IEVDQyBSb290MB4X
DTI2MDkyNTA3MzE1MloXDTM2MDgwMzA3MzE1MlowMDEuMCwGA1UEAxMlQ2FkZHkg
TG9jYWwgQXV0aG9yaXR5IC0gMjAyNiBFQ0MgUm9vdDBZMBMGByqGSM49AgEGCCqG
SM49AwEHA0IABJk8wk4lgnvyEORuLEzoqHqaWhLHwAARSBJhVGQT1rX1Tc5Kq8y1
yOPRCUWcvTjc4Hgb0AUc4rtaKYz/Q3n6TmmjRTBDMA4GA1UdDwEB/wQEAwIBBjAS
BgNVHRMBAf8ECDAGAQH/AgEBMB0GA1UdDgQWBBQziDNfeowtADDkYqHvYYSsWplV
iDAKBggqhkjOPQQDAgNHADBEAiBrue0DnSuR3e52Gbrwq/PTOnW8RnUfRLPmSzv4
shdstQIgNcPtLPih7iLtw6ch2Xlv4Xe6D69Ja5d1N5lMVzMNZRM=
-----END CERTIFICATE-----
'@
$RootThumb = 'E24E9CBB53FBA2864C1F48A7437B6C34D4E135A0'
$Names = 'orbit mesh.orbit zabbix.orbit n8n.orbit'
$Tag = '# orbit-agent'
$HostsPath = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Write-Host 'Run this as administrator: right-click PowerShell > Run as administrator.' -ForegroundColor Red
    exit 1
}

function Get-HostsLines {
    if (Test-Path -LiteralPath $HostsPath) { return @(Get-Content -LiteralPath $HostsPath) }
    return @()
}
function Test-OrbitLine([string]$line) {
    return ($line -match '\borbit-agent\b') -or ($line -match '^\s*\d{1,3}(\.\d{1,3}){3}\s+.*\bmesh\.orbit\b')
}
function Save-Hosts([string[]]$lines) {
    $text = ($lines -join "`r`n").TrimEnd() + "`r`n"
    [IO.File]::WriteAllText($HostsPath, $text, (New-Object Text.ASCIIEncoding))
    & ipconfig.exe /flushdns | Out-Null
}

if ($Remove) {
    Save-Hosts (Get-HostsLines | Where-Object { -not (Test-OrbitLine $_) })
    $c = Get-ChildItem Cert:\LocalMachine\Root | Where-Object { $_.Thumbprint -eq $RootThumb }
    if ($c) { $c | Remove-Item }
    Write-Host 'Removed the Orbit hosts line and the Orbit root certificate.' -ForegroundColor Green
    exit 0
}

# 1. Which Orbit address this PC can reach.
if (-not $OrbitIp) {
    $mine = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object { $_.IPAddress })
    if ($mine | Where-Object { $_ -like '192.168.72.*' } | Select-Object -First 1) {
        if (-not ($mine | Where-Object { $_ -like '192.168.5.*' } | Select-Object -First 1)) { $OrbitIp = '192.168.72.67' }
    }
    if (-not $OrbitIp) { $OrbitIp = '192.168.5.67' }
}
Write-Host "Orbit address for this PC: $OrbitIp"

# 2. Hosts line (replace any older Orbit line).
$lines = @(Get-HostsLines | Where-Object { -not (Test-OrbitLine $_) })
$lines += "$OrbitIp $Names $Tag"
Save-Hosts $lines
Write-Host "Hosts line set: $OrbitIp $Names" -ForegroundColor Green

# 3. Root certificate.
$have = Get-ChildItem Cert:\LocalMachine\Root | Where-Object { $_.Thumbprint -eq $RootThumb }
if ($have) {
    Write-Host 'Orbit root certificate: already trusted' -ForegroundColor Green
} else {
    $tmp = Join-Path $env:TEMP 'orbit-root-ca.crt'
    [IO.File]::WriteAllText($tmp, $RootPem, (New-Object Text.ASCIIEncoding))
    $x = New-Object Security.Cryptography.X509Certificates.X509Certificate2($tmp)
    if ($x.Thumbprint -ne $RootThumb) { Remove-Item $tmp -Force; throw 'The certificate in this script is damaged.' }
    Import-Certificate -FilePath $tmp -CertStoreLocation Cert:\LocalMachine\Root | Out-Null
    Remove-Item $tmp -Force
    Write-Host 'Orbit root certificate: now trusted' -ForegroundColor Green
}

# 4. Check.
$ok = $true
foreach ($u in 'https://orbit:8443/api/health', 'https://mesh.orbit:8443/') {
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $r = Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec 10
        Write-Host "$u -> $($r.StatusCode)" -ForegroundColor Green
    } catch {
        $ok = $false
        Write-Host "$u -> not reachable: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}
if ($ok) {
    Write-Host 'Done. Close and reopen the browser, then open https://orbit:8443' -ForegroundColor Green
} else {
    Write-Host "Set up, but Orbit did not answer from this PC. Check that $OrbitIp is reachable (ping $OrbitIp) or run again with -OrbitIp <address>." -ForegroundColor Yellow
}
