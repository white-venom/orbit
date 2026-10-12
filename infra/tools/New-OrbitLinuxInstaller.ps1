#Requires -Version 5.1
<#
.SYNOPSIS
    Builds the Orbit Linux agent installer Orbit-Agent-Linux-<version>.tar.gz (operator, no admin).

.DESCRIPTION
    Packs the Linux agent (agent\linux: collectors, install-orbit-linux.sh, Zabbix config, ...) into the folder
    Orbit-Agent-Linux-<version>\ inside the tarball, plus:
      bin\orbit-root-ca.crt   the Orbit CA (agent\installer\bin\orbit-root-ca.crt or -CaPath), so the Linux device
                              trusts https://orbit:8443 and MeshCentral
      bin\orbit-zabbix.psk    the Zabbix key (agent\installer\bin\orbit-zabbix.psk or -ZabbixPskPath; copied into the
                              tarball only, never into the repo). -RequirePsk refuses to build without one.
      bin\update-pubkey.txt   the update key (agent\installer\update-pubkey.txt, the same as Windows): the device's
                              signed updater (updater\orbit_updater.py) installs only packages signed with it
      README-INSTALL.txt      the three commands for the Linux device
    The result goes to your Downloads folder. Tests, caches, logs and compiled Python files are left out.

    Linux needs Linux line ends and file modes: text files get LF line ends, scripts (*.sh and files starting with
    "#!") and programs (ELF, e.g. bin\meshagent) mode 0755, the Zabbix key 0600, everything else 0644, folders 0755,
    owner root:root. Whatever else the operator put into agent\linux\bin (meshagent + meshagent.msh, zabbix-agent2
    packages in bin\packages; see install-orbit-linux.sh) goes in as it is. Windows' tar.exe can't
    set modes, so Python 3 (the tarfile module, no extra packages) writes the archive; give another interpreter with
    -Python. The version is agent\linux\VERSION (else agent\VERSION).

    The dashboard offers the newest tarball in the server's installer folder (device page or Pending -> Install agent ->
    Linux tab), with a 1-hour link and the SHA-256 for the `sha256sum -c` check on the device.

    -Upload copies it to the Orbit VM over SSH (127.0.0.1:2222, key ~\.ssh\orbit_ed25519) into
    /opt/orbit/agent-installer/, like New-OrbitInstallerZip.ps1 -Upload does for the Windows zip. Every version stays
    there (-Keep N keeps only the newest N Linux tarballs). When the tarball of this version already exists and -Force
    is not given, -Upload sends that tarball without building it again. sudo in the VM uses the guest password from the
    DPAPI file in <VmRoot>\secrets (sent on stdin, never printed).

.EXAMPLE
    .\infra\tools\New-OrbitLinuxInstaller.ps1
.EXAMPLE
    .\infra\tools\New-OrbitLinuxInstaller.ps1 -Upload
    (build if needed, then offer it on the dashboard: Install agent -> Linux)
.EXAMPLE
    .\infra\tools\New-OrbitLinuxInstaller.ps1 -Upload -Name orbit-live -RequirePsk
