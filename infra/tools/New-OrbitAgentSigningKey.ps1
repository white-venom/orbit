#Requires -Version 5.1
<#
.SYNOPSIS
    Creates the Orbit agent update signing key (once), on the host PC, as the operator.

.DESCRIPTION
    - Generates an RSA-3072 key pair in memory.
    - Saves the private key DPAPI-protected for the current Windows user (optionally also with a passphrase)
      to <SecretsDir>\orbit-agent-signing.key.dpapi, readable only by you. It never leaves this PC.
    - Writes the public key to agent\installer\update-pubkey.txt. Commit that file: the installer copies it to
      C:\Program Files\Orbit\update-pubkey.txt on every PC, and PCs install only packages signed with this key.
    No admin rights are needed. Nothing else on the PC is changed.

    Back up the key: without it no PC accepts a new update and every PC must be reinstalled by hand
    (Install-Orbit.ps1 from a share with a new public key). Keep the backup offline (e.g. an encrypted USB stick);
    DPAPI files only open for the same Windows user on this PC, so also note the passphrase if you set one.

    Key rotation (-Rotate): the old key is kept as orbit-agent-signing.previous.key.dpapi. Publish the next
    version with Publish-OrbitAgentUpdate.ps1 -UsePreviousKey: it is signed with the OLD key (which the PCs
    trust) and carries the NEW public key. Once every PC runs it, delete the previous key files.

.EXAMPLE
    .\infra\tools\New-OrbitAgentSigningKey.ps1 -WithPassphrase
.EXAMPLE
    .\infra\tools\New-OrbitAgentSigningKey.ps1 -Rotate -WithPassphrase
#>
[CmdletBinding()]
param(
    [string]$SecretsDir = 'E:\Orbit-VM\secrets',
    [string]$PublicKeyPath,
    [switch]$WithPassphrase,
    [Security.SecureString]$Passphrase,
    [switch]$Rotate
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'OrbitSigning.Common.ps1')
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'host\OrbitPrivateFolder.ps1')
if (-not $PublicKeyPath) { $PublicKeyPath = Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'agent\installer\update-pubkey.txt' }

# The key folder is created locked, or locked when others can open it; the script stops when that fails (security
# review C1). The Orbit operator and service accounts keep the access the VM folder gives them.
$locked = New-OrbitPrivateFolder -Path $SecretsDir -AllowSid (Get-OrbitHostAccountSids -VmRoot (Split-Path -Parent $SecretsDir))
if ($locked.Fixed) { Write-Host $locked.Message -ForegroundColor Yellow }
$keyFile = Join-Path $SecretsDir $script:OrbitKeyFile
$infoFile = Join-Path $SecretsDir $script:OrbitKeyInfoFile
if (Test-Path -LiteralPath $keyFile) {
    if (-not $Rotate) { throw "A signing key already exists ($keyFile). Use -Rotate to replace it (read the help first)." }
    Move-Item -LiteralPath $keyFile -Destination (Join-Path $SecretsDir $script:OrbitKeyPrevious) -Force
    if (Test-Path -LiteralPath $infoFile) { Move-Item -LiteralPath $infoFile -Destination (Join-Path $SecretsDir $script:OrbitKeyInfoPrev) -Force }
    Write-Host "Old key kept as $($script:OrbitKeyPrevious). Publish the next version with -UsePreviousKey." -ForegroundColor Yellow
}

if ($WithPassphrase -and -not $Passphrase) {
    $Passphrase = Read-Host -AsSecureString 'New passphrase for the signing key (min 12 characters)'
    $again = Read-Host -AsSecureString 'Repeat the passphrase'
    $a = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Passphrase)
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($again)
    try {
        $same = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($a) -ceq [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b)
    } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($a); [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
    if (-not $same) { throw 'The passphrases do not match.' }
}
if ($Passphrase -and $Passphrase.Length -lt 12) { throw 'Use a passphrase of at least 12 characters.' }

$rsa = New-OrbitRsa
try {
    Save-OrbitSigningKey -Rsa $rsa -Path $keyFile -Passphrase $Passphrase
    $pub = ConvertTo-OrbitPublicKeyJson -Rsa $rsa
    $keyId = ($pub | ConvertFrom-Json).key_id
    $info = [ordered]@{
        key_id = $keyId
        alg = $script:OrbitSigAlg
        bits = $rsa.KeySize
        passphrase = [bool]($Passphrase -and $Passphrase.Length -gt 0)
        created_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
        created_by = "$env:USERDOMAIN\$env:USERNAME"
    }
    Write-OrbitNoBom -Path $infoFile -Text (ConvertTo-Json -InputObject $info)
    Write-OrbitNoBom -Path (Join-Path $SecretsDir 'orbit-agent-signing.pub.txt') -Text $pub
    $pubDir = Split-Path -Parent $PublicKeyPath
    if (-not (Test-Path -LiteralPath $pubDir)) { New-Item -ItemType Directory -Path $pubDir -Force | Out-Null }
    Write-OrbitNoBom -Path $PublicKeyPath -Text $pub
} finally { $rsa.Dispose() }

# Prove the saved key opens and signs.
$check = Import-OrbitSigningKey -SecretsDir $SecretsDir -Passphrase $Passphrase
try {
    $probe = [Text.Encoding]::UTF8.GetBytes('orbit key check')
    if (-not (Test-OrbitSignatureJson -Data $probe -SigJson (New-OrbitSignatureJson -Rsa $check -Data $probe) -PublicKeyJson $pub)) { throw 'Key check failed' }
} finally { $check.Dispose() }

Write-Host "Signing key created. Key id: $keyId" -ForegroundColor Green
Write-Host "  Private key (DPAPI, only you): $keyFile"
Write-Host "  Public key (commit it):        $PublicKeyPath"
Write-Host 'Next: commit agent\installer\update-pubkey.txt, then install or push the agent (it copies the key to every PC).'
