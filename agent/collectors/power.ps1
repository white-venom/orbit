# power.ps1 - Zabbix key orbit.power (every 15 min): can Orbit wake this PC again after it was put to sleep?
# Report-only: it reads settings and changes nothing (the dashboard's "Fix wake settings" changes them, as a job).
#
# A sleeping PC wakes from the network only when a "magic packet" reaches its wired network card and the card and
# Windows let it wake the PC. This reports the PC's side of that (the Orbit backend, app/wake.py, adds the network
# side: is another Orbit PC on the same subnet to send the packet):
#   link           ethernet | wifi | none: what the PC uses for its LAN (a Wi-Fi card can't take a magic packet in sleep)
#   wired_present  a physical wired card exists (maybe unplugged)
#   nic            the wired card used for the LAN (the one with a default gateway first): name, description, MAC,
#                  IPv4 address, prefix, gateway, speed
#   wol            the card's advanced settings: magic = "Wake on Magic Packet", shutdown = "Shutdown Wake-On-LAN" /
#                  "Wake on Magic Packet from power off state", modern_standby = "Wake on Magic Packet in Modern
#                  Standby": on | off | not_supported (the driver has no such setting) | unknown (could not be read)
#   wake_armed     "Allow this device to wake the computer" (Device Manager > Power Management): true | false | null
#   magic_only     "Only allow a magic packet to wake the computer": true | false | null (needs SYSTEM to read)
#   sleep          s3 (classic sleep), s0_low_power_idle (Modern Standby), hibernate (available and on), hybrid_sleep,
#                  hibernate_after_s ("Hibernate after" on mains power; 0 = never) - from GetPwrCapabilities and the
#                  active power plan, so the result does not depend on the Windows language (powercfg /a would)
#   fast_startup   Fast Startup on (it needs hibernation; it matters for waking a PC that was shut down)
#   last_sleep     {at, state: sleep | hibernate | modern_standby} - the newest Kernel-Power 42 / 506 event
#   last_wake      {at, source} - the newest Power-Troubleshooter 1 event (source e.g. "Power Button", or the card)
#   errors         what could not be read (each part is read on its own; one failure never stops the rest)
# No timestamp in the value: an unchanged value is discarded by the template (heartbeat 1h).
#
# Windows PowerShell 5.1, works as a normal user (magic_only then stays null). About 0.3-0.8 s plus powershell.exe
# start-up. -Fixture (tests only): a JSON file that stands in for what Windows would answer.

param([string]$Fixture)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$clock = [Diagnostics.Stopwatch]::StartNew()
$script:Errors = New-Object System.Collections.Generic.List[string]
$script:Fx = $null
if ($Fixture) {
    try { $script:Fx = [IO.File]::ReadAllText($Fixture) | ConvertFrom-Json } catch { $script:Fx = $null }
}

function Add-PowerError([string]$What, $Err) {
    if ($script:Errors.Count -ge 8) { return }
    $text = ([string]$Err -split "`r?`n")[0].Trim()
    if ($text.Length -gt 120) { $text = $text.Substring(0, 120) }
    $script:Errors.Add("${What}: $text")
}

function Get-FxPart([string]$Name) {
    # The fixture's answer for one part, or $null (then Windows is asked). A fixture part "error" simulates a failure.
    if ($null -eq $script:Fx -or -not $script:Fx.PSObject.Properties[$Name]) { return $null }
    $v = $script:Fx.$Name
    if ($v -is [string] -and $v -eq 'error') { throw "fixture: $Name failed" }
    return , $v
}

function ConvertTo-PowerMac([string]$Mac) {
    # "AA-BB-CC-DD-EE-FF" / "aabbccddeeff" -> "AA:BB:CC:DD:EE:FF", or $null for anything that is not a real MAC.
    $hex = ($Mac -replace '[^0-9A-Fa-f]', '').ToUpperInvariant()
    if ($hex.Length -ne 12 -or $hex -eq '000000000000' -or $hex -eq 'FFFFFFFFFFFF') { return $null }
    return (($hex -split '(..)' | Where-Object { $_ }) -join ':')
}

