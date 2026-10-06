# events.ps1 - Zabbix key orbit.events (every 5 min, agent 0.2.4)
# Things that happened on the PC since the previous run, from Windows event logs:
#   bsod           System log, Microsoft-Windows-WER-SystemErrorReporting 1001 ("rebooted from a bugcheck")
#   app_crash      Application log, "Application Error" 1000
#   app_hang       Application log, "Application Hang" 1002
#   (USB and other peripheral events moved to collectors\usb.ps1, key orbit.usb: plug-ins while the PC was off,
#   removals, phones, keyboards, ... See docs/usb-events.md.)
# Output: {events:[{kind, at, title, detail:{...}, key}], collected_at, sources:{...}}, oldest first.
# `key` is stable for the same event (the backend stores each key once per device, so a re-sent event is dropped).
#
# Cursor: cache\events-cursor.json keeps, per log, the time and record id of the last event read, plus (old) USB
# serials. The first run looks back -FirstRunDays (30); at most -MaxEvents (200) are sent per run
# and the rest follow next run; reading stops after -BudgetMs, so the item never hangs.
# Read-only apart from its own cursor file. Works as a normal user (System, Application and the two
# Microsoft-Windows logs are readable by interactive users).

param([int]$MaxEvents = 200, [int]$FirstRunDays = 30, [int]$BudgetMs = 4000)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$clock = [Diagnostics.Stopwatch]::StartNew()
$cursorFile = Join-Path (Get-OrbitCacheDir) 'events-cursor.json'
$nowUtc = [datetime]::UtcNow

# ---- cursor ----
$cursor = @{ logs = @{}; usb = @{} }
try {
    $c = [IO.File]::ReadAllText($cursorFile) | ConvertFrom-Json
    foreach ($p in @($c.logs.PSObject.Properties)) { $cursor.logs[$p.Name] = @{ at = [int64]$p.Value.at; record = [int64]$p.Value.record } }
    foreach ($p in @($c.usb.PSObject.Properties)) { $cursor.usb[$p.Name] = [int64]$p.Value }
} catch { }

function Get-Since { param([string]$Log)
    $first = $nowUtc.AddDays(-$FirstRunDays)
    if ($cursor.logs.ContainsKey($Log)) {
        try {
            $at = [datetime]::FromBinary($cursor.logs[$Log].at)
            # A cursor from the future (clock jump) or older than the first-run window: start over.
            if ($at -gt $first -and $at -le $nowUtc.AddMinutes(5)) { return @($at, $cursor.logs[$Log].record) }
        } catch { }
    }
    return @($first, [int64]0)
}

function Get-KeyHash { param([string]$Text)
    $sha = [Security.Cryptography.SHA1]::Create()
    return -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text))[0..9] | ForEach-Object { $_.ToString('x2') })
}

function Get-EventData {
    # Named <Data Name="x"> values, plus the unnamed ones by position ("0", "1", ...).
    param($Record)
    $doc = New-Object System.Xml.XmlDocument
    $doc.LoadXml($Record.ToXml())
    $data = @{}; $i = 0
    foreach ($n in $doc.GetElementsByTagName('Data')) {
        $name = $n.GetAttribute('Name')
        if ($name) { $data[$name] = $n.InnerText }
        $data[[string]$i] = $n.InnerText
        $i++
    }
    return $data
}

function Get-Clip { param($Value, [int]$Max = 200)
    if ($null -eq $Value) { return $null }
    $t = ([string]$Value).Replace([string][char]0, '').Trim()
    if (-not $t -or $t -eq 'NULL') { return $null }
    if ($t.Length -gt $Max) { $t = $t.Substring(0, $Max) }
    return $t
}

