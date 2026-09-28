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
      3. Create C:\ProgramData\Orbit with ACLs (users may only create/replace their own idle file).
      4. Import bin\orbit-root-ca.crt (Caddy's local root CA) into LocalMachine\Root, if present.
      5. Copy collectors + helper to C:\Program Files\Orbit.
      6. Install/upgrade Zabbix Agent 2 (MSI, silent, Authenticode signer checked), write our
         zabbix_agent2.conf (ServerActive=orbit:<port>, HostMetadata=orbit;<role>;key=<device_key>,
         HostInterface=<this PC's IP towards Orbit>) + orbit.conf. The outside-checker PC gets
         HostMetadata=orbit;<role>;outside_checker;key=<device_key> and outside-targets.json.
      7. Register scheduled tasks: session helper (at logon of any user, in the user's session),
         the Windows Update scan (SYSTEM, every 6 h) and Orbit Agent Update (SYSTEM, every 15 min and
         after start-up: updater\updater.ps1 installs signed updates rolled out on the dashboard).
         Update trust: installer\update-pubkey.txt -> C:\Program Files\Orbit\update-pubkey.txt, the root CA
         is pinned as C:\Program Files\Orbit\orbit-root-ca.crt, and a random update identity is created in
         C:\ProgramData\Orbit\update-id.txt.
      8. Install the MeshCentral agent (skipped if already installed, unless -ForceMesh).
    Everything is logged to C:\ProgramData\Orbit\install.log. The version comes from ..\VERSION.

.PARAMETER OrbitServer
    Candidate IPs of the Orbit host. Default: 192.168.5.67, 192.168.72.67.
.PARAMETER PortSet
    Main (Zabbix 10051, HTTPS 8443, default) or Alt (Zabbix 20051, HTTPS 9443: the test VM while
    orbit-live also runs).
.PARAMETER MeshAgentPath
    Path to the MeshCentral agent .exe downloaded from MeshCentral ("Add Agent", Windows x64,
    installed as a background service). It carries the server URL and group. Preferred for GPO.
    Default: the only bin\meshagent*.exe, if there is exactly one.
.PARAMETER MeshInstallUrl
    Alternative: URL to download that same .exe from, e.g.
    https://mesh.orbit:8443/meshagents?id=4&meshid=<id>&installflags=0 (needs the root CA, step 4).
.PARAMETER ZabbixMsiPath
    Path to the Zabbix Agent 2 MSI. Default: the newest bin\zabbix_agent2-*-windows-amd64-openssl.msi.
.PARAMETER RootCaPath
    Orbit root CA certificate. Default: bin\orbit-root-ca.crt (skipped with a warning if missing).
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
.PARAMETER Upgrade
    Non-interactive upgrade of an installed agent, used by the updater with a verified package. Keeps role,
    port set, server and outside-checker settings from C:\ProgramData\Orbit\installed.json and fails when the
    agent is not installed. The update task itself is only created when missing (it may be the caller).
.PARAMETER Uninstall
    Removes everything this installer added.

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
    [ValidateSet('auto', 'pc', 'server', 'rdp_server')][string]$Role = 'auto',
    [string]$SourceDir,
    [switch]$ForceMesh,
    [switch]$SkipMesh,
    [switch]$OutsideChecker,
    [string[]]$OutsideTargets,
    [string[]]$OutsidePorts,
    [switch]$RemoveOutsideChecker,
    [switch]$Upgrade,
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$BoundParams = $PSBoundParameters

$OrbitVersion   = '0.2.0'   # replaced by ..\VERSION below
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
$UpdateIdFile   = Join-Path $DataDir 'update-id.txt'   # random update identity, trusted on first use by the server
$InstalledFile  = Join-Path $DataDir 'installed.json'
$ZabbixService  = 'Zabbix Agent 2'
$MeshService    = 'Mesh Agent'

if (-not $SourceDir) { $SourceDir = Split-Path -Parent $PSScriptRoot }   # ...\agent
$VersionFile = Join-Path $SourceDir 'VERSION'
if (Test-Path -LiteralPath $VersionFile) {
    $vt = ([IO.File]::ReadAllText($VersionFile)).Trim()
    if ($vt -match '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { $OrbitVersion = $vt }
}
$script:RawDeviceKey = $null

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
    if (-not $script:BoundParams.ContainsKey('PortSet') -and $s.ContainsKey('PortSet')) {
        if (@('Main', 'Alt') -notcontains [string]$s.PortSet) { throw "Settings: PortSet must be Main or Alt, not '$($s.PortSet)'" }
        $script:PortSet = [string]$s.PortSet
    }
    if (-not $script:MeshInstallUrl -and $s.ContainsKey('MeshInstallUrl')) { $script:MeshInstallUrl = $s.MeshInstallUrl }
    if (-not $script:MeshAgentPath -and $s.ContainsKey('MeshAgentPath')) { $script:MeshAgentPath = $s.MeshAgentPath }
    if (-not $script:ZabbixMsiPath -and $s.ContainsKey('ZabbixMsiPath')) { $script:ZabbixMsiPath = $s.ZabbixMsiPath }
    if (-not $script:RootCaPath -and $s.ContainsKey('RootCaPath')) { $script:RootCaPath = $s.RootCaPath }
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
    # Writes ONE line "<ip>  orbit mesh.orbit zabbix.orbit n8n.orbit  # orbit-agent ..." and removes
    # older Orbit lines: lines with our tag, and untagged lines that map only Orbit names (e.g. added
    # by hand from the setup guide). Idempotent: the file is rewritten only when it would change.
    param([string]$Ip)  # $null = remove our entry
    $lines = @()
    if (Test-Path -LiteralPath $HostsFile) { $lines = @([IO.File]::ReadAllLines($HostsFile)) }
    $keep = @()
    foreach ($l in $lines) {
        if ($l -match [regex]::Escape($HostsTag)) { continue }
        $body = ($l -replace '#.*$', '').Trim()
        if ($body) {
            $tok = @($body -split '\s+')
            if ($tok.Count -ge 2) {
                $names = @($tok[1..($tok.Count - 1)])
                if (@($names | Where-Object { $OrbitHostNames -notcontains $_.ToLowerInvariant() }).Count -eq 0) {
                    Write-Log "hosts: replacing old untagged line '$l'"
                    continue
                }
            }
        }
        $keep += $l
    }
    while ($keep.Count -gt 0 -and -not $keep[$keep.Count - 1].Trim()) { $keep = @($keep | Select-Object -First ($keep.Count - 1)) }
    if ($Ip) { $keep += ("{0}`t{1}`t{2} (added by the Orbit installer)" -f $Ip, ($OrbitHostNames -join ' '), $HostsTag) }
    $new = ($keep -join "`r`n") + "`r`n"
    $old = ''; if (Test-Path -LiteralPath $HostsFile) { $old = [IO.File]::ReadAllText($HostsFile) }
    if ($new -ne $old) {
        if (Test-Path -LiteralPath $HostsFile) {
            $attr = (Get-Item -LiteralPath $HostsFile -Force).Attributes
            if ($attr -band [IO.FileAttributes]::ReadOnly) { Set-ItemProperty -LiteralPath $HostsFile -Name Attributes -Value ($attr -bxor [IO.FileAttributes]::ReadOnly) }
        }
        [IO.File]::WriteAllText($HostsFile, $new, [Text.Encoding]::ASCII)
        try { Clear-DnsClientCache -ErrorAction Stop } catch { }
        Write-Log $(if ($Ip) { "hosts: $($OrbitHostNames -join ' ') -> $Ip" } else { 'hosts: Orbit entry removed' })
    } else {
        Write-Log $(if ($Ip) { "hosts: already $($OrbitHostNames -join ' ') -> $Ip" } else { 'hosts: no Orbit entry' })
    }
}

# ---------------------------------------------------------------- root CA
function Install-OrbitRootCa {
    # Caddy's local root CA (tls internal). Needed so https://mesh.orbit:<port> (agent download) and the
    # dashboard are trusted. Recorded in $CaStateFile only when THIS installer added it.
    $p = Resolve-PackagePath $(if ($RootCaPath) { $RootCaPath } else { 'bin\orbit-root-ca.crt' })
    if (-not $p -or -not (Test-Path -LiteralPath $p)) {
        Write-Log "Root CA not found ($p): HTTPS to Orbit will show a certificate warning until it is imported" 'WARN'
        return
    }
    $cert = New-Object Security.Cryptography.X509Certificates.X509Certificate2($p)
    if ($cert.Subject -ne $cert.Issuer) { Write-Log "Root CA skipped: $p is not a self-signed root ($($cert.Subject))" 'WARN'; return }
    $store = New-Object Security.Cryptography.X509Certificates.X509Store('Root', 'LocalMachine')
    $store.Open('ReadWrite')
    try {
        $found = $store.Certificates.Find('FindByThumbprint', $cert.Thumbprint, $false)
        if ($found.Count -gt 0) {
            Write-Log "Root CA already trusted: $($cert.Subject) ($($cert.Thumbprint))"
        } else {
            $store.Add($cert)
            Add-Content -LiteralPath $CaStateFile -Value $cert.Thumbprint -Encoding ASCII
            Write-Log "Root CA added to LocalMachine\Root: $($cert.Subject) ($($cert.Thumbprint))"
        }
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
    foreach ($sub in @('collectors', 'helper', 'updater')) {
        $src = Join-Path $SourceDir $sub
        $dst = Join-Path $ProgramDir $sub
        if ($sub -eq 'updater' -and -not (Test-Path -LiteralPath $src)) { Write-Log 'Package has no updater folder: auto-update not installed' 'WARN'; continue }
        if (-not (Test-Path -LiteralPath $src)) { throw "Missing package folder: $src" }
        if (-not (Test-Path -LiteralPath $dst)) { New-Item -ItemType Directory -Path $dst -Force | Out-Null }
        # Remove files that no longer exist in the package, then copy the new set.
        $want = @(Get-ChildItem -LiteralPath $src -File | ForEach-Object { $_.Name })
        Get-ChildItem -LiteralPath $dst -File | Where-Object { $want -notcontains $_.Name } | Remove-Item -Force
        Copy-Item -Path (Join-Path $src '*') -Destination $dst -Force
    }
    # version.txt is written at the very end of a successful run (see main).
    Copy-Item -LiteralPath (Join-Path $SourceDir 'VERSION') -Destination (Join-Path $ProgramDir 'VERSION') -Force -ErrorAction SilentlyContinue
    # Program Files already gives Users read+execute and only admins write: no change needed.
    Write-Log "Orbit files copied to $ProgramDir (version $OrbitVersion)"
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
        try { $out = @(& powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $inv 2>$null) } finally { $ErrorActionPreference = $old }
        $j = (@($out | Where-Object { $_ -is [string] }) -join "`n") | ConvertFrom-Json
        $k = [string]$j.device_key
        if ($k) { $script:RawDeviceKey = $k.Trim() }   # exact identity for the update check (installed.json)
        # Only characters that are safe inside HostMetadata (';' separates fields).
        $k = ($k -replace '[^A-Za-z0-9._:-]', '')
        if ($k) { return $k }
    } catch { Write-Log "device_key: inventory.ps1 failed ($($_.Exception.Message))" 'WARN' }
    return $null
}

function Install-ZabbixAgent {
    param([string]$ServerActive, [string]$HostMetadata, [string]$HostInterface)
    $installed = Get-InstalledProduct 'Zabbix Agent 2*'
    $msi = Resolve-ZabbixMsi
    $needMsi = $false
    if (-not $installed) {
        if (-not $msi -or -not (Test-Path -LiteralPath $msi)) { throw "Zabbix Agent 2 is not installed and no MSI was found (bin\zabbix_agent2-*-windows-amd64-openssl.msi or -ZabbixMsiPath): $msi" }
        $needMsi = $true
    } elseif ($msi -and (Test-Path -LiteralPath $msi)) {
        $newV = Get-MsiVersion $msi
        if ($newV -and $installed.Version -and ([version]$newV -gt [version]$installed.Version)) { $needMsi = $true; Write-Log "Upgrading Zabbix Agent 2 $($installed.Version) -> $newV" }
    }

    if ($needMsi) {
        Assert-ZabbixMsiSignature -Path $msi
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
    if (-not $HostInterface) {
        # Without it Zabbix would register the NAT gateway address; comment the line out rather than leave it empty.
        $tpl = [regex]::Replace($tpl, '(?m)^HostInterface=\{\{HOST_INTERFACE\}\}', '# HostInterface= (not detected by the installer)')
    }
    $conf = $tpl.Replace('{{SERVER_ACTIVE}}', $ServerActive).Replace('{{HOST_METADATA}}', $HostMetadata).Replace('{{HOST_INTERFACE}}', $HostInterface).Replace('{{INSTALL_DIR}}', $zdir).Replace('{{DATA_DIR}}', $DataDir)
    if ($conf -match '\{\{[A-Z_]+\}\}') { throw "zabbix_agent2.conf.template has an unknown placeholder: $($Matches[0])" }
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
        Write-Log "Zabbix Agent 2 restarted with new config (ServerActive=$ServerActive, HostMetadata=$HostMetadata, HostInterface=$HostInterface)"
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

    # Signed auto-update as SYSTEM: every 15 min (the script adds a random 0-5 min wait) and 5 min after boot.
    $upd = Join-Path $ProgramDir 'updater\updater.ps1'
    if (-not (Test-Path -LiteralPath $upd)) { return }
    $existing = Get-ScheduledTask -TaskPath $TaskPath -TaskName $UpdateTaskName -ErrorAction SilentlyContinue
    if ($Upgrade -and $existing) {
        # -Upgrade runs inside this very task: re-registering it could stop the caller. The script file itself
        # was replaced above; the task definition only changes with a normal install.
        Write-Log "Scheduled task kept: $TaskPath$UpdateTaskName"
        return
    }
    $uAction = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}"' -f $upd)
    $u1 = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes((Get-Random -Minimum 2 -Maximum 15))) -RepetitionInterval (New-TimeSpan -Minutes 15)
    $u2 = New-ScheduledTaskTrigger -AtStartup
    $u2.Delay = 'PT5M'
    $uSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskPath $TaskPath -TaskName $UpdateTaskName -Action $uAction -Trigger @($u1, $u2) `
        -Principal $wuPrincipal -Settings $uSettings -Description 'Orbit: installs signed agent updates rolled out on the dashboard.' -Force | Out-Null
    Write-Log "Scheduled task registered: $TaskPath$UpdateTaskName"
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

# ---------------------------------------------------------------- uninstall
function Invoke-Uninstall {
    Write-Log '=== Orbit uninstall started ==='
    foreach ($t in @($HelperTaskName, $WuTaskName, $UpdateTaskName)) {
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
    try { Uninstall-OrbitRootCa } catch { Write-Log "Root CA cleanup failed: $($_.Exception.Message)" 'WARN' }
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
    if ($Upgrade) {
        # Keep what the first install decided (the updater passes no other arguments).
        if (-not (Test-Path -LiteralPath $InstalledFile)) { throw 'Upgrade: Orbit is not installed here (no installed.json); run a normal install' }
        $prev = [IO.File]::ReadAllText($InstalledFile) | ConvertFrom-Json
        $pv = @{}; foreach ($p in $prev.PSObject.Properties) { $pv[$p.Name] = [string]$p.Value }
        if (-not $BoundParams.ContainsKey('Role') -and @('pc', 'server', 'rdp_server') -contains $pv['role']) { $Role = $pv['role'] }
        if (-not $BoundParams.ContainsKey('PortSet') -and @('Main', 'Alt') -contains $pv['port_set']) { $PortSet = $pv['port_set'] }
        if ((-not $OrbitServer -or $OrbitServer.Count -eq 0) -and $pv['server_ip'] -and (Test-IsIp $pv['server_ip'])) {
            $OrbitServer = @($pv['server_ip']) + @($DefaultServers | Where-Object { $_ -ne $pv['server_ip'] })
        }
        Write-Log "Upgrade $($pv['version']) -> $OrbitVersion (role $Role, port set $PortSet)"
    }
    if (-not $OrbitServer -or $OrbitServer.Count -eq 0) { $OrbitServer = $DefaultServers }
    foreach ($s in $OrbitServer) { if (-not (Test-IsIp $s)) { throw "OrbitServer must be IP addresses (the installer maps the Orbit names to them): '$s'" } }
    $zabbixPort = $PortSets[$PortSet].Zabbix
    $httpsPort  = $PortSets[$PortSet].Https
    Write-Log "Port set: $PortSet (Zabbix $zabbixPort, HTTPS $httpsPort)"

    $deviceRole = if ($Role -eq 'auto') { Get-DeviceRole } else { $Role }
    Write-Log "Role: $deviceRole"

    New-OrbitDataDir
    $isOutsideChecker = Set-OutsideChecker

    $picked = Select-OrbitServer -Candidates $OrbitServer -Port $zabbixPort
    $serverName = $picked
    try { Set-HostsEntry -Ip $picked; $serverName = 'orbit' }
    catch { Write-Log "Could not write hosts file ($($_.Exception.Message)); Zabbix uses the IP directly" 'WARN' }
    # One entry only: both host IPs lead to the same VM, and the name keeps a later move a hosts-file change.
    $serverActive = '{0}:{1}' -f $serverName, $zabbixPort
    $hostInterface = Get-SourceIPv4 -Target $picked -Port $zabbixPort
    if (-not $hostInterface) { Write-Log 'Could not find this PC''s IPv4 towards Orbit; HostInterface not set' 'WARN' }

    try { Install-OrbitRootCa } catch { Write-Log "Root CA: $($_.Exception.Message)" 'WARN' }

    Copy-OrbitFiles
    $deviceKey = Get-DeviceKey
    $hostMetadata = "orbit;$deviceRole"
    # Extra role: auto-registration links "Orbit Outside Checker" when the metadata contains ";outside_checker".
    if ($isOutsideChecker) { $hostMetadata += ';outside_checker' }
    if ($deviceKey) { $hostMetadata += ";key=$deviceKey" } else { Write-Log 'device_key not available; HostMetadata without key' 'WARN' }
    Install-ZabbixAgent -ServerActive $serverActive -HostMetadata $hostMetadata -HostInterface $hostInterface
    $caThumb = $null
    try { $caThumb = Set-UpdateTrust } catch { Write-Log "Auto-update setup: $($_.Exception.Message)" 'WARN' }
    Register-OrbitTasks
    try { Install-MeshAgent -ServerIp $picked -HttpsPort $httpsPort } catch { Write-Log "MeshCentral agent: $($_.Exception.Message)" 'ERROR' }

    # version.txt last: the updater treats it as "this version is fully installed".
    Write-TextNoBom -Path (Join-Path $ProgramDir 'version.txt') -Text $OrbitVersion
    $state = [ordered]@{
        version = $OrbitVersion; role = $deviceRole; port_set = $PortSet; server_ip = $picked
        server_active = $serverActive; host_metadata = $hostMetadata; host_interface = $hostInterface
        outside_checker = [bool]$isOutsideChecker
        dashboard = ('https://orbit:{0}' -f $httpsPort)
        device_key = $script:RawDeviceKey
        ca_thumbprint = $caThumb
        auto_update = [bool]($caThumb -and (Test-Path -LiteralPath (Join-Path $ProgramDir 'update-pubkey.txt')) -and (Test-Path -LiteralPath (Join-Path $ProgramDir 'updater\updater.ps1')))
        installed_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    Write-TextNoBom -Path $InstalledFile -Text (ConvertTo-Json -InputObject $state -Compress)
    Write-Log '=== Orbit install finished OK ==='
    exit 0
} catch {
    Write-Log ("FAILED: {0} (line {1})" -f $_.Exception.Message, $_.InvocationInfo.ScriptLineNumber) 'ERROR'
    exit 1
}