# ---- 1. physical network cards ------------------------------------------------------------------------------------
function Get-PowerAdapters {
    # Physical cards (ConnectorPresent): name, description, GUID, PnP id, medium (802.3 = ethernet, 802.11 = wifi) and
    # whether a cable / Wi-Fi link is up. Fallback without CIM: .NET (no PnP id, so wake_armed can't be matched).
    try {
        $fx = Get-FxPart 'adapters'
        if ($null -ne $fx) { return @($fx) }
        $rows = @(Get-CimInstance -Namespace 'root\StandardCimv2' -ClassName 'MSFT_NetAdapter' -Filter 'ConnectorPresent=TRUE' -OperationTimeoutSec 5 -ErrorAction Stop)
        return @(foreach ($a in $rows) {
            $m = [int]$a.NdisPhysicalMedium
            [pscustomobject]@{
                Name = [string]$a.Name; Description = [string]$a.InterfaceDescription; Guid = ([string]$a.DeviceID).ToUpperInvariant()
                PnpId = [string]$a.PnPDeviceID
                Medium = $(if ($m -eq 14) { 'ethernet' } elseif ($m -eq 9 -or $m -eq 1) { 'wifi' } else { 'other' })
                Connected = ([int]$a.MediaConnectState -eq 1); Virtual = [bool]$a.Virtual
            }
        })
    } catch {
        Add-PowerError 'network cards' $_.Exception.Message
        if ($null -ne $script:Fx) { return @() }
    }
    try {
        return @(foreach ($n in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            $t = [string]$n.NetworkInterfaceType
            if ($t -ne 'Ethernet' -and $t -ne 'Wireless80211') { continue }
            if ($n.Description -match 'Virtual|Hyper-V|VPN|TAP|Loopback|Bluetooth|VirtualBox|VMware') { continue }
            [pscustomobject]@{
                Name = $n.Name; Description = $n.Description; Guid = ([string]$n.Id).ToUpperInvariant(); PnpId = $null
                Medium = $(if ($t -eq 'Wireless80211') { 'wifi' } else { 'ethernet' })
                Connected = ($n.OperationalStatus -eq [System.Net.NetworkInformation.OperationalStatus]::Up); Virtual = $false
            }
        })
    } catch { Add-PowerError 'network cards (.NET)' $_.Exception.Message; return @() }
}

function Get-PowerNetInfo {
    # GUID -> @{ Mac; Ip; Prefix; Gateway; SpeedMbps } from .NET (fast, and gives the MAC to normal users too).
    $out = @{}
    try {
        $fx = Get-FxPart 'nets'
        if ($null -ne $fx) {
            foreach ($p in $fx.PSObject.Properties) { $out[$p.Name.ToUpperInvariant()] = $p.Value }
            return $out
        }
        foreach ($n in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            $props = $n.GetIPProperties()
            $ip = $null; $prefix = $null; $gw = $null
            foreach ($u in $props.UnicastAddresses) {
                if ($u.Address.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) { continue }
                $s = $u.Address.ToString()
                if ($s.StartsWith('169.254.')) { continue }
                $ip = $s; try { $prefix = [int]$u.PrefixLength } catch { }
                break
            }
            foreach ($g in $props.GatewayAddresses) {
                if ($g.Address.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork -and $g.Address.ToString() -ne '0.0.0.0') { $gw = $g.Address.ToString(); break }
            }
            $speed = $null; try { if ($n.Speed -gt 0) { $speed = [int64]($n.Speed / 1000000) } } catch { }
            $out[([string]$n.Id).ToUpperInvariant()] = [pscustomobject]@{
                Mac = (ConvertTo-PowerMac (($n.GetPhysicalAddress().GetAddressBytes() | ForEach-Object { $_.ToString('X2') }) -join ''))
                Ip = $ip; Prefix = $prefix; Gateway = $gw; SpeedMbps = $speed
            }
        }
    } catch { Add-PowerError 'addresses' $_.Exception.Message }
    return $out
}

