#Requires -Version 5.1
<#
.SYNOPSIS
    Deploy the last commit of the Orbit repo to the Orbit VM (operator 'sujeet', no admin).

.DESCRIPTION
    Automates docs\setup\03-inside-vm.md step 1 + 3 for updates:
      1. git archive HEAD, or -Ref <commit> (only committed, tested code) -> orbit-src.tgz
      2. build the dashboard on Windows (tsc + vite) -> orbit-dist.tgz
      3. copy both to the VM over SSH (127.0.0.1:2222, key ~\.ssh\orbit_ed25519)
      4. in the VM: unpack, put the dashboard in /opt/orbit/src/frontend/dist and run
         'bootstrap.sh --skip-ui-build' (safe to re-run; keeps /opt/orbit/.env and data). It also makes or
         renews the fixed mesh.orbit certificate and restarts MeshCentral only when its config or that
         certificate changed (docs/security-review.md, N1)
      5. check https://orbit:8443/api/health through the host IP (then run Test-OrbitMeshTls.ps1 for MeshCentral)
    sudo in the VM needs the guest password. It is read from the DPAPI file in <VmRoot>\secrets
    (only readable by the operator) and sent to 'sudo -S' on stdin; it is never printed or written.

.PARAMETER Ref
    The commit to deploy (default HEAD). For example the last commit before a bigger batch that must wait, while a
    small fix has to go live now: .\Update-OrbitVM.ps1 -Ref 4d7ba2a

.EXAMPLE
    .\Update-OrbitVM.ps1
    .\Update-OrbitVM.ps1 -SkipUiBuild      # backend/infra only; keeps the dashboard currently deployed
    .\Update-OrbitVM.ps1 -Ref 4d7ba2a      # an earlier commit instead of HEAD
#>
[CmdletBinding()]
param(
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [ValidatePattern('^[A-Za-z0-9._/-]{1,100}$')][string]$Ref = 'HEAD',
    [int]$SshPort = 0,
    [string]$VmRoot = 'E:\Orbit-VM',
    [string]$SshKey,
    [string]$HostIp = '192.168.5.67',
    [int]$HttpsPort = 8443,
    [switch]$SkipUiBuild
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
# $PSScriptRoot is empty inside param() defaults under 'powershell.exe -File' (PS 5.1): set defaults here.
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $SshKey) { $SshKey = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519' }
if ($SshPort -eq 0) { $SshPort = 2222 }
$Git = 'C:\Users\SUJEET\tools\git\cmd\git.exe'
if (-not (Test-Path $Git)) { $Git = 'git' }
$NodeDir = 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64'
$Work = Join-Path $env:TEMP 'orbit-update'
$SshArgs = @('-o', 'BatchMode=yes', '-p', "$SshPort", '-i', $SshKey)
$ScpArgs = @('-o', 'BatchMode=yes', '-P', "$SshPort", '-i', $SshKey)

function Step([string]$m) { Write-Host "== $m" -ForegroundColor White }

function Invoke-Native([string]$exe, [string[]]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "$exe exited with $LASTEXITCODE" }
}

