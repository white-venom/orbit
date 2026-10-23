#Requires -Version 5.1
<#
.SYNOPSIS
    Builds an Orbit agent update package: <OutDir>\<version>\orbit-agent-<version>.zip + manifest.json.

.DESCRIPTION
    The package holds what a PC needs for Install-Orbit.ps1 -Upgrade:
        VERSION (written from -Version), collectors\*.ps1, helper\*.ps1, updater\*.ps1, policy\*.ps1 (agent 0.3.0),
        doctor\*.ps1 (Orbit Doctor, agent 0.7.3),
        zabbix\zabbix_agent2.conf.template, zabbix\zabbix_agent2.d\*.conf,
        installer\Install-Orbit.ps1, installer\Install-Orbit.cmd, installer\OrbitArp.ps1, installer\Uninstall-Orbit.ps1,
    installer\update-pubkey.txt,
        installer\orbit-public-address.txt (when present: PCs on other networks),
        installer\bin\orbit-root-ca.crt (when present), installer\bin\tray\Orbit.exe + Orbit-Setup.exe (when built)
    Optional, large: -IncludeZabbixMsi (newest bin\zabbix_agent2-*.msi, signer must be Zabbix SIA) and
    -IncludeMeshAgent (bin\meshagent*.exe). MeshCentral normally updates its own agent, so leave it out; it is refused
    while a public address is set (packages can be downloaded through the outside entrance).
    Not included: tests, READMEs, Push-OrbitInstall.ps1, the local settings file.

    manifest.json lists every file with its SHA-256 plus the package SHA-256. It is NOT signed here:
    Publish-OrbitAgentUpdate.ps1 signs it (manifest.sig) and uploads it. Versions are immutable: a folder that
    already has a manifest.sig is never rebuilt.

    By default the agent folder must have no uncommitted changes (git), so every package matches a commit.

.EXAMPLE
    .\infra\tools\New-OrbitAgentPackage.ps1 -OutDir $env:TEMP\orbit-packages -Notes 'Fixes the idle helper'
#>
[CmdletBinding()]
param(
    [string]$Version,
    [string]$AgentDir,
    [string]$OutDir = 'E:\Orbit-VM\agent-packages',
    [string]$Notes = '',
    [string]$MinInstallerVersion = '0.2.0',
    [switch]$IncludeZabbixMsi,
    [switch]$IncludeMeshAgent,
    [switch]$SkipGitCheck,
    [switch]$AllowDirty
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $AgentDir) { $AgentDir = Join-Path $Repo 'agent' }
$AgentDir = (Resolve-Path -LiteralPath $AgentDir).Path
$VersionRe = '^\d{1,4}\.\d{1,4}\.\d{1,6}$'

if (-not $Version) { $Version = ([IO.File]::ReadAllText((Join-Path $AgentDir 'VERSION'))).Trim() }
if ($Version -notmatch $VersionRe) { throw "Version must look like 1.2.3 (got '$Version')" }
if ($MinInstallerVersion -notmatch $VersionRe) { throw "MinInstallerVersion must look like 1.2.3" }
if ($Notes.Length -gt 2000) { throw 'Notes: at most 2000 characters' }

