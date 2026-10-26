# usb.ps1 - Zabbix key orbit.usb (every 1 min). USB and peripheral events, including devices plugged in while the PC was off.
# Output: {v, events:[{kind, at, title, detail:{...}, key}], present, setup, logs, error}, oldest event first, at most -MaxEvents.
# Kinds: usb_connected | usb_removed | usb_at_boot | usb_unseen (docs/usb-events.md). `key` is stable, the backend keeps each key once.
#
# Three layers, merged so one plug is reported once:
#   A  event logs, read by record-id bookmark (original timestamps): Partition/Diagnostic 1006, Kernel-PnP 400/410/420,
#      DriverFrameworks-UserMode 2003/2100/2101 (enabled by the daily setup), Security 6416 (needs the audit policy the setup turns on).
#   B  the present set (PnP): what is plugged in now, compared with the set saved at the previous run.
#   C  reconciliation: after a power-on, devices present now but not in the last snapshot are "usb_at_boot" (plugged while the PC
#      was off, asleep or hibernating; the time is a window). Devices the registry says arrived after the last snapshot but are
#      gone now are "usb_unseen" (or a connected + removed pair when Orbit was watching), with the times Windows kept.
# Power-on = a real boot (LastBootUpTime, converted to UTC with the PC's own zone) or, from the System log, a start after Fast
# Startup (Kernel-Boot 27 boot type 1), a resume from hibernate (boot type 2) or from sleep (Kernel-Power 107, Power-Troubleshooter
# 1). Fast Startup, hibernate and sleep leave LastBootUpTime unchanged, so the System log is the only way to see them.
# State: <data dir>\state\usb-state.json (inherits the data folder's SYSTEM + Administrators ACL).
# Once a day (SYSTEM / admin only): enables the DriverFrameworks log, enlarges the two PnP logs to 8 MB and turns on the
# "Plug and Play Events" audit policy. The result is in the output ("setup"). Never throws: problems go to "error".
# Dot-sourced by tests/Test-Usb.ps1 with -NoRun (functions only).
# -KeepPending: the Orbit Live task (updater\OrbitLive.ps1) runs this at once on a plug and pushes the events to Orbit itself.
# Its events stay in the state's "pending" list too, so the next Zabbix run reports them again (the backend keeps each key
# once): a push that never arrives loses nothing. One run at a time: state\usb-state.lock (a Zabbix run waits up to 5 s and
# then runs anyway, as before; a -KeepPending run gives up and prints no events).

param(
    [int]$MaxEvents = 50, [int]$BudgetMs = 9000, [int]$GapMinutes = 5, [int]$BootGraceSeconds = 120, [int]$ResumeGraceSeconds = 45,
    [int]$FirstRunMinutes = 10, [switch]$NoRun, [switch]$NoSetup, [string]$StateFile, [switch]$KeepPending
)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

# ================================================================ pure helpers

function ConvertFrom-UsbIso { param($Text)
    if ($null -eq $Text -or -not [string]$Text) { return $null }
    try {
        $st = [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal
        return [datetime]::Parse([string]$Text, [Globalization.CultureInfo]::InvariantCulture, $st)
    } catch { return $null }
}

function Get-UsbHash { param([string]$Text)
    $sha = [Security.Cryptography.SHA1]::Create()
    return -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text))[0..5] | ForEach-Object { $_.ToString('x2') })
}

function Get-UsbClip { param($Value, [int]$Max = 128)
    if ($null -eq $Value) { return $null }
    $t = ([string]$Value).Replace([string][char]0, '').Trim()
    if (-not $t -or $t -eq 'NULL') { return $null }
    if ($t.Length -gt $Max) { $t = $t.Substring(0, $Max) }
    return $t
}

function Test-UsbUniqueSerial { param([string]$Tail)
    # Windows makes up the instance id of a device without a serial number: "6&2a1b3c4d&0&1" (2nd character is '&').
    if (-not $Tail -or $Tail.Length -lt 2) { return $false }
    return ($Tail[1] -ne '&')
}

$script:UsbVendors = @{
    '046d' = 'Logitech'; '0781' = 'SanDisk'; '058f' = 'Alcor'; '090c' = 'Silicon Motion'; '0951' = 'Kingston'; '13fe' = 'Kingston'
    '0930' = 'Toshiba'; '054c' = 'Sony'; '18d1' = 'Google'; '04e8' = 'Samsung'; '05ac' = 'Apple'; '0bda' = 'Realtek'; '04f2' = 'Chicony'
    '413c' = 'Dell'; '03f0' = 'HP'; '17ef' = 'Lenovo'; '045e' = 'Microsoft'; '04b8' = 'Epson'; '04a9' = 'Canon'; '04f9' = 'Brother'
    '0a5c' = 'Broadcom'; '8087' = 'Intel'; '152d' = 'JMicron'; '174c' = 'ASMedia'; '1058' = 'Western Digital'; '0bc2' = 'Seagate'
    '12d1' = 'Huawei'; '2717' = 'Xiaomi'; '22b8' = 'Motorola'; '0b05' = 'ASUS'; '1532' = 'Razer'; '0c45' = 'Microdia'; '046a' = 'Cherry'
    '0e0f' = 'VMware'; '80ee' = 'VirtualBox'; '2109' = 'VIA Labs'; '05e3' = 'Genesys Logic'; '0424' = 'Microchip'; '1a40' = 'Terminus'
}

function Split-UsbInstanceId { param([string]$Id)
    # "USB\VID_0781&PID_5567\4C53..." / "USBSTOR\Disk&Ven_SanDisk&Prod_Cruzer_Blade&Rev_1.00\4C53...&0" -> parts + match mkeys.
    $r = [ordered]@{ id = $Id; bus = $null; vid = $null; pid = $null; mi = $null; tail = $null; vendor = $null; product = $null; mkeys = @(); unique = $false }
    if (-not $Id) { return $r }
    if ($Id -match '^(USB|HID)\\VID_([0-9A-Fa-f]{4})&PID_([0-9A-Fa-f]{4})(&MI_([0-9A-Fa-f]{2}))?\\(.+)$') {
        $r.bus = $Matches[1].ToUpperInvariant(); $r.vid = $Matches[2].ToLowerInvariant(); $r.pid = $Matches[3].ToLowerInvariant()
        if ($Matches[5]) { $r.mi = $Matches[5] }
        $r.tail = $Matches[6]; $r.unique = Test-UsbUniqueSerial $r.tail
        $r.mkeys = @($r.tail.ToLowerInvariant())
    } elseif ($Id -match '^USBSTOR\\([^\\]*)\\(.+)$') {
        $r.bus = 'USBSTOR'; $first = $Matches[1]; $r.tail = $Matches[2]
        if ($first -match 'Ven_([^&]*)&Prod_([^&]*)') {
            $r.vendor = Get-UsbClip ($Matches[1] -replace '_', ' ') 64
            $r.product = Get-UsbClip ($Matches[2] -replace '_', ' ') 128
        }
        $r.unique = Test-UsbUniqueSerial $r.tail
        $r.mkeys = @(($r.tail -replace '&\d+$', '').ToLowerInvariant())   # the "&0" is the LUN
    }
    return $r
}

function Get-UsbClass { param([object[]]$Hints, [string]$Name)
    # Hints: @{ class; service; id } of the device and its children (interfaces, HID, USBSTOR). First match wins.
    $cls = @(); $svc = @(); $storId = $false
    foreach ($h in @($Hints)) {
        if ($null -eq $h) { continue }
        $cls += ([string]$h.class).ToLowerInvariant(); $svc += ([string]$h.service).ToLowerInvariant()
        if (([string]$h.id) -like 'USBSTOR\*') { $storId = $true }
    }
    $n = [string]$Name
    if ($storId -or $svc -contains 'usbstor' -or $svc -contains 'uaspstor' -or $cls -contains 'diskdrive') { return 'storage' }
    if ($cls -contains 'wpd' -or $svc -contains 'wudfwpdmtp' -or $n -match '(?i)\bMTP\b|iPhone|Android|Portable Device') { return 'phone' }
    if ($cls -contains 'keyboard' -or $svc -contains 'kbdhid' -or $n -match '(?i)\bkeyboard\b') { return 'keyboard' }
    if ($cls -contains 'mouse' -or $svc -contains 'mouhid' -or $n -match '(?i)\bmouse\b') { return 'mouse' }
    if ($cls -contains 'printer' -or $cls -contains 'printqueue' -or $svc -contains 'usbprint') { return 'printer' }
    if ($cls -contains 'camera' -or $cls -contains 'image' -or $svc -contains 'usbvideo') { return 'camera' }
    if ($cls -contains 'media' -or $cls -contains 'audioendpoint' -or $svc -contains 'usbaudio' -or $svc -contains 'usbaudio2') { return 'audio' }
    if ($cls -contains 'net' -or $svc -contains 'rndiscmp' -or $svc -contains 'usbrndis6') { return 'network' }
    if ($svc -contains 'usbhub' -or $svc -contains 'usbhub3' -or $n -match '(?i)\bhub\b') { return 'hub' }
    return 'other'
}

function New-UsbEntry { param([hashtable]$F)
    # One physical USB device. Every field is always present (strict mode).
    $e = [ordered]@{
        devid = $null; node = $null; class = 'other'; name = $null; vendor = $null; product = $null; vid = $null; pid = $null
        serial = $null; unique_serial = $false; size_bytes = $null; drive = $null; label = $null; fs = $null
        present = $false; internal = $false; arrival = $null; removal = $null; mkeys = @()
    }
    foreach ($k in $F.Keys) { $e[$k] = $F[$k] }
    if (-not $e.devid) {
        if ($e.vid) { $e.devid = ('{0}:{1}:{2}' -f $e.vid, $e.pid, ([string]$e.serial).ToLowerInvariant()) }
        else { $e.devid = ([string]$e.node).ToLowerInvariant() }
    }
    return $e
}