function Read-GuestPassword {
    $f = Join-Path $VmRoot "secrets\$Name-guest-password.dpapi"
    if (-not (Test-Path -LiteralPath $f)) { throw "Guest password file not found: $f" }
    # Written by New-OrbitVM.ps1 with ConvertFrom-SecureString (DPAPI, current user).
    $sec = ConvertTo-SecureString -String (Get-Content -LiteralPath $f -Raw).Trim()
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

New-Item -ItemType Directory -Force -Path $Work | Out-Null

Step "1. Package the commit"
$status = & $Git -C $Repo status --porcelain
if ($status) { Write-Host "   Note: uncommitted changes are NOT deployed (only the commit is)." -ForegroundColor Yellow }
$commit = (& $Git -C $Repo rev-parse --verify --quiet "$Ref^{commit}")
if ($LASTEXITCODE -ne 0 -or -not $commit) { throw "'$Ref' is not a commit in $Repo." }
$head = (& $Git -C $Repo log -1 --format='%h %s' $commit)
Write-Host "   Deploying: $head$(if ($Ref -ne 'HEAD') { "  (-Ref $Ref, not HEAD)" })"
$srcTgz = Join-Path $Work 'orbit-src.tgz'
Invoke-Native $Git @('-C', $Repo, 'archive', '--format=tar.gz', '--prefix=Orbit/', '-o', $srcTgz, $commit)

$distTgz = Join-Path $Work 'orbit-dist.tgz'
# The build folder links to the repo's node_modules (a junction). Windows PowerShell 5.1's Remove-Item -Recurse
# follows junctions and deletes the files they point to, so the link is always removed on its own first
# ([IO.Directory]::Delete without recursion removes only the link, never the target).
function Remove-BuildLink([string]$link) {
    if (Test-Path -LiteralPath $link) {
        $item = Get-Item -LiteralPath $link -Force
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { [IO.Directory]::Delete($link) }
    }
}
if (-not $SkipUiBuild) {
    Step "2. Build the dashboard from the same commit"
    $build = Join-Path $Work 'build'
    $link = Join-Path $build 'Orbit\frontend\node_modules'
    Remove-BuildLink $link
    if (Test-Path -LiteralPath $build) { Remove-Item -LiteralPath $build -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $build | Out-Null
    Invoke-Native 'tar.exe' @('-xzf', $srcTgz, '-C', $build)
    $fe = Join-Path $build 'Orbit\frontend'
    if (-not (Test-Path -LiteralPath (Join-Path $Repo 'frontend\node_modules\.bin\tsc.cmd'))) {
        throw "frontend\node_modules is missing or empty: run 'npm ci' in $Repo\frontend first."
    }
    # Reuse the repo's installed node_modules (same package-lock) instead of a fresh install.
    New-Item -ItemType Junction -Path $link -Target (Join-Path $Repo 'frontend\node_modules') | Out-Null
    $env:Path = "$NodeDir;$env:Path"
    Push-Location $fe
    try {
        Invoke-Native (Join-Path $fe 'node_modules\.bin\tsc.cmd') @('-b', '--noEmit')
        Invoke-Native (Join-Path $fe 'node_modules\.bin\vite.cmd') @('build', '--outDir', (Join-Path $Work 'dist'), '--emptyOutDir')
    } finally {
        Pop-Location
        Remove-BuildLink $link
    }
    Invoke-Native 'tar.exe' @('-czf', $distTgz, '-C', $Work, 'dist')
}

Step "3. Copy to the VM"
Invoke-Native 'scp' ($ScpArgs + @($srcTgz, 'orbit@127.0.0.1:~/orbit-src.tgz'))
if (-not $SkipUiBuild) { Invoke-Native 'scp' ($ScpArgs + @($distTgz, 'orbit@127.0.0.1:~/orbit-dist.tgz')) }

Step "4. Install in the VM (bootstrap.sh --skip-ui-build)"
# The PC's own addresses go to ORBIT_HOST_IPS in /opt/orbit/.env before Caddy starts (a new office cable = a new
# address the dashboard must answer on). If they can't be read, the value in .env stays as it is.
$hostIpsArg = ''
try {
    . (Join-Path $PSScriptRoot 'OrbitHostIps.ps1')
    $ips = Get-OrbitHostIps $HostIp
    if ($ips -match '^[0-9., ]+$') {
        $hostIpsArg = ' --host-ips "' + $ips + '"'
        Write-Host "   Host addresses for the dashboard (ORBIT_HOST_IPS): $ips"
    } else { Write-Host "   Host addresses: could not be read, ORBIT_HOST_IPS stays as it is." -ForegroundColor Yellow }
} catch { Write-Host "   Host addresses: could not be read ($($_.Exception.Message)), ORBIT_HOST_IPS stays as it is." -ForegroundColor Yellow }
# The steps go to the VM as a script file (LF line endings): passing a multi-line command through
# ssh on Windows mangles the quotes.
$remote = @(
    '#!/bin/bash',
    'set -euo pipefail',
    'rm -rf ~/orbit-src && mkdir ~/orbit-src && tar -xzf ~/orbit-src.tgz -C ~/orbit-src --strip-components=1',
    # The password arrives base64-encoded: PowerShell adds a BOM/CR when piping to a native program,
    # so keep only base64 characters and decode.
    'IFS= read -r LINE',
    'PW="$(printf %s "$LINE" | tr -cd ''A-Za-z0-9+/='' | base64 -d)"',
    'unset LINE',
    'if [ -f ~/orbit-dist.tgz ]; then',
    # Empty dist/ in place, never delete the folder: Caddy bind-mounts it, and a re-created folder
    # leaves the container pointing at the old, deleted one (404 until Caddy restarts).
    '  printf "%s\n" "$PW" | sudo -S -p "" sh -c "mkdir -p /opt/orbit/src/frontend/dist && find /opt/orbit/src/frontend/dist -mindepth 1 -delete && tar -xzf /home/orbit/orbit-dist.tgz -C /opt/orbit/src/frontend"',
    'fi',
    ('printf "%s\n" "$PW" | sudo -S -p "" bash ~/orbit-src/infra/vm/bootstrap.sh --skip-ui-build' + $hostIpsArg),
    # Make sure Caddy serves the current files (also repairs a stale mount from an older update).
    'printf "%s\n" "$PW" | sudo -S -p "" docker restart orbit-caddy-1 >/dev/null',
    # syslog-ng reads its bind-mounted config only at start: restart it, but only when the new config is valid.
    # The check runs in a throwaway container on the new file (the running one may still see the old copy).
    'SRC="$(printf "%s\n" "$PW" | sudo -S -p "" docker inspect -f "{{range .Mounts}}{{if eq .Destination \"/etc/syslog-ng/syslog-ng.conf\"}}{{.Source}}{{end}}{{end}}" orbit-syslog-1 || true)"',
    'IMG="$(printf "%s\n" "$PW" | sudo -S -p "" docker inspect -f "{{.Config.Image}}" orbit-syslog-1 || true)"',
    'if [ -n "$SRC" ] && printf "%s\n" "$PW" | sudo -S -p "" docker run --rm -v "$SRC:/etc/syslog-ng/syslog-ng.conf:ro" --entrypoint syslog-ng "$IMG" --syntax-only >/dev/null 2>&1; then',
    '  printf "%s\n" "$PW" | sudo -S -p "" docker restart orbit-syslog-1 >/dev/null && echo "   syslog-ng: config OK, restarted"',
    'else',
    '  echo "   syslog-ng: NEW CONFIG HAS ERRORS - kept the running one (check: docker run --rm -v $SRC:/etc/syslog-ng/syslog-ng.conf:ro --entrypoint syslog-ng $IMG --syntax-only)"',
    'fi',
    'unset PW',
    'rm -f ~/orbit-dist.tgz ~/orbit-update.sh'
) -join "`n"
$remoteFile = Join-Path $Work 'orbit-update.sh'
[IO.File]::WriteAllText($remoteFile, $remote + "`n", (New-Object Text.UTF8Encoding $false))
Invoke-Native 'scp' ($ScpArgs + @($remoteFile, 'orbit@127.0.0.1:~/orbit-update.sh'))
$pw = Read-GuestPassword
try {
    # The password goes to the remote 'read' on stdin only (base64, see the remote script).
    [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh @SshArgs orbit@127.0.0.1 'bash ~/orbit-update.sh'
    if ($LASTEXITCODE -ne 0) { throw "Remote install failed (exit $LASTEXITCODE)." }
} finally { $pw = $null; [GC]::Collect() }

Step "5. Check"
$deadline = (Get-Date).AddMinutes(4); $health = $null
while (-not $health -and (Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 10
    $health = & curl.exe -sk --max-time 5 "https://${HostIp}:${HttpsPort}/api/health" 2>$null
}
Write-Host "   https://${HostIp}:${HttpsPort}/api/health -> $health"
$page = & curl.exe -sk --max-time 5 "https://${HostIp}:${HttpsPort}/" 2>$null
if (($page -join '') -match '<div id="root">') { Write-Host "   Dashboard page served on the IP: OK" -ForegroundColor Green }
else { Write-Host "   Dashboard page NOT served on the IP" -ForegroundColor Red; exit 1 }
# MeshCentral behind its fixed certificate (security review N1). Full check: .\Test-OrbitMeshTls.ps1
$mesh = & curl.exe -sk -o NUL -w '%{http_code}' --max-time 5 --resolve "mesh.orbit:${HttpsPort}:${HostIp}" "https://mesh.orbit:${HttpsPort}/" 2>$null
Write-Host "   https://mesh.orbit:${HttpsPort}/ -> HTTP $mesh (agent certificate check: run .\Test-OrbitMeshTls.ps1 in a few minutes)"

# 6. Free disk in the VM (request 149c): only after the checks above passed, and it can never fail the deploy.
# Removes images nothing uses any more (untagged leftovers of earlier builds) and old build cache (the newest ~1 GB of
# cache is kept so the next build stays quick). Running containers, tagged images and all data are not touched.
# Going back with Orbit-Recover.ps1 option 4 runs this script again with the last good commit: it rebuilds from that
# commit's source, so it does not need the old images.
if ($health) {
    Step "6. Clean old Docker images and build cache in the VM"
    try {
        $cleanup = @(
            '#!/bin/bash',
            'IFS= read -r LINE',
            'PW="$(printf %s "$LINE" | tr -cd ''A-Za-z0-9+/='' | base64 -d)"',
            'unset LINE',
            'S() { printf "%s\n" "$PW" | sudo -S -p "" "$@"; }',
            'echo "   before: $(S docker system df --format ''{{.Type}} {{.Reclaimable}}'' | tr ''\n'' '';'')"',
            'S docker image prune -f >/dev/null || echo "   warning: image prune failed"',
            # Newer Docker names the flag --reserved-space, older ones --keep-storage; last resort: age filter.
            'S docker builder prune -f --reserved-space 1GB >/dev/null 2>&1 || S docker builder prune -f --keep-storage 1GB >/dev/null 2>&1 || S docker builder prune -f --filter until=168h >/dev/null || echo "   warning: build cache prune failed"',
            'echo "   after:  $(S docker system df --format ''{{.Type}} {{.Reclaimable}}'' | tr ''\n'' '';'')"',
            'unset PW',
            'rm -f ~/orbit-cleanup.sh',
            'exit 0'
        ) -join "`n"
        $cleanupFile = Join-Path $Work 'orbit-cleanup.sh'
        [IO.File]::WriteAllText($cleanupFile, $cleanup + "`n", (New-Object Text.UTF8Encoding $false))
        # A failing ssh/scp here must not stop the script: PowerShell 5.1 turns native stderr into an error, so relax it.
        $ErrorActionPreference = 'Continue'
        & scp @ScpArgs $cleanupFile 'orbit@127.0.0.1:~/orbit-cleanup.sh' 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "could not copy the cleanup script (exit $LASTEXITCODE)" }
        $pw = Read-GuestPassword
        try {
            [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh @SshArgs orbit@127.0.0.1 'bash ~/orbit-cleanup.sh' 2>&1 | ForEach-Object { Write-Host "$_" }
            if ($LASTEXITCODE -ne 0) { throw "cleanup exited with $LASTEXITCODE" }
        } finally { $pw = $null; [GC]::Collect() }
    } catch {
        Write-Host "   Warning: the cleanup did not run ($($_.Exception.Message)). The deploy itself is fine." -ForegroundColor Yellow
    } finally { $ErrorActionPreference = 'Stop' }
}
Write-Host "Deployed: $head" -ForegroundColor Green
