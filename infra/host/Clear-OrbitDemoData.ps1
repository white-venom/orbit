#Requires -Version 5.1
<#
.SYNOPSIS
    Remove all demo data from the live Orbit VM database (keeps user accounts). Backup first.

.DESCRIPTION
    Runs infra/vm/orbit-wipe-demo.sh in the VM with sudo: pg_dump backup to /opt/orbit/backups,
    empty every table except users and alembic_version, restart the backend. Refuses if the VM's
    backend runs in demo mode (it would re-seed). Afterwards only real data from Zabbix appears.
    The guest password comes from the DPAPI file in <VmRoot>\secrets and is never shown.
#>
[CmdletBinding()]
param(
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [int]$SshPort = 2222,
    [string]$VmRoot = 'E:\Orbit-VM'
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Key = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519'

& scp -o BatchMode=yes -P $SshPort -i $Key (Join-Path $Repo 'infra\vm\orbit-wipe-demo.sh') 'orbit@127.0.0.1:~/orbit-wipe-demo.sh' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'scp failed' }
$sec = ConvertTo-SecureString -String (Get-Content -LiteralPath (Join-Path $VmRoot "secrets\$Name-guest-password.dpapi") -Raw).Trim()
$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try { $pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh -o BatchMode=yes -p $SshPort -i $Key orbit@127.0.0.1 "tr -d '\r' < ~/orbit-wipe-demo.sh > ~/.owd.sh && bash ~/.owd.sh; rc=`$?; rm -f ~/.owd.sh ~/orbit-wipe-demo.sh; exit `$rc"
$rc = $LASTEXITCODE
$pw = $null
if ($rc -ne 0) { throw "Wipe failed (exit $rc)." }
Write-Host 'Demo data removed. Real devices appear as Zabbix reports them.' -ForegroundColor Green
