# antivirus.ps1 - Zabbix key orbit.antivirus (every 10 min): antivirus versus PC Helper (T11). Read-only, never throws.
# Output: {exclusion:{state,reason,paths,missing,unsafe,choice,set_at}, defender:{present,mode,real_time,tamper_protected},
#          other_av:[{name,enabled,up_to_date}], detections:[{at,event_id,threat,action,path}],
#          exclusion_changes:[{at,change,path}], events:"ok|missing|denied|error", collected_at}
#   exclusion   are Orbit's folders on Windows Security's allowed list (collectors\OrbitDefender.ps1, set by the
#               installer): state yes | no | blocked (Tamper Protection, or the policy that makes Defender ignore
#               exclusions made on the PC) | off (switched off at install) | no_defender (Defender is not running) |
#               unknown (Defender could not confirm every folder) | unsafe (an excluded folder is no longer safe: a normal
#               user owns it or can write into it or a subfolder; the next install or update takes it off). paths: the
#               safe folders the installer asked for (never one it refused).
#   detections  Microsoft Defender events 1116 (found) / 1117 (action taken) of the last 30 days for a file inside
#               Orbit's own folders (the file's path must START with one): the program folder, the data folder's cache and
#               update folders (not idle\ or clip\), the MeshCentral agent's folder when it is Orbit's, the Zabbix agent's
#               folder when it has Orbit's settings. Threat name, action, the file's path and the
#               time only; never the file's contents; passwords, codes and tokens in a command line are masked.
#               Newest first, at most 20.
#   exclusion_changes  event 5007 (settings changed) that added or removed an exclusion of an Orbit folder (at most 10).
#   other_av    antivirus programs other than Defender in Windows Security Center (workstations only).
# Runs as SYSTEM (Zabbix Agent 2), which can read the exclusion list and the Defender log; a normal user gets "unknown".

param([switch]$FunctionsOnly, [int]$Days = 30)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')
. (Join-Path $PSScriptRoot 'OrbitDefender.ps1')

$script:OrbitAvLog = 'Microsoft-Windows-Windows Defender/Operational'

function Get-OrbitAvOrbitHosts {
    # The Orbit server addresses this PC knows (installed.json server_ip), for the MeshCentral agent check.
    param([string]$DataDir)
    $out = @()
    try {
        $st = Read-OrbitInstalledState -DataDir $DataDir
        if ($null -ne $st -and $st.PSObject.Properties['server_ip'] -and [string]$st.server_ip) { $out += [string]$st.server_ip }
    } catch { }
    return $out
}

function Get-OrbitAvWatchFolders {
    # Orbit's own folders (PC Helper): the program folder, the data folder's cache and update folders (admin-only; never
    # the data folder itself: its idle\ and clip\ let normal users create files), the MeshCentral agent's folder when it
    # is Orbit's (-MeshDir, from Get-OrbitAvMeshInfo), the Zabbix agent's folder when it holds Orbit's settings (orbit.conf).
    param([string]$ProgramDir = (Join-Path $env:ProgramFiles 'Orbit'), [string]$DataDir = (Join-Path $env:ProgramData 'Orbit'), [string]$MeshDir, [string]$ZabbixDir = (Join-Path $env:ProgramFiles 'Zabbix Agent 2'))
    $zbx = $null
    try { if ($ZabbixDir -and (Test-Path -LiteralPath (Join-Path $ZabbixDir 'zabbix_agent2.d\orbit.conf'))) { $zbx = $ZabbixDir } } catch { }
    $out = @()
    foreach ($p in @($ProgramDir, (Join-Path $DataDir 'cache'), (Join-Path $DataDir 'update'), $MeshDir, $zbx)) {
        $n = ConvertTo-OrbitAvPath $p
        if ($n -and -not (Get-OrbitAvForbiddenReason $n) -and $out -notcontains $n) { $out += $n }
    }
    return $out
}

