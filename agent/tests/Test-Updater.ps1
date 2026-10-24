#Requires -Version 5.1
<#
.SYNOPSIS
    End-to-end test of signed agent updates, without installing anything on this PC.

.DESCRIPTION
    Everything happens in a new folder in %TEMP% and is deleted afterwards (-Keep keeps it):
      1. Copies agent\ (without the big installer binaries) and creates a test signing key and an "attacker" key
         with infra\tools\New-OrbitAgentSigningKey.ps1 (DPAPI for the current user, test folder only).
      2. Builds and signs packages 0.1.9 and 9.9.9 with Publish-OrbitAgentUpdate.ps1 -NoUpload, and a signed
         rollback authorization for 0.1.9.
      3. Starts the real backend over HTTPS on 127.0.0.1 (backend\tests\agent_update_server.py) with its own
         test CA. The backend re-checks the PowerShell signatures while registering the packages.
      4. Runs agent\updater\updater.ps1 -VerifyOnly against it with fake Program Files / ProgramData folders:
         good package, wrong public key, wrong pinned CA, rollback, tampered zip, tampered manifest, ...
      5. Calls the updater's functions directly for the cases a server can't produce (zip slip, expired rollback).
    No scheduled task, service, certificate store, hosts file or Program Files change is made.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File agent\tests\Test-Updater.ps1
#>
[CmdletBinding()]
param(
    [string]$Python,
    [switch]$Keep
)

$ErrorActionPreference = 'Stop'
$Agent = Split-Path -Parent $PSScriptRoot
$Repo = Split-Path -Parent $Agent
$Tools = Join-Path $Repo 'infra\tools'
$Updater = Join-Path $Agent 'updater\updater.ps1'
if (-not $Python) { $Python = Join-Path $Repo 'backend\.venv\Scripts\python.exe' }
$Root = Join-Path $env:TEMP ('orbit-updater-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$Ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$script:Results = New-Object System.Collections.Generic.List[object]
$server = $null

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
    $color = if ($Ok) { 'Green' } else { 'Red' }
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $color
}

function Invoke-Ps([string]$File, [string[]]$ArgList) {
    # PS 5.1 turns a child's stderr into error records; with 'Stop' that would abort this script.
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $File @ArgList 2>&1 } finally { $ErrorActionPreference = $old }
    return [pscustomobject]@{ Code = $LASTEXITCODE; Out = (@($out | ForEach-Object { "$_" }) -join "`n") }
}