function Join-UsbNodes { param([object[]]$Nodes, [object[]]$Disks = @())
    # Node facts (@{id; class; service; name; mfg; parentPrefix; caps; arrival; removal; present}) + disk facts
    # (@{mkeys; size; drive; label; fs; vendor; model}) -> one entry per physical USB device (the USB\VID_ node).
    $Nodes = @($Nodes | Where-Object { $null -ne $_ }); $Disks = @($Disks | Where-Object { $null -ne $_ })
    $out = New-Object System.Collections.ArrayList
    $used = New-Object System.Collections.ArrayList
    foreach ($p in $Nodes) {
        if ($p.id -notmatch '^USB\\VID_([0-9A-Fa-f]{4})&PID_([0-9A-Fa-f]{4})\\([^\\]+)$') { continue }
        $vid = $Matches[1].ToLowerInvariant(); $pidHex = $Matches[2].ToLowerInvariant(); $tail = $Matches[3]
        $mkeys = @($tail.ToLowerInvariant())
        if ($p.parentPrefix) { $mkeys += ([string]$p.parentPrefix).ToLowerInvariant() }
        $tag = ('vid_{0}&pid_{1}' -f $vid, $pidHex)
        $isPresent = [bool]$p.present
        $sib = @($Nodes | Where-Object { $_.id -ne $p.id -and [bool]$_.present -eq $isPresent -and ([string]$_.id).ToLowerInvariant().Contains($tag) })
        $kids = @()
        foreach ($n in $Nodes) {
            if (([string]$n.id) -notlike 'USBSTOR\*' -or [bool]$n.present -ne $isPresent) { continue }
            foreach ($k in @((Split-UsbInstanceId $n.id).mkeys)) { if ($mkeys -contains $k) { $kids += $n; break } }
        }
        $hints = @(@{ class = $p.class; service = $p.service; id = $p.id }) + @($sib + $kids | ForEach-Object { @{ class = $_.class; service = $_.service; id = $_.id } })
        $class = Get-UsbClass -Hints $hints -Name $p.name
        $bt = (@($hints | Where-Object { ([string]$_.class) -ieq 'bluetooth' }).Count -gt 0) -or ([string]$p.name -match '(?i)bluetooth')
        $vendor = $null; $product = $null
        $kid = @($kids)[0]
        if ($kid) { $ks = Split-UsbInstanceId $kid.id; $vendor = $ks.vendor; $product = $ks.product }
        $dsk = @($Disks | Where-Object { $d = $_; @(@($d.mkeys) | Where-Object { $mkeys -contains $_ }).Count -gt 0 })
        foreach ($d in $dsk) { [void]$used.Add($d) }
        if (-not $vendor -and $dsk.Count -gt 0) { $vendor = $dsk[0].vendor }
        if (-not $product -and $dsk.Count -gt 0) { $product = $dsk[0].model }
        if (-not $vendor) { $vendor = $p.mfg }
        if (-not $vendor -and $script:UsbVendors.ContainsKey($vid)) { $vendor = $script:UsbVendors[$vid] }
        if (-not $product) { $product = $p.name }
        $name = (@($vendor, $product) | Where-Object { $_ } | Select-Object -Unique) -join ' '
        if ($product -and $vendor -and ([string]$product).StartsWith([string]$vendor, [StringComparison]::OrdinalIgnoreCase)) { $name = [string]$product }
        if (-not $name) { $name = ('USB device {0}:{1}' -f $vid, $pidHex) }
        $removable = $null
        if ($null -ne $p.caps) { $removable = (([int]$p.caps -band 4) -ne 0) }
        $internal = $false
        if ($null -ne $removable) { $internal = -not $removable }
        elseif ($class -eq 'hub' -or $bt) { $internal = $true }
        if ($name -match '(?i)root hub|host controller') { $internal = $true }
        $f = @{ node = $p.id; class = $class; name = (Get-UsbClip $name 128); vendor = (Get-UsbClip $vendor 64); product = (Get-UsbClip $product 128)
            vid = $vid; pid = $pidHex; serial = (Get-UsbClip $tail 128); unique_serial = (Test-UsbUniqueSerial $tail)
            present = $isPresent; internal = $internal; arrival = $p.arrival; removal = $p.removal; mkeys = $mkeys }
        $e = New-UsbEntry $f
        if ($dsk.Count -gt 0) { Set-UsbDiskFields $e $dsk }
        [void]$out.Add($e)
    }
    # One USB disk with no match and exactly one storage device without a disk: the same device (UASP names differ).
    $loose = @($Disks | Where-Object { $used -notcontains $_ })
    $bare = @($out | Where-Object { $_.class -eq 'storage' -and $_.present -and $null -eq $_.size_bytes })
    if ($loose.Count -eq 1 -and $bare.Count -eq 1) { Set-UsbDiskFields $bare[0] $loose }
    return @($out)
}

function Set-UsbDiskFields { param($Entry, [object[]]$Disks)
    $size = [int64]0
    $letters = @()
    foreach ($d in $Disks) {
        if ($null -ne $d.size -and [int64]$d.size -gt $size) { $size = [int64]$d.size }
        if ($d.drive) { $letters += [string]$d.drive; if (-not $Entry.label -and $d.label) { $Entry.label = Get-UsbClip $d.label 64 }; if (-not $Entry.fs -and $d.fs) { $Entry.fs = Get-UsbClip $d.fs 16 } }
    }
    if ($size -gt 0) { $Entry.size_bytes = $size }
    if ($letters.Count -gt 0) { $Entry.drive = ($letters -join ',') }
    if (-not $Entry.vendor -and $Disks[0].vendor) { $Entry.vendor = Get-UsbClip $Disks[0].vendor 64 }
}

function Get-UsbClassLabel { param($Entry)
    switch ([string]$Entry.class) {
        'storage' { if ($null -ne $Entry.size_bytes -and [int64]$Entry.size_bytes -gt 128e9) { return 'USB disk' }; return 'Pen drive' }
        'phone' { return 'Phone' } 'keyboard' { return 'Keyboard' } 'mouse' { return 'Mouse' } 'printer' { return 'Printer' }
        'camera' { return 'Camera' } 'audio' { return 'Audio device' } 'network' { return 'USB network adapter' } 'hub' { return 'USB hub' }
        default { return 'USB device' }
    }
}

function Get-UsbTitle { param([string]$Kind, $Entry, $User, $PowerOn = $null)
    $size = ''
    if ($null -ne $Entry.size_bytes -and [int64]$Entry.size_bytes -gt 0) { $size = ' {0} GB' -f ([math]::Round([int64]$Entry.size_bytes / 1e9, 1)) }
    $what = '{0} {1}{2}' -f (Get-UsbClassLabel $Entry), $Entry.name, $size
    $u = ''
    if ($User) { $u = ' (user {0})' -f (([string]$User -split '\\')[-1]) }
    switch ($Kind) {
        'usb_connected' { return "$what plugged in$u" }
        'usb_removed' { return "$what unplugged$u" }
        'usb_at_boot' {
            if ($PowerOn -eq 'sleep') { return "$what was plugged in while the PC was asleep (seen after sleep)" }
            if ($PowerOn -eq 'hibernate') { return "$what was plugged in while the PC was hibernating (seen after hibernate)" }
            return "$what was plugged in while the PC was off (seen at boot)"
        }
        default { return "$what was plugged in and removed while Orbit was not watching" }
    }
}

function New-UsbEvent { param([string]$Kind, $Entry, [datetime]$At, [string]$Source, $WindowFrom, $WindowTo, $User, $PowerOn = $null)
    # PowerOn (boot | fast_startup | hibernate | sleep): set on events dated at a power-on (usb_at_boot, removed while off).
    $at = $At.ToUniversalTime()
    $ident = if ($Entry.vid) { '{0}{1}' -f $Entry.vid, $Entry.pid } else { 'x' }
    $bucket = [int64][math]::Floor(($at - [datetime][datetime]::new(1970,1,1,0,0,0,[DateTimeKind]::Utc)).TotalMinutes)
    $key = 'usb:{0}:{1}:{2}:{3}' -f ($Kind -replace '^usb_', ''), $ident, (Get-UsbHash ([string]$Entry.devid)), $bucket
    $detail = [ordered]@{
        class = $Entry.class; name = $Entry.name; vendor = $Entry.vendor; product = $Entry.product; vid = $Entry.vid; pid = $Entry.pid
        serial = $Entry.serial; unique_serial = [bool]$Entry.unique_serial; size_bytes = $Entry.size_bytes
        drive = $Entry.drive; label = $Entry.label; fs = $Entry.fs; user = $(if ($User) { Get-UsbClip $User 64 } else { $null })
        source = $Source; window_from = (ConvertTo-OrbitIso $WindowFrom); window_to = (ConvertTo-OrbitIso $WindowTo)
        power_on = $(if ($PowerOn) { [string]$PowerOn } else { $null })
    }
    return [ordered]@{ kind = $Kind; at = (ConvertTo-OrbitIso $at); title = (Get-UsbTitle $Kind $Entry $User $PowerOn); detail = $detail; key = $key }
}

# ---------------------------------------------------------------- event log records (pure: data in, raw event out)

function Get-UsbEventData { param([string]$Xml)
    # Named <Data Name="x"> values, plus leaf elements of <UserData> by name.
    $doc = New-Object System.Xml.XmlDocument
    $doc.LoadXml($Xml)
    $data = @{}
    foreach ($n in $doc.GetElementsByTagName('Data')) { $name = $n.GetAttribute('Name'); if ($name) { $data[$name] = $n.InnerText } }
    foreach ($ud in $doc.GetElementsByTagName('UserData')) {
        foreach ($el in $ud.GetElementsByTagName('*')) {
            if ($el.ChildNodes.Count -le 1 -and ($el.ChildNodes.Count -eq 0 -or $el.FirstChild.NodeType -eq 'Text')) { $data[$el.LocalName] = $el.InnerText }
        }
    }
    return $data
}