function Test-OrbitAvOrbitPath {
    # True when one resource of a Defender path text (resources are separated by ";", each may start with a "file:_"
    # style prefix) STARTS with one of Orbit's own folders: a file of the same name elsewhere (a MeshAgent.exe in
    # Downloads) or a command line that only mentions an Orbit path is not Orbit's.
    param([string]$Text, [string[]]$Folders)
    if (-not $Text) { return $false }
    foreach ($part in ($Text -split ';')) {
        $t = ($part.Trim() -replace '^[A-Za-z]+:_', '').Trim().Trim('"').ToLowerInvariant()
        if (-not $t) { continue }
        foreach ($f in @($Folders)) {
            if (-not $f) { continue }
            $x = $f.TrimEnd('\').ToLowerInvariant()
            if ($t.StartsWith($x + '\') -or $t -eq $x) { return $true }
        }
    }
    return $false
}

function Protect-OrbitAvText {
    # Masks secrets in a command line before it leaves the PC: /code=..., -Password ..., token=..., keys and the like.
    param([string]$Text)
    if (-not $Text) { return $Text }
    $re = '(?i)((?:^|[\s"''])[/-]{1,2}(?:code|install-?code|password|passwd|pwd|pass|token|secret|key|psk|apikey|api-key|auth|authorization|credential)(?:[=:]|\s+))("[^"]*"|''[^'']*''|\S+)'
    $t = [regex]::Replace($Text, $re, '$1***')
    # "Authorization: Bearer X" / "Basic X", and a bare "Bearer X".
    $t = [regex]::Replace($t, '(?i)(\bauthorization["'']?\s*[:=]\s*["'']?)(?:(?:bearer|basic|token)\s+)?[^\s"'',;]+', '$1***')
    $t = [regex]::Replace($t, '(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{6,}', 'Bearer ***')
    # code / password / token ... with = or : (also JSON "code":"X" and a bare "code: X"), any case.
    return [regex]::Replace($t, '(?i)(["'']?\b(?:install[_-]?code|code|password|passwd|pwd|token|secret|apikey|api[_-]?key|access[_-]?token)\b["'']?\s*[:=]\s*)("[^"]*"|''[^'']*''|[^\s,;&"''}]+)', '$1***')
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
    # first one inside an Orbit folder (without its "file:_" style prefix), else the first one; secrets masked. At most
    # 260 characters.
    param([string]$PathText, [string[]]$Folders)
    $parts = @(([string]$PathText) -split ';' | ForEach-Object { ($_.Trim() -replace '^[A-Za-z]+:_', '').Trim() } | Where-Object { $_ })
    if ($parts.Count -eq 0) { return $null }
    $pick = @($parts | Where-Object { Test-OrbitAvOrbitPath -Text $_ -Folders $Folders } | Select-Object -First 1)
    $p = Protect-OrbitAvText $(if ($pick.Count -gt 0) { [string]$pick[0] } else { [string]$parts[0] })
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
    # 1116 / 1117 rows for a file inside Orbit's folders -> @{ at; event_id; threat; action; path }, newest first, at
    # most -Max.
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

function Get-OrbitAvSafePaths {
    # The folders to report on: defender.json "allowed" (the safe ones the installer asked for), else its "paths" minus
    # the refused ones, else Orbit's usual folders (-Default).
    param($State, [string[]]$Default)
    $allowed = @(Get-OrbitAvStateList $State 'allowed')
    $off = $null -ne $State -and $State.PSObject.Properties['choice'] -and [string]$State.choice -eq 'off'
    if ($null -ne $State -and $State.PSObject.Properties['allowed'] -and -not $off) { return $allowed }
    $paths = @(Get-OrbitAvStateList $State 'paths')
    if ($paths.Count -gt 0) {
        $refused = @(Get-OrbitAvStateList $State 'refused')
        return @($paths | Where-Object { $refused -notcontains $_ })
    }
    return @($Default)
}

function Get-OrbitAvExclusionReport {
    # Are Orbit's folders on the allowed list now, and still safe? -State: defender.json; -Paths: the safe folders
    # (Get-OrbitAvSafePaths); -List / -Defender / -Policy: as read now (tests pass them); -Safety { param($Path) } is
    # Get-OrbitAvFolderSafety unless a test passes another.
    param($State, [string[]]$Paths, $List, $Defender, $Policy = 'read', [scriptblock]$Safety)
    if (-not $Safety) { $Safety = { param($P) Get-OrbitAvFolderSafety -Path $P } }
    if ($Policy -eq 'read') { $Policy = Get-OrbitAvPolicyBlock }
    $choice = if ($null -ne $State -and $State.PSObject.Properties['choice'] -and $State.choice) { [string]$State.choice } else { $null }
    $setAt = if ($null -ne $State -and $State.PSObject.Properties['checked_at']) { [string]$State.checked_at } else { $null }
    $want = @($Paths | Where-Object { $_ })
    $out = [ordered]@{ state = 'unknown'; reason = $null; paths = @($want); missing = @(); unsafe = @(); choice = $choice; set_at = $setAt }
    if (-not $Defender.present) { $out.state = 'no_defender'; return $out }
    $missing = @(); $unknown = 0; $unsafe = @(); $unsafeWhy = $null
    foreach ($p in $want) {
        $r = Test-OrbitAvPathExcluded -Path $p -List $List -Effective
        if ($r -eq $false) { $missing += $p; continue }
        if ($null -eq $r) { $unknown++; continue }
        $why = & $Safety $p
        if ($why) { $unsafe += $p; if (-not $unsafeWhy) { $unsafeWhy = [string]$why } }
    }
    $out.missing = @($missing)
    $out.unsafe = @($unsafe)
    # An excluded folder a normal user can write into comes first: it is a place to hide files from the antivirus.
    if ($unsafe.Count -gt 0) { $out.state = 'unsafe'; $out.reason = $unsafeWhy; return $out }
    if ($choice -eq 'off' -and ($missing.Count -gt 0 -or $want.Count -eq 0)) { $out.state = 'off'; $out.reason = 'skipped'; return $out }
    if ($Policy) { $out.state = 'blocked'; $out.reason = [string]$Policy; return $out }   # Defender ignores them: never "yes"
    $prevStatus = if ($null -ne $State -and $State.PSObject.Properties['status']) { [string]$State.status } else { $null }
    $prevReason = if ($null -ne $State -and $State.PSObject.Properties['reason'] -and $State.reason) { [string]$State.reason } else { $null }
    if ($want.Count -eq 0) { $out.state = 'no'; $out.reason = 'users_can_write'; return $out }
    if ($missing.Count -eq 0 -and $unknown -eq 0) { $out.state = 'yes'; return $out }
    if ($missing.Count -eq 0) { $out.reason = 'hidden'; return $out }   # Defender could not tell for some: never "yes"
    if ($prevStatus -eq 'blocked') { $out.state = 'blocked'; $out.reason = $(if ($prevReason) { $prevReason } else { 'unknown' }); return $out }
    $out.state = 'no'
    $out.reason = $(if ($null -eq $State) { 'not_tried' } elseif ($prevStatus -eq 'yes') { 'removed' } else { $prevReason })
    return $out
}

if ($FunctionsOnly) { return }

$result = [ordered]@{
    exclusion = [ordered]@{ state = 'unknown'; reason = 'error'; paths = @(); missing = @(); unsafe = @(); choice = $null; set_at = $null }
    defender = $null; other_av = @(); detections = @(); exclusion_changes = @(); events = 'error'; collected_at = Get-OrbitNowIso
}
try {
    $dataDir = Get-OrbitDataDir
    $state = Read-OrbitAvState -DataDir $dataDir
    $mesh = Get-OrbitAvMeshInfo -OrbitHosts (Get-OrbitAvOrbitHosts -DataDir $dataDir)
    $meshDir = if ($mesh.ours) { $mesh.dir } else { $null }
    $paths = @(Get-OrbitAvSafePaths -State $state -Default (Get-OrbitAvAllowPaths -DataDir $dataDir -MeshDir $meshDir))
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
