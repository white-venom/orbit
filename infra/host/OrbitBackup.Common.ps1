# OrbitBackup.Common.ps1
# Shared helpers for the encrypted GitHub copy of the Orbit backups:
#   Push-OrbitBackupToGitHub.ps1 (encrypt + upload + verify + retention) and Get-OrbitBackupFromGitHub.ps1 (restore).
# Dot-source it:  . (Join-Path $here 'OrbitBackup.Common.ps1')      Windows PowerShell 5.1 (.NET 4.7.2+) or PowerShell 7.
#
# ---- File format "ORBITBAK" version 1 (one file per backup folder, extension .orbitbak) ----------------------------
#   offset  size  field
#   0       8     magic, ASCII "ORBITBAK"
#   8       1     format version = 1
#   9       1     algorithm id   = 1 (PBKDF2-HMAC-SHA256 -> AES-256-CBC/PKCS7 + HMAC-SHA256, encrypt-then-MAC)
#   10      4     PBKDF2 iterations, unsigned 32-bit big-endian (600000)
#   14      16    salt (random)
#   30      16    IV (random)
#   46      16    key check value
#   62      n     ciphertext: AES-256-CBC with PKCS7 padding of a ZIP archive of the backup folder (n = k * 16)
#   62+n    32    tag: HMAC-SHA256(mac key, bytes 0 .. 62+n-1), i.e. over the whole header and the ciphertext
# Keys: K = PBKDF2-HMAC-SHA256(UTF-8(NFC(passphrase)), salt, iterations, 32 bytes). Then HKDF-Expand (RFC 5869, one block):
#   enc key   = HMAC-SHA256(K, "orbit-backup v1 encryption"     || 0x01)
#   mac key   = HMAC-SHA256(K, "orbit-backup v1 authentication" || 0x01)
#   key check = first 16 bytes of HMAC-SHA256(K, "orbit-backup v1 key check" || 0x01)
# Why CBC + HMAC and not GCM: AES-GCM is not in .NET Framework 4.x (Windows PowerShell 5.1). Decryption checks the key check
# value (wrong passphrase) and then the tag over the whole file (changed or damaged file) BEFORE it decrypts anything.
# ---------------------------------------------------------------------------------------------------------------------

Add-Type -AssemblyName System.Security
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$script:OrbitBakMagic       = [byte[]][Text.Encoding]::ASCII.GetBytes('ORBITBAK')
$script:OrbitBakVersion     = 1
$script:OrbitBakAlgorithm   = 1
$script:OrbitBakIterations  = 600000
$script:OrbitBakHeaderSize  = 62
$script:OrbitBakTagSize     = 32
$script:OrbitBakMinPassLen  = 16
$script:OrbitBakMaxAsset    = 2000000000          # GitHub's limit is 2 GiB per release asset; stay below it
$script:OrbitBakStampRegex  = '^\d{4}-\d{2}-\d{2}_\d{4}$'
$script:OrbitBakTagPrefix   = 'backup-'
$script:OrbitBakEntropy     = [byte[]][Text.Encoding]::ASCII.GetBytes('orbit-github-backup-passphrase-v1')
$script:OrbitGhExe          = $null

# ---------------------------------------------------------------- small helpers

function Get-OrbitBakRandom([int]$Count) {
    $b = New-Object byte[] $Count
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($b) } finally { $rng.Dispose() }
    return ,$b
}

function Get-OrbitBakHmac([byte[]]$Key, [byte[]]$Data) {
    $h = New-Object Security.Cryptography.HMACSHA256 -ArgumentList (, $Key)
    try { return ,$h.ComputeHash($Data) } finally { $h.Dispose() }
}

function Test-OrbitBakBytesEqual([byte[]]$A, [byte[]]$B) {
    # Constant-time compare (same length required).
    if ($null -eq $A -or $null -eq $B -or $A.Length -ne $B.Length) { return $false }
    $diff = 0
    for ($i = 0; $i -lt $A.Length; $i++) { $diff = $diff -bor ($A[$i] -bxor $B[$i]) }
    return ($diff -eq 0)
}