function New-UsbRaw { param([datetime]$At, [string]$Op, [string]$Log, $Id)
    return @{ at = $At; op = $Op; log = $Log; id = $Id; mkeys = @(); vid = $null; pid = $null; vendor = $null; product = $null; serial = $null; size = $null; user = $null; class = $null }
}

function ConvertFrom-UsbLogRecord { param([string]$Log, [int]$Id, [hashtable]$Data, [datetime]$At)
    # Log: partition | pnp | umdf | security. $null = not a USB plug / unplug we report.
    $d = $Data
    $get = { param($n) if ($d.ContainsKey($n)) { return $d[$n] } else { return $null } }
    $fromId = {
        param($raw, $instance)
        $s = Split-UsbInstanceId ([string]$instance)
        $raw.id = $instance; $raw.mkeys = @($s.mkeys); $raw.vid = $s.vid; $raw.pid = $s.pid
        if ($s.vendor) { $raw.vendor = $s.vendor }; if ($s.product) { $raw.product = $s.product }
        if ($s.bus -eq 'USBSTOR') { $raw.class = 'storage'; $raw.serial = ($s.tail -replace '&\d+$', '') } elseif ($s.tail) { $raw.serial = $s.tail }
        return $raw
    }
    $isUsbId = { param($i) return (([string]$i) -match '^(USB\\VID_[0-9A-Fa-f]{4}&PID_[0-9A-Fa-f]{4}\\|USBSTOR\\)') }
    switch ($Log) {
        'partition' {
            if ($Id -ne 1006) { return $null }
            if ([string](& $get 'BusType') -ne '7') { return $null }
            $cap = [int64]0; [void][int64]::TryParse([string](& $get 'Capacity'), [ref]$cap)
            $ptb = 0; [void][int]::TryParse([string](& $get 'PartitionTableBytes'), [ref]$ptb)
            $vbr = 0; [void][int]::TryParse([string](& $get 'Vbr0Bytes'), [ref]$vbr)
            $op = 'connect'
            if ($cap -le 0) { $op = 'remove' } elseif ($ptb -le 0 -and $vbr -le 0) { return $null }   # blank media: the PnP / present layers see it
            $raw = New-UsbRaw $At $op 'partition' $null
            $raw.vendor = Get-UsbClip (& $get 'Manufacturer') 64; $raw.product = Get-UsbClip (& $get 'Model') 128
            $sn = Get-UsbClip (& $get 'SerialNumber') 128
            if ($sn) { $raw.serial = $sn; $raw.mkeys = @($sn.ToLowerInvariant()) }
            $parent = [string](& $get 'ParentId')
            if ($parent -and (& $isUsbId $parent)) { $raw = & $fromId $raw $parent; if ($sn) { $raw.mkeys = @($raw.mkeys) + @($sn.ToLowerInvariant()) } }
            $raw.class = 'storage'; if ($cap -gt 0) { $raw.size = $cap }
            return $raw
        }
        'pnp' {
            $op = switch ($Id) { 400 { 'connect' } 410 { 'connect' } 420 { 'remove' } default { $null } }
            if (-not $op) { return $null }
            $inst = [string](& $get 'DeviceInstanceId')
            if (-not (& $isUsbId $inst) -or $inst -match '&MI_') { return $null }
            return (& $fromId (New-UsbRaw $At $op 'pnp' $null) $inst)
        }
        'umdf' {
            $inst = [string](& $get 'InstanceId'); if (-not $inst) { $inst = [string](& $get 'DeviceInstanceId') }
            if (-not (& $isUsbId $inst) -or $inst -match '&MI_') { return $null }
            $op = $null
            if ($Id -eq 2003) { $op = 'connect' }
            elseif (($Id -eq 2100 -or $Id -eq 2101) -and (($d.Values | ForEach-Object { [string]$_ }) -join ' ') -match 'REMOVE') { $op = 'remove' }
            if (-not $op) { return $null }
            return (& $fromId (New-UsbRaw $At $op 'umdf' $null) $inst)
        }
        'security' {
            if ($Id -ne 6416) { return $null }
            $inst = [string](& $get 'DeviceId')
            if (-not (& $isUsbId $inst) -or $inst -match '&MI_') { return $null }
            $raw = & $fromId (New-UsbRaw $At 'connect' 'security' $null) $inst
            $u = Get-UsbClip (& $get 'SubjectUserName') 64
            if ($u -and -not $u.EndsWith('$')) { $dom = Get-UsbClip (& $get 'SubjectDomainName') 64; $raw.user = $(if ($dom) { "$dom\$u" } else { $u }) }
            return $raw
        }
    }
    return $null
}

function Find-UsbEntry { param($Raw, [object[]]$Pool)
    # The entry a log record talks about: a shared key (serial) first, else the same maker + model text when the record has no serial.
    foreach ($e in @($Pool)) {
        if ($null -eq $e) { continue }
        foreach ($k in @($Raw.mkeys)) { if ($k -and (@($e.mkeys) -contains $k)) { return $e } }
    }
    if (@($Raw.mkeys).Count -eq 0 -and $Raw.product) {
        $want = ('{0} {1}' -f $Raw.vendor, $Raw.product).Trim().ToLowerInvariant()
        foreach ($e in @($Pool)) {
            if ($null -eq $e -or $e.class -ne 'storage') { continue }
            $have = ('{0} {1}' -f $e.vendor, $e.product).Trim().ToLowerInvariant()
            if ($have -eq $want -or ([string]$e.product).ToLowerInvariant() -eq ([string]$Raw.product).ToLowerInvariant()) { return $e }
        }
    }
    return $null
}

function New-UsbEntryFromRaw { param($Raw)
    $label = (@($Raw.vendor, $Raw.product) | Where-Object { $_ }) -join ' '
    $class = if ($Raw.class) { [string]$Raw.class } else { 'other' }
    if (-not $label) { $label = if ($Raw.vid) { 'USB device {0}:{1}' -f $Raw.vid, $Raw.pid } else { 'USB device' } }
    $devid = $null
    if (-not $Raw.vid) { $devid = 'log:' + (Get-UsbHash (@($Raw.mkeys) + @($label) -join '|')) }
    return (New-UsbEntry @{ devid = $devid; node = $Raw.id; class = $class; name = (Get-UsbClip $label 128); vendor = $Raw.vendor; product = $Raw.product
        vid = $Raw.vid; pid = $Raw.pid; serial = $Raw.serial; unique_serial = (Test-UsbUniqueSerial ([string]$Raw.serial))
        size_bytes = $Raw.size; present = $false; mkeys = @($Raw.mkeys) })
}

# ---------------------------------------------------------------- power-on (pure)

