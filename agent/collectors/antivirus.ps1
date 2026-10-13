# antivirus.ps1 - Zabbix key orbit.antivirus (every 10 min): antivirus versus PC Helper (T11). Read-only, never throws.
# Output: {exclusion:{state,reason,paths,missing,choice,set_at}, defender:{present,mode,real_time,tamper_protected},
#          other_av:[{name,enabled,up_to_date}], detections:[{at,event_id,threat,action,path}],
#          exclusion_changes:[{at,change,path}], events:"ok|missing|denied|error", collected_at}
#   exclusion   is Orbit's folder on Windows Security's allowed list (collectors\OrbitDefender.ps1, set by the installer):
#               state yes | no | blocked (Tamper Protection / policy) | off (switched off at install) | no_defender
#               (Defender is not running) | unknown (Windows hides the list).
#   detections  Microsoft Defender events 1116 (found) / 1117 (action taken) of the last 30 days that name an Orbit
#               file: Orbit's program and data folders, the MeshCentral and Zabbix agents' folders, or an Orbit program
#               name (Orbit-Setup*.exe, Orbit.exe, ...). Threat name, action, the file's path and the time only; never
#               the file's contents. Newest first, at most 20.
#   exclusion_changes  event 5007 (settings changed) that added or removed an exclusion of an Orbit folder (at most 10).
#   other_av    antivirus programs other than Defender in Windows Security Center (workstations only).
# Runs as SYSTEM (Zabbix Agent 2), which can read the exclusion list and the Defender log; a normal user gets "unknown".

param([switch]$FunctionsOnly, [int]$Days = 30)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')
. (Join-Path $PSScriptRoot 'OrbitDefender.ps1')

$script:OrbitAvLog = 'Microsoft-Windows-Windows Defender/Operational'
# Orbit program names that may sit outside Orbit's folders (a download, the installer zip, the MeshCentral agent).
$script:OrbitAvNameRe = '(^|[\\/])(orbit-setup[^\\/]*\.exe|orbit\.exe|orbit-meshagent\.exe|meshagent[^\\/]*\.exe|meshservice[^\\/]*\.exe|install-orbit\.(ps1|cmd)|orbitsessionhelper\.ps1|orbit-agent-installer[^\\/]*\.zip|orbit-agent-[0-9.]+\.zip)($|[\s;"''>,])'

