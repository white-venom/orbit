#Requires -Version 5.1
<#
.SYNOPSIS
    Keeps a second, encrypted copy of the nightly Orbit backups on GitHub, as release assets in a separate PRIVATE repo.
    Operator (no admin).

.DESCRIPTION
    For every backup folder in -BackupRoot (<yyyy-MM-dd_HHmm>, pulled from the VM by Pull-OrbitBackup.ps1) that is not
    on GitHub yet and that retention keeps:
      1. checks the folder against its SHA256SUMS and makes a hash list of every file,
      2. zips it and encrypts the zip (AES-256-CBC + HMAC-SHA256; key from the backup passphrase with PBKDF2-SHA256,
         600,000 iterations, random salt and IV; file format at the top of OrbitBackup.Common.ps1),
      3. uploads it as release backup-<stamp> (gh release create; the notes hold the file's SHA-256),
      4. downloads it again, checks the SHA-256, decrypts it into a temporary folder and compares every file with the
         hash list. A copy that fails this is deleted from GitHub again, and the run ends with exit code 1.
    Then retention: keeps the newest backup of each of the 14 most recent days and the first backup of each of the
    12 most recent months, and deletes the other backup-* releases (gh release delete --cleanup-tag). Releases with
    other tags are never touched.

    It refuses to upload unless the repo exists and is PRIVATE. The passphrase is chosen once with -SetPassphrase and
    saved DPAPI-protected for this Windows user only; it is never printed or logged. Keep a copy OFF this PC.
    Temporary files live in <BackupRoot>\..\github-work (current user, SYSTEM and Administrators only) and are deleted
    after each backup. Log: <BackupRoot>\..\logs\github-backup.log.

    Exit codes: 0 = OK (or nothing to do), 1 = a backup, the pull or a retention step failed, 2 = setup problem
    (no passphrase, gh missing or not signed in, repo missing or not private).

.EXAMPLE
    .\Push-OrbitBackupToGitHub.ps1 -SetPassphrase        # once: choose the passphrase (asked twice)
    .\Push-OrbitBackupToGitHub.ps1 -TestPassphrase       # check that your written copy matches the saved one
    .\Push-OrbitBackupToGitHub.ps1 -WhatIf               # show the plan, change nothing
    .\Push-OrbitBackupToGitHub.ps1                       # upload what is missing, verify, apply retention
    .\Push-OrbitBackupToGitHub.ps1 -Backup 2026-10-05_0130
    .\Push-OrbitBackupToGitHub.ps1 -RegisterTask         # daily 02:30: Pull-OrbitBackup.ps1, then this (asks for your Windows password)
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$BackupRoot = 'C:\Orbit-Backups\backups',
    [string]$Repo = 'white-venom/orbit-backups',
    [string]$Backup = '',
    [ValidateRange(1, 365)][int]$KeepDaily = 14,
    [ValidateRange(0, 120)][int]$KeepMonthly = 12,
    [string]$PassphrasePath = '',
    [string]$WorkDir = '',
    [string]$LogPath = '',
    [string]$GhPath = '',
    [switch]$PullFirst,
    [switch]$SetPassphrase,
    [switch]$TestPassphrase,
    [switch]$Force,
    [switch]$RegisterTask,
    [string]$At = '02:30'
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $PSCommandPath
. (Join-Path $here 'OrbitBackup.Common.ps1')

if (-not $PassphrasePath) { $PassphrasePath = Get-OrbitBakDefaultPassphrasePath }
$BackupRoot = [IO.Path]::GetFullPath($BackupRoot)
$baseDir = Split-Path -Parent $BackupRoot
if (-not $WorkDir) { $WorkDir = Join-Path $baseDir 'github-work' }
if (-not $LogPath) { $LogPath = Join-Path $baseDir 'logs\github-backup.log' }
$isWhatIf = [bool]$WhatIfPreference
$psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$taskName = "Orbit backup to GitHub ($env:USERNAME)"

function Write-Log([string]$Message, [string]$Level = 'INFO') {
    $line = '{0} {1} {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    $color = switch ($Level) { 'OK' { 'Green' } 'WARN' { 'Yellow' } 'FAIL' { 'Red' } 'ERROR' { 'Red' } default { 'Gray' } }
    Write-Host $line -ForegroundColor $color
    if ($isWhatIf) { return }
    try {
        $d = Split-Path -Parent $LogPath
        if (-not (Test-Path -LiteralPath $d)) { [void][IO.Directory]::CreateDirectory($d) }
        [IO.File]::AppendAllText($LogPath, $line + "`r`n", (New-Object Text.UTF8Encoding($false)))
    } catch { }
}

function Remove-BackupRelease([string]$Tag) {
    # Deletes a release and its tag. A draft may have no tag yet: then the release being gone is enough.
    $r = Invoke-OrbitBakGh @('release', 'delete', $Tag, '-R', $Repo, '--cleanup-tag', '--yes')
    if ($r.Code -eq 0) { return $true }
    $v = Invoke-OrbitBakGh @('release', 'view', $Tag, '-R', $Repo, '--json', 'tagName')
    if ($v.Code -ne 0) { return $true }
    Write-Log "Could not delete release ${Tag}: $(($r.Out + ' ' + $r.Err).Trim())" 'ERROR'
    return $false
}

# ============================================================ -SetPassphrase
if ($SetPassphrase) {
    if ($isWhatIf) { Write-Host "Would ask for the backup passphrase twice and save it (DPAPI, user $env:USERNAME only) to $PassphrasePath"; exit 0 }
    Write-Host "Choose the backup passphrase: at least $($script:OrbitBakMinPassLen) characters. Five or more random words are strong and easy to type."
    $p1 = Read-Host -AsSecureString -Prompt 'New backup passphrase'
    $p2 = Read-Host -AsSecureString -Prompt 'Type it again'
    try { Save-OrbitBakPassphrase -Path $PassphrasePath -First $p1 -Second $p2 -Force:$Force }
    catch { Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red; exit 2 }
    finally { if ($p1) { $p1.Dispose() }; if ($p2) { $p2.Dispose() } }
    Write-Host "Saved for Windows user $env:USERNAME on this PC only (DPAPI; only this user can read the file): $PassphrasePath" -ForegroundColor Green
    Write-Host ''
    Write-Host 'IMPORTANT: keep a copy of the passphrase OFF this PC now: in a password manager on your phone, or on paper in the office safe.' -ForegroundColor Yellow
    Write-Host '  Without it nobody can open the copies on GitHub, and the copy saved here dies with this PC.' -ForegroundColor Yellow
    Write-Host '  Check your written copy any time with: .\Push-OrbitBackupToGitHub.ps1 -TestPassphrase'
    exit 0
}

# ============================================================ -TestPassphrase
if ($TestPassphrase) {
    try { $saved = Read-OrbitBakPassphrase -Path $PassphrasePath } catch { Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red; exit 2 }
    $typed = Read-Host -AsSecureString -Prompt 'Type your written copy of the backup passphrase'
    $same = Test-OrbitBakPassphraseEqual $saved $typed
    $saved.Dispose(); $typed.Dispose()
    if ($same) { Write-Host 'MATCH: your copy is the saved passphrase. Keep it safe, off this PC.' -ForegroundColor Green; exit 0 }
    Write-Host 'NO MATCH: your copy is NOT the saved passphrase. Find the right one; if it is lost, choose a new one with -SetPassphrase -Force (the copies already on GitHub stay locked with the old one).' -ForegroundColor Red
    exit 1
}

# ============================================================ -RegisterTask
if ($RegisterTask) {
    try { $ghExe = Resolve-OrbitBakGh -GhPath $GhPath } catch { Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red; exit 2 }
    $who = "$env:USERDOMAIN\$env:USERNAME"
    $argList = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$PSCommandPath`" -PullFirst -BackupRoot `"$BackupRoot`" -Repo $Repo -GhPath `"$ghExe`""
    if ($KeepDaily -ne 14) { $argList += " -KeepDaily $KeepDaily" }
    if ($KeepMonthly -ne 12) { $argList += " -KeepMonthly $KeepMonthly" }
    if ($PassphrasePath -ne (Get-OrbitBakDefaultPassphrasePath)) { $argList += " -PassphrasePath `"$PassphrasePath`"" }
    if ($isWhatIf) {
        Write-Host "Would register the task '$taskName' for $who, daily at $At, also while signed out:"
        Write-Host "  $psExe $argList"
        exit 0
    }
    # The nightly run needs both; check them now rather than at 02:30.
    try { $p = Read-OrbitBakPassphrase -Path $PassphrasePath; $p.Dispose() } catch { Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red; exit 2 }
    try { [void](Assert-OrbitBakPrivateRepo -Repo $Repo) } catch { Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red; exit 2 }
    if (-not (Test-Path -LiteralPath (Join-Path $here 'Pull-OrbitBackup.ps1'))) { Write-Host "WARNING: Pull-OrbitBackup.ps1 is not next to this script; the task will only upload what is already in $BackupRoot." -ForegroundColor Yellow }

    $action = New-ScheduledTaskAction -Execute $psExe -Argument $argList
    $trigger = New-ScheduledTaskTrigger -Daily -At $At
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 4) -MultipleInstances IgnoreNew
    Write-Host "The task runs every day at $At, also while you are signed out, so Windows needs your password once."
    Write-Host 'It goes straight to Windows Task Scheduler; this script does not store it. (After you change your Windows password, run -RegisterTask again.)'
    $pw = Read-Host -AsSecureString -Prompt "Windows password of $who"
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw)
    $failed = $null
    try {
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -User $who `
            -Password ([Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)) -RunLevel Limited -Force | Out-Null
    } catch { $failed = $_.Exception.Message }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr); $pw.Dispose() }
    if (-not $failed) {
        Write-Host "Registered the daily task '$taskName' at $At (pull from the VM, then the encrypted copy to GitHub)." -ForegroundColor Green
        Write-Host "Try it now: Start-ScheduledTask -TaskName '$taskName'   then read $LogPath"
        Write-Host 'The separate "Orbit backup pull" task is not needed next to this one (if it exists it does no harm).'
        exit 0
    }
    if ($failed -match '0x8007052E|user name or password is incorrect') {
        Write-Host 'Windows says the user name or password is wrong. Nothing was registered; run -RegisterTask again.' -ForegroundColor Red
        exit 1
    }
    $quoted = $argList -replace "'", "''"
    Write-Host "Windows refused to register the task: $failed" -ForegroundColor Red
    Write-Host 'Ask an admin to run these lines in an admin PowerShell window on this PC (you type your own Windows password when it asks):' -ForegroundColor Yellow
    Write-Host ''
    Write-Host "`$a = New-ScheduledTaskAction -Execute '$psExe' -Argument '$quoted'"
    Write-Host "`$t = New-ScheduledTaskTrigger -Daily -At '$At'"
    Write-Host "`$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 4) -MultipleInstances IgnoreNew"
    Write-Host "`$c = Get-Credential -UserName '$who' -Message 'Windows password of $env:USERNAME'"
    Write-Host "Register-ScheduledTask -TaskName '$taskName' -Action `$a -Trigger `$t -Settings `$s -User `$c.UserName -Password `$c.GetNetworkCredential().Password -RunLevel Limited -Force"
    Write-Host ''
    Write-Host "If the task later shows Last Run Result 0x80070569, the admin also gives $who the right 'Log on as a batch job' (secpol.msc > Local Policies > User Rights Assignment)."
    exit 1
}