function ConvertTo-UsbUtc { param($Value, [TimeZoneInfo]$Zone = [TimeZoneInfo]::Local)
    # A time from CIM (a DateTime of Kind Local, in -Zone) or a WMI DMTF string with its own offset ("20261005005052.500000+330")
    # -> the same moment in UTC (Kind Utc), or $null. Never re-label a local time as UTC (the 0.3.x bug: boot + 11 h in India).
    if ($null -eq $Value) { return $null }
    try {
        if ($Value -is [datetime]) {
            if ($Value.Kind -eq [DateTimeKind]::Utc) { return $Value }
            return [TimeZoneInfo]::ConvertTimeToUtc([datetime]::SpecifyKind($Value, [DateTimeKind]::Unspecified), $Zone)
        }
        if ([string]$Value -match '^\s*(\d{14})\.(\d{6})([+-])(\d{3})\s*$') {
            $st = [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal
            $t = [datetime]::ParseExact($Matches[1], 'yyyyMMddHHmmss', [Globalization.CultureInfo]::InvariantCulture, $st).AddTicks([int64]$Matches[2] * 10)
            $off = [int]$Matches[4]
            if ($Matches[3] -eq '+') { return $t.AddMinutes(-$off) } else { return $t.AddMinutes($off) }
        }
    } catch { }
    return $null
}

function ConvertFrom-UsbEventTime { param($Text)
    # A FILETIME value as event XML renders it ("2026-10-06T03:30:00.123456700Z") -> UTC, or $null (also for FILETIME 0).
    if ($null -eq $Text -or [string]$Text -notmatch '^\s*(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?Z?\s*$') { return $null }
    try {
        $st = [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal
        $t = [datetime]::ParseExact($Matches[1], 'yyyy-MM-ddTHH:mm:ss', [Globalization.CultureInfo]::InvariantCulture, $st)
        if ($Matches[2]) { $t = $t.AddTicks([int64](($Matches[2] + '000000').Substring(0, 7))) }
        if ($t.Year -lt 2000) { return $null }
        return $t
    } catch { return $null }
}

function ConvertFrom-UsbPowerRecord { param([string]$Provider, [int]$Id, [hashtable]$Data, [datetime]$At)
    # One System log record -> @{ at; how } of a power-on, or $null. By provider, id and named data only (any Windows language).
    #   Kernel-Boot 27          BootType 0 = boot, 1 = Fast Startup (shut down with Fast Startup on), 2 = resume from hibernate
    #   Kernel-Power 107        resumed; EffectiveState / TargetState 5 = hibernate (S4), else sleep (S1-S3)
    #   Power-Troubleshooter 1  returned from a low power state; WakeTime is the real wake moment (the record can come later)
    $num = {
        param($n)
        $v = if ($Data.ContainsKey($n)) { ([string]$Data[$n]).Trim() } else { '' }
        $x = [int64]0
        if ($v -match '^0[xX]([0-9A-Fa-f]{1,15})$') { return [Convert]::ToInt64($Matches[1], 16) }
        if ([int64]::TryParse($v, [ref]$x)) { return $x }
        return $null
    }
    $state = { $s = & $num 'EffectiveState'; if (-not $s) { $s = & $num 'TargetState' }; if ($s -eq 5) { 'hibernate' } else { 'sleep' } }
    if ($Provider -eq 'Microsoft-Windows-Kernel-Boot' -and $Id -eq 27) {
        $bt = & $num 'BootType'
        if ($bt -eq 0) { return @{ at = $At; how = 'boot' } }
        if ($bt -eq 1) { return @{ at = $At; how = 'fast_startup' } }
        if ($bt -eq 2) { return @{ at = $At; how = 'hibernate' } }
        return $null
    }
    if ($Provider -eq 'Microsoft-Windows-Kernel-Power' -and $Id -eq 107) { return @{ at = $At; how = [string](& $state) } }
    if ($Provider -eq 'Microsoft-Windows-Power-Troubleshooter' -and $Id -eq 1) {
        $t = $At
        $w = ConvertFrom-UsbEventTime $Data['WakeTime']
        if ($null -ne $w -and $w -le $At.AddMinutes(1) -and $w -ge $At.AddDays(-1)) { $t = $w }
        return @{ at = $t; how = [string](& $state) }
    }
    return $null
}

$script:UsbPowerRank = @{ boot = 4; fast_startup = 3; hibernate = 2; sleep = 1 }

function Get-UsbPowerOns { param($BootAt, $PrevBoot, [object[]]$Marks = @(), $SnapAt, [datetime]$Now)
    # The power-ons after the last snapshot, oldest first: @{ at; how }. None = the PC stayed on.
    # A real boot: the boot time (UTC, it jitters by a second between reads) is clearly after the snapshot. Fast Startup,
    # hibernate and sleep do not change the boot time; they come from the System log marks.
    $c = New-Object System.Collections.ArrayList
    if ($null -ne $BootAt -and $null -ne $SnapAt) {
        $real = $BootAt -gt $SnapAt.AddSeconds(5)
        # The clock went back past the last snapshot (a dead CMOS battery): only the boot time changing tells a restart.
        if (-not $real -and $Now -lt $SnapAt.AddMinutes(-1) -and $null -ne $PrevBoot -and [math]::Abs(($BootAt - $PrevBoot).TotalSeconds) -gt 90) { $real = $true }
        if ($real) { [void]$c.Add(@{ at = $BootAt; how = 'boot' }) }
    }
    foreach ($m in @($Marks)) {
        if ($null -eq $m -or $null -eq $m.at -or -not $script:UsbPowerRank.ContainsKey([string]$m.how)) { continue }
        if ($null -ne $SnapAt -and $m.at -gt $SnapAt -and $m.at -le $Now.AddMinutes(1)) { [void]$c.Add(@{ at = $m.at; how = [string]$m.how }) }
    }
    # One power-on leaves several marks seconds apart (boot time, Kernel-Boot 27, Kernel-Power 107, wake time): marks within
    # 3 minutes are one power-on, dated at its earliest mark; the strongest kind wins (boot > fast_startup > hibernate > sleep).
    $out = New-Object System.Collections.ArrayList
    foreach ($x in @($c | Sort-Object { $_.at })) {
        $last = if ($out.Count -gt 0) { $out[$out.Count - 1] } else { $null }
        if ($null -ne $last -and ($x.at - $last.last).TotalSeconds -le 180) {
            if ($script:UsbPowerRank[$x.how] -gt $script:UsbPowerRank[$last.how]) { $last.how = $x.how }
            $last.last = $x.at
        } else { [void]$out.Add(@{ at = $x.at; how = $x.how; last = $x.at }) }
    }
    return @($out)
}

# ---------------------------------------------------------------- reconciliation (pure)

function Invoke-UsbReconcile {
    # State (or $null on the first run) + all entries + log records + boot time + power-on marks + clock -> events and the new
    # present set. All times UTC.
    param($State, [object[]]$Entries = @(), [bool]$PresentKnown = $true, [object[]]$Log = @(), [datetime]$Now,
          $BootAt = $null, [object[]]$PowerMarks = @(), $User = $null, [int]$GapMinutes = 5, [int]$BootGraceSeconds = 120,
          [int]$ResumeGraceSeconds = 45)
    $Entries = @($Entries | Where-Object { $null -ne $_ })
    $present = @($Entries | Where-Object { $_.present -and -not $_.internal })
    $internal = @($Entries | Where-Object { $_.internal })
    $ghosts = @($Entries | Where-Object { -not $_.present -and -not $_.internal })
    $presentById = @{}
    foreach ($p in $present) { $presentById[$p.devid] = $p }
    $prev = @{}; $snapAt = $null; $prevBoot = $null; $seenGhost = @{}
    if ($null -ne $State) {
        $snapAt = $State.snapshot_at
        $prevBoot = $State.boot_at
        foreach ($k in @($State.present.Keys)) { $prev[$k] = $State.present[$k] }
        foreach ($k in @($State.seen_ghost.Keys)) { $seenGhost[$k] = $State.seen_ghost[$k] }
    }
    $first = ($null -eq $State -or $null -eq $snapAt)
    $ons = @(); $gap = $false
    if (-not $first) {
        $ons = @(Get-UsbPowerOns -BootAt $BootAt -PrevBoot $prevBoot -Marks $PowerMarks -SnapAt $snapAt -Now $Now)
        if ($ons.Count -eq 0 -and ($Now - $snapAt).TotalMinutes -gt $GapMinutes) { $gap = $true }
    }
    $poweredOn = ($ons.Count -gt 0)
    $lastOn = $null
    for ($i = 0; $i -lt $ons.Count; $i++) {
        # Window of a plug seen at this power-on: after the power-on before it (else it would have shown up then).
        $ons[$i].from = $(if ($i -gt 0) { $ons[$i - 1].at } else { $snapAt })
        $ons[$i].grace = $(if ($ons[$i].how -eq 'sleep') { $ResumeGraceSeconds } else { $BootGraceSeconds })
        $lastOn = $ons[$i]
    }
    # The power-on a plug time belongs to: 30 s before its mark (marks are logged a little late) to its grace after it.
    $onOf = {
        param($t)
        if ($null -eq $t) { return $null }
        foreach ($o in $ons) { if ($t -ge $o.at.AddSeconds(-30) -and $t -le $o.at.AddSeconds($o.grace)) { return $o } }
        return $null
    }
    $pairs = New-Object System.Collections.ArrayList
    $emit = {
        param([string]$Kind, $E, [datetime]$At, [string]$Source, $WFrom, $WTo, $Who, $How)
        $script:__ord++
        [void]$pairs.Add(@{ at = $At; ord = $script:__ord; ev = (New-UsbEvent -Kind $Kind -Entry $E -At $At -Source $Source -WindowFrom $WFrom -WindowTo $WTo -User $Who -PowerOn $How) })
    }
    $script:__ord = 0
    $recent = { param([datetime]$t) if (($Now - $t).TotalMinutes -le 10 -and ($Now - $t).TotalMinutes -ge -2) { return $User } else { return $null } }
    $tracked = @{}
    foreach ($k in $prev.Keys) { $tracked[$k] = $prev[$k] }
    $handled = @{}; $goneNow = @{}

    # A: log records, oldest first
    foreach ($a in @($Log | Where-Object { $null -ne $_ } | Sort-Object { $_.at })) {
        if ($null -ne (Find-UsbEntry $a $internal)) { continue }
        $ent = Find-UsbEntry $a @($tracked.Values)
        if ($null -eq $ent) { $ent = Find-UsbEntry $a $present }
        if ($null -eq $ent) { $ent = Find-UsbEntry $a $ghosts }
        $isNew = ($null -eq $ent)
        if ($isNew) { $ent = New-UsbEntryFromRaw $a }
        $who = if ($a.user) { $a.user } else { & $recent $a.at }
        if ($a.op -eq 'connect') {
            if ($tracked.ContainsKey($ent.devid)) { $handled[$ent.devid] = $true; continue }
            # A connect record for a device that is gone must match what Windows kept (registry arrival), else it is a late duplicate.
            if (-not $ent.present -and $ent.arrival -and [math]::Abs(($ent.arrival - $a.at).TotalSeconds) -gt 90) { continue }
            $o = & $onOf $a.at
            if ($o) { & $emit 'usb_at_boot' $ent $o.at 'boot' $o.from $o.at $null $o.how }
            else { & $emit 'usb_connected' $ent $a.at 'log' $a.at $a.at $who $null }
            $tracked[$ent.devid] = $ent; $handled[$ent.devid] = $true
        } else {
            if (-not $tracked.ContainsKey($ent.devid)) { continue }
            # Power-off / resume noise: a removal logged before the last power-on (or while the PC was starting) for a device
            # that is plugged in now. Whether it is here comes from the present set, not the saved entry (always "present").
            $here = if ($PresentKnown) { $presentById.ContainsKey($ent.devid) } else { $true }
            if ($poweredOn -and $here -and $a.at -le $lastOn.at.AddSeconds($lastOn.grace)) { continue }
            & $emit 'usb_removed' $tracked[$ent.devid] $a.at 'log' $a.at $a.at $who $null
            $tracked.Remove($ent.devid); $handled[$ent.devid] = $true; $goneNow[$ent.devid] = $true
        }
    }

    # B: present set against what is tracked
    if ($PresentKnown) {
        foreach ($p in $present) {
            if ($tracked.ContainsKey($p.devid)) { $tracked[$p.devid] = $p; continue }
            if ($first) { $tracked[$p.devid] = $p; continue }
            $arr = $p.arrival
            $inWindow = ($arr -and $arr -gt $snapAt.AddSeconds(-2) -and $arr -le $Now.AddSeconds(5))
            if ($poweredOn) {
                $o = & $onOf $arr
                if ($o) { & $emit 'usb_at_boot' $p $o.at 'boot' $o.from $o.at $null $o.how }
                elseif ($inWindow) { & $emit 'usb_connected' $p $arr 'registry' $snapAt $Now (& $recent $arr) $null }   # plugged while on
                else { & $emit 'usb_at_boot' $p $lastOn.at 'boot' $snapAt $lastOn.at $null $lastOn.how }        # no usable time
            } elseif ($inWindow) {
                & $emit 'usb_connected' $p $arr 'registry' $snapAt $Now (& $recent $arr) $null
            } else {
                & $emit 'usb_connected' $p $Now 'live' $snapAt $Now $User $null
            }
            $tracked[$p.devid] = $p; $handled[$p.devid] = $true
        }
        foreach ($k in @($tracked.Keys)) {
            if ($presentById.ContainsKey($k)) { continue }
            $t = $tracked[$k]
            if (-not $first) {
                $g = @($ghosts | Where-Object { $_.devid -eq $k })[0]
                $rem = if ($g -and $g.removal -and $g.removal -le $Now.AddSeconds(5)) { $g.removal } else { $null }
                if ($poweredOn) {
                    # Windows stamps a device that vanished while the PC was off / asleep when it resumes: a removal time
                    # right after the power-on is not the real one. After a cold boot such a device never arrives at all.
                    $quiet = if ($lastOn.how -eq 'boot') { 2 } else { 30 }
                    if ($rem -and $rem -gt $lastOn.at.AddSeconds($quiet)) { & $emit 'usb_removed' $t $rem 'registry' $snapAt $Now (& $recent $rem) $null }
                    else { & $emit 'usb_removed' $t $lastOn.at 'boot' $snapAt $lastOn.at $null $lastOn.how }
                } elseif ($rem -and $rem -gt $snapAt.AddSeconds(-2)) {
                    & $emit 'usb_removed' $t $rem 'registry' $snapAt $Now (& $recent $rem) $null
                } else {
                    & $emit 'usb_removed' $t $Now 'live' $snapAt $Now $User $null
                }
            }
            $tracked.Remove($k); $goneNow[$k] = $true
        }

        # C: plugged and removed while nobody looked (the registry kept the times)
        if (-not $first) {
            foreach ($g in $ghosts) {
                if (-not $g.arrival -or $g.arrival -le $snapAt.AddSeconds(1)) { continue }
                if ($prev.ContainsKey($g.devid) -or $handled.ContainsKey($g.devid) -or $goneNow.ContainsKey($g.devid)) { continue }
                $sg = '{0}|{1}' -f $g.devid, (ConvertTo-OrbitIso $g.arrival)
                if ($seenGhost.ContainsKey($sg)) { continue }
                $seenGhost[$sg] = (ConvertTo-OrbitIso $Now)
                $rem = $g.removal
                if ($rem -and $rem -lt $g.arrival) { $rem = $null }
                if (-not $poweredOn -and -not $gap) {
                    & $emit 'usb_connected' $g $g.arrival 'registry' $snapAt $Now (& $recent $g.arrival) $null
                    $at2 = if ($rem) { $rem } else { $Now }
                    & $emit 'usb_removed' $g $at2 'registry' $snapAt $Now (& $recent $at2) $null
                } else {
                    & $emit 'usb_unseen' $g $g.arrival 'registry' $g.arrival $rem $null $null
                }
            }
        }
    }
    foreach ($k in @($seenGhost.Keys)) {
        $t = ConvertFrom-UsbIso $seenGhost[$k]
        if ($null -eq $t -or ($Now - $t).TotalDays -gt 3) { $seenGhost.Remove($k) }
    }
    $sorted = @($pairs | Sort-Object -Property @{ Expression = { $_.at } }, @{ Expression = { $_.ord } } | ForEach-Object { $_.ev })
    $power = $null
    if ($lastOn) { $power = @{ at = $lastOn.at; how = $lastOn.how } }
    return @{ events = $sorted; present = $tracked; seen_ghost = $seenGhost; first = $first; gap = $gap; powered_on = $poweredOn
        rebooted = (@($ons | Where-Object { $_.how -eq 'boot' }).Count -gt 0); power_on = $power }
}

# ================================================================ state (JSON <-> hashtables)

function ConvertTo-UsbStateEntry { param($E)
    return @{
        devid = $E.devid; node = $E.node; class = $E.class; name = $E.name; vendor = $E.vendor; product = $E.product; vid = $E.vid; pid = $E.pid
        serial = $E.serial; unique_serial = [bool]$E.unique_serial; size_bytes = $E.size_bytes; drive = $E.drive; label = $E.label; fs = $E.fs
        mkeys = @($E.mkeys); arrival = (ConvertTo-OrbitIso $E.arrival)
    }
}

function ConvertFrom-UsbStateEntry { param($O)
    $f = @{}
    foreach ($n in 'devid', 'node', 'class', 'name', 'vendor', 'product', 'vid', 'pid', 'serial', 'drive', 'label', 'fs') {
        $p = $O.PSObject.Properties[$n]; if ($p -and $null -ne $p.Value) { $f[$n] = [string]$p.Value }
    }
    $p = $O.PSObject.Properties['unique_serial']; if ($p) { $f.unique_serial = [bool]$p.Value }
    $p = $O.PSObject.Properties['size_bytes']; if ($p -and $null -ne $p.Value) { $f.size_bytes = [int64]$p.Value }
    $p = $O.PSObject.Properties['mkeys']; if ($p) { $f.mkeys = @($p.Value | ForEach-Object { [string]$_ }) }
    $p = $O.PSObject.Properties['arrival']; if ($p) { $f.arrival = ConvertFrom-UsbIso $p.Value }
    $f.present = $true
    return (New-UsbEntry $f)
}

function Read-UsbState { param([string]$Path)
    # -> hashtable (snapshot_at, boot_at as datetimes; present, seen_ghost, bookmarks, power_bm, setup, pending) or $null.
    try {
        if (-not (Test-Path -LiteralPath $Path)) { return $null }
        $o = [IO.File]::ReadAllText($Path).TrimStart([char]0xFEFF) | ConvertFrom-Json
        if (-not $o.PSObject.Properties['snapshot_at']) { return $null }
        $s = @{ snapshot_at = (ConvertFrom-UsbIso $o.snapshot_at); boot_at = $null; present = @{}; seen_ghost = @{}; bookmarks = @{}; power_bm = $null; setup = $null; pending = @() }
        if ($o.PSObject.Properties['boot_at']) { $s.boot_at = ConvertFrom-UsbIso $o.boot_at }
        if ($o.PSObject.Properties['power_bm'] -and $null -ne $o.power_bm) { $s.power_bm = [int64]$o.power_bm }
        if ($o.PSObject.Properties['present'] -and $o.present) { foreach ($p in @($o.present.PSObject.Properties)) { $s.present[$p.Name] = ConvertFrom-UsbStateEntry $p.Value } }
        if ($o.PSObject.Properties['seen_ghost'] -and $o.seen_ghost) { foreach ($p in @($o.seen_ghost.PSObject.Properties)) { $s.seen_ghost[$p.Name] = [string]$p.Value } }
        if ($o.PSObject.Properties['bookmarks'] -and $o.bookmarks) { foreach ($p in @($o.bookmarks.PSObject.Properties)) { $s.bookmarks[$p.Name] = [int64]$p.Value } }
        if ($o.PSObject.Properties['setup'] -and $o.setup) { $s.setup = @{ at = (ConvertFrom-UsbIso $o.setup.at); ok = $o.setup.ok } }
        if ($o.PSObject.Properties['pending'] -and $o.pending) { $s.pending = @($o.pending) }
        $s.recent = @(); if ($o.PSObject.Properties['recent'] -and $o.recent) { $s.recent = @($o.recent) }
        if ($null -eq $s.snapshot_at) { return $null }
        return $s
    } catch { return $null }
}

function Save-UsbState { param([string]$Path, $State)
    # "recent" (Orbit Live, Merge-UsbRecent) is optional: callers that don't set it save an empty list.
    $recent = @()
    if ($State -is [Collections.IDictionary]) { if ($State.Contains('recent')) { $recent = @($State['recent'] | Where-Object { $null -ne $_ }) } }
    elseif ($State.PSObject.Properties['recent']) { $recent = @($State.recent | Where-Object { $null -ne $_ }) }
    $present = [ordered]@{}
    foreach ($k in @($State.present.Keys | Sort-Object)) { $present[$k] = ConvertTo-UsbStateEntry $State.present[$k] }
    $doc = [ordered]@{
        v = 1; snapshot_at = (ConvertTo-OrbitIso $State.snapshot_at); boot_at = (ConvertTo-OrbitIso $State.boot_at); present = $present
        seen_ghost = $State.seen_ghost; bookmarks = $State.bookmarks; power_bm = $State.power_bm; pending = @($State.pending)
        recent = $recent
        setup =$(if ($State.setup) { [ordered]@{ at = (ConvertTo-OrbitIso $State.setup.at); ok = $State.setup.ok } } else { $null })
    }
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $tmp = $Path + '.tmp'
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $doc -Compress -Depth 8))
    if (Test-Path -LiteralPath $Path) { [IO.File]::Replace($tmp, $Path, [NullString]::Value) } else { [IO.File]::Move($tmp, $Path) }
}