# Well-known stop codes (a few hint at hardware: 0x124 WHEA and 0x101 clock watchdog often mean the CPU).
$stopNames = @{
    '0x0000000A' = 'IRQL_NOT_LESS_OR_EQUAL'; '0x0000001A' = 'MEMORY_MANAGEMENT'; '0x0000001E' = 'KMODE_EXCEPTION_NOT_HANDLED'
    '0x00000019' = 'BAD_POOL_HEADER'; '0x00000024' = 'NTFS_FILE_SYSTEM'; '0x0000003B' = 'SYSTEM_SERVICE_EXCEPTION'
    '0x00000050' = 'PAGE_FAULT_IN_NONPAGED_AREA'; '0x0000007A' = 'KERNEL_DATA_INPAGE_ERROR'; '0x0000007E' = 'SYSTEM_THREAD_EXCEPTION_NOT_HANDLED'
    '0x0000007F' = 'UNEXPECTED_KERNEL_MODE_TRAP'; '0x0000009F' = 'DRIVER_POWER_STATE_FAILURE'; '0x000000C2' = 'BAD_POOL_CALLER'
    '0x000000D1' = 'DRIVER_IRQL_NOT_LESS_OR_EQUAL'; '0x000000EF' = 'CRITICAL_PROCESS_DIED'; '0x000000F4' = 'CRITICAL_OBJECT_TERMINATION'
    '0x00000101' = 'CLOCK_WATCHDOG_TIMEOUT'; '0x00000116' = 'VIDEO_TDR_FAILURE'; '0x00000124' = 'WHEA_UNCORRECTABLE_ERROR'
    '0x00000133' = 'DPC_WATCHDOG_VIOLATION'; '0x00000139' = 'KERNEL_SECURITY_CHECK_FAILURE'; '0x00000154' = 'UNEXPECTED_STORE_EXCEPTION'
    '0x000001CA' = 'SYNTHETIC_WATCHDOG_TIMEOUT'
}

function ConvertTo-OrbitEvent {
    # One event log record -> an Orbit event (or $null when it is not one we report).
    param([string]$Source, $Record, [datetime]$AtUtc)
    $d = Get-EventData $Record
    $at = ConvertTo-OrbitIso $AtUtc
    switch ($Source) {
        'bsod' {
            $p1 = Get-Clip $(if ($d.ContainsKey('param1')) { $d['param1'] } else { $d['0'] }) 300
            $code = $null
            if ($p1 -and $p1 -match '^(0x[0-9a-fA-F]+)') { $code = '0x{0}' -f ([Convert]::ToUInt64($Matches[1].Substring(2), 16).ToString('X8')) }
            $name = if ($code -and $stopNames.ContainsKey($code)) { $stopNames[$code] } else { $null }
            $title = if ($code) { "Blue screen: stop code $code$(if ($name) { " ($name)" })" } else { 'Blue screen (the PC restarted after a crash)' }
            return [ordered]@{ kind = 'bsod'; at = $at; title = $title
                detail = [ordered]@{ code = $code; name = $name; parameters = $p1; dump_file = Get-Clip $(if ($d.ContainsKey('param2')) { $d['param2'] } else { $d['1'] }) }
                key = 'bsod:' + (Get-KeyHash ('{0}|{1}|{2}' -f $Record.RecordId, $AtUtc.Ticks, $p1)) }
        }
        'app' {
            $app = Get-Clip $d['0'] 128
            if (-not $app) { return $null }
            if ($Record.Id -eq 1000) {
                return [ordered]@{ kind = 'app_crash'; at = $at; title = "$app crashed"
                    detail = [ordered]@{ app = $app; version = Get-Clip $d['1'] 64; module = Get-Clip $d['3'] 128; exception_code = Get-Clip $d['6'] 32; path = Get-Clip $d['10'] 260 }
                    key = 'app_crash:' + (Get-KeyHash ('{0}|{1}|{2}' -f $Record.RecordId, $AtUtc.Ticks, $app)) }
            }
            return [ordered]@{ kind = 'app_hang'; at = $at; title = "$app stopped responding"
                detail = [ordered]@{ app = $app; version = Get-Clip $d['1'] 64; path = Get-Clip $d['5'] 260 }
                key = 'app_hang:' + (Get-KeyHash ('{0}|{1}|{2}' -f $Record.RecordId, $AtUtc.Ticks, $app)) }
        }
    }
    return $null
}

$sources = @(
    # Order = priority when there are more than -MaxEvents: blue screens first.
    @{ Name = 'bsod'; Log = 'System'; Filter = "Provider[@Name='Microsoft-Windows-WER-SystemErrorReporting'] and EventID=1001" }
    @{ Name = 'app'; Log = 'Application'; Filter = "((Provider[@Name='Application Error'] and EventID=1000) or (Provider[@Name='Application Hang'] and EventID=1002))" }
)

