# inventory.ps1 - Zabbix key orbit.inventory (every 1h)
# Hardware + OS inventory as one JSON object. Feeds DeviceDetail.hardware, .os, windows_activation,
# DeviceSummary.hostname/serial/os_name/logged_in_user/uptime_seconds, agent_version.
# Agent 0.2.4 adds monitors, peripherals (keyboards / mice), printers and network_link (cable or Wi-Fi).
# Read-only. Windows PowerShell 5.1.

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

function Get-Cim1 { param([string]$Class, [string]$Ns = 'root/cimv2', [string]$Filter)
    try {
        if ($Filter) { return @(Get-CimInstance -Namespace $Ns -ClassName $Class -Filter $Filter -OperationTimeoutSec 5 -ErrorAction Stop) }
        return @(Get-CimInstance -Namespace $Ns -ClassName $Class -OperationTimeoutSec 5 -ErrorAction Stop)
    } catch { return @() }
}
function Get-Trim { param($s) if ($null -eq $s) { return $null }; $t = ([string]$s).Trim(); if ($t) { return $t } else { return $null } }
function Get-Gb { param($bytes) if ($null -eq $bytes) { return $null }; return [math]::Round(([double]$bytes) / 1GB, 1) }

# ---- Windows activation: started first, collected at the end ----
# SoftwareLicensingProduct can take 1-5 s when the Software Protection service (sppsvc) has to start, so the
# query runs on a second runspace while the rest of the inventory is read (a fixed wait cap keeps the item
# inside its timeout). Filtered in WMI to Windows itself (the Windows ApplicationID, not Office) with a product
# key installed. Only the 5-character PartialProductKey is read: the full product key is never read or sent.
$licAppId = '55c92734-d682-4d71-983e-d6ec3f16059f'
$licWaitMs = 6000
$licClock = [Diagnostics.Stopwatch]::StartNew()
$licPs = $null; $licAsync = $null
try {
    $licPs = [powershell]::Create()
    [void]$licPs.AddScript({
        param($AppId)
        $ProgressPreference = 'SilentlyContinue'
        $f = "ApplicationID='$AppId' AND PartialProductKey IS NOT NULL"
        $p = @('Name', 'Description', 'LicenseStatus', 'PartialProductKey', 'ProductKeyChannel')
        # LicenseIsAddon (e.g. an ESU add-on) is missing on very old Windows builds: then ask without it.
        try { @(Get-CimInstance -ClassName SoftwareLicensingProduct -Filter $f -Property ($p + 'LicenseIsAddon') -OperationTimeoutSec 5 -ErrorAction Stop) }
        catch [Microsoft.Management.Infrastructure.CimException] {
            if ($_.Exception.NativeErrorCode -ne 'InvalidQuery') { throw }
            @(Get-CimInstance -ClassName SoftwareLicensingProduct -Filter $f -Property $p -OperationTimeoutSec 5 -ErrorAction Stop)
        }
    }.ToString()).AddArgument($licAppId)
    $licAsync = $licPs.BeginInvoke()
} catch { $licPs = $null }

function Get-LicenseChannel { param($Channel, $Description)
    # ProductKeyChannel ("Retail", "OEM:DM", "Volume:GVLK", "Volume:MAK", "Volume:CSVLK", "Retail:TB:Eval") or the
    # Description ("Windows(R) Operating System, VOLUME_KMSCLIENT channel") -> a short, stable name.
    $c = '{0} {1}' -f $Channel, $Description
    if ($c -match 'Eval|TIMEBASED') { return 'Evaluation' }
    if ($c -match 'GVLK|KMSCLIENT') { return 'Volume KMS' }
    if ($c -match 'MAK') { return 'Volume MAK' }
    if ($c -match 'CSVLK|VOLUME_KMS') { return 'Volume KMS host' }
    if ($c -match 'OEM') { return 'OEM' }
    if ($c -match 'Retail') { return 'Retail' }
    $t = Get-Trim $Channel
    if ($t -and $t.Length -le 40) { return $t }
    return $null
}

