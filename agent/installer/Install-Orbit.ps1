#Requires -Version 5.1
<#
.SYNOPSIS
    The Orbit endpoint installer: Zabbix Agent 2 + Orbit collectors + session helper + MeshCentral agent.

.DESCRIPTION
    Run as Administrator (or SYSTEM) on a Windows PC or server. Safe to re-run: a re-run upgrades
    files and config in place. Deploy through:
      - a GPO computer startup script (runs as SYSTEM),
      - Push-OrbitInstall.ps1 (WinRM or scheduled task over the admin share),
      - a double-click on Install-Orbit.cmd (asks for elevation).

    Steps:
      1. Detect role (pc / server / rdp_server) unless -Role is given.
      2. Pick the first Orbit server address that answers on TCP 10051 (1.5 s timeout each,
         candidates only - no scanning) and write a hosts entry "orbit" -> that IP.
      3. Create C:\ProgramData\Orbit with ACLs (users may only create/replace their own idle file).
      4. Copy collectors + helper to C:\Program Files\Orbit.
      5. Install/upgrade Zabbix Agent 2 (MSI, silent), write our zabbix_agent2.conf + orbit.conf.
      6. Register scheduled tasks: session helper (at logon of any user, in the user's session)
         and the Windows Update scan (SYSTEM, every 6 h).
      7. Install the MeshCentral agent (skipped if already installed, unless -ForceMesh).
    Everything is logged to C:\ProgramData\Orbit\install.log.

.PARAMETER OrbitServer
    Candidate addresses of the Orbit VM, in order of preference (e.g. LAN IP first, VPN IP second).
.PARAMETER MeshAgentPath
    Path to the MeshCentral agent .exe downloaded from MeshCentral ("Add Agent", Windows x64,
    installed as a background service). It carries the server URL and group. Preferred for GPO.
.PARAMETER MeshInstallUrl
    Alternative: URL to download that same .exe from (needs a certificate trusted by the PC).
.PARAMETER ZabbixMsiPath
    Path to zabbix_agent2-7.0.x-windows-amd64-openssl.msi.
.PARAMETER Role
    auto | pc | server | rdp_server
.PARAMETER Uninstall
    Removes everything this installer added.

.EXAMPLE
    .\Install-Orbit.ps1 -OrbitServer 192.168.10.50,10.8.0.50 -ZabbixMsiPath .\bin\zabbix_agent2.msi -MeshAgentPath .\bin\meshagent64-Orbit.exe
#>
[CmdletBinding()]
param(
    [string[]]$OrbitServer,
    [string]$MeshInstallUrl,
    [string]$MeshAgentPath,
    [string]$ZabbixMsiPath,
    [ValidateSet('auto', 'pc', 'server', 'rdp_server')][string]$Role = 'auto',
    [string]$SourceDir,
    [switch]$ForceMesh,
    [switch]$SkipMesh,
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2

$OrbitVersion   = '0.1.0'
$ProgramDir     = Join-Path $env:ProgramFiles 'Orbit'
$DataDir        = Join-Path $env:ProgramData 'Orbit'
$IdleDir        = Join-Path $DataDir 'idle'
$CacheDir       = Join-Path $DataDir 'cache'
$LogFile        = Join-Path $DataDir 'install.log'
$HostsFile      = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
$HostsTag       = '# orbit-agent'
$TaskPath       = '\Orbit\'
$HelperTaskName = 'Orbit Session Helper'
$WuTaskName     = 'Orbit WU Scan'
$ZabbixService  = 'Zabbix Agent 2'
$MeshService    = 'Mesh Agent'

if (-not $SourceDir) { $SourceDir = Split-Path -Parent $PSScriptRoot }   # ...\agent

# ---------------------------------------------------------------- helpers
function Write-Log {
    param([string]$Message, [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    Write-Host $line
    try {
        if (-not (Test-Path -LiteralPath $DataDir)) { New-Item -ItemType Directory -Path $DataDir -Force | Out-Null }
        Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
    } catch { }
}

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Test-TcpPort {
    param([string]$HostName, [int]$Port, [int]$TimeoutMs = 1500)
    $c = New-Object Net.Sockets.TcpClient
    try {
        $t = $c.ConnectAsync($HostName, $Port)
        return ($t.Wait($TimeoutMs) -and $c.Connected)
    } catch { return $false } finally { $c.Dispose() }
}

function Test-IsIp { param([string]$s) $ip = $null; return [Net.IPAddress]::TryParse($s, [ref]$ip) }

function Write-TextNoBom {
    param([string]$Path, [string]$Text)
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
}

function Import-Settings {
    # Optional Install-Orbit.settings.psd1 next to this script fills parameters that were not given
    # (used by the double-click and GPO wrappers).
    $f = Join-Path $PSScriptRoot 'Install-Orbit.settings.psd1'
    if (-not (Test-Path -LiteralPath $f)) { return }
    $s = Import-PowerShellDataFile -LiteralPath $f
    Write-Log "Loaded settings from $f"
    if (-not $script:OrbitServer -and $s.ContainsKey('OrbitServer')) { $script:OrbitServer = @($s.OrbitServer) }
    if (-not $script:MeshInstallUrl -and $s.ContainsKey('MeshInstallUrl')) { $script:MeshInstallUrl = $s.MeshInstallUrl }
    if (-not $script:MeshAgentPath -and $s.ContainsKey('MeshAgentPath')) { $script:MeshAgentPath = $s.MeshAgentPath }
    if (-not $script:ZabbixMsiPath -and $s.ContainsKey('ZabbixMsiPath')) { $script:ZabbixMsiPath = $s.ZabbixMsiPath }
    if ($script:Role -eq 'auto' -and $s.ContainsKey('Role')) { $script:Role = $s.Role }
}

function Resolve-PackagePath {
    # Relative paths are relative to the installer folder (so a share or USB stick works).
    param([string]$p)
    if (-not $p) { return $null }
    if ([IO.Path]::IsPathRooted($p)) { return $p }
    return (Join-Path $PSScriptRoot $p)
}

# ---------------------------------------------------------------- role
function Get-DeviceRole {
    $os = Get-CimInstance -ClassName Win32_OperatingSystem
    if ([int]$os.ProductType -eq 1) { return 'pc' }
    # Server OS: RD Session Host = rdp_server.
    try {
        $ts = Get-CimInstance -Namespace 'root/cimv2/TerminalServices' -ClassName Win32_TerminalServiceSetting -ErrorAction Stop
        if ([int]$ts.TerminalServerMode -eq 1) { return 'rdp_server' }
    } catch { }
    try {
        if (Get-Command Get-WindowsFeature -ErrorAction SilentlyContinue) {
            $f = Get-WindowsFeature -Name 'RDS-RD-Server' -ErrorAction Stop
            if ($f -and $f.Installed) { return 'rdp_server' }
        }
    } catch { }
    return 'server'
}

# ---------------------------------------------------------------- server + hosts
function Select-OrbitServer {
    param([string[]]$Candidates)
    foreach ($c in $Candidates) {
        if (Test-TcpPort -HostName $c -Port 10051 -TimeoutMs 1500) { Write-Log "Orbit server reachable: $c"; return $c }
        Write-Log "Orbit server not reachable on TCP 10051: $c" 'WARN'
    }
    Write-Log "No candidate answered now; using the first one ($($Candidates[0])). The agent retries on its own." 'WARN'
    return $Candidates[0]
}

function Set-HostsEntry {
    param([string]$Ip)  # $null = remove our entry
    $lines = @()
    if (Test-Path -LiteralPath $HostsFile) { $lines = @(Get-Content -LiteralPath $HostsFile -Encoding ASCII) }
    $keep = @($lines | Where-Object { $_ -notmatch [regex]::Escape($HostsTag) })
    if ($Ip) { $keep += ("{0}`torbit`t{1}" -f $Ip, $HostsTag) }
    $new = ($keep -join "`r`n") + "`r`n"
    $old = ''; if (Test-Path -LiteralPath $HostsFile) { $old = [IO.File]::ReadAllText($HostsFile) }
    if ($new -ne $old) {
        $attr = (Get-Item -LiteralPath $HostsFile -Force).Attributes
        if ($attr -band [IO.FileAttributes]::ReadOnly) { Set-ItemProperty -LiteralPath $HostsFile -Name Attributes -Value ($attr -bxor [IO.FileAttributes]::ReadOnly) }
        [IO.File]::WriteAllText($HostsFile, $new, [Text.Encoding]::ASCII)
        Write-Log $(if ($Ip) { "hosts: orbit -> $Ip" } else { 'hosts: orbit entry removed' })
    }
}

# ---------------------------------------------------------------- folders + ACLs
function New-OrbitDataDir {
    foreach ($d in @($DataDir, $IdleDir, $CacheDir)) { if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null } }

    $system = New-Object Security.Principal.SecurityIdentifier('S-1-5-18')
    $admins = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')
    $users  = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-545')
    $owner  = New-Object Security.Principal.SecurityIdentifier('S-1-3-0')     # CREATOR OWNER
    $ci_oi  = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $none   = [Security.AccessControl.InheritanceFlags]::None
    $noProp = [Security.AccessControl.PropagationFlags]::None
    $inhOnly = [Security.AccessControl.PropagationFlags]::InheritOnly
    $allow  = [Security.AccessControl.AccessControlType]::Allow

    # Root (and cache, log, buffer via inheritance): SYSTEM + Administrators only; Users may traverse.
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner($admins)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($system, 'FullControl', $ci_oi, $noProp, $allow)))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($admins, 'FullControl', $ci_oi, $noProp, $allow)))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($users, 'Traverse, ReadAttributes, Synchronize', $none, $noProp, $allow)))
    Set-Acl -LiteralPath $DataDir -AclObject $acl
    foreach ($d in @($CacheDir)) {
        $a = Get-Acl -LiteralPath $d; $a.SetAccessRuleProtection($false, $false); Set-Acl -LiteralPath $d -AclObject $a
    }

    # idle\: users can create files here and change/delete only files they created (CREATOR OWNER).
    # They cannot list the folder or read other users' files.
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner($admins)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($system, 'FullControl', $ci_oi, $noProp, $allow)))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($admins, 'FullControl', $ci_oi, $noProp, $allow)))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($users, 'CreateFiles, Traverse, ReadAttributes, Synchronize', $none, $noProp, $allow)))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($owner, 'Modify, Synchronize', $ci_oi, $inhOnly, $allow)))
    Set-Acl -LiteralPath $IdleDir -AclObject $acl
    Write-Log "Data folder ready with ACLs: $DataDir"
}