# ---------------------------------------------------------------- git
$commit = $null
if (-not $SkipGitCheck) {
    $git = 'C:\Users\SUJEET\tools\git\cmd\git.exe'
    if (-not (Test-Path -LiteralPath $git)) { $git = 'git' }
    $dirty = & $git -C $Repo status --porcelain -- agent
    if ($LASTEXITCODE -ne 0) { throw 'git status failed (use -SkipGitCheck when the folder is not a git checkout)' }
    if ($dirty -and -not $AllowDirty) { throw "agent\ has uncommitted changes; commit first (or -AllowDirty for a test build):`n$($dirty -join "`n")" }
    $commit = (& $git -C $Repo rev-parse HEAD).Trim()
}

function Get-PkgSha256 {
    param([byte[]]$Bytes)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return (-join ($sha.ComputeHash($Bytes) | ForEach-Object { $_.ToString('x2') })) } finally { $sha.Dispose() }
}

# ---------------------------------------------------------------- file list
$files = New-Object System.Collections.Generic.List[object]   # {Rel, Full}
function Add-PkgFile {
    param([string]$Rel, [string]$Full)
    if (-not (Test-Path -LiteralPath $Full -PathType Leaf)) { throw "Missing package file: $Full" }
    if ($Rel -notmatch '^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$') { throw "File name not allowed in a package: $Rel" }
    $files.Add([pscustomobject]@{ Rel = $Rel; Full = $Full })
}
function Add-PkgFolder {
    param([string]$Sub, [string[]]$Patterns)
    $dir = Join-Path $AgentDir $Sub
    foreach ($pat in $Patterns) {
        foreach ($f in @(Get-ChildItem -LiteralPath $dir -Filter $pat -File | Sort-Object Name)) {
            Add-PkgFile -Rel (($Sub -replace '\\', '/') + '/' + $f.Name) -Full $f.FullName
        }
    }
}
Add-PkgFolder 'collectors' @('*.ps1')
Add-PkgFolder 'helper' @('*.ps1')   # no .vbs since T11: the tray app (Orbit.exe /start-helper) starts the helper
Add-PkgFolder 'updater' @('*.ps1')
if (Test-Path -LiteralPath (Join-Path $AgentDir 'policy')) { Add-PkgFolder 'policy' @('*.ps1') }   # restrictions engine (agent 0.3.0)
if (Test-Path -LiteralPath (Join-Path $AgentDir 'doctor')) { Add-PkgFolder 'doctor' @('*.ps1') }   # Orbit Doctor (agent 0.7.3)
Add-PkgFile 'zabbix/zabbix_agent2.conf.template' (Join-Path $AgentDir 'zabbix\zabbix_agent2.conf.template')
Add-PkgFolder 'zabbix\zabbix_agent2.d' @('*.conf')
Add-PkgFile 'installer/Install-Orbit.ps1' (Join-Path $AgentDir 'installer\Install-Orbit.ps1')
Add-PkgFile 'installer/Install-Orbit.cmd' (Join-Path $AgentDir 'installer\Install-Orbit.cmd')
# Request 147 (PC Helper 0.7.4): the single "Orbit PC Helper" entry in Programs and Features and Orbit's uninstaller.
Add-PkgFile 'installer/OrbitArp.ps1' (Join-Path $AgentDir 'installer\OrbitArp.ps1')
Add-PkgFile 'installer/Uninstall-Orbit.ps1' (Join-Path $AgentDir 'installer\Uninstall-Orbit.ps1')
$pubkey = Join-Path $AgentDir 'installer\update-pubkey.txt'
if (-not (Test-Path -LiteralPath $pubkey)) { throw "No installer\update-pubkey.txt. Create the signing key first (New-OrbitAgentSigningKey.ps1)." }
Add-PkgFile 'installer/update-pubkey.txt' $pubkey
# The office's public address for PCs on other networks (docs/setup/outside-networks.md): an upgrade on a PC that
# can't reach the office addresses switches to it (Install-Orbit.ps1 -Upgrade tries it last).
$publicFile = Join-Path $AgentDir 'installer\orbit-public-address.txt'
$hasPublic = $false
if (Test-Path -LiteralPath $publicFile) {
    Add-PkgFile 'installer/orbit-public-address.txt' $publicFile
    $hasPublic = @([IO.File]::ReadAllLines($publicFile) | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') -and -not $_.StartsWith(';') }).Count -gt 0
}
$bin = Join-Path $AgentDir 'installer\bin'
$ca = Join-Path $bin 'orbit-root-ca.crt'
if (Test-Path -LiteralPath $ca) { Add-PkgFile 'installer/bin/orbit-root-ca.crt' $ca }
else { Write-Warning 'installer\bin\orbit-root-ca.crt not found: PCs keep the root CA they have.' }
# The tray icon and Orbit Setup (for its "Change details…"), built by New-OrbitSetupExe.ps1 (Phase 2b). Without them a
# PC that updates keeps the tray it has (or gets none).
foreach ($exe in @('Orbit.exe', 'Orbit-Setup.exe')) {
    $p = Join-Path $bin "tray\$exe"
    if (Test-Path -LiteralPath $p) { Add-PkgFile "installer/bin/tray/$exe" $p }
    else { Write-Warning "installer\bin\tray\$exe not found (run infra\tools\New-OrbitSetupExe.ps1 first): the package has no tray app." }
}
if ($IncludeZabbixMsi) {
    $msi = @(Get-ChildItem -LiteralPath $bin -Filter 'zabbix_agent2-*-windows-amd64-openssl.msi' -File | Sort-Object Name) | Select-Object -Last 1
    if (-not $msi) { throw 'No bin\zabbix_agent2-*-windows-amd64-openssl.msi to include' }
    $sig = Get-AuthenticodeSignature -LiteralPath $msi.FullName
    if (-not $sig.SignerCertificate -or $sig.SignerCertificate.Subject -notmatch '(^|,\s*)CN=Zabbix SIA(,|$)') { throw "The Zabbix MSI is not signed by Zabbix SIA: $($msi.Name)" }
    Add-PkgFile ('installer/bin/' + $msi.Name) $msi.FullName
}
if ($IncludeMeshAgent) {
    # Update packages are served at /api/agent/files, which the outside entrance passes. The MeshCentral agent carries
    # the group id (the reason the entrance keeps /meshagents closed), so it never goes into a package once outside
    # PCs exist.
    if ($hasPublic) { throw '-IncludeMeshAgent: refused while installer\orbit-public-address.txt is set (update packages can be downloaded from outside, and the MeshCentral agent carries the group id). MeshCentral updates its own agent.' }
    $mesh = @(Get-ChildItem -LiteralPath $bin -Filter 'meshagent*.exe' -File)
    if ($mesh.Count -ne 1) { throw "Exactly one bin\meshagent*.exe is needed for -IncludeMeshAgent (found $($mesh.Count))" }
    Add-PkgFile ('installer/bin/' + $mesh[0].Name) $mesh[0].FullName
}

# ---------------------------------------------------------------- output folder
$dest = Join-Path $OutDir $Version
if (Test-Path -LiteralPath (Join-Path $dest 'manifest.sig')) {
    throw "Version $Version is already built and signed in $dest. Versions never change: raise agent\VERSION."
}
if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force }
New-Item -ItemType Directory -Path $dest -Force | Out-Null

# ---------------------------------------------------------------- zip (fixed timestamps, forward slashes)
Add-Type -AssemblyName System.IO.Compression
$zipName = "orbit-agent-$Version.zip"
$zipPath = Join-Path $dest $zipName
$versionBytes = [Text.Encoding]::ASCII.GetBytes("$Version`n")
$entries = New-Object System.Collections.Generic.List[object]
$fixedTime = New-Object DateTimeOffset -ArgumentList 2026, 1, 1, 0, 0, 0, ([TimeSpan]::Zero)
$fs = [IO.File]::Open($zipPath, 'CreateNew', 'ReadWrite', 'None')
try {
    $zip = New-Object IO.Compression.ZipArchive -ArgumentList $fs, ([IO.Compression.ZipArchiveMode]::Create), $false
    try {
        $all = @([pscustomobject]@{ Rel = 'VERSION'; Full = $null }) + @($files | Sort-Object Rel)
        foreach ($f in $all) {
            # Plain assignments keep byte[] (an if-expression would unroll it into object[]).
            if ($f.Full) { $bytes = [IO.File]::ReadAllBytes($f.Full) } else { $bytes = $versionBytes }
            $e = $zip.CreateEntry($f.Rel, [IO.Compression.CompressionLevel]::Optimal)
            $e.LastWriteTime = $fixedTime
            $s = $e.Open()
            try { $s.Write($bytes, 0, $bytes.Length) } finally { $s.Dispose() }
            $entries.Add([ordered]@{ path = $f.Rel; sha256 = (Get-PkgSha256 $bytes); size = $bytes.Length })
        }
    } finally { $zip.Dispose() }
} finally { $fs.Dispose() }

# ---------------------------------------------------------------- manifest
$zipBytes = [IO.File]::ReadAllBytes($zipPath)
$manifest = [ordered]@{
    format                = 1
    product               = 'orbit-agent'
    version               = $Version
    created_at            = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
    min_installer_version = $MinInstallerVersion
    source_commit         = $commit
    notes                 = $Notes
    package               = $zipName
    package_sha256        = (Get-PkgSha256 $zipBytes)
    package_size          = $zipBytes.Length
    files                 = [object[]]$entries.ToArray()
}
# PS 5.1 quirk: a System.Array type-data entry can make ConvertTo-Json emit {"value":[..],"Count":n}.
try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch { }
$json = ConvertTo-Json -InputObject $manifest -Depth 5
[IO.File]::WriteAllText((Join-Path $dest 'manifest.json'), $json, (New-Object Text.UTF8Encoding($false)))

Write-Host ("Built {0}: {1} files, {2:N0} bytes, SHA-256 {3}" -f $zipName, $entries.Count, $zipBytes.Length, $manifest.package_sha256) -ForegroundColor Green
Write-Output $dest