function Get-OrbitBakFileSha256([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-OrbitBakTag([string]$Stamp) { return $script:OrbitBakTagPrefix + $Stamp }
function Get-OrbitBakAssetName([string]$Stamp) { return "orbit-backup-$Stamp.orbitbak" }

function ConvertTo-OrbitBakStamp([string]$NameOrTag) {
    # 'backup-2026-10-05_0130', '2026-10-05_0130' or 'orbit-backup-2026-10-05_0130.orbitbak' -> '2026-10-05_0130' (or $null)
    $m = [regex]::Match("$NameOrTag", '(\d{4}-\d{2}-\d{2}_\d{4})')
    if (-not $m.Success) { return $null }
    $d = [datetime]::MinValue
    if (-not [datetime]::TryParseExact($m.Groups[1].Value, 'yyyy-MM-dd_HHmm', [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$d)) { return $null }
    return $m.Groups[1].Value
}

# ---------------------------------------------------------------- folders and files only this user can read

function Set-OrbitBakPrivateAcl {
    # Inheritance off. -UserOnly: the current Windows user only. Otherwise the current user + SYSTEM + Administrators
    # (the same set as the locked C:\Orbit-Backups).
    param([string]$Path, [switch]$UserOnly)
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $sids = @($me)
    if (-not $UserOnly) {
        $sids += New-Object Security.Principal.SecurityIdentifier -ArgumentList 'S-1-5-18'       # SYSTEM
        $sids += New-Object Security.Principal.SecurityIdentifier -ArgumentList 'S-1-5-32-544'   # Administrators
    }
    $isDir = Test-Path -LiteralPath $Path -PathType Container
    if ($isDir) {
        $acl = New-Object Security.AccessControl.DirectorySecurity
        $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    } else {
        $acl = New-Object Security.AccessControl.FileSecurity
        $inherit = [Security.AccessControl.InheritanceFlags]::None
    }
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in $sids) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule -ArgumentList $sid, 'FullControl', $inherit, 'None', 'Allow'))
    }
    # .NET Framework writes only the access list (Set-Acl on a folder also asks for the audit privilege, which a
    # standard user lacks). PowerShell 7 has no such static method: Set-Acl there.
    $full = (Resolve-Path -LiteralPath $Path).ProviderPath
    if ($isDir -and [IO.Directory].GetMethod('SetAccessControl', [type[]]@([string], [Security.AccessControl.DirectorySecurity]))) {
        [IO.Directory]::SetAccessControl($full, $acl)
    } elseif (-not $isDir -and [IO.File].GetMethod('SetAccessControl', [type[]]@([string], [Security.AccessControl.FileSecurity]))) {
        [IO.File]::SetAccessControl($full, $acl)
    } else {
        Set-Acl -LiteralPath $full -AclObject $acl
    }
}

function New-OrbitBakPrivateDirectory {
    param([string]$Path, [switch]$UserOnly)
    if (-not (Test-Path -LiteralPath $Path)) { New-Item -ItemType Directory -Path $Path -Force | Out-Null }
    Set-OrbitBakPrivateAcl -Path $Path -UserOnly:$UserOnly
    return (Resolve-Path -LiteralPath $Path).ProviderPath
}

function Remove-OrbitBakPath([string]$Path) {
    if ($Path -and (Test-Path -LiteralPath $Path)) { Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue }
}

# ---------------------------------------------------------------- passphrase (never printed, never logged)

function ConvertFrom-OrbitBakSecure([Security.SecureString]$Secure) {
    # UTF-8 bytes of the NFC-normalized passphrase. The caller clears the array after use.
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secure)
    try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    try { return ,([Text.Encoding]::UTF8.GetBytes($plain.Normalize([Text.NormalizationForm]::FormC))) } finally { $plain = $null }
}

function Test-OrbitBakPassphraseEqual([Security.SecureString]$First, [Security.SecureString]$Second) {
    $one = ConvertFrom-OrbitBakSecure $First; $two = ConvertFrom-OrbitBakSecure $Second
    try {
        $sha = [Security.Cryptography.SHA256]::Create()
        try { return (Test-OrbitBakBytesEqual $sha.ComputeHash($one) $sha.ComputeHash($two)) } finally { $sha.Dispose() }
    } finally { [Array]::Clear($one, 0, $one.Length); [Array]::Clear($two, 0, $two.Length) }
}

function Get-OrbitBakDefaultPassphrasePath {
    return (Join-Path $env:LOCALAPPDATA 'OrbitBackup\passphrase.dpapi')
}

