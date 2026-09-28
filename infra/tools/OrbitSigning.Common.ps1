# OrbitSigning.Common.ps1
# Shared helpers for the agent update signing tools (New-OrbitAgentSigningKey.ps1, Publish-OrbitAgentUpdate.ps1).
# Dot-source it:  . "$PSScriptRoot\OrbitSigning.Common.ps1"      Windows PowerShell 5.1, no modules.
#
# Key: RSA-3072, signatures RSASSA-PKCS1-v1_5 with SHA-256 ("RSA-PKCS1-SHA256"). Ed25519 would be nicer, but
# .NET Framework (PowerShell 5.1 on the PCs) cannot verify it; RSA works on every Windows 10/11/Server 2016+.
# The private key is stored only as a DPAPI blob (current Windows user, plus optional passphrase) in
# <VmRoot>\secrets. It never goes into the repo or the VM.

Set-StrictMode -Version 2.0
Add-Type -AssemblyName System.Security

$script:OrbitSigAlg       = 'RSA-PKCS1-SHA256'
$script:OrbitKeyFile      = 'orbit-agent-signing.key.dpapi'
$script:OrbitKeyInfoFile  = 'orbit-agent-signing.json'
$script:OrbitKeyPrevious  = 'orbit-agent-signing.previous.key.dpapi'
$script:OrbitKeyInfoPrev  = 'orbit-agent-signing.previous.json'
$script:OrbitKeyBits      = 3072

function Get-OrbitSha256Hex {
    param([byte[]]$Bytes)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return (-join ($sha.ComputeHash($Bytes) | ForEach-Object { $_.ToString('x2') })) } finally { $sha.Dispose() }
}

function Get-OrbitKeyId {
    # First 16 hex characters of SHA-256 over the modulus without leading zero bytes (same as the backend
    # and the updater compute).
    param([byte[]]$Modulus)
    $start = 0
    while ($start -lt $Modulus.Length - 1 -and $Modulus[$start] -eq 0) { $start++ }
    return (Get-OrbitSha256Hex ([byte[]]$Modulus[$start..($Modulus.Length - 1)])).Substring(0, 16)
}

function New-OrbitRsa {
    # PROV_RSA_AES (24) so SHA-256 signatures work; the key is never persisted in a Windows key container.
    $csp = New-Object Security.Cryptography.CspParameters -ArgumentList 24
    $rsa = New-Object Security.Cryptography.RSACryptoServiceProvider -ArgumentList $script:OrbitKeyBits, $csp
    $rsa.PersistKeyInCsp = $false
    return $rsa
}

function ConvertTo-OrbitPublicKeyJson {
    param([Security.Cryptography.RSACryptoServiceProvider]$Rsa)
    $p = $Rsa.ExportParameters($false)
    $o = [ordered]@{
        alg    = $script:OrbitSigAlg
        key_id = (Get-OrbitKeyId $p.Modulus)
        n      = [Convert]::ToBase64String($p.Modulus)
        e      = [Convert]::ToBase64String($p.Exponent)
    }
    return (ConvertTo-Json -InputObject $o -Compress)
}

function Get-OrbitEntropy {
    # Extra DPAPI entropy: a fixed label, plus the SHA-256 of the passphrase when one is used.
    param([Security.SecureString]$Passphrase)
    $label = [Text.Encoding]::UTF8.GetBytes('orbit-agent-signing-v1')
    if (-not $Passphrase -or $Passphrase.Length -eq 0) { return ,$label }
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Passphrase)
    try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    $hash = [Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($plain))
    $plain = $null
    return ,([byte[]]($label + $hash))
}

function Set-OrbitOwnerOnlyAcl {
    # Only the current Windows user may read the file (no inheritance).
    param([string]$Path)
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl = New-Object Security.AccessControl.FileSecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner($me)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($me, 'FullControl', 'Allow')))
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function Save-OrbitSigningKey {
    param([Security.Cryptography.RSACryptoServiceProvider]$Rsa, [string]$Path, [Security.SecureString]$Passphrase)
    $xml = [Text.Encoding]::UTF8.GetBytes($Rsa.ToXmlString($true))
    try {
        $blob = [Security.Cryptography.ProtectedData]::Protect($xml, (Get-OrbitEntropy $Passphrase), 'CurrentUser')
    } finally { [Array]::Clear($xml, 0, $xml.Length) }
    [IO.File]::WriteAllText($Path, [Convert]::ToBase64String($blob), [Text.Encoding]::ASCII)
    Set-OrbitOwnerOnlyAcl -Path $Path
}

