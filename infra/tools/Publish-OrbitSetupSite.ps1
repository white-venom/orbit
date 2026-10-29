#Requires -Version 5.1
<#
.SYNOPSIS
    Publishes the public Orbit Setup download page (web\setup-site\ + the newest Orbit-Setup.exe) on Vercel.

.DESCRIPTION
    Operator, no admin. The page is public on purpose: Orbit Setup holds no secrets and does nothing without the
    office network and an install code from IT (docs\project\DECISIONS.md, 2026-09-30).

      1. Picks the newest Downloads\Orbit-Setup-<version>.exe (built by New-OrbitSetupExe.ps1), or -SetupExe.
      2. Copies index.html (version, size and SHA-256 filled in), style.css, the fonts folder, vercel.json and the
         EXE as Orbit-Setup.exe into a temp folder named after the project (orbit-setup). Also Orbit Linux Setup
         (agent\linux\orbit-linux-setup.py) with the Orbit root CA filled in (agent\installer\bin\orbit-root-ca.crt,
         the same CA the EXE has built in; the certificate only, it is public). The page's Linux command and the
         script's SHA-256 on the page are filled in too. The script holds no Zabbix key: it downloads the Linux
         agent from the Orbit server in the office after the questions, like the EXE.
      3. Stops with a clear message when the Vercel CLI is not logged in (run "vercel login" once).
      4. Links the folder to the Vercel project "orbit-setup" (created on the first run) and runs
         vercel deploy --prod --yes.
      5. Points the short, easy address (-Alias, default https://orbitsetup.vercel.app) at the new deployment and
         checks that the EXE downloads from it with the same SHA-256.

    Share the short address. The project's own address (https://orbit-setup-taupe.vercel.app) keeps working.
    The long per-deployment address may ask for a Vercel login (Vercel's deployment protection).

.PARAMETER SetupExe
    The Orbit Setup program to publish. Default: the newest Orbit-Setup-<version>.exe in your Downloads folder.
.PARAMETER Project
    Vercel project name, and the first part of the address. Default: orbit-setup.
.PARAMETER Scope
    Vercel team (slug) when the project should not live in your personal account.
.PARAMETER Alias
    The short address to share (a free <name>.vercel.app). Default: orbitsetup.vercel.app. Empty: no alias.
.PARAMETER SiteUrl
    The page's public address, used in the Linux command on the page (curl -fsSLO <SiteUrl>/orbit-linux-setup.py).
    Default: https://<Alias>, else https://<Project>.vercel.app.
.PARAMETER StageOnly
    Only prepare the folder and print where it is (no Vercel call). For checking the page locally.

.EXAMPLE
    .\infra\tools\Publish-OrbitSetupSite.ps1
.EXAMPLE
    .\infra\tools\Publish-OrbitSetupSite.ps1 -StageOnly
#>
[CmdletBinding()]
param(
    [string]$SetupExe,
    [ValidatePattern('^[a-z0-9]([a-z0-9-]{0,98}[a-z0-9])?$')][string]$Project = 'orbit-setup',
    [string]$Scope,
    [ValidatePattern('^$|^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.vercel\.app$')][string]$Alias = 'orbitsetup.vercel.app',
    [ValidatePattern('^$|^https://[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$')][string]$SiteUrl,
    [switch]$StageOnly
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. (Join-Path $PSScriptRoot 'OrbitSigning.Common.ps1')
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Site = Join-Path $Repo 'web\setup-site'

# ---------------------------------------------------------------- the program to publish
if (-not $SetupExe) {
    # The same folder New-OrbitSetupExe.ps1 builds into (Downloads\ORBIT_MAIN\builds, else Downloads).
    $dl = Join-Path $env:USERPROFILE 'Downloads\ORBIT_MAIN\builds'
    if (-not (Test-Path -LiteralPath $dl)) { $dl = Join-Path $env:USERPROFILE 'Downloads' }
    $best = $null; $bestV = $null
    foreach ($f in @(Get-ChildItem -LiteralPath $dl -Filter 'Orbit-Setup-*.exe' -File -ErrorAction SilentlyContinue)) {
        $m = [regex]::Match($f.Name, '^Orbit-Setup-(\d{1,4}\.\d{1,4}\.\d{1,6})\.exe$')
        if (-not $m.Success) { continue }
        $v = [version]$m.Groups[1].Value
        if (-not $bestV -or $v -gt $bestV) { $best = $f.FullName; $bestV = $v }
    }
    if (-not $best) { throw "No Orbit-Setup-<version>.exe in $dl. Build it first: .\infra\tools\New-OrbitSetupExe.ps1" }
    $SetupExe = $best
}
if (-not (Test-Path -LiteralPath $SetupExe)) { throw "Not found: $SetupExe" }
$vi = (Get-Item -LiteralPath $SetupExe).VersionInfo
if ($vi.ProductName -ne 'Orbit' -or $vi.FileDescription -notmatch 'Orbit Setup') { throw "$SetupExe is not an Orbit Setup program (product '$($vi.ProductName)', '$($vi.FileDescription)')." }
$version = ($vi.FileVersion -replace '\.0$', '')
if ($version -notmatch '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { throw "$SetupExe has an unexpected version '$($vi.FileVersion)'." }
# Only the exact file New-OrbitSetupExe.ps1 built, with this repo's root CA and update keys (security review B11).
$facts = Assert-OrbitSetupExe (Resolve-Path -LiteralPath $SetupExe).Path (Join-Path $Repo 'agent')
$bytes = (Get-Item -LiteralPath $SetupExe).Length
$sha = $facts.Sha256
$size = if ($bytes -lt 1MB) { '{0:N0} KB' -f [math]::Ceiling($bytes / 1KB) } else { '{0:N1} MB' -f ($bytes / 1MB) }
Write-Host "Publishing Orbit Setup $version ($size, SHA-256 $sha)"

# Orbit Linux Setup with the same Orbit root CA as the EXE (the certificate only).
$linux = Get-OrbitLinuxSetupScript (Join-Path $Repo 'agent\linux\orbit-linux-setup.py') (Join-Path $Repo 'agent\installer\bin\orbit-root-ca.crt')
if (@($facts.RootCa).Count -ne 1 -or $facts.RootCa[0] -ne $linux.CaThumbprint) {
    throw "Orbit Linux Setup would pin another root CA ($($linux.CaThumbprint)) than the EXE ($(@($facts.RootCa) -join ', '))."
}
if ($linux.Text -match '-----BEGIN [A-Z ]*PRIVATE KEY-----' -or $linux.Text -cmatch '(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])') {
    throw 'Orbit Linux Setup holds something that looks like a key; it must hold only the public root CA.'
}
if (-not $SiteUrl) {
    if ($Alias) { $SiteUrl = "https://$Alias" }
    else { $SiteUrl = "https://$Project.vercel.app"; Write-Warning "No -Alias: the page's Linux command uses $SiteUrl (give -SiteUrl when the address differs)." }
}
Write-Host "Orbit Linux Setup: SHA-256 $($linux.Sha256); the page's command downloads it from $SiteUrl"

# ---------------------------------------------------------------- stage the site
# A fresh folder each run: a leftover one (an earlier publish that was stopped, a re-used process id) is never in the
# way. Signing 0.7.8 on 29 Oct 2026 stopped here when a leftover folder of the same process id could not be removed.
Get-ChildItem -LiteralPath $env:TEMP -Directory -Filter 'orbit-setup-publish-*' -ErrorAction SilentlyContinue |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddHours(-1) } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
$stageRoot = Join-Path $env:TEMP ("orbit-setup-publish-$PID-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
$stage = Join-Path $stageRoot $Project   # the folder name is the Vercel project name on the first deploy
New-Item -ItemType Directory -Path $stage -Force | Out-Null
$html = [IO.File]::ReadAllText((Join-Path $Site 'index.html'))
$html = $html.Replace('{{VERSION}}', $version).Replace('{{SIZE}}', $size).Replace('{{SHA256}}', $sha)
$html = $html.Replace('{{LINUX_SHA256}}', $linux.Sha256).Replace('{{SITE_URL}}', $SiteUrl)
if ($html -match '\{\{[A-Z0-9_]+\}\}') { throw "index.html has a placeholder that this script does not fill: $($Matches[0])" }
[IO.File]::WriteAllText((Join-Path $stage 'index.html'), $html, (New-Object Text.UTF8Encoding($false)))
[IO.File]::WriteAllBytes((Join-Path $stage 'orbit-linux-setup.py'), $linux.Bytes)
Copy-Item -LiteralPath (Join-Path $Site 'style.css') -Destination $stage
Copy-Item -LiteralPath (Join-Path $Site 'fonts') -Destination $stage -Recurse   # self-hosted fonts + their licences
Copy-Item -LiteralPath (Join-Path $Site 'vercel.json') -Destination $stage
Copy-Item -LiteralPath $SetupExe -Destination (Join-Path $stage 'Orbit-Setup.exe')

if ($StageOnly) {
    Write-Host "Staged in $stage (nothing published). Open index.html there to check the page." -ForegroundColor Green
    return
}

# ---------------------------------------------------------------- Vercel CLI
$vercel = $null
$cmd = Get-Command 'vercel.cmd' -ErrorAction SilentlyContinue
if ($cmd) { $vercel = $cmd.Source }
elseif (Test-Path -LiteralPath 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64\vercel.cmd') { $vercel = 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64\vercel.cmd' }
if (-not $vercel) { throw 'The Vercel CLI (vercel.cmd) was not found. It lives in C:\Users\SUJEET\tools\node-v24.21.0-win-x64; add that folder to PATH.' }
$nodeDir = Split-Path -Parent $vercel

function Invoke-Vercel([string[]]$VcArgs, [int]$TimeoutSec = 600) {
    # Separate stdout/stderr (the CLI prints progress on stderr), no console input, a time limit.
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = $vercel
    $psi.Arguments = ($VcArgs | ForEach-Object { if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ } }) -join ' '
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.RedirectStandardInput = $true
    $psi.WorkingDirectory = $stage
    $psi.EnvironmentVariables['PATH'] = $nodeDir + ';' + $psi.EnvironmentVariables['PATH']
    $psi.EnvironmentVariables['VERCEL_TELEMETRY_DISABLED'] = '1'
    $p = [Diagnostics.Process]::Start($psi)
    $p.StandardInput.Close()
    $outTask = $p.StandardOutput.ReadToEndAsync()
    $errTask = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($TimeoutSec * 1000)) { try { $p.Kill() } catch { }; throw "vercel $($VcArgs[0]) did not finish in $TimeoutSec s." }
    $p.WaitForExit()
    return [pscustomobject]@{ Code = $p.ExitCode; Out = $outTask.Result; Err = $errTask.Result }
}

$scopeArgs = @(); if ($Scope) { $scopeArgs = @('--scope', $Scope) }
$who = Invoke-Vercel (@('whoami') + $scopeArgs) 150   # Vercel sometimes needs over a minute (29 Oct 2026: 60 s ran out)
if ($who.Code -ne 0 -or ($who.Out + $who.Err) -match 'No existing credentials|not logged in|Please run .vercel login') {
    throw ("Vercel is not logged in on this PC.`n" +
        "Run this once in a normal PowerShell window (it opens the browser to sign in):`n" +
        "    `$env:Path = `"$nodeDir;`" + `$env:Path; vercel login`n" +
        "then run this script again.")
}
Write-Host "Vercel account: $((($who.Out -split "`n") | Where-Object { $_.Trim() } | Select-Object -Last 1).Trim())"

# Link to the existing project; on the very first run it doesn't exist yet and the deploy creates it
# (named after the folder: $Project).
$link = Invoke-Vercel (@('link', '--yes', '--project', $Project) + $scopeArgs) 120
if ($link.Code -eq 0) { Write-Host "Linked to the Vercel project $Project" }
else { Write-Host "Project $Project not linked yet (first publish?); the deploy creates it." }

$dep = Invoke-Vercel (@('deploy', '--prod', '--yes') + $scopeArgs) 900
$all = $dep.Out + "`n" + $dep.Err
if ($dep.Code -ne 0) {
    Write-Host $dep.Err
    throw "vercel deploy failed (exit $($dep.Code))."
}
$urls = @([regex]::Matches($all, 'https://[a-z0-9.-]+\.vercel\.app') | ForEach-Object { $_.Value } | Select-Object -Unique)
$aliased = @([regex]::Matches($dep.Err, '(?im)^\s*.*Aliased:\s*(https://\S+?)(\s|$)') | ForEach-Object { $_.Groups[1].Value })
$short = @($aliased + $urls | Where-Object { $_ -match "^https://$([regex]::Escape($Project))(-[a-z0-9-]+)?\.vercel\.app$" } | Sort-Object Length) | Select-Object -First 1
if (-not $short) { $short = @($urls | Sort-Object Length) | Select-Object -First 1 }
if (-not $short) { Write-Host $all; throw 'Deployed, but no address was found in the Vercel output. Check the project on vercel.com.' }

# The short address to share is a PROJECT domain: it follows every production deploy by itself and stays public.
# (A per-deployment alias, "vercel alias set", falls under Vercel's Deployment Protection and asks for a Vercel
# login: found on 5 Oct 2026.) Added once; later runs find it in place.
if ($Alias) {
    $dom = Invoke-Vercel (@('domains', 'add', $Alias, $Project) + $scopeArgs) 120
    $domText = ($dom.Out + ' ' + $dom.Err)
    if ($dom.Code -eq 0 -or $domText -match '(?i)already (exists|assigned|in use by (this|your) project)') { $short = "https://$Alias" }
    else { Write-Host "Could not add https://$Alias to the project $Project (name taken?): $($dom.Err.Trim())" -ForegroundColor Yellow }
}

# Check the download from the published address.
$check = 'not checked'
try {
    $tmp = Join-Path $stageRoot 'downloaded.exe'
    $resp = Invoke-WebRequest -Uri "$short/Orbit-Setup.exe" -OutFile $tmp -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 120 -PassThru -ErrorAction SilentlyContinue
    $loc = if ($resp -and $resp.Headers['Location']) { [string]$resp.Headers['Location'] } else { '' }
    if ($resp -and [int]$resp.StatusCode -ge 300 -and [int]$resp.StatusCode -lt 400) {
        $check = if ($loc -match 'vercel\.com/sso') { "WARNING: $short asks for a Vercel login (Deployment Protection): it must be a project domain (vercel domains add $Alias $Project), not a deployment alias." }
                 else { "WARNING: $short/Orbit-Setup.exe redirects to $loc" }
    } else {
        $got = (Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash.ToLowerInvariant()
        $check = if ($got -eq $sha) { 'the download matches (SHA-256)' } else { "WARNING: the download has SHA-256 $got, not $sha" }
    }
} catch {
    $check = "WARNING: could not download $short/Orbit-Setup.exe ($($_.Exception.Message)). If it asks for a Vercel login, turn off Deployment Protection for production in the project settings."
}
# The Linux setup script from the address the page's command uses: same SHA-256, served as plain text.
$checkLinux = 'not checked'
try {
    $tmpPy = Join-Path $stageRoot 'downloaded.py'
    $resp = Invoke-WebRequest -Uri "$SiteUrl/orbit-linux-setup.py" -OutFile $tmpPy -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 60 -PassThru -ErrorAction SilentlyContinue
    $got = (Get-FileHash -LiteralPath $tmpPy -Algorithm SHA256).Hash.ToLowerInvariant()
    $ctype = if ($resp) { [string]$resp.Headers['Content-Type'] } else { '' }
    $checkLinux = if ($got -ne $linux.Sha256) { "WARNING: $SiteUrl/orbit-linux-setup.py has SHA-256 $got, not $($linux.Sha256)" }
                  elseif ($ctype -notmatch '^text/plain') { "WARNING: $SiteUrl/orbit-linux-setup.py is served as '$ctype', not text/plain" }
                  else { 'the download matches (SHA-256), text/plain' }
} catch {
    $checkLinux = "WARNING: could not download $SiteUrl/orbit-linux-setup.py ($($_.Exception.Message))."
}
Remove-Item -LiteralPath $stageRoot -Recurse -Force -ErrorAction SilentlyContinue

Write-Host ''
Write-Host "Published Orbit Setup $version" -ForegroundColor Green
Write-Host "Share this link: $short" -ForegroundColor Green
Write-Host "Check: $check"
Write-Host "Check (Linux setup script): $checkLinux"
