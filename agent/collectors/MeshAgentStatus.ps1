# MeshAgentStatus.ps1 - the MeshCentral agent's health on this PC (T7). Functions only, dot-sourced by
# inventory.ps1 (orbit.inventory "mesh_agent") and by the updater (the "Repair remote control" check of the .msh).
# Windows PowerShell 5.1. Read-only, fast (one TCP connect of at most 3 s, one event-log query), never throws.
#
# What it reports (backend app/remote_link.py turns it into the device page's remote-control reason):
#   service, start_type   the "Mesh Agent" service: running / stopped / ... / missing; auto / delayed / manual / disabled
#   exe                   MeshAgent.exe is where the service points (an antivirus may have removed it)
#   msh, server_host, server_port, server_ours, mesh_name, mesh_id_hash
#                         the server and device group in the .msh file next to the exe. The group id itself is never
#                         sent (with it anyone can download an agent that joins the group): only the first 16 hex
#                         characters of its SHA-256, which Orbit compares with the hash of its own groups. The other
#                         lines (ServerID, the certificate hash, ...) are left out.
#   reachable, connect_ms a TCP connect to that server and port (at most 3 s)
#   defender              the newest Microsoft Defender detection (events 1116 / 1117, last 30 days) of a file in the
#                         MeshCentral agent's folder or named like its program: threat name, time and action only.
#   skipped               the PC was installed without MeshCentral on purpose (-SkipMesh, installed.json skip_mesh):
#                         then a missing agent is not a fault.

$script:OrbitMeshServiceName = 'Mesh Agent'
$script:OrbitMeshHost = 'mesh.orbit'
$script:OrbitDefenderLog = 'Microsoft-Windows-Windows Defender/Operational'

function Get-OrbitMeshServiceInfo {
    # The service from the registry (fast, no WMI): @{ State; StartType; Exe }. State 'missing' without the service.
    param([string]$Name = $script:OrbitMeshServiceName)
    $out = [ordered]@{ State = 'missing'; StartType = $null; Exe = $null }
    $key = $null
    try { $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey("SYSTEM\CurrentControlSet\Services\$Name") } catch { }
    if ($key) {
        try {
            $image = [string]$key.GetValue('ImagePath', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            $start = $key.GetValue('Start', $null)
            $delayed = $key.GetValue('DelayedAutostart', 0)
            $out.StartType = switch ([string]$start) { '2' { if ([int]$delayed -eq 1) { 'delayed' } else { 'auto' } } '3' { 'manual' } '4' { 'disabled' } '0' { 'boot' } '1' { 'system' } default { $null } }
            $image = [Environment]::ExpandEnvironmentVariables($image)
            if ($image -match '^\s*"([^"]+?\.exe)"' -or $image -match '^\s*([^"]+?\.exe)(\s|$)') { $out.Exe = $Matches[1] }
        } catch { } finally { $key.Close() }
        $out.State = 'unknown'
        try {
            $svc = Get-Service -Name $Name -ErrorAction Stop
            $out.State = switch ([string]$svc.Status) {
                'Running' { 'running' } 'Stopped' { 'stopped' } 'StartPending' { 'starting' } 'StopPending' { 'stopping' }
                'Paused' { 'paused' } 'PausePending' { 'paused' } 'ContinuePending' { 'starting' } default { 'unknown' }
            }
        } catch { }
    }
    if (-not $out.Exe) { $out.Exe = Join-Path $env:ProgramFiles 'Mesh Agent\MeshAgent.exe' }
    return $out
}

function Get-OrbitMeshNodeId {
    # The MeshCentral agent's node id ("node//<base64>" in MeshCentral's alphabet: @ for +, $ for /) from the registry,
    # where the agent writes it at install; $null without one.
    param([string]$Key = 'HKLM:\SOFTWARE\Open Source\Mesh Agent')
    try {
        $n = ([string](Get-ItemProperty -LiteralPath $Key -Name NodeId -ErrorAction Stop).NodeId).Trim()
        $n = $n.Replace('+', '@').Replace('/', '$')
        if ($n -match '^[A-Za-z0-9@$]{40,100}$') { return "node//$n" }
    } catch { }
    return $null
}

function Get-OrbitMeshIdHash {
    # The first 16 hex characters of the SHA-256 of the group id in lower-case hex (MeshID=0x<hex> in the .msh). The
    # backend computes the same from its groups' ids ("mesh//<base64>"), so they can be compared without the id.
    param([string]$Hex)
    $h = ([string]$Hex).Trim() -replace '^0[xX]', ''
    if ($h -notmatch '^[0-9A-Fa-f]{16,256}$') { return $null }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $bytes = $sha.ComputeHash([Text.Encoding]::ASCII.GetBytes($h.ToLowerInvariant())) } finally { $sha.Dispose() }
    return (-join ($bytes[0..7] | ForEach-Object { $_.ToString('x2') }))
}

