#Requires -Version 5.1
<#
.SYNOPSIS
    Builds and signs one Orbit agent release bundle, Orbit-Release-<version>.zip, for the dashboard's
    Admin -> Agent updates -> Releases -> Upload release (operator, host PC, no admin rights, nothing is uploaded).

.DESCRIPTION
    Run on the host PC as the operator (the Windows user that created the signing key).

      1. Opens the DPAPI-protected update signing key in <SecretsDir> (like Publish-OrbitAgentUpdate.ps1) and checks
         that it is the key in agent\installer\update-pubkey.txt, the key the PCs trust (-UsePreviousKey during a key
         rotation: signed with the old key, the package carries the new public key).
      2. The update package: New-OrbitAgentPackage.ps1 into a staging folder in %TEMP%, then manifest.sig.
         -PackageDir reuses a package folder that is already built and signed (e.g. E:\Orbit-VM\agent-packages\0.2.4
         from Publish-OrbitAgentUpdate.ps1): its signature and hashes are checked first.
      3. The installer zip for new PCs: New-OrbitInstallerZip.ps1 (never -Upload) into the staging folder. It needs the
         tray app (infra\tools\New-OrbitSetupExe.ps1 first, or -AllowNoTray) and the Zabbix key
         (agent\installer\bin\orbit-zabbix.psk, or -ZabbixPskPath; -AllowNoPsk builds without one).
         -InstallerZip reuses an installer zip built before (it must hold this agent version and the trusted key).
      4. release.json: version, build time, who built it, notes, key id, the SHA-256 of the update package's
         manifest.json, and the installer zip's name, size and SHA-256. release.sig: release.json signed with the
         same key and scheme as manifest.sig (RSA-PKCS1-SHA256).
      5. Orbit-Release-<version>.zip in <OutDir> (default: $HOME\Orbit-releases, on C:): written under a temporary
         name, checked again like the server checks it (every signature and hash), then renamed. <OutDir> and the
         staging folder are private (only you, SYSTEM and Administrators): created locked, or locked when others can
         open them; the build stops when that fails.

    The private key never leaves this PC. The bundle holds public, signed files and the installer zip, which carries
    the Zabbix key: keep the bundle like the installer zip (only on this PC and the Orbit server). Upload it on the
    dashboard as a super admin: Orbit checks the signature with the key the PCs trust and never signs anything itself.
    Orbit Setup then installs this installer only after checking release.sig with the key built into it.
    Versions never change: a version that is already on the server with other content is refused. Keep every
    Orbit-Release-<version>.zip: it can be uploaded again after a restore.

.EXAMPLE
    .\infra\tools\New-OrbitRelease.ps1 -Notes '0.2.4: work hours and app usage'
.EXAMPLE
    .\infra\tools\New-OrbitRelease.ps1 -PackageDir E:\Orbit-VM\agent-packages\0.2.4 -InstallerZip $HOME\Downloads\Orbit-Agent-Installer-0.2.4.zip
    (a release of what is already published over SSH, so Orbit Setup accepts that installer too)
.EXAMPLE
    .\infra\tools\New-OrbitRelease.ps1 -SecretsDir $env:TEMP\keys -AgentDir $env:TEMP\agent -ZabbixPskPath $env:TEMP\test.psk -AllowNoTray -SkipGitCheck -OutDir $env:TEMP\rel
    (a test build with a throw-away key)
.EXAMPLE
    .\infra\tools\New-OrbitRelease.ps1 -Linux -Notes '0.1.1: signed automatic updates'
    Linux agent release Orbit-Release-Linux-<version>.zip (version: agent\linux\VERSION), signed with the same key:
      update\orbit-agent-linux-<v>.tar.gz + manifest.json + manifest.sig   the signed update package the Linux updater
          (agent\linux\updater\orbit_updater.py) installs: agent\linux without tests, caches and bin\, plus
          bin\update-pubkey.txt and bin\orbit-root-ca.crt. Never the Zabbix key or MeshCentral files (the package can
          be downloaded by anyone who reaches Orbit, like the Windows packages).
      installer\Orbit-Agent-Linux-<v>.tar.gz   the installer for new Linux devices (New-OrbitLinuxInstaller.ps1, with
          the Zabbix key unless -AllowNoPsk; or -InstallerTarball to reuse one built before)
      release.json + release.sig                product "orbit-agent-linux", naming both
    Upload it like a Windows release (Admin -> Agent updates -> Releases); the Windows path above is unchanged.