function Save-OrbitBakPassphrase {
    # Checks the two entries, then stores the passphrase DPAPI-protected (current Windows user) in a file only this
    # user can read. Refuses to replace a saved one without -Force.
    param([string]$Path, [Security.SecureString]$First, [Security.SecureString]$Second, [switch]$Force)
    if ((Test-Path -LiteralPath $Path) -and -not $Force) {
        throw "A backup passphrase is already saved for $env:USERNAME ($Path). To replace it use -SetPassphrase -Force. The copies already on GitHub stay locked with the OLD passphrase: keep the old one too until they have aged out (12 months)."
    }
    if ($null -eq $First -or $First.Length -lt $script:OrbitBakMinPassLen) { throw "The passphrase is too short: use at least $($script:OrbitBakMinPassLen) characters (for example 5 or more random words)." }
    if (-not (Test-OrbitBakPassphraseEqual $First $Second)) { throw 'The two entries do not match. Nothing was saved.' }
    $dir = Split-Path -Parent $Path
    New-OrbitBakPrivateDirectory -Path $dir -UserOnly | Out-Null
    $bytes = ConvertFrom-OrbitBakSecure $First
    try { $blob = [Security.Cryptography.ProtectedData]::Protect($bytes, $script:OrbitBakEntropy, 'CurrentUser') }
    finally { [Array]::Clear($bytes, 0, $bytes.Length) }
    $tmp = "$Path.new"
    [IO.File]::WriteAllText($tmp, [Convert]::ToBase64String($blob), [Text.Encoding]::ASCII)
    Set-OrbitBakPrivateAcl -Path $tmp -UserOnly
    Move-Item -LiteralPath $tmp -Destination $Path -Force
    Set-OrbitBakPrivateAcl -Path $Path -UserOnly
}

function Read-OrbitBakPassphrase {
    # Returns the saved passphrase as a SecureString.
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        throw "No backup passphrase is saved for Windows user $env:USERNAME ($Path). Set it once: .\Push-OrbitBackupToGitHub.ps1 -SetPassphrase"
    }
    try {
        $bytes = [Security.Cryptography.ProtectedData]::Unprotect([Convert]::FromBase64String(([IO.File]::ReadAllText($Path)).Trim()), $script:OrbitBakEntropy, 'CurrentUser')
    } catch {
        throw "Windows user $env:USERNAME cannot open the saved backup passphrase ($Path): another user saved it, or the Windows password was reset by an admin. Run -SetPassphrase -Force and type the same passphrase again."
    }
    try {
        $text = [Text.Encoding]::UTF8.GetString($bytes)
        $s = New-Object Security.SecureString
        foreach ($ch in $text.ToCharArray()) { $s.AppendChar($ch) }
        $s.MakeReadOnly()
        return $s
    } finally { [Array]::Clear($bytes, 0, $bytes.Length); $text = $null }
}

function Read-OrbitBakPassphraseFromUser([string]$Prompt = 'Backup passphrase') {
    return (Read-Host -AsSecureString -Prompt $Prompt)
}

# ---------------------------------------------------------------- key derivation, encrypt, decrypt

function Get-OrbitBakKeys {
    param([Security.SecureString]$Passphrase, [byte[]]$Salt, [int]$Iterations)
    $pw = ConvertFrom-OrbitBakSecure $Passphrase
    try {
        $kdf = New-Object Security.Cryptography.Rfc2898DeriveBytes -ArgumentList $pw, $Salt, $Iterations, ([Security.Cryptography.HashAlgorithmName]::SHA256)
        try { $k = $kdf.GetBytes(32) } finally { $kdf.Dispose() }
    } finally { [Array]::Clear($pw, 0, $pw.Length) }
    try {
        $label = { param($t) [byte[]]([Text.Encoding]::ASCII.GetBytes($t) + [byte]1) }
        $check = Get-OrbitBakHmac $k (& $label 'orbit-backup v1 key check')
        return [pscustomobject]@{
            Enc   = (Get-OrbitBakHmac $k (& $label 'orbit-backup v1 encryption'))
            Mac   = (Get-OrbitBakHmac $k (& $label 'orbit-backup v1 authentication'))
            Check = [byte[]]$check[0..15]
        }
    } finally { [Array]::Clear($k, 0, $k.Length) }
}

function New-OrbitBakAes {
    $aes = [Security.Cryptography.Aes]::Create()
    $aes.KeySize = 256
    $aes.Mode = [Security.Cryptography.CipherMode]::CBC
    $aes.Padding = [Security.Cryptography.PaddingMode]::PKCS7
    return $aes
}

function Get-OrbitBakStreamHmac {
    # HMAC-SHA256 over the first $Length bytes of $Stream (from position 0).
    param([IO.Stream]$Stream, [long]$Length, [byte[]]$Key)
    $h = New-Object Security.Cryptography.HMACSHA256 -ArgumentList (, $Key)
    try {
        $Stream.Position = 0
        $buf = New-Object byte[] 1048576
        $left = $Length
        while ($left -gt 0) {
            $n = $Stream.Read($buf, 0, [int][Math]::Min([long]$buf.Length, $left))
            if ($n -le 0) { throw 'Unexpected end of file.' }
            [void]$h.TransformBlock($buf, 0, $n, $null, 0)
            $left -= $n
        }
        [void]$h.TransformFinalBlock((New-Object byte[] 0), 0, 0)
        return ,$h.Hash
    } finally { $h.Dispose() }
}

