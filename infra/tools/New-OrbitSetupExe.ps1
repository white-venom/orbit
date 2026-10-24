#Requires -Version 5.1
<#
.SYNOPSIS
    Builds Orbit Setup.exe and the Orbit tray app (Orbit.exe) with the C# compiler that ships with Windows
    (operator, no admin, nothing to install).

.DESCRIPTION
    Sources: agent\setup\ (see agent\setup\README.md). Compiler: %WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe
    (.NET Framework 4.x, C# 5). The programs run on Windows 10/11 and Server 2016+ with nothing extra.

      1. Draws the Orbit icons (agent\setup\build\IconMaker.cs).
      2. Compiles Orbit-Setup.exe (winexe, requireAdministrator manifest, the Orbit root CA built in as a
         resource) and Orbit.exe (the tray app, asInvoker). Version = agent\VERSION.
      3. Copies Orbit-Setup.exe to <OutDir>\Orbit-Setup-<version>.exe and <OutDir>\Orbit-Setup.exe
         (default OutDir: your Downloads folder).
      4. Copies Orbit.exe and Orbit-Setup.exe to agent\installer\bin\tray\, which New-OrbitInstallerZip.ps1 packs:
         Install-Orbit.ps1 installs them to C:\Program Files\Orbit\tray\ (the tray's "Change details..." runs
         Orbit-Setup.exe /details). Build this BEFORE New-OrbitInstallerZip.ps1.

    The EXEs hold no secrets: the root CA certificate is public, and so are the update public keys built into
    Orbit-Setup.exe (agent\installer\update-pubkey.txt, plus agent\installer\update-pubkey.previous.txt during a key
    rotation). Setup installs only an installer zip whose signed release (release.json + release.sig from
    New-OrbitRelease.ps1, uploaded in Admin -> Agent updates -> Releases) verifies with one of them. The Zabbix key and
    the MeshCentral agent come from the Orbit server (installer zip) at install time, after a valid install code. The
    EXEs are not code-signed (no certificate): a web download shows "Windows protected your PC" once (More info -> Run
    anyway). Rebuild when the Orbit root CA changes (a new VM): Setup refuses a server whose certificate is not from
    it. Rebuild after a signing key rotation, too.

    -Upload copies Orbit-Setup-<version>.exe into the Orbit VM (/opt/orbit/agent-installer/) over SSH, like
    New-OrbitInstallerZip.ps1 -Upload, and checks its SHA-256. The backend serves the newest one at
    https://orbit:8443/api/setup/Orbit-Setup.exe (the /get page). Only the newest 3 (-Keep) stay there.

.PARAMETER OutDir
    Where Orbit-Setup-<version>.exe and Orbit-Setup.exe go. Default: your Downloads folder.
.PARAMETER RootCaPath
    The Orbit root CA to build in. Default: agent\installer\bin\orbit-root-ca.crt (copied from the VM, see
    docs\setup\05-first-test-pcs.md).
.PARAMETER UpdateKeyPath
    The update public key file(s) Setup trusts for signed releases (update-pubkey.txt format; several: an array or
    separated by ;). Default: agent\installer\update-pubkey.txt, and agent\installer\update-pubkey.previous.txt when
    it exists.
.PARAMETER NoPackageCopy
    Don't copy the EXEs into agent\installer\bin\tray\ (the build test uses this).
.PARAMETER Upload
    Also copy Orbit-Setup.exe into the Orbit VM (see above).
.PARAMETER UploadOnly
    Upload this existing Orbit-Setup-<version>.exe without building (no rebuild: two builds of the same code
    differ byte for byte, so this keeps the Orbit server's copy identical to the one on the public Vercel page).
    The file name must be Orbit-Setup-<version>.exe and match the program's own file version.
.PARAMETER PublicAddress
    The office's public address for PCs on other networks (docs/setup/outside-networks.md): an IP or a name,
    optionally with :8443. Setup tries it last, after 192.168.5.67 and 192.168.72.67, so office PCs never use it.
    Default: the first line of agent\installer\orbit-public-address.txt (the installer zip carries the same file).
    'none' builds a Setup for the office networks only.

.EXAMPLE
    .\infra\tools\New-OrbitSetupExe.ps1
.EXAMPLE
    .\infra\tools\New-OrbitSetupExe.ps1 -Upload
    (build, then offer it on https://orbit:8443/get; then New-OrbitInstallerZip.ps1 -Force -Upload for the tray)
.EXAMPLE
    .\infra\tools\New-OrbitSetupExe.ps1 -UploadOnly $HOME\Downloads\Orbit-Setup-0.2.5.exe
    (offer the exact file that Publish-OrbitSetupSite.ps1 put on the public page)
#>
[CmdletBinding()]
param(
    [string]$OutDir,
    [string]$RootCaPath,
    [string[]]$UpdateKeyPath,
    [string]$Version,
    [switch]$NoPackageCopy,
    [switch]$Upload,
    [string]$UploadOnly,
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [string]$VmRoot = 'E:\Orbit-VM',
    [int]$SshPort = 0,
    [string]$SshKey,
    [ValidateRange(1, 10)][int]$Keep = 3,
    [string]$PublicAddress,
    [switch]$NoPublicPage
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. (Join-Path $PSScriptRoot 'OrbitSigning.Common.ps1')
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Agent = Join-Path $Repo 'agent'
$Src = Join-Path $Agent 'setup'
# Builds go to Downloads\ORBIT_MAIN\builds when that folder exists (request 165: one folder for all Orbit files).
if (-not $OutDir) {
    $OutDir = Join-Path $env:USERPROFILE 'Downloads\ORBIT_MAIN\builds'
    if (-not (Test-Path -LiteralPath $OutDir)) { $OutDir = Join-Path $env:USERPROFILE 'Downloads' }
}
if (-not $RootCaPath) { $RootCaPath = Join-Path $Agent 'installer\bin\orbit-root-ca.crt' }
if (-not $UpdateKeyPath) {
    $UpdateKeyPath = @(Join-Path $Agent 'installer\update-pubkey.txt')
    $prevKey = Join-Path $Agent 'installer\update-pubkey.previous.txt'
    if (Test-Path -LiteralPath $prevKey) { $UpdateKeyPath += $prevKey }
}
# 'powershell.exe -File' passes "a;b" as one string: several files may also be given separated by ';'.
$UpdateKeyPath = @($UpdateKeyPath | ForEach-Object { $_ -split ';' } | Where-Object { $_ })
if (-not $SshKey) { $SshKey = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519' }
if ($SshPort -eq 0) { $SshPort = 2222 }   # 2223 for the test VM on the Alt port set
if (-not $Version) { $Version = ([IO.File]::ReadAllText((Join-Path $Agent 'VERSION'))).Trim() }
if ($Version -notmatch '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { throw "Version must look like 1.2.3, not '$Version'" }
# The public address for PCs on other networks: -PublicAddress, else the repo file (first line that isn't a comment).
if (-not $PublicAddress) {
    $paFile = Join-Path $Agent 'installer\orbit-public-address.txt'
    if (Test-Path -LiteralPath $paFile) {
        $PublicAddress = @([IO.File]::ReadAllLines($paFile) | ForEach-Object { $_.Trim().TrimStart([char]0xFEFF) } |
            Where-Object { $_ -and -not $_.StartsWith('#') -and -not $_.StartsWith(';') }) | Select-Object -First 1
    }
}
if ($PublicAddress -eq 'none') { $PublicAddress = $null }
if ($PublicAddress) {
    # The same rules as Setup's address box (ServerAddress.TryParse): a host, optionally :8443 (or :9443 for the test VM).
    $paHost = ($PublicAddress.Trim() -replace '^https?://', '' -split '/')[0]
    $paPort = 8443
    if ($paHost -match '^(.+):(\d+)$') { $paHost = $Matches[1]; $paPort = [int]$Matches[2] }
    if ($paHost -notmatch '^[A-Za-z0-9.-]{1,253}$') { throw "PublicAddress '$PublicAddress' is not an address (an IP or a name, optionally with :8443)." }
    if (@(8443, 9443) -notcontains $paPort) { throw "PublicAddress '$PublicAddress': Orbit Setup only connects on port 8443 (or 9443 for the test VM)." }
    $paIp = $null
    if ([Net.IPAddress]::TryParse($paHost, [ref]$paIp)) {
        $b = $paIp.GetAddressBytes()
        if ($b[0] -eq 10 -or ($b[0] -eq 172 -and $b[1] -ge 16 -and $b[1] -le 31) -or ($b[0] -eq 192 -and $b[1] -eq 168)) {
            Write-Warning "PublicAddress $paHost is a private address: PCs on other networks can only use it over a VPN."
        }
    }
}

function Invoke-Native([string]$exe, [string[]]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "$exe exited with $LASTEXITCODE" }
}

function Get-Csc {
    foreach ($fw in 'Framework64', 'Framework') {
        $p = Join-Path $env:WINDIR "Microsoft.NET\$fw\v4.0.30319\csc.exe"
        if (Test-Path -LiteralPath $p) { return $p }
    }
    throw 'The .NET Framework 4 C# compiler (csc.exe) was not found under %WINDIR%\Microsoft.NET.'
}

function Invoke-Csc([string]$Csc, [string[]]$CscArgs, [string]$What) {
    # csc prints warnings and errors on stdout; show them only when the build fails (or warnings exist).
    $out = @(& $Csc @CscArgs)
    $code = $LASTEXITCODE
    $msgs = @($out | Where-Object { $_ -match ': (error|warning) ' })
    if ($code -ne 0) {
        $out | ForEach-Object { Write-Host $_ }
        throw "Compiling $What failed (csc exit $code)."
    }
    $msgs | ForEach-Object { Write-Warning $_ }
}

# ---------------------------------------------------------------- upload to the VM
function Read-GuestPassword {
    $f = Join-Path $VmRoot "secrets\$Name-guest-password.dpapi"
    if (-not (Test-Path -LiteralPath $f)) { throw "Guest password file not found: $f" }
    $sec = ConvertTo-SecureString -String (Get-Content -LiteralPath $f -Raw).Trim()
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Send-SetupToVm([string]$Path) {
    $file = Split-Path -Leaf $Path
    $sshArgs = @('-o', 'BatchMode=yes', '-p', "$SshPort", '-i', $SshKey)
    $scpArgs = @('-o', 'BatchMode=yes', '-P', "$SshPort", '-i', $SshKey)
    Invoke-Native 'ssh' ($sshArgs + @('orbit@127.0.0.1', 'rm -rf ~/orbit-setup-upload && mkdir -p ~/orbit-setup-upload'))
    Invoke-Native 'scp' ($scpArgs + @('-p', $Path, "orbit@127.0.0.1:~/orbit-setup-upload/$file"))
    $remote = @(
        '#!/bin/bash',
        'set -euo pipefail',
        'IFS= read -r LINE',
        'PW="$(printf %s "$LINE" | tr -cd ''A-Za-z0-9+/='' | base64 -d)"',
        'unset LINE',
        "F='$file'",
        "KEEP=$Keep",
        'SRC="$HOME/orbit-setup-upload/$F"',
        'DST=/opt/orbit/agent-installer',
        'S() { printf "%s\n" "$PW" | sudo -S -p "" "$@"; }',
        'S install -d -m 0755 "$DST"',
        # Copy under a name the backend ignores, then rename: nobody downloads a half-written file.
        'S install -p -m 0644 "$SRC" "$DST/$F.part"',
        'S mv -f "$DST/$F.part" "$DST/$F"',
        # Keep only the newest $KEEP Setup programs (by version).
        'ls -1 "$DST" | sed -nE ''s/^Orbit-Setup-([0-9]+\.[0-9]+\.[0-9]+)\.exe$/\1/p'' | sort -rV | tail -n +$((KEEP + 1)) |',
        '  while read -r v; do S rm -f "$DST/Orbit-Setup-$v.exe"; echo "removed old Orbit Setup $v"; done',
        'unset PW',
        'rm -rf "$HOME/orbit-setup-upload" "$HOME/orbit-setup-upload.sh"',
        'echo "SHA256 $(sha256sum "$DST/$F" | cut -d" " -f1)"'
    ) -join "`n"
    $tmp = Join-Path $env:TEMP 'orbit-setup-upload'
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    $remoteFile = Join-Path $tmp 'orbit-setup-upload.sh'
    [IO.File]::WriteAllText($remoteFile, $remote + "`n", (New-Object Text.UTF8Encoding $false))
    Invoke-Native 'scp' ($scpArgs + @($remoteFile, 'orbit@127.0.0.1:~/orbit-setup-upload.sh'))
    $pw = Read-GuestPassword
    try {
        $out = @([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh @sshArgs orbit@127.0.0.1 'bash ~/orbit-setup-upload.sh')
        if ($LASTEXITCODE -ne 0) { throw "Uploading in the VM failed (exit $LASTEXITCODE)." }
    } finally { $pw = $null; [GC]::Collect() }
    $out | Where-Object { $_ -notmatch '^SHA256 ' } | ForEach-Object { Write-Host "   $_" }
    $remoteHash = (@($out | Where-Object { $_ -match '^SHA256 ' }) | Select-Object -Last 1) -replace '^SHA256 ', ''
    $localHash = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($remoteHash -ne $localHash) { throw "The copy in the VM does not match (SHA-256 $remoteHash, local $localHash)." }
    Write-Host "Uploaded $file to $Name (SHA-256 $localHash). PCs download it from https://orbit:8443/get" -ForegroundColor Green
}

# After a successful upload to the Orbit server, put the same Setup on the public page too. A failure here only warns:
# the release itself is done. -NoPublicPage turns it off.
function Publish-PublicPageAfterUpload([string]$ExePath) {
    if ($NoPublicPage) { Write-Host 'Public setup page: not updated (-NoPublicPage).'; return }
    try {
        $tool = Join-Path $PSScriptRoot 'Publish-OrbitSetupSite.ps1'
        & $tool -SetupExe $ExePath
    } catch {
        Write-Warning ("the public setup page was not updated: " + $_.Exception.Message + "; run infra\tools\Publish-OrbitSetupSite.ps1 by hand")
    }
}
# -UploadOnly: send an existing build as it is, nothing is compiled.
if ($UploadOnly) {
    if (-not (Test-Path -LiteralPath $UploadOnly -PathType Leaf)) { throw "File not found: $UploadOnly" }
    $leaf = Split-Path -Leaf $UploadOnly
    $m = [regex]::Match($leaf, '^Orbit-Setup-(\d{1,4}\.\d{1,4}\.\d{1,6})\.exe$')
    if (-not $m.Success) {
        throw "$leaf`: give the versioned file Orbit-Setup-<version>.exe (the Orbit server picks the newest by its name)."
    }
    $named = $m.Groups[1].Value
    $fv = (Get-Item -LiteralPath $UploadOnly).VersionInfo
    if ($fv.ProductName -ne 'Orbit' -or $fv.FileVersion -ne "$named.0") {
        throw "$leaf is not Orbit Setup $named (product '$($fv.ProductName)', file version $($fv.FileVersion))."
    }
    $exePath = (Resolve-Path -LiteralPath $UploadOnly).Path
    # The file still matches its build record and has this repo's root CA and update keys (security review B11).
    $null = Assert-OrbitSetupExe $exePath $Agent
    Send-SetupToVm $exePath
    Publish-PublicPageAfterUpload $exePath
    return
}

# ---------------------------------------------------------------- checks
if (-not (Test-Path -LiteralPath $RootCaPath)) {
    throw "Orbit root CA not found: $RootCaPath. Copy it from the VM first (docs\setup\05-first-test-pcs.md, 'Have this ready first')."
}
$ca = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $RootCaPath
if ($ca.Subject -ne $ca.Issuer) { throw "$RootCaPath is not a root CA ($($ca.Subject))." }
if ($ca.HasPrivateKey) { throw "$RootCaPath carries a private key; only the public certificate may be built in." }
if ($ca.NotAfter -lt (Get-Date).AddDays(30)) { Write-Warning "The Orbit root CA expires on $($ca.NotAfter.ToString('yyyy-MM-dd'))." }
# The update public keys Setup checks release.sig with: each one parsed and its key_id checked here, one line each.
$keyLines = New-Object System.Collections.Generic.List[string]
$keyIds = New-Object System.Collections.Generic.List[string]
foreach ($kp in $UpdateKeyPath) {
    if (-not (Test-Path -LiteralPath $kp)) { throw "Update public key not found: $kp. Create the signing key first (New-OrbitAgentSigningKey.ps1)." }
    $k = ([IO.File]::ReadAllText($kp)).Trim().TrimStart([char]0xFEFF) | ConvertFrom-Json
    if ($k.alg -ne 'RSA-PKCS1-SHA256') { throw "$kp is not an Orbit update key (RSA-PKCS1-SHA256)." }
    $n = [Convert]::FromBase64String($k.n)
    $id = Get-OrbitKeyId $n
    if ($k.key_id -and $k.key_id -ne $id) { throw "$kp`: key_id $($k.key_id) does not match the key ($id)." }
    $lead = 0; while ($lead -lt $n.Length - 1 -and $n[$lead] -eq 0) { $lead++ }
    if (($n.Length - $lead) * 8 -lt 3072) { throw "$kp is shorter than 3072 bits." }
    if ($keyIds -notcontains $id) {
        $keyIds.Add($id)
        $keyLines.Add((ConvertTo-Json -InputObject ([ordered]@{ alg = 'RSA-PKCS1-SHA256'; key_id = $id; n = $k.n; e = $k.e }) -Compress))
    }
}
$csc = Get-Csc

$work = Join-Path $env:TEMP "orbit-setup-build-$PID"
if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
New-Item -ItemType Directory -Path $work -Force | Out-Null
try {
    # Sources are ASCII (non-ASCII text is written as \uXXXX escapes); /codepage keeps UTF-8 safe anyway.
    $common = @('/nologo', '/noconfig', '/codepage:65001', '/utf8output', '/optimize+', '/warn:4', '/platform:anycpu', '/debug-')
    $refs = @('/r:System.dll', '/r:System.Core.dll', '/r:System.Drawing.dll', '/r:System.Windows.Forms.dll')

    # ---- 1. icons
    $iconMaker = Join-Path $work 'IconMaker.exe'
    Invoke-Csc $csc ($common + $refs + @('/target:exe', "/out:$iconMaker", (Join-Path $Src 'build\IconMaker.cs'))) 'the icon maker'
    Invoke-Native $iconMaker @($work)
    $ico = Join-Path $work 'orbit.ico'
    $icoOff = Join-Path $work 'orbit-off.ico'

    # ---- 2. version info
    $info = @"
using System.Reflection;
[assembly: AssemblyCompany("Orbit")]
[assembly: AssemblyProduct("Orbit")]
[assembly: AssemblyCopyright("Orbit office IT tool")]
[assembly: AssemblyVersion("$Version.0")]
[assembly: AssemblyFileVersion("$Version.0")]
[assembly: AssemblyInformationalVersion("$Version")]
"@
    $setupInfo = Join-Path $work 'SetupInfo.cs'
    $trayInfo = Join-Path $work 'TrayInfo.cs'
    [IO.File]::WriteAllText($setupInfo, ($info + "`n[assembly: AssemblyTitle(""Orbit Setup"")]`n[assembly: AssemblyDescription(""Installs Orbit, the office IT tool"")]`n"), (New-Object Text.UTF8Encoding($false)))
    # T12: Task Manager shows the tray app by its file description ("Orbit PC Helper"), so people recognise it.
    [IO.File]::WriteAllText($trayInfo, ($info + "`n[assembly: AssemblyTitle(""Orbit PC Helper"")]`n[assembly: AssemblyDescription(""Orbit PC Helper: this PC's details for the office IT team. Please don't end it."")]`n"), (New-Object Text.UTF8Encoding($false)))

    $shared = @(Get-ChildItem -LiteralPath (Join-Path $Src 'src\Shared') -Filter '*.cs' -File | ForEach-Object { $_.FullName })
    $setupSrc = @(Get-ChildItem -LiteralPath (Join-Path $Src 'src\Setup') -Filter '*.cs' -File | ForEach-Object { $_.FullName })
    $traySrc = @(Get-ChildItem -LiteralPath (Join-Path $Src 'src\Tray') -Filter '*.cs' -File | ForEach-Object { $_.FullName })
    # The tray's "Ask IT for USB access" uses Setup's pinned HTTPS client (one copy of the TLS pinning code). OrbitHttp.cs
    # must keep needing nothing but src\Shared.
    $traySrc += (Join-Path $Src 'src\Setup\OrbitHttp.cs')

    # ---- 3. Orbit-Setup.exe
    $keysFile = Join-Path $work 'update-keys.txt'
    [IO.File]::WriteAllText($keysFile, (($keyLines -join "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
    $setupExe = Join-Path $work 'Orbit-Setup.exe'
    $publicRes = @()
    if ($PublicAddress) {
        $paFileWork = Join-Path $work 'public-address.txt'
        [IO.File]::WriteAllText($paFileWork, ($PublicAddress.Trim() + "`n"), (New-Object Text.UTF8Encoding($false)))
        $publicRes = @("/resource:$paFileWork,Orbit.PublicAddress.txt")
    }
    # T11: the pictures of "Allow PC Helper in your antivirus" (agent\setup\resources\antivirus\<id>.png, see its README).
    $avRes = @(Get-ChildItem -LiteralPath (Join-Path $Src 'resources\antivirus') -Filter '*.png' -File -ErrorAction SilentlyContinue |
        Sort-Object Name | ForEach-Object { "/resource:$($_.FullName),Orbit.Antivirus.$($_.Name)" })
    $setupArgs = $common + $refs + @('/r:System.IO.Compression.dll', '/r:System.Management.dll', '/target:winexe', "/out:$setupExe",
        "/win32manifest:$(Join-Path $Src 'Setup.manifest')", "/win32icon:$ico",
        "/resource:$RootCaPath,Orbit.RootCa.crt", "/resource:$keysFile,Orbit.UpdateKeys.txt", "/resource:$ico,Orbit.Icon.ico") +
        $publicRes + $avRes + @('/main:Orbit.Setup.Program') + $shared + $setupSrc + @($setupInfo)
    Invoke-Csc $csc $setupArgs 'Orbit-Setup.exe'

    # ---- 4. Orbit.exe (tray)
    $trayExe = Join-Path $work 'Orbit.exe'
    $trayArgs = $common + $refs + @('/r:System.ServiceProcess.dll', '/target:winexe', "/out:$trayExe",
        "/win32manifest:$(Join-Path $Src 'Tray.manifest')", "/win32icon:$ico",
        "/resource:$ico,Orbit.Icon.ico", "/resource:$icoOff,Orbit.IconOff.ico", '/main:Orbit.Tray.Program') + $shared + $traySrc + @($trayInfo)
    Invoke-Csc $csc $trayArgs 'Orbit.exe'

    foreach ($exe in $setupExe, $trayExe) {
        $fv = (Get-Item -LiteralPath $exe).VersionInfo.FileVersion
        if ($fv -ne "$Version.0") { throw "$exe has file version $fv, expected $Version.0" }
    }

    # ---- 5. outputs
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
    $named = Join-Path $OutDir "Orbit-Setup-$Version.exe"
    Copy-Item -LiteralPath $setupExe -Destination $named -Force
    Copy-Item -LiteralPath $setupExe -Destination (Join-Path $OutDir 'Orbit-Setup.exe') -Force
    # The build record (<exe>.build.json): -UploadOnly and Publish-OrbitSetupSite.ps1 accept only this exact file.
    Write-OrbitSetupRecord $named $Version
    if (-not $NoPackageCopy) {
        $trayDir = Join-Path $Agent 'installer\bin\tray'
        New-Item -ItemType Directory -Path $trayDir -Force | Out-Null
        Copy-Item -LiteralPath $trayExe -Destination (Join-Path $trayDir 'Orbit.exe') -Force
        Copy-Item -LiteralPath $setupExe -Destination (Join-Path $trayDir 'Orbit-Setup.exe') -Force
        Write-Host "Tray app for the installer zip: $trayDir (Orbit.exe, Orbit-Setup.exe)"
    } else {
        Copy-Item -LiteralPath $trayExe -Destination (Join-Path $OutDir 'Orbit.exe') -Force
    }
    foreach ($f in @($named) + @($(if ($NoPackageCopy) { Join-Path $OutDir 'Orbit.exe' } else { Join-Path $Agent 'installer\bin\tray\Orbit.exe' }))) {
        $h = (Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash.ToLowerInvariant()
        Write-Host ("Built {0} ({1:N0} bytes, SHA-256 {2})" -f $f, (Get-Item -LiteralPath $f).Length, $h) -ForegroundColor Green
    }
    Write-Host "Orbit root CA inside: $($ca.Subject) ($($ca.Thumbprint)), valid until $($ca.NotAfter.ToString('yyyy-MM-dd'))"
    Write-Host "Update keys inside (signed releases only): $($keyIds -join ', ')"
    Write-Host ("Public address for PCs on other networks: " + $(if ($PublicAddress) { "$PublicAddress (tried last)" } else { 'none (office networks only)' }))
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}

if ($Upload) {
    $upExe = Join-Path $OutDir "Orbit-Setup-$Version.exe"
    Send-SetupToVm $upExe
    Publish-PublicPageAfterUpload $upExe
}