function Read-OrbitMeshSettings {
    # The MeshCentral agent's .msh file (key=value lines): @{ Found; ServerHost; ServerPort; MeshName; MeshIdHash }.
    # Only these are read; nothing else from the file is kept. Never throws.
    param([string]$Path)
    $out = [ordered]@{ Found = $false; ServerHost = $null; ServerPort = $null; MeshName = $null; MeshIdHash = $null }
    try {
        if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $out }
        if ((Get-Item -LiteralPath $Path).Length -gt 64KB) { return $out }
        $out.Found = $true
        foreach ($line in [IO.File]::ReadAllLines($Path)) {
            if ($line -notmatch '^\s*([A-Za-z]+)\s*=\s*(.*?)\s*$') { continue }
            $k = $Matches[1]; $v = $Matches[2]
            switch ($k) {
                'MeshServer' {
                    # wss://mesh.orbit:8443/agent.ashx (several servers can be listed with commas: the first counts)
                    $first = ($v -split ',')[0].Trim()
                    if ($first -match '^wss?://\[?([A-Za-z0-9.\-:]+?)\]?(?::(\d{1,5}))?(/|$)') {
                        $out.ServerHost = $Matches[1].ToLowerInvariant()
                        if ($Matches[2]) { $out.ServerPort = [int]$Matches[2] } else { $out.ServerPort = 443 }
                    } elseif ($first) { $out.ServerHost = $first.Substring(0, [math]::Min(128, $first.Length)).ToLowerInvariant() }
                }
                'MeshName' { if ($v) { $out.MeshName = $v.Substring(0, [math]::Min(64, $v.Length)) } }
                'MeshID' { $out.MeshIdHash = Get-OrbitMeshIdHash $v }
            }
        }
    } catch { }
    return $out
}

function Start-OrbitTcpCheck {
    # Starts a TCP connect (name resolution included) and returns at once; Complete-OrbitTcpCheck collects it.
    param([string]$HostName, [int]$Port)
    $c = [ordered]@{ Client = $null; Async = $null; Clock = [Diagnostics.Stopwatch]::StartNew(); Error = $false }
    if (-not $HostName -or $Port -lt 1 -or $Port -gt 65535) { $c.Error = $true; return $c }
    try {
        $c.Client = New-Object Net.Sockets.TcpClient
        $c.Async = $c.Client.BeginConnect($HostName, $Port, $null, $null)
    } catch { $c.Error = $true }
    return $c
}

function Complete-OrbitTcpCheck {
    # @{ Ok = $true | $false | $null (not checked); Ms } waiting at most until $TimeoutMs after the start.
    param($Check, [int]$TimeoutMs = 3000)
    $out = [ordered]@{ Ok = $null; Ms = $null }
    if ($null -eq $Check) { return $out }
    if ($Check.Error -or $null -eq $Check.Async) { if ($Check.Client) { try { $Check.Client.Close() } catch { } }; $out.Ok = $false; return $out }
    try {
        $left = [math]::Max(0, $TimeoutMs - [int]$Check.Clock.ElapsedMilliseconds)
        if ($Check.Async.AsyncWaitHandle.WaitOne($left)) {
            try { $Check.Client.EndConnect($Check.Async); $out.Ok = [bool]$Check.Client.Connected } catch { $out.Ok = $false }
            if ($out.Ok) { $out.Ms = [int]$Check.Clock.ElapsedMilliseconds }
        } else { $out.Ok = $false }
    } catch { $out.Ok = $false }
    finally { try { $Check.Client.Close() } catch { } }
    return $out
}

