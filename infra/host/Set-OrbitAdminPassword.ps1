#Requires -Version 5.1
<#
.SYNOPSIS
    Set a dashboard user's password on the live Orbit VM (e.g. a forgotten admin password).

.DESCRIPTION
    Prompts for the new password (min 10 characters), sets it with the backend's own hashing, clears
    "must change at first login" and logs that user out everywhere. The VM's sudo password comes from
    the DPAPI file in <VmRoot>\secrets. Neither password is shown or written to disk in clear text;
    the new admin password is also saved as a DPAPI file in <VmRoot>\secrets.
#>
[CmdletBinding()]
param(
    [string]$UserName = 'admin',
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [int]$SshPort = 2222,
    [string]$VmRoot = 'E:\Orbit-VM',
    [securestring]$NewPassword
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'OrbitPrivateFolder.ps1')
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Key = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519'

function Get-Plain([securestring]$s) {
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}
if ($UserName -eq 'admin') {
    # The DPAPI copy goes only into a folder no other account can open; checked before anything changes (security review C1).
    $locked = New-OrbitPrivateFolder -Path (Join-Path $VmRoot 'secrets') -AllowSid (Get-OrbitHostAccountSids -VmRoot $VmRoot)
    if ($locked.Fixed) { Write-Host $locked.Message -ForegroundColor Yellow }
}
if (-not $NewPassword) { $NewPassword = Read-Host -AsSecureString "New password for '$UserName' (min 10 characters)" }
$new = Get-Plain $NewPassword
if ($new.Length -lt 10) { throw 'The password must be at least 10 characters.' }

& scp -o BatchMode=yes -P $SshPort -i $Key (Join-Path $Repo 'infra\vm\orbit-set-admin-password.sh') 'orbit@127.0.0.1:~/orbit-set-pw.sh' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'scp failed' }
$sudo = Get-Plain (ConvertTo-SecureString -String (Get-Content -LiteralPath (Join-Path $VmRoot "secrets\$Name-guest-password.dpapi") -Raw).Trim())
$lines = @([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($sudo)), [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($new)))
$lines | & ssh -o BatchMode=yes -p $SshPort -i $Key orbit@127.0.0.1 "tr -d '\r' < ~/orbit-set-pw.sh > ~/.osp.sh && bash ~/.osp.sh $UserName; rc=`$?; rm -f ~/.osp.sh ~/orbit-set-pw.sh; exit `$rc"
$rc = $LASTEXITCODE
$sudo = $null
if ($rc -ne 0) { $new = $null; throw "Setting the password failed (exit $rc)." }
if ($UserName -eq 'admin') {
    $NewPassword | ConvertFrom-SecureString | Set-Content -LiteralPath (Join-Path $VmRoot "secrets\$Name-dashboard-admin-password.dpapi")
}
$new = $null
Write-Host "Password set for '$UserName'. Existing sessions of that user are logged out." -ForegroundColor Green
