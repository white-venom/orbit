#Requires -Version 5.1
<#
.SYNOPSIS
    Test of the encrypted GitHub copy of the Orbit backups (Push-OrbitBackupToGitHub.ps1, Get-OrbitBackupFromGitHub.ps1,
    OrbitBackup.Common.ps1). No network, no real GitHub, no scheduled task, no real backup folder.

.DESCRIPTION
    Everything happens in a new folder in %TEMP% and is deleted afterwards (-Keep keeps it).
      1. Functions: encrypt/decrypt round trip, file header, random salt/IV, wrong passphrase refused, changed or cut
         files refused (HMAC tag), not-an-Orbit file refused, DPAPI passphrase file (ACL, no plain text), the passphrase
         rules (twice the same, 16+ characters, no silent replace), retention selection (14 daily + 12 monthly).
      2. The real scripts in child PowerShell processes against a fake GitHub CLI (a script that keeps releases in the
         test folder): public / missing / empty repo refused before any upload, -WhatIf changes nothing, upload +
         download + verify, a copy changed on the way is caught and removed, unfinished drafts are redone, retention
         deletes exactly the expected releases and never other tags, restore (list, newest, wrong passphrase, changed
         file, release-notes SHA-256, -VerifyOnly), -RegisterTask -WhatIf registers nothing.
      3. The passphrases never appear in any output, log or fake-GitHub record.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File infra\tests\Test-OrbitBackupToGitHub.ps1
#>
[CmdletBinding()]
param([switch]$Keep)

$ErrorActionPreference = 'Stop'
$Infra = Split-Path -Parent $PSScriptRoot
$HostDir = Join-Path $Infra 'host'
$Push = Join-Path $HostDir 'Push-OrbitBackupToGitHub.ps1'
$Get = Join-Path $HostDir 'Get-OrbitBackupFromGitHub.ps1'
. (Join-Path $HostDir 'OrbitBackup.Common.ps1')

$Root = Join-Path $env:TEMP ('orbit-ghbackup-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$Ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$script:Results = New-Object System.Collections.Generic.List[object]
$script:AllOutput = New-Object System.Text.StringBuilder
$Pass = 'test orbit backup passphrase ' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$Wrong = 'another orbit backup passphrase ' + [guid]::NewGuid().ToString('N').Substring(0, 12)

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Test = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

function Invoke-Ps([string]$File, [string[]]$ArgList) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $Ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $File @ArgList 2>&1 } finally { $ErrorActionPreference = $old }
    $text = (@($out | ForEach-Object { "$_" }) -join "`n")
    [void]$script:AllOutput.AppendLine($text)
    return [pscustomobject]@{ Code = $LASTEXITCODE; Out = $text }
}

function SS([string]$s) { return (ConvertTo-SecureString -String $s -AsPlainText -Force) }

function Assert-Throws([scriptblock]$Block, [string]$Pattern) {
    try { & $Block; return [pscustomobject]@{ Ok = $false; Message = '(no error)' } }
    catch { return [pscustomobject]@{ Ok = ($_.Exception.Message -match $Pattern); Message = $_.Exception.Message } }
}

function New-SampleBackup([string]$Dir, [int]$Seed) {
    New-Item -ItemType Directory -Path $Dir -Force | Out-Null
    $rnd = New-Object Random $Seed
    $b = New-Object byte[] (1500000 + $Seed); $rnd.NextBytes($b); [IO.File]::WriteAllBytes((Join-Path $Dir 'orbit.dump'), $b)
    $b = New-Object byte[] 200000; $rnd.NextBytes($b); [IO.File]::WriteAllBytes((Join-Path $Dir 'zabbix.dump'), $b)
    [IO.File]::WriteAllText((Join-Path $Dir 'globals.sql'), "-- roles $Seed`nCREATE ROLE orbit;`n")
    [IO.File]::WriteAllBytes((Join-Path $Dir 'n8n.tar.gz'), (New-Object byte[] 0))
    $lines = foreach ($f in @(Get-ChildItem -LiteralPath $Dir -File | Sort-Object Name)) { '{0}  {1}' -f (Get-OrbitBakFileSha256 $f.FullName), $f.Name }
    [IO.File]::WriteAllText((Join-Path $Dir 'SHA256SUMS'), (($lines -join "`n") + "`n"))
}

function Switch-Byte([string]$Path, [long]$Offset) {
    $bytes = [IO.File]::ReadAllBytes($Path)
    if ($Offset -lt 0) { $Offset = $bytes.Length + $Offset }
    $bytes[$Offset] = $bytes[$Offset] -bxor 0x5A
    [IO.File]::WriteAllBytes($Path, $bytes)
}

function Test-OnlySids([string]$Path, [string[]]$Sids) {
    $acl = Get-Acl -LiteralPath $Path
    $have = @($acl.Access | ForEach-Object { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } | Sort-Object -Unique)
    return ($acl.AreAccessRulesProtected -and (($have -join ',') -eq ((@($Sids) | Sort-Object -Unique) -join ',')))
}

