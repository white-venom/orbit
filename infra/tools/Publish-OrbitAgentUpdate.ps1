#Requires -Version 5.1
<#
.SYNOPSIS
    Builds, signs and publishes an Orbit agent update (or a signed rollback) to the Orbit VM.

.DESCRIPTION
    Run on the host PC as the operator (the Windows user that created the signing key). No admin rights.

    Publish (default):
      1. New-OrbitAgentPackage.ps1 builds <PackageRoot>\<version>\ (zip + manifest.json) from agent\
         (version from agent\VERSION, committed code only unless -AllowDirty).
      2. Signs manifest.json with the DPAPI-protected key in <SecretsDir> -> manifest.sig, and checks the
         signature against agent\installer\update-pubkey.txt (the key the PCs trust).
      3. Copies the folder to the VM over SSH (127.0.0.1:2222, key ~\.ssh\orbit_ed25519) into
         /opt/orbit/agent-packages/<version>/ (never overwrites a different package of the same version).
      4. Registers it inside the backend container:
         orbit-compose exec -T orbit-backend python -m app.agent_update_cli register /srv/agent-packages/<version>
         The backend checks the signature and every hash again. Nothing is rolled out yet: that is done on
         the dashboard (Admin -> Agent updates), test PCs first.

    Rollback authorization (-RollbackTo 0.2.0 [-ValidDays 7]):
      Signs rollback.json for an already published version, so the dashboard's "Roll back" may send PCs back
      to it until the authorization expires (max 31 days). PCs refuse any older version without it.

    The private key never leaves this PC; only public, signed files are copied. sudo in the VM uses the guest
    password from the DPAPI file in <VmRoot>\secrets (sent on stdin, never printed), like Update-OrbitVM.ps1.

.EXAMPLE
    .\infra\tools\Publish-OrbitAgentUpdate.ps1 -Notes 'Fixes the idle helper on Windows 11 24H2'
.EXAMPLE
    .\infra\tools\Publish-OrbitAgentUpdate.ps1 -RollbackTo 0.2.0 -ValidDays 3
.EXAMPLE
    .\infra\tools\Publish-OrbitAgentUpdate.ps1 -NoUpload -PackageRoot $env:TEMP\pk -SecretsDir $env:TEMP\keys
    (build and sign only, e.g. for a test)
#>
[CmdletBinding()]
param(
    [string]$Version,
    [string]$Notes = '',
    [string]$RollbackTo,
    [ValidateRange(1, 31)][int]$ValidDays = 7,
    [switch]$IncludeZabbixMsi,
    [switch]$IncludeMeshAgent,
    [switch]$NoUpload,
    [switch]$UsePreviousKey,
    [Security.SecureString]$Passphrase,
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [string]$VmRoot = 'E:\Orbit-VM',
    [string]$PackageRoot,
    [string]$SecretsDir,
    [string]$AgentDir,
    [int]$SshPort = 0,
    [string]$SshKey,
    [string]$PublishedBy = $env:USERNAME,
    [switch]$SkipGitCheck,
    [switch]$AllowDirty
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
. (Join-Path $PSScriptRoot 'OrbitSigning.Common.ps1')
# $PSScriptRoot is empty inside param() defaults under 'powershell.exe -File' (PS 5.1): set defaults here.
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $AgentDir) { $AgentDir = Join-Path $Repo 'agent' }
if (-not $PackageRoot) { $PackageRoot = Join-Path $VmRoot 'agent-packages' }
if (-not $SecretsDir) { $SecretsDir = Join-Path $VmRoot 'secrets' }
if (-not $SshKey) { $SshKey = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519' }
if ($SshPort -eq 0) { $SshPort = 2222 }   # 2223 for the test VM on the Alt port set
$SshArgs = @('-o', 'BatchMode=yes', '-p', "$SshPort", '-i', $SshKey)
$ScpArgs = @('-o', 'BatchMode=yes', '-P', "$SshPort", '-i', $SshKey)
$VersionRe = '^\d{1,4}\.\d{1,4}\.\d{1,6}$'
if ($PublishedBy -notmatch '^[A-Za-z0-9._-]{1,64}$') { $PublishedBy = 'operator' }

function Step([string]$m) { Write-Host "== $m" -ForegroundColor White }

function Invoke-Native([string]$exe, [string[]]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "$exe exited with $LASTEXITCODE" }
}