function Get-WindowsActivation {
    # {status, status_code, channel, product, partial_key}. LicenseStatus: 0 unlicensed, 1 licensed,
    # 2 OOB grace, 3 OOT grace, 4 non-genuine grace, 5 notification, 6 extended grace.
    $out = [ordered]@{ status = 'unknown'; status_code = $null; channel = $null; product = $null; partial_key = $null }
    if ($null -eq $licPs -or $null -eq $licAsync) { return $out }
    try {
        $left = [math]::Max(0, $licWaitMs - [int]$licClock.ElapsedMilliseconds)
        if (-not $licAsync.AsyncWaitHandle.WaitOne($left)) { [void]$licPs.BeginStop($null, $null); return $out }
        $rows = @($licPs.EndInvoke($licAsync) | Where-Object { $null -ne $_ })
    } catch { return $out }
    if ($rows.Count -eq 0) { $out.status = 'unlicensed'; return $out }   # no product key installed at all
    $main = @($rows | Where-Object { -not ($_.PSObject.Properties['LicenseIsAddon'] -and $_.LicenseIsAddon) })
    if ($main.Count -eq 0) { $main = $rows }
    $pick = @($main | Where-Object { $null -ne $_.LicenseStatus -and [int]$_.LicenseStatus -eq 1 } | Select-Object -First 1)
    if ($pick.Count -eq 0) { $pick = @($main | Select-Object -First 1) }
    $r = $pick[0]
    if ($null -ne $r.LicenseStatus) {
        $code = [int]$r.LicenseStatus
        $out.status_code = $code
        $out.status = switch ($code) { 0 { 'unlicensed' } 1 { 'licensed' } 5 { 'notification' } { @(2, 3, 4, 6) -contains $_ } { 'grace' } default { 'unknown' } }
    }
    $out.channel = Get-LicenseChannel $r.ProductKeyChannel $r.Description
    $name = Get-Trim $r.Name
    if ($name) { $out.product = $name.Substring(0, [math]::Min(100, $name.Length)) }
    $pk = Get-Trim $r.PartialProductKey
    if ($pk -and $pk -cmatch '^[A-Z0-9]{5}$') { $out.partial_key = $pk }
    return $out
}

$cs   = Get-Cim1 'Win32_ComputerSystem' | Select-Object -First 1
$bios = Get-Cim1 'Win32_BIOS' | Select-Object -First 1
$os   = Get-Cim1 'Win32_OperatingSystem' | Select-Object -First 1
$cpus = @(Get-Cim1 'Win32_Processor')
$mem  = @(Get-Cim1 'Win32_PhysicalMemory')
$ldisks = @(Get-Cim1 'Win32_LogicalDisk' -Filter 'DriveType=3')

# Physical disks (media type). Needs admin/SYSTEM; returns nothing for normal users.
$pdisks = @(Get-Cim1 'MSFT_PhysicalDisk' 'root/Microsoft/Windows/Storage')
$parts  = @()
if ($pdisks.Count -gt 0) { $parts = @(Get-Cim1 'MSFT_Partition' 'root/Microsoft/Windows/Storage') }

function Get-MediaName { param($pd)
    if ($null -eq $pd) { return 'unknown' }
    if ([int]$pd.BusType -eq 7) { return 'usb' }
    if ([int]$pd.BusType -eq 17) { return 'nvme' }
    switch ([int]$pd.MediaType) { 3 { return 'hdd' } 4 { return 'ssd' } 5 { return 'scm' } }
    if ($pd.FriendlyName -match 'Virtual') { return 'virtual' }
    return 'unknown'
}