# ================================================================ daily setup

function Invoke-UsbNative { param([string]$Exe, [string]$Arguments, [int]$TimeoutMs = 8000)
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe; $psi.Arguments = $Arguments; $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    $p = [Diagnostics.Process]::Start($psi)
    $o = $p.StandardOutput.ReadToEndAsync(); $e = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($TimeoutMs)) { try { $p.Kill() } catch { }; return @{ code = -1; out = '' } }
    [void]$o.Wait(2000)
    return @{ code = $p.ExitCode; out = [string]$o.Result }
}

function Invoke-UsbSetup {
    # Idempotent: reads each setting first and changes only what is not already right. -Native runs a program (tests pass a mock).
    param([scriptblock]$Native = { param($exe, $a) Invoke-UsbNative $exe $a })
    $sys = if ($env:SystemRoot) { Join-Path $env:SystemRoot 'System32' } else { 'C:\Windows\System32' }
    $wevt = Join-Path $sys 'wevtutil.exe'; $audit = Join-Path $sys 'auditpol.exe'
    $ok = [ordered]@{ driverframeworks_log = $false; partition_log_size = $false; pnp_log_size = $false; audit_pnp = $false }
    $want = 8388608
    $log = 'Microsoft-Windows-DriverFrameworks-UserMode/Operational'
    $g = & $Native $wevt "gl $log"
    if ($g.code -eq 0 -and $g.out -match '(?im)^\s*enabled:\s*true') { $ok.driverframeworks_log = $true }
    else { $s = & $Native $wevt "sl $log /e:true"; $ok.driverframeworks_log = ($s.code -eq 0) }
    foreach ($pair in @(@('partition_log_size', 'Microsoft-Windows-Partition/Diagnostic'), @('pnp_log_size', 'Microsoft-Windows-Kernel-PnP/Configuration'))) {
        $g = & $Native $wevt "gl $($pair[1])"
        if ($g.code -eq 0 -and $g.out -match '(?im)^\s*maxSize:\s*(\d+)' -and [int64]$Matches[1] -ge $want) { $ok[$pair[0]] = $true }
        else { $s = & $Native $wevt "sl $($pair[1]) /ms:$want"; $ok[$pair[0]] = ($s.code -eq 0) }
    }
    # "Plug and Play Events" by GUID (locale-safe); setting it again is harmless.
    $s = & $Native $audit '/set /subcategory:"{0CCE9248-69AE-11D9-BED3-505054503030}" /success:enable'
    $ok.audit_pnp = ($s.code -eq 0)
    return $ok
}

