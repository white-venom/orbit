#Requires -Version 5.1
<#
.SYNOPSIS
    Builds the Orbit agent installer zip that is copied to each PC (operator, no admin).

.DESCRIPTION
    Puts the agent files (collectors, helper, installer with bin\, updater, policy, Zabbix config, VERSION) and a
    short README-INSTALL.txt into Orbit-Agent-Installer-<version>.zip in your Downloads folder.
    Tests and docs are left out.

    It refuses to build without agent\installer\update-pubkey.txt, because PCs installed without it
    can't take automatic updates from the dashboard until they are reinstalled by hand. Create the key
    once with infra\tools\New-OrbitAgentSigningKey.ps1 -WithPassphrase (see docs\setup\07-agent-updates.md).
    -AllowNoUpdateKey builds anyway (test PCs only).

    The tray app (the Orbit icon near the clock) must be built first with infra\tools\New-OrbitSetupExe.ps1: it puts
    Orbit.exe and Orbit-Setup.exe of the same version into agent\installer\bin\tray\, which goes into the zip with
    the rest of installer\bin\. -AllowNoTray builds without it (PCs then get no icon).

    The Zabbix key: agent\installer\bin\orbit-zabbix.psk goes into the zip when it is there, or the file given with
    -ZabbixPskPath (copied into the zip only, never into the repo). -RequirePsk refuses to build without one
    (New-OrbitRelease.ps1 uses it: with Zabbix in PSK-only mode, a PC installed without the key can't report).
    Because of the key, <OutDir> must be private (only you, SYSTEM and Administrators, like Downloads): a missing
    folder is created locked; an existing one that others can open is refused, not changed.

    Orbit Setup installs only signed releases: build them with New-OrbitRelease.ps1 (it runs this script) and upload
    them on the dashboard (Admin -> Agent updates -> Releases). A zip copied with -Upload works for the dashboard's
    manual download and the PowerShell steps, but Orbit Setup refuses it.

    -Upload also copies the zip to the Orbit VM over SSH (127.0.0.1:2222, key ~\.ssh\orbit_ed25519), into
    /opt/orbit/agent-installer/, which the backend reads (read-only) for the dashboard's "Install agent"
    download. Every version stays there (the release history lists them; -Keep N keeps only the newest N). When the
    zip of this version already exists and -Force is not given, -Upload sends that zip without building it again.
    sudo in the VM uses the guest password from the DPAPI file in <VmRoot>\secrets (sent on stdin, never printed),
    like Update-OrbitVM.ps1.

.EXAMPLE
    .\infra\tools\New-OrbitInstallerZip.ps1
.EXAMPLE
    .\infra\tools\New-OrbitInstallerZip.ps1 -Upload
    (build if needed, then offer it on the dashboard: device page -> Install agent)
.EXAMPLE
    .\infra\tools\New-OrbitInstallerZip.ps1 -Upload -Name orbit-live
#>
[CmdletBinding()]
param(
    [string]$OutDir,
    [string]$AgentDir,
    [string]$ZabbixPskPath,
    [switch]$RequirePsk,
    [switch]$AllowNoUpdateKey,
    [switch]$AllowNoTray,
    [switch]$Force,
    [switch]$Upload,
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [string]$VmRoot = 'E:\Orbit-VM',
    [int]$SshPort = 0,
    [string]$SshKey,
    [ValidateRange(0, 1000)][int]$Keep = 0
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'host\OrbitPrivateFolder.ps1')
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Agent = if ($AgentDir) { (Resolve-Path -LiteralPath $AgentDir).Path } else { Join-Path $Repo 'agent' }
if (-not $OutDir) { $OutDir = Join-Path $env:USERPROFILE 'Downloads' }
if (-not $SshKey) { $SshKey = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519' }
if ($SshPort -eq 0) { $SshPort = 2222 }   # 2223 for the test VM on the Alt port set

$version = ([IO.File]::ReadAllText((Join-Path $Agent 'VERSION'))).Trim()
if ($version -notmatch '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { throw "agent\VERSION must look like 1.2.3, not '$version'" }
$zip = Join-Path $OutDir "Orbit-Agent-Installer-$version.zip"
$pub = Join-Path $Agent 'installer\update-pubkey.txt'

function Invoke-Native([string]$exe, [string[]]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "$exe exited with $LASTEXITCODE" }
}

function Read-GuestPassword {
    $f = Join-Path $VmRoot "secrets\$Name-guest-password.dpapi"
    if (-not (Test-Path -LiteralPath $f)) { throw "Guest password file not found: $f" }
    $sec = ConvertTo-SecureString -String (Get-Content -LiteralPath $f -Raw).Trim()
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Test-InstallerZip([string]$Path) {
    # A zip built earlier: it must be this version and carry the update key (unless -AllowNoUpdateKey).
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $z = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $names = @($z.Entries | ForEach-Object { $_.FullName.Replace('\', '/') })
        $ver = $z.Entries | Where-Object { $_.FullName.Replace('\', '/') -eq 'agent/VERSION' } | Select-Object -First 1
        if (-not $ver) { throw "$Path has no agent/VERSION: not an Orbit installer zip." }
        $reader = New-Object IO.StreamReader($ver.Open())
        try { $inZip = $reader.ReadToEnd().Trim() } finally { $reader.Dispose() }
        if ($inZip -ne $version) { throw "$Path holds agent $inZip, not $version. Build it again with -Force." }
        if (-not $AllowNoUpdateKey -and $names -notcontains 'agent/installer/update-pubkey.txt') {
            throw "$Path has no update key (built with -AllowNoUpdateKey). Build it again with -Force."
        }
        if ($RequirePsk -and $names -notcontains 'agent/installer/bin/orbit-zabbix.psk') {
            throw "$Path has no Zabbix key (agent/installer/bin/orbit-zabbix.psk). Build it again with -Force."
        }
    } finally { $z.Dispose() }
}

function Send-InstallerToVm([string]$Path) {
    $file = Split-Path -Leaf $Path
    $sshArgs = @('-o', 'BatchMode=yes', '-p', "$SshPort", '-i', $SshKey)
    $scpArgs = @('-o', 'BatchMode=yes', '-P', "$SshPort", '-i', $SshKey)
    Invoke-Native 'ssh' ($sshArgs + @('orbit@127.0.0.1', 'rm -rf ~/orbit-installer-upload && mkdir -p ~/orbit-installer-upload'))
    # -p keeps the file time: the dashboard shows it as the build time.
    Invoke-Native 'scp' ($scpArgs + @('-p', $Path, "orbit@127.0.0.1:~/orbit-installer-upload/$file"))
    $remote = @(
        '#!/bin/bash',
        'set -euo pipefail',
        'IFS= read -r LINE',
        'PW="$(printf %s "$LINE" | tr -cd ''A-Za-z0-9+/='' | base64 -d)"',
        'unset LINE',
        "F='$file'",
        "KEEP=$Keep",
        'SRC="$HOME/orbit-installer-upload/$F"',
        'DST=/opt/orbit/agent-installer',
        'S() { printf "%s\n" "$PW" | sudo -S -p "" "$@"; }',
        'S install -d -m 0755 "$DST"',
        # Copy under a name the backend ignores, then rename: a PC never downloads a half-written zip.
        'S install -p -m 0644 "$SRC" "$DST/$F.part"',
        'S mv -f "$DST/$F.part" "$DST/$F"',
        # Every version stays (the dashboard's release history lists them) unless -Keep N asks for the newest N only.
        'if [ "$KEEP" -gt 0 ]; then',
        '  ls -1 "$DST" | sed -nE ''s/^Orbit-Agent-Installer-([0-9]+\.[0-9]+\.[0-9]+)\.zip$/\1/p'' | sort -rV | tail -n +$((KEEP + 1)) |',
        '    while read -r v; do S rm -f "$DST/Orbit-Agent-Installer-$v.zip"; echo "removed old installer $v"; done',
        'fi',
        'unset PW',
        'rm -rf "$HOME/orbit-installer-upload" "$HOME/orbit-installer-upload.sh"',
        'echo "SHA256 $(sha256sum "$DST/$F" | cut -d" " -f1)"'
    ) -join "`n"
    $work = Join-Path $env:TEMP 'orbit-installer-upload'
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    $remoteFile = Join-Path $work 'orbit-installer-upload.sh'
    [IO.File]::WriteAllText($remoteFile, $remote + "`n", (New-Object Text.UTF8Encoding $false))
    Invoke-Native 'scp' ($scpArgs + @($remoteFile, 'orbit@127.0.0.1:~/orbit-installer-upload.sh'))
    $pw = Read-GuestPassword
    try {
        $out = @([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh @sshArgs orbit@127.0.0.1 'bash ~/orbit-installer-upload.sh')
        if ($LASTEXITCODE -ne 0) { throw "Uploading in the VM failed (exit $LASTEXITCODE)." }
    } finally { $pw = $null; [GC]::Collect() }
    $out | Where-Object { $_ -notmatch '^SHA256 ' } | ForEach-Object { Write-Host "   $_" }
    $remoteHash = (@($out | Where-Object { $_ -match '^SHA256 ' }) | Select-Object -Last 1) -replace '^SHA256 ', ''
    $localHash = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($remoteHash -ne $localHash) { throw "The copy in the VM does not match (SHA-256 $remoteHash, local $localHash)." }
    Write-Host "Uploaded $file to $Name (SHA-256 $localHash). Dashboard: device page -> Install agent." -ForegroundColor Green
}

if ((Test-Path -LiteralPath $zip) -and -not $Force) {
    if (-not $Upload) { throw "$zip already exists. Use -Force to build it again." }
    Write-Host "Using the existing $zip (use -Force to build it again)."
    Test-InstallerZip $zip
    Send-InstallerToVm $zip
    return
}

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
# The Zabbix key for the zip: -ZabbixPskPath, else agent\installer\bin\orbit-zabbix.psk. Checked, never printed.
$pskSource = if ($ZabbixPskPath) { $ZabbixPskPath } else { Join-Path $Agent 'installer\bin\orbit-zabbix.psk' }
$hasPsk = Test-Path -LiteralPath $pskSource -PathType Leaf
if ($ZabbixPskPath -and -not $hasPsk) { throw "ZabbixPskPath not found: $ZabbixPskPath" }
if ($hasPsk) {
    $pskText = ([IO.File]::ReadAllText($pskSource)).Trim()
    $pskOk = $pskText -cmatch '^[0-9a-fA-F]{32,512}$' -and ($pskText.Length % 2) -eq 0
    $pskText = $null
    if (-not $pskOk) { throw "$pskSource is not a Zabbix PSK (an even number of 32-512 hex digits)." }
} elseif ($RequirePsk) {
    throw ("No Zabbix key: agent\installer\bin\orbit-zabbix.psk is missing (or give -ZabbixPskPath). PCs installed " +
        "without it can't report once Zabbix accepts only encrypted agents.")
} else {
    Write-Warning 'No Zabbix key (agent\installer\bin\orbit-zabbix.psk): PCs installed from this zip talk to Zabbix unencrypted.'
}
# The tray app (Orbit.exe + Orbit-Setup.exe from New-OrbitSetupExe.ps1) must be this agent version.
$trayProblem = $null
foreach ($t in 'Orbit.exe', 'Orbit-Setup.exe') {
    $tp = Join-Path $Agent "installer\bin\tray\$t"
    if (-not (Test-Path -LiteralPath $tp)) { $trayProblem = "agent\installer\bin\tray\$t is missing"; break }
    $fv = (Get-Item -LiteralPath $tp).VersionInfo.FileVersion
    if ($fv -ne "$version.0") { $trayProblem = "agent\installer\bin\tray\$t is version $fv, not $version"; break }
}
if ($trayProblem) {
    if (-not $AllowNoTray) {
        throw ("$trayProblem. Build the tray app first:`n    .\infra\tools\New-OrbitSetupExe.ps1`n" +
            "(or use -AllowNoTray: PCs then get no Orbit icon near the clock)")
    }
    Write-Warning "$trayProblem; building without the tray app (no Orbit icon near the clock)."
}

# The zip and its staging folder carry the Zabbix key (security review C1): the staging folder is created locked, and
# <OutDir> must be private (created locked when missing; an existing folder others can open is refused, not changed).
[void](New-OrbitPrivateFolder -Path $OutDir -AllowSid (Get-OrbitHostAccountSids -VmRoot $VmRoot) -NoFix)
$stage = Join-Path $env:TEMP "orbit-installer-zip-$PID"
$stageAgent = Join-Path $stage 'agent'
[void](New-OrbitPrivateFolder -Path $stage)
New-Item -ItemType Directory -Path $stageAgent -Force | Out-Null
try {
    foreach ($d in 'collectors', 'helper', 'installer', 'updater', 'policy', 'zabbix', 'doctor') {
        if ($d -eq 'doctor' -and -not (Test-Path -LiteralPath (Join-Path $Agent $d))) { continue }   # Orbit Doctor (agent 0.7.3)
        Copy-Item -LiteralPath (Join-Path $Agent $d) -Destination $stageAgent -Recurse
    }
    Copy-Item -LiteralPath (Join-Path $Agent 'VERSION') -Destination $stageAgent
    # Operator leftovers never go to the PCs: mass-install results (PC names, errors) and logs.
    # (Filter by name: -Include is silently ignored together with -LiteralPath in PowerShell 5.1.)
    Get-ChildItem -LiteralPath $stageAgent -Recurse -File |
        Where-Object { $_.Name -like 'Push-Results-*.csv' -or $_.Extension -eq '.log' } |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force }
    if ($trayProblem) { Remove-Item -LiteralPath (Join-Path $stageAgent 'installer\bin\tray') -Recurse -Force -ErrorAction SilentlyContinue }
    if ($ZabbixPskPath) { Copy-Item -LiteralPath $ZabbixPskPath -Destination (Join-Path $stageAgent 'installer\bin\orbit-zabbix.psk') -Force }
    foreach ($must in 'installer\Install-Orbit.ps1', 'installer\bin\zabbix_agent2-7.0.31-windows-amd64-openssl.msi', 'collectors\inventory.ps1', 'policy\Orbit-Policy.ps1') {
        if (-not (Test-Path -LiteralPath (Join-Path $stageAgent $must))) { throw "Staging lost agent\$must; not building a broken zip." }
    }
    $readme = @"
ORBIT AGENT $version - install on a PC or server
=======================================
Easier for most PCs: Orbit Setup (a normal window, no PowerShell), from https://orbit:8443/get
or from IT. The steps below are the manual way.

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
Write-Host "Built $zip ($size MB, agent $version, automatic updates: $(if (Test-Path -LiteralPath $pub) { 'on' } else { 'OFF' }), Zabbix key: $(if ($hasPsk) { 'in the zip' } else { 'NONE' }))"
if ($Upload) { Send-InstallerToVm $zip }
