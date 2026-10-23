#Requires -Version 5.1
<#
.SYNOPSIS
    Install the versioned Orbit git hooks and the secret scanner (request 149a). Safe to run again.

.DESCRIPTION
    1. Downloads gitleaks (portable, pinned version, SHA-256 checked against the published list) to
       C:\Users\SUJEET\tools\gitleaks-<version> when it is not there yet. No admin rights, nothing system-wide.
    2. Writes .git/hooks/pre-commit (shared by all worktrees). The hook
         - keeps the open-items warning (Test-OrbitOpenItems.ps1; warns only), and
         - runs Test-OrbitSecrets.ps1 on the staged changes and STOPS the commit (exit 1) when a possible secret is in it.
       If a different pre-commit hook was there, it is copied to pre-commit.old first. Other hooks (graphify's
       post-commit and post-checkout) are not touched.
    The hook text lives in this file, so a change to it is a change to the repo. Hooks themselves are not versioned by git,
    so run this script once in every clone.

.PARAMETER Repo
    Any folder inside the repo or one of its worktrees (default: the repo this script is in).
#>
[CmdletBinding()]
param(
    [string]$Repo,
    [string]$GitleaksVersion = '8.30.1'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
if (-not $Repo) { $Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }
$Git = 'C:\Users\SUJEET\tools\git\cmd\git.exe'
if (-not (Test-Path $Git)) { $Git = 'git' }

# ---- 1. gitleaks
$toolDir = "C:\Users\SUJEET\tools\gitleaks-$GitleaksVersion"
$exe = Join-Path $toolDir 'gitleaks.exe'
if (-not (Test-Path -LiteralPath $exe)) {
    Write-Host "Downloading gitleaks $GitleaksVersion ..."
    New-Item -ItemType Directory -Force -Path $toolDir | Out-Null
    $base = "https://github.com/gitleaks/gitleaks/releases/download/v$GitleaksVersion/"
    $zipName = "gitleaks_${GitleaksVersion}_windows_x64.zip"
    $zip = Join-Path $toolDir 'gitleaks.zip'
    Invoke-WebRequest -Uri ($base + $zipName) -OutFile $zip -UseBasicParsing
    $sums = (Invoke-WebRequest -Uri ($base + "gitleaks_${GitleaksVersion}_checksums.txt") -UseBasicParsing).Content
    $want = ($sums -split "`n" | Where-Object { $_ -match [regex]::Escape($zipName) } | Select-Object -First 1).Trim().Split(' ')[0].ToLower()
    $have = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower()
    if (-not $want -or $want -ne $have) { Remove-Item -LiteralPath $zip -Force; throw "gitleaks checksum does not match (wanted $want, got $have). Nothing installed." }
    Expand-Archive -LiteralPath $zip -DestinationPath $toolDir -Force
    Remove-Item -LiteralPath $zip -Force
}
Write-Host "gitleaks: $exe"

# ---- 2. the pre-commit hook
$common = (& $Git -C $Repo rev-parse --path-format=absolute --git-common-dir)
if ($LASTEXITCODE -ne 0 -or -not $common) { throw "$Repo is not a git repo." }
$hooks = Join-Path $common 'hooks'
New-Item -ItemType Directory -Force -Path $hooks | Out-Null
$hookFile = Join-Path $hooks 'pre-commit'

$marker = '# Orbit pre-commit hook v2 (installed by infra/tools/Install-OrbitGitHooks.ps1)'
$hook = @'
#!/bin/sh
# Orbit pre-commit hook v2 (installed by infra/tools/Install-OrbitGitHooks.ps1)
#  1. open items (request 135): warn when an open row in the project docs is not on docs/project/OPEN-ITEMS.md
#     (only a warning).
#  2. secrets (request 149a): stop the commit when the staged changes hold a password, key or token.
top="$(git rev-parse --show-toplevel)"

script="$top/infra/tools/Test-OrbitOpenItems.ps1"
if [ -f "$script" ] && git diff --cached --name-only | grep -q '^docs/project/'; then
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$script" -Repo "$top" -Quiet ||
    echo "Orbit: the rows above are open but not on docs/project/OPEN-ITEMS.md. Add them (commit not stopped)."
fi

secrets="$top/infra/tools/Test-OrbitSecrets.ps1"
if [ -f "$secrets" ]; then
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$secrets" -Repo "$top" -Mode Staged
  rc=$?
  if [ "$rc" = "1" ]; then
    echo "Orbit: commit stopped, a possible secret is staged. Fix it and commit again."
    exit 1
  fi
  if [ "$rc" = "2" ]; then
    echo "Orbit: the secret scanner is missing, the staged changes were NOT checked (commit not stopped)."
  fi
fi
exit 0
'@
$hook = ($hook -replace "`r`n", "`n")

$existing = $null
if (Test-Path -LiteralPath $hookFile) { $existing = [IO.File]::ReadAllText($hookFile) }
if ($existing -and $existing -notmatch [regex]::Escape($marker) -and $existing -notmatch 'Test-OrbitOpenItems') {
    Copy-Item -LiteralPath $hookFile -Destination ($hookFile + '.old') -Force
    Write-Host "A different pre-commit hook was there: copied to pre-commit.old (it no longer runs; merge it by hand if needed)." -ForegroundColor Yellow
}
[IO.File]::WriteAllText($hookFile, $hook, (New-Object Text.UTF8Encoding $false))
Write-Host "Hook written: $hookFile" -ForegroundColor Green
Write-Host 'Done. Check it: stage a file with a fake key and run git commit - it must be refused.'