# ================================================================ Windows readers (I/O)

function Get-UsbRegText { param($Value)
    if ($null -eq $Value) { return $null }
    $t = ([string]$Value).Trim()
    if ($t -match ';') { $t = ($t -split ';')[-1].Trim() }
    if (-not $t -or $t.StartsWith('%') -or $t.StartsWith('@')) { return $null }
    return $t
}

function Read-UsbFileTimeProp { param($InstKey, [string]$Prop)
    # DEVPKEY_Device_LastArrivalDate (0066) / LastRemovalDate (0067); the Properties key is readable by SYSTEM only.
    $set = 'Properties\{83da6326-97a6-4088-9453-a1923f573b29}\' + $Prop
    foreach ($sub in @("$set\00000000", $set)) {
        try {
            $k = $InstKey.OpenSubKey($sub)
            if ($k) {
                $v = $k.GetValue(''); $k.Close()
                if ($v -is [byte[]] -and $v.Length -ge 8) { $ft = [BitConverter]::ToInt64($v, 0); if ($ft -gt 0) { return [datetime]::FromFileTimeUtc($ft) } }
            }
        } catch { }
    }
    return $null
}

function Get-UsbPresentIds {
    # Instance ids of USB / USBSTOR / HID devices present now; $null when it cannot be read (then nothing is concluded from absence).
    # Agent 0.7.8: every WMI read here has a hard time limit (OrbitCommon Invoke-OrbitWmi / Get-OrbitCim).
    try { return @(Invoke-OrbitWmi -What 'Get-PnpDevice' -Command 'Get-PnpDevice' -TimeoutSec 8 -Script { Get-PnpDevice -PresentOnly -ErrorAction Stop } | Where-Object { $_.InstanceId -match '^(USB|USBSTOR|HID)\\' } | ForEach-Object { [string]$_.InstanceId }) } catch { }
    try { return @(Get-OrbitCim -ClassName Win32_PnPEntity -Filter "PNPDeviceID LIKE 'USB%' OR PNPDeviceID LIKE 'HID%'" -TimeoutSec 8 | ForEach-Object { [string]$_.PNPDeviceID }) } catch { }
    return $null
}

function Read-UsbNodeFacts { param([string[]]$PresentIds, [datetime]$GhostSince, $Clock, [int]$BudgetMs)
    # Registry (Enum\USB, USBSTOR, HID): class, service, names, capabilities and arrival / removal times of present devices
    # and of absent ones that arrived after -GhostSince.
    $facts = New-Object System.Collections.ArrayList
    $pres = @{}; foreach ($i in @($PresentIds)) { $pres[$i] = $true }
    $lm = [Microsoft.Win32.Registry]::LocalMachine
    foreach ($bus in 'USB', 'USBSTOR', 'HID') {
        $bk = $lm.OpenSubKey("SYSTEM\CurrentControlSet\Enum\$bus")
        if (-not $bk) { continue }
        try {
            foreach ($dn in $bk.GetSubKeyNames()) {
                if ($Clock.ElapsedMilliseconds -ge $BudgetMs) { break }
                if ($bus -ne 'USBSTOR' -and $dn -notmatch '^VID_[0-9A-Fa-f]{4}&PID_[0-9A-Fa-f]{4}') { continue }
                $dk = $bk.OpenSubKey($dn); if (-not $dk) { continue }
                try {
                    foreach ($in in $dk.GetSubKeyNames()) {
                        $id = "$bus\$dn\$in"
                        $isPres = $pres.ContainsKey($id)
                        $ik = $dk.OpenSubKey($in); if (-not $ik) { continue }
                        try {
                            $arr = $null; $rem = $null
                            if (-not $isPres -or $bus -eq 'USB') { $arr = Read-UsbFileTimeProp $ik '0066'; $rem = Read-UsbFileTimeProp $ik '0067' }
                            if (-not $isPres -and ($null -eq $arr -or $arr -le $GhostSince)) { continue }
                            $mfg = Get-UsbRegText $ik.GetValue('Mfg'); if ($mfg -and $mfg.StartsWith('(')) { $mfg = $null }
                            $nm = Get-UsbRegText $ik.GetValue('FriendlyName'); if (-not $nm) { $nm = Get-UsbRegText $ik.GetValue('DeviceDesc') }
                            $caps = $ik.GetValue('Capabilities'); $capsInt = $null; if ($null -ne $caps) { try { $capsInt = [int]$caps } catch { } }
                            [void]$facts.Add(@{ id = $id; class = [string]$ik.GetValue('Class'); service = [string]$ik.GetValue('Service'); name = $nm; mfg = $mfg
                                parentPrefix = [string]$ik.GetValue('ParentIdPrefix'); caps = $capsInt; arrival = $arr; removal = $rem; present = $isPres })
                        } finally { $ik.Close() }
                    }
                } finally { $dk.Close() }
            }
        } finally { $bk.Close() }
    }
    return @($facts)
}

function Read-UsbDiskFacts {
    $out = @()
    try {
        foreach ($d in @(Invoke-OrbitWmi -What 'Get-Disk' -Command 'Get-Disk' -TimeoutSec 10 -Script { Get-Disk -ErrorAction Stop } | Where-Object { [string]$_.BusType -eq 'USB' })) {
            $inst = ([string]$d.Path) -replace '^\\\\\?\\', '' -replace '#\{.*$', '' -replace '#', '\'
            $s = Split-UsbInstanceId $inst
            $mkeys = @($s.mkeys)
            $sn = Get-UsbClip $d.SerialNumber 64; if ($sn) { $mkeys += $sn.ToLowerInvariant() }
            $drive = $null; $label = $null; $fs = $null
            try {
                foreach ($pt in @(Invoke-OrbitWmi -What 'Get-Partition' -Command 'Get-Partition' -TimeoutSec 5 -ArgumentList @($d.Number) -Script { param($N) Get-Partition -DiskNumber $N -ErrorAction Stop } | Where-Object { $_.DriveLetter -and [int][char]$_.DriveLetter -gt 0 })) {
                    $drive = ([string]$pt.DriveLetter) + ':'
                    $v = $null
                    try { $v = Invoke-OrbitWmi -What 'Get-Volume' -Command 'Get-Volume' -TimeoutSec 5 -ArgumentList @($pt.DriveLetter) -Script { param($L) Get-Volume -DriveLetter $L -ErrorAction SilentlyContinue } | Select-Object -First 1 } catch { }
                    if ($v) { $label = $v.FileSystemLabel; $fs = $v.FileSystem }
                    break
                }
            } catch { }
            $out += @{ mkeys = $mkeys; size = [int64]$d.Size; drive = $drive; label = $label; fs = $fs; vendor = $s.vendor; model = $s.product }
        }
    } catch { }
    return $out
}

function Get-UsbBootTime {
    # The last real boot in UTC. CIM hands a local time: convert it with the PC's zone. WMI's DMTF string carries its own
    # offset (fallback). A boot time in the future is a misreading: $null. Fast Startup / hibernate / sleep do not change it.
    $t = $null
    try { $t = ConvertTo-UsbUtc (Get-OrbitCim -ClassName Win32_OperatingSystem -Property LastBootUpTime -TimeoutSec 8 | Select-Object -First 1).LastBootUpTime } catch { }
    # The older Get-WmiObject only when WMI itself answers (lab, 26 Oct 2026: after a CIM timeout, a hung Get-WmiObject
    # kept this collector from exiting until WMI came back, 580 s); otherwise the boot time is unknown this run.
    $troubled = (Get-Command Test-OrbitWmiTroubled -ErrorAction SilentlyContinue) -and (Test-OrbitWmiTroubled)
    if ($null -eq $t -and -not $troubled) { try { $t = ConvertTo-UsbUtc ([string](Invoke-OrbitWmi -What 'root/cimv2:Win32_OperatingSystem (Get-WmiObject)' -TimeoutSec 8 -Script { Get-WmiObject -Class Win32_OperatingSystem -Property LastBootUpTime -ErrorAction Stop } | Select-Object -First 1).LastBootUpTime) } catch { } }
    if ($null -eq $t -or $t -gt [datetime]::UtcNow.AddMinutes(1)) { return $null }
    return $t
}

