#Requires -Version 5.1
<#
.SYNOPSIS
    Offline test for the Orbit Signer (infra/host/signer, request 138), against a fake Orbit API on 127.0.0.1
    (fake_signer_server.py), a fake git and stub release scripts. Registers no task, calls no real server, touches
    no real secrets: everything lives in a temp folder that is deleted at the end.

    Checks: pairing writes DPAPI files (no clear token) and copies the signer; a wrong code is refused; RSA-OAEP
    SHA-256 interop with a WebCrypto ciphertext made by node; the job pipeline's step order with the stub scripts;
    a wrong passphrase is reported as "Wrong passphrase" and stops before upload; a version mismatch stops at
    "prepare"; the passphrase, its ciphertext and the token are in no log; -Uninstall removes the files.
#>
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$signerDir = Join-Path (Split-Path -Parent $here) 'signer'
$repo = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $here))

$fail = 0
function Check([string]$Name, [bool]$Ok, [string]$Detail = '') {
    if ($Ok) { Write-Host "  ok    $Name" -ForegroundColor Green }
    else { Write-Host "  FAIL  $Name $Detail" -ForegroundColor Red; $script:fail++ }
}

Write-Host 'Parse'
foreach ($f in Get-ChildItem (Join-Path $signerDir '*.ps1')) {
    $errs = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$null, [ref]$errs)
    Check "$($f.Name) parses" (-not ($errs -and $errs.Count)) (($errs | ForEach-Object { $_.Message }) -join '; ')
}

$python = Join-Path $repo 'backend\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { $python = (Get-Command python -ErrorAction Stop).Source }
$node = Get-Command node -ErrorAction SilentlyContinue
$nodeExe = if ($node) { $node.Source } else { 'C:\Users\SUJEET\tools\node-v24.21.0-win-x64\node.exe' }
if (-not (Test-Path -LiteralPath $nodeExe)) { throw "node.exe not found ($nodeExe): needed for the WebCrypto interop check." }

