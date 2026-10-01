#Requires -Version 5.1
<#
.SYNOPSIS
    Remove the bogus "Unknown device" rows one network-discovery run made (operator 'sujeet', no admin).
    A dry run unless -Apply is given.

.DESCRIPTION
    The first live network scan (run 9e9de74d0a80, 2026-09-30 11:00:21-11:01:29 UTC) ran inside the Orbit VM behind
    VirtualBox NAT, where every address seems to answer. It listed 484 "Unknown devices" that don't exist.
    Retiring them on the dashboard would hide those IPs for ever (a removed scan find stays hidden), so they are
    deleted instead, with their "new device" events, and a later good discovery can list the real devices again.

    Copies infra/vm/orbit-clear-scan-finds.sh to the VM and runs it with sudo (the guest password comes from the
    DPAPI file in <VmRoot>\secrets and goes base64-encoded on stdin; it is never shown). The script runs the
    backend's own CLI in its container: python -m app.discovery_cli purge-scan-run (needs the Orbit version that
    has it: deploy first with Update-OrbitVM.ps1).

    Only rows that look exactly like an untouched find of that run are removed: pending, never approved, host name =
    its IP, no room, alias, notes or other change by anyone. A find that answered a name query, one an admin edited
    or ignored, and every other device stay. The CLI prints what it keeps and why, and a sample of what goes.
    Anything else pointing at such a row (a job, a session, a schedule...) stops the purge, unless -SkipReferenced
    (then those rows stay and the rest go). With -Apply a pg_dump backup is made first
    (/opt/orbit/backups/pre-scan-purge-<time>.sql.gz in the VM).

    -From / -To: the run's time window in UTC. Runs from before Orbit kept a run history (such as 9e9de74d0a80)
    need it; for 9e9de74d0a80 the script knows it. Newer runs are looked up in the history.

.EXAMPLE
    .\infra\host\Clear-OrbitScanFinds.ps1 -RunId 9e9de74d0a80
    (dry run: shows what would be deleted)
.EXAMPLE
    .\infra\host\Clear-OrbitScanFinds.ps1 -RunId 9e9de74d0a80 -Apply
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{6,32}$')][string]$RunId,
    [ValidatePattern('^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$')][string]$From,
    [ValidatePattern('^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$')][string]$To,
    [switch]$Apply,
    [switch]$SkipReferenced,
    [ValidateSet('orbit-test', 'orbit-live')][string]$Name = 'orbit-test',
    [int]$SshPort = 2222,
    [string]$VmRoot = 'E:\Orbit-VM'
)
$ErrorActionPreference = 'Stop'
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Key = Join-Path $env:USERPROFILE '.ssh\orbit_ed25519'

# Runs from before the run history existed (their window was only in the backend's memory and log).
$KnownRuns = @{ '9e9de74d0a80' = @('2026-09-30T11:00:21Z', '2026-09-30T11:01:29Z') }
if (-not $From -and -not $To -and $KnownRuns.ContainsKey($RunId)) { $From, $To = $KnownRuns[$RunId] }
if ([bool]$From -ne [bool]$To) { throw 'Give both -From and -To, or neither.' }

$remoteArgs = @($RunId)
if ($From) { $remoteArgs += @('--from', $From, '--to', $To) }
if ($Apply) { $remoteArgs += '--apply' }
if ($SkipReferenced) { $remoteArgs += '--skip-referenced' }

& scp -o BatchMode=yes -P $SshPort -i $Key (Join-Path $Repo 'infra\vm\orbit-clear-scan-finds.sh') 'orbit@127.0.0.1:~/orbit-clear-scan-finds.sh' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'scp failed' }
$sec = ConvertTo-SecureString -String (Get-Content -LiteralPath (Join-Path $VmRoot "secrets\$Name-guest-password.dpapi") -Raw).Trim()
$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
try { $pw = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
$out = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pw)) | & ssh -o BatchMode=yes -p $SshPort -i $Key orbit@127.0.0.1 "tr -d '\r' < ~/orbit-clear-scan-finds.sh > ~/.ocsf.sh && bash ~/.ocsf.sh $($remoteArgs -join ' '); rc=`$?; rm -f ~/.ocsf.sh ~/orbit-clear-scan-finds.sh; exit `$rc"
$rc = $LASTEXITCODE
$pw = $null

$out | Where-Object { $_ -notmatch '^\{"ok"' }
if (@($out | Where-Object { $_ -match 'No module named app\.discovery_cli' }).Count -gt 0) {
    throw 'The Orbit VM runs an older backend without the clean-up command. Deploy first: .\infra\host\Update-OrbitVM.ps1'
}
if ($rc -eq 2) { throw "Refused (exit 2): nothing was deleted. See the lines above." }
if ($rc -ne 0) { throw "The clean-up failed (exit $rc)." }
if ($Apply) { Write-Host 'Done. The bogus unknown devices are gone; the Pending page shows the rest.' -ForegroundColor Green }
else { Write-Host 'Dry run only: nothing changed. Add -Apply to delete.' -ForegroundColor Yellow }
