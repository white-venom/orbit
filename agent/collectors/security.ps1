# security.ps1 - Zabbix key orbit.security (every 1h)
# Output: {antivirus:{name,enabled,up_to_date}|null,
#          windows_update:{pending_count,last_installed_at,reboot_required,scanned_at}|null,
#          bitlocker, local_admins, screen_lock, firewall (agent 0.2.4; shapes in docs/api-contract.md)}
# Feeds DeviceDetail.security (req 25). No part may fail the item: each one is read on its own and a denied or
# missing source gives "unknown" / null for that part only.
#
# Antivirus: root/SecurityCenter2 (workstations). Server SKUs have no SecurityCenter2, so it
# falls back to Microsoft Defender (Get-MpComputerStatus).
# Windows Update: the full "pending updates" search can take minutes and uses the network, so
# it never runs inside the Zabbix item. The scheduled task "Orbit\Orbit WU Scan" (SYSTEM, every
# 6 h, created by the installer) runs "security.ps1 -WuScan", which writes cache\wu.json.
# The normal run only reads that cache plus two fast local COM calls (last install date, reboot flag).

param([switch]$WuScan, [int]$WuScanTimeoutSeconds = 900)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$wuCache = Join-Path (Get-OrbitCacheDir) 'wu.json'

if ($WuScan) {
    # Slow path, run by the scheduled task only. Bounded by a background job + timeout.
    $job = Start-Job -ScriptBlock {
        $s = New-Object -ComObject Microsoft.Update.Session
        $searcher = $s.CreateUpdateSearcher()
        $r = $searcher.Search("IsInstalled=0 and IsHidden=0 and Type='Software'")
        $titles = @(); foreach ($u in $r.Updates) { $titles += [string]$u.Title }
        [pscustomobject]@{ count = [int]$r.Updates.Count; titles = $titles }
    }
    $res = $null; $err = $null
    if (Wait-Job -Job $job -Timeout $WuScanTimeoutSeconds) {
        try { $res = Receive-Job -Job $job -ErrorAction Stop } catch { $err = $_.Exception.Message }
    } else { $err = 'timeout' }
    Remove-Job -Job $job -Force -ErrorAction SilentlyContinue
    $obj = [ordered]@{
        scanned_at    = Get-OrbitNowIso
        pending_count = if ($res) { [int]$res.count } else { $null }
        titles        = if ($res) { @($res.titles | Select-Object -First 50) } else { @() }
        error         = $err
    }
    $tmp = $wuCache + '.tmp'
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $obj -Compress -Depth 4))
    # [NullString]::Value: a $null argument becomes "" and Replace fails (wu.json was never refreshed before 0.2.4).
    if (Test-Path -LiteralPath $wuCache) { [IO.File]::Replace($tmp, $wuCache, [NullString]::Value) } else { [IO.File]::Move($tmp, $wuCache) }
    Write-OrbitJson $obj
    return
}

# ---------- Antivirus ----------
$av = $null
try {
    $products = @(Get-OrbitCim -Namespace 'root/SecurityCenter2' -ClassName AntiVirusProduct -TimeoutSec 5)
    if ($products.Count -gt 0) {
        $list = foreach ($p in $products) {
            # productState: byte 2 (0x..10..) = real-time on; byte 1 (0x....10) = definitions out of date.
            $st = [int]$p.productState
            $on = ((($st -shr 8) -band 0xFF) -band 0x10) -ne 0
            $old = (($st -band 0xFF) -band 0x10) -ne 0
            [ordered]@{ name = [string]$p.displayName; enabled = $on; up_to_date = (-not $old) }
        }
        $pick = @($list | Where-Object { $_.enabled } | Select-Object -First 1)
        if ($pick.Count -eq 0) { $pick = @($list | Select-Object -First 1) }
        $av = $pick[0]
        $av.all = @($list)   # extra: every registered product (e.g. third-party AV + passive Defender)
    }
} catch { }