function Copy-OrbitFiles {
    foreach ($sub in @('collectors', 'helper')) {
        $src = Join-Path $SourceDir $sub
        $dst = Join-Path $ProgramDir $sub
        if (-not (Test-Path -LiteralPath $src)) { throw "Missing package folder: $src" }
        if (-not (Test-Path -LiteralPath $dst)) { New-Item -ItemType Directory -Path $dst -Force | Out-Null }
        # Remove files that no longer exist in the package, then copy the new set.
        $want = @(Get-ChildItem -LiteralPath $src -File | ForEach-Object { $_.Name })
        Get-ChildItem -LiteralPath $dst -File | Where-Object { $want -notcontains $_.Name } | Remove-Item -Force
        Copy-Item -Path (Join-Path $src '*') -Destination $dst -Force
    }
    Write-TextNoBom -Path (Join-Path $ProgramDir 'version.txt') -Text $OrbitVersion
    # Program Files already gives Users read+execute and only admins write: no change needed.
    Write-Log "Orbit files copied to $ProgramDir (version $OrbitVersion)"
}

# ---------------------------------------------------------------- Zabbix Agent 2
function Get-InstalledProduct {
    param([string]$NamePattern)
    foreach ($root in @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall', 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall')) {
        if (-not (Test-Path $root)) { continue }
        foreach ($k in Get-ChildItem -LiteralPath $root) {
            $p = Get-ItemProperty -LiteralPath $k.PSPath
            if ($p.PSObject.Properties['DisplayName'] -and $p.DisplayName -like $NamePattern) {
                return [pscustomobject]@{ Name = $p.DisplayName; Version = $p.DisplayVersion; ProductCode = $k.PSChildName }
            }
        }
    }
    return $null
}

