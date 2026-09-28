#Requires -Version 5.1
<#
.SYNOPSIS
    Switch the Orbit VM's Zabbix to pre-shared-key (PSK) encryption for the agents, one safe step at a time.

.DESCRIPTION
    Runs infra/zabbix/zabbix-psk-setup.py with the Zabbix Admin password from the DPAPI file in
    <VmRoot>\secrets (sent base64 on stdin, never shown). It sets Autoregistration and every "Orbit Windows" host.
    Order (docs/security-review.md, "Zabbix encryption"):
      1. -Mode both      Zabbix accepts unencrypted and PSK. Nothing breaks.
      2. reinstall the agents with an installer zip that has agent\installer\bin\orbit-zabbix.psk
      3. -Mode psk-only  once every PC sends data encrypted (Zabbix host list, column "Agent encryption": PSK)
    -Mode off undoes it. -DryRun shows the hosts that would change.
    No agent, service or network change on this PC; RDP users are not affected.

.EXAMPLE
    .\Set-OrbitZabbixPsk.ps1 -Mode both -DryRun
.EXAMPLE
    .\Set-OrbitZabbixPsk.ps1 -Mode both
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('both', 'psk-only', 'off')][string]$Mode,
    [string]$PskFile,
    [string]$Identity = 'orbit-agents',
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [string]$VmRoot = 'E:\Orbit-VM',
    [string]$HostIp = '192.168.5.67',
    [int]$HttpsPort = 8443,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $PskFile) { $PskFile = Join-Path $Repo 'agent\installer\bin\orbit-zabbix.psk' }
$pyArgs = @((Join-Path $Repo 'infra\zabbix\zabbix-psk-setup.py'), '--mode', $Mode, '--identity', $Identity,
    '--host', $HostIp, '--port', "$HttpsPort", '--password-base64')
if ($Mode -ne 'off') {
    if (-not (Test-Path -LiteralPath $PskFile)) {
        throw "PSK file not found: $PskFile. Create it once with:  python -c `"import secrets,sys; open(sys.argv[1],'w').write(secrets.token_hex(32))`" `"$PskFile`""
    }
    $pyArgs += @('--psk-file', $PskFile)
}
if ($DryRun) { $pyArgs += '--dry-run' }

$sec = ConvertTo-SecureString -String (Get-Content -LiteralPath (Join-Path $VmRoot "secrets\$Name-zabbix-admin-password.dpapi") -Raw).Trim()
$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try { $pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & python @pyArgs
$rc = $LASTEXITCODE
$pw = $null
if ($rc -ne 0) { throw "Zabbix PSK setup failed (exit $rc)." }
Write-Host $(if ($DryRun) { 'Dry run only: nothing changed.' } else { "Zabbix agent encryption: $Mode" }) -ForegroundColor Green