if ($null -eq $av) {
    try {
        $mp = Invoke-OrbitWmi -What 'Get-MpComputerStatus' -TimeoutSec 8 -Script { Get-MpComputerStatus -ErrorAction Stop } | Select-Object -First 1
        $age = $null; if ($mp.PSObject.Properties['AntivirusSignatureAge']) { $age = [int]$mp.AntivirusSignatureAge }
        $mode = $null; if ($mp.PSObject.Properties['AMRunningMode']) { $mode = [string]$mp.AMRunningMode }
        $av = [ordered]@{
            name       = 'Microsoft Defender Antivirus'
            enabled    = [bool]($mp.AntivirusEnabled -and $mp.RealTimeProtectionEnabled)
            up_to_date = if ($null -ne $age) { $age -le 3 } else { $null }
            signature_age_days = $age
            mode       = $mode
        }
    } catch { }
}

# ---------- Windows Update ----------
$wu = [ordered]@{ pending_count = $null; last_installed_at = $null; reboot_required = $null; scanned_at = $null }
$haveWu = $false
try {
    $au = New-Object -ComObject Microsoft.Update.AutoUpdate
    $d = $au.Results.LastInstallationSuccessDate
    if ($d) { $wu.last_installed_at = ConvertTo-OrbitIso ([datetime]::SpecifyKind([datetime]$d, 'Utc')); $haveWu = $true }
} catch { }
if (-not $wu.last_installed_at) {
    # Fallback 1: local Windows Update history (no network; newest successful install in the last 50 entries).
    try {
        $srch = (New-Object -ComObject Microsoft.Update.Session).CreateUpdateSearcher()
        $n = [int]$srch.GetTotalHistoryCount()
        if ($n -gt 0) {
            $best = $null
            foreach ($h in $srch.QueryHistory(0, [math]::Min($n, 50))) {
                if ([int]$h.Operation -eq 1 -and [int]$h.ResultCode -eq 2 -and $h.Date) {
                    $hd = [datetime]::SpecifyKind([datetime]$h.Date, 'Utc')   # WUA returns UTC
                    if ($null -eq $best -or $hd -gt $best) { $best = $hd }
                }
            }
            if ($best) { $wu.last_installed_at = ConvertTo-OrbitIso $best; $haveWu = $true }
        }
    } catch { }
}
if (-not $wu.last_installed_at) {
    # Fallback 2: newest hotfix date from Win32_QuickFixEngineering (InstalledOn is a M/d/yyyy string).
    try {
        $best = $null
        foreach ($q in @(Get-OrbitCim -ClassName Win32_QuickFixEngineering -TimeoutSec 5)) {
            $dt = [datetime]::MinValue
            if ($q.InstalledOn -and [datetime]::TryParse([string]$q.InstalledOn, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$dt)) {
                if ($null -eq $best -or $dt -gt $best) { $best = $dt }
            }
        }
        if ($best) { $wu.last_installed_at = ConvertTo-OrbitIso $best; $haveWu = $true }
    } catch { }
}
try { $si = New-Object -ComObject Microsoft.Update.SystemInfo; $wu.reboot_required = [bool]$si.RebootRequired; $haveWu = $true } catch { }
try {
    if (Test-Path -LiteralPath $wuCache) {
        $c = [IO.File]::ReadAllText($wuCache) | ConvertFrom-Json
        $wu.scanned_at = [string]$c.scanned_at
        if ($null -ne $c.pending_count) { $wu.pending_count = [int]$c.pending_count }
        $haveWu = $true
    }
} catch { }

