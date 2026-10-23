#Requires -Version 5.1
<#
.SYNOPSIS
    Look for passwords, private keys and API tokens before they are committed (request 149a).

.DESCRIPTION
    Runs gitleaks (portable, C:\Users\SUJEET\tools\gitleaks-<version>, installed by Install-OrbitGitHooks.ps1)
    with the repo's .gitleaks.toml.
      -Mode Staged   (default) only what is staged for the next commit. Used by the pre-commit hook.
      -Mode Files    every file in the working folder (also files git does not track yet).
      -Mode History  every commit already in the repo. Only reports; it never rewrites history.
    Findings are shown with the secret hidden (file, line, rule).

    Exit code: 0 = clean, 1 = a possible secret was found, 2 = gitleaks is not installed (nothing was checked).
    A value that is safe (a fake test value) is allowed in .gitleaks.toml; never commit the real thing.

.EXAMPLE
    .\Test-OrbitSecrets.ps1                   # staged changes
    .\Test-OrbitSecrets.ps1 -Mode History     # whole history, report only
#>
[CmdletBinding()]
param(
    [string]$Repo,
    [ValidateSet('Staged', 'Files', 'History')][string]$Mode = 'Staged',
    [string]$Gitleaks
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
if (-not $Repo) { $Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }

function Find-Gitleaks {
    if ($Gitleaks -and (Test-Path -LiteralPath $Gitleaks)) { return $Gitleaks }
    $found = @(Get-ChildItem -Path 'C:\Users\SUJEET\tools' -Directory -Filter 'gitleaks-*' -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName 'gitleaks.exe' } |
        Where-Object { Test-Path -LiteralPath $_ })
    if ($found.Count -gt 0) { return $found[0] }
    $cmd = Get-Command gitleaks -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

$exe = Find-Gitleaks
if (-not $exe) {
    Write-Host 'Orbit secret check: gitleaks is not installed, so NOTHING was checked. Run infra\tools\Install-OrbitGitHooks.ps1.' -ForegroundColor Yellow
    exit 2
}

$config = Join-Path $Repo '.gitleaks.toml'
$common = @('--no-banner', '--no-color', '--redact', '--exit-code', '1', '--verbose')
if (Test-Path -LiteralPath $config) { $common += @('-c', $config) }

$gitArgs = switch ($Mode) {
    'Staged'  { @('git', '--staged', $Repo) }
    'History' { @('git', $Repo) }
    'Files'   { @('dir', $Repo) }
}
# gitleaks writes its log to stderr. Under $ErrorActionPreference='Stop' PowerShell 5.1 would turn that into an
# error, so the call runs with 'Continue' and only the exit code counts.
$ErrorActionPreference = 'Continue'
$out = & $exe @gitArgs @common 2>&1 | ForEach-Object { "$_" }
$code = $LASTEXITCODE
$ErrorActionPreference = 'Stop'

if ($code -eq 0) {
    Write-Host "Orbit secret check ($Mode): clean." -ForegroundColor Green
    exit 0
}
# Show only the useful lines: what was found and where (the secret itself is already hidden by --redact).
$keep = @($out | Where-Object { $_ -match '^(Finding|RuleID|File|Line|Commit|Fingerprint):|leaks found|ERR' })
if ($keep.Count -eq 0) { $keep = @($out) }
$keep | ForEach-Object { Write-Host $_ }
Write-Host ''
Write-Host "Orbit secret check ($Mode): a possible secret was found (see above)." -ForegroundColor Red
Write-Host 'Remove it from the change and keep it out of git (use the .env file or the secrets folder).' -ForegroundColor Red
Write-Host 'If it is only a fake test value, allow that one value in .gitleaks.toml.' -ForegroundColor Red
exit 1