try {
    # ------------------------------------------------------------ 1. agent copy + keys
    $agentCopy = Join-Path $Root 'agent'
    New-Item -ItemType Directory -Path $agentCopy | Out-Null
    foreach ($sub in @('collectors', 'helper', 'updater', 'policy', 'zabbix', 'doctor')) { Copy-Item -LiteralPath (Join-Path $Agent $sub) -Destination $agentCopy -Recurse }
    New-Item -ItemType Directory -Path (Join-Path $agentCopy 'installer\bin') -Force | Out-Null
    foreach ($f in @('Install-Orbit.ps1', 'Install-Orbit.cmd', 'OrbitArp.ps1', 'Uninstall-Orbit.ps1')) { Copy-Item -LiteralPath (Join-Path $Agent "installer\$f") -Destination (Join-Path $agentCopy 'installer') }
    $realCa = Join-Path $Agent 'installer\bin\orbit-root-ca.crt'
    if (Test-Path -LiteralPath $realCa) { Copy-Item -LiteralPath $realCa -Destination (Join-Path $agentCopy 'installer\bin') }
    Copy-Item -LiteralPath (Join-Path $Agent 'VERSION') -Destination $agentCopy

    $pubPath = Join-Path $agentCopy 'installer\update-pubkey.txt'
    $r = Invoke-Ps (Join-Path $Tools 'New-OrbitAgentSigningKey.ps1') @('-SecretsDir', (Join-Path $Root 'secrets'), '-PublicKeyPath', $pubPath)
    Add-Result 'signing key created (DPAPI, test folder)' ($r.Code -eq 0 -and (Test-Path $pubPath)) ($r.Out -split "`n" | Select-Object -Last 1)
    $attackerPub = Join-Path $Root 'attacker-pub.txt'
    $r = Invoke-Ps (Join-Path $Tools 'New-OrbitAgentSigningKey.ps1') @('-SecretsDir', (Join-Path $Root 'secrets-attacker'), '-PublicKeyPath', $attackerPub)
    Add-Result 'second (attacker) key created' ($r.Code -eq 0)
    $r = Invoke-Ps (Join-Path $Tools 'New-OrbitAgentSigningKey.ps1') @('-SecretsDir', (Join-Path $Root 'secrets'), '-PublicKeyPath', $pubPath)
    Add-Result 'existing key is never overwritten without -Rotate' ($r.Code -ne 0 -and $r.Out -match 'already exists')

    # ------------------------------------------------------------ 2. packages
    $pkgRoot = Join-Path $Root 'packages'
    $common = @('-NoUpload', '-PackageRoot', $pkgRoot, '-SecretsDir', (Join-Path $Root 'secrets'), '-AgentDir', $agentCopy, '-SkipGitCheck')
    foreach ($v in @('0.1.9', '9.9.9')) {
        $r = Invoke-Ps (Join-Path $Tools 'Publish-OrbitAgentUpdate.ps1') ($common + @('-Version', $v, '-Notes', "Test $v"))
        $ok = $r.Code -eq 0 -and (Test-Path (Join-Path $pkgRoot "$v\manifest.sig")) -and (Test-Path (Join-Path $pkgRoot "$v\orbit-agent-$v.zip"))
        Add-Result "package $v built and signed" $ok $(if (-not $ok) { $r.Out })
    }
    $r = Invoke-Ps (Join-Path $Tools 'Publish-OrbitAgentUpdate.ps1') ($common + @('-Version', '9.9.9'))
    Add-Result 'a signed version is never rebuilt' ($r.Code -ne 0 -and $r.Out -match 'already built and signed')
    $r = Invoke-Ps (Join-Path $Tools 'Publish-OrbitAgentUpdate.ps1') ($common + @('-RollbackTo', '0.1.9', '-ValidDays', '3'))
    Add-Result 'rollback authorization for 0.1.9 signed' ($r.Code -eq 0 -and (Test-Path (Join-Path $pkgRoot '0.1.9\rollback.sig'))) $(if ($r.Code) { $r.Out })
    $m = Get-Content -Raw (Join-Path $pkgRoot '9.9.9\manifest.json') | ConvertFrom-Json
    $paths = @($m.files | ForEach-Object { $_.path })
    Add-Result 'manifest lists updater, installer, policy engine, key, VERSION; no tests/READMEs/binaries' (
        ($paths -contains 'updater/updater.ps1') -and ($paths -contains 'installer/Install-Orbit.ps1') -and
        ($paths -contains 'policy/Orbit-Policy.ps1') -and ($paths -contains 'policy/OrbitPolicy.Common.ps1') -and ($paths -contains 'collectors/policy.ps1') -and ($paths -contains 'collectors/usb.ps1') -and
        ($paths -contains 'installer/update-pubkey.txt') -and ($paths -contains 'VERSION') -and
        -not ($paths | Where-Object { $_ -match 'tests/|README|\.msi$|\.exe$|Push-OrbitInstall' })) ("$($paths.Count) files")
    Add-Result 'package carries the session relaunch (old helpers / tray icons restarted after the update)' (
        ($paths -contains 'updater/SessionRelaunch.ps1') -and ($paths -contains 'helper/OrbitSessionHelper.ps1'))
    Add-Result 'package: no VBScript (the tray app starts the helper), the Windows Security functions and orbit.antivirus' (
        -not ($paths | Where-Object { $_ -match '\.vbs$' }) -and ($paths -contains 'collectors/OrbitDefender.ps1') -and ($paths -contains 'collectors/antivirus.ps1'))
    Add-Result 'package (0.7.3): Orbit Doctor, its collector, the shared hosts and task code' (
        ($paths -contains 'doctor/Orbit-Doctor.ps1') -and ($paths -contains 'doctor/OrbitDoctor.Common.ps1') -and ($paths -contains 'collectors/doctor.ps1') -and
        ($paths -contains 'updater/OrbitHosts.ps1') -and ($paths -contains 'updater/OrbitTasks.ps1'))

    # ------------------------------------------------------------ 3. HTTPS backend
    $work = Join-Path $Root 'server'
    $out = Join-Path $Root 'server.out'; $err = Join-Path $Root 'server.err'
    $server = Start-Process -FilePath $Python -ArgumentList @('tests\agent_update_server.py', '--workdir', "`"$work`"", '--packages', "`"$pkgRoot`"") `
        -WorkingDirectory (Join-Path $Repo 'backend') -RedirectStandardOutput $out -RedirectStandardError $err -PassThru -WindowStyle Hidden
    $info = $null
    $deadline = (Get-Date).AddSeconds(90)
    while (-not $info -and (Get-Date) -lt $deadline -and -not $server.HasExited) {
        Start-Sleep -Milliseconds 500
        $line = Get-Content -LiteralPath $out -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($line) { $info = $line | ConvertFrom-Json }
    }
    if (-not $info) { throw "test server did not start: $(Get-Content -Raw $err -ErrorAction SilentlyContinue)" }
    $up = $false
    while (-not $up -and (Get-Date) -lt $deadline) {
        $c = New-Object Net.Sockets.TcpClient
        try { $c.Connect('127.0.0.1', [int]$info.port); $up = $true } catch { Start-Sleep -Milliseconds 300 } finally { $c.Dispose() }
    }
    Add-Result 'backend verified and registered the PowerShell-signed packages' $up "port $($info.port)"
    $base = "https://localhost:$($info.port)"

    # ------------------------------------------------------------ 4. updater runs
    $identities = @{}
    function New-FakeInstall([string]$Name, [string]$DeviceKey, [string]$Version, [string]$CaFile, [string]$PubFile, [string]$Pin) {
        $pf = Join-Path $Root "$Name\pf"; $pd = Join-Path $Root "$Name\pd"
        New-Item -ItemType Directory -Path $pf, $pd -Force | Out-Null
        [IO.File]::WriteAllText((Join-Path $pf 'version.txt'), $Version)
        if ($PubFile) { Copy-Item -LiteralPath $PubFile -Destination (Join-Path $pf 'update-pubkey.txt') }
        Copy-Item -LiteralPath $CaFile -Destination (Join-Path $pf 'orbit-root-ca.crt')
        if (-not $Pin) { $Pin = (New-Object Security.Cryptography.X509Certificates.X509Certificate2($CaFile)).Thumbprint }
        $inst = [ordered]@{ version = $Version; dashboard = $base; device_key = $DeviceKey; ca_thumbprint = $Pin }
        [IO.File]::WriteAllText((Join-Path $pd 'installed.json'), (ConvertTo-Json -InputObject $inst -Compress))
        if (-not $identities.ContainsKey($DeviceKey)) { $identities[$DeviceKey] = -join ((1..32) | ForEach-Object { '{0:x2}' -f (Get-Random -Maximum 256) }) }
        [IO.File]::WriteAllText((Join-Path $pd 'update-id.txt'), $identities[$DeviceKey])
        return [pscustomobject]@{ Pf = $pf; Pd = $pd }
    }
    function Invoke-Updater($Fake) {
        $r = Invoke-Ps $Updater @('-VerifyOnly', '-NoJitter', '-ProgramDir', $Fake.Pf, '-DataDir', $Fake.Pd)
        $log = Join-Path $Fake.Pd 'update.log'
        $text = if (Test-Path $log) { Get-Content -Raw $log } else { $r.Out }
        return [pscustomobject]@{ Code = $r.Code; Log = $text }
    }

    $a = New-FakeInstall 'a' $info.device_key '0.2.0' $info.ca $pubPath
    $r = Invoke-Updater $a
    Add-Result 'good package: downloaded, signature + hashes verified, staged' ($r.Code -eq 0 -and $r.Log -match 'verified 9\.9\.9') ($r.Log.Trim() -split "`n" | Select-Object -Last 1)
    $staged = Join-Path $a.Pd 'update\9.9.9'
    $okFiles = (Test-Path (Join-Path $staged 'installer\Install-Orbit.ps1')) -and ((Get-Content -Raw (Join-Path $staged 'VERSION')).Trim() -eq '9.9.9')
    $mf = @($m.files | Where-Object { $_.path -eq 'updater/updater.ps1' })[0]
    $okHash = (Get-FileHash (Join-Path $staged 'updater\updater.ps1') -Algorithm SHA256).Hash.ToLower() -eq $mf.sha256
    Add-Result 'staged files match the signed manifest' ($okFiles -and $okHash)
    Add-Result 'nothing installed with -VerifyOnly' (-not (Test-Path (Join-Path $a.Pf 'collectors')) -and ((Get-Content -Raw (Join-Path $a.Pf 'version.txt')).Trim() -eq '0.2.0'))
    $cached = Join-Path $a.Pd 'cache\9.9.9'
    Add-Result 'local cache (0.7.3): the verified package, manifest and signature stay in cache\<version> for Orbit Doctor' (
        (Test-Path (Join-Path $cached 'manifest.sig')) -and (Test-Path (Join-Path $cached 'manifest.json')) -and
        (Get-FileHash (Join-Path $cached 'orbit-agent-9.9.9.zip') -Algorithm SHA256).Hash -eq (Get-FileHash (Join-Path $pkgRoot '9.9.9\orbit-agent-9.9.9.zip') -Algorithm SHA256).Hash)

    $g = New-FakeInstall 'g' $info.device_key '9.9.9' $info.ca $pubPath
    $r = Invoke-Updater $g
    Add-Result 'up to date: nothing downloaded' ($r.Code -eq 0 -and $r.Log -match 'no update \(installed 9\.9\.9, up_to_date\)')

    $b = New-FakeInstall 'b' $info.device_key '0.2.0' $info.ca $attackerPub
    $r = Invoke-Updater $b
    Add-Result 'package signed with another key: REJECTED' ($r.Code -eq 1 -and $r.Log -match 'REJECTED 9\.9\.9: manifest signature') ($r.Log.Trim() -split "`n" | Select-Object -Last 1)
    Add-Result 'rejected package not kept on disk (not in the stage, not in the local cache)' (-not (Test-Path (Join-Path $b.Pd 'update\9.9.9')) -and -not (Test-Path (Join-Path $b.Pd 'cache\9.9.9')))

    $c = New-FakeInstall 'c' $info.device_key '0.2.0' $info.other_ca $pubPath
    $r = Invoke-Updater $c
    Add-Result 'server certificate not from the pinned CA: refused' ($r.Code -eq 1 -and $r.Log -match 'update check failed' -and $r.Log -match 'pinned Orbit root CA|certificate chain') ($r.Log.Trim() -split "`n" | Select-Object -Last 1)

    $c2 = New-FakeInstall 'c2' $info.device_key '0.2.0' $info.ca $pubPath ('AA' * 20)
    $r = Invoke-Updater $c2
    Add-Result 'pinned CA file changed after install: refused' ($r.Code -eq 1 -and $r.Log -match 'does not match installed.json')

    $h = New-FakeInstall 'h' $info.device_key '0.2.0' $info.ca $null
    $r = Invoke-Updater $h
    Add-Result 'no public key: auto-update off, nothing downloaded' ($r.Code -eq 0 -and $r.Log -match 'auto-update is off')

    $d = New-FakeInstall 'd' $info.rollback_device_key '0.2.0' $info.ca $pubPath
    $r = Invoke-Updater $d
    Add-Result 'rollback 0.2.0 -> 0.1.9 with a signed authorization' ($r.Code -eq 0 -and $r.Log -match '0\.2\.0 -> 0\.1\.9 \(rollback\)' -and $r.Log -match 'verified 0\.1\.9') ($r.Log.Trim() -split "`n" | Select-Object -Last 1)

    # Tampering on the server side (files changed after signing).
    $zip = Join-Path $pkgRoot '9.9.9\orbit-agent-9.9.9.zip'
    $orig = [IO.File]::ReadAllBytes($zip)
    $bad = [byte[]]$orig.Clone(); $bad[$bad.Length - 30] = $bad[$bad.Length - 30] -bxor 0xFF
    [IO.File]::WriteAllBytes($zip, $bad)
    $e = New-FakeInstall 'e' $info.device_key '0.2.0' $info.ca $pubPath
    $r = Invoke-Updater $e
    Add-Result 'zip changed after signing: REJECTED' ($r.Code -eq 1 -and $r.Log -match 'REJECTED 9\.9\.9: package SHA-256') ($r.Log.Trim() -split "`n" | Select-Object -Last 1)
    [IO.File]::WriteAllBytes($zip, $orig)

    $mfile = Join-Path $pkgRoot '9.9.9\manifest.json'
    $mOrig = [IO.File]::ReadAllBytes($mfile)
    [IO.File]::WriteAllText($mfile, ([Text.Encoding]::UTF8.GetString($mOrig) -replace 'Test 9\.9\.9', 'Test 9.9.8'))
    $f = New-FakeInstall 'f' $info.device_key '0.2.0' $info.ca $pubPath
    $r = Invoke-Updater $f
    Add-Result 'manifest changed after signing: REJECTED' ($r.Code -eq 1 -and $r.Log -match 'REJECTED 9\.9\.9: manifest signature')
    [IO.File]::WriteAllBytes($mfile, $mOrig)

    $f2 = New-FakeInstall 'f2' $info.device_key '0.2.0' $info.ca $pubPath
    [IO.File]::WriteAllText((Join-Path $f2.Pd 'update-id.txt'), ('ee' * 32))
    $r = Invoke-Updater $f2
    Add-Result 'another update identity for the same PC: refused by the server' ($r.Code -eq 1 -and $r.Log -match 'refused this PC')

    $row = & $Python -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute('select s.status, s.error from agent_update_status s join devices d on d.id=s.device_id where d.device_key=?', (sys.argv[2],)).fetchone())" $info.db $info.device_key
    Add-Result 'server received the rejection report' ("$row" -match "'rejected'") "$row"

    # ------------------------------------------------------------ 5. function-level checks
    $unit = @'
param($Updater, $Root, $PubPath, $PkgRoot)
$ErrorActionPreference = 'Stop'
. $Updater -DataDir (Join-Path $Root 'unit') -ProgramDir (Join-Path $Root 'unit')
Import-OrbitType -Name 'OrbitAgent.UpdateHttp' -Source $script:HelperSource
function T([string]$n, [scriptblock]$b, [string]$expect) {
    try { & $b; if ($expect) { "FAIL|$n|no error" } else { "PASS|$n|" } }
    catch { if ($expect -and $_.Exception.Message -match $expect) { "PASS|$n|$($_.Exception.Message)" } else { "FAIL|$n|$($_.Exception.Message)" } }
}
$now = [datetime]::UtcNow
$doc = [pscustomobject]@{ kind = 'rollback'; product = 'orbit-agent'; version = '0.1.9'; manifest_sha256 = 'ab'; issued_at = $now.AddDays(-5).ToString('o'); expires_at = $now.AddDays(-1).ToString('o') }
T 'expired rollback authorization is refused' { Test-OrbitRollback -Doc $doc -Version '0.1.9' -ManifestSha256 'ab' -NowUtc $now } 'expired'
$doc2 = [pscustomobject]@{ kind = 'rollback'; product = 'orbit-agent'; version = '0.1.8'; manifest_sha256 = 'ab'; issued_at = $now.ToString('o'); expires_at = $now.AddDays(1).ToString('o') }
T 'rollback authorization for another version is refused' { Test-OrbitRollback -Doc $doc2 -Version '0.1.9' -ManifestSha256 'ab' -NowUtc $now } 'another version'
$files = @([pscustomobject]@{ path = 'installer/Install-Orbit.ps1'; sha256 = ('a' * 64) }, [pscustomobject]@{ path = 'updater/updater.ps1'; sha256 = ('a' * 64) }, [pscustomobject]@{ path = 'VERSION'; sha256 = ('a' * 64) })
$good = [pscustomobject]@{ format = 1; product = 'orbit-agent'; version = '1.0.0'; package = 'orbit-agent-1.0.0.zip'; package_sha256 = ('b' * 64); min_installer_version = '0.2.0'; files = $files }
T 'valid manifest accepted' { [void](Test-OrbitManifest -Manifest $good -Version '1.0.0' -CurrentVersion '0.2.0') } ''
$slip = $good.PSObject.Copy(); $slip.files = @($files + [pscustomobject]@{ path = '../evil.ps1'; sha256 = ('a' * 64) })
T 'path with .. in the manifest is refused' { Test-OrbitManifest -Manifest $slip -Version '1.0.0' -CurrentVersion '0.2.0' } 'unsafe path'
$abs = $good.PSObject.Copy(); $abs.files = @($files + [pscustomobject]@{ path = 'C:/Windows/evil.ps1'; sha256 = ('a' * 64) })
T 'absolute path in the manifest is refused' { Test-OrbitManifest -Manifest $abs -Version '1.0.0' -CurrentVersion '0.2.0' } 'unsafe path'
T 'manifest for another version is refused' { Test-OrbitManifest -Manifest $good -Version '1.0.1' -CurrentVersion '0.2.0' } 'is for version'
$min = $good.PSObject.Copy(); $min.min_installer_version = '0.9.0'
T 'package needing a newer updater is refused' { Test-OrbitManifest -Manifest $min -Version '1.0.0' -CurrentVersion '0.2.0' } 'needs agent'
$noinst = $good.PSObject.Copy(); $noinst.files = @($files[1], $files[2])
T 'package without the installer is refused' { Test-OrbitManifest -Manifest $noinst -Version '1.0.0' -CurrentVersion '0.2.0' } 'misses'
# Zip with a file the manifest does not list, and a zip-slip entry.
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
function New-Zip([string]$Path, [string[]]$Names) {
    $fs = [IO.File]::Open($Path, 'Create'); $z = New-Object IO.Compression.ZipArchive($fs, [IO.Compression.ZipArchiveMode]::Create)
    foreach ($n in $Names) { $e = $z.CreateEntry($n); $s = $e.Open(); $s.WriteByte(65); $s.Dispose() }
    $z.Dispose(); $fs.Dispose()
}
$h = (Get-Sha256Hex ([byte[]](65)))
$map = @{ 'version' = [pscustomobject]@{ Path = 'VERSION'; Sha256 = $h } }
New-Zip (Join-Path $Root 'extra.zip') @('VERSION', 'extra.ps1')
T 'zip with a file outside the manifest is refused' { Expand-OrbitPackage -ZipPath (Join-Path $Root 'extra.zip') -Dest (Join-Path $Root 'x1') -FileMap $map } 'does not list'
New-Zip (Join-Path $Root 'slip.zip') @('VERSION', '../../evil.ps1')
T 'zip-slip entry is refused' { Expand-OrbitPackage -ZipPath (Join-Path $Root 'slip.zip') -Dest (Join-Path $Root 'x2') -FileMap $map } 'does not list|unsafe'
if (Test-Path (Join-Path $Root 'evil.ps1')) { 'FAIL|zip-slip wrote outside the folder|' } else { 'PASS|nothing written outside the staging folder|' }
$map2 = @{ 'version' = [pscustomobject]@{ Path = 'VERSION'; Sha256 = ('0' * 64) } }
New-Zip (Join-Path $Root 'hash.zip') @('VERSION')
T 'file hash mismatch is refused' { Expand-OrbitPackage -ZipPath (Join-Path $Root 'hash.zip') -Dest (Join-Path $Root 'x3') -FileMap $map2 } 'hash mismatch'
if ((Test-OrbitFileUrl '/api/agent/files/1.0.0/manifest.json' '1.0.0') -and -not (Test-OrbitFileUrl 'https://evil.example/x' '1.0.0') -and
    -not (Test-OrbitFileUrl '/api/agent/files/1.0.1/manifest.json' '1.0.0') -and -not (Test-OrbitFileUrl '/api/agent/files/1.0.0/..' '1.0.0') -and
    -not (Test-OrbitFileUrl '/api/agent/files/1.0.0/a/b' '1.0.0')) { 'PASS|only same-server package addresses are followed|' } else { 'FAIL|download address check|' }
$key = Read-OrbitPublicKey $PubPath
$mb = [IO.File]::ReadAllBytes((Join-Path $PkgRoot '9.9.9\manifest.json')); $sb = [IO.File]::ReadAllBytes((Join-Path $PkgRoot '9.9.9\manifest.sig'))
$mb2 = [byte[]]$mb.Clone(); $mb2[10] = $mb2[10] -bxor 1
if ((Test-OrbitSignature -Data $mb -SigBytes $sb -Key $key) -and -not (Test-OrbitSignature -Data $mb2 -SigBytes $sb -Key $key)) { 'PASS|signature check: valid accepted, one flipped bit refused|' } else { 'FAIL|signature check|' }
if ((Compare-OrbitVersion '0.10.0' '0.9.9') -eq 1 -and (Compare-OrbitVersion '1.0.0' '1.0.0') -eq 0) { 'PASS|version order (0.10.0 > 0.9.9)|' } else { 'FAIL|version order|' }

# ---- Zabbix watchdog: mock the restart (no real service is touched) ----
$script:WatchdogCalls = 0
function Restart-OrbitZabbixService { $script:WatchdogCalls++; return $true }
$nowW = [datetime]::UtcNow
$st = @{}
$r1 = Invoke-OrbitZabbixWatchdog -State $st -Stale $false -NowUtc $nowW
if ($r1 -eq 'off' -and $script:WatchdogCalls -eq 0) { 'PASS|watchdog: does nothing when the data is fresh|' } else { 'FAIL|watchdog: fresh data|' }
$r2 = Invoke-OrbitZabbixWatchdog -State $st -Stale $true -NowUtc $nowW
if ($r2 -eq 'restarted' -and $script:WatchdogCalls -eq 1 -and $st['zabbix_restart_at']) { 'PASS|watchdog: restarts the Zabbix agent when the data is stale|' } else { 'FAIL|watchdog: stale data restarts|' }
$r3 = Invoke-OrbitZabbixWatchdog -State $st -Stale $true -NowUtc $nowW.AddMinutes(10)
if ($r3 -eq 'throttled' -and $script:WatchdogCalls -eq 1) { 'PASS|watchdog: at most once an hour|' } else { 'FAIL|watchdog: throttle within the hour|' }
$r4 = Invoke-OrbitZabbixWatchdog -State $st -Stale $true -NowUtc $nowW.AddHours(2)
if ($r4 -eq 'restarted' -and $script:WatchdogCalls -eq 2) { 'PASS|watchdog: restarts again after an hour|' } else { 'FAIL|watchdog: restart after the hour|' }

# ---- Request 123: self-heal (mocked: no real service or process is touched) ----
$script:RemoteRestarts = 0
function Restart-OrbitRemoteService { $script:RemoteRestarts++; return $true }
$sh = @{}
$h1 = Invoke-OrbitHeal -State $sh -Parts @() -NowUtc $nowW
$h2 = Invoke-OrbitHeal -State $sh -Parts @('remote') -NowUtc $nowW
$h3 = Invoke-OrbitHeal -State $sh -Parts @('remote') -NowUtc $nowW.AddMinutes(20)
$h4 = Invoke-OrbitHeal -State $sh -Parts @('remote') -NowUtc $nowW.AddHours(2)
if ($h1 -eq 'off' -and $h2 -eq 'restarted' -and $h3 -eq 'throttled' -and $h4 -eq 'restarted' -and $script:RemoteRestarts -eq 2) { 'PASS|self-heal: restarts Orbit Remote when told, at most once an hour|' } else { "FAIL|self-heal: Orbit Remote restart|$h1 $h2 $h3 $h4 $($script:RemoteRestarts)" }
$script:WmiOk = $true; $script:WmiStops = 0
function Test-OrbitWmiResponds { return $script:WmiOk }
function Stop-OrbitWmiProvider { $script:WmiStops++; return 2 }
$sw = @{}
$w1 = Invoke-OrbitWmiCheck -State $sw -NowUtc $nowW
$script:WmiOk = $false
$w2 = Invoke-OrbitWmiCheck -State $sw -NowUtc $nowW
$w3 = Invoke-OrbitWmiCheck -State $sw -NowUtc $nowW.AddMinutes(30)
$w4 = Invoke-OrbitWmiCheck -State $sw -NowUtc $nowW.AddHours(2)
if ($w1 -eq 'ok' -and $w2 -eq 'stopped' -and $w3 -eq 'throttled' -and $w4 -eq 'stopped' -and $script:WmiStops -eq 2) { 'PASS|self-heal: a hung WMI provider is stopped, at most once an hour|' } else { "FAIL|self-heal: WMI reset|$w1 $w2 $w3 $w4 $($script:WmiStops)" }

# ---- agent 0.7.3: the local cache (the last 2 versions, verified again on every use) ----
$cache = Join-Path $Root 'unit\cache'
$rd = { param($v, $n) [IO.File]::ReadAllBytes((Join-Path $PkgRoot "$v\$n")) }
foreach ($old in @('1.0.0', '1.0.1')) { New-Item -ItemType Directory -Path (Join-Path $cache $old) -Force | Out-Null; (Get-Item (Join-Path $cache $old)).LastWriteTimeUtc = [datetime]::UtcNow.AddDays(-3) }
Save-OrbitReleaseCache -Version '0.1.9' -ManifestBytes (& $rd '0.1.9' 'manifest.json') -SigBytes (& $rd '0.1.9' 'manifest.sig') -ZipBytes (& $rd '0.1.9' 'orbit-agent-0.1.9.zip') -Keep @('1.0.0')
Save-OrbitReleaseCache -Version '9.9.9' -ManifestBytes (& $rd '9.9.9' 'manifest.json') -SigBytes (& $rd '9.9.9' 'manifest.sig') -ZipBytes (& $rd '9.9.9' 'orbit-agent-9.9.9.zip') -Keep @('0.1.9')
$left = @(Get-OrbitCachedVersions | Sort-Object)
$rel = Get-OrbitCachedRelease -Version '9.9.9' -Key $key
if (($left -join ',') -eq '0.1.9,9.9.9' -and $rel.FileMap.ContainsKey('updater/updater.ps1') -and -not (Test-Path (Join-Path $cache '1.0.0')) -and @(Get-ChildItem $cache -Directory | Where-Object { $_.Name -like '*.new-*' }).Count -eq 0) { 'PASS|cache: the last 2 versions are kept (the installed one and the new one), the rest removed; a kept one verifies|' } else { "FAIL|cache keep 2|$($left -join ',')" }
$z = Join-Path $cache '9.9.9\orbit-agent-9.9.9.zip'
$zb = [IO.File]::ReadAllBytes($z); $zb2 = [byte[]]$zb.Clone(); $zb2[50] = $zb2[50] -bxor 1; [IO.File]::WriteAllBytes($z, $zb2)
T 'cache: a cached package changed on disk is refused (signed SHA-256)' { [void](Get-OrbitCachedRelease -Version '9.9.9' -Key $key) } 'does not match the signed SHA-256'
[IO.File]::WriteAllBytes($z, $zb)
$m = Join-Path $cache '9.9.9\manifest.json'; $mb = [IO.File]::ReadAllBytes($m); $mb2 = [byte[]]$mb.Clone(); $mb2[20] = $mb2[20] -bxor 1; [IO.File]::WriteAllBytes($m, $mb2)
T 'cache: a cached manifest changed on disk is refused (signature)' { [void](Get-OrbitCachedRelease -Version '9.9.9' -Key $key) } 'not signed with the Orbit update key'
[IO.File]::WriteAllBytes($m, $mb)
T 'cache: a version that is not cached says so' { [void](Get-OrbitCachedRelease -Version '5.5.5' -Key $key) } 'no local copy'
# The installed version's copy is fetched once when missing (stand-in download from the signed test packages).
function Get-OrbitFile { param([string]$Path, [long]$MaxBytes, [int]$TimeoutSec = 60) return , ([byte[]][IO.File]::ReadAllBytes((Join-Path $PkgRoot (($Path -replace '^/api/agent/files/', '') -replace '/', '\')))) }
Remove-Item -LiteralPath (Join-Path $cache '9.9.9') -Recurse -Force
$stc = @{}
$c1 = Update-OrbitInstalledCache -State $stc -Version '9.9.9' -Key $key
$c2 = Update-OrbitInstalledCache -State $stc -Version '9.9.9' -Key $key
Remove-Item -LiteralPath (Join-Path $cache '9.9.9') -Recurse -Force
$c3 = Update-OrbitInstalledCache -State $stc -Version '9.9.9' -Key $key
if ($c1 -eq 'cached' -and $c2 -eq 'present' -and $c3 -eq 'throttled' -and $stc['cache_fill_at']) { 'PASS|cache: the installed version''s verified copy is fetched when missing, at most once a day|' } else { "FAIL|cache fill|$c1 $c2 $c3" }

# ---- agent 0.7.3: an install that goes on in its own task, or was cut off ----
$script:Reports = New-Object System.Collections.Generic.List[string]
function Send-OrbitReport { param([string]$Version, [string]$Target, [string]$Status, [string]$ErrorText) $script:Reports.Add("$Status $Target") }
$script:TaskRunning = $false
function Test-OrbitInstallTaskRunning { return $script:TaskRunning }
$ago = { param($m) [datetime]::UtcNow.AddMinutes(-$m).ToString('yyyy-MM-ddTHH:mm:ssZ') }
$st = @{ pending = [pscustomobject]@{ version = '1.2.3'; from = '1.2.2'; started_at = (& $ago 40) } }
$script:TaskRunning = $true
$p1 = Invoke-OrbitPendingSettle -State $st -Current '1.2.2'
$script:TaskRunning = $false
$p2 = Invoke-OrbitPendingSettle -State $st -Current '1.2.3'
if ($p1 -eq 'running' -and $p2 -eq 'settled' -and -not $st['pending'] -and ($script:Reports -join ';') -eq 'updated 1.2.3') { 'PASS|install task: while it runs the run is skipped; finished later -> reported as updated by the next run|' } else { "FAIL|pending finished|$p1 $p2 $($script:Reports -join ';')" }
$script:Reports.Clear()
# O75 #5b: a successful install is followed by exactly one extra check-in with the NEW version; a failed one is not.
$script:Calls = New-Object System.Collections.Generic.List[string]
function Invoke-OrbitCall { param([string]$Method, [string]$Path, [byte[]]$Body, [long]$MaxBytes = 1MB, [int]$TimeoutSec = 30) $script:Calls.Add("$Method $Path"); return [pscustomobject]@{ Error = $null; Status = 200 } }
function Get-OrbitCheckInExtras { return '&caps=x' }
function Send-OrbitReport { param([string]$Version, [string]$Target, [string]$Status, [string]$ErrorText) $script:Reports.Add("$Status $Target") }
$script:DeviceKey = 'KEY-1'
$st = @{ pending = [pscustomobject]@{ version = '1.2.3'; from = '1.2.2'; started_at = (& $ago 40) } }
[void](Invoke-OrbitPendingSettle -State $st -Current '1.2.3')
$st = @{ pending = [pscustomobject]@{ version = '1.2.3'; from = '1.2.2'; started_at = (& $ago 40) } }
[void](Invoke-OrbitPendingSettle -State $st -Current '1.2.2')
if ($script:Calls.Count -eq 1 -and $script:Calls[0] -eq 'GET /api/agent/update-check?device_key=KEY-1&version=1.2.3&caps=x') { 'PASS|after a successful install: one extra check-in with the new version (none after a failed one)|' } else { "FAIL|post-install check-in|$($script:Calls -join ' ; ')" }
Remove-Item function:Invoke-OrbitCall, function:Get-OrbitCheckInExtras
$script:Reports.Clear()
New-Item -ItemType Directory -Path (Join-Path $Root 'unit\doctor') -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $Root 'unit\doctor\Orbit-Doctor.ps1'), '#')
$st = @{ pending = [pscustomobject]@{ version = '1.2.3'; from = '1.2.2'; started_at = (& $ago 40) } }
$q1 = Invoke-OrbitPendingSettle -State $st -Current '1.2.2'
$q2 = Invoke-OrbitPendingSettle -State $st -Current '1.2.2'
if ($q1 -eq 'waiting_doctor' -and $q2 -eq 'waiting_doctor' -and $st['pending'] -and ($script:Reports -join ';') -eq 'failed 1.2.3' -and [string](ConvertTo-OrbitStateTable $st['pending'])['version'] -eq '1.2.3') { 'PASS|cut-off install: reported failed once, the marker stays for Orbit Doctor (no new install meanwhile)|' } else { "FAIL|pending doctor|$q1 $q2 $($script:Reports -join ';')" }
$st = @{ pending = [pscustomobject]@{ version = '1.2.3'; from = '1.2.2'; started_at = (& $ago 420); reported = $true } }
$q3 = Invoke-OrbitPendingSettle -State $st -Current '1.2.2'
Remove-Item -LiteralPath (Join-Path $Root 'unit\doctor') -Recurse -Force
$st2 = @{ pending = [pscustomobject]@{ version = '1.2.3'; from = '1.2.2'; started_at = (& $ago 40) } }
$q4 = Invoke-OrbitPendingSettle -State $st2 -Current '1.2.2'
if ($q3 -eq 'settled' -and -not $st['pending'] -and $q4 -eq 'settled' -and -not $st2['pending']) { 'PASS|cut-off install: dropped after 6 hours, or at once on a PC without Orbit Doctor|' } else { "FAIL|pending drop|$q3 $q4" }
$il = [IO.File]::Open((Join-Path $Root 'unit\install.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
try { $h1 = Test-OrbitInstallLockHeld } finally { $il.Dispose() }
if ($h1 -and -not (Test-OrbitInstallLockHeld)) { 'PASS|install.lock: seen while the installer holds it (no WMI needed)|' } else { 'FAIL|install.lock|' }
'@
    $unitFile = Join-Path $Root 'unit.ps1'
    [IO.File]::WriteAllText($unitFile, $unit, (New-Object Text.UTF8Encoding($true)))
    $r = Invoke-Ps $unitFile @($Updater, $Root, $pubPath, $pkgRoot)
    foreach ($l in ($r.Out -split "`n")) {
        $p = $l.Trim() -split '\|', 3
        if ($p.Count -eq 3 -and ($p[0] -eq 'PASS' -or $p[0] -eq 'FAIL')) { Add-Result $p[1] ($p[0] -eq 'PASS') $p[2] }
        elseif ($l.Trim()) { Write-Host "   $l" }
    }
    if ($r.Code -ne 0) { Add-Result 'function-level checks ran' $false $r.Out }
} catch {
    Add-Result 'test run' $false $_.Exception.Message
} finally {
    if ($server -and -not $server.HasExited) { try { Stop-Process -Id $server.Id -Force } catch { } }
    if (-not $Keep) { Start-Sleep -Milliseconds 500; Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue }
    else { Write-Host "Kept: $Root" }
}

$fail = @($script:Results | Where-Object { $_.Result -eq 'FAIL' }).Count
Write-Host ''
Write-Host ("Result: {0} passed, {1} failed" -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