function Protect-OrbitBakFile {
    # Encrypts $InputPath (a zip) into $OutputPath in the ORBITBAK v1 format.
    param([string]$InputPath, [string]$OutputPath, [Security.SecureString]$Passphrase, [int]$Iterations = $script:OrbitBakIterations)
    $salt = Get-OrbitBakRandom 16
    $iv = Get-OrbitBakRandom 16
    $keys = Get-OrbitBakKeys -Passphrase $Passphrase -Salt $salt -Iterations $Iterations
    $iter = [BitConverter]::GetBytes([uint32]$Iterations)
    if ([BitConverter]::IsLittleEndian) { [Array]::Reverse($iter) }
    $header = [byte[]]($script:OrbitBakMagic + [byte]$script:OrbitBakVersion + [byte]$script:OrbitBakAlgorithm + $iter + $salt + $iv + $keys.Check)
    if ($header.Length -ne $script:OrbitBakHeaderSize) { throw "Internal error: header is $($header.Length) bytes" }
    $out = $null; $cs = $null; $in = $null; $aes = $null; $ok = $false; $created = $false
    try {
        $out = New-Object IO.FileStream -ArgumentList $OutputPath, ([IO.FileMode]::CreateNew), ([IO.FileAccess]::ReadWrite), ([IO.FileShare]::None)
        $created = $true
        $out.Write($header, 0, $header.Length)
        $aes = New-OrbitBakAes
        $cs = New-Object Security.Cryptography.CryptoStream -ArgumentList $out, $aes.CreateEncryptor($keys.Enc, $iv), ([Security.Cryptography.CryptoStreamMode]::Write)
        $in = [IO.File]::OpenRead($InputPath)
        $in.CopyTo($cs, 1048576)
        $in.Dispose(); $in = $null
        $cs.FlushFinalBlock()
        $out.Flush()
        $len = $out.Length
        $tag = Get-OrbitBakStreamHmac -Stream $out -Length $len -Key $keys.Mac
        $out.Position = $len
        $out.Write($tag, 0, $tag.Length)
        $out.Flush()
        $ok = $true
    } finally {
        if ($in) { $in.Dispose() }
        if ($cs) { try { $cs.Dispose() } catch { } }
        if ($out) { $out.Dispose() }
        if ($aes) { $aes.Dispose() }
        [Array]::Clear($keys.Enc, 0, $keys.Enc.Length); [Array]::Clear($keys.Mac, 0, $keys.Mac.Length)
        if (-not $ok -and $created) { Remove-Item -LiteralPath $OutputPath -Force -ErrorAction SilentlyContinue }
    }
}

function Read-OrbitBakHeader {
    # Parses and checks the fixed header. Returns salt, IV, iterations, key check and the ciphertext length.
    param([IO.Stream]$Stream)
    $len = $Stream.Length
    if ($len -lt ($script:OrbitBakHeaderSize + 16 + $script:OrbitBakTagSize)) { throw 'This is not an Orbit encrypted backup (.orbitbak) file, or it is cut short.' }
    $h = New-Object byte[] $script:OrbitBakHeaderSize
    $Stream.Position = 0
    $read = 0
    while ($read -lt $h.Length) { $n = $Stream.Read($h, $read, $h.Length - $read); if ($n -le 0) { throw 'Unexpected end of file.' }; $read += $n }
    if (-not (Test-OrbitBakBytesEqual ([byte[]]$h[0..7]) $script:OrbitBakMagic)) { throw 'This is not an Orbit encrypted backup (.orbitbak) file (wrong magic bytes).' }
    if ($h[8] -ne $script:OrbitBakVersion -or $h[9] -ne $script:OrbitBakAlgorithm) { throw "This .orbitbak file uses format $($h[8]) / algorithm $($h[9]); this script reads format 1 / algorithm 1. Use a newer Orbit repo version." }
    $it = [byte[]]$h[10..13]
    if ([BitConverter]::IsLittleEndian) { [Array]::Reverse($it) }
    $iterations = [BitConverter]::ToUInt32($it, 0)
    if ($iterations -lt 100000 -or $iterations -gt 10000000) { throw "The file header is damaged (PBKDF2 iterations $iterations are out of range)." }
    $ctLen = $len - $script:OrbitBakHeaderSize - $script:OrbitBakTagSize
    if ($ctLen -le 0 -or ($ctLen % 16) -ne 0) { throw 'The file was changed or damaged (its length is not valid). Download it again.' }
    return [pscustomobject]@{
        Header = $h; Iterations = [int]$iterations; Salt = [byte[]]$h[14..29]; IV = [byte[]]$h[30..45]
        Check = [byte[]]$h[46..61]; CipherLength = [long]$ctLen; FileLength = [long]$len
    }
}

