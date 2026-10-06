#Requires -Version 5.1
<#
.SYNOPSIS
    Gets an Orbit backup back from its encrypted copy on GitHub: download, check, decrypt, unpack. Operator, no admin.

.DESCRIPTION
    Works on any Windows PC with the GitHub CLI signed in to an account that can read the backup repo, so also on a
    new machine when this PC is dead. The passphrase is asked for, unless this Windows user on this PC has the saved
    copy from Push-OrbitBackupToGitHub.ps1 -SetPassphrase (and -AskPassphrase is not given).
      1. gh release download of backup-<stamp> (or -File: a .orbitbak already downloaded, e.g. in the browser)
      2. SHA-256 of the file against the release notes
      3. passphrase check, then the HMAC-SHA256 tag over the whole file (a changed or damaged file is refused before
         anything is decrypted)
      4. decrypt and unpack into <Destination>\<stamp> (only you, SYSTEM and Administrators can read it: it holds the
         server's secrets), then check it against its SHA256SUMS
    Then restore that folder into the Orbit VM: docs/setup/03-inside-vm.md, section 8 ("Restore from GitHub").
    Temporary files (the download, the decrypted zip) are deleted at the end.

    Exit codes: 0 = OK, 1 = download, check or decrypt failed (wrong passphrase, changed file, ...), 2 = setup problem.

.EXAMPLE
    .\Get-OrbitBackupFromGitHub.ps1 -List                                  # the backups on GitHub, newest first
    .\Get-OrbitBackupFromGitHub.ps1                                        # the newest one -> C:\Orbit-Restore\<stamp>
    .\Get-OrbitBackupFromGitHub.ps1 -Tag 2026-10-05_0130 -Destination D:\Orbit-Restore
    .\Get-OrbitBackupFromGitHub.ps1 -File .\orbit-backup-2026-10-05_0130.orbitbak
    .\Get-OrbitBackupFromGitHub.ps1 -VerifyOnly                            # a test restore of the newest one; nothing is kept
#>
[CmdletBinding()]
param(
    [string]$Repo = 'white-venom/orbit-backups',
    [switch]$List,
    [string]$Tag = '',
    [string]$File = '',
    [string]$Destination = 'C:\Orbit-Restore',
    [switch]$VerifyOnly,
    [switch]$AskPassphrase,
    [string]$PassphrasePath = '',
    [string]$GhPath = ''
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $PSCommandPath
. (Join-Path $here 'OrbitBackup.Common.ps1')
if (-not $PassphrasePath) { $PassphrasePath = Get-OrbitBakDefaultPassphrasePath }
$destinationGiven = $PSBoundParameters.ContainsKey('Destination')

function Say([string]$Message, [string]$Color = 'Gray') { Write-Host $Message -ForegroundColor $Color }
function Stop-Restore([string]$Message, [int]$Code = 1) { Say "RESULT: FAIL - $Message" 'Red'; return $Code }

function Get-RepoOrStop {
    $s = Get-OrbitBakRepoState -Repo $Repo
    if (-not $s.Exists) {
        switch ($s.Problem) {
            'missing' { Say "The GitHub repo $Repo was not found (or this GitHub login cannot read it). Sign in with an account that has access: gh auth login" 'Red' }
            'auth'    { Say 'The GitHub CLI is not signed in. Run: gh auth login' 'Red' }
            default   { Say "Cannot read the GitHub repo ${Repo}: $($s.Detail)" 'Red' }
        }
        return $false
    }
    if ($s.Visibility -ne 'PRIVATE') { Say "WARNING: $Repo is $($s.Visibility), not PRIVATE. Make it private: gh repo edit $Repo --visibility private --accept-visibility-change-consequences" 'Yellow' }
    return $true
}

function Invoke-Restore {
    if (-not $File) {
        try { [void](Resolve-OrbitBakGh -GhPath $GhPath) } catch { return (Stop-Restore $_.Exception.Message 2) }
        if (-not (Get-RepoOrStop)) { return 2 }
    }

    if ($List) {
        if ($File) { return (Stop-Restore '-List reads GitHub; leave out -File.' 2) }
        $rel = @(Get-OrbitBakReleases -Repo $Repo)
        if ($rel.Count -eq 0) { Say "No backups in $Repo yet." 'Yellow'; return 0 }
        Say "Backups in $Repo (newest first):"
        foreach ($r in $rel) {
            $when = [datetime]::ParseExact($r.Stamp, 'yyyy-MM-dd_HHmm', [Globalization.CultureInfo]::InvariantCulture).ToString('ddd dd MMM yyyy HH:mm')
            Say ("  {0}   {1}{2}" -f $r.Tag, $when, $(if ($r.IsDraft) { '   (unfinished upload, do not use)' } else { '' }))
        }
        Say "$(@($rel | Where-Object { -not $_.IsDraft }).Count) usable backup(s). Get one with: .\Get-OrbitBackupFromGitHub.ps1 -Tag <stamp>"
        return 0
    }

    # Where things go. -VerifyOnly without -Destination works in %TEMP%.
    if ($VerifyOnly -and -not $destinationGiven) { $Destination = $env:TEMP }
    $destRoot = [IO.Path]::GetFullPath($Destination)
    if (-not (Test-Path -LiteralPath $destRoot)) { New-Item -ItemType Directory -Path $destRoot -Force | Out-Null }
    $stage = New-OrbitBakPrivateDirectory -Path (Join-Path $destRoot ('.orbit-restore-' + [guid]::NewGuid().ToString('N').Substring(0, 8)))
    $pass = $null
    try {
        # 1. the encrypted file
        $expectedSha = ''
        if ($File) {
            if (-not (Test-Path -LiteralPath $File -PathType Leaf)) { return (Stop-Restore "File not found: $File" 2) }
            $src = (Resolve-Path -LiteralPath $File).ProviderPath
            $stamp = ConvertTo-OrbitBakStamp (Split-Path -Leaf $src)
            if (-not $stamp) { $stamp = 'restored-' + (Get-Date -Format 'yyyy-MM-dd_HHmm') }
            Say "Using the local file $src"
        } else {
            if ($Tag) {
                $stamp = ConvertTo-OrbitBakStamp $Tag
                if (-not $stamp) { return (Stop-Restore "'$Tag' is not a backup name (expected backup-yyyy-MM-dd_HHmm or yyyy-MM-dd_HHmm). See -List." 2) }
            } else {
                $newest = @(Get-OrbitBakReleases -Repo $Repo | Where-Object { -not $_.IsDraft }) | Select-Object -First 1
                if (-not $newest) { return (Stop-Restore "No backups in $Repo." 2) }
                $stamp = $newest.Stamp
                Say "Newest backup on GitHub: $($newest.Tag)"
            }
            $tagName = Get-OrbitBakTag $stamp
            try { $info = Get-OrbitBakReleaseInfo -Repo $Repo -Tag $tagName } catch { return (Stop-Restore $_.Exception.Message 2) }
            if ($info.IsDraft) { return (Stop-Restore "$tagName is an unfinished upload (draft). Choose another backup (-List)." 2) }
            $assetName = Get-OrbitBakAssetName $stamp
            if (-not @($info.Assets | Where-Object { $_.Name -eq $assetName })) {
                $only = @($info.Assets | Where-Object { $_.Name -like '*.orbitbak' })
                if ($only.Count -ne 1) { return (Stop-Restore "$tagName has no $assetName file." 1) }
                $assetName = $only[0].Name
            }
            Say "Downloading $assetName from $Repo ..."
            try { $src = Save-OrbitBakReleaseAsset -Repo $Repo -Tag $tagName -AssetName $assetName -Directory $stage } catch { return (Stop-Restore $_.Exception.Message 1) }
            $expectedSha = $info.Sha256
        }

        # 2. SHA-256 against the release notes
        $sha = Get-OrbitBakFileSha256 $src
        if ($expectedSha) {
            if ($sha -ne $expectedSha) { return (Stop-Restore "The downloaded file has SHA-256 $sha, but the release notes say $expectedSha. Download it again." 1) }
            Say 'SHA-256 matches the release notes.' 'Green'
        } elseif (-not $File) {
            Say 'The release notes hold no SHA-256; the HMAC check below still proves the file is unchanged.' 'Yellow'
        }

        # 3. passphrase (saved copy of this Windows user, or typed)
        if (-not $AskPassphrase -and (Test-Path -LiteralPath $PassphrasePath)) {
            try { $pass = Read-OrbitBakPassphrase -Path $PassphrasePath; Say "Using the backup passphrase saved for $env:USERNAME on this PC." }
            catch { Say "$($_.Exception.Message) Asking for it instead." 'Yellow' }
        }
        if (-not $pass) { $pass = Read-Host -AsSecureString -Prompt 'Backup passphrase (your copy kept off the Orbit PC)' }

        # 4. decrypt + unpack + SHA256SUMS
        if ($VerifyOnly) {
            $target = Join-Path $stage 'unpacked'
        } else {
            $target = Join-Path $destRoot $stamp
            if (Test-Path -LiteralPath $target) { return (Stop-Restore "$target already exists. Choose another -Destination, or move that folder away first." 2) }
            New-OrbitBakPrivateDirectory -Path $target | Out-Null
        }
        Say 'Checking the passphrase and the file, then decrypting ...'
        try { Expand-OrbitBakArchive -ArchivePath $src -Destination $target -Passphrase $pass -WorkDir $stage }
        catch {
            if (-not $VerifyOnly) { Remove-OrbitBakPath $target }
            return (Stop-Restore $_.Exception.Message 1)
        }
        $problems = Test-OrbitBakSha256Sums -Path $target
        $count = @(Get-ChildItem -LiteralPath $target -File -Recurse -Force).Count
        if ($problems.Count -gt 0) {
            $where = $(if ($VerifyOnly) { '' } else { " The files are left in $target for a look." })
            return (Stop-Restore "decrypted, but the backup fails its own SHA256SUMS: $($problems -join '; ').$where" 1)
        }
        if ($VerifyOnly) {
            Say "RESULT: OK - backup $stamp downloads, decrypts and matches its SHA256SUMS ($count files). Nothing was kept." 'Green'
            return 0
        }
        Say "RESULT: OK - backup $stamp is in $target ($count files, SHA256SUMS OK)." 'Green'
        $restore = Join-Path $here 'Restore-OrbitBackup.ps1'
        if (Test-Path -LiteralPath $restore) {
            Say "Next: restore it into the Orbit VM with $restore and the folder $target (Get-Help $restore -Detailed shows how)."
        } else {
            Say 'Next: restore it into the Orbit VM as in docs/setup/03-inside-vm.md, section 8 ("Restore from GitHub").'
        }
        Say 'The folder holds the server secrets (.env, keys, root CA). Delete it when the restore is done.' 'Yellow'
        return 0
    } finally {
        if ($pass) { $pass.Dispose() }
        Remove-OrbitBakPath $stage
    }
}

$exitCode = 2
try { $exitCode = [int](Invoke-Restore | Select-Object -Last 1) }
catch { Say "RESULT: FAIL - unexpected error: $($_.Exception.Message)" 'Red'; $exitCode = 1 }
exit $exitCode