function Test-OrbitMeshPath {
    # True when a Defender event's path text names a file of the MeshCentral agent: in its folder, or a program named
    # like it (MeshAgent*.exe, MeshService*.exe, the installer's orbit-meshagent.exe / bin\meshagent64-Orbit.exe).
    param([string]$PathText, [string]$Folder)
    if (-not $PathText) { return $false }
    $t = $PathText.ToLowerInvariant()
    if ($Folder) {
        $f = $Folder.TrimEnd('\').ToLowerInvariant() + '\'
        if ($t.Contains($f)) { return $true }
    }
    return [bool]($t -match '(^|[\\/_:])(orbit-)?(meshagent|meshservice)[^\\/;]*\.exe')
}

function ConvertFrom-OrbitDefenderEvent {
    # One Defender event (its XML) -> @{ Threat; Path; Action; At } (At: the event time as given), or $null.
    param([string]$Xml, [int]$Id, $TimeCreated)
    try {
        $doc = [xml]$Xml
        $data = @{}
        foreach ($d in @($doc.Event.EventData.Data)) {
            if ($d -is [Xml.XmlElement] -and $d.GetAttribute('Name')) { $data[$d.GetAttribute('Name')] = [string]$d.InnerText }
        }
        $action = 'detected'
        if ($Id -eq 1117) { $action = if ($data['Action Name']) { $data['Action Name'] } else { 'action taken' } }
        $threat = [string]$data['Threat Name']
        return [ordered]@{
            Threat = $(if ($threat) { $threat.Substring(0, [math]::Min(120, $threat.Length)) } else { $null })
            Path   = [string]$data['Path']
            Action = $action.Substring(0, [math]::Min(40, $action.Length))
            At     = ConvertTo-OrbitIso $TimeCreated
        }
    } catch { return $null }
}

function Get-OrbitMeshDefenderHit {
    # The newest Defender detection of a MeshCentral agent file in the last $Days days:
    # @{ Log = ok | missing | denied | error; Hit = $null | @{ threat; at; action } }.
    param([string]$Folder, [int]$Days = 30, $Events)
    $out = [ordered]@{ Log = 'ok'; Hit = $null }
    $rows = $Events
    if ($null -eq $rows) {
        try {
            $filter = @{ LogName = $script:OrbitDefenderLog; Id = 1116, 1117; StartTime = (Get-Date).AddDays(-$Days) }
            $rows = @(Get-WinEvent -FilterHashtable $filter -MaxEvents 200 -ErrorAction Stop)
        } catch {
            $msg = [string]$_.Exception.Message
            if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*' -or $msg -match 'No events were found') { $rows = @() }
            elseif ($msg -match 'could not be found|does not exist|not found') { $out.Log = 'missing'; return $out }
            elseif ($_.Exception -is [UnauthorizedAccessException] -or $msg -match 'unauthorized|access is denied') { $out.Log = 'denied'; return $out }
            else { $out.Log = 'error'; return $out }
        }
    }
    foreach ($e in @($rows)) {
        if ($null -eq $e) { continue }
        $p = $null
        try { $p = ConvertFrom-OrbitDefenderEvent -Xml $e.ToXml() -Id ([int]$e.Id) -TimeCreated $e.TimeCreated } catch { }
        if ($p -and (Test-OrbitMeshPath -PathText $p.Path -Folder $Folder)) {
            $out.Hit = [ordered]@{ threat = $p.Threat; at = $p.At; action = $p.Action }
            break
        }
    }
    return $out
}

function Save-OrbitMeshAgentCache {
    # Agent 0.7.3: the MeshCentral agent program kept in C:\ProgramData\Orbit\cache\remote (SYSTEM and Administrators
    # only) for Orbit Doctor, which puts a removed agent back from it: orbit-meshagent.exe + meshagent.json {source,
    # sha256, size, version, saved_at}; a signed "Repair remote control" release (-Source release) also keeps its
    # release.json + release.sig, checked again before use. -Source installer: bin\meshagent*.exe of the installer
    # package. Not called by the collectors. Returns saved | same. Throws when the file is not a Windows program.
    param([Parameter(Mandatory = $true)][string]$DataDir, [Parameter(Mandatory = $true)][string]$Exe,
        [ValidateSet('installer', 'release')][string]$Source = 'installer', [string]$Version, [byte[]]$ReleaseBytes, [byte[]]$SigBytes)
    $bytes = [IO.File]::ReadAllBytes($Exe)
    if ($bytes.Length -lt 2 -or $bytes[0] -ne 0x4D -or $bytes[1] -ne 0x5A) { throw "$Exe is not a Windows program" }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = -join ($sha.ComputeHash($bytes) | ForEach-Object { $_.ToString('x2') }) } finally { $sha.Dispose() }
    $dir = Join-Path $DataDir 'cache\remote'
    $exeDst = Join-Path $dir 'orbit-meshagent.exe'
    $metaPath = Join-Path $dir 'meshagent.json'
    try {
        if ((Test-Path -LiteralPath $exeDst) -and (Test-Path -LiteralPath $metaPath)) {
            $old = [IO.File]::ReadAllText($metaPath) | ConvertFrom-Json
            if ([string]$old.sha256 -eq $hash -and [string]$old.source -eq $Source) { return 'same' }
        }
    } catch { }
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $tmp = "$exeDst.new"
    [IO.File]::WriteAllBytes($tmp, $bytes)
    if (Test-Path -LiteralPath $exeDst) { Remove-Item -LiteralPath $exeDst -Force }
    [IO.File]::Move($tmp, $exeDst)
    foreach ($f in @('release.json', 'release.sig')) { Remove-Item -LiteralPath (Join-Path $dir $f) -Force -ErrorAction SilentlyContinue }
    if ($Source -eq 'release') {
        if (-not $ReleaseBytes -or -not $SigBytes) { throw 'a release copy needs its release.json and release.sig' }
        [IO.File]::WriteAllBytes((Join-Path $dir 'release.json'), $ReleaseBytes)
        [IO.File]::WriteAllBytes((Join-Path $dir 'release.sig'), $SigBytes)
    }
    $meta = [ordered]@{ source = $Source; sha256 = $hash; size = $bytes.Length; version = $Version
        saved_at = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture) }
    [IO.File]::WriteAllText($metaPath, (ConvertTo-Json -InputObject $meta -Compress), (New-Object Text.UTF8Encoding($false)))
    return 'saved'
}

