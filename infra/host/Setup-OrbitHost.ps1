#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit one-time host setup. An ADMIN runs it ONCE (about 10 minutes, NO reboot, RDP users are not disturbed).

.DESCRIPTION
    Prepares this Windows Server to run the Orbit VM in VirtualBox (headless, NAT only):
      a. Installs VirtualBox 7.1+ with ONLY the core application (feature VBoxApplication).
         Not installed: VBoxNetworkFlt (bridged), VBoxNetworkAdp (host-only), VBoxUSB, VBoxPython.
         So no network driver is bound to the NICs, and nobody's network drops.
      b. Adds Windows Firewall inbound rules "Orbit - ..." for the ports that VirtualBox NAT forwards
         into the VM (Domain, Private AND Public profiles; private source addresses only).
      c. Creates the local standard account 'orbitsvc' and the scheduled tasks in \Orbit\ that start
         the VM at boot (no login needed), stop it gracefully on host shutdown (best effort), and let
         the operator start/stop it without admin rights.
      d. Turns off Windows power throttling for the VirtualBox processes (hybrid P/E-core CPU).
      e. Creates <VmRoot> (default E:\Orbit-VM) with ACLs for the operator and orbitsvc.
      f. Prints a summary.

    Safe by design:
      - Pre-flight checks first. Nothing is changed if a check fails (use -Force only for warnings).
      - -DryRun prints every change without making it (runs without admin too).
      - Idempotent: running it again repairs/refreshes everything and changes nothing else.
      - Never touches NIC bindings, Hyper-V, BCD/boot settings, BIOS or power plans. msiexec runs with /norestart.

    Source notes (VirtualBox MSI):
      Feature names VBoxApplication, VBoxUSB, VBoxNetwork, VBoxNetworkFlt, VBoxNetworkAdp, VBoxPython and the
      public properties VBOX_INSTALLDESKTOPSHORTCUT, VBOX_INSTALLQUICKLAUNCHSHORTCUT, VBOX_REGISTERFILEEXTENSIONS,
      VBOX_START are from the VirtualBox manual, "Installation Details > Windows Hosts > Unattended installation /
      Selecting features" (https://www.virtualbox.org/manual/topics/installation.html). ADDLOCAL is the standard
      Windows Installer property that installs ONLY the listed features.
      VirtualBox 7.x needs the Microsoft Visual C++ 2019 (or later, 14.2x+) x64 runtime, which the installer no longer
      bundles; pass -VCRedistInstaller if it is missing (https://aka.ms/vs/17/release/vc_redist.x64.exe).

    Why an account + scheduled tasks (and not SYSTEM or the VirtualBox autostart service):
      - VirtualBox keeps one VBoxSVC per Windows user. If the VM ran under a human's account, that
        person logging off could kill it. 'orbitsvc' never logs on interactively (logon is denied),
        so its VM is untouched by RDP logons/logoffs.
      - Running VirtualBox as SYSTEM is not a supported, well-tested path in 7.x.
      - VBoxAutostartSvc (VirtualBox autostart service) also needs a stored password plus a system-wide
        config/env var and has a history of Windows-specific bugs. The task approach is transparent
        (Task Scheduler UI), and the watchdog also restarts the VM after a crash.
      - The password of orbitsvc is random, used once to register the tasks (Windows keeps it in LSA
        secrets) and never written anywhere. Re-running this script sets a new random password.

.PARAMETER VirtualBoxInstaller
    Path to the official VirtualBox-7.x.y-NNNNNN-Win.exe (https://www.virtualbox.org/wiki/Downloads).
.PARAMETER VirtualBoxSha256
    SHA256 of that file, from https://download.virtualbox.org/virtualbox/<version>/SHA256SUMS
.PARAMETER VCRedistInstaller
    Optional path to vc_redist.x64.exe (only needed if the VC++ 2019+ x64 runtime is missing).
.PARAMETER VCRedistSha256
    Optional SHA256 of vc_redist.x64.exe. If empty, the Microsoft Authenticode signature is checked instead.
.PARAMETER OperatorUser
    Local non-admin user who manages the VM files and may run the control task (default: sujeet).
.PARAMETER FirewallSources
    Source IPs/CIDRs allowed to send syslog (UDP 514) and SNMP traps (UDP 162), i.e. the firewalls' and
    switches' management IPs, e.g. -FirewallSources 192.168.5.1,10.10.1.1. Default: all private ranges.
    Behind VirtualBox NAT the VM can't see who sent a UDP message, so this host rule is the only place
    where forged or flooding syslog/trap senders can be kept out.
.PARAMETER DryRun
    Show what would be done. Changes nothing.
.PARAMETER Uninstall
    Reverse steps b-e (firewall rules, tasks, orbitsvc, power throttling). VM files are kept unless -RemoveVmFolder.
.PARAMETER UninstallVirtualBox
    With -Uninstall: also uninstall VirtualBox.
.PARAMETER ComPermissionOnly
    Only (re)apply the VirtualBox COM launch/access permission for the service account (step c2) and
    copy the current control scripts to <VmRoot>\bin. Nothing else is touched (no pre-flight, no new password).
    Needed once on hosts set up with v1.0.0 of this script (the control task failed with E_ACCESSDENIED).
.PARAMETER FirewallOnly
    Only (re)create the Windows Firewall rules of step b, and copy the current control scripts to <VmRoot>\bin.
    Nothing else is touched. Used once for v1.2.0: the rules for PCs on other networks (TCP 8444 and 10051 from any
    address: the office firewall's port-forward brings their public source IPs; docs/setup/outside-networks.md).

.EXAMPLE
    # 1) Preview (any user):
    .\Setup-OrbitHost.ps1 -VirtualBoxInstaller C:\Install\VirtualBox-7.1.x-Win.exe -VirtualBoxSha256 <hash> -DryRun
    # 2) Real run (admin PowerShell):
    .\Setup-OrbitHost.ps1 -VirtualBoxInstaller C:\Install\VirtualBox-7.1.x-Win.exe -VirtualBoxSha256 <hash>
#>
[CmdletBinding()]
param(
    [string]$VirtualBoxInstaller,
    [string]$VirtualBoxSha256,
    [string]$VCRedistInstaller,
    [string]$VCRedistSha256,
    [string]$OperatorUser = 'sujeet',
    [string[]]$FirewallSources,
    [string]$ServiceUser = 'orbitsvc',
    [string]$VmRoot = 'E:\Orbit-VM',
    [int]$MinFreeRamGB = 12,
    [int]$MinFreeDiskGB = 120,
    [switch]$NoTestPorts,
    [switch]$SkipVirtualBox,
    [switch]$Force,
    [switch]$DryRun,
    [switch]$Uninstall,
    [switch]$UninstallVirtualBox,
    [switch]$RemoveVmFolder,
    [switch]$ComPermissionOnly,
    [switch]$FirewallOnly
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

$ScriptVersion = '1.2.0'   # 1.1.0: COM launch permission for the service account (step c2); 1.2.0: PCs on other networks (8444)
$TaskFolder    = '\Orbit\'
# The control scripts copied to <VmRoot>\bin (Orbit-DoorGuard.ps1: the outside door's guard, request 71).
$ControlScripts = @('Orbit-VMControl.ps1', 'OrbitVM.Common.ps1', 'Orbit-DoorGuard.ps1')
$FwGroup       = 'Orbit'
$PrivateRanges = @('LocalSubnet', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')
$SidAdmins     = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-32-544')
$SidSystem     = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-18')

# Ports VirtualBox NAT forwards into the VM (must match OrbitVM.Common.ps1).
# Not 443: IIS on this host already serves RD Web Access / RD Gateway there.
# Device = only from -FirewallSources (syslog and SNMP traps come from firewalls/switches, not from PCs).
# Outside = from any address: PCs on other networks arrive through the office firewall's port-forward with their
# public IPs. 8444 is the outside door (its guard, Orbit-DoorGuard.ps1; no dashboard). Zabbix from outside goes
# through the door's tunnel, so 10051 stays for the office networks only.
$FirewallPorts = @(
    @{ Name = 'Orbit - HTTPS dashboard + MeshCentral (TCP 8443)'; Proto = 'TCP'; Port = 8443; Test = $false; Device = $false },
    @{ Name = 'Orbit - Zabbix agents (TCP 10051)';               Proto = 'TCP'; Port = 10051; Test = $false; Device = $false },
    @{ Name = 'Orbit - PCs on other networks, agents only (TCP 8444)'; Proto = 'TCP'; Port = 8444; Test = $false; Device = $false; Outside = $true },
    @{ Name = 'Orbit - test VM PCs on other networks (TCP 9444)';      Proto = 'TCP'; Port = 9444; Test = $true; Device = $false; Outside = $true },
    @{ Name = 'Orbit - Syslog from firewalls (UDP 514)';         Proto = 'UDP'; Port = 514;   Test = $false; Device = $true },
    @{ Name = 'Orbit - SNMP traps (UDP 162)';                    Proto = 'UDP'; Port = 162;   Test = $false; Device = $true },
    @{ Name = 'Orbit - test VM HTTPS (TCP 9443)';                Proto = 'TCP'; Port = 9443;  Test = $true; Device = $false },
    @{ Name = 'Orbit - test VM Zabbix agents (TCP 20051)';       Proto = 'TCP'; Port = 20051; Test = $true; Device = $false },
    @{ Name = 'Orbit - test VM Syslog (UDP 5514)';               Proto = 'UDP'; Port = 5514;  Test = $true; Device = $true },
    @{ Name = 'Orbit - test VM SNMP traps (UDP 5162)';           Proto = 'UDP'; Port = 5162;  Test = $true; Device = $true }
)
$RetiredFirewallRules = @('Orbit - Zabbix agents on other networks (TCP 10051)')
$DeviceSources = if ($FirewallSources) { @($FirewallSources | ForEach-Object { "$_" -split '[,;\s]+' } | Where-Object { $_ }) } else { $PrivateRanges }
if ($NoTestPorts) { $FirewallPorts = @($FirewallPorts | Where-Object { -not $_.Test }) }

# ------------------------------------------------------------------ logging / helpers
$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($DryRun) {
    $LogDir = $env:TEMP
    $LogFile = Join-Path $LogDir 'orbit-host-setup-dryrun.log'
} else {
    $LogDir = Join-Path $env:ProgramData 'Orbit'
    $LogFile = Join-Path $LogDir 'host-setup.log'
    if ($IsAdmin -and -not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
}

$script:Checks  = New-Object System.Collections.Generic.List[object]
$script:Changes = New-Object System.Collections.Generic.List[string]

function Add-Check([string]$Name, [ValidateSet('OK', 'WARN', 'FAIL', 'INFO')][string]$Status, [string]$Detail) {
    $script:Checks.Add([pscustomobject]@{ Check = $Name; Status = $Status; Detail = $Detail })
    $color = @{ OK = 'Green'; WARN = 'Yellow'; FAIL = 'Red'; INFO = 'Gray' }[$Status]
    Write-Host ('  [{0,-4}] {1}: {2}' -f $Status, $Name, $Detail) -ForegroundColor $color
}

function Invoke-Step([string]$What, [scriptblock]$Do) {
    if ($DryRun) {
        Write-Host "  [DRY-RUN] would: $What" -ForegroundColor Cyan
        $script:Changes.Add("(dry-run) $What")
        return
    }
    Write-Host "  -> $What"
    & $Do
    $script:Changes.Add($What)
}

function Write-Section([string]$Title) { Write-Host ''; Write-Host "== $Title ==" -ForegroundColor White }

function Set-OrbitFirewallRules {
    # Step b: one inbound allow rule per forwarded port (Domain, Private, Public: Ethernet 2 is on Public).
    # Rules of earlier versions that must go: PCs on other networks reach Zabbix through the outside door's tunnel now
    # (request 71), so 10051 is no longer open to any address.
    foreach ($n in $RetiredFirewallRules) {
        if (Get-NetFirewallRule -DisplayName $n -ErrorAction SilentlyContinue) {
            Invoke-Step "Remove old rule '$n'" { Get-NetFirewallRule -DisplayName $n -ErrorAction SilentlyContinue | Remove-NetFirewallRule }
        }
    }
    foreach ($fp in $FirewallPorts) {
        $n = $fp.Name
        $from = if ($fp.ContainsKey('Outside') -and $fp.Outside) { @('Any') } elseif ($fp.Device) { $DeviceSources } else { $PrivateRanges }
        Invoke-Step "Rule '$n' ($($fp.Proto) $($fp.Port) from $($from -join ','))" {
            Get-NetFirewallRule -DisplayName $n -ErrorAction SilentlyContinue | Remove-NetFirewallRule
            New-NetFirewallRule -DisplayName $n -Group $FwGroup -Direction Inbound -Action Allow -Enabled True `
                -Protocol $fp.Proto -LocalPort $fp.Port -RemoteAddress $from -Profile Domain, Private, Public `
                -Description 'Orbit: port forwarded by VirtualBox NAT into the Orbit VM. Created by Setup-OrbitHost.ps1.' | Out-Null
        }
    }
}

function Get-VBoxInstall {
    try {
        $k = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Oracle\VirtualBox' -ErrorAction Stop
        return [pscustomobject]@{ Version = [string]$k.Version; InstallDir = [string]$k.InstallDir }
    } catch { return $null }
}

function Get-VBoxDir {
    $vi = Get-VBoxInstall
    if ($vi -and $vi.InstallDir) { return $vi.InstallDir }
    return (Join-Path $env:ProgramFiles 'Oracle\VirtualBox\')
}

function Test-VCRuntime {
    foreach ($p in @('HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\X64', 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\X64')) {
        try {
            $k = Get-ItemProperty -Path $p -ErrorAction Stop
            if ($k.Installed -eq 1 -and [int]$k.Major -ge 14 -and ([int]$k.Major -gt 14 -or [int]$k.Minor -ge 20)) {
                return ('{0}.{1}.{2}' -f $k.Major, $k.Minor, $k.Bld)
            }
        } catch { }
    }
    return $null
}

function Test-FileHashAndSignature([string]$Path, [string]$ExpectedSha256, [string]$SignerLike) {
    $r = [ordered]@{ HashOk = $false; SigOk = $false; Detail = '' }
    $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    if ($ExpectedSha256) {
        $r.HashOk = ($actual -ieq $ExpectedSha256.Trim())
        if (-not $r.HashOk) { $r.Detail = "SHA256 mismatch (file: $actual)" }
    }
    $sig = Get-AuthenticodeSignature -LiteralPath $Path
    $subject = ''
    if ($sig.SignerCertificate) { $subject = $sig.SignerCertificate.Subject }
    $r.SigOk = ($sig.Status -eq 'Valid' -and $subject -like $SignerLike)
    if (-not $r.SigOk) { $r.Detail = ($r.Detail + " signature: $($sig.Status) $subject").Trim() }
    return [pscustomobject]$r
}

function Get-PortOwner([string]$Proto, [int]$Port) {
    try {
        if ($Proto -eq 'TCP') {
            $c = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop)
        } else {
            $c = @(Get-NetUDPEndpoint -LocalPort $Port -ErrorAction Stop)
        }
    } catch { return $null }
    if ($c.Count -eq 0) { return $null }
    $procId = $c[0].OwningProcess
    $pname = 'pid ' + $procId
    try { $pname = (Get-Process -Id $procId -ErrorAction Stop).ProcessName } catch { }
    if ($procId -eq 4) { $pname = 'System (http.sys / kernel)' }
    return $pname
}

function New-RandomPassword([int]$Length = 32) {
    $sets = @('ABCDEFGHJKLMNPQRSTUVWXYZ', 'abcdefghijkmnopqrstuvwxyz', '23456789', '!#%+-=?@_')
    $all = -join $sets
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $bytes = New-Object byte[] 4
    $chars = New-Object System.Collections.Generic.List[char]
    foreach ($s in $sets) { $rng.GetBytes($bytes); $chars.Add($s[[int]([BitConverter]::ToUInt32($bytes, 0) % [uint32]$s.Length)]) }
    while ($chars.Count -lt $Length) { $rng.GetBytes($bytes); $chars.Add($all[[int]([BitConverter]::ToUInt32($bytes, 0) % [uint32]$all.Length)]) }
    # Fisher-Yates shuffle
    for ($i = $chars.Count - 1; $i -gt 0; $i--) {
        $rng.GetBytes($bytes); $j = [int]([BitConverter]::ToUInt32($bytes, 0) % [uint32]($i + 1))
        $t = $chars[$i]; $chars[$i] = $chars[$j]; $chars[$j] = $t
    }
    return (-join $chars)
}

# LSA user rights (Log on as a batch job, deny interactive/RDP/network logon) without secedit.
$LsaSource = @'
using System;
using System.Runtime.InteropServices;
using System.Security.Principal;
namespace OrbitSetup {
  public static class LsaRights {
    [StructLayout(LayoutKind.Sequential)]
    struct LSA_UNICODE_STRING { public ushort Length; public ushort MaximumLength; public IntPtr Buffer; }
    [StructLayout(LayoutKind.Sequential)]
    struct LSA_OBJECT_ATTRIBUTES { public int Length; public IntPtr RootDirectory; public IntPtr ObjectName; public uint Attributes; public IntPtr SecurityDescriptor; public IntPtr SecurityQualityOfService; }
    [DllImport("advapi32.dll")] static extern uint LsaOpenPolicy(IntPtr SystemName, ref LSA_OBJECT_ATTRIBUTES Attr, uint Access, out IntPtr Handle);
    [DllImport("advapi32.dll")] static extern uint LsaAddAccountRights(IntPtr Handle, byte[] Sid, LSA_UNICODE_STRING[] Rights, uint Count);
    [DllImport("advapi32.dll")] static extern uint LsaRemoveAccountRights(IntPtr Handle, byte[] Sid, bool All, LSA_UNICODE_STRING[] Rights, uint Count);
    [DllImport("advapi32.dll")] static extern uint LsaClose(IntPtr Handle);
    [DllImport("advapi32.dll")] static extern int LsaNtStatusToWinError(uint Status);
    const uint POLICY_ALL_ACCESS = 0x000F0FFF;
    const uint STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034;
    static void Run(string sid, string right, bool add) {
      var attr = new LSA_OBJECT_ATTRIBUTES();
      IntPtr h;
      uint st = LsaOpenPolicy(IntPtr.Zero, ref attr, POLICY_ALL_ACCESS, out h);
      if (st != 0) throw new System.ComponentModel.Win32Exception(LsaNtStatusToWinError(st));
      var s = new SecurityIdentifier(sid);
      byte[] b = new byte[s.BinaryLength]; s.GetBinaryForm(b, 0);
      var u = new LSA_UNICODE_STRING[1];
      u[0].Buffer = Marshal.StringToHGlobalUni(right);
      u[0].Length = (ushort)(right.Length * 2);
      u[0].MaximumLength = (ushort)(right.Length * 2 + 2);
      try {
        st = add ? LsaAddAccountRights(h, b, u, 1) : LsaRemoveAccountRights(h, b, false, u, 1);
        if (st != 0 && !(st == STATUS_OBJECT_NAME_NOT_FOUND && !add))
          throw new System.ComponentModel.Win32Exception(LsaNtStatusToWinError(st));
      } finally { Marshal.FreeHGlobal(u[0].Buffer); LsaClose(h); }
    }
    public static void Add(string sid, string right) { Run(sid, right, true); }
    public static void Remove(string sid, string right) { Run(sid, right, false); }
  }
}
'@
$ServiceRightsGrant = @('SeBatchLogonRight')
$ServiceRightsDeny  = @('SeDenyInteractiveLogonRight', 'SeDenyRemoteInteractiveLogonRight', 'SeDenyNetworkLogonRight')

function Initialize-Lsa { if (-not ('OrbitSetup.LsaRights' -as [type])) { Add-Type -TypeDefinition $LsaSource -Language CSharp } }

function Get-TaskService { $s = New-Object -ComObject 'Schedule.Service'; $s.Connect(); return $s }

# ------------------------------------------------------------------ COM launch permission for orbitsvc
# VBoxManage talks to VirtualBox through COM (VBoxSDS service, then a per-user VBoxSVC). The VirtualBox
# AppIDs have no LaunchPermission of their own, so Windows uses the machine default: Administrators,
# INTERACTIVE and SYSTEM. A scheduled task that runs "whether the user is logged on or not" gets a BATCH
# logon token, which is NOT in INTERACTIVE, so VBoxManage fails with "Failed to create the VirtualBox
# object ... E_ACCESSDENIED". Fix: add an ACE for the service account (local launch + local activation;
# access for VBoxSDS) to the VirtualBox AppIDs. The existing/default entries are kept.
$VBoxAppIdSds = '{EC0E78E8-FA43-43E8-AC0A-02C784C4A4FA}'   # VirtualBox System Service Application (VBoxSDS)
$VBoxAppIdSvc = '{61FF179A-5F10-4077-81F4-060BEBA09DEC}'   # VirtualBox Application (VBoxSVC)
$ComDefaultLaunchSddl = 'O:BAG:BAD:(A;;CCDCLCSWRP;;;BA)(A;;CCDCLCSWRP;;;IU)(A;;CCDCLCSWRP;;;SY)'
$ComDefaultAccessSddl = 'O:BAG:BAD:(A;;CCDCLC;;;PS)(A;;CCDCLC;;;SY)(A;;CCDCLC;;;BA)(A;;CCDCLC;;;IU)'
# COM rights: 1 = execute, 2 = execute/launch local, 4 = remote, 8 = activate local, 16 = activate remote.
$ComLaunchMask = 1 + 2 + 8
$ComAccessMask = 1 + 2

function Get-ComSd([string]$AppId, [string]$ValueName, [string]$FallbackSddl) {
    $key = "HKLM:\SOFTWARE\Classes\AppID\$AppId"
    $raw = (Get-ItemProperty -Path $key -Name $ValueName -ErrorAction SilentlyContinue)
    if ($raw -and $raw.$ValueName) { return (New-Object System.Security.AccessControl.RawSecurityDescriptor(([byte[]]$raw.$ValueName), 0)) }
    $defName = @{ LaunchPermission = 'DefaultLaunchPermission'; AccessPermission = 'DefaultAccessPermission' }[$ValueName]
    $def = (Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Ole' -Name $defName -ErrorAction SilentlyContinue)
    if ($def -and $def.$defName) { return (New-Object System.Security.AccessControl.RawSecurityDescriptor(([byte[]]$def.$defName), 0)) }
    return (New-Object System.Security.AccessControl.RawSecurityDescriptor($FallbackSddl))
}

function Set-ComAce([string]$AppId, [string]$ValueName, [string]$FallbackSddl, [string]$Sid, [int]$Mask, [switch]$Remove) {
    $key = "HKLM:\SOFTWARE\Classes\AppID\$AppId"
    if (-not (Test-Path -LiteralPath $key)) { throw "COM AppID $AppId not found. Is VirtualBox installed?" }
    $sd = Get-ComSd -AppId $AppId -ValueName $ValueName -FallbackSddl $FallbackSddl
    $sidObj = New-Object System.Security.Principal.SecurityIdentifier($Sid)
    for ($i = $sd.DiscretionaryAcl.Count - 1; $i -ge 0; $i--) {
        $ace = $sd.DiscretionaryAcl[$i]
        if ($ace -is [System.Security.AccessControl.CommonAce] -and $ace.SecurityIdentifier -eq $sidObj) { $sd.DiscretionaryAcl.RemoveAce($i) }
    }
    if (-not $Remove) {
        $newAce = New-Object System.Security.AccessControl.CommonAce([System.Security.AccessControl.AceFlags]::None,
            [System.Security.AccessControl.AceQualifier]::AccessAllowed, $Mask, $sidObj, $false, $null)
        $sd.DiscretionaryAcl.InsertAce($sd.DiscretionaryAcl.Count, $newAce)
    }
    $bytes = New-Object byte[] $sd.BinaryLength
    $sd.GetBinaryForm($bytes, 0)
    New-ItemProperty -Path $key -Name $ValueName -Value $bytes -PropertyType Binary -Force | Out-Null
    return $sd.GetSddlForm([System.Security.AccessControl.AccessControlSections]::Access)
}

function Set-OrbitComPermission([string]$Sid, [switch]$Remove) {
    $r1 = Set-ComAce -AppId $VBoxAppIdSds -ValueName 'LaunchPermission' -FallbackSddl $ComDefaultLaunchSddl -Sid $Sid -Mask $ComLaunchMask -Remove:$Remove
    $r2 = Set-ComAce -AppId $VBoxAppIdSds -ValueName 'AccessPermission' -FallbackSddl $ComDefaultAccessSddl -Sid $Sid -Mask $ComAccessMask -Remove:$Remove
    $r3 = Set-ComAce -AppId $VBoxAppIdSvc -ValueName 'LaunchPermission' -FallbackSddl $ComDefaultLaunchSddl -Sid $Sid -Mask $ComLaunchMask -Remove:$Remove
    Write-Host "     VBoxSDS launch: $r1"
    Write-Host "     VBoxSDS access: $r2"
    Write-Host "     VBoxSVC launch: $r3"
}

function Get-VBoxProcessesRunning {
    return @(Get-Process -Name 'VBoxHeadless', 'VirtualBoxVM' -ErrorAction SilentlyContinue)
}

# ================================================================== START
if (-not $DryRun -and -not $IsAdmin) {
    Write-Host 'This script must run in an elevated (Run as administrator) PowerShell. Use -DryRun to preview as a normal user.' -ForegroundColor Red
    exit 1
}
$transcriptOn = $false
try { Start-Transcript -Path $LogFile -Append | Out-Null; $transcriptOn = $true } catch { Write-Host "(transcript not started: $($_.Exception.Message))" }

$script:exitCode = 0

function Invoke-Main {
    Write-Host ''
    Write-Host "Orbit host setup v$ScriptVersion  |  $(Get-Date -Format 'yyyy-MM-dd HH:mm')  |  $env:COMPUTERNAME  |  run by $env:USERNAME" -ForegroundColor White
    if ($DryRun) { Write-Host 'DRY-RUN: nothing will be changed.' -ForegroundColor Cyan }

    $opAccount  = "$env:COMPUTERNAME\$OperatorUser"
    $svcAccount = "$env:COMPUTERNAME\$ServiceUser"

    # ============================================================== COM PERMISSION ONLY
    if ($ComPermissionOnly) {
        Write-Section "c2. VirtualBox COM launch permission for $ServiceUser (only this step)"
        $u = Get-LocalUser -Name $ServiceUser -ErrorAction SilentlyContinue
        if (-not $u) { throw "Local user $ServiceUser not found. Run the full setup first." }
        $svcSid = $u.SID.Value
        Invoke-Step "Grant $ServiceUser local launch/activation (and VBoxSDS access) on the VirtualBox COM AppIDs" {
            Set-OrbitComPermission -Sid $svcSid
        }
        Invoke-Step "Copy $($ControlScripts -join ' + ') to $VmRoot\bin" {
            foreach ($f in $ControlScripts) {
                Copy-Item -LiteralPath (Join-Path $PSScriptRoot $f) -Destination (Join-Path $VmRoot "bin\$f") -Force
            }
        }
        if (@(Get-VBoxProcessesRunning).Count -eq 0) {
            Invoke-Step 'Restart the VBoxSDS service if it is running (so it reads the new access list now)' {
                $svc = Get-Service -Name 'VBoxSDS' -ErrorAction SilentlyContinue
                if ($svc -and $svc.Status -eq 'Running') { Stop-Service -Name 'VBoxSDS' -Force }
            }
        } else {
            Add-Check 'VBoxSDS' 'INFO' 'A VM is running, so VBoxSDS was not restarted. It reads the new access list when it next starts (after all VMs stop).'
        }
        Write-Section 'Done'
        Write-Host "Check as $OperatorUser (no admin):  infra\host\Invoke-OrbitVMControl.ps1 -Action status"
        return
    }

    # ============================================================== FIREWALL ONLY
    if ($FirewallOnly) {
        Write-Section 'b. Windows Firewall inbound rules (only this step)'
        Set-OrbitFirewallRules
        Invoke-Step "Copy $($ControlScripts -join ' + ') to $VmRoot\bin" {
            foreach ($f in $ControlScripts) {
                Copy-Item -LiteralPath (Join-Path $PSScriptRoot $f) -Destination (Join-Path $VmRoot "bin\$f") -Force
            }
        }
        Write-Section 'Done'
        Write-Host "Then as $OperatorUser (no admin):  infra\host\Invoke-OrbitVMControl.ps1 -Action addports -Name orbit-test -PortSet Main"
        return
    }

    # ============================================================== UNINSTALL
    if ($Uninstall) {
        Write-Section 'Uninstall (reverse steps b-e)'
        $running = Get-VBoxProcessesRunning
        if ($running.Count -gt 0 -and -not $Force) {
            throw 'A VirtualBox VM is running. Stop it first (Invoke-OrbitVMControl.ps1 -Action stop -Name ...) or use -Force.'
        }
        # Tasks
        try {
            $ts = Get-TaskService
            $folder = $null
            try { $folder = $ts.GetFolder($TaskFolder.TrimEnd('\')) } catch { $folder = $null }
            if ($folder) {
                foreach ($t in @($folder.GetTasks(1))) {
                    $tn = $t.Name
                    Invoke-Step "Remove scheduled task $TaskFolder$tn" { $folder.DeleteTask($tn, 0) }
                }
                Invoke-Step "Remove task folder $TaskFolder" { $ts.GetFolder('\').DeleteFolder('Orbit', 0) }
            } else { Add-Check 'Tasks' 'INFO' 'No \Orbit\ task folder.' }
        } catch { Add-Check 'Tasks' 'WARN' $_.Exception.Message }
        # Firewall
        $rules = @(Get-NetFirewallRule -Group $FwGroup -ErrorAction SilentlyContinue)
        if ($rules.Count -gt 0) { Invoke-Step "Remove $($rules.Count) firewall rules in group '$FwGroup'" { $rules | Remove-NetFirewallRule } }
        # Service account
        $u = Get-LocalUser -Name $ServiceUser -ErrorAction SilentlyContinue
        if ($u) {
            $sid = $u.SID.Value
            Invoke-Step "Remove $ServiceUser from the VirtualBox COM AppID permissions" {
                try { Set-OrbitComPermission -Sid $sid -Remove } catch { Write-Host "     (skipped: $($_.Exception.Message))" }
            }
            Invoke-Step "Remove user rights of $ServiceUser" {
                Initialize-Lsa
                foreach ($r in ($ServiceRightsGrant + $ServiceRightsDeny)) { [OrbitSetup.LsaRights]::Remove($sid, $r) }
            }
            Invoke-Step "Delete local user $ServiceUser" { Remove-LocalUser -Name $ServiceUser }
            Invoke-Step "Delete the profile of $ServiceUser (if any)" {
                Get-CimInstance -ClassName Win32_UserProfile | Where-Object { $_.SID -eq $sid } | Remove-CimInstance
            }
        }
        if (Get-LocalUser -Name $OperatorUser -ErrorAction SilentlyContinue) {
            Invoke-Step "Remove 'Log on as a batch job' from $OperatorUser" {
                Initialize-Lsa
                [OrbitSetup.LsaRights]::Remove((Get-LocalUser -Name $OperatorUser).SID.Value, 'SeBatchLogonRight')
            }
        }
        # Power throttling
        $vdir = Get-VBoxDir
        foreach ($exe in @('VBoxHeadless.exe', 'VBoxSVC.exe', 'VirtualBoxVM.exe')) {
            $p = Join-Path $vdir $exe
            Invoke-Step "Reset power throttling for $p" { & powercfg.exe /powerthrottling reset /path "$p" | Out-Null }
        }
        # VM folder
        if ($RemoveVmFolder) {
            if (Test-Path -LiteralPath $VmRoot) { Invoke-Step "DELETE $VmRoot and everything in it (VM disks, backups)" { Remove-Item -LiteralPath $VmRoot -Recurse -Force } }
        } else {
            Add-Check 'VM folder' 'INFO' "$VmRoot kept (VM disks and backups). Use -RemoveVmFolder to delete it."
        }
        # VirtualBox
        if ($UninstallVirtualBox) {
            $keys = @(Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall' -ErrorAction SilentlyContinue |
                ForEach-Object { Get-ItemProperty $_.PSPath } |
                Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -like 'Oracle*VirtualBox*' })
            foreach ($k in $keys) {
                $code = $k.PSChildName
                Invoke-Step "Uninstall $($k.DisplayName) ($code)" {
                    $p = Start-Process msiexec.exe -ArgumentList "/x $code /qn /norestart /L*v `"$LogDir\virtualbox-uninstall.log`"" -Wait -PassThru
                    if (@(0, 3010, 1605) -notcontains $p.ExitCode) { throw "msiexec /x exit code $($p.ExitCode)" }
                }
            }
        }
        Write-Section 'Done'
        $script:Changes | ForEach-Object { Write-Host "  - $_" }
        return
    }

    # ============================================================== PRE-FLIGHT
    Write-Section 'Pre-flight checks'

    if ($IsAdmin) { Add-Check 'Administrator' 'OK' 'Running elevated.' }
    else { Add-Check 'Administrator' 'WARN' 'Not elevated (fine for -DryRun; the real run needs admin).' }

    $cs = Get-CimInstance -ClassName Win32_ComputerSystem
    if ($cs.HypervisorPresent) {
        Add-Check 'Hypervisor' 'FAIL' 'A Windows hypervisor is running (Hyper-V/VBS/WSL2). Orbit decided NOT to use Hyper-V; VirtualBox would run slowly on top of it. Investigate before continuing.'
    } else { Add-Check 'Hypervisor' 'OK' 'No Windows hypervisor running (Hyper-V is off).' }

    try {
        $hv = Get-WindowsFeature -Name 'Hyper-V' -ErrorAction Stop
        if ($hv.Installed) { Add-Check 'Hyper-V role' 'FAIL' 'The Hyper-V role is installed. Do not continue.' }
        else { Add-Check 'Hyper-V role' 'OK' 'Not installed.' }
    } catch { Add-Check 'Hyper-V role' 'INFO' "Could not query Windows features ($($_.Exception.Message))." }

    try {
        $dg = Get-CimInstance -Namespace 'root\Microsoft\Windows\DeviceGuard' -ClassName Win32_DeviceGuard -ErrorAction Stop
        if ($dg.VirtualizationBasedSecurityStatus -eq 2) { Add-Check 'VBS / Memory integrity' 'FAIL' 'Virtualization-based security is running (uses the hypervisor).' }
        else { Add-Check 'VBS / Memory integrity' 'OK' 'Not running.' }
    } catch { Add-Check 'VBS / Memory integrity' 'INFO' 'Could not query Device Guard status.' }

    $cpu = @(Get-CimInstance -ClassName Win32_Processor)[0]
    if ($cpu.VirtualizationFirmwareEnabled -and $cpu.VMMonitorModeExtensions) {
        Add-Check 'VT-x' 'OK' "$($cpu.Name.Trim()): VT-x enabled in firmware."
    } elseif ($cs.HypervisorPresent) {
        Add-Check 'VT-x' 'INFO' 'Hidden because a hypervisor is running.'
    } else {
        Add-Check 'VT-x' 'FAIL' 'VT-x is not available. VirtualBox cannot run 64-bit VMs. (No BIOS changes are allowed; stop here.)'
    }

    $os = Get-CimInstance -ClassName Win32_OperatingSystem
    $freeRamGB = [math]::Round($os.FreePhysicalMemory / 1MB, 1)
    $totalRamGB = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
    if ($freeRamGB -ge $MinFreeRamGB) { Add-Check 'Free RAM' 'OK' "$freeRamGB GB free of $totalRamGB GB (need >= $MinFreeRamGB GB)." }
    else { Add-Check 'Free RAM' 'WARN' "$freeRamGB GB free of $totalRamGB GB (want >= $MinFreeRamGB GB; the VM takes 8-10 GB fixed)." }

    $drive = (Split-Path -Qualifier $VmRoot)
    $ld = Get-CimInstance -ClassName Win32_LogicalDisk -Filter "DeviceID='$drive'" -ErrorAction SilentlyContinue
    if (-not $ld) { Add-Check "Drive $drive" 'FAIL' "Drive $drive not found." }
    else {
        $freeGB = [math]::Round($ld.FreeSpace / 1GB, 1)
        if ($freeGB -ge $MinFreeDiskGB) { Add-Check "Drive $drive" 'OK' "$freeGB GB free (need >= $MinFreeDiskGB GB)." }
        else { Add-Check "Drive $drive" 'WARN' "$freeGB GB free (want >= $MinFreeDiskGB GB for VM disk + backups)." }
    }

    $op = Get-LocalUser -Name $OperatorUser -ErrorAction SilentlyContinue
    if ($op) { Add-Check 'Operator user' 'OK' "$opAccount exists." } else { Add-Check 'Operator user' 'FAIL' "Local user '$OperatorUser' not found." }

    $svcUser = Get-LocalUser -Name $ServiceUser -ErrorAction SilentlyContinue
    if ($svcUser) { Add-Check 'Service account' 'INFO' "$svcAccount exists (password will be reset, tasks re-registered)." }
    else { Add-Check 'Service account' 'INFO' "$svcAccount will be created." }

    $seenPorts = @{}
    foreach ($fp in $FirewallPorts) {
        $pk = "$($fp.Proto)/$($fp.Port)"
        if ($seenPorts.ContainsKey($pk)) { continue }   # 10051 has two rules (office, other networks): one check
        $seenPorts[$pk] = $true
        $owner = Get-PortOwner -Proto $fp.Proto -Port $fp.Port
        if (-not $owner) { Add-Check "Port $($fp.Proto) $($fp.Port)" 'OK' 'Free on the host.' }
        elseif ($owner -like 'VBox*' -or $owner -like 'VirtualBox*') { Add-Check "Port $($fp.Proto) $($fp.Port)" 'OK' "Already used by $owner (an Orbit VM is running)." }
        else { Add-Check "Port $($fp.Proto) $($fp.Port)" 'WARN' "In use by $owner. VirtualBox cannot forward this port until that stops." }
    }

    $blockRules = @()
    try {
        $blockRules = @(Get-NetFirewallApplicationFilter -ErrorAction Stop |
            Where-Object { $_.Program -match 'VirtualBox|VBoxHeadless' } |
            Get-NetFirewallRule | Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' -and $_.Enabled -eq 'True' })
    } catch { }
    if ($blockRules.Count -gt 0) {
        Add-Check 'Firewall block rules' 'WARN' ("Inbound BLOCK rules exist for VirtualBox programs (they beat allow rules): " + (($blockRules | ForEach-Object { $_.DisplayName }) -join '; ') + '. Disable them.')
    } else { Add-Check 'Firewall block rules' 'OK' 'No inbound block rules for VirtualBox programs.' }

    $pending = (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') -or
               (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired')
    if ($pending) { Add-Check 'Pending reboot' 'WARN' 'Windows already wants a reboot (Windows Update). Not caused by Orbit; plan it after office hours.' }
    else { Add-Check 'Pending reboot' 'OK' 'None.' }

    $vbox = Get-VBoxInstall
    $installVBox = $false
    if ($vbox) {
        Add-Check 'VirtualBox' 'OK' "Already installed: $($vbox.Version) in $($vbox.InstallDir). Install step skipped."
        if ([version]($vbox.Version -replace '[^\d\.].*$', '') -lt [version]'7.1.0') { Add-Check 'VirtualBox version' 'WARN' 'Orbit scripts need 7.1 or later. Upgrade after office hours with the VM stopped.' }
    } elseif ($SkipVirtualBox) {
        Add-Check 'VirtualBox' 'WARN' 'Not installed and -SkipVirtualBox given.'
    } else {
        $installVBox = $true
        if (-not $VirtualBoxInstaller -or -not (Test-Path -LiteralPath $VirtualBoxInstaller)) {
            Add-Check 'VirtualBox installer' 'FAIL' 'Pass -VirtualBoxInstaller <path to VirtualBox-7.x-Win.exe>.'
        } elseif (-not $VirtualBoxSha256) {
            Add-Check 'VirtualBox installer' 'FAIL' 'Pass -VirtualBoxSha256 <hash from download.virtualbox.org/virtualbox/<ver>/SHA256SUMS>.'
        } else {
            $hs = Test-FileHashAndSignature -Path $VirtualBoxInstaller -ExpectedSha256 $VirtualBoxSha256 -SignerLike '*Oracle*'
            if ($hs.HashOk -and $hs.SigOk) { Add-Check 'VirtualBox installer' 'OK' 'SHA256 matches and Oracle signature is valid.' }
            else { Add-Check 'VirtualBox installer' 'FAIL' $hs.Detail }
        }
    }
    $existingNetDrivers = @(Get-Service -Name 'VBoxNetLwf', 'VBoxNetAdp', 'VBoxNetAdp6' -ErrorAction SilentlyContinue)
    if ($existingNetDrivers.Count -gt 0) {
        Add-Check 'VirtualBox network drivers' 'WARN' ('Found: ' + (($existingNetDrivers | ForEach-Object { $_.Name }) -join ', ') + '. Someone installed VirtualBox WITH network drivers. Orbit does not need them.')
    }

    $installVC = $false
    $vc = Test-VCRuntime
    if ($vc) { Add-Check 'VC++ x64 runtime' 'OK' "Installed ($vc)." }
    elseif (-not $installVBox) { Add-Check 'VC++ x64 runtime' 'INFO' 'Not detected (only needed to install VirtualBox).' }
    elseif ($VCRedistInstaller -and (Test-Path -LiteralPath $VCRedistInstaller)) {
        $hs = Test-FileHashAndSignature -Path $VCRedistInstaller -ExpectedSha256 $VCRedistSha256 -SignerLike '*Microsoft*'
        $ok = $hs.SigOk -and (($VCRedistSha256 -and $hs.HashOk) -or -not $VCRedistSha256)
        if ($ok) { Add-Check 'VC++ x64 runtime' 'OK' 'Missing; will install from -VCRedistInstaller (signature valid).'; $installVC = $true }
        else { Add-Check 'VC++ x64 runtime' 'FAIL' ('vc_redist check failed: ' + $hs.Detail) }
    } else {
        Add-Check 'VC++ x64 runtime' 'FAIL' 'Missing. VirtualBox 7.x needs it. Pass -VCRedistInstaller <path to vc_redist.x64.exe> (https://aka.ms/vs/17/release/vc_redist.x64.exe).'
    }

    $fails = @($script:Checks | Where-Object { $_.Status -eq 'FAIL' })
    $warns = @($script:Checks | Where-Object { $_.Status -eq 'WARN' -and $_.Check -ne 'Administrator' })
    if ($fails.Count -gt 0) {
        Write-Host ''
        Write-Host "Pre-flight FAILED ($($fails.Count)). Nothing was changed." -ForegroundColor Red
        if (-not $DryRun) { $script:exitCode = 1; return }
        Write-Host '(Dry-run continues to show the planned steps.)' -ForegroundColor Cyan
    } elseif ($warns.Count -gt 0 -and -not $Force -and -not $DryRun) {
        Write-Host ''
        Write-Host "Pre-flight has $($warns.Count) warning(s). Read them; re-run with -Force to continue anyway. Nothing was changed." -ForegroundColor Yellow
        $script:exitCode = 1
        return
    }

    # ============================================================== a. VirtualBox
    Write-Section 'a. VirtualBox (core application only, no network/USB drivers)'
    if ($installVC) {
        Invoke-Step "Install VC++ x64 runtime: $VCRedistInstaller /install /quiet /norestart" {
            $p = Start-Process -FilePath $VCRedistInstaller -ArgumentList '/install /quiet /norestart' -Wait -PassThru
            if (@(0, 1638, 3010) -notcontains $p.ExitCode) { throw "vc_redist exit code $($p.ExitCode)" }
            if ($p.ExitCode -eq 3010) { Write-Host '     (vc_redist says a reboot is recommended; not needed now. Reboot after office hours.)' -ForegroundColor Yellow }
        }
    }
    if ($installVBox) {
        $extractDir = Join-Path $env:TEMP ('orbit-vbox-' + [guid]::NewGuid().ToString('N'))
        $msiLog = Join-Path $LogDir 'virtualbox-msi.log'
        $msiProps = 'ADDLOCAL=VBoxApplication VBOX_INSTALLDESKTOPSHORTCUT=0 VBOX_INSTALLQUICKLAUNCHSHORTCUT=0 VBOX_REGISTERFILEEXTENSIONS=0 VBOX_START=0'
        Invoke-Step "Extract the MSI from $VirtualBoxInstaller and run: msiexec /i <msi> /qn /norestart $msiProps" {
            New-Item -ItemType Directory -Path $extractDir -Force | Out-Null
            $p = Start-Process -FilePath $VirtualBoxInstaller -ArgumentList @('--extract', '--path', "`"$extractDir`"", '--silent') -Wait -PassThru
            if ($p.ExitCode -ne 0) { throw "Extract failed (exit $($p.ExitCode))." }
            $msis = @(Get-ChildItem -LiteralPath $extractDir -Filter '*.msi' -Recurse | Where-Object { $_.Name -notmatch 'x86' } | Sort-Object Length -Descending)
            if ($msis.Count -eq 0) { throw "No MSI found in $extractDir." }
            $msi = $msis[0].FullName
            Write-Host "     MSI: $msi"
            $p = Start-Process -FilePath msiexec.exe -ArgumentList "/i `"$msi`" /qn /norestart /L*v `"$msiLog`" $msiProps" -Wait -PassThru
            if ($p.ExitCode -eq 3010) {
                Write-Host '     msiexec returned 3010 (reboot suggested). VirtualBox works now; reboot only after office hours.' -ForegroundColor Yellow
            } elseif ($p.ExitCode -ne 0) { throw "msiexec failed (exit $($p.ExitCode)). See $msiLog" }
            Remove-Item -LiteralPath $extractDir -Recurse -Force -ErrorAction SilentlyContinue
            $nd = @(Get-Service -Name 'VBoxNetLwf', 'VBoxNetAdp', 'VBoxNetAdp6' -ErrorAction SilentlyContinue)
            if ($nd.Count -gt 0) { Write-Host '     WARNING: VirtualBox network driver services exist. Check the MSI log.' -ForegroundColor Yellow }
            else { Write-Host '     Verified: no VirtualBox network drivers installed.' -ForegroundColor Green }
        }
    }

    # ============================================================== e. VM folder (before tasks: tasks point into it)
    Write-Section "e. VM folder $VmRoot"
    $subDirs = @('bin', 'control', 'control\requests', 'control\results', 'VMs', 'vbox-home', 'iso', 'export', 'backups', 'logs', 'secrets')
    Invoke-Step "Create $VmRoot and sub-folders: $($subDirs -join ', ')" {
        foreach ($d in (@('') + $subDirs)) {
            $p = Join-Path $VmRoot $d
            if (-not (Test-Path -LiteralPath $p)) { New-Item -ItemType Directory -Path $p -Force | Out-Null }
        }
    }
    Invoke-Step "Set ACL on $VmRoot : Administrators+SYSTEM Full, $OperatorUser Modify, $ServiceUser Modify (inherited)" {
        # The service account must exist before its ACE can be added; it is created in step c if missing.
        if (-not (Get-LocalUser -Name $ServiceUser -ErrorAction SilentlyContinue)) {
            New-LocalUser -Name $ServiceUser -NoPassword -Description 'Orbit: runs the Orbit VM. No interactive logon.' | Out-Null
            Disable-LocalUser -Name $ServiceUser   # enabled with a password in step c
        }
        $inh = [System.Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
        $none = [System.Security.AccessControl.PropagationFlags]::None
        $acl = New-Object System.Security.AccessControl.DirectorySecurity
        $acl.SetAccessRuleProtection($true, $false)
        $ids = @(
            @($SidAdmins, 'FullControl'),
            @($SidSystem, 'FullControl'),
            @((New-Object System.Security.Principal.NTAccount($opAccount)).Translate([System.Security.Principal.SecurityIdentifier]), 'Modify'),
            @((New-Object System.Security.Principal.NTAccount($svcAccount)).Translate([System.Security.Principal.SecurityIdentifier]), 'Modify')
        )
        foreach ($pair in $ids) {
            $acl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($pair[0], $pair[1], $inh, $none, 'Allow')))
        }
        Set-Acl -LiteralPath $VmRoot -AclObject $acl
    }
    Invoke-Step "Copy $($ControlScripts -join ' + ') to $VmRoot\bin" {
        foreach ($f in $ControlScripts) {
            $src = Join-Path $PSScriptRoot $f
            if (-not (Test-Path -LiteralPath $src)) { throw "Missing $src (run this script from infra\host of the Orbit repo)." }
            Copy-Item -LiteralPath $src -Destination (Join-Path $VmRoot "bin\$f") -Force
        }
    }
    Invoke-Step "Write $VmRoot\control\host-setup.json" {
        $info = [ordered]@{ scriptVersion = $ScriptVersion; setupAt = (Get-Date -Format s); setupBy = $env:USERNAME
                            operatorUser = $OperatorUser; serviceUser = $ServiceUser; vmRoot = $VmRoot; taskFolder = $TaskFolder }
        ($info | ConvertTo-Json) | Set-Content -LiteralPath (Join-Path $VmRoot 'control\host-setup.json') -Encoding UTF8
    }

    # ============================================================== b. Firewall
    Write-Section 'b. Windows Firewall inbound rules (Domain, Private, Public; private source IPs, except the other-networks rules)'
    Set-OrbitFirewallRules

    # ============================================================== c. Service account + tasks
    Write-Section "c. Service account '$ServiceUser' and scheduled tasks in $TaskFolder"
    $plain = $null
    Invoke-Step "Create/refresh local standard user $ServiceUser with a new random 32-char password (not stored anywhere)" {
        $script:plain = New-RandomPassword -Length 32
        $sec = ConvertTo-SecureString -String $script:plain -AsPlainText -Force
        $u = Get-LocalUser -Name $ServiceUser -ErrorAction SilentlyContinue
        if (-not $u) {
            New-LocalUser -Name $ServiceUser -Password $sec -PasswordNeverExpires -UserMayNotChangePassword -AccountNeverExpires `
                -Description 'Orbit: runs the Orbit VM. No interactive logon.' | Out-Null
        } else {
            Set-LocalUser -Name $ServiceUser -Password $sec -PasswordNeverExpires $true -UserMayChangePassword $false -AccountNeverExpires
            Enable-LocalUser -Name $ServiceUser
        }
        # A plain member of Users; never in Administrators or Remote Desktop Users.
        try { Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $ServiceUser -ErrorAction Stop } catch { }
        foreach ($g in @('S-1-5-32-544', 'S-1-5-32-555')) {
            try { Remove-LocalGroupMember -SID $g -Member $ServiceUser -ErrorAction Stop } catch { }
        }
    }
    Invoke-Step "Grant $ServiceUser 'Log on as a batch job'; deny local, RDP and network logon" {
        Initialize-Lsa
        $sid = (Get-LocalUser -Name $ServiceUser).SID.Value
        foreach ($r in $ServiceRightsGrant) { [OrbitSetup.LsaRights]::Add($sid, $r) }
        foreach ($r in $ServiceRightsDeny)  { [OrbitSetup.LsaRights]::Add($sid, $r) }
    }
    Invoke-Step "Grant $OperatorUser 'Log on as a batch job' (for the operator's own nightly 'Orbit backup pull' task)" {
        Initialize-Lsa
        $opSid = (New-Object System.Security.Principal.NTAccount($opAccount)).Translate([System.Security.Principal.SecurityIdentifier]).Value
        [OrbitSetup.LsaRights]::Add($opSid, 'SeBatchLogonRight')
    }

    $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $ctl = Join-Path $VmRoot 'bin\Orbit-VMControl.ps1'
    function New-CtlAction([string]$a) {
        New-ScheduledTaskAction -Execute $psExe -WorkingDirectory (Join-Path $VmRoot 'bin') `
            -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$ctl`" -Action $a"
    }

    Invoke-Step "Register task '${TaskFolder}Orbit VM autostart' (at startup + 2 min, runs as $ServiceUser, watchdog, normal priority)" {
        $trig = New-ScheduledTaskTrigger -AtStartup
        $trig.Delay = 'PT2M'
        $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -Priority 4
        Register-ScheduledTask -TaskPath $TaskFolder -TaskName 'Orbit VM autostart' -Action (New-CtlAction 'Watchdog') -Trigger $trig `
            -Settings $set -User $svcAccount -Password $script:plain -RunLevel Limited -Force `
            -Description 'Orbit: starts the Orbit VM headless at boot and restarts it if it stops (unless stopped on purpose).' | Out-Null
    }
    Invoke-Step "Register task '${TaskFolder}Orbit VM control' (on demand, runs as $ServiceUser)" {
        $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit (New-TimeSpan -Hours 3) -MultipleInstances Queue -Priority 4
        Register-ScheduledTask -TaskPath $TaskFolder -TaskName 'Orbit VM control' -Action (New-CtlAction 'Request') `
            -Settings $set -User $svcAccount -Password $script:plain -RunLevel Limited -Force `
            -Description 'Orbit: handles start/stop/status requests written by Invoke-OrbitVMControl.ps1.' | Out-Null
    }
    Invoke-Step "Register task '${TaskFolder}Orbit VM graceful stop' (System event 1074 = shutdown/restart started)" {
        $cls = Get-CimClass -ClassName MSFT_TaskEventTrigger -Namespace 'Root/Microsoft/Windows/TaskScheduler'
        $trig = New-CimInstance -CimClass $cls -ClientOnly
        $trig.Enabled = $true
        $trig.Subscription = '<QueryList><Query Id="0" Path="System"><Select Path="System">*[System[Provider[@Name=''User32''] and EventID=1074]]</Select></Query></QueryList>'
        $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew -Priority 4
        Register-ScheduledTask -TaskPath $TaskFolder -TaskName 'Orbit VM graceful stop' -Action (New-CtlAction 'Shutdown') -Trigger $trig `
            -Settings $set -User $svcAccount -Password $script:plain -RunLevel Limited -Force `
            -Description 'Orbit: best-effort ACPI shutdown / save state of the VM when Windows starts a shutdown or restart.' | Out-Null
    }
    Invoke-Step "c2. Grant $ServiceUser local launch/activation (and VBoxSDS access) on the VirtualBox COM AppIDs (batch logons are not INTERACTIVE)" {
        Set-OrbitComPermission -Sid (Get-LocalUser -Name $ServiceUser).SID.Value
    }
    Invoke-Step "Allow $OperatorUser to run (not edit) '${TaskFolder}Orbit VM control'" {
        $opSid = (New-Object System.Security.Principal.NTAccount($opAccount)).Translate([System.Security.Principal.SecurityIdentifier]).Value
        $ts = Get-TaskService
        $task = $ts.GetFolder($TaskFolder.TrimEnd('\')).GetTask('Orbit VM control')
        $sd = $task.GetSecurityDescriptor(4)   # DACL only
        $ace = "(A;;GRGX;;;$opSid)"
        if ($sd -notlike "*$opSid*") { $task.SetSecurityDescriptor($sd + $ace, 0) }
    }
    $script:plain = $null
    [GC]::Collect()

    # ============================================================== d. Power throttling
    Write-Section 'd. Power throttling off for VirtualBox processes (keeps the VM off the E-cores)'
    $vdir = Get-VBoxDir
    foreach ($exe in @('VBoxHeadless.exe', 'VBoxSVC.exe', 'VirtualBoxVM.exe')) {
        $p = Join-Path $vdir $exe
        Invoke-Step "powercfg /powerthrottling disable /path `"$p`"" {
            if (-not (Test-Path -LiteralPath $p)) { Write-Host "     (skipped, $p not found)"; return }
            & powercfg.exe /powerthrottling disable /path "$p" | Out-Null
            if ($LASTEXITCODE -ne 0) { Write-Host "     WARNING: powercfg exit $LASTEXITCODE" -ForegroundColor Yellow }
        }
    }

    # ============================================================== f. Summary
    Write-Section 'Summary'
    $script:Checks | Format-Table -AutoSize | Out-String -Width 220 | Write-Host
    Write-Host 'Changes:'
    $script:Changes | ForEach-Object { Write-Host "  - $_" }
    Write-Host ''
    Write-Host 'No reboot is needed. Logged-in users were not affected.' -ForegroundColor Green
    Write-Host "Next (operator '$OperatorUser', no admin): docs\setup\02-create-vm.md  ->  infra\host\New-OrbitVM.ps1"
    Write-Host "Check the operator can run the control task:  infra\host\Invoke-OrbitVMControl.ps1 -Action status"
    Write-Host "Log: $LogFile"
}

try {
    Invoke-Main
} catch {
    $script:exitCode = 2
    Write-Host ''
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Steps done before the error:" -ForegroundColor Yellow
    $script:Changes | ForEach-Object { Write-Host "  - $_" }
    Write-Host 'The script is safe to run again after fixing the cause.' -ForegroundColor Yellow
} finally {
    if ($transcriptOn) { try { Stop-Transcript | Out-Null } catch { } }
}
exit $script:exitCode
