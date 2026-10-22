#Requires -Version 5.1
<#
.SYNOPSIS
    Pushes the Orbit package to a list of PCs and runs Install-Orbit.ps1 on each, without PsExec.

.DESCRIPTION
    Only the computers you list are contacted (no scanning). Two methods:

    -Method Task  (default; works in a WORKGROUP, no WinRM needed)
        1. Copies the package to \\PC\ADMIN$\Temp\OrbitSetup-<guid>  (SMB, TCP 445; a fresh random folder)
        2. Creates a one-time scheduled task running as SYSTEM with schtasks.exe /S (RPC, TCP 135 + dynamic)
        3. Starts it, waits for the result file, deletes the task and the package copy.
        Target prerequisites:
          - "File and Printer Sharing" allowed in the target's firewall (admin share ADMIN$ reachable).
          - "Remote Scheduled Tasks Management" firewall rule enabled on the target.
          - Credentials of an account that is local admin on the target.
            In a workgroup with a local admin account OTHER than the built-in Administrator, remote
            UAC strips the admin rights unless the target has
            HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System\LocalAccountTokenFilterPolicy = 1.
            The built-in Administrator (RID 500) works without it.

    -Method WinRM
        Copies the package over a PowerShell remoting session and runs the installer there.
        Target prerequisites: WinRM enabled (Enable-PSRemoting), TCP 5985 open, local admin account.
        In a workgroup the push machine also needs the targets in WSMan TrustedHosts.

    Results are written to Push-Results-<timestamp>.csv next to this script.

.EXAMPLE
    $cred = Get-Credential .\Administrator
    .\Push-OrbitInstall.ps1 -ComputerName HO-R1-PC01,HO-R1-PC02 -Credential $cred
.EXAMPLE
    .\Push-OrbitInstall.ps1 -ComputerListFile .\pcs.txt -Credential $cred -Method WinRM -InstallArguments '-Role pc'
#>
[CmdletBinding()]
param(
    [string[]]$ComputerName,
    [string]$ComputerListFile,
    [System.Management.Automation.PSCredential]$Credential,
    [ValidateSet('Task', 'WinRM')][string]$Method = 'Task',
    [string]$PackagePath,                                        # default: the agent folder (collectors, helper, updater, zabbix, installer, VERSION)
    [string]$InstallArguments = '',                              # extra args for Install-Orbit.ps1
    [int]$TimeoutMinutes = 10
)

$ErrorActionPreference = 'Stop'
# PS 5.1 leaves $PSScriptRoot empty in param() defaults under 'powershell.exe -File', so the default is set here.
if (-not $PackagePath) { $PackagePath = Split-Path -Parent $PSScriptRoot }

function Test-TcpPort {
    param([string]$HostName, [int]$Port, [int]$TimeoutMs = 1500)
    $c = New-Object Net.Sockets.TcpClient
    try { $t = $c.ConnectAsync($HostName, $Port); return ($t.Wait($TimeoutMs) -and $c.Connected) } catch { return $false } finally { $c.Dispose() }
}

function New-LockedStagingDir {
    # C:\Windows\Temp lets every user create files in any sub-folder. A user of the target PC could otherwise
    # pre-create our folder as a junction (which we would then follow and delete the target of), or keep write
    # access in the gap between creating the folder and locking it, to drop e.g.
    # installer\Install-Orbit.settings.psd1 (pointing MeshAgentPath at their own .exe) before the SYSTEM task runs.
    # So the caller uses a fresh, random folder name; we refuse if it already exists (never follow / delete a
    # pre-existing path), and create it WITH its SYSTEM + Administrators-only ACL in one call (no window). Only the
    # folder we created is removed later. Works on a local path (WinRM) and on \\PC\ADMIN$.
    param([string]$Path)
    if (Test-Path -LiteralPath $Path) { throw "Staging folder $Path already exists; not following it" }
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) {
        $id = New-Object Security.Principal.SecurityIdentifier($sid)
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($id, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
    }
    [void][IO.Directory]::CreateDirectory($Path, $acl)
}

function Invoke-Schtasks {
    param([string]$Computer, [string[]]$TaskArgs)
    $a = @('/S', $Computer)
    if ($Credential) { $a += @('/U', $Credential.UserName, '/P', $Credential.GetNetworkCredential().Password) }
    $a += $TaskArgs
    $out = & schtasks.exe @a 2>&1
    if ($LASTEXITCODE -ne 0) { throw ("schtasks {0} failed: {1}" -f $TaskArgs[0], ($out -join ' ')) }
    return $out
}