$script:UsbPowerProviders = @{ 'Microsoft-Windows-Kernel-Boot' = 27; 'Microsoft-Windows-Kernel-Power' = 107; 'Microsoft-Windows-Power-Troubleshooter' = 1 }

function Read-UsbPowerMarks { param($Since, $Bookmark, $Clock, [int]$BudgetMs, [int]$MaxRecords = 20000)
    # The System log, newest first, back to the record read last time (-Bookmark; without one, or after the log was cleared,
    # back to -Since minus 2 min). Unfiltered reading with an early stop costs ~5 ms per 100 records; an XPath query would
    # scan the whole log. -> @{ marks = @(@{ at; how }); top = newest record id; status = ok | denied | missing | error }.
    $marks = New-Object System.Collections.ArrayList
    $top = $null; $status = 'ok'
    try {
        $q = New-Object System.Diagnostics.Eventing.Reader.EventLogQuery('System', [System.Diagnostics.Eventing.Reader.PathType]::LogName, '*')
        $q.ReverseDirection = $true
        $rd = New-Object System.Diagnostics.Eventing.Reader.EventLogReader($q)
        try {
            $useBm = ($null -ne $Bookmark)
            $n = 0
            while ($n -lt $MaxRecords -and $Clock.ElapsedMilliseconds -lt $BudgetMs) {
                $e = $null
                try { $e = $rd.ReadEvent([TimeSpan]::FromMilliseconds(500)) } catch { $status = 'error'; break }
                if ($null -eq $e) { break }
                $stop = $false
                try {
                    $n++
                    $rid = [int64]$e.RecordId
                    if ($null -eq $top) { $top = $rid; if ($useBm -and $rid -lt [int64]$Bookmark) { $useBm = $false } }
                    if ($useBm -and $rid -le [int64]$Bookmark) { $stop = $true }
                    elseif ($null -ne $e.TimeCreated) {
                        $at = $e.TimeCreated.ToUniversalTime()
                        if (-not $useBm -and $null -ne $Since -and $at -lt $Since.AddMinutes(-2)) { $stop = $true }
                        else {
                            $pn = [string]$e.ProviderName
                            if ($script:UsbPowerProviders.ContainsKey($pn) -and $script:UsbPowerProviders[$pn] -eq [int]$e.Id) {
                                $m = ConvertFrom-UsbPowerRecord -Provider $pn -Id ([int]$e.Id) -Data (Get-UsbEventData $e.ToXml()) -At $at
                                if ($m) { [void]$marks.Add($m) }
                            }
                        }
                    }
                } catch { } finally { $e.Dispose() }
                if ($stop) { break }
            }
        } finally { $rd.Dispose() }
    } catch {
        $ex = $_.Exception; while ($ex.InnerException) { $ex = $ex.InnerException }
        $status = if ($ex -is [System.Diagnostics.Eventing.Reader.EventLogNotFoundException]) { 'missing' } elseif ($ex -is [UnauthorizedAccessException]) { 'denied' } else { 'error' }
    }
    return @{ marks = @($marks); top = $top; status = $status }
}

function Get-UsbCurrentUser {
    # The console user, else the owner of the desktop (explorer.exe) when all desktops are in one session. Desktops in several
    # sessions (an RDP server) = no single user: $null without asking WMI for each owner, which ran past the item timeout on
    # a busy RDP server (SERVER, 15 Oct). Every WMI call has a time limit.
    param([scriptblock]$Explorers = { @(Get-Process -Name explorer -ErrorAction SilentlyContinue | ForEach-Object { @{ id = $_.Id; session = $_.SessionId } }) },
          [scriptblock]$Console = { (Get-OrbitCim -ClassName Win32_ComputerSystem -Property UserName -TimeoutSec 5 | Select-Object -First 1).UserName },
          [scriptblock]$Owner = { param($procId)
              $p = Get-OrbitCim -ClassName Win32_Process -Filter "ProcessId=$procId" -TimeoutSec 5 | Select-Object -First 1
              Invoke-OrbitWmi -What 'root/cimv2:Win32_Process.GetOwner' -TimeoutSec 5 -ArgumentList @(, $p) -Script { param($P) Invoke-CimMethod -InputObject $P -MethodName GetOwner -OperationTimeoutSec 5 -ErrorAction Stop } })
    try { $u = & $Console; if ($u) { return [string]$u } } catch { }
    try {
        $ex = @(& $Explorers | Where-Object { $null -ne $_ })
        if ($ex.Count -eq 0 -or @($ex | ForEach-Object { $_.session } | Sort-Object -Unique).Count -ne 1) { return $null }
        $o = & $Owner $ex[0].id
        if ($o.User) { return ('{0}\{1}' -f $o.Domain, $o.User) }
    } catch { }
    return $null
}

function Test-UsbHasStorage { param([object[]]$Nodes)
    # Any USB storage plugged in now: only then are the disks read (Get-Disk has no time limit and is slow on big servers).
    foreach ($n in @($Nodes)) {
        if ($null -eq $n -or -not [bool]$n.present) { continue }
        if (([string]$n.id) -like 'USBSTOR\*' -or @('USBSTOR', 'UASPStor') -contains [string]$n.service) { return $true }
    }
    return $false
}

$script:UsbLogs = @(
    @{ Name = 'Microsoft-Windows-Partition/Diagnostic'; Short = 'partition'; Filter = '(EventID=1006)' }
    @{ Name = 'Microsoft-Windows-Kernel-PnP/Configuration'; Short = 'pnp'; Filter = '(EventID=400 or EventID=410 or EventID=420)' }
    @{ Name = 'Microsoft-Windows-DriverFrameworks-UserMode/Operational'; Short = 'umdf'; Filter = '(EventID=2003 or EventID=2100 or EventID=2101)' }
    @{ Name = 'Security'; Short = 'security'; Filter = '(EventID=6416)' }
)

function Read-UsbLogs { param($State, [datetime]$Now, [int]$FirstRunMinutes, [int]$MaxRaw, $Clock, [int]$BudgetMs)
    $raws = New-Object System.Collections.ArrayList
    $bookmarks = @{}; $status = [ordered]@{}; $cleared = @()
    if ($null -ne $State) { foreach ($k in $State.bookmarks.Keys) { $bookmarks[$k] = $State.bookmarks[$k] } }
    $timeFrom = if ($null -ne $State) { $State.snapshot_at.AddMinutes(-1) } else { $Now.AddMinutes(-$FirstRunMinutes) }
    foreach ($l in $script:UsbLogs) {
        if ($raws.Count -ge $MaxRaw -or $Clock.ElapsedMilliseconds -ge $BudgetMs) { break }
        $name = $l.Name
        try {
            $q = New-Object System.Diagnostics.Eventing.Reader.EventLogQuery($name, [System.Diagnostics.Eventing.Reader.PathType]::LogName, '*')
            $q.ReverseDirection = $true
            $rd = New-Object System.Diagnostics.Eventing.Reader.EventLogReader($q)
            $maxRid = $null
            try { $e0 = $rd.ReadEvent([TimeSpan]::FromMilliseconds(500)); if ($null -ne $e0) { $maxRid = [int64]$e0.RecordId; $e0.Dispose() } } finally { $rd.Dispose() }
        } catch {
            $ex = $_.Exception; while ($ex.InnerException) { $ex = $ex.InnerException }
            $status[$l.Short] = if ($ex -is [System.Diagnostics.Eventing.Reader.EventLogNotFoundException]) { 'missing' } elseif ($ex -is [UnauthorizedAccessException]) { 'denied' } else { 'error' }
            continue
        }
        $status[$l.Short] = 'ok'
        if ($null -eq $maxRid) { continue }
        $bm = $null; if ($bookmarks.ContainsKey($name)) { $bm = [int64]$bookmarks[$name] }
        if ($null -ne $bm -and $maxRid -lt $bm) { $cleared += $l.Short; $bm = [int64]0 }
        if ($null -ne $bm -and $maxRid -eq $bm) { continue }
        if ($null -ne $bm) { $xp = "*[System[$($l.Filter) and EventRecordID>$bm]]" }
        else {
            $since = $timeFrom.ToString('yyyy-MM-ddTHH:mm:ss.fffZ', [Globalization.CultureInfo]::InvariantCulture)
            $xp = "*[System[$($l.Filter) and TimeCreated[@SystemTime&gt;='$since']]]"
        }
        $xml = "<QueryList><Query Id=""0"" Path=""$name""><Select Path=""$name"">$xp</Select></Query></QueryList>"
        $last = $bm
        try {
            $rd = New-Object System.Diagnostics.Eventing.Reader.EventLogReader((New-Object System.Diagnostics.Eventing.Reader.EventLogQuery($name, [System.Diagnostics.Eventing.Reader.PathType]::LogName, $xml)))
            try {
                while ($raws.Count -lt $MaxRaw -and $Clock.ElapsedMilliseconds -lt $BudgetMs) {
                    $e = $null
                    try { $e = $rd.ReadEvent([TimeSpan]::FromMilliseconds(500)) } catch { break }
                    if ($null -eq $e) { $last = $maxRid; break }
                    try {
                        $rid = [int64]$e.RecordId; if ($null -ne $last -and $rid -gt $last) { $last = $rid } elseif ($null -eq $last) { $last = $rid }
                        if ($null -eq $e.TimeCreated) { continue }
                        $raw = ConvertFrom-UsbLogRecord -Log $l.Short -Id ([int]$e.Id) -Data (Get-UsbEventData $e.ToXml()) -At $e.TimeCreated.ToUniversalTime()
                        if ($raw) { [void]$raws.Add($raw) }
                    } catch { } finally { $e.Dispose() }
                }
            } finally { $rd.Dispose() }
        } catch { $status[$l.Short] = 'error' }
        if ($null -ne $last) { $bookmarks[$name] = $last }
    }
    return @{ raws = @($raws); bookmarks = $bookmarks; status = $status; cleared = $cleared }
}

