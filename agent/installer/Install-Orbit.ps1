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

    The Orbit VM runs behind VirtualBox NAT on the host WIN-OBU4J742GQC. PCs reach it at the host's
    IPs (192.168.5.67 on the main LAN, 192.168.72.67 on the directly attached LAN) on these host ports:
        Main port set: Zabbix 10051, HTTPS 8443   (orbit-live, or orbit-test while orbit-live does not exist)
        Alt port set : Zabbix 20051, HTTPS 9443   (orbit-test while orbit-live also runs)
    Caddy serves every site on that one HTTPS port by host name: orbit, mesh.orbit, zabbix.orbit, n8n.orbit.

    Steps:
      1. Detect role (pc / server / rdp_server) unless -Role is given.
      2. Pick the Orbit server address: candidates on this PC's own subnet first, then the others in
         the given order; the first that answers on the Zabbix port (1.5 s timeout each, candidates
         only - no scanning) wins. Write one hosts line "<ip> orbit mesh.orbit zabbix.orbit n8n.orbit".
      3. Create C:\ProgramData\Orbit with ACLs (users may only create/replace their own idle file). A folder,
         file or link that a normal user put there in advance (to swap files the SYSTEM tasks use) is removed. If
         the folder itself was made by a normal user, it is moved aside (Orbit.old-<time>) and a new one is created
         with its ACL in the create call; install.log is written only after that.
      4. Only with -TrustRootCa (or TrustRootCa = $true in the settings file): import bin\orbit-root-ca.crt
         (Caddy's local root CA) into LocalMachine\Root, so browsers on this PC trust https://orbit:8443.
         Meant for the PCs of dashboard users only. The agent itself does not need it (the updater pins the
         CA file, the MeshCentral agent pins its server). A PC that already trusts it keeps it.
      5. Windows Security (T11, collectors\OrbitDefender.ps1): add exactly Orbit's own folders to the allowed list and
         check them (Tamper Protection or a policy can refuse: logged, the install goes on; -NoDefenderExclusion skips
         it). Then copy collectors + helper to C:\Program Files\Orbit.
      6. Install/upgrade Zabbix Agent 2 (MSI, silent, Authenticode signer checked), write our
         zabbix_agent2.conf (ServerActive=orbit:<port>, HostMetadata=orbit;<role>;key=<device_key>,
         HostInterface=<this PC's IP towards Orbit>, no listening port, an allow-list of item keys) +
         orbit.conf. The outside-checker PC gets HostMetadata=orbit;<role>;outside_checker;key=<device_key>
         and outside-targets.json. With bin\orbit-zabbix.psk the agent encrypts its traffic with that
         pre-shared key (C:\ProgramData\Orbit\zabbix-agent.psk, SYSTEM and Administrators only).
         T12: the agent then runs as the service "OrbitMonitor" (display name "Orbit Monitor") from OrbitMonitor.exe, a
         byte-for-byte copy of the signed zabbix_agent2.exe, with restart-on-failure actions; the MSI's "Zabbix Agent 2"
         service is removed only once OrbitMonitor runs, else it is put back (updater\ServiceGuard.ps1). After step 8 the
         MeshCentral agent's service (still named "Mesh Agent") is shown as "Orbit Remote", when it is Orbit's own.
      7. Register scheduled tasks: session helper (at logon of any user, in the user's session),
         the Windows Update scan (SYSTEM, every 6 h) and Orbit Agent Update (SYSTEM, every 15 min and
         after start-up: updater\updater.ps1 installs signed updates rolled out on the dashboard).
         Update trust: installer\update-pubkey.txt -> C:\Program Files\Orbit\update-pubkey.txt, the root CA
         is pinned as C:\Program Files\Orbit\orbit-root-ca.crt, and a random update identity is created in
         C:\ProgramData\Orbit\update-id.txt.
         Tray app: when the package has bin\tray\Orbit.exe (built by infra\tools\New-OrbitSetupExe.ps1), it and
         Orbit-Setup.exe go to C:\Program Files\Orbit\tray\ and the task "Orbit Tray" starts the Orbit icon near
         the clock in every user session at logon. A package without them keeps the installed ones.
         Restrictions (agent 0.3.0): policy\ -> C:\Program Files\Orbit\policy\ and the task "Orbit Policy" (SYSTEM, at
         start-up, at every sign-in and every 15 min) applies the restrictions set on the dashboard
         (policy\Orbit-Policy.ps1; docs/policy-contract.md). -Uninstall first undoes them (-RestoreAll).
         Instant updates: the task "Orbit Live" (SYSTEM, at start-up, restarted every 5 min when not running) runs
         updater\OrbitLive.ps1, which pushes USB, sign-in and idle changes to the dashboard at once (docs/live-updates.md).
         Outside door: the task "Orbit Door" (the same schedule) runs updater\OrbitDoor.ps1: in the office it ends at
         once; on another network it connects through the office's one forwarded port with this PC's own certificate
         (docs/setup/outside-door-safety.md). installed.json keeps the office's public address (public_ip) for it.
      8. Install the MeshCentral agent (skipped if already installed, unless -ForceMesh).
      9. Restart the session helpers and tray icons that still run the old files in signed-in (also disconnected)
         sessions, as their users (updater\SessionRelaunch.ps1; needs SYSTEM, so in practice on -Upgrade).
     10. A normal install (not -Upgrade) checks in once with the new updater (-IdentityCheck), so Orbit knows this PC's
         update identity before Orbit Setup sends its details.
    Copied PCs (lab bug L10): when installed.json still has the key of another PC (none of this PC's own BIOS serial,
    UUID, board serial or MACs: the PC was made from a disk image with Orbit installed), every run gives the PC its own
    identity: a new update-id.txt, HostMetadata key=<this PC's key>, installed.json copied_from, and, as the very last
    step, a new MeshCentral node id ("MeshAgent.exe -resetnodeid" + service restart; updater\CopyGuard.ps1). install.log
    says "This PC is a copy of <key>: new Orbit identity made". The updater does the same on its own.
    Everything is logged to C:\ProgramData\Orbit\install.log. The version comes from ..\VERSION.
    C:\ProgramData\Orbit\details.json (the PC's alias, branch, room, ... and the consent; every user may read it)
    is written by Orbit Setup after it sent the details to Orbit; this script keeps it (and -Uninstall removes it).

.PARAMETER OrbitServer
    Candidate IPs of the Orbit host. Default: 192.168.5.67, 192.168.72.67, then the office's public address from
    orbit-public-address.txt next to this script (PCs on other networks, docs/setup/outside-networks.md).
.PARAMETER PortSet
    Main (Zabbix 10051, HTTPS 8443, default) or Alt (Zabbix 20051, HTTPS 9443: the test VM while
    orbit-live also runs).
.PARAMETER MeshAgentPath
    Path to the MeshCentral agent .exe downloaded from MeshCentral ("Add Agent", Windows x64,
    installed as a background service). It carries the server URL and group. Preferred for GPO.
    Default: the only bin\meshagent*.exe, if there is exactly one.
.PARAMETER MeshInstallUrl
    Alternative: URL to download that same .exe from, e.g.
    https://mesh.orbit:8443/meshagents?id=4&meshid=<id>&installflags=0 (needs the root CA trusted on this
    PC, step 4 / -TrustRootCa; the bin\meshagent*.exe way needs nothing).
.PARAMETER ZabbixMsiPath
    Path to the Zabbix Agent 2 MSI. Default: the newest bin\zabbix_agent2-*-windows-amd64-openssl.msi.
.PARAMETER RootCaPath
    Orbit root CA certificate. Default: bin\orbit-root-ca.crt (skipped with a warning if missing).
    Always pinned for the updater; added to the Windows trust store only with -TrustRootCa.
.PARAMETER TrustRootCa
    Also add the Orbit root CA to LocalMachine\Root, so browsers trust the dashboard. Use it only on the
    PCs of people who open the dashboard (admins): a trusted root CA on every PC means anyone who ever gets
    its private key (it lives in the Orbit VM and its backups) could fake any website for every PC.
.PARAMETER UntrustRootCa
    Remove the Orbit root CA from LocalMachine\Root again (only the one this installer added).
.PARAMETER ZabbixPskPath
    Zabbix pre-shared key (hex, 32-512 digits) that encrypts and authenticates the agent's traffic.
    Default: bin\orbit-zabbix.psk, if present. Without it the agent traffic is not encrypted.
    Keep this file out of git and out of update packages; it goes only into the installer zip.
.PARAMETER ZabbixPskIdentity
    The PSK identity that Zabbix expects (Administration > General > Autoregistration). Default: orbit-agents.
.PARAMETER Role
    auto | pc | server | rdp_server
.PARAMETER OutsideChecker
    Makes this PC the outside checker: a branch PC on its own broadband that checks the head office's
    static IPs from outside (collector outside.ps1, Zabbix key orbit.outside). Needs -OutsideTargets.
    Writes C:\ProgramData\Orbit\outside-targets.json and adds ";outside_checker" to HostMetadata, so
    auto-registration also links the "Orbit Outside Checker" template. Use it on ONE PC only.
    Later re-runs without this switch keep the role as long as the targets file exists.
.PARAMETER OutsideTargets
    The static IPs to check, e.g. -OutsideTargets 203.0.113.10,203.0.113.11 (commas or spaces).
.PARAMETER OutsidePorts
    TCP ports to test on every target IP, e.g. -OutsidePorts 443,3389. Default: 443. Ping is always done.
.PARAMETER RemoveOutsideChecker
    Turns the outside-checker role off again (deletes the targets file, removes the metadata suffix).
.PARAMETER NoDefenderExclusion
    Don't add Orbit's folders to Windows Security's allowed list (by default the installer adds exactly Orbit's own
    folders, checks that they are there, and -Uninstall removes them again; collectors\OrbitDefender.ps1). With this
    switch Orbit's earlier exclusions are removed, and -Upgrade keeps the choice. Orbit Setup: the tick box on the
    Permissions page.
.PARAMETER Upgrade
    Non-interactive upgrade of an installed agent, used by the updater with a verified package. Keeps role,
    port set, server and outside-checker settings from C:\ProgramData\Orbit\installed.json and fails when the
    agent is not installed. The update task itself is only created when missing (it may be the caller).
.PARAMETER Uninstall
    Removes everything this installer added. Orbit's restrictions are undone first (the values the PC had before
    come back), then the tasks are removed. When an undo fails the uninstall STOPS (exit 3): Orbit, its engine and
    policy\before.json stay, so nothing is lost.
.PARAMETER Force
    With -Uninstall: remove Orbit even though some restrictions could not be undone (they stay on the PC and the
    original values are lost; a warning is written to the install log).

.EXAMPLE
    .\Install-Orbit.ps1
    (defaults: both host IPs, Main ports, files from bin\)
.EXAMPLE
    .\Install-Orbit.ps1 -PortSet Alt -Role rdp_server
.EXAMPLE
    .\Install-Orbit.ps1 -OutsideChecker -OutsideTargets 203.0.113.10,203.0.113.11 -OutsidePorts 443,3389
    (on the one branch PC with its own broadband)
#>
[CmdletBinding()]
param(
    [string[]]$OrbitServer,
    [ValidateSet('Main', 'Alt')][string]$PortSet = 'Main',
    [string]$MeshInstallUrl,
    [string]$MeshAgentPath,
    [string]$ZabbixMsiPath,
    [string]$RootCaPath,
    [switch]$TrustRootCa,
    [switch]$UntrustRootCa,
    [string]$ZabbixPskPath,
    [string]$ZabbixPskIdentity,
    [ValidateSet('auto', 'pc', 'server', 'rdp_server')][string]$Role = 'auto',
    [string]$SourceDir,
    [switch]$ForceMesh,
    [switch]$SkipMesh,
    [switch]$OutsideChecker,
    [string[]]$OutsideTargets,
    [string[]]$OutsidePorts,
    [switch]$RemoveOutsideChecker,
    [switch]$NoDefenderExclusion,
    [switch]$Upgrade,
    [switch]$Uninstall,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$BoundParams = $PSBoundParameters

$OrbitVersion   = '0.7.9'   # replaced by ..\VERSION below
$DefaultServers = @('192.168.5.67', '192.168.72.67')
# Host ports of the VirtualBox NAT forwards (infra/host/OrbitVM.Common.ps1, $OrbitPortSets).
$PortSets       = @{
    Main = @{ Zabbix = 10051; Https = 8443 }
    Alt  = @{ Zabbix = 20051; Https = 9443 }
}
# Caddy site names (infra/.env.example). All of them point at the same host IP.
$OrbitHostNames = @('orbit', 'mesh.orbit', 'zabbix.orbit', 'n8n.orbit')
# Official Zabbix MSIs whose SHA256 is known. Used only when Windows cannot build the signer's
# certificate chain (offline PC without the root in its store); the signer name is still checked.
$KnownZabbixMsi = @{
    'DD85C5448EDF81BC1DAE551D50BD486DFD9A226CF4A80DB4F6945201DE494FA9' = 'zabbix_agent2-7.0.31-windows-amd64-openssl.msi'
}
$ProgramDir     = Join-Path $env:ProgramFiles 'Orbit'
$DataDir        = Join-Path $env:ProgramData 'Orbit'
$IdleDir        = Join-Path $DataDir 'idle'
$ClipDir        = Join-Path $DataDir 'clip'   # the tray's copy-paste records (collectors\clipboard.ps1, docs/clipboard-report.md)
$CacheDir       = Join-Path $DataDir 'cache'
$LogFile        = Join-Path $DataDir 'install.log'
$HostsFile      = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
$HostsTag       = '# orbit-agent'
$CaStateFile    = Join-Path $DataDir 'root-ca-added.txt'   # thumbprints this installer added to LocalMachine\Root
$OutsideFile    = Join-Path $DataDir 'outside-targets.json' # read by collectors\outside.ps1 (orbit.outside)
$OutsideDefaultPorts = @(443)
$TaskPath       = '\Orbit\'
$HelperTaskName = 'Orbit Session Helper'
$WuTaskName     = 'Orbit WU Scan'
$UpdateTaskName = 'Orbit Agent Update'
$TrayTaskName   = 'Orbit Tray'
$PolicyTaskName = 'Orbit Policy'   # agent 0.3.0: policy\Orbit-Policy.ps1 applies the dashboard's restrictions
$PolicySignInTaskName = 'Orbit Policy Sign-in'   # the same engine at user sign-in (-OnSignIn)
$LiveTaskName   = 'Orbit Live'   # updater\OrbitLive.ps1: pushes USB, sign-in and idle changes to the dashboard at once
$DoorTaskName   = 'Orbit Door'   # updater\OrbitDoor.ps1: outside the office, reaches Orbit through the outside door
$TrayDir        = Join-Path $ProgramDir 'tray'            # Orbit.exe (the icon near the clock) + Orbit-Setup.exe (its "Change details")
$TrayFiles      = @('Orbit.exe', 'Orbit-Setup.exe')
$UpdateIdFile   = Join-Path $DataDir 'update-id.txt'   # random update identity, trusted on first use by the server
$InstalledFile  = Join-Path $DataDir 'installed.json'
$PskFile        = Join-Path $DataDir 'zabbix-agent.psk'   # Zabbix pre-shared key (SYSTEM + Administrators only)
$DefaultPskIdentity = 'orbit-agents'
$DefaultPskSource = 'bin\orbit-zabbix.psk'   # in the installer package (never in git or update packages)
# Full path: the SYSTEM tasks must never pick up a powershell.exe from a user-writable PATH folder.
$PowerShellExe  = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$ZabbixService  = 'Zabbix Agent 2'
$MeshService    = 'Mesh Agent'

if (-not $SourceDir) { $SourceDir = Split-Path -Parent $PSScriptRoot }   # ...\agent
$VersionFile = Join-Path $SourceDir 'VERSION'
if (Test-Path -LiteralPath $VersionFile) {
    $vt = ([IO.File]::ReadAllText($VersionFile)).Trim()
    if ($vt -match '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { $OrbitVersion = $vt }
}
$script:RawDeviceKey = $null
# Lab bug L10: inventory.ps1 says this PC was installed with another PC's key (a copied disk image): $script:CopiedFrom.
$script:CopiedFrom = $null
# updater\CopyGuard.ps1 (agent 0.3.0): the repair steps for a copied PC, shared with the updater. Functions only.
$CopyGuardFile = Join-Path $SourceDir 'updater\CopyGuard.ps1'
if (Test-Path -LiteralPath $CopyGuardFile) { . $CopyGuardFile }
# T11: collectors\OrbitDefender.ps1 (Windows Security's allowed list for Orbit's own folders). Functions only; the
# package's copy, else the installed one (an -Uninstall from an older package still removes Orbit's exclusions).
foreach ($df in @((Join-Path $SourceDir 'collectors\OrbitDefender.ps1'), (Join-Path $ProgramDir 'collectors\OrbitDefender.ps1'))) {
    if (Test-Path -LiteralPath $df) { . $df; break }
}
# ---- T12: Orbit service names (OrbitMonitor, "Orbit Remote") and their restart actions: updater\ServiceGuard.ps1;
# the MeshCentral agent's .msh reader (is it Orbit's agent?): collectors\MeshAgentStatus.ps1. Functions only.
$ServiceGuardFile = Join-Path $SourceDir 'updater\ServiceGuard.ps1'
if (Test-Path -LiteralPath $ServiceGuardFile) { . $ServiceGuardFile }
$MeshStatusFile = Join-Path $SourceDir 'collectors\MeshAgentStatus.ps1'
if (Test-Path -LiteralPath $MeshStatusFile) { . $MeshStatusFile }
# ---- end T12 ----
# Agent 0.7.3: the hosts line (one copy shared with the outside door and Orbit Doctor) and Orbit's tasks through the Task
# Scheduler's COM object (Orbit Doctor's task, the task backups Orbit Doctor re-creates tasks from). Functions only.
foreach ($sf in @('updater\OrbitHosts.ps1', 'updater\OrbitTasks.ps1')) {
    $sfp = Join-Path $SourceDir $sf
    if (Test-Path -LiteralPath $sfp) { . $sfp }
}
# Request 147 (agent 0.7.4): the single "Orbit PC Helper" entry in Programs and Features, the hidden Zabbix / MeshCentral
# entries (recorded in arp-hidden.json) and Orbit's uninstaller in <ProgramDir>\installer. Functions only.
$ArpFile = Join-Path $PSScriptRoot 'OrbitArp.ps1'
if (Test-Path -LiteralPath $ArpFile) { . $ArpFile }
$ArpStateFile = Join-Path $DataDir 'arp-hidden.json'
$DoctorTaskName = 'Orbit Doctor'     # doctor\Orbit-Doctor.ps1: checks the PC Helper and repairs what broke (request 142)
$InstallTaskName = 'Orbit Install'   # the one-time install task the updater and Orbit Doctor start
$InstallLockFile = Join-Path $DataDir 'install.lock'   # held while this script runs (Orbit Doctor never acts meanwhile)
$MonitorCacheDir = Join-Path $CacheDir 'monitor'      # the signed Zabbix MSI, kept for Orbit Doctor
# The program folders, copied next to the installed ones (<name>.new), checked, then swapped in (agent 0.7.3).
$ProgramSubdirs = @('collectors', 'helper', 'updater', 'policy', 'doctor')
$script:SwappedDirs = @()
# install.log lines wait in memory until the data folder is known to be ours (New-OrbitDataDir): this script, running
# as admin, never creates or writes into a C:\ProgramData\Orbit that a normal user made (security review B7).
$script:LogReady = $false
$script:LogBuffer = New-Object System.Collections.Generic.List[string]

# ---------------------------------------------------------------- helpers
function Write-Log {
    param([string]$Message, [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message
    Write-Host $line
    if (-not $script:LogReady) { $script:LogBuffer.Add($line); return }
    try { Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8 } catch { }
}

function Open-OrbitLog {
    # The data folder is ours: write the lines that waited, then log straight to install.log.
    $script:LogReady = $true
    if ($script:LogBuffer.Count -gt 0) {
        try { Add-Content -LiteralPath $LogFile -Value $script:LogBuffer.ToArray() -Encoding UTF8 } catch { }
        $script:LogBuffer.Clear()
    }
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
    if (-not $script:BoundParams.ContainsKey('PortSet') -and $s.ContainsKey('PortSet')) {
        if (@('Main', 'Alt') -notcontains [string]$s.PortSet) { throw "Settings: PortSet must be Main or Alt, not '$($s.PortSet)'" }
        $script:PortSet = [string]$s.PortSet
    }
    if (-not $script:MeshInstallUrl -and $s.ContainsKey('MeshInstallUrl')) { $script:MeshInstallUrl = $s.MeshInstallUrl }
    if (-not $script:MeshAgentPath -and $s.ContainsKey('MeshAgentPath')) { $script:MeshAgentPath = $s.MeshAgentPath }
    if (-not $script:ZabbixMsiPath -and $s.ContainsKey('ZabbixMsiPath')) { $script:ZabbixMsiPath = $s.ZabbixMsiPath }
    if (-not $script:RootCaPath -and $s.ContainsKey('RootCaPath')) { $script:RootCaPath = $s.RootCaPath }
    if (-not $script:TrustRootCa -and -not $script:UntrustRootCa -and $s.ContainsKey('TrustRootCa') -and $s.TrustRootCa -eq $true) { $script:TrustRootCa = [switch]$true }
    if (-not $script:ZabbixPskPath -and $s.ContainsKey('ZabbixPskPath')) { $script:ZabbixPskPath = $s.ZabbixPskPath }
    if (-not $script:ZabbixPskIdentity -and $s.ContainsKey('ZabbixPskIdentity')) { $script:ZabbixPskIdentity = $s.ZabbixPskIdentity }
    if ($script:Role -eq 'auto' -and $s.ContainsKey('Role')) { $script:Role = $s.Role }
    if (-not $script:NoDefenderExclusion -and $s.ContainsKey('NoDefenderExclusion') -and $s.NoDefenderExclusion -eq $true) { $script:NoDefenderExclusion = [switch]$true }   # T11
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
    $os = Get-CimInstance -ClassName Win32_OperatingSystem -OperationTimeoutSec 30   # 0.7.8: never wait forever on a hung WMI
    if ([int]$os.ProductType -eq 1) { return 'pc' }
    # Server OS: RD Session Host = rdp_server.
    try {
        $ts = Get-CimInstance -Namespace 'root/cimv2/TerminalServices' -ClassName Win32_TerminalServiceSetting -OperationTimeoutSec 15 -ErrorAction Stop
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
function ConvertTo-UInt32Ip {
    param([Net.IPAddress]$Ip)
    $b = $Ip.GetAddressBytes(); [Array]::Reverse($b)
    return [BitConverter]::ToUInt32($b, 0)
}

function Get-LocalIPv4 {
    # Up, non-loopback IPv4 addresses of this PC with their mask and whether the NIC has a default gateway.
    $list = @()
    foreach ($n in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
        if ($n.OperationalStatus -ne 'Up' -or $n.NetworkInterfaceType -eq 'Loopback') { continue }
        $p = $n.GetIPProperties()
        $hasGw = @($p.GatewayAddresses | Where-Object { $_.Address.AddressFamily -eq 'InterNetwork' -and -not $_.Address.Equals([Net.IPAddress]::Any) }).Count -gt 0
        foreach ($u in $p.UnicastAddresses) {
            if ($u.Address.AddressFamily -ne 'InterNetwork') { continue }
            $ip = $u.Address.ToString()
            if ($ip.StartsWith('169.254.') -or $ip.StartsWith('127.')) { continue }
            $mask = $u.IPv4Mask
            if (-not $mask -or $mask.Equals([Net.IPAddress]::Any)) { continue }
            $list += [pscustomobject]@{ Ip = $u.Address; Mask = $mask; HasGateway = $hasGw }
        }
    }
    return $list
}

function Test-OnLocalSubnet {
    param([string]$Candidate, [object[]]$Local)
    $c = $null
    if (-not [Net.IPAddress]::TryParse($Candidate, [ref]$c) -or $c.AddressFamily -ne 'InterNetwork') { return $false }
    $ci = ConvertTo-UInt32Ip $c
    foreach ($l in $Local) {
        $m = ConvertTo-UInt32Ip $l.Mask
        if (((ConvertTo-UInt32Ip $l.Ip) -band $m) -eq ($ci -band $m)) { return $true }
    }
    return $false
}

function Get-OrbitPublicServer {
    # The office's public address for PCs on other networks: the first line of orbit-public-address.txt next to this
    # script that isn't a comment (the same file Orbit Setup is built with). Returns its IPv4, or nothing. A name is
    # resolved here, because the hosts file maps the Orbit names to an IP. The port is the port set's (8443 / 10051).
    param([string]$Path = (Join-Path $PSScriptRoot 'orbit-public-address.txt'))
    if (-not (Test-Path -LiteralPath $Path)) { return @() }
    $line = @([IO.File]::ReadAllLines($Path) | ForEach-Object { $_.Trim().TrimStart([char]0xFEFF) } |
        Where-Object { $_ -and -not $_.StartsWith('#') -and -not $_.StartsWith(';') }) | Select-Object -First 1
    if (-not $line) { return @() }
    $h = ($line -replace '^https?://', '' -split '/')[0]
    if ($h -match '^(.+):(\d+)$') { $h = $Matches[1] }
    if (Test-IsIp $h) { return @($h) }
    if ($h -notmatch '^[A-Za-z0-9.-]{1,253}$') { Write-Log "orbit-public-address.txt: '$line' is not an address; ignored" 'WARN'; return @() }
    $ips = @()
    try { $ips = @([Net.Dns]::GetHostAddresses($h) | Where-Object { $_.AddressFamily -eq 'InterNetwork' } | ForEach-Object { $_.ToString() }) } catch { }
    if ($ips.Count -eq 0) { Write-Log "Public address '$h' (orbit-public-address.txt) does not resolve now; office addresses only" 'WARN'; return @() }
    return @($ips[0])
}

function Select-OrbitServer {
    # Candidates on this PC's own subnet first (e.g. 192.168.72.67 for a PC on 192.168.72.x, which has
    # no route to 192.168.5.67), then the rest in the given order. First one answering on the Zabbix port wins.
    param([string[]]$Candidates, [int]$Port)
    $local = @(Get-LocalIPv4)
    $near = @($Candidates | Where-Object { Test-OnLocalSubnet -Candidate $_ -Local $local })
    $ordered = @($near) + @($Candidates | Where-Object { $near -notcontains $_ })
    Write-Log ("Server candidates in test order: {0} (TCP {1})" -f ($ordered -join ', '), $Port)
    foreach ($c in $ordered) {
        if (Test-TcpPort -HostName $c -Port $Port -TimeoutMs 1500) { Write-Log "Orbit server reachable: ${c}:$Port"; return $c }
        Write-Log "Orbit server not reachable on TCP ${Port}: $c" 'WARN'
    }
    Write-Log "No candidate answered now; using $($ordered[0]). The agent retries on its own." 'WARN'
    return $ordered[0]
}

function Get-SourceIPv4 {
    # The local IPv4 this PC uses to reach $Target (routing table lookup; a UDP "connect" sends nothing).
    # This is what Zabbix should show as the host interface, because behind VirtualBox NAT the server only
    # sees the NAT gateway. Fallback: the first IPv4 on a NIC with a default gateway.
    param([string]$Target, [int]$Port)
    $u = New-Object Net.Sockets.UdpClient
    try {
        $u.Connect($Target, $Port)
        $ip = ([Net.IPEndPoint]$u.Client.LocalEndPoint).Address.ToString()
        if ($ip -and $ip -ne '0.0.0.0' -and -not $ip.StartsWith('127.')) { return $ip }
    } catch { } finally { $u.Close() }
    $gw = @(Get-LocalIPv4 | Where-Object { $_.HasGateway }) | Select-Object -First 1
    if ($gw) { return $gw.Ip.ToString() }
    return $null
}

function Set-HostsEntry {
    # ONE line "<ip>  orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent ..." (older Orbit lines removed), written
    # only when it would change. The shared copy is updater\OrbitHosts.ps1 (the outside door and Orbit Doctor use it too).
    param([string]$Ip)  # $null = remove our entry
    if (-not (Get-Command Set-OrbitHostsLine -ErrorAction SilentlyContinue)) { throw 'the package has no updater\OrbitHosts.ps1' }
    $changed = Set-OrbitHostsLine -HostsFile $HostsFile -Ip $Ip -Why 'added by the Orbit installer' -Names $OrbitHostNames -Tag $HostsTag -Log { param($m) Write-Log $m }
    if ($changed) { Write-Log $(if ($Ip) { "hosts: $($OrbitHostNames -join ' ') -> $Ip" } else { 'hosts: Orbit entry removed' }) }
    else { Write-Log $(if ($Ip) { "hosts: already $($OrbitHostNames -join ' ') -> $Ip" } else { 'hosts: no Orbit entry' }) }
}

# ---------------------------------------------------------------- root CA
function Install-OrbitRootCa {
    # Caddy's local root CA (tls internal) in the Windows trust store, so browsers on this PC trust the
    # dashboard (https://orbit:<port>). OPT-IN since the 2026-09-28 security review: the agent does not need
    # it (the updater pins C:\Program Files\Orbit\orbit-root-ca.crt, the MeshCentral agent pins its server),
    # and a root CA trusted by every PC lets whoever gets its key (VM disk, backups) fake ANY website there.
    #   -TrustRootCa    add it (the PCs of dashboard users)
    #   -UntrustRootCa  remove what this installer added
    #   neither         keep what the PC has: where this installer added a root CA before (upgrades of 0.2.x),
    #                   a renewed CA is added too; a new install adds nothing.
    # Recorded in $CaStateFile only when THIS installer added it. Returns $true when the CA is trusted afterwards.
    if ($UntrustRootCa) { Uninstall-OrbitRootCa; return $false }
    $keep = (Test-Path -LiteralPath $CaStateFile) -and [bool](@(Get-Content -LiteralPath $CaStateFile | Where-Object { $_.Trim() }).Count)
    $p = Resolve-PackagePath $(if ($RootCaPath) { $RootCaPath } else { 'bin\orbit-root-ca.crt' })
    if (-not $p -or -not (Test-Path -LiteralPath $p)) {
        if ($TrustRootCa -or $keep) { Write-Log "Root CA not found ($p): browsers on this PC will show a certificate warning for Orbit" 'WARN' }
        return $false
    }
    $cert = New-Object Security.Cryptography.X509Certificates.X509Certificate2($p)
    if ($cert.Subject -ne $cert.Issuer) { Write-Log "Root CA skipped: $p is not a self-signed root ($($cert.Subject))" 'WARN'; return $false }
    $store = New-Object Security.Cryptography.X509Certificates.X509Store('Root', 'LocalMachine')
    $store.Open('ReadWrite')
    try {
        $found = $store.Certificates.Find('FindByThumbprint', $cert.Thumbprint, $false)
        if ($found.Count -gt 0) {
            Write-Log "Root CA already trusted: $($cert.Subject) ($($cert.Thumbprint))"
            return $true
        }
        if (-not $TrustRootCa -and -not $keep) {
            Write-Log 'Root CA not added to the Windows trust store (the agent does not need it). On PCs of dashboard users run the installer with -TrustRootCa.'
            return $false
        }
        $store.Add($cert)
        Add-Content -LiteralPath $CaStateFile -Value $cert.Thumbprint -Encoding ASCII
        Write-Log "Root CA added to LocalMachine\Root: $($cert.Subject) ($($cert.Thumbprint))"
        return $true
    } finally { $store.Close() }
}

function Uninstall-OrbitRootCa {
    if (-not (Test-Path -LiteralPath $CaStateFile)) { Write-Log 'Root CA: none added by this installer'; return }
    $thumbs = @(Get-Content -LiteralPath $CaStateFile | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    $store = New-Object Security.Cryptography.X509Certificates.X509Store('Root', 'LocalMachine')
    $store.Open('ReadWrite')
    try {
        foreach ($t in $thumbs) {
            foreach ($c in @($store.Certificates.Find('FindByThumbprint', $t, $false))) { $store.Remove($c); Write-Log "Root CA removed: $($c.Subject) ($t)" }
        }
    } finally { $store.Close() }
    Remove-Item -LiteralPath $CaStateFile -Force -ErrorAction SilentlyContinue
}

# ---------------------------------------------------------------- folders + ACLs
function Get-TrustedOwnerSids {
    # Owners whose files in the data folder are trusted: SYSTEM, Administrators, TrustedInstaller, the account
    # running this installer and the direct members of the local Administrators group (files an earlier
    # install created as one of them).
    $sids = @('S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464',
              [Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
    try {
        # The group name is localized, so it is looked up from its well-known SID.
        $name = (New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')).Translate([Security.Principal.NTAccount]).Value.Split('\')[-1]
        $group = [ADSI]("WinNT://./{0},group" -f $name)
        foreach ($m in @($group.psbase.Invoke('Members'))) {
            $bytes = $m.GetType().InvokeMember('objectSid', 'GetProperty', $null, $m, $null)
            if ($bytes) { $sids += (New-Object Security.Principal.SecurityIdentifier([byte[]]$bytes, 0)).Value }
        }
    } catch { Write-Log "Could not list the local Administrators group ($($_.Exception.Message)); trusting SYSTEM/Administrators/this account only" 'WARN' }
    return @($sids | Select-Object -Unique)
}

function Get-OrbitOwnerSid {
    # The owner SID of a file or folder (the item itself, never a link target); $null when it can't be read.
    param([IO.FileSystemInfo]$Item)
    try { return $Item.GetAccessControl([Security.AccessControl.AccessControlSections]::Owner).GetOwner([Security.Principal.SecurityIdentifier]).Value } catch { return $null }
}

function Move-OrbitUntrustedDir {
    # A folder at -Path that a normal user made (owner not in -TrustedSids) is never locked in place: a handle the user
    # opened before keeps its rights after an ACL change, so files there could be swapped while this script runs as
    # admin (security review B7). It is renamed aside to "<name>.old-<time>" (nothing in it is used again) and that
    # path is returned; $null when there is no folder or it is trusted. Links and files are left to the caller.
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string[]]$TrustedSids)
    $di = New-Object IO.DirectoryInfo($Path)
    if (-not $di.Exists -or ($di.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $null }
    $owner = Get-OrbitOwnerSid $di
    if ($owner -and ($TrustedSids -contains $owner)) { return $null }
    $aside = '{0}.old-{1}' -f $di.FullName.TrimEnd('\'), (Get-Date -Format 'yyyyMMdd-HHmmss')
    if (Test-Path -LiteralPath $aside) { $aside += '-' + [guid]::NewGuid().ToString('N').Substring(0, 6) }
    [IO.Directory]::Move($di.FullName, $aside)
    return $aside
}

function New-OrbitDirWithAcl {
    # Creates -Path with -Acl set in the create call itself (no moment with inherited rights a user could use), then
    # checks the folder there: a link, or a folder someone slipped in first (owner not in -TrustedSids), is an error.
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][Security.AccessControl.DirectorySecurity]$Acl,
        [Parameter(Mandatory = $true)][string[]]$TrustedSids
    )
    [void][IO.Directory]::CreateDirectory($Path, $Acl)
    $di = New-Object IO.DirectoryInfo($Path)
    $owner = Get-OrbitOwnerSid $di
    if (($di.Attributes -band [IO.FileAttributes]::ReparsePoint) -or -not ($owner -and ($TrustedSids -contains $owner))) {
        throw "$Path was replaced by someone else while it was being created (owner $owner)"
    }
}

function Test-OrbitDataDirOurs {
    # True when the data folder is a real folder made by SYSTEM or an administrator (safe to write into as admin).
    $di = New-Object IO.DirectoryInfo($DataDir)
    if (-not $di.Exists -or ($di.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
    $owner = Get-OrbitOwnerSid $di
    return ([bool]$owner -and ((Get-TrustedOwnerSids) -contains $owner))
}

function Remove-OrbitItemNoFollow {
    # Deletes a file or folder without ever following a link: a junction or symbolic link is removed as a
    # link and whatever it points to stays untouched.
    param([IO.FileSystemInfo]$Item)
    $isLink = [bool]($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)
    if ($Item -is [IO.DirectoryInfo]) {
        if (-not $isLink) {
            foreach ($c in $Item.GetFileSystemInfos()) { Remove-OrbitItemNoFollow $c }
            $Item.Attributes = [IO.FileAttributes]::Normal
        }
        [IO.Directory]::Delete($Item.FullName, $false)
    } else {
        if (-not $isLink) { $Item.Attributes = [IO.FileAttributes]::Normal }
        [IO.File]::Delete($Item.FullName)
    }
}

function Repair-OrbitDataTree {
    # Normal users can create folders in C:\ProgramData until the installer locks C:\ProgramData\Orbit. Someone
    # could prepare it in advance (e.g. a "cache" junction to their own folder, where the SYSTEM collectors
    # load compiled DLLs from) to get SYSTEM rights later. This removes every link (junction/symlink) and every
    # file or folder whose owner is not in -TrustedSids. Files directly inside the -UserFileDirs folders
    # (idle\: one file per user session, owned by that user) may belong to users. Links are never followed.
    # Run it after the folder's ACL is locked, so nothing new can appear. Returns the removed paths.
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string[]]$TrustedSids, [string[]]$UserFileDirs = @())
    $removed = New-Object System.Collections.Generic.List[string]
    $root = New-Object IO.DirectoryInfo($Path)
    if (-not $root.Exists) { return }
    $userDirs = @($UserFileDirs | ForEach-Object { [IO.Path]::GetFullPath($_).TrimEnd('\') })
    $stack = New-Object System.Collections.Stack
    $stack.Push($root)
    while ($stack.Count -gt 0) {
        $dir = $stack.Pop()
        $inUserDir = @($userDirs | Where-Object { $_ -ieq $dir.FullName.TrimEnd('\') }).Count -gt 0
        foreach ($item in $dir.GetFileSystemInfos()) {
            $isLink = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
            $ok = -not $isLink
            if ($ok -and -not ($inUserDir -and $item -is [IO.FileInfo])) {
                $owner = $null
                try { $owner = $item.GetAccessControl([Security.AccessControl.AccessControlSections]::Owner).GetOwner([Security.Principal.SecurityIdentifier]).Value } catch { }
                $ok = [bool]$owner -and ($TrustedSids -contains $owner)
            }
            if (-not $ok) {
                Remove-OrbitItemNoFollow $item
                $removed.Add($item.FullName)
            } elseif ($item -is [IO.DirectoryInfo]) {
                $stack.Push($item)
            }
        }
    }
    return $removed.ToArray()
}

function New-OrbitDataDir {
    # A data folder that is itself a link (prepared by a user) is removed as a link and created fresh. A folder a normal
    # user made is never locked in place (handles they opened before keep their rights): it is moved aside and a new one
    # is created with its ACL in the create call (security review B7). Only then does install.log get written.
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

    $trusted = Get-TrustedOwnerSids
    for ($try = 1; ; $try++) {
        if (Test-Path -LiteralPath $DataDir) {
            $di = Get-Item -LiteralPath $DataDir -Force
            if (($di.Attributes -band [IO.FileAttributes]::ReparsePoint) -or -not $di.PSIsContainer) {
                Remove-OrbitItemNoFollow $di
                Write-Log "$DataDir was a link or a file, not a folder: removed (the link target is untouched), folder created fresh" 'WARN'
            } else {
                $aside = Move-OrbitUntrustedDir -Path $DataDir -TrustedSids $trusted
                if ($aside) { Write-Log "$DataDir was made by a normal user, not by Orbit: moved aside to $aside (nothing in it is used), a new folder is created" 'WARN' }
            }
        }
        try {
            if (-not (Test-Path -LiteralPath $DataDir)) { New-OrbitDirWithAcl -Path $DataDir -Acl $acl -TrustedSids $trusted }
            break
        } catch {
            if ($try -ge 3) { throw }
            Write-Log "$($_.Exception.Message); trying again" 'WARN'
        }
    }
    Set-Acl -LiteralPath $DataDir -AclObject $acl   # a folder an earlier install made gets the same ACL again
    Open-OrbitLog
    # Locked now: only SYSTEM and administrators can add anything. Remove what a user may have put here before.
    foreach ($r in (Repair-OrbitDataTree -Path $DataDir -TrustedSids $trusted -UserFileDirs @($IdleDir, $ClipDir))) {
        Write-Log "Removed from the data folder (a link, or not owned by SYSTEM/Administrators): $r" 'WARN'
    }
    foreach ($d in @($IdleDir, $ClipDir, $CacheDir)) { if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null } }
    foreach ($d in @($CacheDir)) {
        # Inherit the root's ACL only (no extra entries of its own).
        $a = Get-Acl -LiteralPath $d
        foreach ($rule in @($a.Access | Where-Object { -not $_.IsInherited })) { [void]$a.RemoveAccessRuleSpecific($rule) }
        $a.SetAccessRuleProtection($false, $false); Set-Acl -LiteralPath $d -AclObject $a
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
    # clip\: the tray app appends one line per copy to its own <session>-<SID>.jsonl (the copy-paste report).
    Set-Acl -LiteralPath $ClipDir -AclObject (New-OrbitClipDirAcl)
    Write-Log "Data folder ready with ACLs: $DataDir"
}

function New-OrbitClipDirAcl {
    # clip\: Users may create files and only append to the files they created (CREATOR OWNER); OWNER RIGHTS limits the
    # owner to the same, so a user can't read, rewrite, re-permission or delete a file (theirs or anyone's), nor list
    # the folder. SYSTEM (collectors\clipboard.ps1 reads and truncates) and Administrators: full control.
    $system = New-Object Security.Principal.SecurityIdentifier('S-1-5-18')
    $admins = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')
    $users  = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-545')
    $creator = New-Object Security.Principal.SecurityIdentifier('S-1-3-0')    # CREATOR OWNER
    $ownerRights = New-Object Security.Principal.SecurityIdentifier('S-1-3-4') # OWNER RIGHTS
    $ci_oi  = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    $oi     = [Security.AccessControl.InheritanceFlags]::ObjectInherit
    $none   = [Security.AccessControl.InheritanceFlags]::None
    $noProp = [Security.AccessControl.PropagationFlags]::None
    $inhOnly = [Security.AccessControl.PropagationFlags]::InheritOnly
    $allow  = [Security.AccessControl.AccessControlType]::Allow
    $append = [Security.AccessControl.FileSystemRights]'AppendData, ReadAttributes, Synchronize'
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner($admins)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($system, 'FullControl', $ci_oi, $noProp, $allow)))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($admins, 'FullControl', $ci_oi, $noProp, $allow)))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($users, 'CreateFiles, Traverse, ReadAttributes, Synchronize', $none, $noProp, $allow)))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($creator, $append, $oi, $inhOnly, $allow)))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($ownerRights, $append, $oi, $inhOnly, $allow)))
    return $acl
}

function Copy-OrbitFiles {
    # C21.11: the policy task is disabled and its run lock awaited before its files are replaced, then enabled again.
    $policyPaused = (Test-Path -LiteralPath (Join-Path $ProgramDir 'policy')) -and (Test-Path -LiteralPath (Join-Path $SourceDir 'policy'))
    if ($policyPaused) { Suspend-OrbitPolicyTasks }
    try { Copy-OrbitFilesInner } finally { if ($policyPaused) { Resume-OrbitPolicyTasks } }
}

function Copy-OrbitFilesInner {
    # Agent 0.7.3 (request 142, DESKTOP-I0ICHHL: an antivirus denied one write and left old and new files mixed):
    #   1. each program folder is copied next to the installed one (<name>.new) and every file is checked against the
    #      package (SHA-256): a write that was blocked or changed stops the install here, before anything installed is
    #      touched;
    #   2. then swapped: <name> -> <name>.old, <name>.new -> <name>. The .old folders stay until the install has finished
    #      (Complete-OrbitFolderSwap); a failure later in the run puts them back (Undo-OrbitFolderSwap, main's catch).
    # A folder Windows won't rename (a program has it open) is updated in place from the checked copy instead.
    if (-not (Test-Path -LiteralPath $ProgramDir)) { New-Item -ItemType Directory -Path $ProgramDir -Force | Out-Null }
    Repair-OrbitFolderSwapLeftovers
    $plan = @()
    foreach ($sub in $ProgramSubdirs) {
        $src = Join-Path $SourceDir $sub
        if ($sub -eq 'updater' -and -not (Test-Path -LiteralPath $src)) { Write-Log 'Package has no updater folder: auto-update not installed' 'WARN'; continue }
        if ($sub -eq 'policy' -and -not (Test-Path -LiteralPath $src)) { Write-Log 'Package has no policy folder: restrictions are not applied on this PC' 'WARN'; continue }
        if ($sub -eq 'doctor' -and -not (Test-Path -LiteralPath $src)) { Write-Log 'Package has no doctor folder: Orbit Doctor is not installed' 'WARN'; continue }
        if (-not (Test-Path -LiteralPath $src)) { throw "Missing package folder: $src" }
        $plan += $sub
    }
    foreach ($sub in $plan) { Copy-OrbitFolderChecked -Source (Join-Path $SourceDir $sub) -Target (Join-Path $ProgramDir "$sub.new") }
    $script:SwappedDirs = @(Switch-OrbitFolders -Names $plan)
    # version.txt is written at the very end of a successful run (see main).
    Copy-Item -LiteralPath (Join-Path $SourceDir 'VERSION') -Destination (Join-Path $ProgramDir 'VERSION') -Force -ErrorAction SilentlyContinue
    # Program Files already gives Users read+execute and only admins write: no change needed.
    Write-Log "Orbit files copied to $ProgramDir (version $OrbitVersion)"
}

function Get-OrbitTreeHashes {
    # Relative path (lower case) -> SHA-256 of every file under -Path.
    param([Parameter(Mandatory = $true)][string]$Path)
    $root = [IO.Path]::GetFullPath($Path).TrimEnd('\') + '\'
    $h = @{}
    foreach ($f in @(Get-ChildItem -LiteralPath $Path -File -Recurse -Force -ErrorAction Stop)) {
        $h[$f.FullName.Substring($root.Length).ToLowerInvariant()] = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
    }
    return $h
}

function Copy-OrbitFolderChecked {
    # A fresh copy of -Source at -Target, checked file by file. Throws (and removes the copy) when a file is missing or
    # differs: an antivirus blocked or changed a write.
    param([Parameter(Mandatory = $true)][string]$Source, [Parameter(Mandatory = $true)][string]$Target)
    if (Test-Path -LiteralPath $Target) { Remove-OrbitItemNoFollow (Get-Item -LiteralPath $Target -Force) }
    New-Item -ItemType Directory -Path $Target -Force | Out-Null
    try {
        Copy-Item -Path (Join-Path $Source '*') -Destination $Target -Recurse -Force
        $want = Get-OrbitTreeHashes -Path $Source
        $got = Get-OrbitTreeHashes -Path $Target
        foreach ($k in $want.Keys) {
            if (-not $got.ContainsKey($k)) { throw "the copy of $k is missing (an antivirus may have blocked it)" }
            if ($got[$k] -ne $want[$k]) { throw "the copy of $k differs from the package (an antivirus may have changed it)" }
        }
    } catch {
        try { Remove-OrbitItemNoFollow (Get-Item -LiteralPath $Target -Force) } catch { }
        throw "Orbit files could not be copied to $Target ($($_.Exception.Message)); the installed files are unchanged"
    }
}

$script:SwapRetryTries = 5
$script:SwapRetrySeconds = 5

function Move-OrbitDirRetry {
    # 23 Oct 2026 (360 Total Security: "Access to the path ...\policy.new is denied"): an antivirus scanning the new
    # folder holds it for a few seconds. Try a few times (5 tries over about 20 s) before the swap is rolled back.
    param([string]$From, [string]$To)
    for ($i = 1; $i -le $script:SwapRetryTries; $i++) {
        try { [IO.Directory]::Move($From, $To); return } catch {
            $m = $_.Exception.Message
            if ($i -ge $script:SwapRetryTries -or $m -notmatch '(?i)denied|in use|another process|sharing violation') { throw }
            Write-Log "Program folder $(Split-Path -Leaf $From) is locked ($m); try $i of $($script:SwapRetryTries), waiting" 'WARN'
            Start-Sleep -Seconds $script:SwapRetrySeconds
        }
    }
}

function Get-OrbitSwapAvName {
    # The name of another antivirus on this PC (Windows Security Center), or $null. Tests replace it.
    try {
        if (-not (Get-Command Get-OrbitAvOtherProducts -ErrorAction SilentlyContinue)) { return $null }
        $n = @(Get-OrbitAvOtherProducts | Where-Object { $_.enabled } | ForEach-Object { [string]$_.name } | Where-Object { $_ })
        if ($n.Count) { return ($n -join ', ') }
    } catch { }
    return $null
}

function Switch-OrbitFolders {
    # <name> -> <name>.old, <name>.new -> <name> for every -Names. Returns the names swapped (they have a .old to put back)
    # and the ones updated in place. A failure puts back what was swapped and throws.
    param([string[]]$Names)
    $done = New-Object System.Collections.Generic.List[string]
    try {
        foreach ($n in $Names) {
            $cur = Join-Path $ProgramDir $n; $new = "$cur.new"; $old = "$cur.old"
            if (Test-Path -LiteralPath $old) { Remove-OrbitItemNoFollow (Get-Item -LiteralPath $old -Force) }
            $moved = $false
            if (Test-Path -LiteralPath $cur) {
                try { [IO.Directory]::Move($cur, $old); $moved = $true }
                catch {
                    # Windows won't rename a folder a program has open: update it in place from the checked copy.
                    Write-Log "Program folder $n is in use ($($_.Exception.Message)); its files are replaced in place" 'WARN'
                    Update-OrbitFolderInPlace -Source $new -Target $cur
                    Remove-OrbitItemNoFollow (Get-Item -LiteralPath $new -Force)
                    continue
                }
            }
            try { Move-OrbitDirRetry -From $new -To $cur }
            catch { if ($moved -and -not (Test-Path -LiteralPath $cur)) { [IO.Directory]::Move($old, $cur) }; throw }
            if ($moved) { $done.Add($n) }
        }
    } catch {
        $msg = $_.Exception.Message
        Undo-OrbitFolderSwap -Names $done.ToArray()
        $av = Get-OrbitSwapAvName
        if ($av -and $msg -match '(?i)denied|in use|another process') {
            throw "Orbit files could not be swapped in ($msg); $av blocked Orbit's files: add Orbit to its trusted list (C:\Program Files\Orbit, C:\ProgramData\Orbit, C:\Program Files\Zabbix Agent 2, C:\Program Files\Mesh Agent), then try again; the installed files are back as they were"
        }
        throw "Orbit files could not be swapped in ($msg); the installed files are back as they were"
    }
    return $done.ToArray()
}

function Update-OrbitFolderInPlace {
    # The old way, for a folder that can't be renamed: files no longer in -Source go, the checked copy's files are copied
    # over, then checked again.
    param([Parameter(Mandatory = $true)][string]$Source, [Parameter(Mandatory = $true)][string]$Target)
    $want = @(Get-ChildItem -LiteralPath $Source -File | ForEach-Object { $_.Name })
    Get-ChildItem -LiteralPath $Target -File | Where-Object { $want -notcontains $_.Name } | Remove-Item -Force
    Copy-Item -Path (Join-Path $Source '*') -Destination $Target -Recurse -Force
    $a = Get-OrbitTreeHashes -Path $Source; $b = Get-OrbitTreeHashes -Path $Target
    foreach ($k in $a.Keys) { if (-not $b.ContainsKey($k) -or $b[$k] -ne $a[$k]) { throw "$Target\$k could not be replaced (an antivirus may have blocked it)" } }
}

function Undo-OrbitFolderSwap {
    # Puts the <name>.old folders back (a failed install). A folder that is new in this version (no .old) stays.
    param([string[]]$Names = $script:SwappedDirs)
    foreach ($n in @($Names | Select-Object -Last 100)) {
        $cur = Join-Path $ProgramDir $n; $old = "$cur.old"
        if (-not (Test-Path -LiteralPath $old)) { continue }
        try {
            if (Test-Path -LiteralPath $cur) { Remove-OrbitItemNoFollow (Get-Item -LiteralPath $cur -Force) }
            [IO.Directory]::Move($old, $cur)
            Write-Log "Program folder ${n}: the files of the version before are back"
        } catch { Write-Log "Program folder $n could not be put back ($($_.Exception.Message)); Orbit Doctor restores it from the local copy" 'ERROR' }
    }
    $script:SwappedDirs = @()
}

function Complete-OrbitFolderSwap {
    # The install finished: the .old folders go.
    foreach ($n in $ProgramSubdirs) {
        $old = Join-Path $ProgramDir "$n.old"
        if (Test-Path -LiteralPath $old) { try { Remove-OrbitItemNoFollow (Get-Item -LiteralPath $old -Force) } catch { Write-Log "Could not remove $old ($($_.Exception.Message)); the next install does" 'WARN' } }
    }
    $script:SwappedDirs = @()
}

function Repair-OrbitFolderSwapLeftovers {
    # An install cut off in the middle of the swap: a folder that is gone gets its .old back; .new copies are dropped.
    foreach ($n in $ProgramSubdirs) {
        $cur = Join-Path $ProgramDir $n
        $old = "$cur.old"; $new = "$cur.new"
        if (-not (Test-Path -LiteralPath $cur) -and (Test-Path -LiteralPath $old)) {
            try { [IO.Directory]::Move($old, $cur); Write-Log "Program folder $n was missing after a cut-off install; the copy before it is back" 'WARN' } catch { }
        }
        if (Test-Path -LiteralPath $new) { try { Remove-OrbitItemNoFollow (Get-Item -LiteralPath $new -Force) } catch { } }
    }
}

# ---------------------------------------------------------------- auto-update trust
function New-UpdateIdentity {
    $b = New-Object byte[] 32
    $rng = New-Object Security.Cryptography.RNGCryptoServiceProvider
    try { $rng.GetBytes($b) } finally { $rng.Dispose() }
    return (-join ($b | ForEach-Object { $_.ToString('x2') }))
}

function Set-UpdateTrust {
    # What the updater trusts, all in admin-only folders:
    #   C:\Program Files\Orbit\update-pubkey.txt   public key that must sign every update (from the package)
    #   C:\Program Files\Orbit\orbit-root-ca.crt   the ONLY CA accepted for the update HTTPS connection
    #   C:\ProgramData\Orbit\update-id.txt         this PC's random update identity (kept across upgrades)
    # A package without one of the files keeps the installed copy. Returns the pinned CA thumbprint or $null.
    $pub = Join-Path $SourceDir 'installer\update-pubkey.txt'
    $pubDst = Join-Path $ProgramDir 'update-pubkey.txt'
    if (Test-Path -LiteralPath $pub) {
        $k = [IO.File]::ReadAllText($pub) | ConvertFrom-Json
        if ($k.alg -ne 'RSA-PKCS1-SHA256' -or -not $k.n) { throw "installer\update-pubkey.txt is not an Orbit update key" }
        Copy-Item -LiteralPath $pub -Destination $pubDst -Force
        Write-Log "Update public key installed (key id $($k.key_id))"
    } elseif (Test-Path -LiteralPath $pubDst) {
        Write-Log 'Package has no update public key; keeping the installed one'
    } else {
        Write-Log 'No installer\update-pubkey.txt: automatic updates stay off until a package with the key is installed' 'WARN'
    }

    $caSrc = Resolve-PackagePath $(if ($RootCaPath) { $RootCaPath } else { 'bin\orbit-root-ca.crt' })
    $caDst = Join-Path $ProgramDir 'orbit-root-ca.crt'
    if ($caSrc -and (Test-Path -LiteralPath $caSrc)) {
        $c = New-Object Security.Cryptography.X509Certificates.X509Certificate2($caSrc)
        if ($c.Subject -eq $c.Issuer) { Copy-Item -LiteralPath $caSrc -Destination $caDst -Force }
    }
    $thumb = $null
    if (Test-Path -LiteralPath $caDst) {
        $thumb = (New-Object Security.Cryptography.X509Certificates.X509Certificate2($caDst)).Thumbprint
        Write-Log "Update channel pinned to root CA $thumb"
    } else { Write-Log 'No root CA to pin: automatic updates stay off' 'WARN' }

    if (-not (Test-Path -LiteralPath $UpdateIdFile)) {
        [IO.File]::WriteAllText($UpdateIdFile, (New-UpdateIdentity), [Text.Encoding]::ASCII)
        Write-Log 'Update identity created'
    }
    return $thumb
}

function Test-PolicyKeyText {
    # policy-pubkey.txt: {"alg":"RSA-PKCS1-SHA256","key_id":"..","n":"<base64>","e":"<base64>"}, 3072 bits or more.
    param([string]$Text)
    try {
        $k = $Text.TrimStart([char]0xFEFF) | ConvertFrom-Json
        if ($k.alg -ne 'RSA-PKCS1-SHA256' -or -not $k.n -or -not $k.e) { return $false }
        $n = [Convert]::FromBase64String([string]$k.n); [void][Convert]::FromBase64String([string]$k.e)
        $i = 0; while ($i -lt $n.Length - 1 -and $n[$i] -eq 0) { $i++ }
        return (($n.Length - $i) * 8 -ge 3072)
    } catch { return $false }
}

function Get-PolicyKeyFromServer {
    # GET https://orbit:<port>/api/agent/policy-key?format=json over the pinned Orbit root CA (the updater's own HTTPS
    # client, read from updater\updater.ps1 with the parser; nothing in that file runs). Returns the key text or $null.
    param([int]$HttpsPort)
    $caPath = Join-Path $ProgramDir 'orbit-root-ca.crt'
    $upd = Join-Path $SourceDir 'updater\updater.ps1'
    if (-not (Test-Path -LiteralPath $caPath) -or -not (Test-Path -LiteralPath $upd)) { return $null }
    if (-not ('OrbitAgent.UpdateHttp' -as [type])) {
        $tokens = $null; $errs = $null
        $ast = [Management.Automation.Language.Parser]::ParseFile($upd, [ref]$tokens, [ref]$errs)
        $a = $ast.Find({ param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -ieq '$script:HelperSource' }, $true)
        $v = if ($a) { $a.Right.Find({ param($n) $n -is [Management.Automation.Language.StringConstantExpressionAst] }, $true) }
        if (-not $v -or $v.Value -notmatch 'class UpdateHttp') { return $null }
        Add-Type -TypeDefinition $v.Value -Language CSharp
    }
    [OrbitAgent.UpdateHttp]::PinnedCa = (New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $caPath)
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $r = [OrbitAgent.UpdateHttp]::Send('GET', ('https://orbit:{0}/api/agent/policy-key?format=json' -f $HttpsPort), $null, $null, 16384, 20000)
    if ($r.Error -or $r.Status -ne 200 -or -not $r.Body) { Write-Log ("Policy key fetch: " + $(if ($r.Error) { $r.Error } else { "HTTP $($r.Status)" })) 'WARN'; return $null }
    return (New-Object Text.UTF8Encoding($false)).GetString($r.Body)
}

function Set-PolicyKey {
    # The public key that verifies the signature of every restriction policy (agent 0.3.1+): the engine applies only a
    # policy the Orbit server signed. C:\ProgramData\Orbit\policy-pubkey.txt (SYSTEM + Administrators, like update-id.txt).
    # Source, first match: installer\policy-pubkey.txt in the package (offline installs, or a key pinned by the operator),
    # else the server (GET /api/agent/policy-key over the connection pinned to the Orbit root CA, so nothing on the LAN can
    # hand out another key). When neither works an installed key is kept; with none, no policy is applied (it says so
    # in the policy state) until the next install or upgrade has the key. Key change: the new key replaces the old one.
    param([int]$HttpsPort)
    $dst = Join-Path $DataDir 'policy-pubkey.txt'
    $pkg = Join-Path $SourceDir 'installer\policy-pubkey.txt'
    $text = $null; $from = $null
    if (Test-Path -LiteralPath $pkg) { $text = [IO.File]::ReadAllText($pkg); $from = 'the package' }
    else { $text = Get-PolicyKeyFromServer -HttpsPort $HttpsPort; $from = 'the Orbit server' }
    if ($text -and (Test-PolicyKeyText $text)) {
        $old = if (Test-Path -LiteralPath $dst) { [IO.File]::ReadAllText($dst) } else { '' }
        if ($old.Trim() -ne $text.Trim()) { Write-TextNoBom -Path $dst -Text $text.Trim(); Write-Log "Policy public key installed from $from" }
        else { Write-Log 'Policy public key unchanged' }
    } elseif ($text) {
        Write-Log "The policy public key from $from is not valid; restrictions use the installed key (if any)" 'WARN'
    } elseif (Test-Path -LiteralPath $dst) {
        Write-Log 'Policy public key not available now; keeping the installed one'
    } else {
        Write-Log 'No policy public key (not in the package, server not reached): restrictions are not applied until an install or upgrade gets it' 'WARN'
    }
}

# ---------------------------------------------------------------- Zabbix PSK
function Test-ZabbixPskText { param([string]$Text) return ($Text -cmatch '^[0-9a-fA-F]{32,512}$' -and ($Text.Length % 2) -eq 0) }
function Test-ZabbixPskIdentity { param([string]$Text) return ($Text -cmatch '^[A-Za-z0-9._-]{1,64}$') }

function Get-ZabbixTlsSettings {
    # The TLS lines for zabbix_agent2.conf. With a pre-shared key the agent's traffic to Zabbix is encrypted and
    # authenticated, so another device on the LAN can't send data in this PC's name or read what it reports.
    # Source: -ZabbixPskPath / settings, else bin\orbit-zabbix.psk. Without one, an installed key is kept
    # (upgrades: update packages never carry the key). No key at all = the comment line (unencrypted).
    # The key file lives in C:\ProgramData\Orbit (SYSTEM + Administrators only; normal users can't read it).
    param([string]$PreviousIdentity)
    $identity = if ($ZabbixPskIdentity) { $ZabbixPskIdentity } elseif ($PreviousIdentity) { $PreviousIdentity } else { $DefaultPskIdentity }
    if (-not (Test-ZabbixPskIdentity $identity)) { throw "ZabbixPskIdentity '$identity' is not valid (1-64 characters: letters, digits, . _ -)" }
    $src = Resolve-PackagePath $(if ($ZabbixPskPath) { $ZabbixPskPath } else { $DefaultPskSource })
    if ($src -and (Test-Path -LiteralPath $src)) {
        $psk = ([IO.File]::ReadAllText($src)).Trim()
        if (-not (Test-ZabbixPskText $psk)) { throw "$src is not a Zabbix PSK (an even number of 32-512 hex digits, e.g. from 'openssl rand -hex 32')" }
        $old = if (Test-Path -LiteralPath $PskFile) { ([IO.File]::ReadAllText($PskFile)).Trim() } else { '' }
        if ($old -ne $psk) { Write-TextNoBom -Path $PskFile -Text $psk; Write-Log "Zabbix PSK installed (identity $identity)" }
        else { Write-Log "Zabbix PSK unchanged (identity $identity)" }
    } elseif ($ZabbixPskPath) {
        throw "ZabbixPskPath not found: $src"
    } elseif (Test-Path -LiteralPath $PskFile) {
        if (-not (Test-ZabbixPskText ([IO.File]::ReadAllText($PskFile)).Trim())) { throw "$PskFile is damaged (not a hex PSK)" }
        Write-Log "Zabbix PSK kept (identity $identity)"
    } else {
        Write-Log 'No Zabbix PSK (bin\orbit-zabbix.psk): the agent talks to Zabbix unencrypted' 'WARN'
        return [pscustomobject]@{ Identity = $null; Text = '# TLS: off. No Zabbix PSK in the installer package (bin\orbit-zabbix.psk); see docs\security-review.md.' }
    }
    $lines = @('### Encryption: pre-shared key (the key file is readable by SYSTEM and Administrators only)',
               'TLSConnect=psk', 'TLSAccept=psk', "TLSPSKIdentity=$identity", "TLSPSKFile=$PskFile")
    return [pscustomobject]@{ Identity = $identity; Text = ($lines -join "`r`n") }
}

function Set-OrbitConfPowerShellPath {
    # orbit.conf calls C:\Windows\System32\...\powershell.exe by its full path; follow %SystemRoot% when Windows
    # lives elsewhere (a path with spaces would need quotes, which the agent's cmd /C may strip: keep the default).
    param([string]$Text, [string]$PowerShellPath)
    $default = 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
    if ($PowerShellPath -and $PowerShellPath -ne $default -and $PowerShellPath -notmatch '\s') { return $Text.Replace($default, $PowerShellPath) }
    return $Text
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
    # T12: the service is OrbitMonitor (OrbitMonitor.exe, a copy of zabbix_agent2.exe) after the rename, else the MSI's own.
    foreach ($n in @('OrbitMonitor', $ZabbixService)) {
        $svc = Get-CimInstance -ClassName Win32_Service -Filter "Name='$n'" -OperationTimeoutSec 15 -ErrorAction SilentlyContinue
        if ($svc -and $svc.PathName -match '^"?([^"]+\\)(zabbix_agent2|OrbitMonitor)\.exe') { return $Matches[1].TrimEnd('\') }
    }
    return (Join-Path $env:ProgramFiles 'Zabbix Agent 2')
}

function Resolve-ZabbixMsi {
    # -ZabbixMsiPath / settings, else the newest bin\zabbix_agent2-<version>-windows-amd64-openssl.msi.
    if ($ZabbixMsiPath) { return (Resolve-PackagePath $ZabbixMsiPath) }
    $bin = Join-Path $PSScriptRoot 'bin'
    if (-not (Test-Path -LiteralPath $bin)) { return $null }
    $best = $null; $bestV = $null
    foreach ($f in Get-ChildItem -LiteralPath $bin -Filter 'zabbix_agent2-*-windows-amd64-openssl.msi' -File) {
        $m = [regex]::Match($f.Name, '^zabbix_agent2-(\d+(\.\d+){1,3})-windows-amd64-openssl\.msi$')
        if (-not $m.Success) { continue }
        $v = [version]$m.Groups[1].Value
        if (-not $bestV -or $v -gt $bestV) { $best = $f.FullName; $bestV = $v }
    }
    return $best
}

function Assert-ZabbixMsiSignature {
    # The MSI must carry a valid Authenticode signature from Zabbix SIA. If Windows cannot verify the chain
    # (offline PC), the signer name must still be Zabbix SIA AND the file hash must be one we know.
    param([string]$Path)
    $sig = Get-AuthenticodeSignature -LiteralPath $Path
    $subject = if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { '' }
    $isZabbix = $subject -match '(^|,\s*)CN=Zabbix SIA(,|$)' -and $subject -match '(^|,\s*)O=Zabbix SIA(,|$)'
    if (-not $isZabbix) { throw "Zabbix MSI signer is not Zabbix SIA (status $($sig.Status), signer '$subject'): $Path" }
    if ($sig.Status -eq 'Valid') { Write-Log "Zabbix MSI signature OK: $subject"; return }
    $hash = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    if ($KnownZabbixMsi.ContainsKey($hash)) {
        Write-Log "Zabbix MSI signature status is $($sig.Status) (chain not verifiable here), but signer is Zabbix SIA and SHA256 matches $($KnownZabbixMsi[$hash])" 'WARN'
        return
    }
    throw "Zabbix MSI signature status is $($sig.Status) and its SHA256 $hash is not a known release: $Path"
}

function Get-DeviceKey {
    # Same identity the backend uses: orbit.inventory.device_key (BIOS serial > SMBIOS UUID > baseboard serial > MAC).
    $inv = Join-Path $ProgramDir 'collectors\inventory.ps1'
    try {
        # PS 5.1 turns native stderr into error records; with 'Stop' that would abort, so relax it here.
        $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        $env:ORBIT_NO_HEARTBEAT = '1'   # 0.7.9: the installer's own run is not the monitor's heartbeat
        try { $out = @(& $PowerShellExe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $inv 2>$null) } finally { $ErrorActionPreference = $old; Remove-Item Env:\ORBIT_NO_HEARTBEAT -ErrorAction SilentlyContinue }
        $j = (@($out | Where-Object { $_ -is [string] }) -join "`n") | ConvertFrom-Json
        $k = [string]$j.device_key
        if ($k) { $script:RawDeviceKey = $k.Trim() }   # exact identity for the update check (installed.json)
        # L10: installed.json still has another PC's key, none of this PC's own values: a copy of that PC's disk image.
        if ($k -and $j.PSObject.Properties['copied_from'] -and [string]$j.copied_from -and -not $j.identity_renewed) {
            $script:CopiedFrom = ([string]$j.copied_from).Trim()
        }
        # Only characters that are safe inside HostMetadata (';' separates fields).
        $k = ($k -replace '[^A-Za-z0-9._:-]', '')
        if ($k) { return $k }
    } catch { Write-Log "device_key: inventory.ps1 failed ($($_.Exception.Message))" 'WARN' }
    return $null
}

function ConvertTo-ZabbixAgentConf {
    # zabbix_agent2.conf.template with its placeholders filled in.
    param([string]$Template, [string]$ServerActive, [string]$HostMetadata, [string]$HostInterface, [string]$InstallDir, [string]$TlsSettings, [string]$HostName)
    $tpl = $Template
    if (-not $HostName) {
        # Request 122: no device key, so no unique name: the computer name, as before.
        $tpl = [regex]::Replace($tpl, '(?m)^Hostname=\{\{HOSTNAME\}\}', 'HostnameItem=system.hostname')
    }
    if (-not $HostInterface) {
        # Without it Zabbix would register the NAT gateway address; comment the line out rather than leave it empty.
        $tpl = [regex]::Replace($tpl, '(?m)^HostInterface=\{\{HOST_INTERFACE\}\}', '# HostInterface= (not detected by the installer)')
    }
    if (-not $TlsSettings) { $TlsSettings = '# TLS: off' }
    $conf = $tpl.Replace('{{SERVER_ACTIVE}}', $ServerActive).Replace('{{HOST_METADATA}}', $HostMetadata).Replace('{{HOST_INTERFACE}}', $HostInterface).Replace('{{INSTALL_DIR}}', $InstallDir).Replace('{{DATA_DIR}}', $DataDir).Replace('{{TLS_SETTINGS}}', $TlsSettings).Replace('{{HOSTNAME}}', $HostName)
    if ($conf -match '\{\{[A-Z_]+\}\}') { throw "zabbix_agent2.conf.template has an unknown placeholder: $($Matches[0])" }
    return $conf
}

function Install-ZabbixAgent {
    param([string]$ServerActive, [string]$HostMetadata, [string]$HostInterface, [string]$TlsSettings, [string]$HostName)
    $installed = Get-InstalledProduct 'Zabbix Agent 2*'
    $msi = Resolve-ZabbixMsi
    $needMsi = $false
    $msiRepair = $false
    if (-not $installed) {
        if (-not $msi -or -not (Test-Path -LiteralPath $msi)) { throw "Zabbix Agent 2 is not installed and no MSI was found (bin\zabbix_agent2-*-windows-amd64-openssl.msi or -ZabbixMsiPath): $msi" }
        $needMsi = $true
    } elseif ($msi -and (Test-Path -LiteralPath $msi)) {
        $newV = Get-MsiVersion $msi
        if ($newV -and $installed.Version -and ([version]$newV -gt [version]$installed.Version)) { $needMsi = $true; Write-Log "Upgrading Zabbix Agent 2 $($installed.Version) -> $newV" }
        elseif (Test-ZabbixAgentGone) {
            # Agent 0.7.3: Windows still lists the MSI, but its program and both services are gone (Orbit Doctor's
            # reinstall from the local MSI): the MSI repairs itself.
            $needMsi = $true; $msiRepair = $true
            Write-Log "Zabbix Agent 2 $($installed.Version) is registered, but its program and service are gone: repairing it from the MSI" 'WARN'
        }
    }

    if ($needMsi) {
        Assert-ZabbixMsiSignature -Path $msi
        Remove-ZabbixEventLogLeftover
        # T12: an MSI upgrade puts its own "Zabbix Agent 2" service back; stop OrbitMonitor first so the two never send
        # at the same time (the rename below switches over again).
        if (Get-Command Stop-OrbitService -ErrorAction SilentlyContinue) { [void](Stop-OrbitService -Name 'OrbitMonitor') }
        $msiLog = Join-Path $DataDir 'zabbix_msi.log'
        # SKIP=fw: do not open an inbound firewall rule (active checks only). Our config replaces the MSI one.
        $msiArgs = @('/i', "`"$msi`"", '/qn', '/norestart', "/l*v `"$msiLog`"",
                     'SERVER=127.0.0.1', "SERVERACTIVE=`"$ServerActive`"", 'SKIP=fw', 'ENABLEPATH=0')
        if ($msiRepair) { $msiArgs += @('REINSTALL=ALL', 'REINSTALLMODE=amus') }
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
    $conf = ConvertTo-ZabbixAgentConf -Template $tpl -ServerActive $ServerActive -HostMetadata $HostMetadata `
        -HostInterface $HostInterface -InstallDir $zdir -TlsSettings $TlsSettings -HostName $HostName
    $confPath = Join-Path $zdir 'zabbix_agent2.conf'
    $orbitConfSrc = Join-Path $SourceDir 'zabbix\zabbix_agent2.d\orbit.conf'
    $orbitConfDst = Join-Path $confDir 'orbit.conf'

    $changed = $needMsi
    # 23 Oct 2026: a side-step is on (the old monitor process was stuck): after a restart of Windows the normal setup
    # comes back here; before that, the config keeps the side-step's own buffer file, control socket and log file.
    $sidestepOn = $false
    # Agent 0.7.8 (O126, WIN-LPVG9A2P1IB 24 Oct): a side-step made by hand or by the server's "Restart Orbit services"
    # has no marker. Adopted first (ServiceGuard Register-OrbitHandSidestep, logged), so the rules below keep it running
    # (or take it back to OrbitMonitor when the stuck process is gone) instead of stopping the working monitor and
    # retrying the stuck one until the update fails.
    if (Get-Command Register-OrbitHandSidestep -ErrorAction SilentlyContinue) {
        $hand = Register-OrbitHandSidestep -ZabbixDir $zdir -ConfPath $confPath -DataDir $DataDir -Log { param($m, $l) Write-Log $m $(if ($l) { $l } else { 'INFO' }) }
        if ($hand -eq 'adopted') { $changed = $true }
    }
    if ((Get-Command Read-OrbitSidestep -ErrorAction SilentlyContinue) -and (Read-OrbitSidestep -DataDir $DataDir)) {
        if (Test-OrbitSidestepOver -DataDir $DataDir) {
            if ((Restore-OrbitMonitorSidestep -DataDir $DataDir -Log { param($m, $l) Write-Log $m $(if ($l) { $l } else { 'INFO' }) }) -eq 'restored') { $changed = $true }
        }
        $sidestepOn = [bool](Read-OrbitSidestep -DataDir $DataDir)
    }
    if ($sidestepOn) { $conf = Set-OrbitConfKeys -Text $conf -Values (Get-OrbitSidestepValues -Dir $zdir -DataDir $DataDir) }
    $oldConf = if (Test-Path -LiteralPath $confPath) { [IO.File]::ReadAllText($confPath) } else { '' }
    if ($oldConf -ne $conf) {
        if ($oldConf -and -not (Test-Path -LiteralPath "$confPath.orig")) { Copy-Item -LiteralPath $confPath -Destination "$confPath.orig" }
        Write-TextNoBom -Path $confPath -Text $conf; $changed = $true
    }
    $newOrbit = Set-OrbitConfPowerShellPath -Text ([IO.File]::ReadAllText($orbitConfSrc)) -PowerShellPath $PowerShellExe
    $oldOrbit = if (Test-Path -LiteralPath $orbitConfDst) { [IO.File]::ReadAllText($orbitConfDst) } else { '' }
    if ($oldOrbit -ne $newOrbit) { Write-TextNoBom -Path $orbitConfDst -Text $newOrbit; $changed = $true }

    # A normal (non -Upgrade) install always restarts it: after a failed first run the config file is already ours
    # but the running agent may still use the MSI's defaults (no PSK, no metadata), and nobody would notice.
    $restart = [bool]($changed -or -not $Upgrade)
    if ((Get-Command Install-OrbitMonitorService -ErrorAction SilentlyContinue) -and -not $sidestepOn) {
        # ---- T12: the service "OrbitMonitor" ("Orbit Monitor"), from the old "Zabbix Agent 2" with the way back ----
        $how = $null
        try {
            # The caller holds the watchdog's lock for the whole Zabbix step (the MSI too: audit F6).
            $how = Install-OrbitMonitorService -ZabbixDir $zdir -ConfPath $confPath -Restart:$restart -DataDir $DataDir -Log { param($m, $l) Write-Log $m $(if ($l) { $l } else { 'INFO' }) }
        } catch {
            Write-Log "Orbit Monitor: $($_.Exception.Message)" 'WARN'
            $how = 'failed'
        }
        if ($how -in @('renamed', 'updated', 'started')) {
            if ($restart -or $how -ne 'updated') { Write-Log "Zabbix Agent 2 restarted with new config (ServerActive=$ServerActive, HostMetadata=$HostMetadata, HostInterface=$HostInterface; service OrbitMonitor)" }
            return
        }
        # rolled_back / kept_old (the old service would not stop) / failed: the MSI's own service runs it, as before.
    }
    $svc = Get-Service -Name $ZabbixService -ErrorAction SilentlyContinue
    if (-not $svc) {
        # 22 Oct 2026 (WIN-LPVG9A2P1IB): the old service is already gone because an earlier install renamed it, and this
        # run's switch-over failed (e.g. the running OrbitMonitor would not stop). OrbitMonitor still runs the agent: keep
        # it running instead of failing the whole update; the next install tries the switch-over again.
        $om = Get-Service -Name 'OrbitMonitor' -ErrorAction SilentlyContinue
        if (-not $om) { throw "Service '$ZabbixService' not found after install" }
        Write-Log "Orbit Monitor: '$ZabbixService' is gone (renamed earlier) and the switch-over did not finish; OrbitMonitor keeps running the agent" 'WARN'
        Set-Service -Name 'OrbitMonitor' -StartupType Automatic
        if ($om.Status -ne 'Running') {
            $startError = $null
            try {
                # STOP_PENDING: end the stuck process first (only the Zabbix agent's own, as ServiceGuard does).
                if ([string]$om.Status -eq 'StopPending') { [void](Stop-OrbitService -Name 'OrbitMonitor' -Seconds 20) }
                Start-Service -Name 'OrbitMonitor' -ErrorAction Stop
            } catch { $startError = $_.Exception.Message }
            if ($startError) {
                Invoke-OrbitMonitorSidestepStep -Why $startError -ConfPath $confPath -ZabbixDir $zdir
            }
        }
        return
    }
    Set-Service -Name $ZabbixService -StartupType Automatic
    if ($restart -or $svc.Status -ne 'Running') {
        Restart-ZabbixService
        Write-Log "Zabbix Agent 2 restarted with new config (ServerActive=$ServerActive, HostMetadata=$HostMetadata, HostInterface=$HostInterface)"
    }
}

function Invoke-OrbitMonitorSidestepStep {
    # 23 Oct 2026 (WIN-LPVG9A2P1IB): OrbitMonitor's old process is stuck (it can't be ended and keeps the buffer file
    # open), so it can't start. Side-step (ServiceGuard.ps1): a fresh agent as "Zabbix Agent 2" with its own buffer file,
    # logged, a watchdog event for Orbit, and the update goes on instead of failing. Throws only when that did not work.
    param([string]$Why, [string]$ConfPath, [string]$ZabbixDir)
    $stuck = (Test-OrbitMonitorStuck -State (Get-OrbitServiceState -Name 'OrbitMonitor') -StartError $Why)
    $r = 'failed'
    if ($stuck -and (Get-Command Invoke-OrbitMonitorSidestep -ErrorAction SilentlyContinue)) {
        $r = Invoke-OrbitMonitorSidestep -ZabbixDir $ZabbixDir -ConfPath $ConfPath -DataDir $DataDir -Reason $Why -Log { param($m, $l) Write-Log $m $(if ($l) { $l } else { 'INFO' }) }
    }
    if ($r -in @('done', 'already')) {
        if ($r -eq 'done' -and (Get-Command Add-OrbitWatchdogEvents -ErrorAction SilentlyContinue)) {
            try { Add-OrbitWatchdogEvents -DataDir $DataDir -Events @(New-OrbitWatchdogEvent -Kind 'service_restarted' -What 'monitor' -AtUtc ([datetime]::UtcNow) -Detail 'Orbit install: the monitor was stuck; a fresh one runs beside it (side-step, no restart needed)') } catch { }
        }
        return
    }
    throw "Failed to start service OrbitMonitor: $Why"
}

function Test-ZabbixAgentGone {
    # Neither monitoring service (OrbitMonitor, "Zabbix Agent 2") exists and the Zabbix program is gone too.
    foreach ($n in @('OrbitMonitor', $ZabbixService)) {
        if (Test-Path -LiteralPath "HKLM:\SYSTEM\CurrentControlSet\Services\$n") { return $false }
    }
    return -not (Test-Path -LiteralPath (Join-Path (Get-ZabbixDir) 'zabbix_agent2.exe'))
}

function Save-OrbitMonitorMsiCache {
    # Agent 0.7.3: the signed Zabbix MSI of this install stays in C:\ProgramData\Orbit\cache\monitor (SYSTEM and
    # Administrators only) for Orbit Doctor, which reinstalls the monitoring part from it when both monitoring services
    # are gone (this installer checks its signature again then). Only the newest one is kept. Never fails the install.
    param([string]$Msi)
    try {
        if (-not $Msi -or -not (Test-Path -LiteralPath $Msi -PathType Leaf)) { return }
        $dst = Join-Path $MonitorCacheDir (Split-Path -Leaf $Msi)
        if ((Test-Path -LiteralPath $dst) -and (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $Msi -Algorithm SHA256).Hash) { return }
        Assert-ZabbixMsiSignature -Path $Msi
        if (-not (Test-Path -LiteralPath $MonitorCacheDir)) { New-Item -ItemType Directory -Path $MonitorCacheDir -Force | Out-Null }
        Copy-Item -LiteralPath $Msi -Destination "$dst.new" -Force
        Move-Item -LiteralPath "$dst.new" -Destination $dst -Force
        Get-ChildItem -LiteralPath $MonitorCacheDir -Filter '*.msi' -File | Where-Object { $_.FullName -ne $dst } | ForEach-Object { try { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction Stop } catch { } }
        Write-Log "Zabbix MSI kept for Orbit Doctor: $dst"
    } catch { Write-Log "Zabbix MSI not kept for Orbit Doctor: $($_.Exception.Message)" 'WARN' }
}

function Invoke-OrbitWatchdogPaused {
    # T12: runs -Script while holding the watchdog's lock (C:\ProgramData\Orbit\watchdog.lock), so Orbit Live's watchdog
    # never starts a service this install has just stopped on purpose. Waits up to 60 s for the lock, then goes on.
    param([scriptblock]$Script)
    $lock = $null
    for ($i = 0; $i -lt 60 -and -not $lock; $i++) {
        try { $lock = [IO.File]::Open((Join-Path $DataDir 'watchdog.lock'), 'OpenOrCreate', 'ReadWrite', 'None') } catch { Start-Sleep -Seconds 1 }
    }
    try { return (& $Script) } finally { if ($lock) { $lock.Dispose() } }
}

function Restart-ZabbixService {
    # On a fresh PC the MSI starts the service itself, and for a few seconds (Zabbix Agent 2 loading its plugins) it
    # is START_PENDING, when Windows refuses to stop it ("cannot be stopped": a half-installed agent with the MSI's
    # default config, found in the lab). Wait until it has settled, then restart; try again a few times.
    for ($try = 1; $try -le 4; $try++) {
        $svc = Get-Service -Name $ZabbixService
        $settled = @{ StartPending = 'Running'; ContinuePending = 'Running'; StopPending = 'Stopped'; PausePending = 'Paused' }
        if ($settled.ContainsKey([string]$svc.Status)) {
            try { $svc.WaitForStatus($settled[[string]$svc.Status], [TimeSpan]::FromSeconds(30)) } catch { }
        }
        try {
            Restart-Service -Name $ZabbixService -Force -ErrorAction Stop
            return
        } catch {
            if ($try -eq 4) { throw }
            Write-Log "Zabbix Agent 2 restart, try $try`: $($_.Exception.Message); trying again" 'WARN'
            Start-Sleep -Seconds (3 * $try)
        }
    }
}

# ---------------------------------------------------------------- scheduled tasks
function Get-OrbitHelperLaunch {
    # T11, no VBScript (Windows is removing it): how the logon task starts the session helper. "Orbit.exe /start-helper"
    # (setup\src\Tray\HelperLauncher.cs, no window) only when the installed Orbit.exe is this version or newer and really
    # starts ("/start-helper /probe" starts nothing; an antivirus may block the program); else the hidden PowerShell
    # launch, which may flash a window once at sign-in. -Initial (before the tray is installed): this package's tray
    # counts, no probe. -Probe { param($Exe) -> $true when it ran } is for the tests. Returns @{Execute; Argument; Via; Why}.
    param([string]$TrayExe = (Join-Path $TrayDir 'Orbit.exe'), [string]$Version = $OrbitVersion, [switch]$Initial, [scriptblock]$Probe)
    $ps1 = Join-Path $ProgramDir 'helper\OrbitSessionHelper.ps1'
    $ps = [ordered]@{ Execute = $PowerShellExe; Argument = ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $ps1); Via = 'powershell'; Why = $null }
    $tray = [ordered]@{ Execute = $TrayExe; Argument = '/start-helper'; Via = 'tray'; Why = $null }
    if ($Initial -and (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'bin\tray\Orbit.exe'))) { return $tray }
    if (-not (Test-Path -LiteralPath $TrayExe -PathType Leaf)) { $ps.Why = 'Orbit.exe is not installed'; return $ps }
    $current = $false
    try { $fv = (Get-Item -LiteralPath $TrayExe).VersionInfo; $current = (New-Object Version($fv.FileMajorPart, $fv.FileMinorPart, $fv.FileBuildPart)) -ge [version]$Version } catch { }
    if (-not $current) { $ps.Why = 'the installed Orbit.exe is older than this version'; return $ps }
    if ($Initial) { return $tray }
    if (-not $Probe) {
        $Probe = {
            param($Exe)
            $p = Start-Process -FilePath $Exe -ArgumentList @('/start-helper', '/probe') -PassThru -WindowStyle Hidden -ErrorAction Stop
            if (-not $p.WaitForExit(15000)) { try { $p.Kill() } catch { }; return $false }
            return ($p.ExitCode -eq 0)
        }
    }
    $ran = $false
    try { $ran = [bool](& $Probe $TrayExe) } catch { $ran = $false }
    if (-not $ran) { $ps.Why = 'Orbit.exe did not start (blocked by an antivirus?)'; return $ps }
    return $tray
}

function Update-OrbitHelperLauncher {
    # T11: after the tray is installed, point the helper's logon task at what really works now (Get-OrbitHelperLaunch):
    # a failed tray copy, an old Orbit.exe or one an antivirus blocks gets the hidden PowerShell launch. Never fails the run.
    try {
        $task = Get-ScheduledTask -TaskPath $TaskPath -TaskName $HelperTaskName -ErrorAction SilentlyContinue
        if (-not $task) { return }
        $want = Get-OrbitHelperLaunch
        $cur = @($task.Actions)[0]
        if ($cur -and $cur.Execute -eq $want.Execute -and [string]$cur.Arguments -eq $want.Argument) { return }
        Set-ScheduledTask -TaskPath $TaskPath -TaskName $HelperTaskName -Action (New-ScheduledTaskAction -Execute $want.Execute -Argument $want.Argument) | Out-Null
        if ($want.Via -eq 'tray') { Write-Log 'Session helper: started by Orbit.exe at sign-in (no window)' }
        else { Write-Log "Session helper: started by a hidden PowerShell at sign-in ($($want.Why))" 'WARN' }
    } catch { Write-Log "Session helper launcher: $($_.Exception.Message)" 'WARN' }
}

function Register-OrbitTasks {
    # The helper's launcher: this package's tray if it has one (Update-OrbitHelperLauncher checks it after the tray is
    # installed), else the installed one at this version, else the hidden PowerShell.
    $launch = Get-OrbitHelperLaunch -Initial
    $action = New-ScheduledTaskAction -Execute $launch.Execute -Argument $launch.Argument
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
    $wuAction = New-ScheduledTaskAction -Execute $PowerShellExe -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -WuScan' -f $sec)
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

    Register-OrbitPolicyTask
    Register-OrbitLiveTask
    Register-OrbitDoorTask
    Register-OrbitDoctorTaskStep

    # Signed auto-update as SYSTEM: every 15 min (the script adds a random 0-5 min wait) and 5 min after boot.
    $upd = Join-Path $ProgramDir 'updater\updater.ps1'
    if (-not (Test-Path -LiteralPath $upd)) { return }
    $existing = Get-ScheduledTask -TaskPath $TaskPath -TaskName $UpdateTaskName -ErrorAction SilentlyContinue
    if ($Upgrade -and $existing) {
        # -Upgrade runs inside this very task: re-registering it could stop the caller. The script file itself
        # was replaced above; the task definition only changes with a normal install.
        Write-Log "Scheduled task kept: $TaskPath$UpdateTaskName"
        Grant-OrbitUpdateTaskRun   # its rights do change (agent 0.3.1): setting them does not stop the caller
        return
    }
    $uAction = New-ScheduledTaskAction -Execute $PowerShellExe -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}"' -f $upd)
    $u1 = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes((Get-Random -Minimum 2 -Maximum 15))) -RepetitionInterval (New-TimeSpan -Minutes 15)
    $u2 = New-ScheduledTaskTrigger -AtStartup
    $u2.Delay = 'PT5M'
    $uSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskPath $TaskPath -TaskName $UpdateTaskName -Action $uAction -Trigger @($u1, $u2) `
        -Principal $wuPrincipal -Settings $uSettings -Description 'Orbit: installs signed agent updates rolled out on the dashboard.' -Force | Out-Null
    Write-Log "Scheduled task registered: $TaskPath$UpdateTaskName"
    Grant-OrbitUpdateTaskRun
}

function Add-OrbitTaskRunAce {
    # The task's SDDL plus one entry: BUILTIN\Users may read and run it (GRGX), nothing else (no write, no delete).
    # The entries already there (SYSTEM, Administrators full) stay. Unchanged when the entry is there (idempotent).
    param([string]$Sddl)
    $ace = '(A;;GRGX;;;BU)'
    if ($Sddl.Contains($ace)) { return $Sddl }
    $d = $Sddl.IndexOf('D:')
    if ($d -lt 0) { throw "the task's security descriptor has no DACL ($Sddl)" }
    $s = $Sddl.IndexOf('S:', $d)   # a SACL part, when there is one, comes after the DACL
    if ($s -ge 0) { return $Sddl.Insert($s, $ace) }
    return $Sddl + $ace
}

function Grant-OrbitUpdateTaskRun {
    # Agent 0.3.1: the session helper starts the SYSTEM task "Orbit Agent Update" with schtasks /run when Orbit offers
    # this PC another version (helper\OrbitSessionHelper.ps1). A standard user may run this one task: it runs only the
    # installed, signed updater with its fixed arguments, which verifies everything itself. Never fails the install.
    try {
        $svc = New-Object -ComObject 'Schedule.Service'
        $svc.Connect()
        $task = $svc.GetFolder($TaskPath.TrimEnd('\')).GetTask($UpdateTaskName)
        $sddl = [string]$task.GetSecurityDescriptor(7)   # owner, group, DACL
        $new = Add-OrbitTaskRunAce -Sddl $sddl
        if ($new -eq $sddl) { Write-Log "Users may already start $TaskPath$UpdateTaskName (read + run)"; return }
        $task.SetSecurityDescriptor($new, 0)
        Write-Log "Users may start $TaskPath$UpdateTaskName now (read + run; no change or delete)"
    } catch { Write-Log "Could not let users start $TaskPath${UpdateTaskName}: $($_.Exception.Message) (the task still runs every 15 minutes)" 'WARN' }
}

# ---------------------------------------------------------------- instant updates (Orbit Live, docs/live-updates.md)
function Register-OrbitLiveTask {
    # updater\OrbitLive.ps1 as SYSTEM: at start-up, and every 5 minutes it is started again when it is not running
    # (IgnoreNew; the script also keeps a lock file). It waits for USB, sign-in and idle changes and pushes them to the
    # dashboard at once. Below-normal priority, no time limit. Re-registered and restarted on -Upgrade too (this task is
    # never the caller), so the new files run at once. Never fails the install: without it the dashboard updates as before.
    $ps1 = Join-Path $ProgramDir 'updater\OrbitLive.ps1'
    if (-not (Test-Path -LiteralPath $ps1)) { return }
    Enable-OrbitLockAudit   # lock / unlock events for Orbit Live and orbit.logons
    try {
        $action = New-ScheduledTaskAction -Execute $PowerShellExe -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $ps1)
        $t1 = New-ScheduledTaskTrigger -Once -At ((Get-Date).Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
        $t2 = New-ScheduledTaskTrigger -AtStartup
        $t2.Delay = 'PT1M'
        $principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
        $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Hidden -Priority 7
        try { Stop-ScheduledTask -TaskPath $TaskPath -TaskName $LiveTaskName -ErrorAction Stop } catch { }
        Register-ScheduledTask -TaskPath $TaskPath -TaskName $LiveTaskName -Action $action -Trigger @($t1, $t2) `
            -Principal $principal -Settings $settings -Description 'Orbit: tells the Orbit dashboard at once when a USB device, a sign-in or the in-use state changes on this PC.' -Force | Out-Null
        Write-Log "Scheduled task registered: $TaskPath$LiveTaskName"
        try { Start-ScheduledTask -TaskPath $TaskPath -TaskName $LiveTaskName } catch { }
    } catch { Write-Log "Task $TaskPath$LiveTaskName not registered: $($_.Exception.Message) (the dashboard still updates through Zabbix)" 'WARN' }
}

# ---------------------------------------------------------------- lock / unlock events (docs/live-updates.md)
# Windows writes "workstation locked / unlocked" (Security 4800 / 4801) only with the audit subcategory "Other
# Logon/Logoff Events" on (off by default). Only that subcategory (by GUID: locale-safe) and only Success are touched (it
# also logs RDP reconnect / disconnect 4778 / 4779 and the screen saver 4802 / 4803: a few events a day per user).
# Who owns it is kept in C:\ProgramData\Orbit\lock-audit.json: when it was already on before Orbit, Orbit never touches it
# (not on updates, not on -Uninstall); when Orbit turned it on, updates turn it on again and -Uninstall turns it off.
# Never fails the install. Tests pass mocks: -Native { param($Exe, [string[]]$Arguments) <exit code> } and -Read { <value> }.
function Get-OrbitLockAuditFile { return (Join-Path $DataDir 'lock-audit.json') }

function Get-OrbitLockAuditValue {
    # The subcategory's setting now, from auditpol /backup ("Setting Value": 0 none, 1 success, 2 failure, 3 both; the
    # file's columns are the same in every language). $null when it can't be read.
    $tmp = Join-Path $env:TEMP ('orbit-audit-{0}.csv' -f [guid]::NewGuid().ToString('N'))
    try {
        $exe = Join-Path $env:SystemRoot 'System32\auditpol.exe'
        & $exe '/backup' "/file:$tmp" | Out-Null
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $tmp)) { return $null }
        foreach ($row in @(Import-Csv -LiteralPath $tmp)) {
            if ([string]$row.'Subcategory GUID' -eq '{0CCE921C-69AE-11D9-BED3-505054503030}') {
                $v = 0
                if ([int]::TryParse([string]$row.'Setting Value', [ref]$v)) { return $v }
                return $null
            }
        }
        return 0   # not listed: no auditing
    } catch { return $null } finally { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
}

function Read-OrbitLockAuditState {
    $f = Get-OrbitLockAuditFile
    try { if (Test-Path -LiteralPath $f) { return ([IO.File]::ReadAllText($f) | ConvertFrom-Json) } } catch { }
    return $null
}

function Enable-OrbitLockAudit {
    param([scriptblock]$Native = { param($Exe, [string[]]$Arguments) & $Exe @Arguments | Out-Null; $LASTEXITCODE },
        [scriptblock]$Read = { Get-OrbitLockAuditValue })
    try {
        $state = Read-OrbitLockAuditState
        if ($state -and $state.PSObject.Properties['owned'] -and -not [bool]$state.owned) {
            Write-Log 'Audit policy for lock / unlock: it was on before Orbit; Orbit leaves it as it is'
            return
        }
        $before = $null
        if ($state -and $state.PSObject.Properties['before']) { $before = $state.before }
        if (-not $state) {
            $before = & $Read
            if ($null -ne $before -and ([int]$before -band 1)) {
                $o = [ordered]@{ owned = $false; before = [int]$before; at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ') }
                Write-TextNoBom -Path (Get-OrbitLockAuditFile) -Text (ConvertTo-Json -InputObject $o -Compress)
                Write-Log 'Audit policy: "Other Logon/Logoff Events" (Success) was already on; Orbit leaves it to its owner'
                return
            }
        }
        $exe = Join-Path $env:SystemRoot 'System32\auditpol.exe'
        $code = & $Native $exe @('/set', '/subcategory:{0CCE921C-69AE-11D9-BED3-505054503030}', '/success:enable')
        if ($code -eq 0) {
            $o = [ordered]@{ owned = $true; before = $before; at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ') }
            Write-TextNoBom -Path (Get-OrbitLockAuditFile) -Text (ConvertTo-Json -InputObject $o -Compress)
            Write-Log 'Audit policy: "Other Logon/Logoff Events" (Success) on, for lock / unlock events (Orbit turns it off again on -Uninstall)'
        } else { Write-Log "Audit policy for lock / unlock not set (auditpol exit $code); lock / unlock then don't show" 'WARN' }
    } catch { Write-Log "Audit policy for lock / unlock not set: $($_.Exception.Message)" 'WARN' }
}

function Restore-OrbitLockAudit {
    # -Uninstall: turns Success of the subcategory off again, only when Orbit turned it on (lock-audit.json).
    param([scriptblock]$Native = { param($Exe, [string[]]$Arguments) & $Exe @Arguments | Out-Null; $LASTEXITCODE })
    $state = Read-OrbitLockAuditState
    if (-not $state -or -not $state.PSObject.Properties['owned'] -or -not [bool]$state.owned) { return }
    $exe = Join-Path $env:SystemRoot 'System32\auditpol.exe'
    $code = & $Native $exe @('/set', '/subcategory:{0CCE921C-69AE-11D9-BED3-505054503030}', '/success:disable')
    if ($code -eq 0) {
        Remove-Item -LiteralPath (Get-OrbitLockAuditFile) -Force -ErrorAction SilentlyContinue
        Write-Log 'Audit policy: "Other Logon/Logoff Events" (Success) off again (Orbit had turned it on)'
    } else { Write-Log "Audit policy for lock / unlock not turned off (auditpol exit $code)" 'WARN' }
}

# ---------------------------------------------------------------- the outside door (request 71, docs/setup/outside-door-safety.md)
function Register-OrbitDoorTask {
    # updater\OrbitDoor.ps1 as SYSTEM: at start-up, and every 5 minutes it is started again when it is not running
    # (IgnoreNew; the script also keeps a lock file). In the office it ends at once; outside it gets this PC's door
    # certificate and carries the Orbit programs' connections through the office's one forwarded port. Re-registered and
    # restarted on -Upgrade too (this task is never the caller). Never fails the install.
    $ps1 = Join-Path $ProgramDir 'updater\OrbitDoor.ps1'
    if (-not (Test-Path -LiteralPath $ps1)) { return }
    try {
        $action = New-ScheduledTaskAction -Execute $PowerShellExe -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $ps1)
        $t1 = New-ScheduledTaskTrigger -Once -At ((Get-Date).Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
        $t2 = New-ScheduledTaskTrigger -AtStartup
        $t2.Delay = 'PT1M'
        $principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
        $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Hidden -Priority 7
        try { Stop-ScheduledTask -TaskPath $TaskPath -TaskName $DoorTaskName -ErrorAction Stop } catch { }
        Register-ScheduledTask -TaskPath $TaskPath -TaskName $DoorTaskName -Action $action -Trigger @($t1, $t2) `
            -Principal $principal -Settings $settings -Description 'Orbit: outside the office, connects this PC to Orbit through the office''s outside door with its own certificate.' -Force | Out-Null
        Write-Log "Scheduled task registered: $TaskPath$DoorTaskName"
        try { Start-ScheduledTask -TaskPath $TaskPath -TaskName $DoorTaskName } catch { }
    } catch { Write-Log "Task $TaskPath$DoorTaskName not registered: $($_.Exception.Message) (only PCs outside the office need it)" 'WARN' }
}

function Register-OrbitDoctorTaskStep {
    # Orbit Doctor (agent 0.7.3, request 142) as SYSTEM: 3 minutes after start-up and every 5 minutes, 10 minutes at most,
    # registered through the Task Scheduler's COM object (updater\OrbitTasks.ps1: the ScheduledTasks cmdlets hang when
    # WMI hangs). Re-registered on -Upgrade too (it is never the caller). Never fails the install: the updater and Orbit
    # Live put the task back when it is missing.
    $ps1 = Join-Path $ProgramDir 'doctor\Orbit-Doctor.ps1'
    if (-not (Test-Path -LiteralPath $ps1) -or -not (Get-Command Register-OrbitDoctorTask -ErrorAction SilentlyContinue)) { return }
    try {
        Register-OrbitDoctorTask -ProgramDir $ProgramDir
        Write-Log "Scheduled task registered: $TaskPath$DoctorTaskName"
    } catch { Write-Log "Task $TaskPath$DoctorTaskName not registered: $($_.Exception.Message) (the updater tries again)" 'WARN' }
}

function Invoke-OrbitDoorUninstall {
    # Removes this PC's door certificates and their keys (OrbitDoor.ps1 -Uninstall) before the program folder goes.
    $ps1 = Join-Path $ProgramDir 'updater\OrbitDoor.ps1'
    if (-not (Test-Path -LiteralPath $ps1)) { return }
    try {
        & $PowerShellExe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $ps1 -Uninstall | Out-Null
        Write-Log 'Outside door: certificates and keys removed'
    } catch { Write-Log "Outside door clean-up: $($_.Exception.Message)" 'WARN' }
}

# ---------------------------------------------------------------- restrictions (agent 0.3.0)
function Register-OrbitPolicyTask {
    # policy\Orbit-Policy.ps1 as SYSTEM: at start-up (the cached policy is enforced even before the network is up), at
    # every user sign-in and every 15 minutes (a random start minute spreads the PCs). Parallel instances: "Apply now"
    # on the dashboard starts the task while the previous run's program guard still runs (the script's own lock files
    # keep one apply and one guard at a time). Re-registered on -Upgrade too: this task is never the caller.
    $ps1 = Join-Path $ProgramDir 'policy\Orbit-Policy.ps1'
    if (-not (Test-Path -LiteralPath $ps1)) { return }
    $action = New-ScheduledTaskAction -Execute $PowerShellExe -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $ps1)
    $start = (Get-Date).Date.AddMinutes((Get-Random -Minimum 0 -Maximum 15)).AddSeconds((Get-Random -Minimum 0 -Maximum 60))
    $t1 = New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Minutes 15)
    $t2 = New-ScheduledTaskTrigger -AtStartup
    $t2.Delay = 'PT1M'
    $t3 = New-ScheduledTaskTrigger -AtLogOn        # any user: a second task (-OnSignIn skips when the last run is under 2 minutes old, C21.13)
    $principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances Parallel -ExecutionTimeLimit (New-TimeSpan -Minutes 20) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Hidden -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskPath $TaskPath -TaskName $PolicyTaskName -Action $action -Trigger @($t1, $t2) `
        -Principal $principal -Settings $settings -Description 'Orbit: applies the restrictions set on the Orbit dashboard (USB, downloads, RDP clipboard, ...) and keeps them in place.' -Force | Out-Null
    $signAction = New-ScheduledTaskAction -Execute $PowerShellExe -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -OnSignIn' -f $ps1)
    Register-ScheduledTask -TaskPath $TaskPath -TaskName $PolicySignInTaskName -Action $signAction -Trigger @($t3) `
        -Principal $principal -Settings $settings -Description 'Orbit: runs the restriction engine at user sign-in (skipped when it ran in the last 2 minutes).' -Force | Out-Null
    Write-Log "Scheduled task registered: $TaskPath$PolicyTaskName (+ $PolicySignInTaskName)"
    try { Start-ScheduledTask -TaskPath $TaskPath -TaskName $PolicyTaskName } catch { }
}

function Invoke-OrbitPolicyRestore {
    # Uninstall, before anything is removed: stop the policy task and its program guard, then undo every restriction
    # Orbit set (Orbit-Policy.ps1 -RestoreAll brings back the values the PC had before). Waits up to 3 minutes.
    # Returns $true when everything is undone (or there was nothing to undo), $false when the uninstall must stop (C21.1).
    $ps1 = Join-Path $ProgramDir 'policy\Orbit-Policy.ps1'
    foreach ($t in @($PolicyTaskName, $PolicySignInTaskName)) {
        try { Disable-ScheduledTask -TaskPath $TaskPath -TaskName $t -ErrorAction Stop | Out-Null } catch { }
        try { Stop-ScheduledTask -TaskPath $TaskPath -TaskName $t -ErrorAction Stop } catch { }
    }
    Get-CimInstance -ClassName Win32_Process -Filter "Name='powershell.exe'" -OperationTimeoutSec 15 -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*Orbit-Policy.ps1*' } |
        ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop } catch { } }
    $beforeFile = Join-Path $DataDir 'policy\before.json'
    if (-not (Test-Path -LiteralPath $ps1)) {
        $left = (Test-Path -LiteralPath $beforeFile) -and (([IO.File]::ReadAllText($beforeFile)).Trim().Length -gt 2)
        if ($left) { Write-Log 'Restrictions: the policy engine is missing but before.json still holds values to put back' 'ERROR'; return $false }
        Write-Log 'Restrictions: no policy engine installed; nothing to undo'; return $true
    }
    $p = Start-Process -FilePath $PowerShellExe -ArgumentList @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', "`"$ps1`"", '-RestoreAll') -PassThru -WindowStyle Hidden
    if (-not $p.WaitForExit(180000)) { try { $p.Kill() } catch { }; Write-Log 'Restrictions: the undo did not finish within 3 minutes' 'ERROR'; return $false }
    if ($p.ExitCode -eq 0) { Write-Log 'Restrictions: every Orbit restriction undone (the values the PC had before are back)'; return $true }
    $last = $null
    $plog = Join-Path $DataDir 'policy\policy.log'
    if (Test-Path -LiteralPath $plog) { $last = @(Get-Content -LiteralPath $plog -Tail 20 | Where-Object { $_ -match '\[ERROR\]' }) | Select-Object -Last 1 }
    Write-Log "Restrictions: the undo exited with $($p.ExitCode)$(if ($last) { ": $last" })" 'ERROR'
    return $false
}

function Suspend-OrbitPolicyTasks {
    # Upgrade (C21.11): no policy run may start, or still run, while the engine's files are replaced.
    foreach ($t in @($PolicyTaskName, $PolicySignInTaskName)) { try { Disable-ScheduledTask -TaskPath $TaskPath -TaskName $t -ErrorAction Stop | Out-Null } catch { } }
    $lockPath = Join-Path $DataDir 'policy\policy.lock'
    if (-not (Test-Path -LiteralPath $lockPath)) { return }
    $until = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $until) {
        try { $fs = [IO.File]::Open($lockPath, 'Open', 'ReadWrite', 'None'); $fs.Dispose(); return } catch { Start-Sleep -Seconds 2 }
    }
    Write-Log 'Policy task still running after 2 minutes; the files are replaced anyway' 'WARN'
}

function Resume-OrbitPolicyTasks {
    foreach ($t in @($PolicyTaskName, $PolicySignInTaskName)) { try { Enable-ScheduledTask -TaskPath $TaskPath -TaskName $t -ErrorAction Stop | Out-Null } catch { } }
}

# ---------------------------------------------------------------- tray app (the Orbit icon near the clock)
function Get-OrbitAncestorPids {
    # This process and the ones that started it (Orbit Setup may run this script from the tray folder).
    $ids = @($PID)
    try {
        $all = @{}
        foreach ($p in @(Get-CimInstance -ClassName Win32_Process -Property ProcessId, ParentProcessId -OperationTimeoutSec 15 -ErrorAction Stop)) { $all[[int]$p.ProcessId] = [int]$p.ParentProcessId }
        $cur = $PID
        for ($i = 0; $i -lt 16 -and $all.ContainsKey($cur); $i++) { $cur = $all[$cur]; if ($cur -le 4 -or $ids -contains $cur) { break }; $ids += $cur }
    } catch { }
    return $ids
}

function Stop-OrbitTray {
    # Stops Orbit.exe (and with -IncludeSetup also Orbit-Setup.exe) started from the tray folder, in every session.
    # Never this script's own caller. Only -Uninstall needs it: upgrades replace the files without stopping anything.
    param([switch]$IncludeSetup)
    $dir = [IO.Path]::GetFullPath($TrayDir).TrimEnd('\') + '\'
    $names = @('Orbit.exe'); if ($IncludeSetup) { $names += 'Orbit-Setup.exe' }
    $keep = Get-OrbitAncestorPids
    foreach ($p in @(Get-CimInstance -ClassName Win32_Process -OperationTimeoutSec 15 -ErrorAction SilentlyContinue | Where-Object { $names -contains $_.Name })) {
        $path = [string]$p.ExecutablePath
        if (-not $path -or -not $path.StartsWith($dir, [StringComparison]::OrdinalIgnoreCase) -or $keep -contains [int]$p.ProcessId) { continue }
        try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Write-Log "Tray app: stopped $($p.Name) (process $($p.ProcessId))" } catch { }
    }
}

function Copy-OrbitTrayFile {
    # Copies one tray file; a file that is in use (the icon runs in every session) is renamed first, which Windows
    # allows for a running program, so nobody's icon is stopped. Old copies go on the next run. $true = changed.
    param([string]$Source, [string]$Target)
    if ((Test-Path -LiteralPath $Target) -and (Get-FileHash -LiteralPath $Source -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $Target -Algorithm SHA256).Hash) { return $false }
    try { Copy-Item -LiteralPath $Source -Destination $Target -Force -ErrorAction Stop }
    catch {
        $old = '{0}.old-{1}' -f $Target, ([guid]::NewGuid().ToString('N').Substring(0, 8))
        Move-Item -LiteralPath $Target -Destination $old -Force -ErrorAction Stop
        Copy-Item -LiteralPath $Source -Destination $Target -Force -ErrorAction Stop
        Write-Log "Tray app: $(Split-Path -Leaf $Target) was in use; the running copy keeps going until the next sign-in"
    }
    return $true
}

function Install-OrbitTray {
    # bin\tray\Orbit.exe + Orbit-Setup.exe from the package -> C:\Program Files\Orbit\tray\ (Program Files: users may
    # read and run, only admins change), then the "Orbit Tray" logon task. Returns $true when the tray is installed.
    $src = Join-Path $PSScriptRoot 'bin\tray'
    $exe = Join-Path $TrayDir 'Orbit.exe'
    if (Test-Path -LiteralPath $TrayDir) {
        Get-ChildItem -LiteralPath $TrayDir -Filter '*.old-*' -File -ErrorAction SilentlyContinue |
            ForEach-Object { try { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction Stop } catch { } }   # still running: next time
    }
    if (Test-Path -LiteralPath (Join-Path $src 'Orbit.exe')) {
        if (-not (Test-Path -LiteralPath $TrayDir)) { New-Item -ItemType Directory -Path $TrayDir -Force | Out-Null }
        $changed = 0
        foreach ($f in $TrayFiles) {
            $s = Join-Path $src $f
            if (-not (Test-Path -LiteralPath $s)) { Write-Log "Tray app: the package has no bin\tray\$f" 'WARN'; continue }
            if (Copy-OrbitTrayFile -Source $s -Target (Join-Path $TrayDir $f)) { $changed++ }
        }
        Write-Log $(if ($changed) { "Tray app installed in $TrayDir ($changed file(s) new)" } else { "Tray app unchanged in $TrayDir" })
    } elseif (Test-Path -LiteralPath $exe) {
        Write-Log 'Tray app: the package has none; keeping the installed one'
    } else {
        Write-Log 'Tray app: not in this package (build it with infra\tools\New-OrbitSetupExe.ps1); no Orbit icon near the clock' 'WARN'
        return $false
    }

    # Like the session helper: at logon of any user, in that user's session, with the user's normal rights.
    $action = New-ScheduledTaskAction -Execute $exe
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $principal = New-ScheduledTaskPrincipal -GroupId 'S-1-5-32-545' -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances Parallel -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskPath $TaskPath -TaskName $TrayTaskName -Action $action -Trigger $trigger `
        -Principal $principal -Settings $settings -Description 'Orbit: the Orbit icon near the clock (PC details).' -Force | Out-Null
    Write-Log "Tray app: scheduled task registered: $TaskPath$TrayTaskName"
    # Users signed in now get the icon at their next sign-in; try to start it now as well (one per session).
    try { Start-ScheduledTask -TaskPath $TaskPath -TaskName $TrayTaskName } catch { }
    return $true
}

function Invoke-OrbitSessionRelaunchStep {
    # Users stay signed in for weeks (RDP servers, shared PCs), so their session helper and tray icon would keep running
    # the old code. updater\SessionRelaunch.ps1 (a separate PowerShell) restarts the ones started before -SinceUtc in
    # every signed-in session, as that user. Needs SYSTEM (the updater); otherwise it only reports. Never fails the run.
    param([datetime]$SinceUtc)
    $relaunch = Join-Path $ProgramDir 'updater\SessionRelaunch.ps1'
    if (-not (Test-Path -LiteralPath $relaunch)) { Write-Log 'Session relaunch: not in this package; old helpers keep running until the next sign-in' 'WARN'; return }
    try {
        $since = $SinceUtc.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
        $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { $out = @(& $PowerShellExe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $relaunch -SinceUtc $since 2>$null) }
        finally { $ErrorActionPreference = $old }
        foreach ($l in $out) { if ("$l".Trim()) { Write-Log "$l" } }
    } catch { Write-Log "Session relaunch: $($_.Exception.Message)" 'WARN' }
}

# ---------------------------------------------------------------- copied PCs (lab bug L10)
function Invoke-OrbitIdentityCheckStep {
    # One check-in with the installed updater (-IdentityCheck: no download, no install, at most a few seconds when Orbit
    # answers): Orbit binds this PC's update identity now, and a PC whose identity Orbit refuses because it belongs to
    # another PC (409 identity_in_use: a copied disk image the key check could not tell) gets its own at once. Never
    # fails the run; the updater logs to update.log as well.
    $upd = Join-Path $ProgramDir 'updater\updater.ps1'
    if (-not (Test-Path -LiteralPath $upd)) { return }
    try {
        $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { $out = @(& $PowerShellExe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $upd -IdentityCheck -NoJitter -MaxMinutes 5 2>$null) }
        finally { $ErrorActionPreference = $old }
        foreach ($l in $out) { if ("$l".Trim()) { Write-Log ("Identity check: {0}" -f ("$l" -replace '^\S+ \S+ \[\w+\] ', '')) } }
    } catch { Write-Log "Identity check: $($_.Exception.Message)" 'WARN' }
}

function Invoke-OrbitCopyMeshStep {
    # The MeshCentral agent of a copied PC still has the original's node id: it makes a new one (CopyGuard.ps1,
    # "MeshAgent.exe -resetnodeid" + service restart). Skipped with -SkipMesh (the Mesh agent is then left alone).
    if ($SkipMesh) { Write-Log 'MeshCentral agent of this copy left alone (-SkipMesh): it may still use the original PC''s remote control link' 'WARN'; return }
    if (-not (Get-Command Reset-OrbitMeshIdentity -ErrorAction SilentlyContinue)) { return }
    Write-Log 'MeshCentral agent: making a new node id for this copy (the agent restarts)'
    $r = Reset-OrbitMeshIdentity
    if ($r -like 'failed*') { Write-Log "MeshCentral agent: $r" 'WARN' } else { Write-Log "MeshCentral agent: $r" }
}

# ---------------------------------------------------------------- MeshCentral
function Resolve-MeshAgent {
    if ($MeshAgentPath) { return (Resolve-PackagePath $MeshAgentPath) }
    $bin = Join-Path $PSScriptRoot 'bin'
    if (-not (Test-Path -LiteralPath $bin)) { return $null }
    $found = @(Get-ChildItem -LiteralPath $bin -Filter 'meshagent*.exe' -File)
    if ($found.Count -eq 1) { return $found[0].FullName }
    if ($found.Count -gt 1) { Write-Log "Several bin\meshagent*.exe files; set MeshAgentPath to pick one" 'WARN' }
    return $null
}

function Install-MeshAgent {
    param([string]$ServerIp, [int]$HttpsPort)
    if ($SkipMesh) { Write-Log 'MeshCentral agent skipped (-SkipMesh)'; return }
    $svc = Get-Service -Name $MeshService -ErrorAction SilentlyContinue
    if ($svc -and -not $ForceMesh) { Write-Log 'MeshCentral agent already installed; skipped (use -ForceMesh to reinstall)'; return }

    # The agent (and a download) connect to wss://mesh.orbit:<HttpsPort>, never to 443 on this host.
    if (-not (Test-TcpPort -HostName $ServerIp -Port $HttpsPort -TimeoutMs 1500)) {
        Write-Log "MeshCentral: ${ServerIp}:$HttpsPort does not answer now; the agent keeps retrying once installed" 'WARN'
    }
    $exe = Resolve-MeshAgent
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) {
        if (-not $MeshInstallUrl) { Write-Log 'No MeshCentral agent given (bin\meshagent*.exe / -MeshAgentPath / -MeshInstallUrl); skipped' 'WARN'; return }
        if ($MeshInstallUrl -notmatch "^https://mesh\.orbit:$HttpsPort/") {
            Write-Log "MeshInstallUrl does not start with https://mesh.orbit:$HttpsPort/ ($MeshInstallUrl); check the port set" 'WARN'
        }
        # Admin-only data folder, not %TEMP% (C:\Windows\Temp for SYSTEM, where users can create files).
        $exe = Join-Path $DataDir 'orbit-meshagent.exe'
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

# ---------------------------------------------------------------- outside checker
function Split-ListArg {
    # "-X a,b" arrives as one string through Install-Orbit.cmd / powershell -File: split on commas and spaces.
    param([string[]]$Values)
    return @($Values | ForEach-Object { "$_" -split '[,;\s]+' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

function Set-OutsideChecker {
    # Returns $true when this PC is the outside checker after this run.
    if ($RemoveOutsideChecker) {
        if (Test-Path -LiteralPath $OutsideFile) { Remove-Item -LiteralPath $OutsideFile -Force; Write-Log "Outside checker: role removed ($OutsideFile deleted)" }
        else { Write-Log 'Outside checker: not set on this PC; nothing to remove' }
        Write-Log 'Outside checker: unlink the "Orbit Outside Checker" template from this host in Zabbix by hand' 'WARN'
        return $false
    }
    if (-not $OutsideChecker) {
        if ($BoundParams.ContainsKey('OutsideTargets') -or $BoundParams.ContainsKey('OutsidePorts')) {
            throw '-OutsideTargets / -OutsidePorts need -OutsideChecker'
        }
        if (Test-Path -LiteralPath $OutsideFile) { Write-Log "Outside checker: role kept (existing $OutsideFile)"; return $true }
        return $false
    }

    $ips = @()
    foreach ($t in (Split-ListArg $OutsideTargets)) {
        $a = $null
        if (-not [Net.IPAddress]::TryParse($t, [ref]$a)) { throw "-OutsideTargets: '$t' is not an IP address" }
        $ip = $a.ToString()
        if ($ips -notcontains $ip) { $ips += $ip }
    }
    if ($ips.Count -eq 0) { throw '-OutsideChecker needs -OutsideTargets <static IPs>, e.g. -OutsideTargets 203.0.113.10,203.0.113.11' }
    if ($ips.Count -gt 32) { throw "-OutsideTargets: at most 32 IPs (got $($ips.Count))" }

    $ports = @()
    $portArgs = if ($OutsidePorts) { Split-ListArg $OutsidePorts } else { $OutsideDefaultPorts }
    foreach ($p in $portArgs) {
        $n = 0
        if (-not [int]::TryParse([string]$p, [ref]$n) -or $n -lt 1 -or $n -gt 65535) { throw "-OutsidePorts: '$p' is not a port number (1-65535)" }
        if ($ports -notcontains $n) { $ports += $n }
    }
    if ($ports.Count -gt 8) { throw "-OutsidePorts: at most 8 ports (got $($ports.Count))" }

    # Built by hand (validated IPs and ints only): PS 5.1 ConvertTo-Json mangles one-element arrays.
    $portJson = '[' + ($ports -join ',') + ']'
    $json = '[' + (($ips | ForEach-Object { '{{"ip":"{0}","ports":{1}}}' -f $_, $portJson }) -join ',') + ']'
    $old = if (Test-Path -LiteralPath $OutsideFile) { [IO.File]::ReadAllText($OutsideFile) } else { '' }
    if ($old -ne $json) { Write-TextNoBom -Path $OutsideFile -Text $json }
    Write-Log ("Outside checker: {0} target IP(s), ports {1} -> {2}" -f $ips.Count, ($ports -join ','), $OutsideFile)
    foreach ($ip in $ips) {
        if ($ip -match '^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.)') { Write-Log "Outside checker: $ip is a private address; the checker is meant for the public static IPs" 'WARN' }
    }
    return $true
}

# ---------------------------------------------------------------- Programs and Features (request 147)
function Invoke-OrbitArpStep {
    # Orbit's uninstaller into <ProgramDir>\installer, the "Orbit PC Helper" entry, the Zabbix / MeshCentral entries
    # hidden. A failure is logged only: Orbit works without the entry.
    if (-not (Get-Command Register-OrbitArpEntry -ErrorAction SilentlyContinue)) { Write-Log 'Programs and Features: the package has no installer\OrbitArp.ps1; entry not changed' 'WARN'; return }
    try {
        $n = Copy-OrbitUninstaller -FromDir $PSScriptRoot -ProgramDir $ProgramDir
        if ($n) { Write-Log "Orbit's uninstaller copied to $(Join-Path $ProgramDir 'installer') ($n files)" }
        [void](Register-OrbitArpEntry -ProgramDir $ProgramDir -Version $OrbitVersion -PowerShellExe $PowerShellExe)
        Write-Log "Programs and Features: one entry '$script:OrbitArpDisplayName' ($OrbitVersion)"
        [void](Hide-OrbitComponentEntries -StateFile $ArpStateFile -Log { param($m) Write-Log $m })
    } catch { Write-Log "Programs and Features: $($_.Exception.Message)" 'WARN' }
}

function Invoke-OrbitArpUninstall {
    # The hidden Zabbix / MeshCentral entries are shown again first (if their own removal fails, they stay visible);
    # the Orbit entry goes at the very end (Remove-OrbitArpEntry, from Invoke-Uninstall).
    if (-not (Get-Command Restore-OrbitComponentEntries -ErrorAction SilentlyContinue)) { return }
    try { [void](Restore-OrbitComponentEntries -StateFile $ArpStateFile -Log { param($m) Write-Log $m }) }
    catch { Write-Log "Programs and Features: $($_.Exception.Message)" 'WARN' }
}

# ---------------------------------------------------------------- uninstall
function Remove-ZabbixEventLogLeftover {
    # The Zabbix MSI registers the event-log source "Zabbix Agent 2" when it installs its service, and fails (1603:
    # "...EventLog\Application\Zabbix Agent 2 registry key already exists") when an earlier removal left that key
    # behind (23 Oct 2026, LAB-05 and WIN-LPVG9A2P1IB). Only when no "Zabbix Agent 2" service exists: then the key
    # belongs to nothing. Never fails the install or the removal.
    $key = 'HKLM:\SYSTEM\CurrentControlSet\Services\EventLog\Application\Zabbix Agent 2'
    try {
        if ((Test-Path -LiteralPath $key) -and -not (Get-Service -Name 'Zabbix Agent 2' -ErrorAction SilentlyContinue)) {
            Remove-Item -LiteralPath $key -Recurse -Force -ErrorAction Stop
            Write-Log 'Zabbix Agent 2: a leftover event-log entry was removed (it blocks the Zabbix installer)'
        }
    } catch { Write-Log "Zabbix Agent 2: the leftover event-log entry could not be removed: $($_.Exception.Message)" 'WARN' }
}

function Invoke-Uninstall {
    Write-Log '=== Orbit uninstall started ==='
    # Restrictions first, while the engine and its before-values are still there; then the tasks go.
    $restored = $false
    try { $restored = [bool](Invoke-OrbitPolicyRestore) } catch { Write-Log "Restrictions: undo failed: $($_.Exception.Message)" 'WARN' }
    if (-not $restored) {
        # C21.1: never delete the engine and the before-values while restrictions may still be in force.
        if ($Force) {
            Write-Log 'WARNING: -Force given: Orbit is removed although some restrictions could not be undone. USB, CD, clipboard, download or Wi-Fi settings set by Orbit may stay on this PC; the original values are lost.' 'ERROR'
        } else {
            foreach ($t in @($PolicyTaskName, $PolicySignInTaskName)) { try { Enable-ScheduledTask -TaskPath $TaskPath -TaskName $t -ErrorAction Stop | Out-Null } catch { } }
            Write-Log 'Uninstall STOPPED: some Orbit restrictions could not be undone. Orbit stays installed, and the original values are kept in C:\ProgramData\Orbit\policy\before.json. See C:\ProgramData\Orbit\policy\policy.log, fix the cause (or run Orbit-Policy.ps1 -RestoreAll as SYSTEM), then run -Uninstall again. -Uninstall -Force removes Orbit anyway and leaves the restrictions in place.' 'ERROR'
            $script:UninstallStopped = $true
            return
        }
    }
    try { Stop-ScheduledTask -TaskPath $TaskPath -TaskName $LiveTaskName -ErrorAction Stop } catch { }
    try { Stop-ScheduledTask -TaskPath $TaskPath -TaskName $DoorTaskName -ErrorAction Stop } catch { }
    # Orbit Doctor first, so it never puts back what this uninstall removes.
    foreach ($t in @($DoctorTaskName, $InstallTaskName, $HelperTaskName, $WuTaskName, $UpdateTaskName, $TrayTaskName, $PolicyTaskName, $PolicySignInTaskName, $LiveTaskName, $DoorTaskName)) {
        try { Unregister-ScheduledTask -TaskPath $TaskPath -TaskName $t -Confirm:$false -ErrorAction Stop; Write-Log "Task removed: $t" } catch { }
    }
    Get-CimInstance -ClassName Win32_Process -Filter "Name='powershell.exe'" -OperationTimeoutSec 15 -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*OrbitSessionHelper.ps1*' -or $_.CommandLine -like '*OrbitLive.ps1*' -or $_.CommandLine -like '*OrbitDoor.ps1*' -or $_.CommandLine -like '*Orbit-Doctor.ps1*' } |
        ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop } catch { } }
    Invoke-OrbitDoorUninstall
    Stop-OrbitTray -IncludeSetup   # the files in Program Files\Orbit\tray can't be removed while they run

    Invoke-OrbitArpUninstall   # request 147: the Zabbix / MeshCentral entries are shown again before they are removed
    Uninstall-MeshAgent

    # T12: Orbit's own service for the Zabbix agent (OrbitMonitor + OrbitMonitor.exe) goes first; the MSI removes the rest.
    if (Get-Command Remove-OrbitMonitorService -ErrorAction SilentlyContinue) {
        try { [void](Remove-OrbitMonitorService -ZabbixDir (Get-ZabbixDir) -Log { param($m, $l) Write-Log $m $(if ($l) { $l } else { 'INFO' }) }) } catch { Write-Log "Orbit Monitor: $($_.Exception.Message)" 'WARN' }
    }
    $z = Get-InstalledProduct 'Zabbix Agent 2*'
    if ($z) {
        $p = Start-Process -FilePath 'msiexec.exe' -ArgumentList @('/x', $z.ProductCode, '/qn', '/norestart') -Wait -PassThru
        Write-Log "Zabbix Agent 2 removed (exit $($p.ExitCode))"
    }
    Remove-ZabbixEventLogLeftover

    # T11: exactly the Windows Security exclusions Orbit added (defender.json), before the data folder goes.
    if (Get-Command Invoke-OrbitDefenderStep -ErrorAction SilentlyContinue) { Invoke-OrbitDefenderStep -Mode Uninstall -ProgramDir $ProgramDir -DataDir $DataDir }
    if (Test-Path -LiteralPath $ProgramDir) { Remove-Item -LiteralPath $ProgramDir -Recurse -Force; Write-Log "Removed $ProgramDir" }
    try { Set-HostsEntry -Ip $null } catch { Write-Log "hosts cleanup failed: $($_.Exception.Message)" 'WARN' }
    try { Uninstall-OrbitRootCa } catch { Write-Log "Root CA cleanup failed: $($_.Exception.Message)" 'WARN' }
    try { Restore-OrbitLockAudit } catch { Write-Log "Audit policy cleanup failed: $($_.Exception.Message)" 'WARN' }
    # Keep install.log for the record; remove the rest of the data folder.
    # T11: also keep defender.json when an exclusion could not be taken off (a later uninstall can finish it).
    $keepNames = @('install.log')
    if ($script:OrbitAvKeepState) { $keepNames += 'defender.json'; Write-Log 'Windows Security: defender.json is kept in the data folder because some exclusions are still on the allowed list' 'WARN' }
    Get-ChildItem -LiteralPath $DataDir -Force -ErrorAction SilentlyContinue | Where-Object { $keepNames -notcontains $_.Name } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    if (Get-Command Remove-OrbitArpEntry -ErrorAction SilentlyContinue) {
        try { if (Remove-OrbitArpEntry) { Write-Log "Programs and Features: '$script:OrbitArpDisplayName' entry removed" } } catch { Write-Log "Programs and Features: $($_.Exception.Message)" 'WARN' }
    }
    Write-Log '=== Orbit uninstall finished ==='
}

# ---------------------------------------------------------------- main
# Dot-sourced (agent\tests\Test-AgentHardening.ps1): define the functions only, change nothing.
if ($MyInvocation.InvocationName -eq '.') { return }
if (-not (Test-IsAdmin)) { Write-Error 'Run Install-Orbit.ps1 as Administrator (or SYSTEM).'; exit 5 }

try {
    # Set before use: StrictMode stops on a variable that was never set (23 Oct 2026, LAB-05: a finished uninstall
    # ended with "FAILED: The variable '$script:UninstallStopped' cannot be retrieved").
    $script:UninstallStopped = $false
    if (-not (Test-Path -LiteralPath 'variable:script:InstallLock')) { $script:InstallLock = $null }
    if ($Uninstall) {
        if (Test-OrbitDataDirOurs) {
            Open-OrbitLog   # never write into a data folder a normal user made
            try { $script:InstallLock = [IO.File]::Open($InstallLockFile, 'OpenOrCreate', 'ReadWrite', 'None') } catch { }   # Orbit Doctor stays away
        }
        Invoke-Uninstall
        if ($script:InstallLock) { try { $script:InstallLock.Dispose() } catch { } }
        if ($script:UninstallStopped) { exit 3 }
        exit 0
    }

    Write-Log "=== Orbit install $OrbitVersion started on $env:COMPUTERNAME as $([Security.Principal.WindowsIdentity]::GetCurrent().Name) ==="
    Import-Settings
    if ($TrustRootCa -and $UntrustRootCa) { throw 'Use -TrustRootCa or -UntrustRootCa, not both' }
    # First the data folder (made or checked, locked): installed.json is read from it only once it is ours.
    New-OrbitDataDir
    # Agent 0.7.3: one install at a time; Orbit Doctor and the updater see the lock and never act meanwhile.
    try { $script:InstallLock = [IO.File]::Open($InstallLockFile, 'OpenOrCreate', 'ReadWrite', 'None') }
    catch { throw 'another Orbit install runs on this PC now (install.lock); try again when it has finished' }
    $prevPskIdentity = $null
    $prevCopy = [ordered]@{}
    if (Test-Path -LiteralPath $InstalledFile) {
        try {
            $pj = [IO.File]::ReadAllText($InstalledFile) | ConvertFrom-Json
            if ($pj.PSObject.Properties['zabbix_psk_identity'] -and (Test-ZabbixPskIdentity ([string]$pj.zabbix_psk_identity))) { $prevPskIdentity = [string]$pj.zabbix_psk_identity }
            # L10: a copy that was repaired before keeps saying so (orbit.inventory copied_from, the Pending note).
            foreach ($n in @('copied_from', 'copied_at', 'identity_renewed_at')) {
                if ($pj.PSObject.Properties[$n] -and [string]$pj.$n) { $prevCopy[$n] = [string]$pj.$n }
            }
        } catch { }
    }
    if ($Upgrade) {
        # Keep what the first install decided (the updater passes no other arguments).
        if (-not (Test-Path -LiteralPath $InstalledFile)) { throw 'Upgrade: Orbit is not installed here (no installed.json); run a normal install' }
        $prev = [IO.File]::ReadAllText($InstalledFile) | ConvertFrom-Json
        $pv = @{}; foreach ($p in $prev.PSObject.Properties) { $pv[$p.Name] = [string]$p.Value }
        if (-not $BoundParams.ContainsKey('Role') -and @('pc', 'server', 'rdp_server') -contains $pv['role']) { $Role = $pv['role'] }
        if (-not $BoundParams.ContainsKey('PortSet') -and @('Main', 'Alt') -contains $pv['port_set']) { $PortSet = $pv['port_set'] }
        # T7: a PC installed without MeshCentral on purpose stays so (its inventory says so: no "remote control broken").
        if (-not $BoundParams.ContainsKey('SkipMesh') -and $pv['skip_mesh'] -eq 'True') { $SkipMesh = [switch]$true }
        if ((-not $OrbitServer -or $OrbitServer.Count -eq 0) -and $pv['server_ip'] -and (Test-IsIp $pv['server_ip'])) {
            # The address it had first, then the office ones, then the public one: a laptop installed in the office
            # that now updates outside switches to the public address (and back, since its own subnet comes first).
            $OrbitServer = @($pv['server_ip']) + @($DefaultServers | Where-Object { $_ -ne $pv['server_ip'] })
            $OrbitServer += @(Get-OrbitPublicServer | Where-Object { $OrbitServer -notcontains $_ })
        }
        Write-Log "Upgrade $($pv['version']) -> $OrbitVersion (role $Role, port set $PortSet)"
    }
    if (-not $OrbitServer -or $OrbitServer.Count -eq 0) {
        # The office addresses, then the public one for PCs on other networks (tried last by Select-OrbitServer).
        $OrbitServer = @($DefaultServers) + @(Get-OrbitPublicServer | Where-Object { $DefaultServers -notcontains $_ })
    }
    foreach ($s in $OrbitServer) { if (-not (Test-IsIp $s)) { throw "OrbitServer must be IP addresses (the installer maps the Orbit names to them): '$s'" } }
    $zabbixPort = $PortSets[$PortSet].Zabbix
    $httpsPort  = $PortSets[$PortSet].Https
    Write-Log "Port set: $PortSet (Zabbix $zabbixPort, HTTPS $httpsPort)"

    $deviceRole = if ($Role -eq 'auto') { Get-DeviceRole } else { $Role }
    Write-Log "Role: $deviceRole"

    $isOutsideChecker = Set-OutsideChecker

    $picked = Select-OrbitServer -Candidates $OrbitServer -Port $zabbixPort
    $serverName = $picked
    try { Set-HostsEntry -Ip $picked; $serverName = 'orbit' }
    catch { Write-Log "Could not write hosts file ($($_.Exception.Message)); Zabbix uses the IP directly" 'WARN' }
    # One entry only: both host IPs lead to the same VM, and the name keeps a later move a hosts-file change.
    $serverActive = '{0}:{1}' -f $serverName, $zabbixPort
    $hostInterface = Get-SourceIPv4 -Target $picked -Port $zabbixPort
    if (-not $hostInterface) { Write-Log 'Could not find this PC''s IPv4 towards Orbit; HostInterface not set' 'WARN' }

    $caTrusted = $false
    try { $caTrusted = [bool](Install-OrbitRootCa) } catch { Write-Log "Root CA: $($_.Exception.Message)" 'WARN' }

    # T11: Windows Security's allowed list for Orbit's own folders, before the files are copied (checked; never fails the run).
    if (Get-Command Invoke-OrbitDefenderStep -ErrorAction SilentlyContinue) {
        Invoke-OrbitDefenderStep -Mode Install -Skip:$NoDefenderExclusion -Upgrade:$Upgrade -ProgramDir $ProgramDir -DataDir $DataDir -MeshService $MeshService -OrbitHosts (@($OrbitServer) + $DefaultServers)
    }

    $filesSinceUtc = [datetime]::UtcNow   # session helpers / tray icons started before this run the old files
    Copy-OrbitFiles
    $deviceKey = Get-DeviceKey
    if ($script:CopiedFrom) {
        # Lab bug L10: installed with another PC's key = a copy of that PC's disk image. It gets its own update identity
        # now (Set-UpdateTrust keeps an existing update-id.txt), its own HostMetadata key (below) and, at the end of this
        # run, a new MeshCentral node id. Orbit trusts the new identity at the PC's next check-in.
        if (Get-Command Reset-OrbitUpdateIdentity -ErrorAction SilentlyContinue) { Reset-OrbitUpdateIdentity -DataDir $DataDir }
        else { Remove-Item -LiteralPath $UpdateIdFile -Force -ErrorAction SilentlyContinue }
        $now = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
        $prevCopy = [ordered]@{ copied_from = $script:CopiedFrom; copied_at = $now; identity_renewed_at = $now }
        Write-Log "This PC is a copy of $($script:CopiedFrom): new Orbit identity made (device key $($script:RawDeviceKey))" 'WARN'
    }
    $hostMetadata = "orbit;$deviceRole"
    # Extra role: auto-registration links "Orbit Outside Checker" when the metadata contains ";outside_checker".
    if ($isOutsideChecker) { $hostMetadata += ';outside_checker' }
    if ($deviceKey) { $hostMetadata += ";key=$deviceKey" } else { Write-Log 'device_key not available; HostMetadata without key' 'WARN' }
    $tls = Get-ZabbixTlsSettings -PreviousIdentity $prevPskIdentity
    # Request 122: "<computer name>-<suffix of the device key>" (CopyGuard.ps1), so two PCs with the same Windows name get
    # their own Zabbix hosts. The server moves the device to it once the updater vouches (caps zbx_unique).
    $zbxHostName = ''
    if ($deviceKey -and (Get-Command Get-OrbitZabbixHostName -ErrorAction SilentlyContinue)) {
        $zbxHostName = Get-OrbitZabbixHostName -DeviceKey $deviceKey
        Write-Log "Zabbix host name: $zbxHostName"
    }
    # T12: the whole Zabbix step (the MSI, the config, the rename) runs while the watchdog is paused (its lock), so it never
    # starts a service this step stopped on purpose.
    Invoke-OrbitWatchdogPaused { Install-ZabbixAgent -ServerActive $serverActive -HostMetadata $hostMetadata -HostInterface $hostInterface -TlsSettings $tls.Text -HostName $zbxHostName }
    Save-OrbitMonitorMsiCache -Msi (Resolve-ZabbixMsi)   # agent 0.7.3: for Orbit Doctor
    $caThumb = $null
    try { $caThumb = Set-UpdateTrust } catch { Write-Log "Auto-update setup: $($_.Exception.Message)" 'WARN' }
    try { Set-PolicyKey -HttpsPort $httpsPort } catch { Write-Log "Policy key: $($_.Exception.Message)" 'WARN' }
    Register-OrbitTasks
    try { [void](Install-OrbitTray) } catch { Write-Log "Tray app: $($_.Exception.Message)" 'WARN' }   # the icon is optional
    Update-OrbitHelperLauncher   # T11: the helper's logon task uses Orbit.exe only when it really starts
    try { Install-MeshAgent -ServerIp $picked -HttpsPort $httpsPort } catch { Write-Log "MeshCentral agent: $($_.Exception.Message)" 'ERROR' }
    # Agent 0.7.3: the package's MeshCentral agent stays in the local cache, so Orbit Doctor can put a removed one back.
    if (-not $SkipMesh -and (Get-Command Save-OrbitMeshAgentCache -ErrorAction SilentlyContinue)) {
        try {
            $mx = Resolve-MeshAgent
            if ($mx -and (Test-Path -LiteralPath $mx)) {
                if ((Save-OrbitMeshAgentCache -DataDir $DataDir -Exe $mx -Source 'installer' -Version $OrbitVersion) -eq 'saved') { Write-Log 'MeshCentral agent kept for Orbit Doctor (cache\remote)' }
            }
        } catch { Write-Log "MeshCentral agent not kept for Orbit Doctor: $($_.Exception.Message)" 'WARN' }
    }
    # T11: the MeshCentral agent's folder too, once its .msh shows it is Orbit's (on a first install it exists only now).
    if (Get-Command Invoke-OrbitDefenderStep -ErrorAction SilentlyContinue) {
        Invoke-OrbitDefenderStep -Mode Install -AfterMesh -Skip:$NoDefenderExclusion -Upgrade:$Upgrade -ProgramDir $ProgramDir -DataDir $DataDir -MeshService $MeshService -OrbitHosts (@($OrbitServer) + $DefaultServers)
    }
    # T12: Orbit's MeshCentral agent is shown as "Orbit Remote" with restart actions (another tool's agent is left alone).
    if (-not $SkipMesh -and (Get-Command Set-OrbitMeshNames -ErrorAction SilentlyContinue)) {
        try { [void](Set-OrbitMeshNames -Log { param($m, $l) Write-Log $m $(if ($l) { $l } else { 'INFO' }) }) } catch { Write-Log "MeshCentral agent names: $($_.Exception.Message)" 'WARN' }
    }

    # Agent 0.7.3: Orbit Doctor re-creates a task that is gone from these copies (doctor\tasks, admin-only).
    if (Get-Command Save-OrbitTaskBackups -ErrorAction SilentlyContinue) {
        $nb = Save-OrbitTaskBackups -DataDir $DataDir
        Write-Log "Task definitions saved for Orbit Doctor: $nb"
    }

    # version.txt last: the updater treats it as "this version is fully installed".
    Write-TextNoBom -Path (Join-Path $ProgramDir 'version.txt') -Text $OrbitVersion
    Complete-OrbitFolderSwap   # the files of the version before (<name>.old) are no longer needed
    $state = [ordered]@{
        version = $OrbitVersion; role = $deviceRole; port_set = $PortSet; server_ip = $picked
        # The office's public address (orbit-public-address.txt): the outside door's client (updater\OrbitDoor.ps1)
        # uses it when this PC is outside the office. Empty when the package has none.
        public_ip = [string](@(Get-OrbitPublicServer) | Select-Object -First 1)
        server_active = $serverActive; host_metadata = $hostMetadata; host_interface = $hostInterface
        outside_checker = [bool]$isOutsideChecker
        dashboard = ('https://orbit:{0}' -f $httpsPort)
        device_key = $script:RawDeviceKey
        ca_thumbprint = $caThumb
        root_ca_trusted = $caTrusted
        zabbix_psk_identity = $tls.Identity
        skip_mesh = [bool]$SkipMesh   # T7: read by collectors\MeshAgentStatus.ps1
        auto_update = [bool]($caThumb -and (Test-Path -LiteralPath (Join-Path $ProgramDir 'update-pubkey.txt')) -and (Test-Path -LiteralPath (Join-Path $ProgramDir 'updater\updater.ps1')))
        installed_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    foreach ($n in $prevCopy.Keys) { $state[$n] = $prevCopy[$n] }   # L10: copied_from, copied_at, identity_renewed_at
    Write-TextNoBom -Path $InstalledFile -Text (ConvertTo-Json -InputObject $state -Compress)
    # Signed-in (also disconnected) sessions get the new helper and tray icon now, not at their next sign-in (upgrades
    # and re-runs; a first install finds nothing to restart).
    Invoke-OrbitSessionRelaunchStep -SinceUtc $filesSinceUtc
    # A normal install checks in once now, so Orbit knows this PC's identity before Orbit Setup sends its details; a copy
    # whose identity Orbit refuses (409) gets its own at once (L10). The updater itself runs this with -Upgrade.
    if (-not $Upgrade -and $state.auto_update) { Invoke-OrbitIdentityCheckStep }
    # L10, last step (restarting the MeshCentral agent ends a remote session that may have started this installer):
    # the copy's MeshCentral agent makes a new node id, so remote control of the original never reaches this PC.
    if ($script:CopiedFrom) { Invoke-OrbitCopyMeshStep }
    Invoke-OrbitArpStep   # request 147: one "Orbit PC Helper" entry in Programs and Features (never fails the run)
    Write-Log '=== Orbit install finished OK ==='
    exit 0
} catch {
    $failed = $_
    if (-not $script:LogReady) { try { if (Test-OrbitDataDirOurs) { Open-OrbitLog } } catch { } }   # Orbit Setup reads the reason there
    Write-Log ("FAILED: {0} (line {1})" -f $failed.Exception.Message, $failed.InvocationInfo.ScriptLineNumber) 'ERROR'
    # Agent 0.7.3: the program files of the version before come back (version.txt still names it).
    if (@($script:SwappedDirs).Count) { try { Undo-OrbitFolderSwap } catch { Write-Log "Putting the files back failed: $($_.Exception.Message)" 'ERROR' } }
    exit 1
}