# ---- Disk health (backend app/disk_health.py) ----
# MSFT_PhysicalDisk.HealthStatus and OperationalStatus, plus SMART failure prediction and reliability counters.
# All read-only, all wrapped so a missing/denied value never fails the item.
$healthMap = @{ 0 = 'healthy'; 1 = 'warning'; 2 = 'unhealthy'; 5 = 'unknown' }
$opMap = @{ 3 = 'Degraded'; 5 = 'Predictive Failure'; 6 = 'Error'; 7 = 'Non-Recoverable Error'; 10 = 'Stopped'; 12 = 'No Contact'; 13 = 'Lost Communication' }
function Get-DiskHealthName { param($v) if ($null -eq $v) { return 'unknown' }; $n = $healthMap[[int]$v]; if ($n) { return $n } else { return 'unknown' } }
function Get-OpStatusText {
    # The first non-OK status text, else "OK", else $null. OperationalStatus is an array of numeric codes.
    param($arr)
    foreach ($x in @($arr)) { if ($null -ne $x -and $opMap.ContainsKey([int]$x)) { return $opMap[[int]$x] } }
    if (@($arr | Where-Object { [int]$_ -eq 2 }).Count -gt 0) { return 'OK' }
    return $null
}
# SMART prediction (root\wmi). Mapping a status row to one physical disk is unreliable, so only a single-disk PC
# gets the OR of all statuses; multi-disk PCs get $null (unmapped). SYSTEM can read this; a normal user cannot.
$predictAny = $null
$fp = @(Get-Cim1 'MSStorageDriver_FailurePredictStatus' 'root/wmi')
if ($fp.Count -gt 0) { $predictAny = [bool](@($fp | Where-Object { $_.PredictFailure }).Count -gt 0) }

$pdByNum = @{}
foreach ($p in $pdisks) { $pdByNum[[string]$p.DeviceId] = $p }
$diskNumByLetter = @{}
foreach ($p in $parts) { if ($p.DriveLetter -and [int][char]$p.DriveLetter -ne 0) { $diskNumByLetter[([string]$p.DriveLetter).ToUpper()] = [string]$p.DiskNumber } }

$disks = @(foreach ($d in $ldisks) {
    $letter = ([string]$d.DeviceID).TrimEnd(':').ToUpper()
    $pd = $null
    if ($diskNumByLetter.ContainsKey($letter)) { $pd = $pdByNum[$diskNumByLetter[$letter]] }
    [ordered]@{
        name    = [string]$d.DeviceID
        size_gb = Get-Gb $d.Size
        free_gb = Get-Gb $d.FreeSpace
        media   = Get-MediaName $pd
    }
})

$physicalDisks = @(foreach ($p in $pdisks) {
    $rel = $null
    try { $rel = @(Get-CimAssociatedInstance -InputObject $p -ResultClassName MSFT_StorageReliabilityCounter -OperationTimeoutSec 3 -ErrorAction Stop)[0] } catch { }
    $disk = [ordered]@{
        model              = Get-Trim $p.FriendlyName
        serial             = Get-Trim $p.SerialNumber
        size_gb            = Get-Gb $p.Size
        media              = Get-MediaName $p
        health             = Get-DiskHealthName $p.HealthStatus
        operational_status = Get-OpStatusText $p.OperationalStatus
        predict_failure    = $(if ($pdisks.Count -eq 1) { $predictAny } else { $null })
        temperature_c      = $null
        wear_pct           = $null
        power_on_hours     = $null
        read_errors        = $null
        write_errors       = $null
    }
    if ($rel) {
        if ($null -ne $rel.Temperature -and [int]$rel.Temperature -gt 0) { $disk.temperature_c = [int]$rel.Temperature }
        if ($null -ne $rel.Wear) { $disk.wear_pct = [int]$rel.Wear }
        if ($null -ne $rel.PowerOnHours) { $disk.power_on_hours = [int]$rel.PowerOnHours }
        if ($null -ne $rel.ReadErrorsUncorrected) { $disk.read_errors = [int]$rel.ReadErrorsUncorrected }
        if ($null -ne $rel.WriteErrorsUncorrected) { $disk.write_errors = [int]$rel.WriteErrorsUncorrected }
    }
    $disk
})
if ($physicalDisks.Count -eq 0) {
    # Fallback that works without admin (no media type).
    $physicalDisks = @(foreach ($p in (Get-Cim1 'Win32_DiskDrive')) {
        [ordered]@{ model = Get-Trim $p.Model; serial = Get-Trim $p.SerialNumber; size_gb = Get-Gb $p.Size; media = 'unknown' }
    })
}

