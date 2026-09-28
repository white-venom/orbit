#Requires -Version 5.1
<#
.SYNOPSIS
    Show a host's Zabbix items with their state, last value age and error (troubleshooting, read-only).

.DESCRIPTION
    Uses the Zabbix API through https://zabbix.orbit:<port>/api_jsonrpc.php with the orbit-api token
    stored as a DPAPI file in <VmRoot>\secrets (never shown).
.EXAMPLE
    .\Get-OrbitZabbixItems.ps1 -HostName WIN-OBU4J742GQC
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$HostName,
    [string]$Url = 'https://zabbix.orbit:8443/api_jsonrpc.php',
    [string]$HostIp = '192.168.5.67',
    [string]$VmRoot = 'E:\Orbit-VM',
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [switch]$OnlyProblems
)
$ErrorActionPreference = 'Stop'
$sec = ConvertTo-SecureString -String (Get-Content -LiteralPath (Join-Path $VmRoot "secrets\$Name-zabbix-api-token.dpapi") -Raw).Trim()
$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try { $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
$uri = [Uri]$Url

function Invoke-Zbx([string]$method, $params) {
    $body = @{ jsonrpc = '2.0'; method = $method; params = $params; id = 1 } | ConvertTo-Json -Depth 8 -Compress
    $f = [IO.Path]::GetTempFileName()
    try {
        [IO.File]::WriteAllText($f, $body)
        $raw = & curl.exe -sk --max-time 20 --resolve "$($uri.Host):$($uri.Port):$HostIp" -H 'Content-Type: application/json-rpc' -H "Authorization: Bearer $token" --data-binary "@$f" $Url
    } finally { Remove-Item -LiteralPath $f -Force }
    $r = ($raw -join '') | ConvertFrom-Json
    if ($r.error) { throw "Zabbix $method : $($r.error.message) $($r.error.data)" }
    return $r.result
}

$h = Invoke-Zbx 'host.get' @{ filter = @{ host = @($HostName) }; output = @('hostid', 'host', 'status'); selectParentTemplates = @('name'); selectInterfaces = @('ip', 'available', 'type') }
if (-not $h) { throw "Host $HostName not found in Zabbix." }
$h = $h[0]
Write-Host "Host $($h.host) (id $($h.hostid)) templates: $(($h.parentTemplates | ForEach-Object { $_.name }) -join ', ')"
Write-Host "Interfaces: $(($h.interfaces | ForEach-Object { "$($_.ip) type=$($_.type) available=$($_.available)" }) -join '; ')"
$items = Invoke-Zbx 'item.get' @{ hostids = @($h.hostid); output = @('key_', 'state', 'status', 'error', 'lastclock', 'lastvalue', 'delay', 'type'); sortfield = 'key_' }
$now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
$rows = foreach ($i in $items) {
    $age = if ([int64]$i.lastclock -gt 0) { "{0}s" -f ($now - [int64]$i.lastclock) } else { 'never' }
    $state = if ($i.status -eq '1') { 'disabled' } elseif ($i.state -eq '1') { 'NOT SUPPORTED' } else { 'ok' }
    [pscustomobject]@{ Key = $i.key_; Every = $i.delay; State = $state; LastValueAge = $age; Value = ([string]$i.lastvalue).Substring(0, [Math]::Min(40, ([string]$i.lastvalue).Length)); Error = $i.error }
}
if ($OnlyProblems) { $rows = $rows | Where-Object { $_.State -ne 'ok' -or $_.LastValueAge -eq 'never' } }
$rows | Format-Table -AutoSize -Wrap | Out-String -Width 250
# Discovery rules (network interfaces etc.): a rule that is "not supported" creates no items.
$rules = Invoke-Zbx 'discoveryrule.get' @{ hostids = @($h.hostid); output = @('key_', 'state', 'status', 'error', 'delay') }
foreach ($r in $rules) {
    $state = if ($r.status -eq '1') { 'disabled' } elseif ($r.state -eq '1') { 'NOT SUPPORTED' } else { 'ok' }
    Write-Host "Discovery rule $($r.key_) every $($r.delay): $state $($r.error)"
}
$token = $null