$T = Join-Path $env:TEMP ('orbit-signer-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$secrets = Join-Path $T 'secrets'; $install = Join-Path $T 'install'; $logs = Join-Path $install 'logs'
$srv = Join-Path $T 'server'; $gitState = Join-Path $T 'git'; $source = Join-Path $T 'source'; $release = Join-Path $T 'release'
$out = Join-Path $T 'out'; $setupOut = Join-Path $T 'setup'
New-Item -ItemType Directory -Path $secrets, $srv, $gitState, $out, $setupOut -Force | Out-Null

$listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
$listener.Start(); $port = $listener.LocalEndpoint.Port; $listener.Stop()
$server = "http://127.0.0.1:$port"
$proc = Start-Process -FilePath $python -ArgumentList @((Join-Path $here 'fake_signer_server.py'), '--port', $port, '--dir', $srv) -PassThru -WindowStyle Hidden
$PASS = 'Orbit pass ü 1 – strong'
$TOKEN = 'fake-signer-token-' + ('x' * 40)

function Requests { @(Get-Content (Join-Path $srv 'requests.jsonl') -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { $_ | ConvertFrom-Json }) }
function Encrypt([string]$Text, $Key) {
    $js = Join-Path $T 'encrypt.mjs'
    if (-not (Test-Path -LiteralPath $js)) {
        [IO.File]::WriteAllText($js, @'
// The same as the dashboard (frontend/src/lib/signing.ts): RSA-OAEP with SHA-256 over the UTF-8 bytes.
const [n, e, textB64] = process.argv.slice(2)
const b64url = (s) => Buffer.from(s, 'base64').toString('base64url')
const key = await globalThis.crypto.subtle.importKey('jwk', { kty: 'RSA', n: b64url(n), e: b64url(e), alg: 'RSA-OAEP-256', ext: true },
  { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt'])
const ct = await globalThis.crypto.subtle.encrypt({ name: 'RSA-OAEP' }, key, Buffer.from(textB64.slice(4), 'base64'))
console.log(Buffer.from(ct).toString('base64'))
'@)
    }
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Text))
    # "b64:" first: Windows PowerShell drops an empty argument.
    $r = & $nodeExe $js $Key.N $Key.E "b64:$b64"
    if ($LASTEXITCODE -ne 0) { throw 'node encrypt failed' }
    return ([string]$r).Trim()
}
function Plain([Security.SecureString]$S) {
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($S)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}
function Run-Signer {
    $env:ORBIT_FAKE_GIT_DIR = $gitState
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $install 'Orbit-Signer.ps1') `
        -SecretsDir $secrets -LogDir $logs -Once -HeartbeatSeconds 0 | Out-Null
}

try {
    for ($i = 0; $i -lt 50 -and -not (Test-Path (Join-Path $srv 'ready')); $i++) { Start-Sleep -Milliseconds 200 }
    if (-not (Test-Path (Join-Path $srv 'ready'))) { throw 'The fake server did not start.' }

    # ------------------------------------------------------------------ pairing
    Write-Host 'Pairing'
    $inst = Join-Path $signerDir 'Install-OrbitSigner.ps1'
    $badOk = $false
    try { & $inst -PairCode 'WRONG-CODE' -Server $server -SecretsDir $secrets -InstallDir $install -NoTask -SourceRepo $source -ReleaseDir $release *> $null }
    catch { $badOk = $_.Exception.Message -match 'Pairing failed: This pairing code is wrong' }
    Check 'a wrong code is refused with the server''s reason' $badOk
    Check 'nothing is saved after a refused pairing' (@(Get-ChildItem $secrets).Count -eq 0)

    & $inst -PairCode 'TEST-CODE-AAAA-BBBB' -Server $server -SecretsDir $secrets -InstallDir $install -NoTask -SourceRepo $source -ReleaseDir $release *> $null
    $keyFile = Join-Path $secrets 'orbit-signer-key.dpapi'; $tokFile = Join-Path $secrets 'orbit-signer-token.dpapi'
    Check 'key, token and settings saved' ((Test-Path $keyFile) -and (Test-Path $tokFile) -and (Test-Path (Join-Path $secrets 'orbit-signer.json')))
    Check 'the token file is not the token in clear' (-not ([IO.File]::ReadAllText($tokFile).Contains($TOKEN)))
    Check 'the key file holds no clear XML key' (-not ([IO.File]::ReadAllText($keyFile) -match 'RSAKeyValue|<D>'))
    . (Join-Path $signerDir 'OrbitSigner.Common.ps1')
    Check 'DPAPI token reads back' ((Read-OrbitSignerToken $secrets) -eq $TOKEN)
    $pair = @(Requests | Where-Object { $_.path -eq '/api/signer/pair' })[-1]
    $pub = Get-OrbitSignerPublicKey $secrets
    Check 'pair request carries the code and the public key' ($pair.body.code -eq 'TEST-CODE-AAAA-BBBB' -and $pair.body.key_n -eq $pub.N -and $pair.body.key_e -eq $pub.E)
    Check 'the key is RSA-3072' ([Convert]::FromBase64String($pub.N).Length -eq 384)
    Check 'the signer is installed' ((Test-Path (Join-Path $install 'Orbit-Signer.ps1')) -and (Test-Path (Join-Path $install 'OrbitSigner.Common.ps1')))

    # ------------------------------------------------------------------ RSA-OAEP interop (WebCrypto -> RSACng)
    Write-Host 'RSA-OAEP SHA-256 interop'
    $ct = Encrypt $PASS $pub
    Check 'node made one 3072-bit block' ([Convert]::FromBase64String($ct).Length -eq 384)
    $sec = Unprotect-OrbitSignerPassphrase -SecretsDir $secrets -CipherBase64 $ct
    Check 'decrypted on this PC, UTF-8 intact' ((Plain $sec) -eq $PASS)
    Check 'the SecureString is read-only' ($sec.IsReadOnly())
    $sec.Dispose()
    Check 'an empty passphrase gives no SecureString' ($null -eq (Unprotect-OrbitSignerPassphrase -SecretsDir $secrets -CipherBase64 (Encrypt '' $pub)))
    $other = New-OrbitSignerKey
    $threw = $false
    try { [void](Unprotect-OrbitSignerPassphrase -SecretsDir $secrets -CipherBase64 (Encrypt 'x' @{ N = $other.N; E = $other.E })) } catch { $threw = $true }
    Check 'a ciphertext for another key is refused' $threw
    Check 'key id matches the server''s scheme (16 hex)' ((Get-OrbitSignerKeyId $pub.N) -match '^[0-9a-f]{16}$')

    # ------------------------------------------------------------------ the pipeline with stub scripts
    Write-Host 'Pipeline'
    $tmpl = Join-Path $gitState 'template'
    $tools = Join-Path $tmpl 'infra\tools'
    New-Item -ItemType Directory -Path $tools, (Join-Path $tmpl 'agent\installer') -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $tmpl 'agent\VERSION'), "9.8.7`n")
    [IO.File]::WriteAllText((Join-Path $gitState 'main-version.txt'), '9.8.7')
    $calls = Join-Path $T 'calls.txt'
    $sha = [Security.Cryptography.SHA256]::Create()
    $passHash = (($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($PASS)) | ForEach-Object { $_.ToString('x2') }) -join '')
    [IO.File]::WriteAllText((Join-Path $gitState 'fake-git.ps1'), @'
$a = @($args | ForEach-Object { "$_" })
$state = $env:ORBIT_FAKE_GIT_DIR
Add-Content -LiteralPath (Join-Path $state 'git-calls.txt') -Value ($a -join ' ')
if ($a[0] -eq '-C') { $a = @($a[2..($a.Count - 1)]) }
switch ($a[0]) {
    'fetch' { exit 0 }
    'show' { Get-Content -LiteralPath (Join-Path $state 'main-version.txt'); exit 0 }
    'log' { 'PC Helper: test notes'; exit 0 }
    'worktree' {
        if ($a[1] -eq 'prune') { exit 0 }
        Copy-Item -LiteralPath (Join-Path $state 'template') -Destination $a[3] -Recurse
        Set-Content -LiteralPath (Join-Path $a[3] '.git') -Value 'gitdir: fake'
        'Preparing worktree (detached HEAD abc1234)'; exit 0
    }
    'checkout' { exit 0 }
    'clean' { exit 0 }
    'rev-parse' { 'abc1234'; exit 0 }
    default { "fake git: unknown command $($a -join ' ')"; exit 1 }
}
'@)
    $stubHead = "`$calls = '$calls'`n`$ver = ([IO.File]::ReadAllText((Join-Path (Split-Path -Parent (Split-Path -Parent `$PSScriptRoot)) 'agent\VERSION'))).Trim()`n"
    [IO.File]::WriteAllText((Join-Path $tools 'New-OrbitSetupExe.ps1'), 'param([string]$OutDir, [string]$UploadOnly, [string]$Name, [string]$VmRoot, [switch]$NoPublicPage)' + "`n" + $stubHead + @'
if ($UploadOnly) { Add-Content $calls "setup_server $(Split-Path -Leaf $UploadOnly) $Name"; return }
Write-Host 'stub: building Orbit Setup'
New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $OutDir "Orbit-Setup-$ver.exe"), 'exe')
Add-Content $calls 'build'
'@)
    [IO.File]::WriteAllText((Join-Path $tools 'New-OrbitRelease.ps1'), 'param([string]$Notes, [string]$ZabbixPskPath, [string]$OutDir, [string]$SecretsDir, [string]$VmRoot, [switch]$Force, [Security.SecureString]$Passphrase)' + "`n" + $stubHead + "`$want = '$passHash'`n" + @'
$ErrorActionPreference = 'Stop'
$plain = ''
if ($Passphrase) { $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Passphrase); try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) } }
$sha = [Security.Cryptography.SHA256]::Create()
$got = (($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($plain)) | ForEach-Object { $_.ToString('x2') }) -join '')
Write-Host '== 1. Open the signing key'
if ($got -ne $want) { throw 'Cannot open the signing key (wrong Windows user or wrong passphrase): The data is invalid.' }
Add-Content $calls "sign notes=$Notes psk=$(Test-Path $ZabbixPskPath) force=$([bool]$Force)"
New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
$zip = Join-Path $OutDir "Orbit-Release-$ver.zip"
[IO.File]::WriteAllBytes($zip, [byte[]](1..200))
Write-Output $zip
'@)
    [IO.File]::WriteAllText((Join-Path $tools 'Publish-OrbitSetupSite.ps1'), 'param([string]$SetupExe)' + "`n" + $stubHead + 'Add-Content $calls "setup_site $(Split-Path -Leaf $SetupExe)"' + "`n" + 'if (Test-Path (Join-Path (Split-Path -Parent $calls) ''publish-fail.flag'')) { throw ''Vercel is not logged in (stub)'' }' + "`n")
    # The source repo's vendor files (the installer zip needs them) and the Zabbix key.
    $bin = Join-Path $source 'agent\installer\bin'
    New-Item -ItemType Directory -Path $bin -Force | Out-Null
    foreach ($n in 'zabbix_agent2-test.msi', 'meshagent64-Orbit.exe', 'orbit-root-ca.crt', 'orbit-zabbix.psk', 'README.md') { [IO.File]::WriteAllText((Join-Path $bin $n), $n) }
    # Settings: test folders and the fake git.
    $cfgFile = Join-Path $secrets 'orbit-signer.json'
    $cfg = [IO.File]::ReadAllText($cfgFile) | ConvertFrom-Json
    $cfg | Add-Member release_out_dir $out; $cfg | Add-Member setup_out_dir $setupOut
    $cfg | Add-Member git_path (Join-Path $gitState 'fake-git.ps1'); $cfg | Add-Member signing_secrets_dir $secrets
    $cfg.tools_path = ''
    [IO.File]::WriteAllText($cfgFile, (ConvertTo-Json $cfg))

    function Job([int]$Id, [string]$Version, [string]$Pass, [bool]$Setup = $true) {
        $j = [ordered]@{ id = $Id; version = $Version; notes = 'PC Helper: test notes'; use_for_new_installs = $true; publish_setup = $Setup; enc_passphrase = (Encrypt $Pass $pub) }
        [IO.File]::WriteAllText((Join-Path $srv ('job-{0:d3}.json' -f $Id)), (ConvertTo-Json $j))
        return $j.enc_passphrase
    }
    $ct1 = Job 7 '9.8.7' $PASS
    Run-Signer
    $req = Requests
    $beat = @($req | Where-Object { $_.path -eq '/api/signer/heartbeat' })[0]
    Check 'heartbeat sends main''s version and the suggested notes' ($beat.body.main_version -eq '9.8.7' -and $beat.body.suggested_notes -eq 'PC Helper: test notes' -and $beat.body.signer_version -eq '1.0.0')
    Check 'the signer uses its token' ($beat.auth -eq "Orbit-Signer $TOKEN")
    $seq = @($req | Where-Object { $_.path -like '/api/signer/jobs/7/*' } | ForEach-Object {
            if ($_.path -like '*/progress') { "$($_.body.step):$($_.body.state)" } elseif ($_.path -like '*/release') { 'release' } else { "finish:$($_.body.ok)" } })
    $want = 'prepare:running prepare:done build:running build:done sign:running sign:done upload:running release upload:done setup_server:running setup_server:done setup_site:running setup_site:done finish:True'
    Check 'steps run and are reported in order' (($seq -join ' ') -eq $want) ($seq -join ' ')
    $upload = @($req | Where-Object { $_.path -eq '/api/signer/jobs/7/release' })[0]
    Check 'the bundle was uploaded as a file' ($upload.body.binary_bytes -eq 200)
    $c = @(Get-Content $calls)
    Check 'child scripts in order: build, sign, Setup to the server, the page' (($c -join '|') -eq 'build|sign notes=PC Helper: test notes psk=True force=True|setup_server Orbit-Setup-9.8.7.exe orbit-test|setup_site Orbit-Setup-9.8.7.exe') ($c -join '|')
    Check 'the release folder was made at origin/main' ((Test-Path (Join-Path $release '.git')) -and (Test-Path (Join-Path $release 'agent\VERSION')))
    $relBin = Join-Path $release 'agent\installer\bin'
    Check 'vendor files copied, never the Zabbix key' ((Test-Path (Join-Path $relBin 'meshagent64-Orbit.exe')) -and -not (Test-Path (Join-Path $relBin 'orbit-zabbix.psk')))
    $doneText = @($req | Where-Object { $_.path -eq '/api/signer/jobs/7/progress' -and $_.body.step -eq 'upload' -and $_.body.state -eq 'done' })[0].body.text
    Check 'upload step text says used for new installs' ($doneText -match 'Used for new installs')

    # A wrong passphrase: reported as such, nothing after the sign step runs.
    $ct2 = Job 8 '9.8.7' 'not the passphrase'
    Run-Signer
    $req = Requests
    $fin = @($req | Where-Object { $_.path -eq '/api/signer/jobs/8/finish' })[0]
    Check 'wrong passphrase -> error code and plain text' ($fin.body.ok -eq $false -and $fin.body.error_code -eq 'wrong_passphrase' -and $fin.body.error -eq 'Wrong passphrase') ($fin | ConvertTo-Json -Compress)
    Check 'the sign step is marked failed' (@($req | Where-Object { $_.path -eq '/api/signer/jobs/8/progress' -and $_.body.step -eq 'sign' -and $_.body.state -eq 'failed' }).Count -eq 1)
    Check 'no upload after a failed sign' (@($req | Where-Object { $_.path -eq '/api/signer/jobs/8/release' }).Count -eq 0)

    # Main moved to another version: prepare stops the job.
    [void](Job 9 '1.0.0' $PASS $false)
    Run-Signer
    $fin = @(Requests | Where-Object { $_.path -eq '/api/signer/jobs/9/finish' })[0]
    Check 'version mismatch stops at prepare' ($fin.body.error_code -eq 'step_failed' -and $fin.body.error -match "^Get the code from main: Main holds PC Helper '9.8.7', not 1.0.0") ($fin.body.error)

    # The public page is best effort: a failing publish never fails the release, it becomes a warning note.
    [IO.File]::WriteAllText((Join-Path (Split-Path -Parent $calls) 'publish-fail.flag'), 'x')
    [void](Job 10 '9.8.7' $PASS)
    Run-Signer
    $req = Requests
    $fin = @($req | Where-Object { $_.path -eq '/api/signer/jobs/10/finish' })[0]
    Check 'a failed public page publish does not fail the release' ($fin.body.ok -eq $true) ($fin | ConvertTo-Json -Compress)
    $siteNote = @($req | Where-Object { $_.path -eq '/api/signer/jobs/10/progress' -and $_.body.step -eq 'setup_site' -and $_.body.state -eq 'done' })[0].body.text
    Check 'the warning says why and what to run' ($siteNote -match '^Warning: the public setup page was not updated: .*Vercel is not logged in.*Publish-OrbitSetupSite\.ps1 by hand') $siteNote
    Remove-Item -LiteralPath (Join-Path (Split-Path -Parent $calls) 'publish-fail.flag') -Force

    # no_public_page in the settings: the page is not published at all.
    $cfg = [IO.File]::ReadAllText($cfgFile) | ConvertFrom-Json
    $cfg | Add-Member no_public_page $true
    [IO.File]::WriteAllText($cfgFile, (ConvertTo-Json $cfg))
    $before = @(Get-Content $calls | Where-Object { $_ -like 'setup_site*' }).Count
    [void](Job 11 '9.8.7' $PASS)
    Run-Signer
    $req = Requests
    $fin = @($req | Where-Object { $_.path -eq '/api/signer/jobs/11/finish' })[0]
    $after = @(Get-Content $calls | Where-Object { $_ -like 'setup_site*' }).Count
    Check 'no_public_page: release ok and the page script is not called' ($fin.body.ok -eq $true -and $after -eq $before) "before=$before after=$after"

    # Nothing secret in any log.
    Write-Host 'Logs'
    $logText = (Get-ChildItem $logs -File | ForEach-Object { [IO.File]::ReadAllText($_.FullName) }) -join "`n"
    $logText += [IO.File]::ReadAllText((Join-Path $srv 'requests.jsonl'))
    Check 'logs exist' ($logText.Length -gt 100 -and (Test-Path (Join-Path $logs 'job-7.log')))
    Check 'the passphrase is in no log' (-not $logText.Contains($PASS) -and -not $logText.Contains('not the passphrase'))
    Check 'the ciphertext is in no log or request' (-not $logText.Contains($ct1.Substring(0, 40)) -and -not $logText.Contains($ct2.Substring(0, 40)))
    Check 'the token is in no log' (-not ((Get-ChildItem $logs -File | ForEach-Object { [IO.File]::ReadAllText($_.FullName) }) -join '').Contains($TOKEN))
    Check 'child output is logged' ($logText.Contains('stub: building Orbit Setup') -and $logText.Contains('== 1. Open the signing key'))

    # ------------------------------------------------------------------ uninstall
    Write-Host 'Uninstall'
    & $inst -Uninstall -SecretsDir $secrets -InstallDir $install -NoTask *> $null
    Check 'the server was told' (@(Requests | Where-Object { $_.path -eq '/api/signer/unpair' }).Count -eq 1)
    Check 'key, token and settings removed' (@(Get-ChildItem $secrets).Count -eq 0)
    Check 'the signer folder removed' (-not (Test-Path $install))
} finally {
    if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force }
    Remove-Item -LiteralPath $T -Recurse -Force -ErrorAction SilentlyContinue
}

if ($fail) { Write-Host "$fail check(s) failed" -ForegroundColor Red; exit 1 }
Write-Host 'All signer checks passed' -ForegroundColor Green
