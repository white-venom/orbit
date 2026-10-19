# Test-Usb.ps1 - plain PowerShell tests for collectors\usb.ps1 (orbit.usb). No Pester. Uses fixtures and mocks only:
# the event-log and audit settings of this PC are never touched (the daily setup runs against a mock).
# Read-only checks on this PC: the real boot time (against GetTickCount64), the System log power-on reader, and two real runs
# of the collector with -NoSetup into a temp folder (the second must not see a power-on).
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File .\Test-Usb.ps1

$ErrorActionPreference = 'Stop'
$agentDir = Split-Path -Parent $PSScriptRoot
$script = Join-Path $agentDir 'collectors\usb.ps1'
$tmp = Join-Path $env:TEMP ('orbit-usb-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null
$env:ORBIT_DATA_DIR = $tmp
. $script -NoRun

$fail = 0
function Check { param([string]$Name, [bool]$Ok, $Info = '')
    if ($Ok) { Write-Host ("ok    {0}" -f $Name) } else { $script:fail++; Write-Host ("FAIL  {0}  {1}" -f $Name, $Info) -ForegroundColor Red }
}
function Utc { param([string]$s) return [datetime]::Parse($s, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal) }
function Kinds { param($r) return (@($r.events | ForEach-Object { $_.kind }) -join ',') }

# ---------- ids, serials, classes ----------
Check 'unique serial: real' (Test-UsbUniqueSerial '4C530001230101112345')
Check 'unique serial: Windows-made id' (-not (Test-UsbUniqueSerial '6&2a1b3c4d&0&1'))
$s = Split-UsbInstanceId 'USBSTOR\Disk&Ven_SanDisk&Prod_Cruzer_Blade&Rev_1.00\4C530001230101112345&0'
Check 'USBSTOR id: maker, model, serial key without the LUN' ($s.vendor -eq 'SanDisk' -and $s.product -eq 'Cruzer Blade' -and $s.mkeys[0] -eq '4c530001230101112345' -and $s.unique) ($s | ConvertTo-Json -Compress)
$s = Split-UsbInstanceId 'USB\VID_0781&PID_5567\4C530001230101112345'
Check 'USB id: vid, pid, serial' ($s.vid -eq '0781' -and $s.pid -eq '5567' -and $s.tail -eq '4C530001230101112345')
Check 'class: storage by service' ((Get-UsbClass @(@{ class = 'USB'; service = 'USBSTOR'; id = 'USB\X' }) 'USB Mass Storage Device') -eq 'storage')
Check 'class: phone (WPD)' ((Get-UsbClass @(@{ class = 'WPD'; service = 'WUDFWpdMtp'; id = 'USB\X' }) 'Galaxy') -eq 'phone')
Check 'class: keyboard from a HID child' ((Get-UsbClass @(@{ class = 'HIDClass'; service = 'HidUsb'; id = 'USB\X' }, @{ class = 'Keyboard'; service = 'kbdhid'; id = 'HID\Y' }) 'USB Input Device') -eq 'keyboard')
Check 'class: mouse, printer, camera, audio, network, hub, other' (
    (Get-UsbClass @(@{ class = 'Mouse'; service = ''; id = '' }) '') -eq 'mouse' -and (Get-UsbClass @(@{ class = 'Printer'; service = ''; id = '' }) '') -eq 'printer' -and
    (Get-UsbClass @(@{ class = 'Camera'; service = ''; id = '' }) '') -eq 'camera' -and (Get-UsbClass @(@{ class = 'MEDIA'; service = ''; id = '' }) '') -eq 'audio' -and
    (Get-UsbClass @(@{ class = 'Net'; service = ''; id = '' }) '') -eq 'network' -and (Get-UsbClass @(@{ class = 'USB'; service = 'usbhub'; id = '' }) 'Generic USB Hub') -eq 'hub' -and
    (Get-UsbClass @(@{ class = 'USB'; service = 'x'; id = '' }) 'Gadget') -eq 'other')

# ---------- Join-UsbNodes ----------
function Node { param($id, $class = 'USB', $service = '', $name = $null, $mfg = $null, $caps = 132, $arrival = $null, $removal = $null, $present = $true, $pp = $null)
    return @{ id = $id; class = $class; service = $service; name = $name; mfg = $mfg; parentPrefix = $pp; caps = $caps; arrival = $arrival; removal = $removal; present = $present }
}
$serial = '4C530001230101112345'
$nodes = @(
    (Node "USB\VID_0781&PID_5567\$serial" 'USB' 'USBSTOR' 'USB Mass Storage Device' $null 132 (Utc '2026-10-06T09:00:30Z'))
    (Node "USBSTOR\Disk&Ven_SanDisk&Prod_Cruzer_Blade&Rev_1.00\$serial&0" 'DiskDrive' 'disk')
    (Node 'USB\VID_046D&PID_C31C\6&aa&0&2' 'HIDClass' 'HidUsb' 'USB Input Device' 'Logitech' 132)
    (Node 'HID\VID_046D&PID_C31C\7&bb&0&0000' 'Keyboard' 'kbdhid' 'HID Keyboard Device')
    (Node 'USB\VID_04F2&PID_B6D0\5&cc&0&1' 'Camera' 'usbvideo' 'Integrated Camera' $null 128)
    (Node 'USB\VID_8087&PID_0A2B\5&dd&0&10' 'Bluetooth' 'BTHUSB' 'Intel Wireless Bluetooth' 'Intel' $null)
    (Node 'USB\VID_05E3&PID_0608\5&ee&0&3' 'USB' 'usbhub' 'Generic USB Hub' $null $null)
    (Node 'USB\ROOT_HUB30\4&ff&0' 'USB' 'USBHUB3' 'USB Root Hub (USB 3.0)')
)
$disks = @(@{ mkeys = @('4c530001230101112345'); size = 32010928128; drive = 'E:'; label = 'PENDRIVE'; fs = 'FAT32'; vendor = 'SanDisk'; model = 'Cruzer Blade' })
$ent = @(Join-UsbNodes -Nodes $nodes -Disks $disks)
$byClass = @{}; foreach ($e in $ent) { $byClass[$e.class + '/' + $e.vid] = $e }
$pen = $byClass['storage/0781']
Check 'join: pen drive has maker, model, size, drive, label, fs, serial' ($pen -and $pen.vendor -eq 'SanDisk' -and $pen.product -eq 'Cruzer Blade' -and $pen.size_bytes -eq 32010928128 -and $pen.drive -eq 'E:' -and $pen.label -eq 'PENDRIVE' -and $pen.fs -eq 'FAT32' -and $pen.unique_serial -and -not $pen.internal)
Check 'join: keyboard class from the HID child, maker from the registry' ($byClass['keyboard/046d'] -and $byClass['keyboard/046d'].vendor -eq 'Logitech' -and -not $byClass['keyboard/046d'].unique_serial)
Check 'join: built-in camera (not removable) is internal' ($byClass['camera/04f2'].internal)
Check 'join: built-in Bluetooth radio and unknown-capability hub are internal' ($byClass['other/8087'].internal -and $byClass['hub/05e3'].internal)
Check 'join: root hubs are not devices' (@($ent | Where-Object { $_.node -like '*ROOT_HUB*' }).Count -eq 0)
# Without a serial: the USBSTOR child's id is built from the parent's ParentIdPrefix.
$nodes2 = @((Node 'USB\VID_0951&PID_1666\5&2d8f0e5&0&3' 'USB' 'USBSTOR' 'USB Mass Storage Device' $null 132 $null $null $true '6&abc123&0'), (Node 'USBSTOR\Disk&Ven_Kingston&Prod_DataTraveler_3.0&Rev_PMAP\6&abc123&0&0' 'DiskDrive' 'disk'))
$e2 = @(Join-UsbNodes -Nodes $nodes2 -Disks @(@{ mkeys = @('6&abc123&0'); size = 16e9; drive = 'F:'; label = $null; fs = 'exFAT'; vendor = 'Kingston'; model = 'DataTraveler 3.0' }))
Check 'join: device without serial, matched by ParentIdPrefix, unique_serial false' ($e2.Count -eq 1 -and $e2[0].product -eq 'DataTraveler 3.0' -and -not $e2[0].unique_serial -and $e2[0].drive -eq 'F:')

# ---------- title ----------
Check 'title: pen drive with size and user' ((Get-UsbTitle 'usb_connected' $pen 'PC\ravi') -eq 'Pen drive SanDisk Cruzer Blade 32 GB plugged in (user ravi)') (Get-UsbTitle 'usb_connected' $pen 'PC\ravi')

# ---------- reconciliation ----------
function Ent { param($vid, $pidHex, $serial, $class = 'storage', $name = 'Test drive', $present = $true, $arrival = $null, $removal = $null, $internal = $false)
    return (New-UsbEntry @{ vid = $vid; pid = $pidHex; serial = $serial; class = $class; name = $name; vendor = 'Acme'; product = $name; unique_serial = $true; present = $present
        arrival = $arrival; removal = $removal; internal = $internal; mkeys = @($serial.ToLowerInvariant()); node = "USB\VID_$vid&PID_$pidHex\$serial" })
}
function St { param($snap, $boot, $present = @()) $h = @{}; foreach ($e in $present) { $h[$e.devid] = $e }; return @{ snapshot_at = $snap; boot_at = $boot; present = $h; seen_ghost = @{}; bookmarks = @{}; setup = $null; pending = @() } }
$t0 = Utc '2026-10-06T09:00:00Z'; $now = Utc '2026-10-06T09:01:00Z'; $boot0 = Utc '2026-10-06T03:00:00Z'
$A = Ent '0781' '5567' 'AAA111'
$B = Ent '046d' 'c31c' 'BBB222' 'keyboard' 'Logitech K120'

$r = Invoke-UsbReconcile -State $null -Entries @($A) -Now $now -BootAt $boot0
Check 'first run: baseline, no events, device remembered' ($r.events.Count -eq 0 -and $r.present.ContainsKey($A.devid) -and $r.first)

$new = Ent '0781' '5567' 'AAA111' 'storage' 'Test drive' $true (Utc '2026-10-06T09:00:40Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @()) -Entries @($new) -Now $now -BootAt $boot0 -User 'PC\ravi'
$e = $r.events[0]
Check 'new device: one usb_connected at the registry arrival time, with the user' ($r.events.Count -eq 1 -and $e.kind -eq 'usb_connected' -and $e.at -eq '2026-10-06T09:00:40Z' -and $e.detail.source -eq 'registry' -and $e.detail.user -eq 'PC\ravi' -and $e.detail.window_from -eq '2026-10-06T09:00:00Z') ($r.events | ConvertTo-Json -Compress -Depth 5)
$r2 = Invoke-UsbReconcile -State (St $now $boot0 @($new)) -Entries @($new) -Now $now.AddMinutes(1) -BootAt $boot0
Check 'same device next minute: nothing' ($r2.events.Count -eq 0)
$gone = Ent '0781' '5567' 'AAA111' 'storage' 'Test drive' $false (Utc '2026-10-06T09:00:40Z') (Utc '2026-10-06T09:05:20Z')
$r3 = Invoke-UsbReconcile -State (St $now $boot0 @($new)) -Entries @($gone) -Now (Utc '2026-10-06T09:06:00Z') -BootAt $boot0
Check 'unplugged: usb_removed at the registry removal time' ($r3.events.Count -eq 1 -and $r3.events[0].kind -eq 'usb_removed' -and $r3.events[0].at -eq '2026-10-06T09:05:20Z' -and $r3.present.Count -eq 0)
$r3b = Invoke-UsbReconcile -State (St $now $boot0 @($new)) -Entries @() -Now (Utc '2026-10-06T09:06:00Z') -BootAt $boot0
Check 'unplugged, no registry time: usb_removed now (live)' ($r3b.events.Count -eq 1 -and $r3b.events[0].detail.source -eq 'live')
$r3c = Invoke-UsbReconcile -State (St $now $boot0 @($new)) -Entries @() -PresentKnown $false -Now (Utc '2026-10-06T09:06:00Z') -BootAt $boot0
Check 'present list unreadable: nothing is concluded' ($r3c.events.Count -eq 0 -and $r3c.present.ContainsKey($new.devid))

# Log record + present diff = one event (merged), with the log's exact time
$raw = ConvertFrom-UsbLogRecord -Log 'pnp' -Id 410 -Data @{ DeviceInstanceId = 'USB\VID_0781&PID_5567\AAA111' } -At (Utc '2026-10-06T09:00:41Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @()) -Entries @($new) -Log @($raw) -Now $now -BootAt $boot0
Check 'log + present diff of one plug: one event, log time' ($r.events.Count -eq 1 -and $r.events[0].detail.source -eq 'log' -and $r.events[0].at -eq '2026-10-06T09:00:41Z') (Kinds $r)
$r = Invoke-UsbReconcile -State (St $now $boot0 @($new)) -Entries @($new) -Log @($raw) -Now $now.AddMinutes(1) -BootAt $boot0
Check 'log record of a plug already tracked: dropped' ($r.events.Count -eq 0)
$rawGone = ConvertFrom-UsbLogRecord -Log 'partition' -Id 1006 -Data @{ BusType = '7'; Capacity = '0'; SerialNumber = 'AAA111'; Model = 'Test drive'; Manufacturer = 'Acme' } -At (Utc '2026-10-06T09:05:00Z')
$r = Invoke-UsbReconcile -State (St $now $boot0 @($new)) -Entries @($gone) -Log @($rawGone) -Now (Utc '2026-10-06T09:06:00Z') -BootAt $boot0
Check 'log removal + registry removal: one usb_removed, log time' ($r.events.Count -eq 1 -and $r.events[0].kind -eq 'usb_removed' -and $r.events[0].detail.source -eq 'log' -and $r.events[0].at -eq '2026-10-06T09:05:00Z') (Kinds $r)

# Boot reconciliation
$boot1 = Utc '2026-10-07T03:30:00Z'; $now1 = Utc '2026-10-07T03:32:00Z'
$offPlug = Ent '0781' '5567' 'CCC333' 'storage' 'Off drive' $true (Utc '2026-10-07T03:30:20Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B)) -Entries @($B, $offPlug) -Now $now1 -BootAt $boot1 -User 'PC\ravi'
$e = @($r.events | Where-Object { $_.kind -eq 'usb_at_boot' })[0]
Check 'plugged while off: usb_at_boot, time = boot, window = last snapshot to boot, no user' ($r.rebooted -and $r.events.Count -eq 1 -and $e -and $e.at -eq '2026-10-07T03:30:00Z' -and $e.detail.window_from -eq '2026-10-06T09:00:00Z' -and $e.detail.window_to -eq '2026-10-07T03:30:00Z' -and $null -eq $e.detail.user -and $e.detail.source -eq 'boot') ($r.events | ConvertTo-Json -Compress -Depth 5)
$late = Ent '0781' '5567' 'DDD444' 'storage' 'Late drive' $true (Utc '2026-10-07T03:33:30Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B)) -Entries @($B, $late) -Now (Utc '2026-10-07T03:35:00Z') -BootAt $boot1
Check 'plugged after boot (arrival later than the boot grace): usb_connected at arrival' ($r.events.Count -eq 1 -and $r.events[0].kind -eq 'usb_connected' -and $r.events[0].at -eq '2026-10-07T03:33:30Z') ($r.events | ConvertTo-Json -Compress -Depth 4)
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B, $A)) -Entries @($B) -Now $now1 -BootAt $boot1
Check 'removed while off: usb_removed at boot with a window' ($r.events.Count -eq 1 -and $r.events[0].kind -eq 'usb_removed' -and $r.events[0].detail.source -eq 'boot' -and $r.events[0].detail.window_from -eq '2026-10-06T09:00:00Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B)) -Entries @($B) -Now $now1 -BootAt $boot1
Check 'same devices before and after a reboot: nothing' ($r.rebooted -and $r.events.Count -eq 0)
# Boot-time log record (Kernel-PnP 410 during boot) for the same new device: still one usb_at_boot
$bootRaw = ConvertFrom-UsbLogRecord -Log 'pnp' -Id 410 -Data @{ DeviceInstanceId = 'USB\VID_0781&PID_5567\CCC333' } -At (Utc '2026-10-07T03:30:22Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B)) -Entries @($B, $offPlug) -Log @($bootRaw) -Now $now1 -BootAt $boot1
Check 'boot log record + present diff: one usb_at_boot' ($r.events.Count -eq 1 -and $r.events[0].kind -eq 'usb_at_boot') (Kinds $r)
# A device that was also in the state is not at_boot even if its boot log record exists
$bootRawB = ConvertFrom-UsbLogRecord -Log 'pnp' -Id 410 -Data @{ DeviceInstanceId = 'USB\VID_046D&PID_C31C\BBB222' } -At (Utc '2026-10-07T03:30:22Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B)) -Entries @($B) -Log @($bootRawB) -Now $now1 -BootAt $boot1
Check 'boot log record of a device that was plugged in before: nothing' ($r.events.Count -eq 0)

Check 'real reboot: power-on is a boot, dated at the boot time' ($r.rebooted -and $r.powered_on -and $r.power_on.how -eq 'boot' -and $r.power_on.at -eq $boot1)
# A removal logged before the shutdown: kept with its log time when the device is gone now, skipped when it is still here.
$preOff = Utc '2026-10-06T17:59:30Z'
$rawOff = ConvertFrom-UsbLogRecord -Log 'partition' -Id 1006 -Data @{ BusType = '7'; Capacity = '0'; SerialNumber = 'AAA111'; Model = 'Test drive'; Manufacturer = 'Acme' } -At (Utc '2026-10-06T17:59:50Z')
$r = Invoke-UsbReconcile -State (St $preOff $boot0 @($B, $new)) -Entries @($B) -Log @($rawOff) -Now $now1 -BootAt $boot1
Check 'unplugged just before shutdown (log record): usb_removed at the log time, not at the boot' ($r.events.Count -eq 1 -and $r.events[0].kind -eq 'usb_removed' -and $r.events[0].at -eq '2026-10-06T17:59:50Z' -and $r.events[0].detail.source -eq 'log') ($r.events | ConvertTo-Json -Compress -Depth 5)
$r = Invoke-UsbReconcile -State (St $preOff $boot0 @($B, $new)) -Entries @($B, $new) -Log @($rawOff) -Now $now1 -BootAt $boot1
Check 'shutdown removal record of a device still plugged in: nothing' ($r.events.Count -eq 0) (Kinds $r)

# ---------- boot time and power-on (an early build read the boot time 11 h late on India-time PCs: every run was a "reboot") ----------
$ist = [TimeZoneInfo]::FindSystemTimeZoneById('India Standard Time')
$cimLocal = [datetime]::SpecifyKind([datetime]::new(2026, 10, 5, 0, 50, 52, 500), [DateTimeKind]::Local)
$bootIst = ConvertTo-UsbUtc $cimLocal $ist
Check 'boot time: a CIM local time on an India PC becomes the real UTC moment' ($bootIst -eq (Utc '2026-10-04T19:20:52.5Z') -and $bootIst.Kind -eq 'Utc') (ConvertTo-OrbitIso $bootIst)
Check 'boot time: the WMI string carries its own offset (+330 and -300)' ((ConvertTo-UsbUtc '20261005005052.500000+330') -eq (Utc '2026-10-04T19:20:52.5Z') -and (ConvertTo-UsbUtc '20261004142052.500000-300') -eq (Utc '2026-10-04T19:20:52.5Z'))
Check 'boot time: UTC stays UTC, junk is $null' ((ConvertTo-UsbUtc (Utc '2026-10-04T19:20:52Z')) -eq (Utc '2026-10-04T19:20:52Z') -and $null -eq (ConvertTo-UsbUtc 'junk') -and $null -eq (ConvertTo-UsbUtc $null))
$s1 = Utc '2026-10-05T03:00:00Z'
$r = Invoke-UsbReconcile -State (St $s1 $bootIst @($B)) -Entries @($B) -Now $s1.AddMinutes(1) -BootAt $bootIst.AddSeconds(1)
Check 'India PC, runs a minute apart (boot time jitters by 1 s): no power-on, nothing reported' (-not $r.powered_on -and -not $r.rebooted -and $r.events.Count -eq 0 -and $null -eq $r.power_on) (Kinds $r)
$r = Invoke-UsbReconcile -State (St $s1 $bootIst.AddMinutes(330) @($B)) -Entries @($B) -Now $s1.AddMinutes(1) -BootAt $bootIst
Check 'state saved by an early build (boot time 5:30 h off): no false power-on after the update' (-not $r.powered_on -and $r.events.Count -eq 0)
$realBoot = Get-UsbBootTime
Add-Type -Namespace OrbitUsbTest -Name Native -MemberDefinition '[DllImport("kernel32.dll")] public static extern ulong GetTickCount64();'
$upBoot = [datetime]::UtcNow.AddMilliseconds(-1 * [double]([OrbitUsbTest.Native]::GetTickCount64()))
Check 'real boot time on this PC: UTC, in the past, agrees with the uptime counter (2 min)' ($realBoot -and $realBoot.Kind -eq 'Utc' -and $realBoot -lt [datetime]::UtcNow -and [math]::Abs(($realBoot - $upBoot).TotalSeconds) -lt 120) ("boot {0}, uptime says {1}" -f (ConvertTo-OrbitIso $realBoot), (ConvertTo-OrbitIso $upBoot))
$nowReal = [datetime]::UtcNow
$r = Invoke-UsbReconcile -State (St $nowReal.AddSeconds(-60) $realBoot @($B)) -Entries @($B) -Now $nowReal -BootAt (Get-UsbBootTime)
Check 'real boot time, two runs a minute apart: no power-on (the audit blocker)' (-not $r.powered_on -and $r.events.Count -eq 0)

# System log marks: read by provider, id and named data
$mk = ConvertFrom-UsbPowerRecord -Provider 'Microsoft-Windows-Kernel-Boot' -Id 27 -Data @{ BootType = '1'; LoadOptions = 'x' } -At $now
Check 'Kernel-Boot 27: boot type 0 / 1 / 0x2 = boot / fast startup / hibernate' ($mk.how -eq 'fast_startup' -and (ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Boot' 27 @{ BootType = '0' } $now).how -eq 'boot' -and (ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Boot' 27 @{ BootType = '0x2' } $now).how -eq 'hibernate' -and $null -eq (ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Boot' 27 @{} $now))
Check 'Kernel-Power 107: state 5 = hibernate, 4 = sleep; other records are not marks' ((ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Power' 107 @{ TargetState = '5'; EffectiveState = '5' } $now).how -eq 'hibernate' -and (ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Power' 107 @{ TargetState = '4'; EffectiveState = '4'; WakeFromState = '4' } $now).how -eq 'sleep' -and $null -eq (ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Power' 42 @{ TargetState = '4' } $now) -and $null -eq (ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-General' 1 @{} $now))
$slOn = Utc '2026-10-06T13:00:00Z'
$mPT = ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Power-Troubleshooter' 1 @{ SleepTime = '2026-10-06T12:10:00.000000000Z'; WakeTime = '2026-10-06T13:00:00.250000000Z'; TargetState = '4'; EffectiveState = '4' } $slOn.AddSeconds(40)
Check 'Power-Troubleshooter 1: dated at its wake time (the record comes later), sleep' ($mPT.how -eq 'sleep' -and $mPT.at -eq $slOn.AddMilliseconds(250)) (ConvertTo-OrbitIso $mPT.at)
$ons = @(Get-UsbPowerOns -BootAt $boot1 -PrevBoot $boot0 -Marks @(@{ at = $boot1.AddSeconds(0.5); how = 'boot' }, @{ at = $boot1.AddSeconds(3); how = 'sleep' }) -SnapAt $t0 -Now $now1)
Check 'power-on marks seconds apart are one power-on, at the earliest, strongest kind' ($ons.Count -eq 1 -and $ons[0].at -eq $boot1 -and $ons[0].how -eq 'boot')
$ons = @(Get-UsbPowerOns -BootAt $boot0 -PrevBoot $boot0 -Marks @(@{ at = $t0.AddSeconds(-10); how = 'sleep' }) -SnapAt $t0 -Now $now)
Check 'a mark from before the last snapshot is not a new power-on' ($ons.Count -eq 0)

# Fast Startup: Windows 10/11 "Shut down" keeps LastBootUpTime; only Kernel-Boot 27 (boot type 1) shows the power-on.
$fsOn = Utc '2026-10-07T03:30:00Z'
$fsPlug = Ent '0781' '5567' 'FS0001' 'storage' 'Fast drive' $true ($fsOn.AddSeconds(15))
$fsMarks = @((ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Boot' 27 @{ BootType = '1' } $fsOn), (ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Power' 107 @{ TargetState = '5'; EffectiveState = '5' } $fsOn.AddSeconds(2)))
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B)) -Entries @($B, $fsPlug) -Now $fsOn.AddMinutes(2) -BootAt $boot0.AddSeconds(1) -PowerMarks $fsMarks -User 'PC\ravi'
$e = $r.events[0]
Check 'Fast Startup (boot time unchanged): plugged while off = usb_at_boot at the power-on, "while the PC was off"' ($r.powered_on -and -not $r.rebooted -and $r.events.Count -eq 1 -and $e.kind -eq 'usb_at_boot' -and $e.at -eq '2026-10-07T03:30:00Z' -and $e.detail.power_on -eq 'fast_startup' -and $e.detail.window_from -eq '2026-10-06T09:00:00Z' -and $null -eq $e.detail.user -and $e.title -like '*while the PC was off*') ($r.events | ConvertTo-Json -Compress -Depth 5)
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B, $A)) -Entries @($B, (Ent '0781' '5567' 'AAA111' 'storage' 'Test drive' $false (Utc '2026-10-06T08:00:00Z') ($fsOn.AddSeconds(6)))) -Now $fsOn.AddMinutes(2) -BootAt $boot0 -PowerMarks $fsMarks
Check 'Fast Startup: removed while off (Windows stamps it at the power-on) = usb_removed at the power-on with a window' ($r.events.Count -eq 1 -and $r.events[0].kind -eq 'usb_removed' -and $r.events[0].detail.source -eq 'boot' -and $r.events[0].at -eq '2026-10-07T03:30:00Z' -and $r.events[0].detail.power_on -eq 'fast_startup') ($r.events | ConvertTo-Json -Compress -Depth 5)
$hb = @(ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Boot' 27 @{ BootType = '2' } $fsOn)
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B)) -Entries @($B, $fsPlug) -Now $fsOn.AddMinutes(2) -BootAt $boot0 -PowerMarks $hb
Check 'hibernate: usb_at_boot "while the PC was hibernating (seen after hibernate)"' ($r.events.Count -eq 1 -and $r.events[0].detail.power_on -eq 'hibernate' -and $r.events[0].title -like '*while the PC was hibernating (seen after hibernate)') $r.events[0].title

# Sleep: plugged while asleep (arrives at the wake), plugged after the wake, keyboard pulled while asleep.
$snapS = Utc '2026-10-06T12:09:00Z'
$m107 = ConvertFrom-UsbPowerRecord 'Microsoft-Windows-Kernel-Power' 107 @{ TargetState = '4'; EffectiveState = '4' } $slOn.AddSeconds(3)
$slPlug = Ent '0781' '5567' 'SL0001' 'storage' 'Sleep drive' $true ($slOn.AddSeconds(4))
$slLate = Ent '0781' '5567' 'SL0002' 'storage' 'Later drive' $true ($slOn.AddSeconds(90))
$slGone = Ent '046d' 'c31c' 'BBB222' 'keyboard' 'Logitech K120' $false (Utc '2026-10-06T08:00:00Z') ($slOn.AddSeconds(5))
$r = Invoke-UsbReconcile -State (St $snapS $boot0 @($B)) -Entries @($slPlug, $slLate, $slGone) -Now $slOn.AddMinutes(2) -BootAt $boot0 -PowerMarks @($m107, $mPT) -User 'PC\ravi'
$byKind = @{}; foreach ($x in $r.events) { $byKind[$x.kind + '/' + $x.detail.name] = $x }
$a1 = $byKind['usb_at_boot/Sleep drive']; $c1 = $byKind['usb_connected/Later drive']; $k1 = $byKind['usb_removed/Logitech K120']
Check 'sleep: plugged while asleep = usb_at_boot at the wake, "after sleep"' ($r.powered_on -and $a1 -and $a1.at -eq '2026-10-06T13:00:00Z' -and $a1.detail.power_on -eq 'sleep' -and $a1.title -like '*while the PC was asleep (seen after sleep)' -and $a1.detail.window_from -eq '2026-10-06T12:09:00Z') ($r.events | ConvertTo-Json -Compress -Depth 5)
Check 'sleep: plugged 90 s after the wake = usb_connected at its own time, with the user' ($c1 -and $c1.at -eq '2026-10-06T13:01:30Z' -and $c1.detail.source -eq 'registry' -and $c1.detail.user -eq 'PC\ravi')
Check 'sleep: keyboard pulled while asleep = usb_removed at the wake, not at the resume stamp' ($k1 -and $k1.at -eq '2026-10-06T13:00:00Z' -and $k1.detail.source -eq 'boot' -and $k1.detail.power_on -eq 'sleep' -and $r.events.Count -eq 3)
$r = Invoke-UsbReconcile -State (St $snapS $boot0 @($B)) -Entries @($B) -Now $slOn.AddMinutes(2) -BootAt $boot0 -PowerMarks @($m107, $mPT)
Check 'sleep with no change: nothing' ($r.powered_on -and $r.events.Count -eq 0)

# Unplug times: each unplug keeps its own time and key (the early build dated them all at the boot time: one per device per day)
$u1 = Ent '0781' '5567' 'AAA111' 'storage' 'Test drive' $false (Utc '2026-10-06T09:00:40Z') (Utc '2026-10-06T09:05:20Z')
$u2 = Ent '0781' '5567' 'AAA111' 'storage' 'Test drive' $false (Utc '2026-10-06T13:09:00Z') (Utc '2026-10-06T13:10:20Z')
$rU1 = Invoke-UsbReconcile -State (St (Utc '2026-10-06T09:05:00Z') $boot0 @($new)) -Entries @($u1) -Now (Utc '2026-10-06T09:06:00Z') -BootAt $boot0.AddSeconds(1)
$rU2 = Invoke-UsbReconcile -State (St (Utc '2026-10-06T13:10:00Z') $boot0 @($new)) -Entries @($u2) -Now (Utc '2026-10-06T13:11:00Z') -BootAt $boot0
Check 'two unplugs of one drive on one day: own times, source registry, different keys' ($rU1.events.Count -eq 1 -and $rU2.events.Count -eq 1 -and $rU1.events[0].at -eq '2026-10-06T09:05:20Z' -and $rU2.events[0].at -eq '2026-10-06T13:10:20Z' -and $rU1.events[0].detail.source -eq 'registry' -and $rU2.events[0].detail.source -eq 'registry' -and $rU1.events[0].key -ne $rU2.events[0].key -and $null -eq $rU1.events[0].detail.power_on)

# Unseen
$ghostOff = Ent '13fe' '4100' 'EEE555' 'storage' 'Short stick' $false (Utc '2026-10-07T03:40:00Z') (Utc '2026-10-07T03:41:10Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @($B)) -Entries @($B, $ghostOff) -Now (Utc '2026-10-07T03:45:00Z') -BootAt $boot1
$e = $r.events[0]
Check 'after a reboot: plugged and removed while Orbit was not watching = usb_unseen with registry times' ($r.events.Count -eq 1 -and $e.kind -eq 'usb_unseen' -and $e.detail.window_from -eq '2026-10-07T03:40:00Z' -and $e.detail.window_to -eq '2026-10-07T03:41:10Z') ($r.events | ConvertTo-Json -Compress -Depth 5)
$r2 = Invoke-UsbReconcile -State @{ snapshot_at = (Utc '2026-10-07T03:45:00Z'); boot_at = $boot1; present = $r.present; seen_ghost = $r.seen_ghost; bookmarks = @{}; setup = $null; pending = @() } -Entries @($B, $ghostOff) -Now (Utc '2026-10-07T03:46:00Z') -BootAt $boot1
Check 'usb_unseen is not repeated' ($r2.events.Count -eq 0)
$ghostQuick = Ent '13fe' '4100' 'FFF666' 'storage' 'Quick stick' $false (Utc '2026-10-06T09:00:20Z') (Utc '2026-10-06T09:00:50Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @()) -Entries @($ghostQuick) -Now $now -BootAt $boot0
Check 'normal run (watching): plugged and removed within a minute = connected + removed with the real times' ((Kinds $r) -eq 'usb_connected,usb_removed' -and $r.events[0].at -eq '2026-10-06T09:00:20Z' -and $r.events[1].at -eq '2026-10-06T09:00:50Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @()) -Entries @($ghostQuick) -Now (Utc '2026-10-06T09:30:00Z') -BootAt $boot0
Check 'agent stopped for a while (gap): usb_unseen' ($r.gap -and (Kinds $r) -eq 'usb_unseen')
$old = Ent '13fe' '4100' 'GGG777' 'storage' 'Old stick' $false (Utc '2026-10-05T08:00:00Z') (Utc '2026-10-05T08:10:00Z')
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @()) -Entries @($old) -Now $now -BootAt $boot0
Check 'registry history older than the last snapshot: ignored' ($r.events.Count -eq 0)

# Internal devices and log records of internal devices
$cam = Ent '04f2' 'b6d0' 'CAM1' 'camera' 'Integrated Camera' $true $null $null $true
$camRaw = ConvertFrom-UsbLogRecord -Log 'pnp' -Id 410 -Data @{ DeviceInstanceId = 'USB\VID_04F2&PID_B6D0\CAM1' } -At $now
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @()) -Entries @($cam) -Log @($camRaw) -Now $now -BootAt $boot0
Check 'built-in device: no event from the present set or the logs' ($r.events.Count -eq 0 -and $r.present.Count -eq 0)

# Many events keep their order
$x1 = Ent '0781' '0001' 'X1'; $x2 = Ent '0781' '0002' 'X2'
$r = Invoke-UsbReconcile -State (St $t0 $boot0 @()) -Entries @($x1, $x2) -Now $now -BootAt $boot0
Check 'two new devices: two events with different keys' ($r.events.Count -eq 2 -and $r.events[0].key -ne $r.events[1].key)
Check 'event key is short and stable' ($r.events[0].key.Length -lt 100 -and $r.events[0].key -match '^usb:connected:0781[0-9a-f]{4}:[0-9a-f]{12}:\d+$') $r.events[0].key
$rA = Invoke-UsbReconcile -State (St $t0 $boot0 @()) -Entries @($x1, $x2) -Now $now -BootAt $boot0
Check 'same input gives the same keys' ($rA.events[0].key -eq $r.events[0].key)

# ---------- event log records ----------
$rec = ConvertFrom-UsbLogRecord -Log 'partition' -Id 1006 -Data @{ BusType = '7'; Capacity = '32010928128'; PartitionTableBytes = '512'; Vbr0Bytes = '512'; Manufacturer = 'SanDisk'; Model = 'Cruzer Blade'; SerialNumber = '4C530001230101112345' } -At $now
Check 'partition 1006 arrival -> connect with size and serial' ($rec.op -eq 'connect' -and $rec.size -eq 32010928128 -and $rec.mkeys[0] -eq '4c530001230101112345' -and $rec.class -eq 'storage')
Check 'partition 1006 with capacity 0 -> remove' ((ConvertFrom-UsbLogRecord -Log 'partition' -Id 1006 -Data @{ BusType = '7'; Capacity = '0'; SerialNumber = 'X' } -At $now).op -eq 'remove')
Check 'partition 1006 of an internal disk (BusType 17) is ignored' ($null -eq (ConvertFrom-UsbLogRecord -Log 'partition' -Id 1006 -Data @{ BusType = '17'; Capacity = '1000'; PartitionTableBytes = '512' } -At $now))
Check 'partition 1006 with a blank table (not removal) is left to the other layers' ($null -eq (ConvertFrom-UsbLogRecord -Log 'partition' -Id 1006 -Data @{ BusType = '7'; Capacity = '1000'; PartitionTableBytes = '0'; Vbr0Bytes = '0' } -At $now))
Check 'kernel-pnp 410 / 420 on USBSTOR' ((ConvertFrom-UsbLogRecord -Log 'pnp' -Id 410 -Data @{ DeviceInstanceId = 'USBSTOR\Disk&Ven_HP&Prod_USB_Flash_Drive&Rev_2.00\25123046851539&0' } -At $now).vendor -eq 'HP' -and (ConvertFrom-UsbLogRecord -Log 'pnp' -Id 420 -Data @{ DeviceInstanceId = 'USB\VID_0781&PID_5567\AAA' } -At $now).op -eq 'remove')
Check 'kernel-pnp: interface children (MI_) and PCI devices are ignored' ($null -eq (ConvertFrom-UsbLogRecord -Log 'pnp' -Id 410 -Data @{ DeviceInstanceId = 'USB\VID_046D&PID_C52B&MI_00\7&1&0&0000' } -At $now) -and $null -eq (ConvertFrom-UsbLogRecord -Log 'pnp' -Id 410 -Data @{ DeviceInstanceId = 'PCI\VEN_8086&DEV_1' } -At $now))
$sec = ConvertFrom-UsbLogRecord -Log 'security' -Id 6416 -Data @{ DeviceId = 'USB\VID_0781&PID_5567\AAA111'; SubjectUserName = 'ravi'; SubjectDomainName = 'PC' } -At $now
Check 'security 6416 carries the user (machine accounts are not users)' ($sec.user -eq 'PC\ravi' -and $null -eq (ConvertFrom-UsbLogRecord -Log 'security' -Id 6416 -Data @{ DeviceId = 'USB\VID_0781&PID_5567\AAA111'; SubjectUserName = 'PC$'; SubjectDomainName = 'WORKGROUP' } -At $now).user)
Check 'driver frameworks 2003 -> connect' ((ConvertFrom-UsbLogRecord -Log 'umdf' -Id 2003 -Data @{ InstanceId = 'USB\VID_0781&PID_5567\AAA111' } -At $now).op -eq 'connect')
$xml = '<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System><EventID>6416</EventID></System><EventData><Data Name="DeviceId">USB\VID_0781&amp;PID_5567\AAA111</Data><Data Name="SubjectUserName">ravi</Data></EventData></Event>'
$xd = Get-UsbEventData $xml
Check 'event xml: named data' ($xd['DeviceId'] -eq 'USB\VID_0781&PID_5567\AAA111' -and $xd['SubjectUserName'] -eq 'ravi')
$xml2 = '<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System><EventID>2003</EventID></System><UserData><UMDFHostDeviceRequest xmlns="x"><InstanceId>USB\VID_0781&amp;PID_5567\AAA111</InstanceId></UMDFHostDeviceRequest></UserData></Event>'
Check 'event xml: user data leaf elements' ((Get-UsbEventData $xml2)['InstanceId'] -eq 'USB\VID_0781&PID_5567\AAA111')

# ---------- state file ----------
$sf = Join-Path $tmp 'state\usb-state.json'
$st = @{ snapshot_at = $now; boot_at = $boot0; present = @{ $new.devid = $new }; seen_ghost = @{ 'x|y' = '2026-10-06T09:00:00Z' }; bookmarks = @{ 'Microsoft-Windows-Partition/Diagnostic' = [int64]1234 }; power_bm = [int64]82114; setup = @{ at = $now; ok = [ordered]@{ audit_pnp = $true } }; pending = @() }
Save-UsbState $sf $st
$back = Read-UsbState $sf
Check 'state: round trip keeps the present set, bookmarks, times' ($back -and $back.snapshot_at -eq $now -and $back.boot_at -eq $boot0 -and $back.power_bm -eq 82114 -and $back.present.ContainsKey($new.devid) -and $back.present[$new.devid].serial -eq 'AAA111' -and $back.bookmarks['Microsoft-Windows-Partition/Diagnostic'] -eq 1234 -and $back.present[$new.devid].arrival -eq $new.arrival -and $back.present[$new.devid].mkeys[0] -eq 'aaa111')
[IO.File]::WriteAllText($sf, '{broken')
Check 'state: a damaged file is the same as no file' ($null -eq (Read-UsbState $sf))

# ---------- daily setup (mock) ----------
$calls = New-Object System.Collections.ArrayList
$mockNew = { param($exe, $a) [void]$calls.Add("$([IO.Path]::GetFileName($exe)) $a"); if ($a -like 'gl *') { return @{ code = 0; out = "enabled: false`nmaxSize: 1052672" } }; return @{ code = 0; out = '' } }
$ok = Invoke-UsbSetup -Native $mockNew
Check 'setup: enables the log, enlarges both logs, sets the audit policy by GUID' ($ok.driverframeworks_log -and $ok.partition_log_size -and $ok.pnp_log_size -and $ok.audit_pnp -and
    @($calls | Where-Object { $_ -like 'wevtutil.exe sl Microsoft-Windows-DriverFrameworks-UserMode/Operational /e:true' }).Count -eq 1 -and
    @($calls | Where-Object { $_ -like '*sl Microsoft-Windows-Partition/Diagnostic /ms:8388608' }).Count -eq 1 -and
    @($calls | Where-Object { $_ -like 'auditpol.exe /set /subcategory:"{0CCE9248-69AE-11D9-BED3-505054503030}" /success:enable' }).Count -eq 1) ($calls -join ' | ')
$calls.Clear()
$mockDone = { param($exe, $a) [void]$calls.Add("$([IO.Path]::GetFileName($exe)) $a"); if ($a -like 'gl *') { return @{ code = 0; out = "enabled: true`nmaxSize: 16777216" } }; return @{ code = 0; out = '' } }
$ok = Invoke-UsbSetup -Native $mockDone
Check 'setup: already right = no change commands (idempotent)' ($ok.driverframeworks_log -and $ok.partition_log_size -and @($calls | Where-Object { $_ -like 'wevtutil.exe sl *' }).Count -eq 0) ($calls -join ' | ')
$mockFail = { param($exe, $a) return @{ code = 5; out = '' } }
$ok = Invoke-UsbSetup -Native $mockFail
Check 'setup: access denied is reported, not thrown' (-not $ok.driverframeworks_log -and -not $ok.audit_pnp)

# ---------- one real run (read-only: -NoSetup, temp folder) ----------
$sf2 = Join-Path $tmp 'real-state.json'
$a = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $script, '-NoSetup', '-StateFile', $sf2)
$ErrorActionPreference = 'Continue'
$sw = [Diagnostics.Stopwatch]::StartNew(); $o1 = (& powershell.exe @a 2>&1 | ForEach-Object { [string]$_ }) -join "`n"; $sw.Stop()
$o2 = (& powershell.exe @a 2>&1 | ForEach-Object { [string]$_ }) -join "`n"
$ErrorActionPreference = 'Stop'
$j1 = $null; $j2 = $null
try { $j1 = $o1 | ConvertFrom-Json; $j2 = $o2 | ConvertFrom-Json } catch { }
$st2 = Read-UsbState $sf2
Check 'real run: valid JSON, no error field, state file written with the System log bookmark' ($j1 -and $j2 -and $j1.v -eq 1 -and -not $j1.error -and -not $j2.error -and $st2 -and $null -ne $st2.power_bm) ("$o1`n$o2")
# The first run is a baseline: only log records of the last 10 minutes can give events, never a "seen at boot".
Check 'real run: first run is a baseline (no power-on events)' ($j1 -and @($j1.events | Where-Object { $_.kind -eq 'usb_at_boot' -or $_.detail.source -eq 'boot' }).Count -eq 0) $o1
$outBoot = if ($j2) { ConvertFrom-UsbIso $j2.power.boot_at } else { $null }
Check 'real run: boot time in the output is the real UTC boot time (3 s)' ($outBoot -and [math]::Abs(($outBoot - $realBoot).TotalSeconds) -lt 3 -and $j2.power.log -eq 'ok') ("{0} vs {1}" -f $(if ($j2) { $j2.power.boot_at }), (ConvertTo-OrbitIso $realBoot))
Check 'real run: second run a moment later sees no power-on and no boot-dated event (the audit blocker)' ($j2 -and $null -eq $j2.power.on_at -and @($j2.events | Where-Object { $_.kind -eq 'usb_at_boot' -or $_.detail.source -eq 'boot' }).Count -eq 0) $o2
Check ("real run: finished in {0} ms (< 9000)" -f $sw.ElapsedMilliseconds) ($sw.ElapsedMilliseconds -lt 9000)
# The System log reader on this PC: finds the last boot's Kernel-Boot 27 mark when the boot is recent enough to read back to.
$pm = Read-UsbPowerMarks -Since ([datetime]::UtcNow.AddMinutes(-3)) -Bookmark $null -Clock ([Diagnostics.Stopwatch]::StartNew()) -BudgetMs 3000
Check 'System log marks: readable, newest record id known' ($pm.status -eq 'ok' -and $null -ne $pm.top) ($pm | ConvertTo-Json -Compress -Depth 4)
if ($realBoot -and ([datetime]::UtcNow - $realBoot).TotalDays -lt 4) {
    $pb = Read-UsbPowerMarks -Since $realBoot.AddMinutes(-1) -Bookmark $null -Clock ([Diagnostics.Stopwatch]::StartNew()) -BudgetMs 5000
    $bm = @($pb.marks | Where-Object { [math]::Abs(($_.at - $realBoot).TotalSeconds) -lt 30 })
    Check 'System log marks: the last boot is found as Kernel-Boot 27 "boot" within 30 s of the boot time' ($bm.Count -ge 1 -and $bm[0].how -eq 'boot') ($pb.marks | ForEach-Object { '{0} {1}' -f (ConvertTo-OrbitIso $_.at), $_.how })
    $pc = Read-UsbPowerMarks -Since $realBoot.AddMinutes(-1) -Bookmark $pb.top -Clock ([Diagnostics.Stopwatch]::StartNew()) -BudgetMs 3000
    Check 'System log marks: with a bookmark only newer records are read' (@($pc.marks).Count -eq 0 -and $pc.top -ge $pb.top)
} else { Write-Host 'skip  System log boot mark (last boot more than 4 days ago)' }

# ---------- the signed-in user, cheap on RDP servers (SERVER timed out, 15 Oct) ----------
$asked = @{ n = 0 }
$own = { param($procId) $asked.n++; [pscustomobject]@{ Domain = 'OFFICE'; User = 'ravi' } }
$noConsole = { $null }
Check 'user: the console user comes first' ((Get-UsbCurrentUser -Console { 'OFFICE\amit' } -Explorers { throw 'not asked' } -Owner $own) -eq 'OFFICE\amit')
Check 'user: one desktop session -> its owner (two explorer windows in it are fine)' ((Get-UsbCurrentUser -Console $noConsole -Explorers { @(@{ id = 10; session = 2 }, @{ id = 11; session = 2 }) } -Owner $own) -eq 'OFFICE\ravi' -and $asked.n -eq 1)
$asked.n = 0
Check 'user: desktops in several sessions (RDP server) -> nobody, and no owner is asked' ($null -eq (Get-UsbCurrentUser -Console $noConsole -Explorers { @(@{ id = 10; session = 2 }, @{ id = 20; session = 3 }) } -Owner $own) -and $asked.n -eq 0)
Check 'user: no desktop -> nobody' ($null -eq (Get-UsbCurrentUser -Console $noConsole -Explorers { @() } -Owner $own))
Check 'user: a WMI error -> nobody, never throws' ($null -eq (Get-UsbCurrentUser -Console { throw 'x' } -Explorers { @(@{ id = 1; session = 1 }) } -Owner { throw 'timeout' }))
Check 'disks are read only with USB storage plugged in' ((Test-UsbHasStorage @(@{ id = 'USBSTOR\Disk&Ven_X\1&0'; service = 'disk'; present = $true })) -and (Test-UsbHasStorage @(@{ id = 'USB\VID_0781&PID_5567\1'; service = 'UASPStor'; present = $true })) -and -not (Test-UsbHasStorage @(@{ id = 'USB\VID_046D&PID_C52B\1'; service = 'HidUsb'; present = $true }, @{ id = 'USBSTOR\Disk&Ven_X\2&0'; service = 'disk'; present = $false })))

Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
if ($fail -gt 0) { Write-Host "`n$fail FAILED" -ForegroundColor Red; exit 1 }
Write-Host "`nAll usb tests passed"