# ================================================================ one run at a time, pending events (pure + small I/O)

function Open-UsbStateLock { param([string]$StateFile, [int]$WaitMs = 5000)
    # The state file's lock (state\usb-state.lock, FileShare None), or $null when another run holds it for -WaitMs.
    # Only "in use by another run" is waited for; any other problem (no rights, no folder) returns $null at once.
    try {
        $dir = Split-Path -Parent $StateFile
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        $path = Join-Path $dir 'usb-state.lock'
    } catch { return $null }
    $until = [datetime]::UtcNow.AddMilliseconds($WaitMs)
    while ($true) {
        try { return [IO.File]::Open($path, 'OpenOrCreate', 'ReadWrite', 'None') }
        catch {
            $ex = $_.Exception; while ($ex.InnerException) { $ex = $ex.InnerException }
            if ($ex -isnot [IO.IOException] -or $ex -is [IO.FileNotFoundException] -or [datetime]::UtcNow -ge $until) { return $null }
            Start-Sleep -Milliseconds 100
        }
    }
}

function Split-UsbPending { param([object[]]$Pending = @(), [object[]]$Events = @(), [int]$MaxEvents = 50, [switch]$KeepPending)
    # -> @{ out = what this run prints (oldest first, at most MaxEvents); pending = what the next run prints again }.
    # Normal: the overflow waits for the next run. -KeepPending: everything stays pending too (the next Zabbix run reports it).
    $all = @(@($Pending | Where-Object { $null -ne $_ }) + @($Events | Where-Object { $null -ne $_ }))
    $out = @($all | Select-Object -First $MaxEvents)
    if ($KeepPending) { $pending = @($all | Select-Object -Last 500) }
    else { $pending = @($all | Select-Object -Skip $MaxEvents | Select-Object -Last 500) }
    return @{ out = $out; pending = $pending }
}

function Merge-UsbRecent { param([object[]]$Recent = @(), [object[]]$Out = @(), [datetime]$NowUtc, [int]$Seconds = 120, [switch]$KeepPending)
    # The events every run printed in the last -Seconds ({at, ev}; kept in the state). A -KeepPending run (Orbit Live) prints
    # them again in front of its own: when the minute's Zabbix run read a plug a moment before Orbit Live did, the push
    # still carries it (the backend keeps each key once). -> @{ out; recent }.
    $cut = $NowUtc.AddSeconds(-$Seconds)
    $kept = @($Recent | Where-Object {
            $null -ne $_ -and $_.PSObject.Properties['at'] -and $_.PSObject.Properties['ev'] -and $null -ne $_.ev -and
            ($t = ConvertFrom-UsbIso $_.at) -and $t -gt $cut -and $t -le $NowUtc.AddSeconds(5)
        })
    $now = ConvertTo-OrbitIso $NowUtc
    $recentNew = @(@($kept) + @($Out | Where-Object { $null -ne $_ } | ForEach-Object { [pscustomobject]@{ at = $now; ev = $_ } }) | Select-Object -Last 100)
    $out = @($Out)
    if ($KeepPending) {
        $have = @{}; foreach ($e in $out) { $have[[string]$e.key] = $true }
        $extra = New-Object System.Collections.ArrayList
        foreach ($r in $kept) { $k = [string]$r.ev.key; if (-not $have.ContainsKey($k)) { $have[$k] = $true; [void]$extra.Add($r.ev) } }
        $out = @(@($extra) + $out)
    }
    return @{ out = $out; recent = $recentNew }
}

# ================================================================ main

if (-not $NoRun) {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $out = [ordered]@{ v = 1; events = @(); present = $null; power = $null; setup = $null; logs = $null; cleared = @(); error = $null }
    $stateLock = $null
    try {
        $nowUtc = [datetime]::UtcNow
        if (-not $StateFile) { $StateFile = Join-Path (Join-Path (Get-OrbitDataDir) 'state') 'usb-state.json' }
        $stateLock = Open-UsbStateLock -StateFile $StateFile -WaitMs $(if ($KeepPending) { 3000 } else { 5000 })
        if ($null -eq $stateLock -and $KeepPending) { throw 'busy: another run is reading the USB state (the next Zabbix run reports it)' }
        $state = Read-UsbState $StateFile
        $newState = @{ snapshot_at = $nowUtc; boot_at = $null; present = @{}; seen_ghost = @{}; bookmarks = @{}; power_bm = $null; setup = $null; pending = @() }
        if ($state) { $newState.setup = $state.setup; $newState.pending = @($state.pending); $newState.snapshot_at = $state.snapshot_at; $newState.power_bm = $state.power_bm }

        # daily setup (SYSTEM / administrators only)
        $isAdmin = $false
        try { $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) } catch { }
        $due = ($null -eq $newState.setup -or $null -eq $newState.setup.at -or ($nowUtc - $newState.setup.at).TotalHours -ge 24)
        if (-not $NoSetup -and $isAdmin -and $due) {
            try { $newState.setup = @{ at = $nowUtc; ok = (Invoke-UsbSetup) } } catch { $out.error = 'setup: ' + (Get-UsbClip $_.Exception.Message 120) }
        }
        if ($newState.setup) { $out.setup = [ordered]@{ at = (ConvertTo-OrbitIso $newState.setup.at); ok = $newState.setup.ok } }
        else { $out.setup = [ordered]@{ at = $null; ok = $null; skipped = $(if ($NoSetup) { 'disabled' } elseif (-not $isAdmin) { 'not admin' } else { 'not due' }) } }

        $logRes = Read-UsbLogs -State $state -Now $nowUtc -FirstRunMinutes $FirstRunMinutes -MaxRaw 300 -Clock $clock -BudgetMs ([int]($BudgetMs * 0.5))
        $out.logs = $logRes.status; $out.cleared = @($logRes.cleared)
        $newState.bookmarks = $logRes.bookmarks

        # power-ons: the real boot time and the System log marks (Fast Startup, hibernate, sleep) since the last run
        $bootAt = Get-UsbBootTime
        $pwSince = if ($state) { $state.snapshot_at } else { $nowUtc }
        $pw = Read-UsbPowerMarks -Since $pwSince -Bookmark $newState.power_bm -Clock $clock -BudgetMs ([int]($BudgetMs * 0.65))

        $ids = Get-UsbPresentIds
        $entries = @(); $presentKnown = ($null -ne $ids)
        if ($presentKnown) {
            $ghostSince = if ($state) { $state.snapshot_at.AddMinutes(-1) } else { $nowUtc.AddDays(-1) }
            $nodes = Read-UsbNodeFacts -PresentIds $ids -GhostSince $ghostSince -Clock $clock -BudgetMs $BudgetMs
            $disks = if (Test-UsbHasStorage $nodes) { @(Read-UsbDiskFacts) } else { @() }
            $entries = @(Join-UsbNodes -Nodes $nodes -Disks $disks)
        }
        $user = $null
        if (@($logRes.raws).Count -gt 0 -or $null -eq $state -or $entries.Count -gt 0) { $user = Get-UsbCurrentUser }
        $res = Invoke-UsbReconcile -State $state -Entries $entries -PresentKnown $presentKnown -Log @($logRes.raws) -Now $nowUtc -BootAt $bootAt `
            -PowerMarks @($pw.marks) -User $user -GapMinutes $GapMinutes -BootGraceSeconds $BootGraceSeconds -ResumeGraceSeconds $ResumeGraceSeconds

        $newState.present = $res.present; $newState.seen_ghost = $res.seen_ghost
        # The snapshot and the System log bookmark move together: a run that could not read the present set looks again next time.
        if ($presentKnown) { $newState.snapshot_at = $nowUtc; if ($null -ne $pw.top) { $newState.power_bm = $pw.top } }
        if ($null -ne $bootAt) { $newState.boot_at = $bootAt } elseif ($state) { $newState.boot_at = $state.boot_at }
        $out.power = [ordered]@{
            boot_at = (ConvertTo-OrbitIso $bootAt); log = $pw.status
            on_at = $(if ($res.power_on) { ConvertTo-OrbitIso $res.power_on.at } else { $null }); how = $(if ($res.power_on) { $res.power_on.how } else { $null })
        }
        $split = Split-UsbPending -Pending @($newState.pending) -Events @($res.events) -MaxEvents $MaxEvents -KeepPending:$KeepPending
        $newState.pending = @($split.pending)
        $rec = Merge-UsbRecent -Recent @(if ($state) { $state.recent }) -Out @($split.out) -NowUtc $nowUtc -KeepPending:$KeepPending
        $newState.recent = @($rec.recent); $all = @($rec.out)
        try { Save-UsbState $StateFile $newState } catch { $out.error = 'state: ' + (Get-UsbClip $_.Exception.Message 120) }
        $out.events = $all
        $out.present = @($res.present.Keys).Count
        if ($all.Count -gt 0) { $out.collected_at = Get-OrbitNowIso }
    } catch {
        $out.error = Get-UsbClip $_.Exception.Message 200
    } finally {
        if ($stateLock) { $stateLock.Dispose() }
    }
    Write-OrbitJson $out -Depth 8
}