# ---------- Disk encryption: BitLocker (agent 0.2.4) ----------
# root\cimv2\Security\MicrosoftVolumeEncryption Win32_EncryptableVolume, fixed volumes with a drive letter.
# Needs SYSTEM or admin: a normal user gets system_drive "unknown" with reason "access_denied". Windows without
# BitLocker (e.g. a Server without the BitLocker feature) has no such namespace: "off", reason "not_installed".
$blConversion = @{ 0 = 'Fully decrypted'; 1 = 'Fully encrypted'; 2 = 'Encrypting'; 3 = 'Decrypting'; 4 = 'Encryption paused'; 5 = 'Decryption paused' }
$blMethod = @{ 1 = 'AES 128 with diffuser'; 2 = 'AES 256 with diffuser'; 3 = 'AES 128'; 4 = 'AES 256'; 5 = 'Hardware encryption'; 6 = 'XTS-AES 128'; 7 = 'XTS-AES 256' }
$bitlocker = [ordered]@{ volumes = @(); system_drive = 'unknown'; reason = $null }
try {
    $vols = @(Get-OrbitCim -Namespace 'root/cimv2/Security/MicrosoftVolumeEncryption' -ClassName Win32_EncryptableVolume -TimeoutSec 5)
    $list = @(foreach ($v in $vols) {
        $letter = [string]$v.DriveLetter
        if (-not $letter) { continue }
        if ($v.PSObject.Properties['VolumeType'] -and $null -ne $v.VolumeType -and [int]$v.VolumeType -eq 2) { continue }   # removable
        $prot = 'unknown'
        if ($v.PSObject.Properties['ProtectionStatus'] -and $null -ne $v.ProtectionStatus) {
            $prot = switch ([int]$v.ProtectionStatus) { 0 { 'off' } 1 { 'on' } default { 'unknown' } }
        }
        $status = $null
        if ($v.PSObject.Properties['ConversionStatus'] -and $null -ne $v.ConversionStatus) { $status = $blConversion[[int]$v.ConversionStatus] }
        $method = $null
        if ($v.PSObject.Properties['EncryptionMethod'] -and $null -ne $v.EncryptionMethod -and [int]$v.EncryptionMethod -gt 0) { $method = $blMethod[[int]$v.EncryptionMethod] }
        [ordered]@{ drive = $letter.ToUpperInvariant(); protection = $prot; status = $status; method = $method }
    })
    $bitlocker.volumes = @($list | Sort-Object { $_.drive })
    $sys = @($list | Where-Object { $_.drive -ieq $env:SystemDrive })
    if ($sys.Count -gt 0) { $bitlocker.system_drive = $sys[0].protection }
} catch [Microsoft.Management.Infrastructure.CimException] {
    $code = [string]$_.Exception.NativeErrorCode
    if ($code -eq 'InvalidNamespace' -or $code -eq 'InvalidClass') { $bitlocker.system_drive = 'off'; $bitlocker.reason = 'not_installed' }
    elseif ($code -eq 'AccessDenied') { $bitlocker.reason = 'access_denied' }
    else { $bitlocker.reason = 'error' }
} catch { $bitlocker.reason = 'error' }

