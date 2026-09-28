#Requires -Version 5.1
<#
.SYNOPSIS
    Builds the Orbit agent installer zip that is copied to each PC (operator, no admin).

.DESCRIPTION
    Puts the agent files (collectors, helper, installer with bin\, updater, Zabbix config, VERSION) and a
    short README-INSTALL.txt into Orbit-Agent-Installer-<version>.zip in your Downloads folder.
    Tests and docs are left out.

    It refuses to build without agent\installer\update-pubkey.txt, because PCs installed without it
    can't take automatic updates from the dashboard until they are reinstalled by hand. Create the key
    once with infra\tools\New-OrbitAgentSigningKey.ps1 -WithPassphrase (see docs\setup\07-agent-updates.md).
    -AllowNoUpdateKey builds anyway (test PCs only).

.EXAMPLE
    .\infra\tools\New-OrbitInstallerZip.ps1
#>
[CmdletBinding()]
param(
    [string]$OutDir,
    [switch]$AllowNoUpdateKey,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Agent = Join-Path $Repo 'agent'
if (-not $OutDir) { $OutDir = Join-Path $env:USERPROFILE 'Downloads' }

$version = ([IO.File]::ReadAllText((Join-Path $Agent 'VERSION'))).Trim()
$zip = Join-Path $OutDir "Orbit-Agent-Installer-$version.zip"
if ((Test-Path -LiteralPath $zip) -and -not $Force) { throw "$zip already exists. Use -Force to build it again." }

$pub = Join-Path $Agent 'installer\update-pubkey.txt'
if (-not (Test-Path -LiteralPath $pub)) {
    if (-not $AllowNoUpdateKey) {
        throw ("agent\installer\update-pubkey.txt is missing. Create the update signing key first:`n" +
            "    .\infra\tools\New-OrbitAgentSigningKey.ps1 -WithPassphrase`n" +
            "(or use -AllowNoUpdateKey for a test build without automatic updates)")
    }
    Write-Warning 'Building without the update key: PCs installed from this zip get no automatic updates.'
}
foreach ($f in 'installer\bin\zabbix_agent2-7.0.31-windows-amd64-openssl.msi', 'installer\bin\meshagent64-Orbit.exe', 'installer\bin\orbit-root-ca.crt') {
    if (-not (Test-Path -LiteralPath (Join-Path $Agent $f))) { throw "Missing agent\$f (see agent\installer\bin\README.md)." }
}

$stage = Join-Path $env:TEMP "orbit-installer-zip-$PID"
$stageAgent = Join-Path $stage 'agent'
New-Item -ItemType Directory -Path $stageAgent -Force | Out-Null
try {
    foreach ($d in 'collectors', 'helper', 'installer', 'updater', 'zabbix') {
        Copy-Item -LiteralPath (Join-Path $Agent $d) -Destination $stageAgent -Recurse
    }
    Copy-Item -LiteralPath (Join-Path $Agent 'VERSION') -Destination $stageAgent
    $readme = @"
ORBIT AGENT $version - install on a PC or server
=======================================
1. Copy this zip to the PC and extract it anywhere (for example to the Desktop).
2. Check the network in PowerShell:
      Test-NetConnection 192.168.5.67 -Port 10051
   It must show  TcpTestSucceeded : True
   (A PC on the 192.168.72.x network uses 192.168.72.67 instead.)
3. Right-click  agent\installer\Install-Orbit.cmd  and choose  Run as administrator.
   On a PC that already has Orbit, the same step upgrades it.
4. The last line of  C:\ProgramData\Orbit\install.log  must be:
      === Orbit install finished OK ===
5. Open the dashboard  https://orbit:8443  (or https://192.168.5.67:8443).
   The PC appears under Pending within about 2 minutes. Approve it into a room.

Trader PC (checks the trading lines): install it the same way. Then on the dashboard,
Lines > Add trading line > "Checked from" = this PC. No extra installer option is needed.

Later versions arrive by themselves: Admin > Agent updates on the dashboard.
To remove Orbit from a PC: run  agent\installer\Install-Orbit.cmd -Uninstall  as administrator.
"@
    [IO.File]::WriteAllText((Join-Path $stage 'README-INSTALL.txt'), ($readme -replace "`r?`n", "`r`n"), (New-Object Text.UTF8Encoding($false)))

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $tmpZip = "$zip.tmp"
    if (Test-Path -LiteralPath $tmpZip) { [IO.File]::Delete($tmpZip) }
    [IO.Compression.ZipFile]::CreateFromDirectory($stage, $tmpZip, [IO.Compression.CompressionLevel]::Optimal, $false)
    Move-Item -LiteralPath $tmpZip -Destination $zip -Force
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}
$size = [math]::Round((Get-Item -LiteralPath $zip).Length / 1MB, 1)
Write-Host "Built $zip ($size MB, agent $version, automatic updates: $(if (Test-Path -LiteralPath $pub) { 'on' } else { 'OFF' }))"