function Unprotect-OrbitBakFile {
    # Checks the passphrase and the tag over the whole file first, then decrypts into $OutputPath (the zip).
    # Throws 'Wrong passphrase ...' or 'The file was changed or damaged ...'; leaves no output file on failure.
    param([string]$InputPath, [string]$OutputPath, [Security.SecureString]$Passphrase)
    $in = $null; $outFs = $null; $cs = $null; $aes = $null; $keys = $null; $ok = $false; $created = $false
    try {
        $in = New-Object IO.FileStream -ArgumentList $InputPath, ([IO.FileMode]::Open), ([IO.FileAccess]::Read), ([IO.FileShare]::Read)
        $hd = Read-OrbitBakHeader -Stream $in
        $keys = Get-OrbitBakKeys -Passphrase $Passphrase -Salt $hd.Salt -Iterations $hd.Iterations
        if (-not (Test-OrbitBakBytesEqual $keys.Check $hd.Check)) { throw 'Wrong passphrase (or a damaged file header). Nothing was decrypted.' }
        $body = $hd.FileLength - $script:OrbitBakTagSize
        $calc = Get-OrbitBakStreamHmac -Stream $in -Length $body -Key $keys.Mac
        $tag = New-Object byte[] $script:OrbitBakTagSize
        $in.Position = $body
        $read = 0
        while ($read -lt $tag.Length) { $n = $in.Read($tag, $read, $tag.Length - $read); if ($n -le 0) { throw 'Unexpected end of file.' }; $read += $n }
        if (-not (Test-OrbitBakBytesEqual $calc $tag)) { throw 'The file was changed or damaged (its HMAC-SHA256 tag does not match). Nothing was decrypted. Download it again.' }
        $aes = New-OrbitBakAes
        $outFs = New-Object IO.FileStream -ArgumentList $OutputPath, ([IO.FileMode]::CreateNew), ([IO.FileAccess]::Write), ([IO.FileShare]::None)
        $created = $true
        $cs = New-Object Security.Cryptography.CryptoStream -ArgumentList $outFs, $aes.CreateDecryptor($keys.Enc, $hd.IV), ([Security.Cryptography.CryptoStreamMode]::Write)
        $in.Position = $script:OrbitBakHeaderSize
        $buf = New-Object byte[] 1048576
        $left = $hd.CipherLength
        while ($left -gt 0) {
            $n = $in.Read($buf, 0, [int][Math]::Min([long]$buf.Length, $left))
            if ($n -le 0) { throw 'Unexpected end of file.' }
            $cs.Write($buf, 0, $n)
            $left -= $n
        }
        $cs.FlushFinalBlock()
        $ok = $true
    } finally {
        if ($cs) { try { $cs.Dispose() } catch { } }
        if ($outFs) { $outFs.Dispose() }
        if ($in) { $in.Dispose() }
        if ($aes) { $aes.Dispose() }
        if ($keys) { [Array]::Clear($keys.Enc, 0, $keys.Enc.Length); [Array]::Clear($keys.Mac, 0, $keys.Mac.Length) }
        if (-not $ok -and $created) { Remove-Item -LiteralPath $OutputPath -Force -ErrorAction SilentlyContinue }
    }
}

# ---------------------------------------------------------------- backup folders: hash lists, archive, extract