function Select-PowerNic {
    # The wired card used for the LAN: connected, with an IPv4 address, the one with a default gateway first.
    # Link: ethernet (such a card), wifi (only Wi-Fi is connected), none.
    param([object[]]$Adapters, [hashtable]$Nets)
    $wired = @($Adapters | Where-Object { $_.Medium -eq 'ethernet' -and -not $_.Virtual })
    $up = @($wired | Where-Object { $_.Connected -and $Nets.ContainsKey($_.Guid) -and $Nets[$_.Guid].Ip })
    $pick = @($up | Where-Object { $Nets[$_.Guid].Gateway }) + @($up | Where-Object { -not $Nets[$_.Guid].Gateway }) | Select-Object -First 1
    $wifiUp = @($Adapters | Where-Object { $_.Medium -eq 'wifi' -and $_.Connected }).Count -gt 0
    $link = $(if ($pick) { 'ethernet' } elseif ($wifiUp) { 'wifi' } else { 'none' })
    return [pscustomobject]@{ Nic = $pick; Link = $link; WiredPresent = ($wired.Count -gt 0) }
}

# ---- 2. the card's wake settings ----------------------------------------------------------------------------------
$WolKeywords = @('*WakeOnMagicPacket', 'S5WakeOnLan', 'EnablePME', '*ModernStandbyWoLMagicPacket')

function Get-PowerAdvanced {
    # Adapter name -> @{ keyword -> "1" / "0" } for the wake keywords (standard NDIS keywords plus the common vendor ones:
    # Realtek "Shutdown Wake-On-Lan" = S5WakeOnLan, Intel "Wake on Magic Packet from power off state" = EnablePME).
    $out = @{}
    $fx = Get-FxPart 'advanced'
    $rows = $null
    if ($null -ne $fx) { $rows = @($fx) }
    else {
        $filter = (@($WolKeywords | ForEach-Object { "RegistryKeyword='$_'" }) -join ' OR ')
        $rows = @(Get-CimInstance -Namespace 'root\StandardCimv2' -ClassName 'MSFT_NetAdapterAdvancedPropertySettingData' -Filter $filter -OperationTimeoutSec 5 -ErrorAction Stop)
    }
    foreach ($r in $rows) {
        $name = [string]$r.Name
        if (-not $out.ContainsKey($name)) { $out[$name] = @{} }
        $val = @($r.RegistryValue) | Select-Object -First 1
        $out[$name][[string]$r.RegistryKeyword] = [string]$val
    }
    return $out
}

function ConvertTo-PowerSwitch($Value) {
    if ($null -eq $Value) { return 'not_supported' }
    if ([string]$Value -eq '1') { return 'on' }
    if ([string]$Value -eq '0') { return 'off' }
    return 'unknown'
}

function Get-PowerWol {
    param($Nic)
    $wol = [ordered]@{ magic = 'unknown'; shutdown = 'unknown'; modern_standby = 'unknown' }
    if ($null -eq $Nic) { return $wol }
    try {
        $adv = Get-PowerAdvanced
        $mine = $(if ($adv.ContainsKey($Nic.Name)) { $adv[$Nic.Name] } else { @{} })
        $get = { param($k) if ($mine.ContainsKey($k)) { $mine[$k] } else { $null } }
        $wol.magic = ConvertTo-PowerSwitch (& $get '*WakeOnMagicPacket')
        $s5 = & $get 'S5WakeOnLan'; if ($null -eq $s5) { $s5 = & $get 'EnablePME' }
        $wol.shutdown = ConvertTo-PowerSwitch $s5
        $wol.modern_standby = ConvertTo-PowerSwitch (& $get '*ModernStandbyWoLMagicPacket')
    } catch { Add-PowerError 'wake on magic packet' $_.Exception.Message }
    return $wol
}

