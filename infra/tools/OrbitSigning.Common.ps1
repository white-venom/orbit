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

# ---- Orbit Setup build records (security review B11) -------------------------------------------------------------
# New-OrbitSetupExe.ps1 writes <exe>.build.json next to each build; -UploadOnly and Publish-OrbitSetupSite.ps1 only
# hand out a file that still matches its record and that has this repo's Orbit root CA and update keys built in, so a
# swapped or foreign Orbit-Setup-<v>.exe in Downloads is never uploaded or published.

function Get-OrbitSetupFacts {
    # What an Orbit Setup program carries, read from its bytes (nothing is loaded or run): its SHA-256, the root CA
    # (the PEM resource Orbit.RootCa.crt) and the update key ids (Orbit.UpdateKeys.txt).
    param([string]$Path)
    $bytes = [IO.File]::ReadAllBytes($Path)
    $text = [Text.Encoding]::ASCII.GetString($bytes)
    $cas = @([regex]::Matches($text, '-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----') | ForEach-Object {
        (New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (, [Text.Encoding]::ASCII.GetBytes($_.Value))).Thumbprint
    })
    $ids = @([regex]::Matches($text, '"key_id":"([0-9a-f]{16})"') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
    return [pscustomobject]@{ Sha256 = (Get-OrbitSha256Hex $bytes); RootCa = $cas; UpdateKeyIds = $ids }
}

function Get-OrbitTrustedKeyIds {
    # The update key ids the PCs trust: agent\installer\update-pubkey.txt (+ update-pubkey.previous.txt in a rotation).
    param([string]$AgentDir)
    $ids = @()
    foreach ($name in 'update-pubkey.txt', 'update-pubkey.previous.txt') {
        $f = Join-Path $AgentDir "installer\$name"
        if (Test-Path -LiteralPath $f) {
            $k = ([IO.File]::ReadAllText($f)).Trim().TrimStart([char]0xFEFF) | ConvertFrom-Json
            $ids += Get-OrbitKeyId ([Convert]::FromBase64String($k.n))
        }
    }
    return @($ids | Sort-Object -Unique)
}

function Write-OrbitSetupRecord {
    param([string]$Path, [string]$Version)
    $f = Get-OrbitSetupFacts $Path
    $record = [ordered]@{
        file = (Split-Path -Leaf $Path); version = $Version; sha256 = $f.Sha256
        built_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'); built_by = $env:USERNAME
        root_ca = @($f.RootCa); update_keys = @($f.UpdateKeyIds)
    }
    Write-OrbitNoBom ($Path + '.build.json') ((ConvertTo-Json -InputObject $record -Depth 3) + "`n")
}

function Assert-OrbitSetupExe {
    # Refuses an Orbit Setup program that changed since its build, or that trusts another root CA or other update keys
    # than this repo. Returns its facts.
    param([string]$Path, [string]$AgentDir)
    $rec = $Path + '.build.json'
    if (-not (Test-Path -LiteralPath $rec)) {
        throw "$(Split-Path -Leaf $Path) has no build record ($(Split-Path -Leaf $rec)). Build it with New-OrbitSetupExe.ps1 (that writes the record), then upload / publish that file."
    }
    $r = ([IO.File]::ReadAllText($rec)).Trim().TrimStart([char]0xFEFF) | ConvertFrom-Json
    $f = Get-OrbitSetupFacts $Path
    if ($r.sha256 -ne $f.Sha256) { throw "$(Split-Path -Leaf $Path) changed since it was built (SHA-256 $($f.Sha256), the build record says $($r.sha256))." }
    $caFile = Join-Path $AgentDir 'installer\bin\orbit-root-ca.crt'
    if (Test-Path -LiteralPath $caFile) {
        $want = (New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $caFile).Thumbprint
        if (@($f.RootCa).Count -ne 1 -or $f.RootCa[0] -ne $want) { throw "$(Split-Path -Leaf $Path) has another Orbit root CA built in ($(@($f.RootCa) -join ', ')) than $caFile ($want)." }
    }
    $keys = Get-OrbitTrustedKeyIds $AgentDir
    if (($f.UpdateKeyIds -join ',') -ne ($keys -join ',')) { throw "$(Split-Path -Leaf $Path) trusts update keys $($f.UpdateKeyIds -join ', '); this repo trusts $($keys -join ', '). Rebuild it." }
    return $f
}

# ---- Orbit Linux Setup (agent\linux\orbit-linux-setup.py, on the public page) -------------------------------------
function Get-OrbitLinuxSetupScript {
    # The setup script with the Orbit root CA in place of its one {{ORBIT_ROOT_CA}}: the certificate only, rebuilt as
    # PEM from its own bytes (nothing else from the file can come along), LF line ends, UTF-8 without BOM.
    # Returns Text, Bytes, Sha256 and CaThumbprint. The script holds nothing else secret (no Zabbix key, no token).
    param([string]$ScriptPath, [string]$CaPath)
    if (-not (Test-Path -LiteralPath $ScriptPath)) { throw "Orbit Linux Setup not found: $ScriptPath" }
    if (-not (Test-Path -LiteralPath $CaPath)) { throw "Orbit root CA not found: $CaPath (copy it from the VM first, docs\setup\05-first-test-pcs.md)." }
    $raw = [IO.File]::ReadAllBytes($CaPath)
    if ([Text.Encoding]::ASCII.GetString($raw) -match 'PRIVATE KEY') { throw "$CaPath holds a private key: only the public certificate may go into the setup script." }
    $ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList (, $raw)
    if ($ca.HasPrivateKey) { throw "$CaPath carries a private key; only the public certificate may go into the setup script." }
    if ($ca.Subject -ne $ca.Issuer) { throw "$CaPath is not a root CA ($($ca.Subject))." }
    $b64 = [Convert]::ToBase64String($ca.RawData)
    $lines = for ($i = 0; $i -lt $b64.Length; $i += 64) { $b64.Substring($i, [Math]::Min(64, $b64.Length - $i)) }
    $pem = "-----BEGIN CERTIFICATE-----`n" + (@($lines) -join "`n") + "`n-----END CERTIFICATE-----"
    $src = ([IO.File]::ReadAllText($ScriptPath)).TrimStart([char]0xFEFF).Replace("`r`n", "`n")
    $n = [regex]::Matches($src, [regex]::Escape('{{ORBIT_ROOT_CA}}')).Count
    if ($n -ne 1) { throw "$ScriptPath must hold the placeholder {{ORBIT_ROOT_CA}} exactly once (found $n)." }
    $text = $src.Replace('{{ORBIT_ROOT_CA}}', $pem)
    $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes($text)
    return [pscustomobject]@{ Text = $text; Bytes = $bytes; Sha256 = (Get-OrbitSha256Hex $bytes); CaThumbprint = $ca.Thumbprint }
}
