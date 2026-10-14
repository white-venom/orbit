# logons.ps1 - Zabbix key orbit.logons (every 5 min)
# Reads new logon-related events from the Windows Security log since the previous run and prints
# a compact JSON array (oldest first):
#   [{at, event, user, domain, logon_type, source_ip, source_host, logon_id, session_id}]
# event: logon (4624, logon types 2/7/10/11) | failed (4625, types 2/10) | logoff (4647, and 4634
#        types 2/10/11 when no 4647 was seen for that logon id) | lock (4800) | unlock (4801).
# session_id: the Windows session of a lock / unlock (their SessionId), else null (the same entry Orbit Live pushes).
# Machine accounts (ending in $), SYSTEM, LOCAL SERVICE, NETWORK SERVICE, ANONYMOUS LOGON,
# DWM-* and UMFD-* are skipped. The second event of an admin's linked logon pair is skipped.
# Feeds the login history (req 24): LogonEvent rows in the Orbit DB (the backend de-duplicates).
#
# Cursor: cache\logons-cursor.json keeps the time and record id of the last event read.
# First run (no cursor) looks back 24 h. At most -MaxEvents events are printed per run; the rest
# are picked up by the next run. Reading stops after -BudgetMs, so the item never hangs.
# The Security log needs LocalSystem or admin rights. Without them the output is [] and a note
# goes to stderr (the real agent runs as LocalSystem, so this only happens in manual tests).
# Read-only apart from its own cursor file.

param([int]$MaxEvents = 200, [int]$FirstRunHours = 24, [int]$BudgetMs = 3000)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$swAll = [Diagnostics.Stopwatch]::StartNew()
$cursorFile = Join-Path (Get-OrbitCacheDir) 'logons-cursor.json'
$nowUtc = [datetime]::UtcNow

# ---- cursor ----
$lastRecord = [int64]0
$sinceUtc = $nowUtc.AddHours(-$FirstRunHours)
try {
    $c = [IO.File]::ReadAllText($cursorFile) | ConvertFrom-Json
    $cAt = [datetime]::FromBinary([int64]$c.at)
    $lastRecord = [int64]$c.record_id
    # Never look back more than 7 days (agent off for a long time, or a clock jump).
    if ($cAt -gt $nowUtc.AddDays(-7) -and $cAt -le $nowUtc.AddMinutes(5)) { $sinceUtc = $cAt }
    else { $lastRecord = 0 }
} catch { }

$sinceText = $sinceUtc.ToString('yyyy-MM-ddTHH:mm:ss.fffZ', [Globalization.CultureInfo]::InvariantCulture)
$time = "TimeCreated[@SystemTime&gt;='$sinceText']"
$types = "Data[@Name='LogonType']='2' or Data[@Name='LogonType']='7' or Data[@Name='LogonType']='10' or Data[@Name='LogonType']='11'"
$queryXml = @"
<QueryList>
  <Query Id="0" Path="Security">
    <Select Path="Security">*[System[(EventID=4624 or EventID=4625 or EventID=4634) and $time] and EventData[$types]]</Select>
    <Select Path="Security">*[System[(EventID=4647 or EventID=4800 or EventID=4801) and $time]]</Select>
  </Query>
</QueryList>
"@

$skipExact = @{}
foreach ($n in @('SYSTEM', 'LOCAL SERVICE', 'NETWORK SERVICE', 'ANONYMOUS LOGON', 'ANONYMOUS', '-')) { $skipExact[$n] = $true }

function Test-SkipUser {
    param([string]$User)
    if ([string]::IsNullOrEmpty($User)) { return $true }
    $u = $User.ToUpperInvariant()
    if ($skipExact.ContainsKey($u)) { return $true }
    if ($u.EndsWith('$')) { return $true }
    if ($u.StartsWith('DWM-') -or $u.StartsWith('UMFD-')) { return $true }
    return $false
}

function Get-CleanValue {
    param([string]$Value)
    if ([string]::IsNullOrEmpty($Value)) { return $null }
    $v = $Value.Trim()
    if ($v -eq '' -or $v -eq '-' -or $v -eq '::1' -or $v -eq '127.0.0.1' -or $v -eq '0.0.0.0') { return $null }
    return $v
}

# ---- read ----
$reader = $null
try {
    $query = New-Object System.Diagnostics.Eventing.Reader.EventLogQuery($null, [System.Diagnostics.Eventing.Reader.PathType]::LogName, $queryXml)
    $reader = New-Object System.Diagnostics.Eventing.Reader.EventLogReader($query)
} catch {
    $ex = $_.Exception
    while ($ex.InnerException) { $ex = $ex.InnerException }
    if ($ex -is [UnauthorizedAccessException]) {
        $who = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        [Console]::Error.WriteLine("orbit.logons: the Security log needs LocalSystem or admin rights (running as $who). Output is empty.")
    } else {
        [Console]::Error.WriteLine("orbit.logons: could not open the Security log: $($ex.Message)")
    }
    # Print an empty list so the item stays valid; the cursor is not moved.
    [Console]::Out.Write('[]')
    exit 0
}

