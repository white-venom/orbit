#Requires -Version 5.1
<#
.SYNOPSIS
    Scan the libraries and images Orbit ships for known security holes. Run it before every release (request 149b).

.DESCRIPTION
    1. Python:  pip-audit on backend/requirements.txt (pip-audit lives in its own venv, C:\Users\SUJEET\tools\pip-audit-venv,
                not in the backend venv; it also checks the libraries those pull in).
    2. Browser: npm audit --omit=dev --audit-level=high in frontend/ (the only package.json that ships).
    3. Images:  Trivy (portable, C:\Users\SUJEET\tools\trivy-<version>) on every image named in infra/docker-compose.yml
                (default tags) plus the base image of backend/Dockerfile. Only HIGH and CRITICAL with a fix available
                are counted. The first run downloads the Trivy database and the image layers (about 1.5 GB in the
                cache, a few minutes); -SkipImages leaves this step out. Needs internet. No Docker is needed on this PC.
    4. Config:  trivy config on infra/docker-compose.yml and backend/Dockerfile (HIGH/CRITICAL, shown for information;
                it does not change the exit code).
    Prints a short table by severity. Exit code: 0 = nothing to fix, 1 = a HIGH or CRITICAL finding with a fix available,
    2 = a tool is missing or a scan could not run (nothing is claimed for that part).
    Needs the tools; set them up once with -Install (pip-audit and Trivy, pinned versions, SHA-256 checked for Trivy).

.EXAMPLE
    .\Test-OrbitDependencies.ps1 -Install     # first time
    .\Test-OrbitDependencies.ps1              # everything
    .\Test-OrbitDependencies.ps1 -SkipImages  # libraries only (fast)
