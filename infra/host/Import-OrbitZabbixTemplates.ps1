#Requires -Version 5.1
<#
.SYNOPSIS
    Push the repo's Zabbix templates to the live Orbit VM's Zabbix (after a template change).

.DESCRIPTION
    Runs infra/zabbix/import-templates.py with the Zabbix Admin password from the DPAPI file in
    <VmRoot>\secrets (sent base64 on stdin, never shown). Existing hosts pick up the change by themselves.
#>
[CmdletBinding()]
param(
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [string]$VmRoot = 'E:\Orbit-VM',
    [string]$HostIp = '192.168.5.67',
    [int]$HttpsPort = 8443
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$sec = ConvertTo-SecureString -String (Get-Content -LiteralPath (Join-Path $VmRoot "secrets\$Name-zabbix-admin-password.dpapi") -Raw).Trim()
$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try { $pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) |
    & python (Join-Path $Repo 'infra\zabbix\import-templates.py') --host $HostIp --port $HttpsPort --password-base64
$rc = $LASTEXITCODE
$pw = $null
if ($rc -ne 0) { throw "Template import failed (exit $rc)." }
Write-Host 'Templates imported.' -ForegroundColor Green
