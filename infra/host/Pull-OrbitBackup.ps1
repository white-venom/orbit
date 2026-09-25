#Requires -Version 5.1
<#
.SYNOPSIS
    Copies the nightly Orbit backups out of the VM to Windows (and optionally to another machine). Operator, no admin.

.DESCRIPTION
    Inside the VM, /usr/local/sbin/orbit-backup (systemd timer, 01:30) writes /opt/orbit/backups/<yyyy-mm-dd_HHMM>/.
    This script pulls every backup folder that is not yet on Windows with scp over the SSH port forward
    (127.0.0.1:2222 -> VM:22, key login). No VirtualBox shared folder is needed (no Guest Additions).

    Then it can copy the same folders to -CopyTo (e.g. \\XEON\OrbitBackup) so a backup exists on ANOTHER
    machine (project plan: restore elsewhere in about an hour if this PC dies).

    -RegisterTask creates a daily task for the CURRENT user (default 02:30). It runs whether or not you
    are logged on; Windows asks for your password once (needed for -CopyTo network shares).

.EXAMPLE
    .\Pull-OrbitBackup.ps1                                   # pull now
    .\Pull-OrbitBackup.ps1 -CopyTo \\XEON\OrbitBackup        # pull + copy off-machine
    .\Pull-OrbitBackup.ps1 -RegisterTask -CopyTo \\XEON\OrbitBackup
#>
[CmdletBinding()]
param(
    [int]$SshPort = 2222,
    [string]$GuestUser = 'orbit',
    [string]$SshKeyPath = (Join-Path $env:USERPROFILE '.ssh\orbit_ed25519'),
    [string]$RemoteDir = '/opt/orbit/backups',
    [string]$Destination = 'E:\Orbit-VM\backups',
    [string]$CopyTo = '',
    [int]$KeepDays = 30,
    [switch]$RegisterTask,
    [string]$At = '02:30',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$ssh = Join-Path $env:SystemRoot 'System32\OpenSSH\ssh.exe'
$scp = Join-Path $env:SystemRoot 'System32\OpenSSH\scp.exe'
$log = Join-Path (Split-Path -Parent $Destination) 'logs\pull-backup.log'

function Log([string]$m) {
    $line = '{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m
    Write-Host $line
    if (-not $DryRun) {
        $d = Split-Path -Parent $log
        if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
        Add-Content -LiteralPath $log -Value $line -Encoding UTF8
    }
}

function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { $out = & $Exe @Arguments 2>&1; $code = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
    return [pscustomobject]@{ Code = $code; Text = ((@($out) | ForEach-Object { "$_" }) -join "`n") }
}

if ($RegisterTask) {
    $argList = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$PSCommandPath`" -SshPort $SshPort -Destination `"$Destination`" -KeepDays $KeepDays"
    if ($CopyTo) { $argList += " -CopyTo `"$CopyTo`"" }
    $action = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -Argument $argList
    $trigger = New-ScheduledTaskTrigger -Daily -At $At
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
    if ($DryRun) { Write-Host "[DRY-RUN] would register task 'Orbit backup pull ($env:USERNAME)' daily at $At : powershell $argList" -ForegroundColor Cyan; return }
    $cred = Get-Credential -UserName "$env:COMPUTERNAME\$env:USERNAME" -Message 'Your Windows password (the task runs even when you are logged off)'
    Register-ScheduledTask -TaskName "Orbit backup pull ($env:USERNAME)" -Action $action -Trigger $trigger -Settings $settings `
        -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Limited -Force | Out-Null
    Write-Host "Registered daily task 'Orbit backup pull ($env:USERNAME)' at $At." -ForegroundColor Green
    return
}

if (-not (Test-Path -LiteralPath $SshKeyPath)) { throw "SSH key not found: $SshKeyPath" }
if (-not $DryRun -and -not (Test-Path -LiteralPath $Destination)) { New-Item -ItemType Directory -Path $Destination -Force | Out-Null }

$sshCommon = @('-i', $SshKeyPath, '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=accept-new', '-o', 'ConnectTimeout=20')
$list = Invoke-Native $ssh ($sshCommon + @('-p', "$SshPort", "$GuestUser@127.0.0.1", "ls -1 $RemoteDir"))
if ($list.Code -ne 0) { Log "ERROR: cannot list $RemoteDir in the VM: $($list.Text)"; exit 1 }

# Only complete backups: folder name yyyy-mm-dd_HHMM (the backup script renames *.partial when done).
$remote = @($list.Text -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^\d{4}-\d{2}-\d{2}_\d{4}$' })
$pulled = 0
foreach ($r in $remote) {
    $local = Join-Path $Destination $r
    if (Test-Path -LiteralPath (Join-Path $local 'SHA256SUMS')) { continue }
    Log "Pulling $r"
    if ($DryRun) { Write-Host "[DRY-RUN] scp -r -P $SshPort $GuestUser@127.0.0.1:$RemoteDir/$r $Destination" -ForegroundColor Cyan; continue }
    $res = Invoke-Native $scp ($sshCommon + @('-r', '-P', "$SshPort", "$GuestUser@127.0.0.1:$RemoteDir/$r", $Destination))
    if ($res.Code -ne 0) { Log "ERROR pulling $r : $($res.Text)"; Remove-Item -LiteralPath $local -Recurse -Force -ErrorAction SilentlyContinue; continue }
    # Verify the checksums written by orbit-backup.sh
    $bad = 0
    foreach ($line in (Get-Content -LiteralPath (Join-Path $local 'SHA256SUMS'))) {
        $m = [regex]::Match($line, '^([0-9a-f]{64})\s+\*?(.+)$')
        if (-not $m.Success) { continue }
        $f = Join-Path $local ($m.Groups[2].Value -replace '/', '\')
        if (-not (Test-Path -LiteralPath $f) -or (Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash -ine $m.Groups[1].Value) { $bad++ }
    }
    if ($bad -gt 0) { Log "ERROR: $bad file(s) in $r failed the SHA256 check. Removing the local copy."; Remove-Item -LiteralPath $local -Recurse -Force; continue }
    Log "OK $r (checksums verified)"
    $pulled++
}

if ($CopyTo) {
    foreach ($dir in @(Get-ChildItem -LiteralPath $Destination -Directory | Where-Object { $_.Name -match '^\d{4}-\d{2}-\d{2}_\d{4}$' })) {
        $target = Join-Path $CopyTo $dir.Name
        if (Test-Path -LiteralPath (Join-Path $target 'SHA256SUMS')) { continue }
        Log "Copying $($dir.Name) to $CopyTo"
        if ($DryRun) { continue }
        try { Copy-Item -LiteralPath $dir.FullName -Destination $CopyTo -Recurse -Force } catch { Log "ERROR copying to $CopyTo : $($_.Exception.Message)" }
    }
}

# Retention on Windows (the VM keeps its own 14 days).
foreach ($dir in @(Get-ChildItem -LiteralPath $Destination -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^\d{4}-\d{2}-\d{2}_\d{4}$' -and $_.CreationTime -lt (Get-Date).AddDays(-$KeepDays) })) {
    Log "Removing old local backup $($dir.Name)"
    if (-not $DryRun) { Remove-Item -LiteralPath $dir.FullName -Recurse -Force }
}
Log "Done. $pulled new backup(s) pulled."