#>
[CmdletBinding()]
param(
    [string]$Repo,
    [switch]$SkipImages,
    [switch]$Install,
    [string]$TrivyVersion = '0.76.1',
    [string]$PipAuditVersion = '2.9.0'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
if (-not $Repo) { $Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }
$Tools = 'C:\Users\SUJEET\tools'
$PipAuditExe = Join-Path $Tools 'pip-audit-venv\Scripts\pip-audit.exe'
$TrivyExe = Join-Path $Tools "trivy-$TrivyVersion\trivy.exe"
$NodeDir = Join-Path $Tools 'node-v24.21.0-win-x64'
$Work = Join-Path $env:TEMP 'orbit-deps'
New-Item -ItemType Directory -Force -Path $Work | Out-Null

function Step([string]$m) { Write-Host "== $m" -ForegroundColor White }

if ($Install) {
    Step 'Install the scan tools'
    if (-not (Test-Path -LiteralPath $PipAuditExe)) {
        $py = (Get-Command python -ErrorAction SilentlyContinue)
        if (-not $py) { throw 'python is not on the PATH.' }
        & $py.Source -m venv (Join-Path $Tools 'pip-audit-venv')
        $ErrorActionPreference = 'Continue'
        & (Join-Path $Tools 'pip-audit-venv\Scripts\python.exe') -m pip install -q "pip-audit==$PipAuditVersion" 2>&1 | Out-Null
        $ErrorActionPreference = 'Stop'
        if (-not (Test-Path -LiteralPath $PipAuditExe)) { throw 'pip-audit did not install.' }
    }
    if (-not (Test-Path -LiteralPath $TrivyExe)) {
        $dir = Split-Path -Parent $TrivyExe
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        $base = "https://github.com/aquasecurity/trivy/releases/download/v$TrivyVersion/"
        $zipName = "trivy_${TrivyVersion}_windows-64bit.zip"
        $zip = Join-Path $dir 'trivy.zip'
        Invoke-WebRequest -Uri ($base + $zipName) -OutFile $zip -UseBasicParsing
        $sums = (Invoke-WebRequest -Uri ($base + "trivy_${TrivyVersion}_checksums.txt") -UseBasicParsing).Content
        $want = (($sums -split "`n" | Where-Object { $_ -match [regex]::Escape($zipName) } | Select-Object -First 1).Trim() -split '\s+')[0].ToLower()
        $have = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower()
        if (-not $want -or $want -ne $have) { Remove-Item -LiteralPath $zip -Force; throw "Trivy checksum does not match. Nothing installed." }
        Expand-Archive -LiteralPath $zip -DestinationPath $dir -Force
        Remove-Item -LiteralPath $zip -Force
    }
    Write-Host '   tools are in place'
}

# Result rows: Part, Critical, High, Fixable (HIGH/CRITICAL with a fix), Note
$rows = New-Object System.Collections.ArrayList
$detail = New-Object System.Collections.ArrayList
$script:Unchecked = $false
function Add-Row([string]$part, $crit, $high, $fixable, [string]$note) {
    [void]$rows.Add([pscustomobject]@{ Part = $part; Critical = $crit; High = $high; Fixable = $fixable; Note = $note })
}

# ---- 1. pip-audit
Step '1. Python libraries (pip-audit)'
if (-not (Test-Path -LiteralPath $PipAuditExe)) {
    Write-Host '   pip-audit is missing: run with -Install' -ForegroundColor Yellow
    Add-Row 'pip-audit backend' '-' '-' '-' 'NOT CHECKED (tool missing)'; $script:Unchecked = $true
} else {
    $out = Join-Path $Work 'pip-audit.json'
    $ErrorActionPreference = 'Continue'
    & $PipAuditExe -r (Join-Path $Repo 'backend\requirements.txt') -f json -o $out 2>&1 | Out-Null
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if (-not (Test-Path -LiteralPath $out) -or (Get-Item -LiteralPath $out).Length -eq 0) {
        Add-Row 'pip-audit backend' '-' '-' '-' "NOT CHECKED (pip-audit failed, code $code; internet needed)"; $script:Unchecked = $true
    } else {
        $j = Get-Content -LiteralPath $out -Raw | ConvertFrom-Json
        $vulnDeps = @($j.dependencies | Where-Object { @($_.vulns).Count -gt 0 })
        $n = 0; $fixable = 0
        foreach ($d in $vulnDeps) { foreach ($v in @($d.vulns)) {
            $n++
            $fv = @($v.fix_versions)
            # pip-audit gives no severity: every finding with a fix counts, so it is never missed.
            if ($fv.Count -gt 0) { $fixable++ }
            [void]$detail.Add("pip-audit: $($d.name) $($d.version) $($v.id) fix: $($fv -join ', ')")
        } }
        Add-Row 'pip-audit backend' '-' '-' $fixable "$n finding(s) (no severity given), $(@($j.dependencies).Count) libraries checked"
    }
}

# ---- 2. npm audit
Step '2. Browser libraries (npm audit, shipped part only)'
$fe = Join-Path $Repo 'frontend'
$npm = Join-Path $NodeDir 'npm.cmd'
if (-not (Test-Path -LiteralPath $npm)) { $c = Get-Command npm.cmd -ErrorAction SilentlyContinue; if ($c) { $npm = $c.Source } else { $npm = $null } }
if (-not $npm -or -not (Test-Path -LiteralPath (Join-Path $fe 'package-lock.json'))) {
    Add-Row 'npm audit frontend' '-' '-' '-' 'NOT CHECKED (npm or package-lock.json missing)'; $script:Unchecked = $true
} else {
    $out = Join-Path $Work 'npm-audit.json'
    Push-Location $fe
    try {
        $ErrorActionPreference = 'Continue'
        & $npm audit --omit=dev --audit-level=high --json 2>$null | Set-Content -LiteralPath $out -Encoding UTF8
        $ErrorActionPreference = 'Stop'
    } finally { Pop-Location }
    try {
        $j = Get-Content -LiteralPath $out -Raw | ConvertFrom-Json
        $m = $j.metadata.vulnerabilities
        $fixable = 0
        foreach ($p in $j.vulnerabilities.PSObject.Properties) {
            $v = $p.Value
            if ($v.severity -in @('high', 'critical')) {
                $fa = $v.fixAvailable
                if ($fa -ne $false) { $fixable++ }
                [void]$detail.Add("npm audit: $($v.name) $($v.severity) fix available: $fa")
            }
        }
        Add-Row 'npm audit frontend' $m.critical $m.high $fixable "low $($m.low), moderate $($m.moderate), $($j.metadata.dependencies.prod) prod libraries"
    } catch {
        Add-Row 'npm audit frontend' '-' '-' '-' 'NOT CHECKED (npm audit gave no result; internet needed)'; $script:Unchecked = $true
    }
}

# ---- 3 + 4. Trivy
function Get-ComposeImages {
    $names = New-Object System.Collections.ArrayList
    foreach ($line in (Get-Content -LiteralPath (Join-Path $Repo 'infra\docker-compose.yml'))) {
        if ($line -match '^\s*image:\s*(\S+)') {
            $v = $Matches[1]
            # ${NAME:-default} -> default
            $v = [regex]::Replace($v, '\$\{[A-Za-z_0-9]+:-([^}]*)\}', '$1')
            if ($v -match '^orbit-backend:') { continue }   # built from backend/Dockerfile: its base image is added below
            if ($names -notcontains $v) { [void]$names.Add($v) }
        }
    }
    $df = Join-Path $Repo 'backend\Dockerfile'
    if (Test-Path -LiteralPath $df) {
        foreach ($line in (Get-Content -LiteralPath $df)) {
            if ($line -match '^\s*FROM\s+(\S+)') { if ($names -notcontains $Matches[1]) { [void]$names.Add($Matches[1]) } }
        }
    }
    return @($names)
}

if ($SkipImages) {
    Add-Row 'trivy images' '-' '-' '-' 'skipped (-SkipImages)'
} elseif (-not (Test-Path -LiteralPath $TrivyExe)) {
    Write-Host '   Trivy is missing: run with -Install' -ForegroundColor Yellow
    Add-Row 'trivy images' '-' '-' '-' 'NOT CHECKED (tool missing)'; $script:Unchecked = $true
} else {
    Step '3. Container images (Trivy, HIGH and CRITICAL with a fix)'
    if (-not $env:TRIVY_CACHE_DIR) { $env:TRIVY_CACHE_DIR = Join-Path $Tools 'trivy-cache' }
    foreach ($img in (Get-ComposeImages)) {
        Write-Host "   $img"
        $out = Join-Path $Work ('trivy-' + ($img -replace '[^A-Za-z0-9.-]', '_') + '.json')
        if (Test-Path -LiteralPath $out) { Remove-Item -LiteralPath $out -Force }
        $ErrorActionPreference = 'Continue'
        & $TrivyExe image --quiet --severity HIGH,CRITICAL --ignore-unfixed --format json -o $out $img 2>&1 | Out-Null
        $code = $LASTEXITCODE
        $ErrorActionPreference = 'Stop'
        if ($code -ne 0 -or -not (Test-Path -LiteralPath $out)) {
            Add-Row "image $img" '-' '-' '-' "NOT CHECKED (trivy failed, code $code; often a registry pull-rate limit: try again later)"; $script:Unchecked = $true
            continue
        }
        $j = Get-Content -LiteralPath $out -Raw | ConvertFrom-Json
        $crit = 0; $high = 0; $seen = @{}
        if ($j.PSObject.Properties.Name -contains 'Results') {
            foreach ($r in @($j.Results)) {
                if (-not ($r.PSObject.Properties.Name -contains 'Vulnerabilities')) { continue }
                foreach ($v in @($r.Vulnerabilities)) {
                    # the same hole can show up in several files of one image: count it once
                    $key = "$($v.VulnerabilityID)|$($v.PkgName)|$($v.InstalledVersion)"
                    if ($seen.ContainsKey($key)) { continue }
                    $seen[$key] = $true
                    if ($v.Severity -eq 'CRITICAL') { $crit++ } else { $high++ }
                    $fix = (([string]$v.FixedVersion) -split ',')[0].Trim()
                    $row = "trivy $img : $($v.VulnerabilityID) $($v.Severity) $($v.PkgName) $($v.InstalledVersion) -> $fix"
                    # CRITICAL lines go first so the short list shows them
                    if ($v.Severity -eq 'CRITICAL') { $detail.Insert(0, $row) } else { [void]$detail.Add($row) }
                }
            }
        }
        Add-Row "image $img" $crit $high ($crit + $high) ''
    }
    Step '4. Compose and Dockerfile settings (Trivy config, for information)'
    $cfgOut = Join-Path $Work 'trivy-config.json'
    if (Test-Path -LiteralPath $cfgOut) { Remove-Item -LiteralPath $cfgOut -Force }
    $cfgDir = Join-Path $Work 'cfg'
    if (Test-Path -LiteralPath $cfgDir) { Remove-Item -LiteralPath $cfgDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $cfgDir | Out-Null
    Copy-Item -LiteralPath (Join-Path $Repo 'infra\docker-compose.yml') -Destination $cfgDir
    Copy-Item -LiteralPath (Join-Path $Repo 'backend\Dockerfile') -Destination $cfgDir
    $ErrorActionPreference = 'Continue'
    & $TrivyExe config --quiet --severity HIGH,CRITICAL --format json -o $cfgOut $cfgDir 2>&1 | Out-Null
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($code -eq 0 -and (Test-Path -LiteralPath $cfgOut)) {
        $j = Get-Content -LiteralPath $cfgOut -Raw | ConvertFrom-Json
        $crit = 0; $high = 0
        if ($j.PSObject.Properties.Name -contains 'Results') {
            foreach ($r in @($j.Results)) {
                if (-not ($r.PSObject.Properties.Name -contains 'Misconfigurations')) { continue }
                foreach ($v in @($r.Misconfigurations)) {
                    if ($v.Severity -eq 'CRITICAL') { $crit++ } else { $high++ }
                    [void]$detail.Add("trivy config $($r.Target) : $($v.ID) $($v.Severity) $($v.Title)")
                }
            }
        }
        Add-Row 'trivy config (info)' $crit $high 0 'not counted for the exit code'
    } else {
        Add-Row 'trivy config (info)' '-' '-' '-' "NOT CHECKED (trivy failed, code $code)"
    }
}

Write-Host ''
$rows | Format-Table Part, Critical, High, Fixable, Note -AutoSize -Wrap | Out-String -Width 200 | Write-Host
if ($detail.Count -gt 0) {
    Write-Host 'Details:'
    $detail | Select-Object -First 40 | ForEach-Object { Write-Host "  $_" }
    if ($detail.Count -gt 40) { Write-Host "  ... and $($detail.Count - 40) more (JSON files in $Work)" }
}

$gate = 0
foreach ($r in $rows) { if ($r.Part -notmatch '\(info\)$' -and $r.Fixable -is [int] -and $r.Fixable -gt 0) { $gate += $r.Fixable } }
if ($gate -gt 0) {
    Write-Host "Orbit dependency scan: $gate HIGH/CRITICAL finding(s) with a fix available. Fix them before the release." -ForegroundColor Red
    exit 1
}
if ($script:Unchecked) {
    Write-Host 'Orbit dependency scan: nothing to fix in what was checked, but some parts were NOT checked (see the table).' -ForegroundColor Yellow
    exit 2
}
Write-Host 'Orbit dependency scan: nothing to fix.' -ForegroundColor Green
exit 0