# ---------- Local admin accounts (agent 0.2.4) ----------
# Members of the local Administrators group, found by its SID S-1-5-32-544 (the name differs by language).
# NetLocalGroupGetMembers (level 2: SID, account type and DOMAIN\name) instead of Get-LocalGroupMember, which fails
# on the whole group when one member is an orphaned SID (a deleted account). Such a member is listed by its SID
# with source "unknown". source: local (this PC's own accounts and built-in groups), domain, azure (Azure AD /
# Entra ID, SID S-1-12-1-...). Works for a normal user too. $null when the group could not be read.
$netSrc = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
namespace OrbitAgent {
public class GroupMember { public string Sid; public string Name; public int Usage; }
public static class LocalGroups {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct LOCALGROUP_MEMBERS_INFO_2 { public IntPtr lgrmi2_sid; public int lgrmi2_sidusage; public string lgrmi2_domainandname; }
    [DllImport("netapi32.dll", CharSet = CharSet.Unicode)]
    static extern int NetLocalGroupGetMembers(string server, string group, int level, out IntPtr buf, int prefmax, out int read, out int total, IntPtr resume);
    [DllImport("netapi32.dll")] static extern int NetApiBufferFree(IntPtr buf);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool ConvertSidToStringSid(IntPtr sid, out IntPtr str);
    [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr h);
    // Members of a local group (by its local name); status 0 = OK, else a Windows error code.
    public static GroupMember[] Members(string group, out int status) {
        IntPtr buf; int read, total;
        status = NetLocalGroupGetMembers(null, group, 2, out buf, -1, out read, out total, IntPtr.Zero);
        var list = new List<GroupMember>();
        if (status != 0) return list.ToArray();
        try {
            int size = Marshal.SizeOf(typeof(LOCALGROUP_MEMBERS_INFO_2));
            for (int i = 0; i < read && i < 500; i++) {
                var m = (LOCALGROUP_MEMBERS_INFO_2)Marshal.PtrToStructure(new IntPtr(buf.ToInt64() + (long)i * size), typeof(LOCALGROUP_MEMBERS_INFO_2));
                string s = null; IntPtr p;
                if (ConvertSidToStringSid(m.lgrmi2_sid, out p)) { s = Marshal.PtrToStringUni(p); LocalFree(p); }
                list.Add(new GroupMember { Sid = s, Name = m.lgrmi2_domainandname, Usage = m.lgrmi2_sidusage });
            }
        } finally { NetApiBufferFree(buf); }
        return list.ToArray();
    }
}
}
'@
$localAdmins = $null
try {
    Import-OrbitType -Name 'OrbitAgent.LocalGroups' -Source $netSrc
    $groupName = ((New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')).Translate([Security.Principal.NTAccount]).Value -split '\\')[-1]
    $st = 0
    $members = [OrbitAgent.LocalGroups]::Members($groupName, [ref]$st)
    if ($st -eq 0) {
        $localAdmins = @(foreach ($m in $members) {
            $sid = [string]$m.Sid; $full = [string]$m.Name; $usage = [int]$m.Usage
            # SID_NAME_USE: 1 user, 2 group, 4 alias, 5 well-known group, 6 deleted account, 8 unknown, 9 computer.
            $orphan = ($usage -eq 6 -or $usage -eq 8 -or -not $full)
            $domainPart = if ($full -match '\\') { ($full -split '\\', 2)[0] } else { '' }
            $source = 'domain'
            if ($orphan) { $source = 'unknown' }
            elseif ($sid -like 'S-1-12-1-*' -or $domainPart -ieq 'AzureAD') { $source = 'azure' }
            elseif ($domainPart -ieq $env:COMPUTERNAME -or $domainPart -ieq 'BUILTIN' -or $domainPart -ieq 'NT AUTHORITY' -or -not $domainPart) { $source = 'local' }
            [ordered]@{
                name   = $(if ($orphan) { $sid } else { $full })
                kind   = $(if (@(2, 4, 5) -contains $usage) { 'group' } else { 'user' })
                source = $source
                sid    = $sid
            }
        })
    }
} catch { $localAdmins = $null }

# ---------- Screen lock (agent 0.2.4) ----------
# 1. Machine policy "Interactive logon: Machine inactivity limit" (InactivityTimeoutSecs): locks every session.
# 2. Otherwise each signed-in user's screen saver with "On resume, display logon screen": the user's policy
#    (Software\Policies\...\Control Panel\Desktop) wins over the user's own setting (Control Panel\Desktop). It locks
#    only when a screen saver is set, it is active, "secure" and has a timeout.
# The device is "on" when every signed-in user's screen locks (timeout = the longest one), "off" when one does not.
# SYSTEM reads every loaded user hive; a normal user only their own. No one signed in / nothing readable: "unknown".
function Get-ScreenLock {
    $out = [ordered]@{ enabled = $null; timeout_seconds = $null; source = 'unknown'; users_checked = 0; users_without_lock = 0 }
    try {
        $sys = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System')
        if ($sys) {
            $v = $sys.GetValue('InactivityTimeoutSecs'); $sys.Close()
            if ($null -ne $v -and [int64]$v -gt 0) { $out.enabled = $true; $out.timeout_seconds = [int]$v; $out.source = 'policy'; return $out }
        }
    } catch { }
    $results = @()
    foreach ($sid in (Get-OrbitUserHives)) {
        # Only people signed in interactively (console or Remote Desktop): Windows gives their hive a "Volatile
        # Environment" key. Service accounts and scheduled-task accounts with a loaded hive are skipped.
        try { $ve = [Microsoft.Win32.Registry]::Users.OpenSubKey("$sid\Volatile Environment"); if (-not $ve) { continue }; $ve.Close() } catch { continue }
        $pol = $null; $usr = $null
        try { $pol = [Microsoft.Win32.Registry]::Users.OpenSubKey("$sid\Software\Policies\Microsoft\Windows\Control Panel\Desktop") } catch { }
        try { $usr = [Microsoft.Win32.Registry]::Users.OpenSubKey("$sid\Control Panel\Desktop") } catch { }
        if (-not $usr -and -not $pol) { continue }
        $vals = @{}; $fromPolicy = $false
        foreach ($name in @('ScreenSaveActive', 'ScreenSaverIsSecure', 'SCRNSAVE.EXE', 'ScreenSaveTimeOut')) {
            $vals[$name] = $null
            if ($pol) { $pv = $pol.GetValue($name); if ($null -ne $pv -and "$pv" -ne '') { $vals[$name] = [string]$pv; $fromPolicy = $true; continue } }
            if ($usr) { $uv = $usr.GetValue($name); if ($null -ne $uv) { $vals[$name] = [string]$uv } }
        }
        if ($pol) { $pol.Close() }; if ($usr) { $usr.Close() }
        $t = 0; [void][int]::TryParse([string]$vals['ScreenSaveTimeOut'], [ref]$t)
        $locks = ($vals['ScreenSaveActive'] -eq '1' -and $vals['ScreenSaverIsSecure'] -eq '1' -and [bool]$vals['SCRNSAVE.EXE'] -and $t -gt 0)
        $results += [pscustomobject]@{ Locks = $locks; Timeout = $t; Policy = $fromPolicy }
    }
    if ($results.Count -eq 0) { return $out }
    $out.users_checked = $results.Count
    $without = @($results | Where-Object { -not $_.Locks }).Count
    $out.users_without_lock = $without
    if ($without -eq 0) {
        $out.enabled = $true
        $out.timeout_seconds = [int](($results | Measure-Object -Property Timeout -Maximum).Maximum)
        $out.source = $(if (@($results | Where-Object { -not $_.Policy }).Count -eq 0) { 'policy' } else { 'user' })
    } elseif ($without -eq $results.Count) {
        $out.enabled = $false; $out.source = 'none'
    } else {
        $out.enabled = $false; $out.source = 'user'
    }
    return $out
}
$screenLock = $null
try { $screenLock = Get-ScreenLock } catch { $screenLock = [ordered]@{ enabled = $null; timeout_seconds = $null; source = 'unknown' } }

# ---------- Windows Firewall per profile (agent 0.2.4) ----------
# HNetCfg.FwPolicy2 gives the state in effect (Group Policy included). If it fails (e.g. the firewall service is
# stopped), the registry: the Group Policy value wins over the local one, and a stopped service means off.
$firewall = [ordered]@{ domain = $null; private = $null; public = $null; active = @() }
$fwProfiles = [ordered]@{ domain = 1; private = 2; public = 4 }
try {
    $fw = New-Object -ComObject HNetCfg.FwPolicy2
    foreach ($p in @($fwProfiles.Keys)) { $firewall[$p] = [bool]$fw.FirewallEnabled($fwProfiles[$p]) }
    $cur = [int]$fw.CurrentProfileTypes
    $firewall.active = @(foreach ($p in @($fwProfiles.Keys)) { if ($cur -band $fwProfiles[$p]) { $p } })
} catch {
    $regNames = @{ domain = @('DomainProfile', 'DomainProfile'); private = @('StandardProfile', 'PrivateProfile'); public = @('PublicProfile', 'PublicProfile') }
    $svcStopped = $false
    try { $svcStopped = ((Get-Service -Name mpssvc -ErrorAction Stop).Status -ne 'Running') } catch { }
    foreach ($p in @($fwProfiles.Keys)) {
        $val = $null
        try { $k = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("SOFTWARE\Policies\Microsoft\WindowsFirewall\$($regNames[$p][1])"); if ($k) { $val = $k.GetValue('EnableFirewall'); $k.Close() } } catch { }
        if ($null -eq $val) {
            try { $k = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\$($regNames[$p][0])"); if ($k) { $val = $k.GetValue('EnableFirewall'); $k.Close() } } catch { }
        }
        if ($svcStopped) { $firewall[$p] = $false } elseif ($null -ne $val) { $firewall[$p] = ([int]$val -ne 0) }
    }
}

$result = [ordered]@{
    antivirus      = $av
    windows_update = if ($haveWu) { $wu } else { $null }
    bitlocker      = $bitlocker
    local_admins   = $localAdmins
    screen_lock    = $screenLock
    firewall       = $firewall
    collected_at   = Get-OrbitNowIso
}
Write-OrbitJson $result -Depth 5