$modules = @(foreach ($m in $mem) {
    [ordered]@{
        slot         = Get-Trim $m.DeviceLocator
        size_gb      = Get-Gb $m.Capacity
        speed_mhz    = $m.Speed
        manufacturer = Get-Trim $m.Manufacturer
        serial       = Get-Trim $m.SerialNumber
    }
})

# RAM: prefer installed modules, fall back to what the OS sees.
$ramGb = $null
if ($modules.Count -gt 0) { $ramGb = [math]::Round((($mem | Measure-Object -Property Capacity -Sum).Sum) / 1GB, 1) }
elseif ($cs) { $ramGb = Get-Gb $cs.TotalPhysicalMemory }

# OS version details from the registry (display version like 22H2, build + UBR).
$displayVersion = $null; $build = $null
try {
    $cv = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' -ErrorAction Stop
    $displayVersion = if ($cv.PSObject.Properties['DisplayVersion']) { $cv.DisplayVersion } elseif ($cv.PSObject.Properties['ReleaseId']) { $cv.ReleaseId } else { $null }
    $build = [string]$cv.CurrentBuild
    if ($cv.PSObject.Properties['UBR']) { $build = '{0}.{1}' -f $cv.CurrentBuild, $cv.UBR }
} catch { if ($os) { $build = [string]$os.BuildNumber } }

$lastBoot = $null; $uptime = $null
if ($os -and $os.LastBootUpTime) {
    $lastBoot = ConvertTo-OrbitIso $os.LastBootUpTime
    $uptime = [int64]([datetime]::Now - [datetime]$os.LastBootUpTime).TotalSeconds
}

$domain = $null; $workgroup = $null; $partOfDomain = $false
if ($cs) {
    $partOfDomain = [bool]$cs.PartOfDomain
    if ($partOfDomain) { $domain = Get-Trim $cs.Domain } else { $workgroup = Get-Trim $cs.Workgroup; if (-not $workgroup) { $workgroup = Get-Trim $cs.Domain } }
}

$productType = if ($os) { [int]$os.ProductType } else { 0 }   # 1 workstation, 2 DC, 3 server

# ---- Device identity ----
# Many boards (e.g. Gigabyte desktop boards) ship with a placeholder BIOS serial such as
# "Default string" or "To be filled by O.E.M.". Then bios_serial is NOT unique, so we also send
# the SMBIOS UUID, the baseboard serial and a device_key = the first real value of
# bios_serial > system_uuid > baseboard_serial > MAC of the first physical NIC.
$placeholder = '^(|default string|to be filled by o\.e\.m\.?|system serial number|chassis serial number|base board serial number|serialnumber|none|n/?a|not specified|not applicable|invalid|oem|o\.e\.m\.?|0+|1234567890|123456789|x+|\.+)$'
function Test-RealId { param($v) if ($null -eq $v) { return $false }; return -not (([string]$v).Trim().ToLowerInvariant() -match $placeholder) }
$csp = @(Get-Cim1 'Win32_ComputerSystemProduct') | Select-Object -First 1
$bb  = @(Get-Cim1 'Win32_BaseBoard') | Select-Object -First 1
$uuid = if ($csp) { Get-Trim $csp.UUID } else { $null }
if ($uuid -and ($uuid -match '^[0F-]+$' -or $uuid -eq '03000200-0400-0500-0006-000700080009')) { $uuid = $null }
$bbSerial = if ($bb) { Get-Trim $bb.SerialNumber } else { $null }
$biosSerial = if ($bios) { Get-Trim $bios.SerialNumber } else { $null }
$firstMac = $null
try {
    foreach ($n in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
        if ($n.NetworkInterfaceType -eq 'Ethernet' -or $n.NetworkInterfaceType -eq 'Wireless80211') {
            $b = $n.GetPhysicalAddress().GetAddressBytes()
            if ($b.Length -eq 6 -and $n.Description -notmatch 'Virtual|Hyper-V|VPN|TAP|Loopback|Bluetooth') { $firstMac = (($b | ForEach-Object { $_.ToString('X2') }) -join ':'); break }
        }
    }
} catch { }
$deviceKey = $null; $deviceKeySource = $null
if (Test-RealId $biosSerial) { $deviceKey = $biosSerial; $deviceKeySource = 'bios_serial' }
elseif ($uuid) { $deviceKey = $uuid; $deviceKeySource = 'system_uuid' }
elseif (Test-RealId $bbSerial) { $deviceKey = $bbSerial; $deviceKeySource = 'baseboard_serial' }
elseif ($firstMac) { $deviceKey = $firstMac; $deviceKeySource = 'mac' }

