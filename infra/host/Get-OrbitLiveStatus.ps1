#Requires -Version 5.1
<#
.SYNOPSIS
    Read-only look at the live Orbit VM: what is in its database (operator 'sujeet', no admin).

.DESCRIPTION
    Copies infra/vm/orbit-livecheck.sh to the VM and runs it with sudo (the guest password comes from the
    DPAPI file in <VmRoot>\secrets and is sent base64-encoded on stdin; it is never shown).
    -SaveAdminPassword also stores the dashboard's first admin password as a DPAPI file in <VmRoot>\secrets
    (readable only by this Windows user). Show it with:
      $s = ConvertTo-SecureString (Get-Content E:\Orbit-VM\secrets\orbit-test-dashboard-admin-password.dpapi -Raw).Trim()
      [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
#>
[CmdletBinding()]
param(
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [int]$SshPort = 2222,
    [string]$VmRoot = 'E:\Orbit-VM',
    [switch]$SaveAdminPassword
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Key = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519'
$SshArgs = @('-o', 'BatchMode=yes', '-p', "$SshPort", '-i', $Key)
if ($SaveAdminPassword) {
    # The DPAPI copy goes only into a folder no other account can open; checked before anything runs (security review C1).
    . (Join-Path $PSScriptRoot 'OrbitPrivateFolder.ps1')
    $locked = New-OrbitPrivateFolder -Path (Join-Path $VmRoot 'secrets') -AllowSid (Get-OrbitHostAccountSids -VmRoot $VmRoot)
    if ($locked.Fixed) { Write-Host $locked.Message -ForegroundColor Yellow }
}

& scp -o BatchMode=yes -P $SshPort -i $Key (Join-Path $Repo 'infra\vm\orbit-livecheck.sh') 'orbit@127.0.0.1:~/orbit-livecheck.sh' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'scp failed' }

$sec = ConvertTo-SecureString -String (Get-Content -LiteralPath (Join-Path $VmRoot "secrets\$Name-guest-password.dpapi") -Raw).Trim()
$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try { $pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
$flag = if ($SaveAdminPassword) { ' --admin-password' } else { '' }
$out = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh @SshArgs orbit@127.0.0.1 "tr -d '\r' < ~/orbit-livecheck.sh > ~/.olc.sh && bash ~/.olc.sh$flag; rm -f ~/.olc.sh ~/orbit-livecheck.sh"
$pw = $null

$out | Where-Object { $_ -notmatch '^ADMINPW:' }
$line = $out | Where-Object { $_ -match '^ADMINPW:' } | Select-Object -First 1
if ($line) {
    $admin = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line.Substring(8)))
    $dest = Join-Path $VmRoot "secrets\$Name-dashboard-admin-password.dpapi"
    ConvertTo-SecureString -String $admin -AsPlainText -Force | ConvertFrom-SecureString | Set-Content -LiteralPath $dest
    $admin = $null
    Write-Host "Dashboard admin password saved (DPAPI) to $dest"
}