# ---------------------------------------------------------------- fake GitHub CLI (runs in-process in the scripts)
$FakeDir = Join-Path $Root 'fake-github'
New-Item -ItemType Directory -Path (Join-Path $FakeDir 'assets') -Force | Out-Null
$FakeGh = Join-Path $Root 'fake-gh.ps1'
$fakeSource = @'
# Fake GitHub CLI for Test-OrbitBackupToGitHub.ps1. State: $env:ORBIT_FAKE_GH_DIR\state.json and assets\<tag>\<file>.
$a = @($args | ForEach-Object { "$_" })
$dir = $env:ORBIT_FAKE_GH_DIR
$statePath = Join-Path $dir 'state.json'
$state = [IO.File]::ReadAllText($statePath) | ConvertFrom-Json
[IO.File]::AppendAllText((Join-Path $dir 'calls.log'), ((($a | ForEach-Object { $_ -replace "`r?`n", ' | ' }) -join ' ') + "`r`n"))
function Opt([string]$Name) { $i = [array]::IndexOf($a, $Name); if ($i -ge 0 -and $i + 1 -lt $a.Count) { return $a[$i + 1] }; return $null }
function Save-State { [IO.File]::WriteAllText($statePath, (ConvertTo-Json -InputObject $state -Depth 8)) }
function Get-Rels([string]$Repo) { return @($state.releases | ForEach-Object { $_ } | Where-Object { $_ -and $_.repo -eq $Repo }) }
$repo = Opt '-R'
switch ("$($a[0]) $($a[1])") {
    'repo view' {
        $p = $state.repos.PSObject.Properties[$a[2]]
        if (-not $p) { Write-Output "GraphQL: Could not resolve to a Repository with the name '$($a[2])'. (repository)"; exit 1 }
        Write-Output (ConvertTo-Json -Compress -InputObject ([ordered]@{ nameWithOwner = $a[2]; visibility = $p.Value.visibility; isEmpty = [bool]$p.Value.isEmpty }))
        exit 0
    }
    'release list' {
        $list = @(Get-Rels $repo | ForEach-Object { [ordered]@{ tagName = $_.tagName; isDraft = [bool]$_.isDraft; createdAt = $_.createdAt } })
        Write-Output (ConvertTo-Json -Compress -Depth 4 -InputObject $list)
        exit 0
    }
    'release create' {
        $tag = $a[2]; $file = $a[3]
        if ($state.failCreate) { Write-Output 'HTTP 502: fake upload failure'; exit 1 }
        if (@(Get-Rels $repo | Where-Object { $_.tagName -eq $tag }).Count -gt 0) { Write-Output 'a release with the same tag name already exists'; exit 1 }
        $adir = Join-Path $dir "assets\$tag"
        New-Item -ItemType Directory -Path $adir -Force | Out-Null
        $name = Split-Path -Leaf $file
        $stored = Join-Path $adir $name
        Copy-Item -LiteralPath $file -Destination $stored
        if ($state.corruptNextUpload) {
            $bytes = [IO.File]::ReadAllBytes($stored); $i = [int]($bytes.Length / 2); $bytes[$i] = $bytes[$i] -bxor 0x01; [IO.File]::WriteAllBytes($stored, $bytes)
            $state.corruptNextUpload = $false
        }
        $rel = [pscustomobject]@{ repo = $repo; tagName = $tag; isDraft = $false; createdAt = (Get-Date).ToUniversalTime().ToString('o')
            title = (Opt '--title'); body = (Opt '--notes'); assets = @([pscustomobject]@{ name = $name; size = (Get-Item -LiteralPath $stored).Length }) }
        $state.releases = @(@($state.releases | ForEach-Object { $_ } | Where-Object { $_ }) + $rel)
        Save-State
        Write-Output "https://github.com/$repo/releases/tag/$tag"
        exit 0
    }
    'release view' {
        $r = @(Get-Rels $repo | Where-Object { $_.tagName -eq $a[2] }) | Select-Object -First 1
        if (-not $r) { Write-Output 'release not found'; exit 1 }
        Write-Output (ConvertTo-Json -Compress -Depth 6 -InputObject ([ordered]@{ tagName = $r.tagName; isDraft = [bool]$r.isDraft; body = "$($r.body)"; assets = @($r.assets | ForEach-Object { $_ } | Where-Object { $_ }) }))
        exit 0
    }
    'release download' {
        $pattern = Opt '-p'; $dest = Opt '-D'
        $f = Join-Path $dir "assets\$($a[2])\$pattern"
        if (-not (Test-Path -LiteralPath $f)) { Write-Output 'no assets match the file pattern'; exit 1 }
        Copy-Item -LiteralPath $f -Destination (Join-Path $dest $pattern) -Force
        exit 0
    }
    'release delete' {
        $before = @(Get-Rels $repo).Count
        $state.releases = @($state.releases | ForEach-Object { $_ } | Where-Object { $_ -and -not ($_.repo -eq $repo -and $_.tagName -eq $a[2]) })
        if (@(Get-Rels $repo).Count -eq $before) { Write-Output 'release not found'; exit 1 }
        Remove-Item -LiteralPath (Join-Path $dir "assets\$($a[2])") -Recurse -Force -ErrorAction SilentlyContinue
        Save-State
        exit 0
    }
    default { Write-Output "fake gh: unsupported command $($a -join ' ')"; exit 1 }
}
'@
[IO.File]::WriteAllText($FakeGh, $fakeSource, (New-Object Text.UTF8Encoding($true)))