#>
[CmdletBinding()]
param(
    [switch]$Linux,
    [string]$InstallerTarball,
    [string]$Python = 'python',
    [string]$Notes = '',
    [string]$OutDir,
    [string]$SecretsDir,
    [string]$AgentDir,
    [string]$PackageDir,
    [string]$InstallerZip,
    [string]$ZabbixPskPath,
    [switch]$AllowNoPsk,
    [switch]$AllowNoTray,
    [switch]$IncludeZabbixMsi,
    [switch]$IncludeMeshAgent,
    [switch]$UsePreviousKey,
    [Security.SecureString]$Passphrase,
    [string]$VmRoot = 'E:\Orbit-VM',
    [string]$CreatedBy = $env:USERNAME,
    [switch]$SkipGitCheck,
    [switch]$AllowDirty,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. (Join-Path $PSScriptRoot 'OrbitSigning.Common.ps1')
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'host\OrbitPrivateFolder.ps1')
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
# $PSScriptRoot is empty inside param() defaults under 'powershell.exe -File' (PS 5.1): set defaults here.
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $AgentDir) { $AgentDir = Join-Path $Repo 'agent' }
$AgentDir = (Resolve-Path -LiteralPath $AgentDir).Path
if (-not $SecretsDir) { $SecretsDir = Join-Path $VmRoot 'secrets' }
if (-not $OutDir) { $OutDir = Join-Path $HOME 'Orbit-releases' }
if ($CreatedBy -notmatch '^[A-Za-z0-9._ -]{1,64}$') { $CreatedBy = 'operator' }
if ($Notes.Length -gt 2000) { throw 'Notes: at most 2000 characters' }
$VersionRe = '^\d{1,4}\.\d{1,4}\.\d{1,6}$'
$Utf8 = New-Object Text.UTF8Encoding($false)

function Step([string]$m) { Write-Host "== $m" -ForegroundColor White }

function Assert-NotBuilt([string]$Version) {
    $f = Join-Path $OutDir "Orbit-Release-$Version.zip"
    if ((Test-Path -LiteralPath $f) -and -not $Force) {
        throw "Release $Version is already built: $f. Versions never change: upload that file, or raise agent\VERSION (-Force builds it again)."
    }
    return $f
}

function Get-FileSha256([string]$Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }

