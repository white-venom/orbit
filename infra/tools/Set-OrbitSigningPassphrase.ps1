<#
.SYNOPSIS
    Changes the passphrase of the agent update signing key. The key itself stays the same, so every PC keeps trusting
    the updates signed with it (nothing to reinstall).

.DESCRIPTION
    Asks for the current passphrase (only when the key has one), then for the new one twice (at least 12 characters;
    -NoPassphrase removes it, the key is then protected by your Windows user only). It keeps a copy of the old key
    file until the new one has been opened again and checked against orbit-agent-signing.pub.txt, then deletes the copy.
    Run it as the same Windows user that made the key. Nothing is shown on screen or written to a log.

.EXAMPLE
    .\Set-OrbitSigningPassphrase.ps1
#>
[CmdletBinding()]
param(
    [string]$SecretsDir = 'E:\Orbit-VM\secrets',
    [switch]$NoPassphrase,
    # The current passphrase as text, typed by you on the command line (when the hidden prompt is awkward).
    [string]$OldPassphrase
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\OrbitSigning.Common.ps1"

$keyFile = Join-Path $SecretsDir $script:OrbitKeyFile
$infoFile = Join-Path $SecretsDir $script:OrbitKeyInfoFile
$pubFile = Join-Path $SecretsDir 'orbit-agent-signing.pub.txt'
if (-not (Test-Path -LiteralPath $keyFile)) { throw "Signing key not found: $keyFile" }

# 1. Open the key with the current passphrase (Import-OrbitSigningKey asks for it when the key has one).
if ($OldPassphrase) {
    $rsa = Import-OrbitSigningKey -SecretsDir $SecretsDir -Passphrase (ConvertTo-SecureString $OldPassphrase -AsPlainText -Force)
    $OldPassphrase = $null
} else {
    $rsa = Import-OrbitSigningKey -SecretsDir $SecretsDir
}
$keyId = Get-OrbitKeyId $rsa.ExportParameters($false).Modulus
if (Test-Path -LiteralPath $pubFile) {
    $pubId = ([IO.File]::ReadAllText($pubFile).TrimStart([char]0xFEFF) | ConvertFrom-Json).key_id
    if ($pubId -ne $keyId) { throw "The key file and orbit-agent-signing.pub.txt don't match ($keyId vs $pubId): nothing changed." }
}

# 2. The new passphrase, twice.
$new = $null
if (-not $NoPassphrase) {
    $a = Read-Host -AsSecureString 'New signing key passphrase (at least 12 characters)'
    $b = Read-Host -AsSecureString 'Type it again'
    $pa = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($a)
    $pb = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($b)
    try {
        $sa = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pa)
        $sb = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pb)
        if ($sa -cne $sb) { throw 'The two entries do not match: nothing changed.' }
        if ($sa.Length -lt 12) { throw 'The passphrase is too short (at least 12 characters): nothing changed.' }
    } finally {
        $sa = $null; $sb = $null
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pa); [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pb)
    }
    $new = $a
}

# 3. Keep the old file until the new one is checked.
$backup = "$keyFile.before-change"
Copy-Item -LiteralPath $keyFile -Destination $backup -Force
try {
    Save-OrbitSigningKey -Rsa $rsa -Path $keyFile -Passphrase $new
    $check = Import-OrbitSigningKey -SecretsDir $SecretsDir -Passphrase $(if ($new) { $new } else { New-Object Security.SecureString })
    if ((Get-OrbitKeyId $check.ExportParameters($false).Modulus) -ne $keyId) { throw 'The re-opened key is not the same key.' }
} catch {
    Copy-Item -LiteralPath $backup -Destination $keyFile -Force
    Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
    throw "Passphrase not changed (the old key file is back): $($_.Exception.Message)"
}
Remove-Item -LiteralPath $backup -Force

# 4. The info file says whether a passphrase is needed.
if (Test-Path -LiteralPath $infoFile) {
    $info = [IO.File]::ReadAllText($infoFile) | ConvertFrom-Json
    $o = [ordered]@{}
    foreach ($p in $info.PSObject.Properties) { $o[$p.Name] = $p.Value }
    $o['passphrase'] = [bool]$new
    $o['passphrase_changed_at'] = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    [IO.File]::WriteAllText($infoFile, (ConvertTo-Json -InputObject $o -Compress), [Text.Encoding]::ASCII)
}
Write-Host ("Done: the signing key {0} now opens with {1}. Write the passphrase down and keep it off this PC." -f $keyId, $(if ($new) { 'the new passphrase' } else { 'your Windows user only (no passphrase)' }))