$raw = New-Object System.Collections.ArrayList
$cursorAt = $null; $cursorRecord = $lastRecord
$readTimeout = [TimeSpan]::FromMilliseconds(1000)
try {
    while ($raw.Count -lt $MaxEvents -and $swAll.ElapsedMilliseconds -lt $BudgetMs) {
        $e = $null
        try { $e = $reader.ReadEvent($readTimeout) } catch { break }   # timeout or read error: stop here
        if ($null -eq $e) { break }                                   # no more events
        try {
            $rid = [int64]0; if ($null -ne $e.RecordId) { $rid = [int64]$e.RecordId }
            $tc = $e.TimeCreated
            if ($null -eq $tc) { continue }
            $tcUtc = $tc.ToUniversalTime()
            # The time filter is inclusive: skip events already sent by the previous run.
            if ($lastRecord -gt 0 -and $rid -le $lastRecord -and $tcUtc -le $sinceUtc.AddSeconds(1)) { continue }
            $cursorAt = $tcUtc; $cursorRecord = $rid
            $doc = New-Object System.Xml.XmlDocument
            $doc.LoadXml($e.ToXml())
            $data = @{}
            foreach ($n in $doc.GetElementsByTagName('Data')) { $data[$n.GetAttribute('Name')] = $n.InnerText }
            [void]$raw.Add([pscustomobject]@{ Id = [int]$e.Id; At = $tcUtc; Data = $data })
        } finally { $e.Dispose() }
    }
} finally { $reader.Dispose() }

# ---- map ----
function Get-Data { param($Row, [string]$Name) if ($Row.Data.ContainsKey($Name)) { return [string]$Row.Data[$Name] }; return '' }

$logoffIds = @{}
foreach ($r in $raw) { if ($r.Id -eq 4647) { $id = Get-Data $r 'TargetLogonId'; if ($id) { $logoffIds[$id.ToLowerInvariant()] = $true } } }

$seenLogon = @{}
$out = New-Object System.Collections.ArrayList
foreach ($r in $raw) {
    $user = Get-Data $r 'TargetUserName'
    if (Test-SkipUser $user) { continue }
    $ltText = Get-Data $r 'LogonType'
    $lt = $null; if ($ltText -match '^\d+$') { $lt = [int]$ltText }
    $logonId = Get-CleanValue (Get-Data $r 'TargetLogonId')
    $kind = $null; $srcIp = $null; $srcHost = $null
    switch ($r.Id) {
        4624 {
            if (@(2, 7, 10, 11) -notcontains $lt) { break }
            # Admins get two linked logon sessions (filtered + elevated token); keep the first one.
            $linked = Get-CleanValue (Get-Data $r 'TargetLinkedLogonId')
            if ($linked -and $linked -ne '0x0' -and $seenLogon.ContainsKey($linked.ToLowerInvariant())) { break }
            if ($logonId) { $seenLogon[$logonId.ToLowerInvariant()] = $true }
            $kind = 'logon'
            $srcIp = Get-CleanValue (Get-Data $r 'IpAddress')
            $srcHost = Get-CleanValue (Get-Data $r 'WorkstationName')
        }
        4625 {
            if (@(2, 10) -notcontains $lt) { break }
            $kind = 'failed'
            $srcIp = Get-CleanValue (Get-Data $r 'IpAddress')
            $srcHost = Get-CleanValue (Get-Data $r 'WorkstationName')
        }
        4634 {
            if (@(2, 10, 11) -notcontains $lt) { break }
            if ($logonId -and $logoffIds.ContainsKey($logonId.ToLowerInvariant())) { break }
            $kind = 'logoff'
        }
        4647 { $kind = 'logoff'; $lt = $null }
        4800 { $kind = 'lock'; $lt = $null }
        4801 { $kind = 'unlock'; $lt = $null }
    }
    if (-not $kind) { continue }
    $domain = Get-CleanValue (Get-Data $r 'TargetDomainName')
    $sessionId = $null; $sv = 0
    if (($kind -eq 'lock' -or $kind -eq 'unlock') -and [int]::TryParse((Get-Data $r 'SessionId'), [ref]$sv) -and $sv -ge 0 -and $sv -le 65535) { $sessionId = $sv }
    [void]$out.Add([ordered]@{
        at          = ConvertTo-OrbitIso $r.At
        event       = $kind
        user        = $user
        domain      = $domain
        logon_type  = $lt
        source_ip   = $srcIp
        source_host = $srcHost
        logon_id    = $logonId
        session_id  = $sessionId
    })
}

# ---- save cursor (best effort) ----
if ($null -ne $cursorAt) {
    try {
        $tmp = $cursorFile + '.tmp'
        [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject ([ordered]@{ at = $cursorAt.ToBinary(); record_id = $cursorRecord }) -Compress))
        # [NullString]::Value: a $null argument becomes "" and Replace fails (the cursor never moved before 0.2.4).
        if (Test-Path -LiteralPath $cursorFile) { [IO.File]::Replace($tmp, $cursorFile, [NullString]::Value) } else { [IO.File]::Move($tmp, $cursorFile) }
    } catch { }
}

if ($out.Count -eq 0) { [Console]::Out.Write('[]') }
else { Write-OrbitJson @($out) -Depth 3 }