# ---- Chassis (Pending-page type guess: rack server vs desktop "shared PC") ----
# Win32_SystemEnclosure.ChassisTypes (SMBIOS): 23 rack; 17 main system, 22 storage, 25 multi-system,
# 28 blade, 29 blade enclosure -> server; desktop/tower/mini/all-in-one -> desktop; portable/laptop/
# notebook/tablet -> laptop. A virtual machine is recognised by its model/manufacturer first (Hyper-V VMs
# report a desktop chassis).
$chassisTypes = @()
foreach ($e in (Get-Cim1 'Win32_SystemEnclosure')) { foreach ($t in @($e.ChassisTypes)) { if ($null -ne $t) { $chassisTypes += [int]$t } } }
$chassis = 'unknown'
$hwText = if ($cs) { '{0} {1}' -f $cs.Manufacturer, $cs.Model } else { '' }
if ($hwText -match 'Virtual Machine|VMware|VirtualBox|innotek|QEMU|KVM|Xen|Bochs|Parallels|Hyper-V') { $chassis = 'vm' }
elseif ($chassisTypes -contains 23) { $chassis = 'rack' }
elseif (@($chassisTypes | Where-Object { @(17, 18, 19, 20, 21, 22, 25, 28, 29) -contains $_ }).Count -gt 0) { $chassis = 'server' }
elseif (@($chassisTypes | Where-Object { @(8, 9, 10, 11, 14, 30, 31, 32) -contains $_ }).Count -gt 0) { $chassis = 'laptop' }
elseif (@($chassisTypes | Where-Object { @(3, 4, 5, 6, 7, 13, 15, 16, 24, 34, 35, 36) -contains $_ }).Count -gt 0) { $chassis = 'desktop' }
elseif ($chassisTypes.Count -gt 0 -and @($chassisTypes | Where-Object { $_ -ne 2 }).Count -gt 0) { $chassis = 'other' }