# ============================================================ the run
function Invoke-BackupRun {
    Write-Log "Run started: backups in $BackupRoot -> GitHub repo $Repo (keep $KeepDaily daily + $KeepMonthly monthly)$(if ($isWhatIf) { ' [WhatIf: nothing is changed]' })"
    $code = 0
    try { [void](Resolve-OrbitBakGh -GhPath $GhPath) } catch { Write-Log $_.Exception.Message 'ERROR'; return 2 }

    if ($PullFirst) {
        $pull = Join-Path $here 'Pull-OrbitBackup.ps1'
        if ($isWhatIf) { Write-Log "Would first run Pull-OrbitBackup.ps1 -Destination $BackupRoot" }
        elseif (-not (Test-Path -LiteralPath $pull)) { Write-Log "Pull-OrbitBackup.ps1 not found next to this script; uploading what is already in $BackupRoot." 'WARN'; $code = 1 }
        else {
            Write-Log 'Pulling new backups from the VM (Pull-OrbitBackup.ps1)'
            $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
            try { $o = & $psExe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $pull -Destination $BackupRoot 2>&1; $pc = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
            foreach ($l in @($o)) { if ("$l".Trim()) { Write-Log "  pull: $l" } }
            if ($pc -ne 0) { Write-Log "Pull-OrbitBackup.ps1 ended with exit code $pc; uploading what is already here." 'WARN'; $code = 1 }
        }
    }

    $pass = $null
    try { $pass = Read-OrbitBakPassphrase -Path $PassphrasePath }
    catch { if ($isWhatIf) { Write-Log $_.Exception.Message 'WARN' } else { Write-Log $_.Exception.Message 'ERROR'; return 2 } }

    try { [void](Assert-OrbitBakPrivateRepo -Repo $Repo) } catch { Write-Log $_.Exception.Message 'ERROR'; return 2 }
    Write-Log "GitHub repo $Repo exists and is private."

    if (-not (Test-Path -LiteralPath $BackupRoot -PathType Container)) { Write-Log "Backup folder not found: $BackupRoot" 'ERROR'; return 2 }
    try { $remote = @(Get-OrbitBakReleases -Repo $Repo) } catch { Write-Log $_.Exception.Message 'ERROR'; return 1 }
    $published = @($remote | Where-Object { -not $_.IsDraft })
    $drafts = @($remote | Where-Object { $_.IsDraft })
    $onGitHub = @($published | ForEach-Object { $_.Stamp })

    $local = @(Get-ChildItem -LiteralPath $BackupRoot -Directory | Where-Object {
            $_.Name -match $script:OrbitBakStampRegex -and (ConvertTo-OrbitBakStamp $_.Name) -and (Test-Path -LiteralPath (Join-Path $_.FullName 'SHA256SUMS'))
        } | Sort-Object Name)
    if ($Backup) {
        $want = ConvertTo-OrbitBakStamp $Backup
        $local = @($local | Where-Object { $_.Name -eq $want })
        if (-not $want -or $local.Count -eq 0) { Write-Log "Backup folder '$Backup' not found in $BackupRoot (or it has no SHA256SUMS)." 'ERROR'; return 2 }
    }
    $plan = @(Get-OrbitBakRetention -Stamps (@($onGitHub) + @($local | ForEach-Object { $_.Name })) -KeepDaily $KeepDaily -KeepMonthly $KeepMonthly)
    $keep = @{}
    foreach ($p in $plan) { if ($p.Keep) { $keep[$p.Stamp] = $p.Reason } }
    $toUpload = @($local | Where-Object { $onGitHub -notcontains $_.Name -and $keep.ContainsKey($_.Name) })
    $tooOld = @($local | Where-Object { $onGitHub -notcontains $_.Name -and -not $keep.ContainsKey($_.Name) })

    if ($isWhatIf) {
        $planDelete = @($plan | Where-Object { -not $_.Keep -and $onGitHub -contains $_.Stamp })
        Write-Host ''
        Write-Host "PLAN for $Repo (nothing is changed):"
        Write-Host "  Upload + verify ($($toUpload.Count)): $(if ($toUpload) { ($toUpload | ForEach-Object { $_.Name }) -join ', ' } else { 'nothing new' })"
        Write-Host "  Already on GitHub: $($published.Count)"
        if ($drafts) { Write-Host "  Unfinished uploads (drafts), deleted first: $(($drafts | ForEach-Object { $_.Tag }) -join ', ')" }
        if ($tooOld) { Write-Host "  Not uploaded, older than what retention keeps: $(($tooOld | ForEach-Object { $_.Name }) -join ', ')" }
        Write-Host "  Delete from GitHub (retention) ($($planDelete.Count)): $(if ($planDelete) { ($planDelete | ForEach-Object { Get-OrbitBakTag $_.Stamp }) -join ', ' } else { 'none' })"
        Write-Host '  Keep on GitHub after this run:'
        foreach ($p in @($plan | Where-Object { $_.Keep })) { Write-Host ("    {0}  ({1})" -f (Get-OrbitBakTag $p.Stamp), $p.Reason) }
        if (-not $pass) { Write-Host '  NOTE: no usable passphrase yet, so a real run would stop. Run -SetPassphrase first.' -ForegroundColor Yellow }
        return 0
    }

    # One run at a time; leftovers of a broken run (they may hold a plain zip) are removed first.
    $work = New-OrbitBakPrivateDirectory -Path $WorkDir
    $lockPath = Join-Path $work '.lock'
    try { $lock = New-Object IO.FileStream -ArgumentList $lockPath, ([IO.FileMode]::OpenOrCreate), ([IO.FileAccess]::ReadWrite), ([IO.FileShare]::None) }
    catch { Write-Log "Another run is still working ($lockPath is in use). Stopping." 'ERROR'; return 1 }
    $uploaded = 0; $failed = 0; $deleted = 0; $kept = 0
    try {
        foreach ($old in @(Get-ChildItem -LiteralPath $work -Force | Where-Object { $_.Name -ne '.lock' })) { Remove-OrbitBakPath $old.FullName }

        foreach ($d in $drafts) {
            Write-Log "Deleting $($d.Tag): an unfinished upload (draft) from an earlier run."
            if (-not (Remove-BackupRelease $d.Tag)) { $code = 1 }
        }
        foreach ($s in $tooOld) { Write-Log "Not uploading $($s.Name): retention would delete it right away (older than the $KeepDaily daily and not a kept monthly)." }
        if ($toUpload.Count -eq 0) { Write-Log 'Nothing new to upload.' }

        foreach ($dir in $toUpload) {
            $stamp = $dir.Name
            $tag = Get-OrbitBakTag $stamp
            $assetName = Get-OrbitBakAssetName $stamp
            $assetPath = Join-Path $work $assetName
            $verifyDir = Join-Path $work ('verify-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
            $created = $false
            try {
                $problems = Test-OrbitBakSha256Sums -Path $dir.FullName
                if ($problems.Count -gt 0) { throw "the local folder fails its own SHA256SUMS check ($($problems -join '; ')); not uploaded" }
                $hashes = Get-OrbitBakHashList -Path $dir.FullName
                New-OrbitBakArchive -SourceDir $dir.FullName -OutputPath $assetPath -Passphrase $pass -WorkDir $work
                $size = (Get-Item -LiteralPath $assetPath).Length
                if ($size -gt $script:OrbitBakMaxAsset) { throw "the encrypted file is $size bytes; GitHub takes at most 2 GiB per file" }
                $sha = Get-OrbitBakFileSha256 $assetPath
                $notes = "Encrypted Orbit backup $stamp ($($hashes.Count) files).`nsha256: $sha`nsize: $size bytes`nFormat ORBITBAK v1: AES-256-CBC + HMAC-SHA256, key from PBKDF2-SHA256 ($($script:OrbitBakIterations) iterations).`nOpen it with infra/host/Get-OrbitBackupFromGitHub.ps1 and the backup passphrase."
                $r = Invoke-OrbitBakGh @('release', 'create', $tag, $assetPath, '-R', $Repo, '--title', "Orbit backup $stamp", '--notes', $notes)
                if ($r.Code -ne 0) {
                    $created = $true   # a draft may be left behind; remove it below
                    throw "upload failed: $(($r.Out + ' ' + $r.Err).Trim())"
                }
                $created = $true
                Write-Log "Uploaded $tag ($size bytes, SHA-256 $sha). Checking the copy on GitHub..."

                New-OrbitBakPrivateDirectory -Path $verifyDir | Out-Null
                $dl = Save-OrbitBakReleaseAsset -Repo $Repo -Tag $tag -AssetName $assetName -Directory $verifyDir
                $dlSha = Get-OrbitBakFileSha256 $dl
                if ($dlSha -ne $sha) { throw "the copy downloaded from GitHub has SHA-256 $dlSha, the uploaded file had $sha" }
                $unpacked = Join-Path $verifyDir 'unpacked'
                Expand-OrbitBakArchive -ArchivePath $dl -Destination $unpacked -Passphrase $pass -WorkDir $verifyDir
                $diff = Compare-OrbitBakHashList -Expected $hashes -Actual (Get-OrbitBakHashList -Path $unpacked)
                if ($diff.Count -gt 0) { throw "the decrypted copy differs from the backup folder: $($diff -join '; ')" }
                $sumProblems = Test-OrbitBakSha256Sums -Path $unpacked
                if ($sumProblems.Count -gt 0) { throw "the decrypted copy fails SHA256SUMS: $($sumProblems -join '; ')" }
                Write-Log "Verified $tag : downloaded again, SHA-256 matches, decrypted, all $($hashes.Count) files match." 'OK'
                $uploaded++
            } catch {
                $failed++; $code = 1
                Write-Log "Backup $stamp NOT copied: $($_.Exception.Message)" 'FAIL'
                if ($created) {
                    if (Remove-BackupRelease $tag) { Write-Log "No copy of $tag is left on GitHub (an unchecked copy is never kept). The next run tries again." 'WARN' }
                }
            } finally {
                Remove-OrbitBakPath $assetPath
                Remove-OrbitBakPath $verifyDir
            }
        }

        # Retention, worked out from what is really on GitHub now.
        try {
            $now = @(Get-OrbitBakReleases -Repo $Repo | Where-Object { -not $_.IsDraft })
            $final = @(Get-OrbitBakRetention -Stamps @($now | ForEach-Object { $_.Stamp }) -KeepDaily $KeepDaily -KeepMonthly $KeepMonthly)
            foreach ($p in @($final | Where-Object { -not $_.Keep })) {
                $t = Get-OrbitBakTag $p.Stamp
                if (Remove-BackupRelease $t) { Write-Log "Deleted $t (retention: older than the $KeepDaily daily and not a kept monthly)."; $deleted++ } else { $code = 1 }
            }
            $kept = @($final | Where-Object { $_.Keep }).Count
        } catch { Write-Log "Retention step failed: $($_.Exception.Message)" 'ERROR'; $code = 1 }
    } finally {
        $lock.Dispose()
        Remove-Item -LiteralPath $lockPath -Force -ErrorAction SilentlyContinue
        if ($pass) { $pass.Dispose() }
    }

    if ($code -eq 0) {
        Write-Log "RESULT: OK - uploaded and verified $uploaded, deleted $deleted old, $kept backup(s) on GitHub." 'OK'
    } else {
        Write-Log "RESULT: FAIL - $failed backup(s) failed, uploaded and verified $uploaded, deleted $deleted old, $kept on GitHub. See the lines above (log: $LogPath)." 'FAIL'
    }
    return $code
}

$exitCode = 2
try { $exitCode = [int](Invoke-BackupRun | Select-Object -Last 1) }
catch { Write-Log "Unexpected error: $($_.Exception.Message)" 'ERROR'; Write-Log 'RESULT: FAIL' 'FAIL'; $exitCode = 1 }
exit $exitCode