function Get-FakeState { return ([IO.File]::ReadAllText((Join-Path $FakeDir 'state.json')) | ConvertFrom-Json) }
function Set-FakeState($State) { [IO.File]::WriteAllText((Join-Path $FakeDir 'state.json'), (ConvertTo-Json -InputObject $State -Depth 8)) }
function Get-FakeRels([string]$Repo) { return @((Get-FakeState).releases | ForEach-Object { $_ } | Where-Object { $_ -and $_.repo -eq $Repo }) }
function Get-FakeCalls([string]$Prefix) {
    $f = Join-Path $FakeDir 'calls.log'
    if (-not (Test-Path -LiteralPath $f)) { return @() }
    return @([IO.File]::ReadAllLines($f) | Where-Object { $_.StartsWith($Prefix) })
}
function Add-FakeRelease([string]$Repo, [string]$Tag, [bool]$Draft = $false) {
    $s = Get-FakeState
    $adir = Join-Path $FakeDir "assets\$Tag"
    New-Item -ItemType Directory -Path $adir -Force | Out-Null
    $stamp = ConvertTo-OrbitBakStamp $Tag
    $name = $(if ($stamp) { Get-OrbitBakAssetName $stamp } else { 'other.bin' })
    [IO.File]::WriteAllBytes((Join-Path $adir $name), [byte[]](1, 2, 3))
    $rel = [pscustomobject]@{ repo = $Repo; tagName = $Tag; isDraft = $Draft; createdAt = '2026-09-01T00:00:00Z'; title = $Tag; body = 'old'; assets = @([pscustomobject]@{ name = $name; size = 3 }) }
    $s.releases = @(@($s.releases | ForEach-Object { $_ } | Where-Object { $_ }) + $rel)
    Set-FakeState $s
}

Set-FakeState ([pscustomobject]@{
        repos = [pscustomobject]@{
            'test/orbit-backups' = [pscustomobject]@{ visibility = 'PRIVATE'; isEmpty = $false }
            'test/public'        = [pscustomobject]@{ visibility = 'PUBLIC'; isEmpty = $false }
            'test/empty'         = [pscustomobject]@{ visibility = 'PRIVATE'; isEmpty = $true }
        }
        releases = @(); corruptNextUpload = $false; failCreate = $false
    })
$oldFakeEnv = $env:ORBIT_FAKE_GH_DIR
$env:ORBIT_FAKE_GH_DIR = $FakeDir
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value