# ---- MeshCentral agent id (links the device to remote access in the dashboard) ----
# The Mesh agent keeps its node id in the registry, in MeshCentral's own base64 alphabet (@ and $).
$meshNodeId = $null
try {
    $n = Get-Trim ([string](Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Open Source\Mesh Agent' -Name NodeId -ErrorAction Stop).NodeId)
    $n = $n.Replace('+', '@').Replace('/', '$')
    if ($n -match '^[A-Za-z0-9@$]{40,100}$') { $meshNodeId = "node//$n" }
} catch { }

$cpuName = $null; $cores = 0; $threads = 0
foreach ($c in $cpus) { if (-not $cpuName) { $cpuName = (Get-Trim $c.Name) -replace '\s+', ' ' }; $cores += [int]$c.NumberOfCores; $threads += [int]$c.NumberOfLogicalProcessors }

# ---- Monitors (agent 0.2.4) ----
# root\wmi WmiMonitorID: EDID data of the connected (active) monitors. It needs SYSTEM or admin: a normal user gets
# "access denied" and the list stays empty. The maker is a 3-letter PnP code ("DEL"); common ones get their name.
$pnpMakers = @{ DEL = 'Dell'; SAM = 'Samsung'; SEC = 'Samsung'; ACR = 'Acer'; AUS = 'ASUS'; LEN = 'Lenovo'; HWP = 'HP'; HPN = 'HP'
    GSM = 'LG'; LGD = 'LG'; BNQ = 'BenQ'; PHL = 'Philips'; VSC = 'ViewSonic'; AOC = 'AOC'; SNY = 'Sony'; ENC = 'EIZO'; NEC = 'NEC'
    IVM = 'iiyama'; MSI = 'MSI'; GBT = 'Gigabyte'; HKC = 'HKC'; AUO = 'AU Optronics'; BOE = 'BOE'; CMN = 'Innolux'; SHP = 'Sharp'
    MEI = 'Panasonic'; FUS = 'Fujitsu'; APP = 'Apple'; HSD = 'Hannspree'; XMI = 'Xiaomi' }
function ConvertFrom-EdidChars { param($Codes)
    if ($null -eq $Codes) { return $null }
    $s = -join (@($Codes) | Where-Object { $null -ne $_ -and [int]$_ -gt 31 -and [int]$_ -lt 127 } | ForEach-Object { [char][int]$_ })
    return Get-Trim $s
}
$monitors = @(foreach ($m in (Get-Cim1 'WmiMonitorID' 'root/wmi')) {
    if ($m.PSObject.Properties['Active'] -and $m.Active -eq $false) { continue }
    $code = ConvertFrom-EdidChars $m.ManufacturerName
    $serial = ConvertFrom-EdidChars $m.SerialNumberID
    if ($serial -and $serial -match '^0+$') { $serial = $null }
    $year = $null
    if ($m.YearOfManufacture -and [int]$m.YearOfManufacture -ge 1990 -and [int]$m.YearOfManufacture -le 2100) { $year = [int]$m.YearOfManufacture }
    [ordered]@{
        manufacturer = $(if ($code -and $pnpMakers.ContainsKey($code)) { $pnpMakers[$code] } else { $code })
        model        = ConvertFrom-EdidChars $m.UserFriendlyName
        serial       = $serial
        year         = $year
    }
})

# ---- Keyboards and mice (agent 0.2.4) ----
# Only devices Windows has now (Win32_Keyboard / Win32_PointingDevice list present devices), one entry per name.
# The virtual keyboard and mouse of every Remote Desktop session (TERMINPUT_BUS, "Remote Desktop ...") are skipped.
function Get-InputDevices { param([string]$Class)
    $seen = @{}
    foreach ($k in (Get-Cim1 $Class)) {
        $pnp = [string]$k.PNPDeviceID
        $name = Get-Trim $k.Name
        if (-not $name -or $pnp -match '^(TERMINPUT_BUS|ROOT)\\' -or $name -match 'Remote Desktop') { continue }
        if ($null -ne $k.ConfigManagerErrorCode -and [int]$k.ConfigManagerErrorCode -ne 0) { continue }
        if (-not $seen.ContainsKey($name.ToLowerInvariant())) { $seen[$name.ToLowerInvariant()] = [ordered]@{ name = $name } }
    }
    return @($seen.Values)
}
$peripherals = [ordered]@{ keyboards = @(Get-InputDevices 'Win32_Keyboard'); mice = @(Get-InputDevices 'Win32_PointingDevice') }

# ---- Printers (agent 0.2.4) ----
# From the registry, not Win32_Printer: the spooler query takes 0.5-1 s (more with unreachable network printers) and,
# as SYSTEM, does not show the signed-in users' own printer connections. Machine printers: HKLM ...\Print\Printers.
# Per-user connections (\\server\printer) and each user's default printer: the loaded user hives (SYSTEM can read
# them; a normal user reads only their own). Skipped: printers Remote Desktop brings from the client PC
# ("(redirected 2)", port TS001) and the built-in virtual ones (Print to PDF, XPS, OneNote, Fax).
$printerMap = [ordered]@{}
$virtualDriver = 'Microsoft Print To PDF|Microsoft XPS Document Writer|OneNote|Microsoft Shared Fax|Remote Desktop Easy Print'
$virtualPort = '^(PORTPROMPT:|nul:|SHRFAX:|XPSPort:|FILE:|TS\d+)$'
function Test-NetworkPort { param([string]$Port) return [bool]($Port -match '^(\\\\|IP_|WSD|https?://)' -or $Port -match '^\d{1,3}(\.\d{1,3}){3}(_\d+)?$') }
try {
    $pk = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('SYSTEM\CurrentControlSet\Control\Print\Printers')
    if ($pk) {
        foreach ($n in $pk.GetSubKeyNames()) {
            try {
                $k = $pk.OpenSubKey($n); if (-not $k) { continue }
                $port = Get-Trim $k.GetValue('Port'); $driver = Get-Trim $k.GetValue('Printer Driver')
                $attr = 0; try { $attr = [int]$k.GetValue('Attributes', 0) } catch { }
                $k.Close()
                if ($n -match '\(redirected \d+\)$' -or ($port -and $port -match $virtualPort) -or ($driver -and $driver -match $virtualDriver)) { continue }
                $printerMap[$n.ToLowerInvariant()] = [ordered]@{
                    name = $n; driver = $driver; port = $port
                    network = [bool](($attr -band 0x10) -or ($port -and (Test-NetworkPort $port)))
                    default = $false; shared = [bool]($attr -band 0x8)
                }
            } catch { }
        }
        $pk.Close()
    }
} catch { }
$defaultPrinters = @{}
foreach ($sid in (Get-OrbitUserHives)) {
    try {
        $w = [Microsoft.Win32.Registry]::Users.OpenSubKey("$sid\Software\Microsoft\Windows NT\CurrentVersion\Windows")
        if ($w) { $dev = [string]$w.GetValue('Device'); $w.Close(); if ($dev) { $defaultPrinters[($dev -split ',')[0].Trim().ToLowerInvariant()] = $true } }
    } catch { }
    try {
        $ck = [Microsoft.Win32.Registry]::Users.OpenSubKey("$sid\Printers\Connections")
        if ($ck) {
            foreach ($c in $ck.GetSubKeyNames()) {
                # ",,server,printer" -> \\server\printer
                $parts = $c.Split(',')
                if ($parts.Count -lt 4) { continue }
                $name = '\\{0}\{1}' -f $parts[2], ($parts[3..($parts.Count - 1)] -join ',')
                if (-not $printerMap.Contains($name.ToLowerInvariant())) {
                    $printerMap[$name.ToLowerInvariant()] = [ordered]@{ name = $name; driver = $null; port = $null; network = $true; default = $false; shared = $false }
                }
            }
            $ck.Close()
        }
    } catch { }
}
$printers = @(foreach ($key in @($printerMap.Keys)) {
    $p = $printerMap[$key]
    if ($defaultPrinters.ContainsKey($key)) { $p.default = $true }
    $p
})
if ($printers.Count -gt 50) { $printers = @($printers | Select-Object -First 50) }

# ---- Network link: cable or Wi-Fi (agent 0.2.4) ----
# The media of the network cards that are up (virtual, VPN and Bluetooth adapters skipped). For Wi-Fi, "netsh wlan
# show interfaces" gives the network name (SSID), signal, band and link speeds. Nothing else is read from it:
# never the Wi-Fi password or the saved profiles. netsh runs only on a PC with a Wi-Fi card that is up.
$linkKinds = @{}
$virtualNic = 'Virtual|Hyper-V|VirtualBox|VMware|VPN|TAP-|TAP Adapter|Tunnel|Npcap|Loopback|Bluetooth|WAN Miniport|Fortinet|Forti|AnyConnect|WireGuard|Wi-Fi Direct|Kernel Debug'
try {
    foreach ($n in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
        if ($n.OperationalStatus -ne 'Up' -or $n.Description -match $virtualNic -or $n.Name -match $virtualNic) { continue }
        $t = [string]$n.NetworkInterfaceType
        if ($t -eq 'Wireless80211') { $linkKinds['wifi'] = $true }
        elseif ($t -match '^(Ethernet|GigabitEthernet|FastEthernet)') { $linkKinds['ethernet'] = $true }
    }
} catch { }
$wifi = $null
if ($linkKinds.ContainsKey('wifi')) {
    $wifi = [ordered]@{ ssid = $null; signal_pct = $null; band = $null; rx_mbps = $null; tx_mbps = $null }
    try {
        $netsh = Join-Path $env:SystemRoot 'System32\netsh.exe'
        $lines = @(& $netsh wlan show interfaces 2>$null)
        $channel = $null; $state = $null
        foreach ($l in $lines) {
            if ($l -notmatch '^\s*([^:]+?)\s*:\s*(.*?)\s*$') { continue }
            $k = $Matches[1]; $v = $Matches[2]
            if ($k -eq 'Name' -and $null -ne $wifi.ssid) { break }   # a second Wi-Fi card: the first connected one wins
            switch -Regex ($k) {
                '^State$' { $state = $v }
                '^SSID$' { if ($v) { $wifi.ssid = $v.Substring(0, [math]::Min(64, $v.Length)) } }
                '^Signal$' { if ($v -match '^(\d{1,3})\s*%') { $wifi.signal_pct = [int]$Matches[1] } }
                '^Band$' { if ($v -match '^\d+(\.\d+)?\s*GHz$') { $wifi.band = $v } }
                '^Channel$' { if ($v -match '^\d+$') { $channel = [int]$v } }
                '^Receive rate' { $d = 0.0; if ([double]::TryParse($v, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$d)) { $wifi.rx_mbps = [math]::Round($d, 1) } }
                '^Transmit rate' { $d = 0.0; if ([double]::TryParse($v, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$d)) { $wifi.tx_mbps = [math]::Round($d, 1) } }
            }
        }
        if (-not $wifi.band -and $channel) { $wifi.band = $(if ($channel -gt 14) { '5 GHz' } else { '2.4 GHz' }) }
        if ($state -match '^(disconnected|disconnecting|authenticating|associating|discovering)$') { $wifi.ssid = $null; $wifi.signal_pct = $null; $wifi.rx_mbps = $null; $wifi.tx_mbps = $null }
    } catch { }
}
$networkLink = [ordered]@{
    kind = $(if ($linkKinds.ContainsKey('wifi') -and $linkKinds.ContainsKey('ethernet')) { 'both' } elseif ($linkKinds.ContainsKey('wifi')) { 'wifi' } elseif ($linkKinds.ContainsKey('ethernet')) { 'ethernet' } else { 'none' })
    wifi = $wifi
}

$result = [ordered]@{
    hostname        = $env:COMPUTERNAME
    fqdn            = $(try { $g = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties(); if ($g.DomainName) { '{0}.{1}' -f $g.HostName, $g.DomainName } else { $g.HostName } } catch { $null })
    domain          = $domain
    workgroup       = $workgroup
    part_of_domain  = $partOfDomain
    logged_in_user  = if ($cs) { Get-Trim $cs.UserName } else { $null }
    manufacturer    = if ($cs) { Get-Trim $cs.Manufacturer } else { $null }
    model           = if ($cs) { Get-Trim $cs.Model } else { $null }
    bios_serial     = $biosSerial
    bios_serial_is_placeholder = -not (Test-RealId $biosSerial)
    system_uuid     = $uuid
    baseboard_serial = $bbSerial
    device_key      = $deviceKey
    device_key_source = $deviceKeySource
    bios_version    = if ($bios) { Get-Trim $bios.SMBIOSBIOSVersion } else { $null }
    chassis         = $chassis
    chassis_types   = @($chassisTypes)
    cpu             = $cpuName
    cpu_cores       = $cores
    cpu_threads     = $threads
    ram_gb          = $ramGb
    memory_modules  = $modules
    disks           = $disks
    physical_disks  = $physicalDisks
    os              = [ordered]@{
        name            = if ($os) { Get-Trim $os.Caption } else { $null }
        version         = if ($os) { [string]$os.Version } else { $null }
        display_version = $displayVersion
        build           = $build
        architecture    = if ($os) { Get-Trim $os.OSArchitecture } else { $null }
        product_type    = switch ($productType) { 1 { 'workstation' } 2 { 'domain_controller' } 3 { 'server' } default { 'unknown' } }
        install_date    = if ($os) { ConvertTo-OrbitIso $os.InstallDate } else { $null }
        last_boot_at    = $lastBoot
    }
    monitors        = $monitors
    peripherals     = $peripherals
    printers        = $printers
    network_link    = $networkLink
    windows_activation = Get-WindowsActivation   # collected last: the query ran in parallel
    uptime_seconds  = $uptime
    mesh_node_id    = $meshNodeId
    agent_version   = $script:OrbitVersion
    collected_at    = Get-OrbitNowIso
}

Write-OrbitJson $result