function Push-ViaTask {
    param([string]$Computer)
    if (-not (Test-TcpPort $Computer 445)) { throw 'TCP 445 (admin share) not reachable' }
    $drive = 'OrbitPush'
    $root = "\\$Computer\ADMIN$"
    $p = @{ Name = $drive; PSProvider = 'FileSystem'; Root = $root }
    if ($Credential) { $p.Credential = $Credential }
    New-PSDrive @p | Out-Null
    try {
        # A fresh, random folder name (never a fixed path a user could pre-create as a junction).
        $folder = 'OrbitSetup-' + [guid]::NewGuid().ToString('N')
        # The UNC path (not the PS drive) so the one-call ACL create talks to the target directly.
        $remoteDir = Join-Path $root "Temp\$folder"
        New-LockedStagingDir -Path $remoteDir
        foreach ($sub in @('collectors', 'helper', 'updater', 'policy', 'doctor', 'zabbix', 'installer', 'VERSION')) {
            if (-not (Test-Path -LiteralPath (Join-Path $PackagePath $sub))) { continue }
            Copy-Item -LiteralPath (Join-Path $PackagePath $sub) -Destination $remoteDir -Recurse -Force
        }
        # run.cmd keeps the schtasks /TR short (it is limited to 261 characters).
        $localDir = "C:\Windows\Temp\$folder"
        # Full path: the task runs as SYSTEM, and a bare name is looked up in the current folder and PATH first.
        $cmd = "@echo off`r`n`"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe`" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$localDir\installer\Install-Orbit.ps1`" $InstallArguments > `"$localDir\run.log`" 2>&1`r`necho %ERRORLEVEL% > `"$localDir\result.txt`"`r`n"
        [IO.File]::WriteAllText((Join-Path $remoteDir 'run.cmd'), $cmd, [Text.Encoding]::ASCII)

        $task = "OrbitInstall-$folder"
        Invoke-Schtasks $Computer @('/Create', '/TN', $task, '/TR', "$localDir\run.cmd", '/SC', 'ONCE', '/ST', '23:59', '/RU', 'SYSTEM', '/RL', 'HIGHEST', '/F') | Out-Null
        Invoke-Schtasks $Computer @('/Run', '/TN', $task) | Out-Null

        $resultFile = Join-Path $remoteDir 'result.txt'
        $deadline = (Get-Date).AddMinutes($TimeoutMinutes)
        while (-not (Test-Path -LiteralPath $resultFile) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 5 }
        $code = $null
        if (Test-Path -LiteralPath $resultFile) { $code = ([IO.File]::ReadAllText($resultFile)).Trim() }
        $log = Join-Path $remoteDir 'run.log'
        $tail = if (Test-Path -LiteralPath $log) { (Get-Content -LiteralPath $log -Tail 3) -join ' | ' } else { '' }

        try { Invoke-Schtasks $Computer @('/Delete', '/TN', $task, '/F') | Out-Null } catch { }
        if ($null -eq $code) { throw "timed out after $TimeoutMinutes min (task may still be running)" }
        try { Remove-Item -LiteralPath $remoteDir -Recurse -Force } catch { }
        return [pscustomobject]@{ ExitCode = [int]$code; Detail = $tail }
    } finally {
        Remove-PSDrive -Name $drive -Force -ErrorAction SilentlyContinue
    }
}

function Push-ViaWinRM {
    param([string]$Computer)
    if (-not (Test-TcpPort $Computer 5985)) { throw 'TCP 5985 (WinRM) not reachable' }
    $p = @{ ComputerName = $Computer }
    if ($Credential) { $p.Credential = $Credential }
    $s = New-PSSession @p
    try {
        # A fresh, random folder name (never a fixed path a user could pre-create as a junction).
        $remoteDir = 'C:\Windows\Temp\OrbitSetup-' + [guid]::NewGuid().ToString('N')
        Invoke-Command -Session $s -ScriptBlock ${function:New-LockedStagingDir} -ArgumentList $remoteDir
        foreach ($sub in @('collectors', 'helper', 'updater', 'policy', 'doctor', 'zabbix', 'installer', 'VERSION')) {
            if (-not (Test-Path -LiteralPath (Join-Path $PackagePath $sub))) { continue }
            Copy-Item -LiteralPath (Join-Path $PackagePath $sub) -Destination $remoteDir -ToSession $s -Recurse -Force
        }
        $r = Invoke-Command -Session $s -ScriptBlock {
            param($d, $extra)
            $out = & (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "& '$d\installer\Install-Orbit.ps1' $extra; exit `$LASTEXITCODE" 2>&1
            $code = $LASTEXITCODE
            Remove-Item $d -Recurse -Force -ErrorAction SilentlyContinue
            [pscustomobject]@{ ExitCode = $code; Detail = (@($out | Select-Object -Last 3) -join ' | ') }
        } -ArgumentList $remoteDir, $InstallArguments
        return $r
    } finally { Remove-PSSession $s }
}

# Dot-sourced (agent\tests\Test-PushInstall.ps1): define the functions only, run nothing.
if ($MyInvocation.InvocationName -eq '.') { return }

$targets = @()
if ($ComputerName) { $targets += $ComputerName }
if ($ComputerListFile) { $targets += @(Get-Content -LiteralPath $ComputerListFile | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') }) }
$targets = @($targets | Select-Object -Unique)
if ($targets.Count -eq 0) { throw 'Give -ComputerName or -ComputerListFile.' }
if (-not (Test-Path -LiteralPath (Join-Path $PackagePath 'installer\Install-Orbit.ps1'))) { throw "Package not found at $PackagePath" }

$results = New-Object System.Collections.ArrayList
foreach ($pc in $targets) {
    Write-Host ("[{0}] {1} ..." -f $Method, $pc)
    $row = [ordered]@{ computer = $pc; method = $Method; ok = $false; exit_code = $null; detail = $null; at = (Get-Date).ToString('s') }
    try {
        $r = if ($Method -eq 'Task') { Push-ViaTask $pc } else { Push-ViaWinRM $pc }
        $row.exit_code = $r.ExitCode; $row.detail = $r.Detail; $row.ok = ($r.ExitCode -eq 0)
    } catch { $row.detail = $_.Exception.Message }
    Write-Host ("    -> {0} {1}" -f $(if ($row.ok) { 'OK' } else { 'FAILED' }), $row.detail)
    [void]$results.Add([pscustomobject]$row)
}

$csv = Join-Path $PSScriptRoot ('Push-Results-{0}.csv' -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
$results | Export-Csv -LiteralPath $csv -NoTypeInformation
Write-Host ("Done: {0} ok, {1} failed. Results: {2}" -f @($results | Where-Object { $_.ok }).Count, @($results | Where-Object { -not $_.ok }).Count, $csv)