$out = New-Object System.Collections.ArrayList
$state = @{}   # source -> ok | missing | denied | error
$readTimeout = [TimeSpan]::FromMilliseconds(1000)
foreach ($s in $sources) {
    if ($s.ContainsKey('Fallback') -and $state[$s.Fallback] -ne 'missing') { continue }   # the better source works
    if ($out.Count -ge $MaxEvents -or $clock.ElapsedMilliseconds -ge $BudgetMs) { break }
    $since = Get-Since $s.Log
    $sinceUtc = [datetime]$since[0]; $lastRecord = [int64]$since[1]
    $sinceText = $sinceUtc.ToString('yyyy-MM-ddTHH:mm:ss.fffZ', [Globalization.CultureInfo]::InvariantCulture)
    $xpath = "*[System[$($s.Filter) and TimeCreated[@SystemTime&gt;='$sinceText']]]"
    $xml = "<QueryList><Query Id=""0"" Path=""$($s.Log)""><Select Path=""$($s.Log)"">$xpath</Select></Query></QueryList>"
    $reader = $null
    try {
        $q = New-Object System.Diagnostics.Eventing.Reader.EventLogQuery($null, [System.Diagnostics.Eventing.Reader.PathType]::LogName, $xml)
        $reader = New-Object System.Diagnostics.Eventing.Reader.EventLogReader($q)
    } catch {
        $ex = $_.Exception; while ($ex.InnerException) { $ex = $ex.InnerException }
        $state[$s.Name] = if ($ex -is [System.Diagnostics.Eventing.Reader.EventLogNotFoundException]) { 'missing' } elseif ($ex -is [UnauthorizedAccessException]) { 'denied' } else { 'error' }
        continue
    }
    $state[$s.Name] = 'ok'
    $curAt = $null; $curRecord = $lastRecord
    try {
        while ($out.Count -lt $MaxEvents -and $clock.ElapsedMilliseconds -lt $BudgetMs) {
            $e = $null
            try { $e = $reader.ReadEvent($readTimeout) } catch { break }
            if ($null -eq $e) { break }
            try {
                $rid = [int64]0; if ($null -ne $e.RecordId) { $rid = [int64]$e.RecordId }
                if ($null -eq $e.TimeCreated) { continue }
                $tc = $e.TimeCreated.ToUniversalTime()
                # The time filter is inclusive: skip what the previous run already read.
                if ($lastRecord -gt 0 -and $rid -le $lastRecord -and $tc -le $sinceUtc.AddSeconds(1)) { continue }
                $curAt = $tc; $curRecord = $rid
                $ev = ConvertTo-OrbitEvent -Source $s.Name -Record $e -AtUtc $tc
                if ($ev) { [void]$out.Add($ev) }
            } catch { } finally { $e.Dispose() }
        }
    } finally { $reader.Dispose() }
    if ($null -ne $curAt) { $cursor.logs[$s.Log] = @{ at = $curAt.ToBinary(); record = $curRecord } }
}

# ---- save cursor (best effort; USB serials not seen for 2 days are forgotten) ----
try {
    $usbKeep = [ordered]@{}
    foreach ($k in @($cursor.usb.Keys)) { try { if (($nowUtc - [datetime]::FromBinary($cursor.usb[$k])).TotalDays -lt 2) { $usbKeep[$k] = $cursor.usb[$k] } } catch { } }
    $logs = [ordered]@{}
    foreach ($k in @($cursor.logs.Keys)) { $logs[$k] = [ordered]@{ at = $cursor.logs[$k].at; record = $cursor.logs[$k].record } }
    $tmp = $cursorFile + '.tmp'
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject ([ordered]@{ logs = $logs; usb = $usbKeep }) -Compress -Depth 4))
    if (Test-Path -LiteralPath $cursorFile) { [IO.File]::Replace($tmp, $cursorFile, [NullString]::Value) } else { [IO.File]::Move($tmp, $cursorFile) }
} catch { }

$events = @($out | Sort-Object -Property @{ Expression = { $_.at } })
$srcOut = [ordered]@{}
foreach ($k in @($state.Keys | Sort-Object)) { $srcOut[$k] = $state[$k] }
Write-OrbitJson ([ordered]@{ events = $events; collected_at = Get-OrbitNowIso; sources = $srcOut }) -Depth 5