#>
[CmdletBinding()]
param(
    [string]$OutDir,
    [string]$AgentDir,
    [string]$CaPath,
    [string]$ZabbixPskPath,
    [switch]$RequirePsk,
    [switch]$Force,
    [switch]$Upload,
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [string]$VmRoot = 'E:\Orbit-VM',
    [int]$SshPort = 0,
    [string]$SshKey,
    [ValidateRange(0, 1000)][int]$Keep = 0,
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'host\OrbitPrivateFolder.ps1')
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Agent = Join-Path $Repo 'agent'
$Linux = if ($AgentDir) { (Resolve-Path -LiteralPath $AgentDir).Path } else { Join-Path $Agent 'linux' }
if (-not $OutDir) { $OutDir = Join-Path $env:USERPROFILE 'Downloads' }
if (-not $SshKey) { $SshKey = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519' }
if ($SshPort -eq 0) { $SshPort = 2222 }   # 2223 for the test VM on the Alt port set
if (-not $CaPath) { $CaPath = Join-Path $Agent 'installer\bin\orbit-root-ca.crt' }

if (-not (Test-Path -LiteralPath $Linux -PathType Container)) {
    throw "The Linux agent folder is missing: $Linux (agent\linux in the repo, or give -AgentDir)."
}
$versionFile = Join-Path $Linux 'VERSION'
if (-not (Test-Path -LiteralPath $versionFile)) { $versionFile = Join-Path $Agent 'VERSION' }
$version = ([IO.File]::ReadAllText($versionFile)).Trim()
if ($version -notmatch '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { throw "$versionFile must look like 1.2.3, not '$version'" }
$top = "Orbit-Agent-Linux-$version"
$tarball = Join-Path $OutDir "$top.tar.gz"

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

function Get-TarNames([string]$Path) {
    $names = @(& tar.exe -tzf $Path)
    if ($LASTEXITCODE -ne 0) { throw "$Path is not a readable .tar.gz (tar exited with $LASTEXITCODE)." }
    return @($names | ForEach-Object { $_.TrimEnd('/') })
}

function Test-LinuxTarball([string]$Path) {
    # A tarball built earlier: it must hold this version's folder, the install script and (with -RequirePsk) the key.
    $names = Get-TarNames $Path
    foreach ($must in "$top/install-orbit-linux.sh", "$top/bin/orbit-root-ca.crt", "$top/zabbix/zabbix-repo-key-B5333005.asc") {
        if ($names -notcontains $must) { throw "$Path has no $must. Build it again with -Force." }
    }
    if ($RequirePsk -and $names -notcontains "$top/bin/orbit-zabbix.psk") {
        throw "$Path has no Zabbix key ($top/bin/orbit-zabbix.psk). Build it again with -Force."
    }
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
        # Copy under a name the backend ignores, then rename: a device never downloads a half-written tarball.
        'S install -p -m 0644 "$SRC" "$DST/$F.part"',
        'S mv -f "$DST/$F.part" "$DST/$F"',
        'if [ "$KEEP" -gt 0 ]; then',
        '  ls -1 "$DST" | sed -nE ''s/^Orbit-Agent-Linux-([0-9]+\.[0-9]+\.[0-9]+)\.tar\.gz$/\1/p'' | sort -rV | tail -n +$((KEEP + 1)) |',
        '    while read -r v; do S rm -f "$DST/Orbit-Agent-Linux-$v.tar.gz"; echo "removed old Linux installer $v"; done',
        'fi',
        'unset PW',
        'rm -rf "$HOME/orbit-installer-upload" "$HOME/orbit-installer-upload.sh"',
        'echo "SHA256 $(sha256sum "$DST/$F" | cut -d" " -f1)"'
    ) -join "`n"
    $work = Join-Path $env:TEMP 'orbit-linux-installer-upload'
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
    Write-Host "Uploaded $file to $Name (SHA-256 $localHash). Dashboard: Install agent -> Linux." -ForegroundColor Green
}

if ((Test-Path -LiteralPath $tarball) -and -not $Force) {
    if (-not $Upload) { throw "$tarball already exists. Use -Force to build it again." }
    Write-Host "Using the existing $tarball (use -Force to build it again)."
    Test-LinuxTarball $tarball
    Send-InstallerToVm $tarball
    return
}

# The install script: at the top of agent\linux, or anywhere below it (then a small top-level script runs it, so the
# device's command is always `sudo bash install-orbit-linux.sh`).
$installer = @(Get-ChildItem -LiteralPath $Linux -Recurse -File -Filter 'install-orbit-linux.sh' |
    Where-Object { $_.FullName -notmatch '\\(tests?|__pycache__)\\' } | Sort-Object { $_.FullName.Length } | Select-Object -First 1)
if ($installer.Count -eq 0) { throw "agent\linux has no install-orbit-linux.sh: the Linux agent is not complete." }
$installerRel = $installer[0].FullName.Substring($Linux.TrimEnd('\').Length + 1).Replace('\', '/')
if (-not (Test-Path -LiteralPath $CaPath -PathType Leaf)) {
    throw "The Orbit CA is missing: $CaPath (agent\installer\bin\orbit-root-ca.crt, see agent\installer\bin\README.md, or give -CaPath)."
}
# The Zabbix key: -ZabbixPskPath, else agent\installer\bin\orbit-zabbix.psk. Checked, never printed.
$pskSource = if ($ZabbixPskPath) { $ZabbixPskPath } else { Join-Path $Agent 'installer\bin\orbit-zabbix.psk' }
$hasPsk = Test-Path -LiteralPath $pskSource -PathType Leaf
if ($ZabbixPskPath -and -not $hasPsk) { throw "ZabbixPskPath not found: $ZabbixPskPath" }
if ($hasPsk) {
    $pskText = ([IO.File]::ReadAllText($pskSource)).Trim()
    $pskOk = $pskText -cmatch '^[0-9a-fA-F]{32,512}$' -and ($pskText.Length % 2) -eq 0
    $pskText = $null
    if (-not $pskOk) { throw "$pskSource is not a Zabbix PSK (an even number of 32-512 hex digits)." }
} elseif ($RequirePsk) {
    throw ("No Zabbix key: agent\installer\bin\orbit-zabbix.psk is missing (or give -ZabbixPskPath). Devices installed " +
        "without it can't report once Zabbix accepts only encrypted agents.")
} else {
    Write-Warning 'No Zabbix key (agent\installer\bin\orbit-zabbix.psk): devices installed from this tarball talk to Zabbix unencrypted.'
}
$pythonExe = (Get-Command $Python -ErrorAction SilentlyContinue)
if (-not $pythonExe) { throw "Python 3 is needed to write the tarball with Linux file modes ('$Python' not found; give -Python)." }

# The tarball and its staging folder carry the Zabbix key (security review C1): the staging folder is created locked,
# and <OutDir> must be private (created locked when missing; an existing folder others can open is refused, not changed).
[void](New-OrbitPrivateFolder -Path $OutDir -AllowSid (Get-OrbitHostAccountSids -VmRoot $VmRoot) -NoFix)
$stage = Join-Path $env:TEMP "orbit-linux-installer-$PID"
$stageTop = Join-Path $stage $top
[void](New-OrbitPrivateFolder -Path $stage)
New-Item -ItemType Directory -Path $stageTop -Force | Out-Null
try {
    foreach ($item in Get-ChildItem -LiteralPath $Linux -Force) {
        Copy-Item -LiteralPath $item.FullName -Destination $stageTop -Recurse -Force
    }
    New-Item -ItemType Directory -Path (Join-Path $stageTop 'bin') -Force | Out-Null
    Copy-Item -LiteralPath $CaPath -Destination (Join-Path $stageTop 'bin\orbit-root-ca.crt') -Force
    if ($hasPsk) { Copy-Item -LiteralPath $pskSource -Destination (Join-Path $stageTop 'bin\orbit-zabbix.psk') -Force }
    # The update key (the same as Windows): the device's signed updater (updater/orbit_updater.py) accepts only
    # packages signed with it. Public, not a secret.
    $updateKey = Join-Path (Split-Path -Parent $Linux) 'installer\update-pubkey.txt'   # agent\installer (of -AgentDir's agent)
    if (Test-Path -LiteralPath $updateKey -PathType Leaf) { Copy-Item -LiteralPath $updateKey -Destination (Join-Path $stageTop 'bin\update-pubkey.txt') -Force }
    else { Write-Warning 'No agent\installer\update-pubkey.txt: devices installed from this tarball take no automatic updates.' }
    # Zabbix packages for machines without internet: install-orbit-linux.sh installs one only when it matches this
    # list (a .deb has no signature of its own; an .rpm must also carry the pinned Zabbix signature). Security review C12.
    $pkgDir = Join-Path $stageTop 'bin\packages'
    if (Test-Path -LiteralPath $pkgDir -PathType Container) {
        $sums = @(Get-ChildItem -LiteralPath $pkgDir -File | Where-Object { $_.Name -ne 'SHA256SUMS' } | Sort-Object Name |
            ForEach-Object { '{0}  {1}' -f (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant(), $_.Name })
        [IO.File]::WriteAllText((Join-Path $pkgDir 'SHA256SUMS'), (($sums -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
        Write-Host "bin\packages: $($sums.Count) package(s) listed in SHA256SUMS"
    }
    if (-not (Test-Path -LiteralPath (Join-Path $stageTop 'VERSION'))) {
        [IO.File]::WriteAllText((Join-Path $stageTop 'VERSION'), "$version`n", (New-Object Text.UTF8Encoding $false))
    }
    if ($installerRel -ne 'install-orbit-linux.sh') {
        $wrapper = "#!/bin/bash`n# Orbit: runs the Linux agent installer of this folder.`nexec bash `"`$(dirname `"`$0`")/$installerRel`" `"`$@`"`n"
        [IO.File]::WriteAllText((Join-Path $stageTop 'install-orbit-linux.sh'), $wrapper, (New-Object Text.UTF8Encoding $false))
    }
    $readme = @"
ORBIT AGENT $version FOR LINUX - install on a Linux PC or server
================================================================
Ubuntu / Debian / Mint, Red Hat / Rocky / Alma / Fedora, SUSE. You need sudo on the device.

1. Check the network (it must print "Orbit reachable"):
      timeout 3 bash -c '</dev/tcp/192.168.5.67/10051' && echo "Orbit reachable"
   (A device on the 192.168.72.x network uses 192.168.72.67 instead.)
2. Unpack and install:
      tar -xzf $top.tar.gz
      cd $top
      sudo bash install-orbit-linux.sh
   On a device that already has Orbit, the same steps upgrade it.
3. Open the dashboard  https://orbit:8443  (or https://192.168.5.67:8443).
   The device appears under Pending within about 2 minutes. Approve it into a room.

Updates: automatic. Every 15 minutes the device asks Orbit and installs the Linux agent version rolled out on the
dashboard (signed packages only; log /var/log/orbit/update.log). The same steps with a newer tarball also upgrade it.
"@
    [IO.File]::WriteAllText((Join-Path $stageTop 'README-INSTALL.txt'), ($readme -replace "`r`n", "`n"), (New-Object Text.UTF8Encoding($false)))

    $packer = @'
import os, sys, tarfile, time, io
stage, top, out = sys.argv[1], sys.argv[2], sys.argv[3]
SKIP_DIRS = {"tests", "test", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv", "node_modules", ".git"}
SKIP_EXT = {".pyc", ".pyo", ".log"}
TEXT_EXT = {".sh", ".py", ".conf", ".service", ".timer", ".txt", ".md", ".json", ".cfg", ".ini", ".yaml", ".yml",
            ".rules", ".desktop", ".template", ".psk", ".crt", ".pem", ".env", ".sudoers", ".cron", ".logrotate"}
now = int(time.time())
root = os.path.join(stage, top)
count = 0
def info(name, mode, size=0, kind=tarfile.REGTYPE):
    ti = tarfile.TarInfo(name)
    ti.mode, ti.size, ti.type, ti.mtime = mode, size, kind, now
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = "root"
    return ti
with tarfile.open(out, "w:gz", format=tarfile.PAX_FORMAT) as tar:
    tar.addfile(info(top, 0o755, kind=tarfile.DIRTYPE))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        rel_dir = os.path.relpath(dirpath, stage).replace(os.sep, "/")
        for d in dirnames:
            tar.addfile(info(f"{rel_dir}/{d}", 0o755, kind=tarfile.DIRTYPE))
        for f in sorted(filenames):
            if os.path.splitext(f)[1].lower() in SKIP_EXT or f.startswith("Push-Results-"):
                continue
            with open(os.path.join(dirpath, f), "rb") as fh:
                data = fh.read()
            name = f"{rel_dir}/{f}"
            text = os.path.splitext(f)[1].lower() in TEXT_EXT or f == "VERSION" or data.startswith(b"#!")
            if text and b"\0" not in data:
                data = data.replace(b"\r\n", b"\n")
            if name == f"{top}/bin/orbit-zabbix.psk":
                mode = 0o600
            elif f.endswith(".sh") or data.startswith(b"#!") or data.startswith(b"\x7fELF"):
                mode = 0o755  # scripts, and programs such as bin/meshagent (MeshCentral's Linux agent)
            else:
                mode = 0o644
            tar.addfile(info(name, mode, len(data)), io.BytesIO(data))
            count += 1
print(count)
'@
    $packerFile = Join-Path $stage 'pack.py'
    [IO.File]::WriteAllText($packerFile, $packer, (New-Object Text.UTF8Encoding $false))
    $tmp = "$tarball.tmp"
    if (Test-Path -LiteralPath $tmp) { [IO.File]::Delete($tmp) }
    $files = & $pythonExe.Source $packerFile $stage $top $tmp
    if ($LASTEXITCODE -ne 0) { throw "Writing the tarball failed (python exited with $LASTEXITCODE)." }
    Move-Item -LiteralPath $tmp -Destination $tarball -Force
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}
Test-LinuxTarball $tarball
$size = [math]::Round((Get-Item -LiteralPath $tarball).Length / 1MB, 2)
$hash = (Get-FileHash -LiteralPath $tarball -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Host "Built $tarball ($size MB, $files files, agent $version, Zabbix key: $(if ($hasPsk) { 'in the tarball' } else { 'NONE' }))"
Write-Host "SHA-256 $hash"
if ($Upload) { Send-InstallerToVm $tarball }