function Get-PowerWakeArmed {
    # "Allow this device to wake the computer": MSPower_DeviceWakeEnable (root\wmi, readable by normal users), matched
    # by the card's PnP id; else powercfg /devicequery wake_armed (device names), matched by the card's description.
    param($Nic)
    if ($null -eq $Nic) { return $null }
    try {
        $fx = Get-FxPart 'wake_armed'
        if ($null -ne $fx) { return [bool]$fx }
    } catch { Add-PowerError 'wake armed' $_.Exception.Message; return $null }
    if ($Nic.PnpId) {
        try {
            $want = ([string]$Nic.PnpId + '_0').ToUpperInvariant()
            foreach ($w in @(Get-CimInstance -Namespace 'root\wmi' -ClassName 'MSPower_DeviceWakeEnable' -OperationTimeoutSec 5 -ErrorAction Stop)) {
                if (([string]$w.InstanceName).ToUpperInvariant() -eq $want) { return [bool]$w.Enable }
            }
        } catch { Add-PowerError 'wake armed (WMI)' $_.Exception.Message }
    }
    try {
        $armed = @(& "$env:SystemRoot\System32\powercfg.exe" /devicequery wake_armed 2>$null | ForEach-Object { ([string]$_).Trim() } | Where-Object { $_ })
        if ($LASTEXITCODE -eq 0) { return [bool](@($armed | Where-Object { $_ -eq $Nic.Description }).Count -gt 0) }
    } catch { Add-PowerError 'wake armed (powercfg)' $_.Exception.Message }
    return $null
}

function Get-PowerMagicOnly {
    # "Only allow a magic packet to wake the computer" (MSNdis_DeviceWakeOnMagicPacketOnly): SYSTEM / admins only.
    param($Nic)
    if ($null -eq $Nic) { return $null }
    try {
        $fx = Get-FxPart 'magic_only'
        if ($null -ne $fx) { return [bool]$fx }
        foreach ($w in @(Get-CimInstance -Namespace 'root\wmi' -ClassName 'MSNdis_DeviceWakeOnMagicPacketOnly' -OperationTimeoutSec 5 -ErrorAction Stop)) {
            if ([string]$w.InstanceName -eq $Nic.Description) { return [bool]$w.EnableWakeOnMagicPacketOnly }
        }
    } catch { }   # access denied for a normal user: not reported
    return $null
}

# ---- 3. sleep states and the power plan ---------------------------------------------------------------------------
Import-OrbitType -Name 'Orbit.PowerCaps' -Source @'
using System;
using System.Runtime.InteropServices;

namespace Orbit
{
    public static class PowerCaps
    {
        [DllImport("powrprof.dll", SetLastError = true)]
        static extern bool GetPwrCapabilities(byte[] caps);
        [DllImport("powrprof.dll")]
        static extern uint PowerGetActiveScheme(IntPtr root, out IntPtr scheme);
        [DllImport("powrprof.dll")]
        static extern uint PowerReadACValueIndex(IntPtr root, ref Guid scheme, ref Guid sub, ref Guid setting, out uint value);
        [DllImport("kernel32.dll")]
        static extern IntPtr LocalFree(IntPtr p);

        // SYSTEM_POWER_CAPABILITIES (76 bytes; a larger buffer is fine). BOOLEAN offsets: SystemS1 3, S2 4, S3 5,
        // S4 6, S5 7, HiberFilePresent 8, FastSystemS4 17, Hiberboot 18, AoAc (Modern Standby) 20.
        public static byte[] Read()
        {
            byte[] b = new byte[128];
            return GetPwrCapabilities(b) ? b : null;
        }