function Get-MsiVersion {
    param([string]$Path)
    try {
        $wi = New-Object -ComObject WindowsInstaller.Installer
        $db = $wi.GetType().InvokeMember('OpenDatabase', 'InvokeMethod', $null, $wi, @($Path, 0))
        $view = $db.GetType().InvokeMember('OpenView', 'InvokeMethod', $null, $db, @("SELECT Value FROM Property WHERE Property='ProductVersion'"))
        $view.GetType().InvokeMember('Execute', 'InvokeMethod', $null, $view, $null) | Out-Null
        $rec = $view.GetType().InvokeMember('Fetch', 'InvokeMethod', $null, $view, $null)
        $v = $rec.GetType().InvokeMember('StringData', 'GetProperty', $null, $rec, 1)
        $view.GetType().InvokeMember('Close', 'InvokeMethod', $null, $view, $null) | Out-Null
        return $v
    } catch { return $null }
}

function Get-ZabbixDir {
    $svc = Get-CimInstance -ClassName Win32_Service -Filter "Name='$ZabbixService'" -ErrorAction SilentlyContinue
    if ($svc -and $svc.PathName -match '^"?([^"]+\\)zabbix_agent2\.exe') { return $Matches[1].TrimEnd('\') }
    return (Join-Path $env:ProgramFiles 'Zabbix Agent 2')
}

function Install-ZabbixAgent {
    param([string]$ServerActive, [string]$DeviceRole)
    $installed = Get-InstalledProduct 'Zabbix Agent 2*'
    $msi = Resolve-PackagePath $ZabbixMsiPath
    $needMsi = $false
    if (-not $installed) {
        if (-not $msi -or -not (Test-Path -LiteralPath $msi)) { throw "Zabbix Agent 2 is not installed and -ZabbixMsiPath was not found: $msi" }
        $needMsi = $true
    } elseif ($msi -and (Test-Path -LiteralPath $msi)) {
        $newV = Get-MsiVersion $msi
        if ($newV -and $installed.Version -and ([version]$newV -gt [version]$installed.Version)) { $needMsi = $true; Write-Log "Upgrading Zabbix Agent 2 $($installed.Version) -> $newV" }
    }

    if ($needMsi) {
        $msiLog = Join-Path $DataDir 'zabbix_msi.log'
        # SKIP=fw: do not open an inbound firewall rule (active checks only). Our config replaces the MSI one.
        $msiArgs = @('/i', "`"$msi`"", '/qn', '/norestart', "/l*v `"$msiLog`"",
                     'SERVER=127.0.0.1', "SERVERACTIVE=`"$ServerActive`"", 'SKIP=fw', 'ENABLEPATH=0')
        Write-Log "Running msiexec for $msi"
        $p = Start-Process -FilePath 'msiexec.exe' -ArgumentList $msiArgs -Wait -PassThru
        if ($p.ExitCode -ne 0 -and $p.ExitCode -ne 3010) { throw "Zabbix MSI failed with exit code $($p.ExitCode) (see $msiLog)" }
        Write-Log "Zabbix Agent 2 MSI done (exit $($p.ExitCode))"
    } else {
        Write-Log "Zabbix Agent 2 already installed ($($installed.Version)); config only"
    }

    $zdir = Get-ZabbixDir
    $confDir = Join-Path $zdir 'zabbix_agent2.d'
    if (-not (Test-Path -LiteralPath $confDir)) { New-Item -ItemType Directory -Path $confDir -Force | Out-Null }

    $tpl = [IO.File]::ReadAllText((Join-Path $SourceDir 'zabbix\zabbix_agent2.conf.template'))
    $conf = $tpl.Replace('{{ORBIT_SERVER}}', $ServerActive).Replace('{{DEVICE_ROLE}}', $DeviceRole).Replace('{{INSTALL_DIR}}', $zdir).Replace('{{DATA_DIR}}', $DataDir)
    $confPath = Join-Path $zdir 'zabbix_agent2.conf'
    $orbitConfSrc = Join-Path $SourceDir 'zabbix\zabbix_agent2.d\orbit.conf'
    $orbitConfDst = Join-Path $confDir 'orbit.conf'

    $changed = $needMsi
    $oldConf = if (Test-Path -LiteralPath $confPath) { [IO.File]::ReadAllText($confPath) } else { '' }
    if ($oldConf -ne $conf) {
        if ($oldConf -and -not (Test-Path -LiteralPath "$confPath.orig")) { Copy-Item -LiteralPath $confPath -Destination "$confPath.orig" }
        Write-TextNoBom -Path $confPath -Text $conf; $changed = $true
    }
    $newOrbit = [IO.File]::ReadAllText($orbitConfSrc)
    $oldOrbit = if (Test-Path -LiteralPath $orbitConfDst) { [IO.File]::ReadAllText($orbitConfDst) } else { '' }
    if ($oldOrbit -ne $newOrbit) { Write-TextNoBom -Path $orbitConfDst -Text $newOrbit; $changed = $true }

    $svc = Get-Service -Name $ZabbixService -ErrorAction SilentlyContinue
    if (-not $svc) { throw "Service '$ZabbixService' not found after install" }
    Set-Service -Name $ZabbixService -StartupType Automatic
    if ($changed -or $svc.Status -ne 'Running') {
        Restart-Service -Name $ZabbixService -Force
        Write-Log "Zabbix Agent 2 restarted with new config (ServerActive=$ServerActive, HostMetadata=orbit;$DeviceRole)"
    }
}

# ---------------------------------------------------------------- scheduled tasks
function Register-OrbitTasks {
    $vbs = Join-Path $ProgramDir 'helper\OrbitSessionHelper.vbs'
    $ps1 = Join-Path $ProgramDir 'helper\OrbitSessionHelper.ps1'
    $wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
    if (Test-Path -LiteralPath $wscript) {
        $action = New-ScheduledTaskAction -Execute $wscript -Argument ('//B //Nologo "{0}"' -f $vbs)
    } else {
        # VBScript removed (future Windows): fall back to a hidden PowerShell (may flash briefly).
        $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $ps1)
    }
    $trigger = New-ScheduledTaskTrigger -AtLogOn        # any user
    # BUILTIN\Users, limited token: runs inside each user's own session as that user.
    $principal = New-ScheduledTaskPrincipal -GroupId 'S-1-5-32-545' -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances Parallel -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskPath $TaskPath -TaskName $HelperTaskName -Action $action -Trigger $trigger `
        -Principal $principal -Settings $settings -Description 'Orbit: reports keyboard/mouse idle time of this session.' -Force | Out-Null
    Write-Log "Scheduled task registered: $TaskPath$HelperTaskName"
    # Users already logged on get the helper at their next logon. Try to start it now as well.
    try { Start-ScheduledTask -TaskPath $TaskPath -TaskName $HelperTaskName } catch { }

    # Windows Update scan as SYSTEM, every 6 h (random start minute spreads load across PCs) + 15 min after boot.
    $sec = Join-Path $ProgramDir 'collectors\security.ps1'
    $wuAction = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -WuScan' -f $sec)
    $start = (Get-Date).Date.AddHours(1).AddMinutes((Get-Random -Minimum 0 -Maximum 360))
    $t1 = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Hours 6)
    $t2 = New-ScheduledTaskTrigger -AtStartup
    $t2.Delay = 'PT15M'
    $wuPrincipal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
    $wuSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Priority 7
    Register-ScheduledTask -TaskPath $TaskPath -TaskName $WuTaskName -Action $wuAction -Trigger @($t1, $t2) `
        -Principal $wuPrincipal -Settings $wuSettings -Description 'Orbit: counts pending Windows updates for the dashboard.' -Force | Out-Null
    Write-Log "Scheduled task registered: $TaskPath$WuTaskName"
}

# ---------------------------------------------------------------- MeshCentral
function Install-MeshAgent {
    if ($SkipMesh) { Write-Log 'MeshCentral agent skipped (-SkipMesh)'; return }
    $svc = Get-Service -Name $MeshService -ErrorAction SilentlyContinue
    if ($svc -and -not $ForceMesh) { Write-Log 'MeshCentral agent already installed; skipped (use -ForceMesh to reinstall)'; return }

    $exe = Resolve-PackagePath $MeshAgentPath
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) {
        if (-not $MeshInstallUrl) { Write-Log 'No MeshCentral agent given (-MeshAgentPath / -MeshInstallUrl); skipped' 'WARN'; return }
        $exe = Join-Path $env:TEMP 'orbit-meshagent.exe'
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Write-Log "Downloading MeshCentral agent from $MeshInstallUrl"
        (New-Object Net.WebClient).DownloadFile($MeshInstallUrl, $exe)
    }
    $p = Start-Process -FilePath $exe -ArgumentList '-fullinstall' -PassThru -WindowStyle Hidden
    if (-not $p.WaitForExit(300000)) { try { $p.Kill() } catch { }; throw 'MeshCentral agent install timed out' }
    Write-Log "MeshCentral agent install finished (exit $($p.ExitCode))"
}

function Uninstall-MeshAgent {
    foreach ($dir in @((Join-Path $env:ProgramFiles 'Mesh Agent'), (Join-Path ${env:ProgramFiles(x86)} 'Mesh Agent'))) {
        $exe = Join-Path $dir 'MeshAgent.exe'
        if (Test-Path -LiteralPath $exe) {
            $p = Start-Process -FilePath $exe -ArgumentList '-fulluninstall' -PassThru -WindowStyle Hidden
            [void]$p.WaitForExit(300000)
            Write-Log "MeshCentral agent removed (exit $($p.ExitCode))"
            return
        }
    }
    Write-Log 'MeshCentral agent not found; nothing to remove'
}

# ---------------------------------------------------------------- uninstall
function Invoke-Uninstall {
    Write-Log '=== Orbit uninstall started ==='
    foreach ($t in @($HelperTaskName, $WuTaskName)) {
        try { Unregister-ScheduledTask -TaskPath $TaskPath -TaskName $t -Confirm:$false -ErrorAction Stop; Write-Log "Task removed: $t" } catch { }
    }
    Get-CimInstance -ClassName Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*OrbitSessionHelper.ps1*' } |
        ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop } catch { } }

    Uninstall-MeshAgent

    $z = Get-InstalledProduct 'Zabbix Agent 2*'
    if ($z) {
        $p = Start-Process -FilePath 'msiexec.exe' -ArgumentList @('/x', $z.ProductCode, '/qn', '/norestart') -Wait -PassThru
        Write-Log "Zabbix Agent 2 removed (exit $($p.ExitCode))"
    }

    if (Test-Path -LiteralPath $ProgramDir) { Remove-Item -LiteralPath $ProgramDir -Recurse -Force; Write-Log "Removed $ProgramDir" }
    try { Set-HostsEntry -Ip $null } catch { Write-Log "hosts cleanup failed: $($_.Exception.Message)" 'WARN' }
    # Keep install.log for the record; remove the rest of the data folder.
    Get-ChildItem -LiteralPath $DataDir -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -ne 'install.log' } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Write-Log '=== Orbit uninstall finished ==='
}

# ---------------------------------------------------------------- main
if (-not (Test-IsAdmin)) { Write-Error 'Run Install-Orbit.ps1 as Administrator (or SYSTEM).'; exit 5 }

try {
    if ($Uninstall) { Invoke-Uninstall; exit 0 }

    Write-Log "=== Orbit install $OrbitVersion started on $env:COMPUTERNAME as $([Security.Principal.WindowsIdentity]::GetCurrent().Name) ==="
    Import-Settings
    if (-not $OrbitServer -or $OrbitServer.Count -eq 0) { throw 'No -OrbitServer given (and no Install-Orbit.settings.psd1).' }

    $deviceRole = if ($Role -eq 'auto') { Get-DeviceRole } else { $Role }
    Write-Log "Role: $deviceRole"

    New-OrbitDataDir

    $picked = Select-OrbitServer -Candidates $OrbitServer
    $first = $picked
    if (Test-IsIp $picked) {
        try { Set-HostsEntry -Ip $picked; $first = 'orbit' }
        catch { Write-Log "Could not write hosts file ($($_.Exception.Message)); using the IP directly" 'WARN' }
    }
    # Failover list: picked address first, then the other candidates. ';' = same server, try next.
    $serverActive = (@($first) + @($OrbitServer | Where-Object { $_ -ne $picked })) -join ';'

    Copy-OrbitFiles
    Install-ZabbixAgent -ServerActive $serverActive -DeviceRole $deviceRole
    Register-OrbitTasks
    try { Install-MeshAgent } catch { Write-Log "MeshCentral agent: $($_.Exception.Message)" 'ERROR' }

    $state = [ordered]@{
        version = $OrbitVersion; role = $deviceRole; server_active = $serverActive
        installed_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    Write-TextNoBom -Path (Join-Path $DataDir 'installed.json') -Text (ConvertTo-Json -InputObject $state -Compress)
    Write-Log '=== Orbit install finished OK ==='
    exit 0
} catch {
    Write-Log ("FAILED: {0} (line {1})" -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber) 'ERROR'
    exit 1
}