function Read-ZipText([IO.Compression.ZipArchive]$Zip, [string]$Name, [int]$Max = 65536) {
    # One member of a zip as UTF-8 text ($null when it is missing or too large). Names with \ or / both match.
    $e = $Zip.Entries | Where-Object { $_.FullName.Replace('\', '/') -eq $Name } | Select-Object -First 1
    if (-not $e -or $e.Length -gt $Max) { return $null }
    $r = New-Object IO.StreamReader($e.Open(), $Utf8)
    try { return $r.ReadToEnd() } finally { $r.Dispose() }
}

function Test-PackageFolder([string]$Folder, [string[]]$TrustedKeys) {
    # A signed update package folder, checked like the backend and the PCs check it. Returns the manifest.
    foreach ($n in 'manifest.json', 'manifest.sig') {
        if (-not (Test-Path -LiteralPath (Join-Path $Folder $n))) { throw "$Folder has no $n" }
    }
    $bytes = [IO.File]::ReadAllBytes((Join-Path $Folder 'manifest.json'))
    $sig = [IO.File]::ReadAllText((Join-Path $Folder 'manifest.sig'))
    $signed = @($TrustedKeys | Where-Object { Test-OrbitSignatureJson -Data $bytes -SigJson $sig -PublicKeyJson $_ })
    if ($signed.Count -eq 0) { throw "manifest.sig in $Folder is not a signature of a key the PCs trust" }
    $m = $Utf8.GetString($bytes).TrimStart([char]0xFEFF) | ConvertFrom-Json
    if ($m.product -ne 'orbit-agent' -or $m.version -notmatch $VersionRe) { throw "$Folder\manifest.json is not an Orbit agent manifest" }
    $zip = Join-Path $Folder "orbit-agent-$($m.version).zip"
    if (-not (Test-Path -LiteralPath $zip)) { throw "$Folder has no orbit-agent-$($m.version).zip" }
    if ((Get-Item -LiteralPath $zip).Length -ne [long]$m.package_size -or (Get-FileSha256 $zip) -ne $m.package_sha256) {
        throw "orbit-agent-$($m.version).zip in $Folder does not match its manifest"
    }
    return $m
}

function Test-InstallerFile([string]$Path, [string]$Version, [string[]]$TrustedIds) {
    # An installer zip for this version that gives new PCs a key they will trust (and, unless -AllowNoPsk, the Zabbix key).
    $z = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $ver = Read-ZipText $z 'agent/VERSION' 64
        if (-not $ver -or $ver.Trim() -ne $Version) { throw "$Path holds agent '$(if ($ver) { $ver.Trim() })', not $Version." }
        $pub = Read-ZipText $z 'agent/installer/update-pubkey.txt' 16384
        if (-not $pub) { throw "$Path has no agent/installer/update-pubkey.txt: PCs installed from it would get no automatic updates." }
        $id = ($pub.TrimStart([char]0xFEFF) | ConvertFrom-Json).key_id
        if ($TrustedIds -notcontains $id) { throw "$Path gives new PCs the update key $id, not the one the PCs trust ($($TrustedIds -join ', '))." }
        $hasPsk = @($z.Entries | Where-Object { $_.FullName.Replace('\', '/') -eq 'agent/installer/bin/orbit-zabbix.psk' }).Count -gt 0
        if (-not $hasPsk -and -not $AllowNoPsk) { throw "$Path has no Zabbix key (agent/installer/bin/orbit-zabbix.psk). Build it with the key, or use -AllowNoPsk." }
    } finally { $z.Dispose() }
}

function Get-MeshAgentEntry([string]$Path) {
    # The installer zip's one agent/installer/bin/meshagent*.exe as {path, size, sha256}, or $null without exactly one.
    # release.json names it (signed), so "Repair remote control" (T7, backend app/mesh_repair.py) can send a PC just
    # that program instead of the whole zip.
    $z = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $hits = @($z.Entries | Where-Object { $_.FullName.Replace('\', '/') -imatch '^agent/installer/bin/meshagent[^/]*\.exe$' })
        if ($hits.Count -ne 1) { return $null }
        $e = $hits[0]
        $sha = [Security.Cryptography.SHA256]::Create()
        $s = $e.Open()
        try { $hash = (-join ($sha.ComputeHash($s) | ForEach-Object { $_.ToString('x2') })) } finally { $s.Dispose(); $sha.Dispose() }
        return [ordered]@{ path = $e.FullName.Replace('\', '/'); size = [long]$e.Length; sha256 = $hash }
    } finally { $z.Dispose() }
}

function Add-ZipFile([IO.Compression.ZipArchive]$Zip, [string]$Name, [string]$Path) {
    # Forward slashes and fixed names only: the server reads the bundle by these exact member names.
    $level = if ($Name -like '*.zip' -or $Name -like '*.tar.gz') { [IO.Compression.CompressionLevel]::NoCompression } else { [IO.Compression.CompressionLevel]::Optimal }
    $e = $Zip.CreateEntry($Name, $level)
    $e.LastWriteTime = [DateTimeOffset]::UtcNow
    $src = [IO.File]::OpenRead($Path)
    try { $dst = $e.Open(); try { $src.CopyTo($dst) } finally { $dst.Dispose() } } finally { $src.Dispose() }
}

function Test-Bundle([string]$Path, [string]$Version, [string]$SignerPub) {
    # The finished bundle, checked the way the Orbit server checks it before it is renamed to its final name.
    $z = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $names = @($z.Entries | ForEach-Object { $_.FullName })
        $want = @('release.json', 'release.sig', 'update/manifest.json', 'update/manifest.sig', "update/orbit-agent-$Version.zip", "installer/Orbit-Agent-Installer-$Version.zip")
        if (Compare-Object ($names | Sort-Object) ($want | Sort-Object)) { throw "The bundle holds $($names -join ', ') instead of the 6 release files." }
        $tmp = Join-Path $stage 'check'
        New-Item -ItemType Directory -Force -Path $tmp | Out-Null
        foreach ($e in $z.Entries) {
            $out = Join-Path $tmp ($e.FullName -replace '/', '_')
            [IO.Compression.ZipFileExtensions]::ExtractToFile($e, $out, $true)
        }
        $rel = [IO.File]::ReadAllBytes((Join-Path $tmp 'release.json'))
        if (-not (Test-OrbitSignatureJson -Data $rel -SigJson ([IO.File]::ReadAllText((Join-Path $tmp 'release.sig'))) -PublicKeyJson $SignerPub)) { throw 'release.sig does not verify' }
        $doc = $Utf8.GetString($rel) | ConvertFrom-Json
        if ($doc.version -ne $Version) { throw "release.json names $($doc.version)" }
        if ((Get-OrbitSha256Hex ([IO.File]::ReadAllBytes((Join-Path $tmp 'update_manifest.json')))) -ne $doc.update.manifest_sha256) { throw 'release.json names another manifest.json' }
        $inst = Join-Path $tmp "installer_Orbit-Agent-Installer-$Version.zip"
        if ((Get-Item -LiteralPath $inst).Length -ne [long]$doc.installer.size -or (Get-FileSha256 $inst) -ne $doc.installer.sha256) { throw 'The installer zip does not match release.json' }
        $pkg = Join-Path $tmp 'pkgcheck'
        New-Item -ItemType Directory -Force -Path $pkg | Out-Null
        Copy-Item -LiteralPath (Join-Path $tmp 'update_manifest.json') -Destination (Join-Path $pkg 'manifest.json')
        Copy-Item -LiteralPath (Join-Path $tmp 'update_manifest.sig') -Destination (Join-Path $pkg 'manifest.sig')
        Copy-Item -LiteralPath (Join-Path $tmp "update_orbit-agent-$Version.zip") -Destination (Join-Path $pkg "orbit-agent-$Version.zip")
        [void](Test-PackageFolder $pkg @($SignerPub))
        Remove-Item -LiteralPath $tmp -Recurse -Force
    } finally { $z.Dispose() }
}

# ---------------------------------------------------------------- Linux release (-Linux)
# The Linux update package: agent\linux (no tests, caches, logs or bin\) + bin\update-pubkey.txt + bin\orbit-root-ca.crt,
# LF line ends and Linux modes, fixed file times, files at the top of the archive (as the updater expects them), and
# manifest.json listing every file with its SHA-256. Python's tarfile writes it (Windows' tar.exe can't set modes).
$LinuxPacker = @'
import gzip, hashlib, io, json, os, sys, tarfile, time
with open(sys.argv[1], "r", encoding="utf-8-sig") as fh:  # the arguments as JSON (PowerShell 5.1 drops empty ones)
    a = json.load(fh)
linux, version, pubkey, ca, out_dir, notes, min_inst, commit = (a[k] for k in ("linux", "version", "pubkey", "ca", "out_dir", "notes", "min_inst", "commit"))
SKIP_DIRS = {"tests", "test", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv", ".git"}
SKIP_EXT = {".pyc", ".pyo", ".log"}
TEXT_EXT = {".sh", ".py", ".conf", ".service", ".timer", ".txt", ".md", ".json", ".cfg", ".ini", ".template", ".crt",
            ".pem", ".asc"}
FIXED = 1767225600  # 2026-01-01T00:00:00Z: every file gets the same time (like the Windows packages)
entries = []
def add(rel, data):
    text = os.path.splitext(rel)[1].lower() in TEXT_EXT or rel == "VERSION" or data.startswith(b"#!")
    if text and b"\0" not in data:
        data = data.replace(b"\r\n", b"\n")
    mode = 0o755 if rel.endswith(".sh") or data.startswith(b"#!") else 0o644
    entries.append((rel, data, mode))
for dirpath, dirnames, filenames in os.walk(linux):
    rel_dir = os.path.relpath(dirpath, linux).replace(os.sep, "/")
    dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not (rel_dir == "." and d == "bin"))
    for f in sorted(filenames):
        if os.path.splitext(f)[1].lower() in SKIP_EXT or f.endswith(".settings") or f == "VERSION" and rel_dir == ".":
            continue
        rel = f if rel_dir == "." else rel_dir + "/" + f
        with open(os.path.join(dirpath, f), "rb") as fh:
            add(rel, fh.read())
add("VERSION", (version + "\n").encode())
with open(pubkey, "rb") as fh:
    add("bin/update-pubkey.txt", fh.read())
if ca and os.path.isfile(ca):
    with open(ca, "rb") as fh:
        add("bin/orbit-root-ca.crt", fh.read())
entries.sort(key=lambda e: e[0])
package = "orbit-agent-linux-%s.tar.gz" % version
raw = io.BytesIO()
with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
    with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for rel, data, mode in entries:
            ti = tarfile.TarInfo(rel)
            ti.size, ti.mode, ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname = len(data), mode, FIXED, 0, 0, "root", "root"
            tar.addfile(ti, io.BytesIO(data))
blob = raw.getvalue()
with open(os.path.join(out_dir, package), "wb") as fh:
    fh.write(blob)
manifest = {"format": 1, "product": "orbit-agent-linux", "version": version,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "min_installer_version": min_inst,
            "source_commit": commit or None, "notes": notes, "package": package,
            "package_sha256": hashlib.sha256(blob).hexdigest(), "package_size": len(blob),
            "files": [{"path": rel, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)} for rel, data, _ in entries]}
with open(os.path.join(out_dir, "manifest.json"), "wb") as fh:
    fh.write(json.dumps(manifest, indent=1).encode("utf-8"))
print(len(entries))
'@

function Read-TarText([string]$Tarball, [string]$Member) {
    # One small member of a .tar.gz as text (tar.exe ships with Windows 10 / Server 2019 and newer); $null when missing.
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = @(& tar.exe -xzOf $Tarball $Member 2>$null) } finally { $ErrorActionPreference = $old }
    if ($LASTEXITCODE -ne 0 -or $out.Count -eq 0) { return $null }
    return ($out -join "`n")
}

function Invoke-OrbitLinuxRelease {
    $linuxDir = Join-Path $AgentDir 'linux'
    $verFile = Join-Path $linuxDir 'VERSION'
    if (-not (Test-Path -LiteralPath $verFile)) { throw "No $verFile" }
    $ver = ([IO.File]::ReadAllText($verFile)).Trim()
    if ($ver -notmatch $VersionRe) { throw "agent\linux\VERSION must look like 1.2.3, not '$ver'" }
    $final = Join-Path $OutDir "Orbit-Release-Linux-$ver.zip"
    if ((Test-Path -LiteralPath $final) -and -not $Force) {
        throw "Linux release $ver is already built: $final. Versions never change: upload that file, or raise agent\linux\VERSION (-Force builds it again)."
    }
    $commit = ''
    if (-not $SkipGitCheck) {
        $git = 'C:\Users\SUJEET\tools\git\cmd\git.exe'
        if (-not (Test-Path -LiteralPath $git)) { $git = 'git' }
        $dirty = & $git -C $Repo status --porcelain -- agent/linux agent/installer/update-pubkey.txt
        if ($LASTEXITCODE -ne 0) { throw 'git status failed (use -SkipGitCheck when the folder is not a git checkout)' }
        if ($dirty -and -not $AllowDirty) { throw "agent\linux has uncommitted changes; commit first (or -AllowDirty for a test build):`n$($dirty -join "`n")" }
        $commit = (& $git -C $Repo rev-parse HEAD).Trim()
    }
    $py = Get-Command $Python -ErrorAction SilentlyContinue
    if (-not $py) { throw "Python 3 is needed to write the Linux package ('$Python' not found; give -Python)." }

    Step "2. Build and sign the Linux update package $ver"
    $packer = Join-Path $stage 'pack-linux.py'
    [IO.File]::WriteAllText($packer, $LinuxPacker, $Utf8)
    $pubForPkg = Join-Path $stage 'update-pubkey.txt'
    [IO.File]::WriteAllText($pubForPkg, $repoPub, $Utf8)   # devices get the repo key (the new one during a rotation)
    $ca = Join-Path $AgentDir 'installer\bin\orbit-root-ca.crt'
    $argFile = Join-Path $stage 'pack-linux.json'
    $packArgs = [ordered]@{ linux = $linuxDir; version = $ver; pubkey = $pubForPkg; ca = $(if (Test-Path -LiteralPath $ca) { $ca } else { '' })
        out_dir = $upd; notes = $Notes; min_inst = '0.1.0'; commit = $commit }
    [IO.File]::WriteAllText($argFile, (ConvertTo-Json -InputObject $packArgs), $Utf8)
    $n = & $py.Source $packer $argFile
    if ($LASTEXITCODE -ne 0) { throw "Writing the Linux update package failed (python exited with $LASTEXITCODE)" }
    $pkgName = "orbit-agent-linux-$ver.tar.gz"
    $manifestBytes = [IO.File]::ReadAllBytes((Join-Path $upd 'manifest.json'))
    $sigJson = New-OrbitSignatureJson -Rsa $rsa -Data $manifestBytes
    if (-not (Test-OrbitSignatureJson -Data $manifestBytes -SigJson $sigJson -PublicKeyJson $signerPub)) { throw 'Signature check failed' }
    Write-OrbitNoBom -Path (Join-Path $upd 'manifest.sig') -Text $sigJson
    $m = $Utf8.GetString($manifestBytes) | ConvertFrom-Json
    $paths = @($m.files | ForEach-Object { $_.path })
    foreach ($must in 'install-orbit-linux.sh', 'updater/orbit_updater.py', 'VERSION', 'bin/update-pubkey.txt') {
        if ($paths -notcontains $must) { throw "The Linux package misses $must" }
    }
    if ($paths | Where-Object { $_ -match '(^|/)(orbit-zabbix\.psk|meshagent[^/]*)$|^tests/' }) { throw 'The Linux package must not hold the Zabbix key, MeshCentral files or tests' }
    Write-Host "   Signed $pkgName ($n files) with key $signerId"

    $instName = "Orbit-Agent-Linux-$ver.tar.gz"
    $inst = Join-Path $instDir $instName
    if ($InstallerTarball) {
        Step "3. Check the Linux installer $InstallerTarball"
        Copy-Item -LiteralPath $InstallerTarball -Destination $inst
    } else {
        Step '3. Build the Linux installer'
        $instArgs = @{ OutDir = $instDir; AgentDir = $linuxDir; Force = $true; RequirePsk = (-not $AllowNoPsk); Python = $Python; VmRoot = $VmRoot }
        if ($ZabbixPskPath) { $instArgs.ZabbixPskPath = $ZabbixPskPath }
        if (Test-Path -LiteralPath $ca) { $instArgs.CaPath = $ca }
        & (Join-Path $PSScriptRoot 'New-OrbitLinuxInstaller.ps1') @instArgs
        if (-not (Test-Path -LiteralPath $inst)) { throw "New-OrbitLinuxInstaller.ps1 did not make $instName" }
    }
    $top = "Orbit-Agent-Linux-$ver"
    $inVer = Read-TarText $inst "$top/VERSION"
    if (-not $inVer -or $inVer.Trim() -ne $ver) { throw "$instName holds agent '$inVer', not $ver" }
    $instPub = Read-TarText $inst "$top/bin/update-pubkey.txt"
    if (-not $instPub) { throw "$instName has no bin/update-pubkey.txt: devices installed from it would take no automatic updates" }
    $instKey = ($instPub.TrimStart([char]0xFEFF) | ConvertFrom-Json).key_id
    if (@($signerId, $repoId) -notcontains $instKey) { throw "$instName gives devices the update key $instKey, not the one they trust ($repoId)" }

    Step '4. Sign release.json'
    $doc = [ordered]@{
        format     = 1
        kind       = 'release'
        product    = 'orbit-agent-linux'
        version    = $ver
        created_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
        created_by = $CreatedBy
        notes      = $Notes
        key_id     = $signerId
        update     = [ordered]@{ manifest_sha256 = (Get-OrbitSha256Hex $manifestBytes) }
        installer  = [ordered]@{ filename = $instName; size = [long](Get-Item -LiteralPath $inst).Length; sha256 = (Get-FileSha256 $inst) }
    }
    $relBytes = $Utf8.GetBytes((ConvertTo-Json -InputObject $doc -Depth 4))
    $relSig = New-OrbitSignatureJson -Rsa $rsa -Data $relBytes
    if (-not (Test-OrbitSignatureJson -Data $relBytes -SigJson $relSig -PublicKeyJson $signerPub)) { throw 'release.sig check failed' }

    Step "5. Write Orbit-Release-Linux-$ver.zip"
    $locked = New-OrbitPrivateFolder -Path $OutDir -AllowSid (Get-OrbitHostAccountSids -VmRoot $VmRoot) -Recurse
    if ($locked.Fixed) { Write-Host "   $($locked.Message)" -ForegroundColor Yellow }
    [IO.File]::WriteAllBytes((Join-Path $stage 'release.json'), $relBytes)
    Write-OrbitNoBom -Path (Join-Path $stage 'release.sig') -Text $relSig
    $tmpZip = "$final.tmp"
    if (Test-Path -LiteralPath $tmpZip) { [IO.File]::Delete($tmpZip) }
    $fs = [IO.File]::Open($tmpZip, 'CreateNew', 'ReadWrite', 'None')
    try {
        $zip = New-Object IO.Compression.ZipArchive -ArgumentList $fs, ([IO.Compression.ZipArchiveMode]::Create), $false
        try {
            Add-ZipFile $zip 'release.json' (Join-Path $stage 'release.json')
            Add-ZipFile $zip 'release.sig' (Join-Path $stage 'release.sig')
            foreach ($f in 'manifest.json', 'manifest.sig', $pkgName) { Add-ZipFile $zip "update/$f" (Join-Path $upd $f) }
            Add-ZipFile $zip "installer/$instName" $inst
        } finally { $zip.Dispose() }
    } finally { $fs.Dispose() }
    # Checked again from the finished file: release.sig, the manifest it names, manifest.sig, the package hash.
    $z = [IO.Compression.ZipFile]::OpenRead($tmpZip)
    try {
        $names = @($z.Entries | ForEach-Object { $_.FullName } | Sort-Object)
        $want = @("installer/$instName", 'release.json', 'release.sig', 'update/manifest.json', 'update/manifest.sig', "update/$pkgName") | Sort-Object
        if (Compare-Object $names $want) { throw "The bundle holds $($names -join ', ') instead of the 6 release files." }
        $read = { param($name) $ms = New-Object IO.MemoryStream; $s = ($z.Entries | Where-Object { $_.FullName -eq $name }).Open(); try { $s.CopyTo($ms) } finally { $s.Dispose() }; , $ms.ToArray() }
        $rel = & $read 'release.json'
        if (-not (Test-OrbitSignatureJson -Data $rel -SigJson ($Utf8.GetString((& $read 'release.sig'))) -PublicKeyJson $signerPub)) { throw 'release.sig does not verify' }
        $man = & $read 'update/manifest.json'
        if ((Get-OrbitSha256Hex $man) -ne $doc.update.manifest_sha256) { throw 'release.json names another manifest.json' }
        if (-not (Test-OrbitSignatureJson -Data $man -SigJson ($Utf8.GetString((& $read 'update/manifest.sig'))) -PublicKeyJson $signerPub)) { throw 'manifest.sig does not verify' }
        if ((Get-OrbitSha256Hex (& $read "update/$pkgName")) -ne $m.package_sha256) { throw 'The update package does not match its manifest' }
    } finally { $z.Dispose() }
    Move-Item -LiteralPath $tmpZip -Destination $final -Force
    $size = (Get-Item -LiteralPath $final).Length
    Write-Host ("Built {0} ({1:N1} MB, SHA-256 {2})" -f $final, ($size / 1MB), (Get-FileSha256 $final)) -ForegroundColor Green
    Write-Host 'Next: dashboard -> Admin -> Agent updates -> Releases -> Upload release, then roll it out to Linux devices. It holds the Zabbix key (in the installer): keep it on this PC only.'
    Write-Output $final
}

# ---------------------------------------------------------------- key
Step '1. Open the signing key'
$rsa = Import-OrbitSigningKey -SecretsDir $SecretsDir -Previous:$UsePreviousKey -Passphrase $Passphrase
$stage = Join-Path $env:TEMP ('orbit-release-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
try {
    $signerPub = ConvertTo-OrbitPublicKeyJson -Rsa $rsa
    $signerId = ($signerPub | ConvertFrom-Json).key_id
    $repoPubFile = Join-Path $AgentDir 'installer\update-pubkey.txt'
    if (-not (Test-Path -LiteralPath $repoPubFile)) { throw "No $repoPubFile (run New-OrbitAgentSigningKey.ps1)" }
    $repoPub = ([IO.File]::ReadAllText($repoPubFile)).Trim().TrimStart([char]0xFEFF)
    $repoId = ($repoPub | ConvertFrom-Json).key_id
    if ($UsePreviousKey) {
        Write-Host "   Signing with the PREVIOUS key $signerId; new PCs get the new public key $repoId." -ForegroundColor Yellow
    } elseif ($signerId -ne $repoId) {
        throw "The signing key ($signerId) is not the key in agent\installer\update-pubkey.txt ($repoId). PCs and Orbit Setup would refuse the release."
    } else { Write-Host "   Key id: $signerId" }

    [void](New-OrbitPrivateFolder -Path $stage)   # it will hold the installer zip with the Zabbix key (security review C1)
    $upd = Join-Path $stage 'update'
    $instDir = Join-Path $stage 'installer'
    New-Item -ItemType Directory -Path $upd, $instDir -Force | Out-Null
    if ($Linux) { Invoke-OrbitLinuxRelease; return }   # the Linux agent's own release; the Windows steps below are unchanged

    # ------------------------------------------------------------ update package
    if ($PackageDir) {
        Step "2. Check the signed update package in $PackageDir"
        $m = Test-PackageFolder (Resolve-Path -LiteralPath $PackageDir).Path @($signerPub, $repoPub)
        $ver = [string]$m.version
        foreach ($n in 'manifest.json', 'manifest.sig', "orbit-agent-$ver.zip") { Copy-Item -LiteralPath (Join-Path $PackageDir $n) -Destination (Join-Path $upd $n) }
        if (-not $Notes -and $m.notes) { $Notes = [string]$m.notes }
    } else {
        Step '2. Build and sign the update package'
        $agentVer = ([IO.File]::ReadAllText((Join-Path $AgentDir 'VERSION'))).Trim()
        [void](Assert-NotBuilt $agentVer)
        $pkgRoot = Join-Path $stage 'packages'
        $pkgArgs = @{ OutDir = $pkgRoot; AgentDir = $AgentDir; Notes = $Notes; SkipGitCheck = $SkipGitCheck; AllowDirty = $AllowDirty
            IncludeZabbixMsi = $IncludeZabbixMsi; IncludeMeshAgent = $IncludeMeshAgent }
        $folder = @(& (Join-Path $PSScriptRoot 'New-OrbitAgentPackage.ps1') @pkgArgs)[-1]
        $ver = Split-Path -Leaf $folder
        $manifestBytes = [IO.File]::ReadAllBytes((Join-Path $folder 'manifest.json'))
        $sigJson = New-OrbitSignatureJson -Rsa $rsa -Data $manifestBytes
        if (-not (Test-OrbitSignatureJson -Data $manifestBytes -SigJson $sigJson -PublicKeyJson $signerPub)) { throw 'Signature check failed' }
        Write-OrbitNoBom -Path (Join-Path $folder 'manifest.sig') -Text $sigJson
        foreach ($n in 'manifest.json', 'manifest.sig', "orbit-agent-$ver.zip") { Move-Item -LiteralPath (Join-Path $folder $n) -Destination (Join-Path $upd $n) }
        Write-Host "   Signed $ver with key $signerId"
    }
    if ($ver -notmatch $VersionRe) { throw "Bad version '$ver'" }
    $final = Assert-NotBuilt $ver

    # ------------------------------------------------------------ installer zip
    $instName = "Orbit-Agent-Installer-$ver.zip"
    $inst = Join-Path $instDir $instName
    if ($InstallerZip) {
        Step "3. Check the installer zip $InstallerZip"
        Copy-Item -LiteralPath $InstallerZip -Destination $inst
    } else {
        Step '3. Build the installer zip'
        $agentVer = ([IO.File]::ReadAllText((Join-Path $AgentDir 'VERSION'))).Trim()
        if ($agentVer -ne $ver) { throw "The update package is $ver but agent\VERSION is ${agentVer}: build both from the same version (or give -InstallerZip)." }
        $zipArgs = @{ OutDir = $instDir; AgentDir = $AgentDir; Force = $true; RequirePsk = (-not $AllowNoPsk); AllowNoTray = $AllowNoTray }
        if ($ZabbixPskPath) { $zipArgs.ZabbixPskPath = $ZabbixPskPath }
        & (Join-Path $PSScriptRoot 'New-OrbitInstallerZip.ps1') @zipArgs
        if (-not (Test-Path -LiteralPath $inst)) { throw "New-OrbitInstallerZip.ps1 did not make $instName" }
    }
    Test-InstallerFile $inst $ver @($signerId, $repoId)

    # ------------------------------------------------------------ release.json + release.sig
    Step '4. Sign release.json'
    $manifestBytes = [IO.File]::ReadAllBytes((Join-Path $upd 'manifest.json'))
    $doc = [ordered]@{
        format     = 1
        kind       = 'release'
        product    = 'orbit-agent'
        version    = $ver
        created_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
        created_by = $CreatedBy
        notes      = $Notes
        key_id     = $signerId
        update     = [ordered]@{ manifest_sha256 = (Get-OrbitSha256Hex $manifestBytes) }
        installer  = [ordered]@{ filename = $instName; size = [long](Get-Item -LiteralPath $inst).Length; sha256 = (Get-FileSha256 $inst) }
    }
    $meshAgent = Get-MeshAgentEntry $inst
    if ($meshAgent) { $doc.installer.meshagent = $meshAgent }   # T7: "Repair remote control" sends PCs just this program
    $relBytes = $Utf8.GetBytes((ConvertTo-Json -InputObject $doc -Depth 4))
    $relSig = New-OrbitSignatureJson -Rsa $rsa -Data $relBytes
    if (-not (Test-OrbitSignatureJson -Data $relBytes -SigJson $relSig -PublicKeyJson $signerPub)) { throw 'release.sig check failed' }
    [IO.File]::WriteAllBytes((Join-Path $stage 'release.json'), $relBytes)
    Write-OrbitNoBom -Path (Join-Path $stage 'release.sig') -Text $relSig

    # ------------------------------------------------------------ the bundle
    Step "5. Write Orbit-Release-$ver.zip"
    # The bundle carries the Zabbix key: <OutDir> is created locked, or locked when others can open it (security review C1).
    $locked = New-OrbitPrivateFolder -Path $OutDir -AllowSid (Get-OrbitHostAccountSids -VmRoot $VmRoot) -Recurse
    if ($locked.Fixed) { Write-Host "   $($locked.Message)" -ForegroundColor Yellow }
    $tmpZip = "$final.tmp"
    if (Test-Path -LiteralPath $tmpZip) { [IO.File]::Delete($tmpZip) }
    $fs = [IO.File]::Open($tmpZip, 'CreateNew', 'ReadWrite', 'None')
    try {
        $zip = New-Object IO.Compression.ZipArchive -ArgumentList $fs, ([IO.Compression.ZipArchiveMode]::Create), $false
        try {
            Add-ZipFile $zip 'release.json' (Join-Path $stage 'release.json')
            Add-ZipFile $zip 'release.sig' (Join-Path $stage 'release.sig')
            foreach ($n in 'manifest.json', 'manifest.sig', "orbit-agent-$ver.zip") { Add-ZipFile $zip "update/$n" (Join-Path $upd $n) }
            Add-ZipFile $zip "installer/$instName" $inst
        } finally { $zip.Dispose() }
    } finally { $fs.Dispose() }
    Test-Bundle $tmpZip $ver $signerPub
    Move-Item -LiteralPath $tmpZip -Destination $final -Force
    $size = (Get-Item -LiteralPath $final).Length
    Write-Host ("Built {0} ({1:N1} MB, SHA-256 {2})" -f $final, ($size / 1MB), (Get-FileSha256 $final)) -ForegroundColor Green
    Write-Host "   Agent $ver, signed with key $signerId; installer SHA-256 $($doc.installer.sha256)"
    Write-Host 'Next: dashboard -> Admin -> Agent updates -> Releases -> Upload release. It holds the Zabbix key: keep it on this PC only.'
    Write-Output $final
} finally {
    $rsa.Dispose()
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}