function Get-OrbitBakHashList {
    # Relative path -> lower-case SHA-256 of every file under $Path (sorted, ordinal).
    param([string]$Path)
    $root = (Resolve-Path -LiteralPath $Path).ProviderPath.TrimEnd('\')
    $list = New-Object 'System.Collections.Generic.SortedDictionary[string,string]' ([StringComparer]::OrdinalIgnoreCase)
    foreach ($f in @(Get-ChildItem -LiteralPath $root -File -Recurse -Force)) {
        $list[$f.FullName.Substring($root.Length + 1)] = Get-OrbitBakFileSha256 $f.FullName
    }
    return $list
}

function Compare-OrbitBakHashList {
    # Returns a list of differences (empty = identical).
    param($Expected, $Actual)
    $problems = @()
    foreach ($k in $Expected.Keys) {
        if (-not $Actual.ContainsKey($k)) { $problems += "missing: $k" }
        elseif ($Actual[$k] -ne $Expected[$k]) { $problems += "different: $k" }
    }
    foreach ($k in $Actual.Keys) { if (-not $Expected.ContainsKey($k)) { $problems += "extra: $k" } }
    return ,$problems
}

function Test-OrbitBakSha256Sums {
    # Checks the SHA256SUMS file written by orbit-backup.sh inside the VM. Returns a list of problems (empty = OK).
    param([string]$Path)
    $sums = Join-Path $Path 'SHA256SUMS'
    if (-not (Test-Path -LiteralPath $sums)) { return ,@('SHA256SUMS is missing') }
    $problems = @(); $count = 0
    foreach ($line in [IO.File]::ReadAllLines($sums)) {
        $m = [regex]::Match($line, '^([0-9a-fA-F]{64})\s+\*?(.+)$')
        if (-not $m.Success) { continue }
        $count++
        $f = Join-Path $Path ($m.Groups[2].Value.Trim() -replace '/', '\')
        if (-not (Test-Path -LiteralPath $f)) { $problems += "missing: $($m.Groups[2].Value)" }
        elseif ((Get-OrbitBakFileSha256 $f) -ne $m.Groups[1].Value.ToLowerInvariant()) { $problems += "checksum differs: $($m.Groups[2].Value)" }
    }
    if ($count -eq 0) { $problems += 'SHA256SUMS lists no files' }
    return ,$problems
}

function New-OrbitBakArchive {
    # Zips $SourceDir (into $WorkDir, removed right after) and encrypts it to $OutputPath.
    param([string]$SourceDir, [string]$OutputPath, [Security.SecureString]$Passphrase, [string]$WorkDir)
    $zip = Join-Path $WorkDir ('plain-' + [guid]::NewGuid().ToString('N') + '.zip')
    try {
        [IO.Compression.ZipFile]::CreateFromDirectory($SourceDir, $zip, [IO.Compression.CompressionLevel]::Fastest, $false)
        Protect-OrbitBakFile -InputPath $zip -OutputPath $OutputPath -Passphrase $Passphrase
    } finally { Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue }
}

function Expand-OrbitBakArchive {
    # Decrypts $ArchivePath (zip into $WorkDir, removed right after) and unpacks it into $Destination (must be empty
    # or missing). Entries that would land outside $Destination are refused.
    param([string]$ArchivePath, [string]$Destination, [Security.SecureString]$Passphrase, [string]$WorkDir)
    $zipPath = Join-Path $WorkDir ('plain-' + [guid]::NewGuid().ToString('N') + '.zip')
    $zip = $null
    try {
        Unprotect-OrbitBakFile -InputPath $ArchivePath -OutputPath $zipPath -Passphrase $Passphrase
        if (-not (Test-Path -LiteralPath $Destination)) { New-Item -ItemType Directory -Path $Destination -Force | Out-Null }
        $destFull = (Resolve-Path -LiteralPath $Destination).ProviderPath.TrimEnd('\')
        $zip = [IO.Compression.ZipFile]::OpenRead($zipPath)
        foreach ($e in $zip.Entries) {
            $rel = $e.FullName -replace '/', '\'
            if ($rel.EndsWith('\')) { continue }
            $target = [IO.Path]::GetFullPath((Join-Path $destFull $rel))
            if (-not $target.StartsWith($destFull + '\', [StringComparison]::OrdinalIgnoreCase)) { throw "Refusing an archive entry outside the target folder: $($e.FullName)" }
            $parent = Split-Path -Parent $target
            if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
            $src = $e.Open()
            try {
                $dst = New-Object IO.FileStream -ArgumentList $target, ([IO.FileMode]::CreateNew), ([IO.FileAccess]::Write), ([IO.FileShare]::None)
                try { $src.CopyTo($dst, 1048576) } finally { $dst.Dispose() }
            } finally { $src.Dispose() }
        }
    } finally {
        if ($zip) { $zip.Dispose() }
        Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue
    }
}

# ---------------------------------------------------------------- retention (14 daily + 12 monthly)

function Get-OrbitBakRetention {
    # Daily: the newest backup of each of the $KeepDaily most recent days that have a backup.
    # Monthly: the first (earliest) backup of each of the $KeepMonthly most recent months that have a backup.
    # Everything else: delete. Names that are not a valid yyyy-MM-dd_HHmm stamp are left out (never deleted).
    param([string[]]$Stamps, [int]$KeepDaily = 14, [int]$KeepMonthly = 12)
    $items = @()
    foreach ($s in @($Stamps | Where-Object { $_ } | Sort-Object -Unique)) {
        if ($s -notmatch $script:OrbitBakStampRegex) { continue }
        $d = [datetime]::MinValue
        if (-not [datetime]::TryParseExact($s, 'yyyy-MM-dd_HHmm', [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$d)) { continue }
        $items += [pscustomobject]@{ Stamp = $s; When = $d; Day = $s.Substring(0, 10); Month = $s.Substring(0, 7) }
    }
    $daily = @{}; $monthly = @{}
    $days = @($items | Group-Object Day | Sort-Object Name -Descending | Select-Object -First $KeepDaily)
    foreach ($g in $days) { $daily[(@($g.Group | Sort-Object When -Descending)[0]).Stamp] = $true }
    $months = @($items | Group-Object Month | Sort-Object Name -Descending | Select-Object -First $KeepMonthly)
    foreach ($g in $months) { $monthly[(@($g.Group | Sort-Object When)[0]).Stamp] = $true }
    foreach ($i in @($items | Sort-Object When -Descending)) {
        $reasons = @()
        if ($daily.ContainsKey($i.Stamp)) { $reasons += 'daily' }
        if ($monthly.ContainsKey($i.Stamp)) { $reasons += 'monthly' }
        [pscustomobject]@{ Stamp = $i.Stamp; Keep = ($reasons.Count -gt 0); Reason = $(if ($reasons) { $reasons -join '+' } else { 'delete' }) }
    }
}

# ---------------------------------------------------------------- GitHub CLI

function Resolve-OrbitBakGh {
    param([string]$GhPath)
    if ($GhPath) {
        if (-not (Test-Path -LiteralPath $GhPath)) { throw "GitHub CLI not found at $GhPath" }
        $script:OrbitGhExe = (Resolve-Path -LiteralPath $GhPath).ProviderPath
        return $script:OrbitGhExe
    }
    $cmd = Get-Command -Name 'gh.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $candidates = @()
    if ($cmd) { $candidates += $cmd.Source }
    $candidates += (Join-Path $env:USERPROFILE 'tools\gh\bin\gh.exe')
    if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles 'GitHub CLI\gh.exe') }
    if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA 'Programs\GitHub CLI\gh.exe') }
    foreach ($c in $candidates) { if ($c -and (Test-Path -LiteralPath $c)) { $script:OrbitGhExe = $c; return $c } }
    throw 'GitHub CLI (gh) not found. Install it (https://cli.github.com) or pass -GhPath <path to gh.exe>, then sign in once: gh auth login'
}

function Invoke-OrbitBakGh {
    # Runs gh with the given arguments. Returns Code, Out (stdout) and Err (stderr). Never throws on a gh error.
    param([string[]]$Arguments)
    if (-not $script:OrbitGhExe) { Resolve-OrbitBakGh | Out-Null }
    $env:GH_PROMPT_DISABLED = '1'
    $env:GH_NO_UPDATE_NOTIFIER = '1'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = 0
    try { $raw = & $script:OrbitGhExe @Arguments 2>&1; $code = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
    $out = @(); $err = @()
    foreach ($r in @($raw)) { if ($r -is [Management.Automation.ErrorRecord]) { $err += "$r" } else { $out += "$r" } }
    return [pscustomobject]@{ Code = [int]$code; Out = ($out -join "`n"); Err = ($err -join "`n") }
}

function ConvertFrom-OrbitBakJson([string]$Text) {
    if ([string]::IsNullOrWhiteSpace($Text)) { return @() }
    $o = ConvertFrom-Json -InputObject $Text
    return @($o | ForEach-Object { $_ } | Where-Object { $null -ne $_ })
}

function Get-OrbitBakRepoState {
    # Exists / Visibility / IsEmpty of a GitHub repo, or Problem = missing | auth | error.
    param([string]$Repo)
    $r = Invoke-OrbitBakGh @('repo', 'view', $Repo, '--json', 'nameWithOwner,visibility,isEmpty')
    $text = ($r.Out + "`n" + $r.Err).Trim()
    if ($r.Code -ne 0) {
        $problem = 'error'
        if ($text -match 'Could not resolve to a Repository|HTTP 404|Not Found') { $problem = 'missing' }
        elseif ($text -match 'gh auth login|not logged|authentication|HTTP 401|Bad credentials') { $problem = 'auth' }
        return [pscustomobject]@{ Exists = $false; Visibility = ''; IsEmpty = $false; Problem = $problem; Detail = $text }
    }
    try { $j = ConvertFrom-Json -InputObject $r.Out } catch { return [pscustomobject]@{ Exists = $false; Visibility = ''; IsEmpty = $false; Problem = 'error'; Detail = "unexpected gh output: $text" } }
    return [pscustomobject]@{ Exists = $true; Visibility = "$($j.visibility)".ToUpperInvariant(); IsEmpty = [bool]$j.isEmpty; Problem = ''; Detail = '' }
}

function Assert-OrbitBakPrivateRepo {
    # Throws a clear message unless $Repo exists, is PRIVATE and has at least one commit (a release tag needs one).
    param([string]$Repo)
    $s = Get-OrbitBakRepoState -Repo $Repo
    if (-not $s.Exists) {
        switch ($s.Problem) {
            'missing' { throw "The GitHub repo $Repo does not exist (or this GitHub login cannot see it). Create it PRIVATE first: gh repo create $Repo --private --add-readme --description `"Orbit encrypted backups`"" }
            'auth'    { throw "The GitHub CLI is not signed in for Windows user $env:USERNAME. Run: gh auth login   ($($s.Detail))" }
            default   { throw "Cannot check the GitHub repo ${Repo}: $($s.Detail)" }
        }
    }
    if ($s.Visibility -ne 'PRIVATE') {
        throw "Refusing to upload: the GitHub repo $Repo is $($s.Visibility), not PRIVATE. Make it private (gh repo edit $Repo --visibility private --accept-visibility-change-consequences) or use another private repo."
    }
    if ($s.IsEmpty) {
        throw "The GitHub repo $Repo has no commit yet, and a release needs one. Add a README on github.com (or create the repo with --add-readme), then run again."
    }
    return $s
}

function Get-OrbitBakReleases {
    # The backup releases (tags backup-yyyy-MM-dd_HHmm) of $Repo, newest first. Other releases are ignored.
    param([string]$Repo)
    $r = Invoke-OrbitBakGh @('release', 'list', '-R', $Repo, '--limit', '1000', '--json', 'tagName,isDraft,createdAt')
    if ($r.Code -ne 0) { throw "Cannot list the releases of ${Repo}: $(($r.Out + ' ' + $r.Err).Trim())" }
    $list = @()
    foreach ($x in @(ConvertFrom-OrbitBakJson $r.Out)) {
        $tag = "$($x.tagName)"
        if (-not $tag.StartsWith($script:OrbitBakTagPrefix)) { continue }
        $stamp = $tag.Substring($script:OrbitBakTagPrefix.Length)
        if ($stamp -notmatch $script:OrbitBakStampRegex -or -not (ConvertTo-OrbitBakStamp $stamp)) { continue }
        $list += [pscustomobject]@{ Tag = $tag; Stamp = $stamp; IsDraft = [bool]$x.isDraft; CreatedAt = "$($x.createdAt)" }
    }
    return @($list | Sort-Object Stamp -Descending)
}

function Get-OrbitBakReleaseInfo {
    # Asset name/size and the SHA-256 written in the release notes ('' when none).
    param([string]$Repo, [string]$Tag)
    $r = Invoke-OrbitBakGh @('release', 'view', $Tag, '-R', $Repo, '--json', 'tagName,isDraft,body,assets')
    if ($r.Code -ne 0) { throw "Release $Tag not found in ${Repo}: $(($r.Out + ' ' + $r.Err).Trim())" }
    $j = ConvertFrom-Json -InputObject $r.Out
    $m = [regex]::Match("$($j.body)", 'sha256:\s*([0-9a-fA-F]{64})')
    return [pscustomobject]@{
        Tag = $Tag; IsDraft = [bool]$j.isDraft
        Assets = @($j.assets | ForEach-Object { $_ } | Where-Object { $null -ne $_ } | ForEach-Object { [pscustomobject]@{ Name = "$($_.name)"; Size = [long]$_.size } })
        Sha256 = $(if ($m.Success) { $m.Groups[1].Value.ToLowerInvariant() } else { '' })
    }
}

function Save-OrbitBakReleaseAsset {
    # Downloads one asset of a release into $Directory. Returns the file path.
    param([string]$Repo, [string]$Tag, [string]$AssetName, [string]$Directory)
    $r = Invoke-OrbitBakGh @('release', 'download', $Tag, '-R', $Repo, '-p', $AssetName, '-D', $Directory, '--clobber')
    $f = Join-Path $Directory $AssetName
    if ($r.Code -ne 0 -or -not (Test-Path -LiteralPath $f)) { throw "Download of $AssetName ($Tag) failed: $(($r.Out + ' ' + $r.Err).Trim())" }
    return $f
}
