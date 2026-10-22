#Requires -Version 5.1
<#
.SYNOPSIS
    Installs Orbit Host Guard on the Orbit PC (request 137). Run once as an administrator; no restart, no network drop.

.DESCRIPTION
    1. Copies Orbit-HostGuard.ps1 to C:\Program Files\Orbit Host (only administrators can change it, because SYSTEM
       runs it) and builds "Orbit Host.exe" there (the status window) with the .NET Framework 4 compiler.
    2. Makes C:\ProgramData\Orbit Host for the status and the log (SYSTEM and Administrators write, Users read).
    3. Shows what the guard would change right now (nothing is changed yet).
    4. Registers the scheduled task "\Orbit\Orbit Host Guard" as SYSTEM: at start-up, every minute, and 10 seconds
       after a network connects. It runs the guard once now.
    5. Puts "Orbit Host" in the Start menu (all users) and, with -DesktopUser, on that user's desktop.
    Running it again updates everything in place. -Uninstall removes the task, the program folder and the shortcuts
    (the gateway changes the guard made stay as they are).

.PARAMETER MainAddress
    The main card's address (the one that keeps the office gateway). Default 192.168.5.67.
.PARAMETER ReportOnly
    Install in "watching only" mode: the window shows what it would change, nothing is changed. Run again without it to
    let the guard fix things.
.PARAMETER DesktopUser
    Also put the shortcut on this user's desktop (e.g. sujeet).
.PARAMETER Uninstall
    Remove Orbit Host Guard.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Install-OrbitHostGuard.ps1 -DesktopUser sujeet
#>
[CmdletBinding()]
param(
    [string]$MainAddress = '192.168.5.67',
    [switch]$ReportOnly,
    [string]$DesktopUser,
    [switch]$Uninstall,
    [string]$InstallDir = (Join-Path $env:ProgramFiles 'Orbit Host'),
    [string]$StateDir = (Join-Path $env:ProgramData 'Orbit Host')
)

$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$TaskPath = '\Orbit\'
$TaskName = 'Orbit Host Guard'
$Shortcut = Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs\Orbit Host.lnk'
$Exe = Join-Path $InstallDir 'Orbit Host.exe'
$Guard = Join-Path $InstallDir 'Orbit-HostGuard.ps1'

function Write-Step([string]$m) { Write-Host "== $m" -ForegroundColor Cyan }

$me = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this as an administrator (right-click PowerShell > Run as administrator).'
}
if ($MainAddress -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw "MainAddress '$MainAddress' is not an IPv4 address." }

$desktopLink = $null
if ($DesktopUser) {
    if ($DesktopUser -notmatch '^[A-Za-z0-9._ -]{1,64}$') { throw "DesktopUser '$DesktopUser' is not a user name." }
    $desktopLink = Join-Path (Join-Path (Split-Path -Parent $env:PUBLIC) $DesktopUser) 'Desktop\Orbit Host.lnk'
}

if ($Uninstall) {
    Write-Step 'Removing Orbit Host Guard'
    if (Get-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -Confirm:$false
        Write-Host "Task $TaskPath$TaskName removed"
    }
    foreach ($l in @($Shortcut, $desktopLink)) { if ($l -and (Test-Path -LiteralPath $l)) { Remove-Item -LiteralPath $l -Force; Write-Host "Removed $l" } }
    # Open "Orbit Host" windows (any RDP user) would keep the program file in use.
    Get-Process -Name 'Orbit Host' -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe } | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 500
    if (Test-Path -LiteralPath $InstallDir) {
        try { Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction Stop; Write-Host "Removed $InstallDir" }
        catch { Write-Host "Could not remove $InstallDir now ($($_.Exception.Message)); delete it later. The task is already gone." -ForegroundColor Yellow }
    }
    Write-Host "Kept $StateDir (status and log). Network settings were not changed." -ForegroundColor Green
    exit 0
}

# ---- 1. program folder, guard script, status window
Write-Step "Program folder $InstallDir"
if (-not (Test-Path -LiteralPath $InstallDir)) { New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null }
Copy-Item -LiteralPath (Join-Path $Here 'Orbit-HostGuard.ps1') -Destination $Guard -Force
$csc = $null
foreach ($fw in 'Framework64', 'Framework') {
    $p = Join-Path $env:WINDIR "Microsoft.NET\$fw\v4.0.30319\csc.exe"
    if (Test-Path -LiteralPath $p) { $csc = $p; break }
}
if (-not $csc) { throw 'The .NET Framework 4 C# compiler (csc.exe) was not found under %WINDIR%\Microsoft.NET.' }
$tmpExe = Join-Path $env:TEMP ("OrbitHost-{0}.exe" -f [guid]::NewGuid().ToString('N'))
$out = & $csc /nologo /target:winexe /optimize+ "/out:$tmpExe" /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Web.Extensions.dll (Join-Path $Here 'OrbitHostApp.cs')
if ($LASTEXITCODE -ne 0) { throw "Building Orbit Host.exe failed: $($out -join ' ')" }
Get-Process -Name 'Orbit Host' -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe } | Stop-Process -Force -ErrorAction SilentlyContinue
Move-Item -LiteralPath $tmpExe -Destination $Exe -Force
Write-Host "Built $Exe"