function Get-OrbitMeshExpected {
    # Orbit's own MeshCentral as this PC's installer set it up: mesh.orbit and the dashboard's HTTPS port
    # (installed.json "dashboard" = https://orbit:<port>), else 8443.
    param($State)
    $port = 8443
    try {
        $p = if ($null -ne $State) { $State.PSObject.Properties['dashboard'] } else { $null }
        if ($p -and ([string]$p.Value) -match '^https://[^:/]+:(\d{1,5})$') { $port = [int]$Matches[1] }
    } catch { }
    $skipped = $false
    try {
        $s = if ($null -ne $State) { $State.PSObject.Properties['skip_mesh'] } else { $null }
        $skipped = [bool]($s -and $s.Value -eq $true)
    } catch { }
    return [ordered]@{ Host = $script:OrbitMeshHost; Port = $port; Skipped = $skipped }
}

function Get-OrbitMeshAgentStatus {
    # The orbit.inventory "mesh_agent" object. -Service / -Events / -SkipNetwork are for the tests.
    param($State, $Service, $Events, [switch]$SkipNetwork, [int]$TcpTimeoutMs = 3000)
    $expected = Get-OrbitMeshExpected $State
    $svc = if ($Service) { $Service } else { Get-OrbitMeshServiceInfo }
    $exe = [string]$svc.Exe
    $exeFound = $false
    try { $exeFound = [bool]($exe -and (Test-Path -LiteralPath $exe -PathType Leaf)) } catch { }
    $folder = $null
    try { $folder = Split-Path -Parent $exe } catch { }
    $msh = Read-OrbitMeshSettings -Path $(if ($exe) { [IO.Path]::ChangeExtension($exe, '.msh') } else { $null })
    $ours = $null
    if ($msh.ServerHost) { $ours = ($msh.ServerHost -eq $expected.Host) }
    # The server this agent talks to (the .msh), else Orbit's own one.
    $tcpHost = if ($msh.ServerHost) { $msh.ServerHost } else { $expected.Host }
    $tcpPort = if ($msh.ServerPort) { [int]$msh.ServerPort } else { [int]$expected.Port }
    $tcp = $null
    if (-not $SkipNetwork) { $tcp = Start-OrbitTcpCheck -HostName $tcpHost -Port $tcpPort }
    $def = Get-OrbitMeshDefenderHit -Folder $folder -Events $Events
    $conn = Complete-OrbitTcpCheck -Check $tcp -TimeoutMs $TcpTimeoutMs
    return [ordered]@{
        service      = [string]$svc.State
        start_type   = $svc.StartType
        exe          = $exeFound
        msh          = [bool]$msh.Found
        server_host  = $msh.ServerHost
        server_port  = $msh.ServerPort
        server_ours  = $ours
        mesh_name    = $msh.MeshName
        mesh_id_hash = $msh.MeshIdHash
        checked_host = $tcpHost
        checked_port = $tcpPort
        reachable    = $conn.Ok
        connect_ms   = $conn.Ms
        defender     = $def.Hit
        defender_log = $def.Log
        skipped      = [bool]$expected.Skipped
        checked_at   = Get-OrbitNowIso
    }
}