function Get-OrbitAvWatchFolders {
    # Folders whose files count as Orbit's (PC Helper): program and data folders, the MeshCentral and Zabbix agents.
    param([string]$ProgramDir = (Join-Path $env:ProgramFiles 'Orbit'), [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'), [string]$MeshDir)
    if (-not $MeshDir) { $MeshDir = Get-OrbitAvMeshDir }
    $out = @()
    foreach ($p in @($ProgramDir, $DataDir, $MeshDir, (Join-Path $env:ProgramFiles 'Zabbix Agent 2'))) {
        $n = ConvertTo-OrbitAvPath $p
        if ($n -and $out -notcontains $n) { $out += $n }
    }
    return $out
}

function Test-OrbitAvOrbitPath {
    # True when a Defender path text names an Orbit file (a folder above, or an Orbit program name).
    param([string]$Text, [string[]]$Folders)
    if (-not $Text) { return $false }
    $t = $Text.ToLowerInvariant()
    foreach ($f in @($Folders)) {
        if (-not $f) { continue }
        $x = $f.TrimEnd('\').ToLowerInvariant()
        if ($t.Contains($x + '\') -or $t.EndsWith($x)) { return $true }
    }
    return [bool]($t -match $script:OrbitAvNameRe)
}

function Get-OrbitAvEventData {
    # The <EventData><Data Name=...> values of one event's XML as a hashtable; $null when it can't be read.
    param([string]$Xml)
    try {
        $doc = [xml]$Xml
        $data = @{}
        foreach ($d in @($doc.Event.EventData.Data)) {
            if ($d -is [Xml.XmlElement] -and $d.GetAttribute('Name')) { $data[$d.GetAttribute('Name')] = [string]$d.InnerText }
        }
        return $data
    } catch { return $null }
}

function Select-OrbitAvResource {
    # Defender's "Path" lists the resources it found, e.g. "file:_C:\x\y.exe; CmdLine:_powershell -File C:\...": the
    # first one that names an Orbit file (without its "file:_" style prefix), else the first one. At most 260 characters.
    param([string]$PathText, [string[]]$Folders)
    $parts = @(([string]$PathText) -split ';' | ForEach-Object { ($_.Trim() -replace '^[A-Za-z]+:_', '').Trim() } | Where-Object { $_ })
    if ($parts.Count -eq 0) { return $null }
    $pick = @($parts | Where-Object { Test-OrbitAvOrbitPath -Text $_ -Folders $Folders } | Select-Object -First 1)
    $p = if ($pick.Count -gt 0) { [string]$pick[0] } else { [string]$parts[0] }
    return $p.Substring(0, [math]::Min(260, $p.Length))
}

function Get-OrbitAvEvents {
    # Defender events 1116 / 1117 / 5007 of the last -Days days, newest first: @{ Log = ok | missing | denied | error;
    # Rows = @(@{ Id; At; Data }) }. -Events: prepared rows (tests).
    param([int]$Days = 30, $Events)
    $out = [ordered]@{ Log = 'ok'; Rows = @() }
    if ($null -ne $Events) { $out.Rows = @($Events); return $out }
    $raw = @()
    try {
        $filter = @{ LogName = $script:OrbitAvLog; Id = 1116, 1117, 5007; StartTime = (Get-Date).AddDays(-$Days) }
        $raw = @(Get-WinEvent -FilterHashtable $filter -MaxEvents 500 -ErrorAction Stop)
    } catch {
        $msg = [string]$_.Exception.Message
        if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*' -or $msg -match 'No events were found') { return $out }
        if ($msg -match 'could not be found|does not exist|not found') { $out.Log = 'missing'; return $out }
        if ($_.Exception -is [UnauthorizedAccessException] -or $msg -match 'unauthorized|access is denied') { $out.Log = 'denied'; return $out }
        $out.Log = 'error'; return $out
    }
    $rows = New-Object System.Collections.Generic.List[object]
    foreach ($e in $raw) {
        if ($null -eq $e) { continue }
        $data = $null
        try { $data = Get-OrbitAvEventData -Xml $e.ToXml() } catch { }
        if ($null -eq $data) { continue }
        $rows.Add([pscustomobject]@{ Id = [int]$e.Id; At = (ConvertTo-OrbitIso $e.TimeCreated); Data = $data })
    }
    $out.Rows = $rows.ToArray()
    return $out
}

function Get-OrbitAvDetections {
    # 1116 / 1117 rows that name an Orbit file -> @{ at; event_id; threat; action; path }, newest first, at most -Max.
    param([object[]]$Rows, [string[]]$Folders, [int]$Max = 20)
    $out = New-Object System.Collections.Generic.List[object]
    foreach ($r in @($Rows)) {
        if ($null -eq $r -or @(1116, 1117) -notcontains [int]$r.Id) { continue }
        $d = $r.Data
        if ($null -eq $d) { continue }
        $pathText = [string]$d['Path']
        if (-not (Test-OrbitAvOrbitPath -Text $pathText -Folders $Folders)) { continue }
        $threat = [string]$d['Threat Name']
        $action = if ([int]$r.Id -eq 1117) { $(if ($d['Action Name']) { [string]$d['Action Name'] } else { 'Action taken' }) } else { 'Detected' }
        $out.Add([ordered]@{
            at       = $r.At
            event_id = [int]$r.Id
            threat   = $(if ($threat) { $threat.Substring(0, [math]::Min(120, $threat.Length)) } else { $null })
            action   = $action.Substring(0, [math]::Min(40, $action.Length))
            path     = Select-OrbitAvResource -PathText $pathText -Folders $Folders
        })
        if ($out.Count -ge $Max) { break }
    }
    return @($out.ToArray())
}

function Get-OrbitAvExclusionChanges {
    # 5007 rows (Defender settings changed) that added or removed an exclusion of an Orbit folder -> @{ at; change; path }.
    param([object[]]$Rows, [string[]]$Folders, [int]$Max = 10)
    $re = '(?i)\\Exclusions\\Paths\\(.+?)\s*=\s*0x[0-9a-f]+'
    $out = New-Object System.Collections.Generic.List[object]
    foreach ($r in @($Rows)) {
        if ($null -eq $r -or [int]$r.Id -ne 5007 -or $null -eq $r.Data) { continue }
        $old = [string]$r.Data['Old Value']; $new = [string]$r.Data['New Value']
        $po = if ($old -match $re) { $Matches[1].Trim() } else { $null }
        $pn = if ($new -match $re) { $Matches[1].Trim() } else { $null }
        $change = $null; $path = $null
        if ($pn -and -not $po) { $change = 'added'; $path = $pn }
        elseif ($po -and -not $pn) { $change = 'removed'; $path = $po }
        if (-not $change -or -not (Test-OrbitAvOrbitPath -Text $path -Folders $Folders)) { continue }
        $out.Add([ordered]@{ at = $r.At; change = $change; path = $path.Substring(0, [math]::Min(260, $path.Length)) })
        if ($out.Count -ge $Max) { break }
    }
    return @($out.ToArray())
}

function Get-OrbitAvExclusionReport {
    # Is Orbit's folder on the allowed list now? -State: defender.json (the installer's record); -List / -Defender: as
    # read now (tests pass them).
    param($State, [string[]]$Paths, $List, $Defender)
    $choice = if ($null -ne $State -and $State.PSObject.Properties['choice'] -and $State.choice) { [string]$State.choice } else { $null }
    $setAt = if ($null -ne $State -and $State.PSObject.Properties['checked_at']) { [string]$State.checked_at } else { $null }
    $refused = @(Get-OrbitAvStateList $State 'refused')
    $want = @($Paths | Where-Object { $refused -notcontains $_ })
    $out = [ordered]@{ state = 'unknown'; reason = $null; paths = @($want); missing = @(); choice = $choice; set_at = $setAt }
    if (-not $Defender.present) { $out.state = 'no_defender'; return $out }
    $missing = @(); $unknown = 0
    foreach ($p in $want) {
        $r = Test-OrbitAvPathExcluded -Path $p -List $List
        if ($r -eq $false) { $missing += $p } elseif ($null -eq $r) { $unknown++ }
    }
    $out.missing = @($missing)
    $prevStatus = if ($null -ne $State -and $State.PSObject.Properties['status']) { [string]$State.status } else { $null }
    $prevReason = if ($null -ne $State -and $State.PSObject.Properties['reason'] -and $State.reason) { [string]$State.reason } else { $null }
    if ($want.Count -eq 0) { $out.state = 'no'; $out.reason = 'users_can_write'; return $out }
    if ($missing.Count -eq 0 -and $unknown -eq 0) { $out.state = 'yes'; return $out }
    if ($missing.Count -eq 0) { $out.reason = 'hidden'; return $out }   # Windows hides the list: can't tell
    if ($choice -eq 'off') { $out.state = 'off'; $out.reason = 'skipped'; return $out }
    $policy = Get-OrbitAvPolicyBlock
    if ($prevStatus -eq 'blocked' -or $policy) {
        $out.state = 'blocked'
        $out.reason = $(if ($policy) { $policy } elseif ($prevReason) { $prevReason } else { 'unknown' })
        return $out
    }
    $out.state = 'no'
    $out.reason = $(if ($null -eq $State) { 'not_tried' } elseif ($prevStatus -eq 'yes') { 'removed' } else { $prevReason })
    return $out
}

if ($FunctionsOnly) { return }

$result = [ordered]@{
    exclusion = [ordered]@{ state = 'unknown'; reason = 'error'; paths = @(); missing = @(); choice = $null; set_at = $null }
    defender = $null; other_av = @(); detections = @(); exclusion_changes = @(); events = 'error'; collected_at = Get-OrbitNowIso
}
try {
    $dataDir = Get-OrbitDataDir
    $state = Read-OrbitAvState -DataDir $dataDir
    $meshDir = Get-OrbitAvMeshDir
    $paths = @(Get-OrbitAvStateList $state 'paths')
    if ($paths.Count -eq 0) { $paths = @(Get-OrbitAvAllowPaths -DataDir $dataDir -MeshDir $meshDir) }
    $defender = Get-OrbitAvDefenderInfo
    $result.defender = $defender
    $list = if ($defender.present) { Get-OrbitAvExclusionList } else { [ordered]@{ Readable = $false; Paths = @() } }
    try { $result.exclusion = Get-OrbitAvExclusionReport -State $state -Paths $paths -List $list -Defender $defender } catch { }
    try { $result.other_av = @(Get-OrbitAvOtherProducts) } catch { }
    $folders = Get-OrbitAvWatchFolders -DataDir $dataDir -MeshDir $meshDir
    $ev = Get-OrbitAvEvents -Days $Days
    $result.events = $ev.Log
    $result.detections = @(Get-OrbitAvDetections -Rows $ev.Rows -Folders $folders)
    $result.exclusion_changes = @(Get-OrbitAvExclusionChanges -Rows $ev.Rows -Folders ($folders + $paths))
} catch { }
Write-OrbitJson $result -Depth 5