# ---- 2. state folder: SYSTEM + Administrators write, Users read
Write-Step "Status folder $StateDir"
# Any user may create folders in C:\ProgramData. A folder made by someone else (or a link) is replaced, so that only
# SYSTEM and Administrators own and change the folder SYSTEM writes into every minute.
if (Test-Path -LiteralPath $StateDir) {
    $item = Get-Item -LiteralPath $StateDir -Force
    $owner = [string](Get-Acl -LiteralPath $StateDir).GetOwner([Security.Principal.SecurityIdentifier]).Value
    $isLink = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
    if ($isLink -or -not $item.PSIsContainer -or @('S-1-5-18', 'S-1-5-32-544') -notcontains $owner) {
        Write-Host "  $StateDir was made by another account ($owner) or is a link: replaced" -ForegroundColor Yellow
        if ($isLink) { [IO.Directory]::Delete($StateDir, $false) }   # removes the link only, never its target
        elseif ($item.PSIsContainer) { & cmd.exe /c rmdir /s /q "`"$StateDir`"" | Out-Null }   # rmdir /s does not follow links inside
        else { Remove-Item -LiteralPath $StateDir -Force }
        if (Test-Path -LiteralPath $StateDir) { throw "Could not replace $StateDir; remove it by hand and run this again." }
    }
}
if (-not (Test-Path -LiteralPath $StateDir)) { New-Item -ItemType Directory -Path $StateDir -Force | Out-Null }
& icacls.exe $StateDir /setowner '*S-1-5-32-544' /T /C | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Setting the owner of $StateDir failed (icacls $LASTEXITCODE)." }
& icacls.exe $StateDir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Setting the rights on $StateDir failed (icacls $LASTEXITCODE)." }

# ---- 3. what it would change now
Write-Step 'What the guard sees now (nothing changed yet)'
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Guard -MainAddress $MainAddress -StateDir $StateDir -ReportOnly | Out-Null
$status = [IO.File]::ReadAllText((Join-Path $StateDir 'hostguard.json')) | ConvertFrom-Json
foreach ($c in @($status.cards)) {
    $gw = if ($c.gateway) { $c.gateway } else { 'none' }
    Write-Host ('  {0,-14} {1,-20} gateway {2,-14} Orbit answers: {3}' -f $c.name, (@($c.addresses) -join ', '), $gw, $c.orbit_answers)
}
foreach ($p in @($status.pending_changes)) { Write-Host "  Would change: $p" -ForegroundColor Yellow }
foreach ($w in @($status.warnings)) { Write-Host "  Warning: $w" -ForegroundColor Yellow }
if (-not $status.main_card) { Write-Host "  The main card ($MainAddress) was not found: the guard will not touch any gateway." -ForegroundColor Yellow }

# ---- 4. the task (SYSTEM; start-up, every minute, after a network connects)
Write-Step "Scheduled task $TaskPath$TaskName"
$taskArgs = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -MainAddress {1} -StateDir "{2}"' -f $Guard, $MainAddress, $StateDir
if ($ReportOnly) { $taskArgs += ' -ReportOnly' }
$esc = [Security.SecurityElement]::Escape($taskArgs)
$xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>Orbit</Author>
    <Description>Orbit Host Guard (request 137): keeps the gateway only on the main card ($MainAddress), keeps routing between the network cards off, and writes the status for the Orbit Host window.</Description>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger><Enabled>true</Enabled><Delay>PT30S</Delay></BootTrigger>
    <TimeTrigger>
      <Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="Microsoft-Windows-NetworkProfile/Operational"&gt;&lt;Select Path="Microsoft-Windows-NetworkProfile/Operational"&gt;*[System[(EventID=10000)]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
      <Delay>PT10S</Delay>
    </EventTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>S-1-5-18</UserId><RunLevel>HighestAvailable</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>powershell.exe</Command>
      <Arguments>$esc</Arguments>
    </Exec>
  </Actions>
</Task>
"@
Register-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName -Xml $xml -Force | Out-Null
Start-ScheduledTask -TaskPath $TaskPath -TaskName $TaskName
Write-Host ("Registered ({0}) and started once" -f $(if ($ReportOnly) { 'watching only' } else { 'keeps the rules by itself' }))

# ---- 5. shortcuts
Write-Step 'Shortcuts'
$sh = New-Object -ComObject WScript.Shell
foreach ($l in @($Shortcut, $desktopLink)) {
    if (-not $l) { continue }
    $dir = Split-Path -Parent $l
    if (-not (Test-Path -LiteralPath $dir)) { Write-Host "Skipped $l (no such folder)" -ForegroundColor Yellow; continue }
    $s = $sh.CreateShortcut($l)
    $s.TargetPath = $Exe
    $s.WorkingDirectory = $InstallDir
    $s.Description = 'Orbit Host: network cards, gateway and Orbit status of this PC'
    $s.Save()
    Write-Host "Shortcut $l"
}

Start-Sleep -Seconds 8
$st = [IO.File]::ReadAllText((Join-Path $StateDir 'hostguard.json')) | ConvertFrom-Json
Write-Host ("Done. Guard checked at {0}: {1}. Open 'Orbit Host' from the Start menu to see it." -f $st.checked_at, $(if ($st.ok) { 'all good' } else { 'needs a look (see the window)' })) -ForegroundColor Green