function Read-GuestPassword {
    $f = Join-Path $VmRoot "secrets\$Name-guest-password.dpapi"
    if (-not (Test-Path -LiteralPath $f)) { throw "Guest password file not found: $f" }
    $sec = ConvertTo-SecureString -String (Get-Content -LiteralPath $f -Raw).Trim()
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Send-ToVm {
    # Copies $Files into the VM's /opt/orbit/agent-packages/<version>/ and runs the backend CLI.
    param([string]$Ver, [string[]]$Files, [string]$PubKeyFile, [string]$CliCommand)
    $work = Join-Path $env:TEMP 'orbit-agent-publish'
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    $remoteDir = "~/orbit-agent-upload/$Ver"
    Invoke-Native 'ssh' ($SshArgs + @('orbit@127.0.0.1', "rm -rf ~/orbit-agent-upload && mkdir -p $remoteDir"))
    foreach ($f in $Files) { Invoke-Native 'scp' ($ScpArgs + @($f, "orbit@127.0.0.1:$remoteDir/")) }
    Invoke-Native 'scp' ($ScpArgs + @($PubKeyFile, 'orbit@127.0.0.1:~/orbit-agent-upload/update-pubkey.txt'))
    $remote = @(
        '#!/bin/bash',
        'set -euo pipefail',
        'IFS= read -r LINE',
        'PW="$(printf %s "$LINE" | tr -cd ''A-Za-z0-9+/='' | base64 -d)"',
        'unset LINE',
        "V='$Ver'",
        'SRC="$HOME/orbit-agent-upload/$V"',
        'DST="/opt/orbit/agent-packages/$V"',
        'S() { printf "%s\n" "$PW" | sudo -S -p "" "$@"; }',
        'S install -d -m 0755 /opt/orbit/agent-packages "$DST"',
        # Versions never change: an existing different file is an error, not an overwrite.
        'for f in "$SRC"/*; do',
        '  b="$(basename "$f")"',
        '  if [ -f "$DST/$b" ] && ! cmp -s "$f" "$DST/$b"; then',
        '    if [ "$b" = rollback.json ] || [ "$b" = rollback.sig ]; then :; else echo "refused: $DST/$b exists with other content" >&2; exit 3; fi',
        '  fi',
        'done',
        'S install -m 0644 "$SRC"/* "$DST"/',
        'S install -m 0644 "$HOME/orbit-agent-upload/update-pubkey.txt" /opt/orbit/agent-packages/update-pubkey.txt',
        "S orbit-compose exec -T orbit-backend $CliCommand",
        'unset PW',
        'rm -rf "$HOME/orbit-agent-upload" "$HOME/orbit-agent-publish.sh"'
    ) -join "`n"
    $remoteFile = Join-Path $work 'orbit-agent-publish.sh'
    [IO.File]::WriteAllText($remoteFile, $remote + "`n", (New-Object Text.UTF8Encoding $false))
    Invoke-Native 'scp' ($ScpArgs + @($remoteFile, 'orbit@127.0.0.1:~/orbit-agent-publish.sh'))
    $pw = Read-GuestPassword
    try {
        [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh @SshArgs orbit@127.0.0.1 'bash ~/orbit-agent-publish.sh'
        if ($LASTEXITCODE -ne 0) { throw "Publishing in the VM failed (exit $LASTEXITCODE)." }
    } finally { $pw = $null; [GC]::Collect() }
}

# ---------------------------------------------------------------- key
Step '1. Open the signing key'
$rsa = Import-OrbitSigningKey -SecretsDir $SecretsDir -Previous:$UsePreviousKey -Passphrase $Passphrase
try {
    $signerPub = ConvertTo-OrbitPublicKeyJson -Rsa $rsa
    $signerId = ($signerPub | ConvertFrom-Json).key_id
    $repoPubFile = Join-Path $AgentDir 'installer\update-pubkey.txt'
    if (-not (Test-Path -LiteralPath $repoPubFile)) { throw "No $repoPubFile (run New-OrbitAgentSigningKey.ps1)" }
    $repoPub = ([IO.File]::ReadAllText($repoPubFile)).Trim()
    $repoId = ($repoPub.TrimStart([char]0xFEFF) | ConvertFrom-Json).key_id
    if ($UsePreviousKey) {
        Write-Host "   Signing with the PREVIOUS key $signerId; the package carries the new public key $repoId." -ForegroundColor Yellow
    } elseif ($signerId -ne $repoId) {
        throw "The signing key ($signerId) is not the key in agent\installer\update-pubkey.txt ($repoId). PCs would refuse the package."
    } else { Write-Host "   Key id: $signerId" }
    New-Item -ItemType Directory -Force -Path $PackageRoot | Out-Null
    $pubFile = Join-Path $PackageRoot 'update-pubkey.txt'   # the key that signs, for the backend's check
    Write-OrbitNoBom -Path $pubFile -Text $signerPub

    if ($RollbackTo) {
        # ------------------------------------------------------------ rollback authorization
        if ($RollbackTo -notmatch $VersionRe) { throw "RollbackTo must look like 1.2.3" }
        $folder = Join-Path $PackageRoot $RollbackTo
        Step "2. Sign a rollback authorization for $RollbackTo ($ValidDays days)"
        if (-not (Test-Path -LiteralPath (Join-Path $folder 'manifest.json'))) {
            if ($NoUpload) { throw "No local copy of $RollbackTo in $folder" }
            New-Item -ItemType Directory -Force -Path $folder | Out-Null
            foreach ($n in @('manifest.json', 'manifest.sig')) {
                Invoke-Native 'scp' ($ScpArgs + @("orbit@127.0.0.1:/opt/orbit/agent-packages/$RollbackTo/$n", (Join-Path $folder $n)))
            }
        }
        $manifestBytes = [IO.File]::ReadAllBytes((Join-Path $folder 'manifest.json'))
        $manifestSig = [IO.File]::ReadAllText((Join-Path $folder 'manifest.sig'))
        # Only ever authorize a package we signed ourselves.
        if (-not (Test-OrbitSignatureJson -Data $manifestBytes -SigJson $manifestSig -PublicKeyJson $signerPub) -and
            -not (Test-OrbitSignatureJson -Data $manifestBytes -SigJson $manifestSig -PublicKeyJson $repoPub)) {
            throw "manifest.json of $RollbackTo is not signed by an Orbit key; refusing to authorize it"
        }
        $m = [Text.Encoding]::UTF8.GetString($manifestBytes).TrimStart([char]0xFEFF) | ConvertFrom-Json
        if ($m.version -ne $RollbackTo) { throw "manifest.json in $folder is for $($m.version)" }
        $now = [datetime]::UtcNow
        $doc = [ordered]@{
            format          = 1
            kind            = 'rollback'
            product         = 'orbit-agent'
            version         = $RollbackTo
            manifest_sha256 = (Get-OrbitSha256Hex $manifestBytes)
            issued_at       = $now.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
            expires_at      = $now.AddDays($ValidDays).ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
        }
        $docBytes = (New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json -InputObject $doc))
        [IO.File]::WriteAllBytes((Join-Path $folder 'rollback.json'), $docBytes)
        Write-OrbitNoBom -Path (Join-Path $folder 'rollback.sig') -Text (New-OrbitSignatureJson -Rsa $rsa -Data $docBytes)
        Write-Host "   Valid until $($doc.expires_at)"
        if ($NoUpload) { Write-Output $folder; return }
        Step '3. Upload and register the rollback authorization'
        Send-ToVm -Ver $RollbackTo -Files @((Join-Path $folder 'rollback.json'), (Join-Path $folder 'rollback.sig')) -PubKeyFile $pubFile `
            -CliCommand "python -m app.agent_update_cli register-rollback /srv/agent-packages/$RollbackTo"
        Write-Host "Rollback to $RollbackTo is now allowed until $($doc.expires_at). Use Roll back on the dashboard." -ForegroundColor Green
        return
    }

    # ---------------------------------------------------------------- build + sign
    Step '2. Build the package'
    $pkgArgs = @{ OutDir = $PackageRoot; AgentDir = $AgentDir; Notes = $Notes; SkipGitCheck = $SkipGitCheck; AllowDirty = $AllowDirty
        IncludeZabbixMsi = $IncludeZabbixMsi; IncludeMeshAgent = $IncludeMeshAgent }
    if ($Version) { $pkgArgs.Version = $Version }
    $folder = @(& (Join-Path $PSScriptRoot 'New-OrbitAgentPackage.ps1') @pkgArgs)[-1]
    $ver = Split-Path -Leaf $folder
    Step "3. Sign $ver"
    $manifestBytes = [IO.File]::ReadAllBytes((Join-Path $folder 'manifest.json'))
    $sigJson = New-OrbitSignatureJson -Rsa $rsa -Data $manifestBytes
    if (-not (Test-OrbitSignatureJson -Data $manifestBytes -SigJson $sigJson -PublicKeyJson $signerPub)) { throw 'Signature check failed' }
    Write-OrbitNoBom -Path (Join-Path $folder 'manifest.sig') -Text $sigJson
    Write-Host "   Signed with key $signerId"
    if ($NoUpload) { Write-Output $folder; return }

    Step '4. Upload to the VM and register'
    $files = @('manifest.json', 'manifest.sig', "orbit-agent-$ver.zip") | ForEach-Object { Join-Path $folder $_ }
    Send-ToVm -Ver $ver -Files $files -PubKeyFile $pubFile `
        -CliCommand "python -m app.agent_update_cli register /srv/agent-packages/$ver --by $PublishedBy"
    Write-Host "Published $ver. Roll it out on the dashboard: Admin -> Agent updates (test PCs first)." -ForegroundColor Green
} finally {
    $rsa.Dispose()
}