        // The active plan's value on mains power, or -1 when it can't be read.
        public static long Ac(string sub, string setting)
        {
            IntPtr p;
            if (PowerGetActiveScheme(IntPtr.Zero, out p) != 0) return -1;
            try
            {
                Guid scheme = (Guid)Marshal.PtrToStructure(p, typeof(Guid));
                Guid a = new Guid(sub);
                Guid s = new Guid(setting);
                uint v;
                if (PowerReadACValueIndex(IntPtr.Zero, ref scheme, ref a, ref s, out v) != 0) return -1;
                return v;
            }
            finally { LocalFree(p); }
        }
    }
}
'@

$SubSleep = '238c9fa8-0aad-41ed-83f4-97be242c8f20'
function Get-PowerSleep {
    $out = [ordered]@{ s3 = $null; s0_low_power_idle = $null; hibernate = $null; hybrid_sleep = $null; hibernate_after_s = $null }
    $hiberboot = $null
    try {
        $fx = Get-FxPart 'caps'
        if ($null -ne $fx) {
            $out.s3 = [bool]$fx.s3; $out.s0_low_power_idle = [bool]$fx.s0; $out.hibernate = [bool]($fx.s4 -and $fx.hiberfile); $hiberboot = [bool]$fx.hiberboot
        } else {
            $c = [Orbit.PowerCaps]::Read()
            if ($null -eq $c) { throw 'GetPwrCapabilities failed' }
            $out.s3 = [bool]$c[5]; $out.s0_low_power_idle = [bool]$c[20]; $out.hibernate = [bool]($c[6] -and $c[8])
        }
    } catch { Add-PowerError 'sleep states' $_.Exception.Message }
    try {
        $fx = Get-FxPart 'plan'
        if ($null -ne $fx) { $hib = [long]$fx.hibernate_after_s; $hyb = [long]$fx.hybrid_sleep }
        else {
            $hib = [Orbit.PowerCaps]::Ac($SubSleep, '9d7815a6-7ee4-497e-8888-515a05f02364')   # HIBERNATEIDLE (seconds)
            $hyb = [Orbit.PowerCaps]::Ac($SubSleep, '94ac6d29-73ce-41a6-809f-6363ba21b47e')   # HYBRIDSLEEP (0 / 1)
        }
        # Both need hibernation: without it Windows never hibernates a sleeping PC.
        if ($hib -ge 0) { $out.hibernate_after_s = $(if ($out.hibernate) { [int64]$hib } else { [int64]0 }) }
        if ($hyb -ge 0) { $out.hybrid_sleep = [bool]($hyb -eq 1 -and $out.hibernate) }
    } catch { Add-PowerError 'power plan' $_.Exception.Message }
    return [pscustomobject]@{ Sleep = $out; Hiberboot = $hiberboot }
}

function Get-PowerFastStartup {
    param($Sleep)
    try {
        $fx = Get-FxPart 'fast_startup'
        if ($null -ne $fx) { return [bool]$fx }
        $v = Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power' -Name 'HiberbootEnabled' -ErrorAction Stop
        # Fast Startup works only while hibernation is on.
        return [bool]([int]$v.HiberbootEnabled -eq 1 -and $Sleep.hibernate -eq $true)
    } catch { return $null }   # no value: Windows' default is on, but only with hibernation; not reported
}

# ---- 4. the last sleep and wake -----------------------------------------------------------------------------------
function Get-EventData($Record, [string]$Name) {
    try {
        $x = [xml]$Record.ToXml()
        foreach ($d in @($x.Event.EventData.Data)) { if ($d.Name -eq $Name) { return [string]$d.'#text' } }
    } catch { }
    return $null
}