function Read-OrbitKeyInfo {
    param([string]$SecretsDir, [switch]$Previous)
    $f = Join-Path $SecretsDir $(if ($Previous) { $script:OrbitKeyInfoPrev } else { $script:OrbitKeyInfoFile })
    if (-not (Test-Path -LiteralPath $f)) { return $null }
    return ([IO.File]::ReadAllText($f) | ConvertFrom-Json)
}

function Import-OrbitSigningKey {
    # Returns an RSACryptoServiceProvider with the private key. Asks for the passphrase when the key has one.
    param([string]$SecretsDir, [switch]$Previous, [Security.SecureString]$Passphrase)
    $f = Join-Path $SecretsDir $(if ($Previous) { $script:OrbitKeyPrevious } else { $script:OrbitKeyFile })
    if (-not (Test-Path -LiteralPath $f)) { throw "Signing key not found: $f. Create it once with infra\tools\New-OrbitAgentSigningKey.ps1." }
    $info = Read-OrbitKeyInfo -SecretsDir $SecretsDir -Previous:$Previous
    $needsPass = $info -and $info.PSObject.Properties['passphrase'] -and [bool]$info.passphrase
    if ($needsPass -and -not $Passphrase) { $Passphrase = Read-Host -AsSecureString 'Signing key passphrase' }
    try {
        $xml = [Security.Cryptography.ProtectedData]::Unprotect([Convert]::FromBase64String(([IO.File]::ReadAllText($f)).Trim()), (Get-OrbitEntropy $Passphrase), 'CurrentUser')
    } catch {
        throw "Cannot open the signing key (wrong Windows user or wrong passphrase): $($_.Exception.Message)"
    }
    try {
        $rsa = New-OrbitRsa
        $rsa.FromXmlString([Text.Encoding]::UTF8.GetString($xml))
    } finally { [Array]::Clear($xml, 0, $xml.Length) }
    if ($rsa.KeySize -lt $script:OrbitKeyBits) { throw "Signing key is only $($rsa.KeySize) bits" }
    return $rsa
}

function New-OrbitSignatureJson {
    # The content of manifest.sig / rollback.sig for the exact bytes $Data.
    param([Security.Cryptography.RSACryptoServiceProvider]$Rsa, [byte[]]$Data)
    $sig = $Rsa.SignData($Data, 'SHA256')
    if (-not $Rsa.VerifyData($Data, 'SHA256', $sig)) { throw 'Signature self-check failed' }
    $o = [ordered]@{
        alg    = $script:OrbitSigAlg
        key_id = (Get-OrbitKeyId $Rsa.ExportParameters($false).Modulus)
        sig    = [Convert]::ToBase64String($sig)
    }
    return (ConvertTo-Json -InputObject $o -Compress)
}

function Test-OrbitSignatureJson {
    # Verifies a .sig JSON against $Data with a public key JSON (update-pubkey.txt format).
    param([byte[]]$Data, [string]$SigJson, [string]$PublicKeyJson)
    $k = $PublicKeyJson.TrimStart([char]0xFEFF) | ConvertFrom-Json
    $s = $SigJson.TrimStart([char]0xFEFF) | ConvertFrom-Json
    if ($k.alg -ne $script:OrbitSigAlg -or $s.alg -ne $script:OrbitSigAlg -or $s.key_id -ne $k.key_id) { return $false }
    $rsa = New-Object Security.Cryptography.RSACryptoServiceProvider
    try {
        $rsa.PersistKeyInCsp = $false
        $p = New-Object Security.Cryptography.RSAParameters
        $p.Modulus = [Convert]::FromBase64String($k.n)
        $p.Exponent = [Convert]::FromBase64String($k.e)
        $rsa.ImportParameters($p)
        return $rsa.VerifyData($Data, 'SHA256', [Convert]::FromBase64String($s.sig))
    } finally { $rsa.Dispose() }
}

function Write-OrbitNoBom {
    param([string]$Path, [string]$Text)
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
}