try {
    # ============================================================ 1. functions
    $work = Join-Path $Root 'unit-work'; New-Item -ItemType Directory -Path $work | Out-Null
    $src = Join-Path $Root 'unit-src\2026-10-05_0130'
    New-SampleBackup -Dir $src -Seed 7
    $enc1 = Join-Path $work 'one.orbitbak'; $enc2 = Join-Path $work 'two.orbitbak'
    New-OrbitBakArchive -SourceDir $src -OutputPath $enc1 -Passphrase (SS $Pass) -WorkDir $work
    New-OrbitBakArchive -SourceDir $src -OutputPath $enc2 -Passphrase (SS $Pass) -WorkDir $work
    $out1 = Join-Path $Root 'unit-out1'
    Expand-OrbitBakArchive -ArchivePath $enc1 -Destination $out1 -Passphrase (SS $Pass) -WorkDir $work
    $diff = Compare-OrbitBakHashList -Expected (Get-OrbitBakHashList $src) -Actual (Get-OrbitBakHashList $out1)
    Add-Result 'round trip: encrypt + decrypt gives the same files' ($diff.Count -eq 0 -and (Get-OrbitBakHashList $src).Count -eq 5) ($diff -join '; ')
    $sums = Test-OrbitBakSha256Sums -Path $out1
    Add-Result 'round trip: decrypted folder passes its SHA256SUMS' ($sums.Count -eq 0) ($sums -join '; ')
    Add-Result 'no plain zip left in the work folder' (@(Get-ChildItem -LiteralPath $work -Filter 'plain-*').Count -eq 0)

    $h1 = [IO.File]::ReadAllBytes($enc1); $h2 = [IO.File]::ReadAllBytes($enc2)
    $magic = [Text.Encoding]::ASCII.GetString($h1, 0, 8)
    $itb = [byte[]]$h1[10..13]; [Array]::Reverse($itb); $iter = [BitConverter]::ToUInt32($itb, 0)
    Add-Result 'header: ORBITBAK, version 1, algorithm 1, 600000 iterations' ($magic -eq 'ORBITBAK' -and $h1[8] -eq 1 -and $h1[9] -eq 1 -and $iter -eq 600000) "magic=$magic v=$($h1[8]) alg=$($h1[9]) iter=$iter"
    $saltDiff = -not (Test-OrbitBakBytesEqual ([byte[]]$h1[14..29]) ([byte[]]$h2[14..29]))
    $ivDiff = -not (Test-OrbitBakBytesEqual ([byte[]]$h1[30..45]) ([byte[]]$h2[30..45]))
    Add-Result 'random salt and IV: two encryptions of the same folder differ' ($saltDiff -and $ivDiff -and (Get-OrbitBakFileSha256 $enc1) -ne (Get-OrbitBakFileSha256 $enc2))
    Add-Result 'size: header 62 + ciphertext (multiple of 16) + tag 32' ((($h1.Length - 94) % 16) -eq 0)
    $latin = [Text.Encoding]::GetEncoding(28591).GetString($h1)
    Add-Result 'the passphrase is not in the encrypted file' ($latin.IndexOf($Pass) -lt 0)

    $outW = Join-Path $Root 'unit-outW'
    $t = Assert-Throws { Expand-OrbitBakArchive -ArchivePath $enc1 -Destination $outW -Passphrase (SS $Wrong) -WorkDir $work } 'Wrong passphrase'
    Add-Result 'wrong passphrase refused' ($t.Ok -and @(Get-ChildItem -LiteralPath $outW -Recurse -File -ErrorAction SilentlyContinue).Count -eq 0) $t.Message

    $cases = @(
        @{ Name = 'one byte of the ciphertext changed'; Offset = 62 + 4000; Pattern = 'changed or damaged' },
        @{ Name = 'one byte of the tag changed'; Offset = -1; Pattern = 'changed or damaged' },
        @{ Name = 'the IV changed (header, under the tag)'; Offset = 35; Pattern = 'changed or damaged' },
        @{ Name = 'the iterations field changed'; Offset = 13; Pattern = 'Wrong passphrase|damaged|changed' }
    )
    $n = 0
    foreach ($c in $cases) {
        $n++
        $bad = Join-Path $work "bad$n.orbitbak"; Copy-Item -LiteralPath $enc1 -Destination $bad
        Switch-Byte -Path $bad -Offset $c.Offset
        $dst = Join-Path $Root "unit-bad$n"
        $t = Assert-Throws { Expand-OrbitBakArchive -ArchivePath $bad -Destination $dst -Passphrase (SS $Pass) -WorkDir $work } $c.Pattern
        Add-Result "tampered file refused: $($c.Name)" ($t.Ok -and @(Get-ChildItem -LiteralPath $dst -Recurse -File -ErrorAction SilentlyContinue).Count -eq 0) $t.Message
    }
    $cut = Join-Path $work 'cut.orbitbak'
    $cutBytes = New-Object byte[] ($h1.Length - 16); [Array]::Copy($h1, $cutBytes, $cutBytes.Length)
    [IO.File]::WriteAllBytes($cut, $cutBytes)
    $t = Assert-Throws { Unprotect-OrbitBakFile -InputPath $cut -OutputPath (Join-Path $work 'cut.zip') -Passphrase (SS $Pass) } 'changed or damaged'
    Add-Result 'file cut short (16 bytes) refused' ($t.Ok -and -not (Test-Path (Join-Path $work 'cut.zip'))) $t.Message
    $junk = Join-Path $work 'junk.orbitbak'; $jb = New-Object byte[] 2048; (New-Object Random 3).NextBytes($jb); [IO.File]::WriteAllBytes($junk, $jb)
    $t = Assert-Throws { Unprotect-OrbitBakFile -InputPath $junk -OutputPath (Join-Path $work 'junk.zip') -Passphrase (SS $Pass) } 'not an Orbit'
    Add-Result 'a file that is not an .orbitbak refused' $t.Ok $t.Message
    Add-Result 'no plain zip left after the refusals' (@(Get-ChildItem -LiteralPath $work -Filter 'plain-*').Count -eq 0 -and @(Get-ChildItem -LiteralPath $work -Filter '*.zip').Count -eq 0)

    # passphrase file
    $pp = Join-Path $Root 'pp\passphrase.dpapi'
    $t = Assert-Throws { Save-OrbitBakPassphrase -Path $pp -First (SS $Pass) -Second (SS $Wrong) } 'do not match'
    Add-Result 'passphrase: two different entries refused' ($t.Ok -and -not (Test-Path $pp)) $t.Message
    $t = Assert-Throws { Save-OrbitBakPassphrase -Path $pp -First (SS 'short one') -Second (SS 'short one') } 'too short'
    Add-Result 'passphrase: shorter than 16 characters refused' ($t.Ok -and -not (Test-Path $pp)) $t.Message
    Save-OrbitBakPassphrase -Path $pp -First (SS $Pass) -Second (SS $Pass)
    $raw = [IO.File]::ReadAllText($pp)
    $back = Read-OrbitBakPassphrase -Path $pp
    Add-Result 'passphrase: saved with DPAPI and read back' ((Test-OrbitBakPassphraseEqual $back (SS $Pass)) -and $raw.IndexOf($Pass) -lt 0 -and $raw.IndexOf([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Pass))) -lt 0)
    Add-Result 'passphrase: file and folder readable by this Windows user only (no inheritance)' ((Test-OnlySids $pp @($me)) -and (Test-OnlySids (Split-Path -Parent $pp) @($me)))
    $t = Assert-Throws { Save-OrbitBakPassphrase -Path $pp -First (SS $Wrong) -Second (SS $Wrong) } 'already saved'
    Add-Result 'passphrase: an existing one is not replaced without -Force' ($t.Ok -and (Test-OrbitBakPassphraseEqual (Read-OrbitBakPassphrase -Path $pp) (SS $Pass))) $t.Message
    $ppW = Join-Path $Root 'ppw\passphrase.dpapi'
    Save-OrbitBakPassphrase -Path $ppW -First (SS $Pass) -Second (SS $Pass)
    Save-OrbitBakPassphrase -Path $ppW -First (SS $Wrong) -Second (SS $Wrong) -Force
    Add-Result 'passphrase: -Force replaces it' (Test-OrbitBakPassphraseEqual (Read-OrbitBakPassphrase -Path $ppW) (SS $Wrong))

    # retention
    $start = [datetime]'2026-08-27'
    $s40 = @(0..39 | ForEach-Object { $start.AddDays($_).ToString('yyyy-MM-dd') + '_0130' })
    $r = @(Get-OrbitBakRetention -Stamps $s40)
    $kept40 = @($r | Where-Object Keep | ForEach-Object Stamp | Sort-Object)
    $want = @((@(13..39 | ForEach-Object { $start.AddDays($_).ToString('yyyy-MM-dd') + '_0130' }) | Select-Object -Last 14) + '2026-09-01_0130' + '2026-08-27_0130' | Sort-Object -Unique)
    Add-Result 'retention: 40 days -> newest 14 days + first of each month' (($kept40 -join ',') -eq ($want -join ',') -and $r.Count -eq 40) "kept $($kept40.Count): $($kept40[0]) .. $($kept40[-1])"
    $r = @(Get-OrbitBakRetention -Stamps @('2026-10-05_0130', '2026-10-05_1415', '2026-10-04_0130'))
    $k = @($r | Where-Object Keep | ForEach-Object Stamp | Sort-Object)
    Add-Result 'retention: two backups on one day -> the newest is the daily, the earliest of the month the monthly' (($k -join ',') -eq '2026-10-04_0130,2026-10-05_1415') ($k -join ',')
    $s400 = @(0..399 | ForEach-Object { ([datetime]'2025-09-01').AddDays($_).ToString('yyyy-MM-dd') + '_0130' })
    $r = @(Get-OrbitBakRetention -Stamps $s400)
    $k = @($r | Where-Object Keep | ForEach-Object Stamp)
    $monthly = @($r | Where-Object { $_.Reason -match 'monthly' } | ForEach-Object Stamp | Sort-Object)
    Add-Result 'retention: 400 days -> 12 monthly (oldest 2 months dropped) + 14 daily' ($k.Count -eq 25 -and $monthly.Count -eq 12 -and $monthly[0] -eq '2025-11-01_0130' -and $k -notcontains '2025-09-01_0130' -and $k -notcontains '2025-10-01_0130') "kept $($k.Count), monthly from $($monthly[0])"
    $gaps = @(0..19 | ForEach-Object { ([datetime]'2026-08-01').AddDays($_ * 3).ToString('yyyy-MM-dd') + '_0200' })
    $r = @(Get-OrbitBakRetention -Stamps $gaps -KeepDaily 14 -KeepMonthly 0)
    $k = @($r | Where-Object Keep | ForEach-Object Stamp | Sort-Object)
    Add-Result 'retention: days with no backup do not count; monthly 0 = daily only' ($k.Count -eq 14 -and (($k -join ',') -eq ((@($gaps | Select-Object -Last 14) | Sort-Object) -join ',')))
    $r = @(Get-OrbitBakRetention -Stamps @('2026-13-45_9999', 'junk', 'v1.0', '2026-10-05_0130'))
    Add-Result 'retention: names that are not backup stamps are left out (never deleted)' ($r.Count -eq 1 -and $r[0].Stamp -eq '2026-10-05_0130' -and $r[0].Keep)

    # ============================================================ 2. the scripts against the fake GitHub
    $base = Join-Path $Root 'Orbit-Backups'; $broot = Join-Path $base 'backups'
    $seed = 10
    foreach ($s in @('2026-10-03_0130', '2026-10-04_0131', '2026-10-05_0130')) { $seed++; New-SampleBackup -Dir (Join-Path $broot $s) -Seed $seed }
    New-Item -ItemType Directory -Path (Join-Path $broot 'not-a-backup') -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $broot '2026-10-02_0130') -Force | Out-Null   # no SHA256SUMS: incomplete, ignored
    $workDir = Join-Path $base 'github-work'
    $logFile = Join-Path $base 'logs\github-backup.log'
    $common = @('-BackupRoot', $broot, '-PassphrasePath', $pp, '-GhPath', $FakeGh)
    $okRepo = @('-Repo', 'test/orbit-backups')

    $r = Invoke-Ps $Push ($common + @('-Repo', 'test/public'))
    Add-Result 'push: PUBLIC repo refused, nothing uploaded' ($r.Code -eq 2 -and $r.Out -match 'not PRIVATE' -and (Get-FakeCalls 'release').Count -eq 0) "exit $($r.Code)"
    $r = Invoke-Ps $Push ($common + @('-Repo', 'test/missing'))
    Add-Result 'push: missing repo refused with "create it private"' ($r.Code -eq 2 -and $r.Out -match 'does not exist' -and $r.Out -match 'gh repo create test/missing --private' -and (Get-FakeCalls 'release').Count -eq 0) "exit $($r.Code)"
    $r = Invoke-Ps $Push ($common + @('-Repo', 'test/empty'))
    Add-Result 'push: repo without a commit refused' ($r.Code -eq 2 -and $r.Out -match 'no commit yet') "exit $($r.Code)"
    $r = Invoke-Ps $Push (@('-BackupRoot', $broot, '-PassphrasePath', (Join-Path $Root 'none\passphrase.dpapi'), '-GhPath', $FakeGh) + $okRepo)
    Add-Result 'push: no saved passphrase -> stops, tells to run -SetPassphrase' ($r.Code -eq 2 -and $r.Out -match 'SetPassphrase' -and (Get-FakeCalls 'release create').Count -eq 0) "exit $($r.Code)"

    $logBefore = $(if (Test-Path $logFile) { (Get-Item -LiteralPath $logFile).Length } else { 0 })
    $r = Invoke-Ps $Push ($common + $okRepo + @('-WhatIf'))
    $logAfter = $(if (Test-Path $logFile) { (Get-Item -LiteralPath $logFile).Length } else { 0 })
    Add-Result 'push -WhatIf: shows the plan, uploads nothing, writes nothing' ($r.Code -eq 0 -and $r.Out -match 'PLAN' -and $r.Out -match 'Upload \+ verify \(3\)' -and (Get-FakeCalls 'release create').Count -eq 0 -and -not (Test-Path $workDir) -and $logBefore -eq $logAfter) "exit $($r.Code)"

    $r = Invoke-Ps $Push ($common + $okRepo)
    $rels = @(Get-FakeRels 'test/orbit-backups')
    $notesOk = $true
    foreach ($x in $rels) {
        $st = ConvertTo-OrbitBakStamp $x.tagName
        $f = Join-Path $FakeDir "assets\$($x.tagName)\$(Get-OrbitBakAssetName $st)"
        if (-not (Test-Path $f) -or "$($x.body)" -notmatch ('sha256: ' + (Get-OrbitBakFileSha256 $f))) { $notesOk = $false }
    }
    Add-Result 'push: 3 backups uploaded, verified, RESULT OK' ($r.Code -eq 0 -and $r.Out -match 'RESULT: OK - uploaded and verified 3' -and $rels.Count -eq 3) "exit $($r.Code)"
    Add-Result 'push: each release = backup-<stamp> + one .orbitbak, notes hold its SHA-256' ($notesOk -and (@($rels | ForEach-Object tagName | Sort-Object) -join ',') -eq 'backup-2026-10-03_0130,backup-2026-10-04_0131,backup-2026-10-05_0130')
    Add-Result 'push: incomplete and non-backup folders ignored' ($r.Out -notmatch '2026-10-02_0130' -and $r.Out -notmatch 'not-a-backup')
    Add-Result 'push: work folder empty afterwards and private (user, SYSTEM, Administrators)' ((Test-Path $workDir) -and @(Get-ChildItem -LiteralPath $workDir -Force).Count -eq 0 -and (Test-OnlySids $workDir @($me, 'S-1-5-18', 'S-1-5-32-544')))
    Add-Result 'push: log written' ((Test-Path $logFile) -and ([IO.File]::ReadAllText($logFile) -match 'RESULT: OK'))

    $r = Invoke-Ps $Push ($common + $okRepo)
    Add-Result 'push again: nothing new, no second upload' ($r.Code -eq 0 -and $r.Out -match 'Nothing new to upload' -and (Get-FakeCalls 'release create').Count -eq 3) "exit $($r.Code)"

    New-SampleBackup -Dir (Join-Path $broot '2026-10-06_0130') -Seed 21
    $s = Get-FakeState; $s.corruptNextUpload = $true; Set-FakeState $s
    $r = Invoke-Ps $Push ($common + $okRepo)
    $gone = -not @(Get-FakeRels 'test/orbit-backups' | Where-Object { $_.tagName -eq 'backup-2026-10-06_0130' })
    Add-Result 'push: a copy changed on the way is caught (FAIL, exit 1) and removed from GitHub' ($r.Code -eq 1 -and $r.Out -match 'Backup 2026-10-06_0130 NOT copied' -and $r.Out -match 'SHA-256' -and $gone) "exit $($r.Code)"
    $r = Invoke-Ps $Push ($common + $okRepo)
    Add-Result 'push: the next run uploads it again' ($r.Code -eq 0 -and @(Get-FakeRels 'test/orbit-backups' | Where-Object { $_.tagName -eq 'backup-2026-10-06_0130' }).Count -eq 1) "exit $($r.Code)"

    # retention end to end: 20 old daily releases, a non-backup release, an unfinished draft
    foreach ($i in 0..19) { Add-FakeRelease 'test/orbit-backups' ('backup-' + ([datetime]'2026-08-20').AddDays($i).ToString('yyyy-MM-dd') + '_0130') }
    Add-FakeRelease 'test/orbit-backups' 'v1.0'
    New-SampleBackup -Dir (Join-Path $broot '2026-10-07_0130') -Seed 22
    Add-FakeRelease 'test/orbit-backups' 'backup-2026-10-07_0130' $true
    $deletesBefore = (Get-FakeCalls 'release delete').Count
    $r = Invoke-Ps $Push ($common + $okRepo)
    $deleted = @(Get-FakeCalls 'release delete' | Select-Object -Skip $deletesBefore | ForEach-Object { ($_ -split ' ')[2] })
    $expected = @(1..10 | ForEach-Object { 'backup-' + ([datetime]'2026-08-20').AddDays($_).ToString('yyyy-MM-dd') + '_0130' })
    $retDeleted = @($deleted | Where-Object { $_ -ne 'backup-2026-10-07_0130' } | Sort-Object)
    Add-Result 'push: unfinished draft deleted first, then uploaded again' (@($deleted | Where-Object { $_ -eq 'backup-2026-10-07_0130' }).Count -eq 1 -and @(Get-FakeRels 'test/orbit-backups' | Where-Object { $_.tagName -eq 'backup-2026-10-07_0130' -and -not $_.isDraft }).Count -eq 1)
    Add-Result 'push: retention deletes exactly 2026-08-21..08-30 (keeps 14 days + first of Aug, Sep, Oct)' ($r.Code -eq 0 -and (($retDeleted -join ',') -eq (($expected | Sort-Object) -join ','))) "deleted $($retDeleted.Count)"
    $left = @(Get-FakeRels 'test/orbit-backups' | ForEach-Object tagName)
    Add-Result 'push: other releases (v1.0) never touched; 15 backups left' ($left -contains 'v1.0' -and @($left | Where-Object { $_ -like 'backup-*' }).Count -eq 15) "left $($left.Count)"
    Add-Result 'push: deletions use --cleanup-tag --yes' (@(Get-FakeCalls 'release delete' | Where-Object { $_ -notmatch '--cleanup-tag' -or $_ -notmatch '--yes' }).Count -eq 0)

    $r = Invoke-Ps $Push ($common + $okRepo + @('-Backup', '2026-09-01_0130'))
    Add-Result 'push -Backup with a folder that is not here -> setup error' ($r.Code -eq 2) "exit $($r.Code)"

    # restore
    $gcommon = @('-Repo', 'test/orbit-backups', '-GhPath', $FakeGh)
    $r = Invoke-Ps $Get ($gcommon + @('-List'))
    Add-Result 'restore -List: backups newest first, other releases hidden' ($r.Code -eq 0 -and $r.Out -match 'backup-2026-10-07_0130' -and $r.Out -notmatch 'v1\.0' -and $r.Out.IndexOf('backup-2026-10-07_0130') -lt $r.Out.IndexOf('backup-2026-10-03_0130')) "exit $($r.Code)"
    $rest = Join-Path $Root 'restore'
    $r = Invoke-Ps $Get ($gcommon + @('-Tag', '2026-10-05_0130', '-Destination', $rest, '-PassphrasePath', $pp))
    $rd = Join-Path $rest '2026-10-05_0130'
    $d2 = $(if (Test-Path $rd) { Compare-OrbitBakHashList -Expected (Get-OrbitBakHashList (Join-Path $broot '2026-10-05_0130')) -Actual (Get-OrbitBakHashList $rd) } else { @('not restored') })
    Add-Result 'restore -Tag: downloaded, decrypted, same files as the backup folder' ($r.Code -eq 0 -and $r.Out -match 'RESULT: OK' -and $r.Out -match 'SHA-256 matches the release notes' -and $d2.Count -eq 0) "exit $($r.Code) $($d2 -join '; ')"
    Add-Result 'restore: folder private (user, SYSTEM, Administrators), no temp folder left' ((Test-Path $rd) -and (Test-OnlySids $rd @($me, 'S-1-5-18', 'S-1-5-32-544')) -and @(Get-ChildItem -LiteralPath $rest -Force -Filter '.orbit-restore-*').Count -eq 0)
    $r = Invoke-Ps $Get ($gcommon + @('-Tag', '2026-10-05_0130', '-Destination', $rest, '-PassphrasePath', $pp))
    Add-Result 'restore: an existing target folder is never overwritten' ($r.Code -eq 2 -and $r.Out -match 'already exists') "exit $($r.Code)"
    $r = Invoke-Ps $Get ($gcommon + @('-Destination', $rest, '-PassphrasePath', $pp))
    Add-Result 'restore without -Tag: the newest backup' ($r.Code -eq 0 -and (Test-Path (Join-Path $rest '2026-10-07_0130'))) "exit $($r.Code)"
    $r = Invoke-Ps $Get ($gcommon + @('-Tag', 'backup-2026-10-04_0131', '-Destination', $rest, '-PassphrasePath', $ppW))
    Add-Result 'restore: wrong passphrase refused, nothing unpacked' ($r.Code -eq 1 -and $r.Out -match 'Wrong passphrase' -and -not (Test-Path (Join-Path $rest '2026-10-04_0131')) -and @(Get-ChildItem -LiteralPath $rest -Force -Filter '.orbit-restore-*').Count -eq 0) "exit $($r.Code)"

    $local = Join-Path $Root 'manual'; New-Item -ItemType Directory -Path $local | Out-Null
    $mf = Join-Path $local (Get-OrbitBakAssetName '2026-10-04_0131')
    Copy-Item -LiteralPath (Join-Path $FakeDir "assets\backup-2026-10-04_0131\$(Get-OrbitBakAssetName '2026-10-04_0131')") -Destination $mf
    $r = Invoke-Ps $Get @('-File', $mf, '-Destination', (Join-Path $Root 'restore-file'), '-PassphrasePath', $pp)
    Add-Result 'restore -File (downloaded in a browser, no gh needed)' ($r.Code -eq 0 -and (Test-Path (Join-Path $Root 'restore-file\2026-10-04_0131\SHA256SUMS'))) "exit $($r.Code)"
    Switch-Byte -Path $mf -Offset 5000
    $r = Invoke-Ps $Get @('-File', $mf, '-Destination', (Join-Path $Root 'restore-bad'), '-PassphrasePath', $pp)
    Add-Result 'restore -File: a changed file is refused by the HMAC tag' ($r.Code -eq 1 -and $r.Out -match 'changed or damaged' -and -not (Test-Path (Join-Path $Root 'restore-bad\2026-10-04_0131'))) "exit $($r.Code)"
    Switch-Byte -Path (Join-Path $FakeDir "assets\backup-2026-10-03_0130\$(Get-OrbitBakAssetName '2026-10-03_0130')") -Offset 7000
    $r = Invoke-Ps $Get ($gcommon + @('-Tag', '2026-10-03_0130', '-Destination', $rest, '-PassphrasePath', $pp))
    Add-Result 'restore: a download that differs from the release-notes SHA-256 is refused' ($r.Code -eq 1 -and $r.Out -match 'release notes say' -and -not (Test-Path (Join-Path $rest '2026-10-03_0130'))) "exit $($r.Code)"
    $vd = Join-Path $Root 'verify-only'; New-Item -ItemType Directory -Path $vd | Out-Null
    $r = Invoke-Ps $Get ($gcommon + @('-VerifyOnly', '-Destination', $vd, '-PassphrasePath', $pp))
    Add-Result 'restore -VerifyOnly: test restore of the newest, nothing kept' ($r.Code -eq 0 -and $r.Out -match 'Nothing was kept' -and @(Get-ChildItem -LiteralPath $vd -Force).Count -eq 0) "exit $($r.Code)"

    # task + passphrase switches without side effects
    $taskName = "Orbit backup to GitHub ($env:USERNAME)"
    $hadTask = [bool](Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)
    $r = Invoke-Ps $Push ($common + $okRepo + @('-RegisterTask', '-WhatIf'))
    $hasTask = [bool](Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)
    Add-Result 'push -RegisterTask -WhatIf: shows the daily 02:30 task (pull first), registers nothing' ($r.Code -eq 0 -and $r.Out -match 'daily at 02:30' -and $r.Out -match '-PullFirst' -and $hadTask -eq $hasTask) "exit $($r.Code)"
    $newPp = Join-Path $Root 'pp-new\passphrase.dpapi'
    $r = Invoke-Ps $Push (@('-SetPassphrase', '-WhatIf', '-PassphrasePath', $newPp))
    Add-Result 'push -SetPassphrase -WhatIf: saves nothing' ($r.Code -eq 0 -and -not (Test-Path $newPp)) "exit $($r.Code)"

    # ============================================================ 3. the passphrases never show up
    $haystack = $script:AllOutput.ToString()
    foreach ($f in @($logFile, (Join-Path $FakeDir 'calls.log'), (Join-Path $FakeDir 'state.json'))) { if (Test-Path $f) { $haystack += [IO.File]::ReadAllText($f) } }
    Add-Result 'no passphrase in any output, log or GitHub record' ($haystack.IndexOf($Pass) -lt 0 -and $haystack.IndexOf($Wrong) -lt 0) "$($haystack.Length) characters searched"
} catch {
    Add-Result 'test run' $false "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
} finally {
    $env:ORBIT_FAKE_GH_DIR = $oldFakeEnv
    if ($Keep) { Write-Host "Kept: $Root" } else { Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue }
}

$fails = @($script:Results | Where-Object { $_.Result -eq 'FAIL' }).Count
Write-Host ''
Write-Host ('{0} tests, {1} passed, {2} failed' -f $script:Results.Count, ($script:Results.Count - $fails), $fails) -ForegroundColor $(if ($fails) { 'Red' } else { 'Green' })
if ($fails) { exit 1 }
exit 0