function Get-PowerHistory {
    $out = [ordered]@{ last_sleep = $null; last_wake = $null }
    if ($null -ne $script:Fx) {
        try {
            $fx = Get-FxPart 'history'
            if ($null -ne $fx -and $fx.PSObject.Properties['last_sleep']) { $out.last_sleep = $fx.last_sleep }
            if ($null -ne $fx -and $fx.PSObject.Properties['last_wake']) { $out.last_wake = $fx.last_wake }
        } catch { Add-PowerError 'sleep events' $_.Exception.Message }
        return $out
    }
    if ($clock.ElapsedMilliseconds -gt 6000) { return $out }   # out of time: the next run reads them
    try {
        $e = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Kernel-Power'; Id = @(42, 506) } -MaxEvents 1 -ErrorAction Stop) | Select-Object -First 1
        if ($e) {
            $state = 'modern_standby'
            if ($e.Id -eq 42) {
                # SYSTEM_POWER_STATE: 4 = S3 sleep, 5 = S4 hibernate (EffectiveState is where it really went).
                $s = Get-EventData $e 'EffectiveState'; if (-not $s) { $s = Get-EventData $e 'TargetState' }
                $state = $(if ($s -eq '5' -or $s -eq '6') { 'hibernate' } else { 'sleep' })
            }
            $out.last_sleep = [ordered]@{ at = (ConvertTo-OrbitIso $e.TimeCreated); state = $state }
        }
    } catch { if ($_.Exception.Message -notmatch 'No events were found') { Add-PowerError 'sleep events' $_.Exception.Message } }
    try {
        $e = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Power-Troubleshooter'; Id = 1 } -MaxEvents 1 -ErrorAction Stop) | Select-Object -First 1
        if ($e) {
            $src = Get-EventData $e 'WakeSourceText'
            if ($src) { $src = ($src -replace '[\x00-\x1f]+', ' ').Trim(); if ($src.Length -gt 120) { $src = $src.Substring(0, 120) } }
            $out.last_wake = [ordered]@{ at = (ConvertTo-OrbitIso $e.TimeCreated); source = $(if ($src) { $src } else { $null }) }
        }
    } catch { if ($_.Exception.Message -notmatch 'No events were found') { Add-PowerError 'wake events' $_.Exception.Message } }
    return $out
}

# ---- the value ----------------------------------------------------------------------------------------------------
$value = $null
try {
    $adapters = @(Get-PowerAdapters)
    $nets = Get-PowerNetInfo
    $sel = Select-PowerNic -Adapters $adapters -Nets $nets
    $nicOut = $null
    if ($sel.Nic) {
        $n = $nets[$sel.Nic.Guid]
        $nicOut = [ordered]@{
            name = [string]$sel.Nic.Name; description = [string]$sel.Nic.Description; mac = $n.Mac
            ip = $n.Ip; prefix = $(if ($null -ne $n.Prefix) { [int]$n.Prefix } else { $null }); gateway = $n.Gateway
            speed_mbps = $(if ($null -ne $n.SpeedMbps) { [int64]$n.SpeedMbps } else { $null })
        }
    }
    $sleep = Get-PowerSleep
    $hist = Get-PowerHistory
    $value = [ordered]@{
        v = 1
        link = $sel.Link
        wired_present = [bool]$sel.WiredPresent
        nic = $nicOut
        wol = (Get-PowerWol -Nic $sel.Nic)
        wake_armed = (Get-PowerWakeArmed -Nic $sel.Nic)
        magic_only = (Get-PowerMagicOnly -Nic $sel.Nic)
        sleep = $sleep.Sleep
        fast_startup = (Get-PowerFastStartup -Sleep $sleep.Sleep)
        last_sleep = $hist.last_sleep
        last_wake = $hist.last_wake
        errors = [object[]]$script:Errors.ToArray()
    }
} catch {
    Add-PowerError 'power' $_.Exception.Message
    $value = [ordered]@{ v = 1; link = 'none'; wired_present = $false; nic = $null; errors = [object[]]$script:Errors.ToArray() }
}
Write-OrbitJson $value -Depth 5
