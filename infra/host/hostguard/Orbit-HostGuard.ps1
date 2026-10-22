#Requires -Version 5.1
<#
.SYNOPSIS
    Orbit Host Guard: keeps the Orbit PC's network cards safe when the office networks are cabled into it (request 137).

.DESCRIPTION
    The firewall team connects one cable per office network into the Orbit PC, so the PCs on that network reach Orbit
    on their own network (the way 192.168.72.x does today), with nothing exposed to the internet. This guard runs as
    SYSTEM from the scheduled task "\Orbit\Orbit Host Guard" (at start-up, every minute, and when a network connects).
    On each run it:
      1. finds the main card: the one that holds -MainAddress (192.168.5.67). Not found: no gateway is touched.
      2. keeps the default gateway only on the main card. A gateway on any other card is removed: two gateways can
         break internet and RDP for the people who use this PC. Only done while the main card has its own gateway.
      3. keeps IP routing between the cards off, so Windows never passes traffic from one office network to another
         (the firewall team's separation stays).
      4. writes what it sees to <StateDir>\hostguard.json for the "Orbit Host" window: each card, its address, its
         gateway, whether Orbit answers on it (TCP 8443 and 10051), and any warning.
    It never changes the main card, never turns a card off, never restarts anything.
    Log: <StateDir>\hostguard.log (1 MB, one old copy); one line per change or new warning.

.PARAMETER MainAddress
    The main card's address (the one with the office gateway and internet). Default 192.168.5.67.
.PARAMETER StateDir
    Default C:\ProgramData\Orbit Host (the installer makes it: SYSTEM and Administrators write, Users read).
.PARAMETER ReportOnly
    Look and report only; the status lists what it would change.
.PARAMETER FactsFile
    Tests: read the facts from this JSON file instead of Windows (always report only).
.PARAMETER NoRun
    Tests: load the functions only.
#>
[CmdletBinding()]
param(
    [string]$MainAddress = '192.168.5.67',
    [string]$StateDir,
    [switch]$ReportOnly,
    [string]$FactsFile,
    [switch]$NoRun
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
if (-not $StateDir) { $StateDir = Join-Path $env:ProgramData 'Orbit Host' }
$script:GuardVersion = '1.0.0'
$script:OrbitPorts = @(8443, 10051)

$script:HighMetric = 5000
$script:StateDirOk = $null

# ---------------------------------------------------------------- the status folder
function Test-HostGuardStateDir {
    # As SYSTEM the guard writes only into a real folder (no link) that is owned by SYSTEM or Administrators and that
    # nobody else may change (the installer makes it so). Otherwise a user could steer SYSTEM's writes and moves to
    # another file. As another account (tests, a manual check) the folder is made when missing.
    if ($null -ne $script:StateDirOk) { return $script:StateDirOk }
    $isSystem = [Security.Principal.WindowsIdentity]::GetCurrent().IsSystem
    if (-not $isSystem) {
        if (-not (Test-Path -LiteralPath $StateDir)) { New-Item -ItemType Directory -Path $StateDir -Force | Out-Null }
        $script:StateDirOk = $true
        return $true
    }
    $script:StateDirOk = Test-HostGuardDirSafe -Path $StateDir
    return $script:StateDirOk
}

function Test-HostGuardDirSafe {
    param([string]$Path)
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return $false }
        $item = Get-Item -LiteralPath $Path -Force
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
        $acl = Get-Acl -LiteralPath $Path
        $trusted = @('S-1-5-18', 'S-1-5-32-544')
        $owner = [string]$acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
        if ($trusted -notcontains $owner) { return $false }
        $change = [Security.AccessControl.FileSystemRights]'Write, Delete, DeleteSubdirectoriesAndFiles, ChangePermissions, TakeOwnership'
        foreach ($r in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
            if ($r.AccessControlType -ne 'Allow') { continue }
            if ($trusted -contains [string]$r.IdentityReference.Value) { continue }
            if (([int]$r.FileSystemRights -band [int]$change) -ne 0) { return $false }
        }
        return $true
    } catch { return $false }
}

# ---------------------------------------------------------------- log
function Write-HostGuardLog {
    param([string]$Message, [string]$Level = 'INFO')
    try {
        if (-not (Test-HostGuardStateDir)) { return }
        $log = Join-Path $StateDir 'hostguard.log'
        if ((Test-Path -LiteralPath $log) -and (Get-Item -LiteralPath $log).Length -gt 1MB) {
            Move-Item -LiteralPath $log -Destination ($log + '.1') -Force
        }
        Add-Content -LiteralPath $log -Value ('{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Message) -Encoding UTF8
    } catch { }
}

# ---------------------------------------------------------------- facts
function Test-HostGuardTcp {
    param([string]$Ip, [int]$Port, [int]$TimeoutMs = 700)
    $c = New-Object Net.Sockets.TcpClient
    try {
        $ar = $c.BeginConnect($Ip, $Port, $null, $null)
        if (-not $ar.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
        $c.EndConnect($ar)
        return $true
    } catch { return $false } finally { $c.Close() }
}

function Test-HostGuardOrbitHealth {
    # Orbit itself answers on Ip:Port (HTTPS GET /api/health = 200), not only VirtualBox's port forward (which accepts
    # connections even while the VM's services are down). For the status window only, so the certificate isn't checked.
    param([string]$Ip, [int]$Port = 8443, [int]$TimeoutMs = 3000)
    $c = New-Object Net.Sockets.TcpClient
    try {
        $ar = $c.BeginConnect($Ip, $Port, $null, $null)
        if (-not $ar.AsyncWaitHandle.WaitOne($TimeoutMs)) { return $false }
        $c.EndConnect($ar)
        $c.ReceiveTimeout = $TimeoutMs; $c.SendTimeout = $TimeoutMs
        $ssl = New-Object Net.Security.SslStream($c.GetStream(), $false, ([Net.Security.RemoteCertificateValidationCallback] { $true }))
        try {
            $ssl.AuthenticateAsClient('orbit')
            $req = [Text.Encoding]::ASCII.GetBytes("GET /api/health HTTP/1.1`r`nHost: orbit:$Port`r`nUser-Agent: OrbitHostGuard`r`nConnection: close`r`n`r`n")
            $ssl.Write($req, 0, $req.Length); $ssl.Flush()
            $buf = New-Object byte[] 64
            $n = $ssl.Read($buf, 0, $buf.Length)
            return ([Text.Encoding]::ASCII.GetString($buf, 0, [math]::Max(0, $n)) -match '^HTTP/1\.[01] 200 ')
        } finally { $ssl.Dispose() }
    } catch { return $false } finally { $c.Close() }
}

function Get-HostGuardFacts {
    # What Windows says now. Read-only; works without admin too (the tests use that).
    $ipIf = @{}
    foreach ($i in @(Get-NetIPInterface -AddressFamily IPv4 -ErrorAction SilentlyContinue)) { $ipIf[[int]$i.ifIndex] = $i }
    $profiles = @{}
    foreach ($p in @(Get-NetConnectionProfile -ErrorAction SilentlyContinue)) { $profiles[[int]$p.InterfaceIndex] = [string]$p.NetworkCategory }
    $routes = @()
    foreach ($store in 'ActiveStore', 'PersistentStore') {
        foreach ($prefix in '0.0.0.0/0', '::/0') {
            foreach ($r in @(Get-NetRoute -DestinationPrefix $prefix -PolicyStore $store -ErrorAction SilentlyContinue)) {
                $routes += [pscustomobject]@{ index = [int]$r.ifIndex; next_hop = [string]$r.NextHop; store = $store; prefix = $prefix }
            }
        }
    }
    $cards = @()
    $physical = @{}
    foreach ($a in @(Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Sort-Object Name)) {
        $idx = [int]$a.InterfaceIndex
        $physical[$idx] = $true
        $ips = @()
        foreach ($ip in @(Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $idx -ErrorAction SilentlyContinue)) {
            $ips += [pscustomobject]@{ ip = [string]$ip.IPAddress; prefix = [int]$ip.PrefixLength; origin = [string]$ip.PrefixOrigin }
        }
        $if = $ipIf[$idx]
        $cards += [pscustomobject]@{
            name        = [string]$a.Name
            index       = $idx
            status      = [string]$a.Status
            speed       = [string]$a.LinkSpeed
            description = [string]$a.InterfaceDescription
            mac         = [string]$a.MacAddress
            dhcp        = [bool]($if -and [string]$if.Dhcp -eq 'Enabled')
            forwarding  = [bool]($if -and [string]$if.Forwarding -eq 'Enabled')
            metric      = $(if ($if) { [int]$if.InterfaceMetric } else { 0 })
            category    = [string]$profiles[$idx]
            ipv4        = @($ips)
            gateways    = @($routes | Where-Object { $_.index -eq $idx } | ForEach-Object { [pscustomobject]@{ next_hop = $_.next_hop; store = $_.store; prefix = $_.prefix } })
        }
    }
    $otherFwd = @()
    foreach ($k in $ipIf.Keys) {
        if (-not $physical.ContainsKey($k) -and [string]$ipIf[$k].Forwarding -eq 'Enabled') {
            $otherFwd += [pscustomobject]@{ name = [string]$ipIf[$k].InterfaceAlias; index = [int]$k }
        }
    }
    $router = 0
    try { $router = [int](Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters' -Name IPEnableRouter -ErrorAction Stop).IPEnableRouter } catch { }
    $ras = ''
    try { $ras = [string](Get-Service -Name RemoteAccess -ErrorAction Stop).Status } catch { }
    $fw = [ordered]@{}
    foreach ($p in @(Get-NetFirewallProfile -ErrorAction SilentlyContinue)) { $fw[[string]$p.Name] = [bool]($p.Enabled -eq $true -or [string]$p.Enabled -eq 'True') }
    $rules = @(Get-NetFirewallRule -Group 'Orbit' -ErrorAction SilentlyContinue).Count
    $ports = [ordered]@{}
    foreach ($c in $cards) {
        if ($c.status -ne 'Up') { continue }
        foreach ($ip in $c.ipv4) {
            if ($ip.ip -like '169.254.*') { continue }
            $p = [ordered]@{}
            foreach ($port in $script:OrbitPorts) {
                $p[[string]$port] = if ($port -eq 8443) { Test-HostGuardOrbitHealth -Ip $ip.ip -Port $port } else { Test-HostGuardTcp -Ip $ip.ip -Port $port }
            }
            $ports[$ip.ip] = $p
        }
    }
    return [pscustomobject]@{
        cards = @($cards); other_forwarding = @($otherFwd); ip_enable_router = $router; remote_access = $ras
        firewall_on = $fw; orbit_rules = $rules; orbit_ports = $ports
    }
}

function Read-HostGuardFactsFile {
    param([string]$Path)
    return ([IO.File]::ReadAllText($Path) | ConvertFrom-Json)
}

# ---------------------------------------------------------------- the plan (pure: facts in, actions + status out)
function Get-HostGuardValue {
    # A property of a PSCustomObject or a hashtable, or $Default.
    param($Object, [string]$Name, $Default = $null)
    if ($null -eq $Object) { return $Default }
    if ($Object -is [System.Collections.IDictionary]) { if ($Object.Contains($Name)) { return $Object[$Name] } else { return $Default } }
    $p = $Object.PSObject.Properties[$Name]
    if ($p) { return $p.Value }
    return $Default
}

function Get-HostGuardPlan {
    # Returns @{ Main; Actions; Warnings; Cards } from the facts. No side effects.
    param([Parameter(Mandatory = $true)]$Facts, [string]$MainIp = $MainAddress)
    $actions = New-Object System.Collections.Generic.List[object]
    $warnings = New-Object System.Collections.Generic.List[string]
    $cards = @(Get-HostGuardValue $Facts 'cards' @())
    $main = $null
    foreach ($c in $cards) {
        foreach ($ip in @($c.ipv4)) { if ([string]$ip.ip -eq $MainIp) { $main = $c } }
    }
    $mainHasGateway = $false
    if ($main) { $mainHasGateway = @($main.gateways | Where-Object { [string](Get-HostGuardValue $_ 'prefix' '0.0.0.0/0') -eq '0.0.0.0/0' }).Count -gt 0 }
    if (-not $main) {
        $warnings.Add("The main card ($MainIp) was not found: no gateway was changed.")
    } elseif (-not $mainHasGateway) {
        $warnings.Add("The main card '$($main.name)' ($MainIp) has no gateway: the other cards' gateways were left alone.")
    }

    $ports = Get-HostGuardValue $Facts 'orbit_ports' $null
    $status = @()
    foreach ($c in $cards) {
        $isMain = ($null -ne $main) -and ($c.index -eq $main.index)
        $notes = @()
        $gws = @($c.gateways)
        if (-not $isMain -and $gws.Count -gt 0) {
            if ($main -and $mainHasGateway) {
                foreach ($g in $gws) {
                    $actions.Add([pscustomobject]@{ kind = 'remove-gateway'; index = [int]$c.index; card = [string]$c.name; next_hop = [string]$g.next_hop
                        store = [string]$g.store; prefix = [string](Get-HostGuardValue $g 'prefix' '0.0.0.0/0') })
                }
                $notes += 'gateway removed (only the main card keeps one)'
                if ([bool]$c.dhcp) {
                    $warnings.Add("'$($c.name)' gets its address from DHCP with a gateway; the guard removes the gateway again after each renewal. Better: a fixed address without a gateway (firewall team).")
                }
            } else {
                $notes += 'has a gateway (left alone: see the warning about the main card)'
            }
        }
        # A card that can get a gateway (DHCP, or it has one now) gets a high metric, so even in the minute before the
        # guard removes a returning gateway, the main card's gateway wins.
        $metric = [int](Get-HostGuardValue $c 'metric' 0)
        if (-not $isMain -and $main -and $mainHasGateway -and ([bool]$c.dhcp -or $gws.Count -gt 0) -and $metric -gt 0 -and $metric -lt $script:HighMetric) {
            $actions.Add([pscustomobject]@{ kind = 'metric-high'; index = [int]$c.index; card = [string]$c.name; from = $metric })
            $notes += "set to the lowest priority (metric $($script:HighMetric))"
        }
        if ([bool]$c.forwarding) {
            $actions.Add([pscustomobject]@{ kind = 'routing-off'; index = [int]$c.index; card = [string]$c.name })
            $notes += 'routing between cards turned off'
        }
        $ips = @($c.ipv4 | Where-Object { [string]$_.ip -notlike '169.254.*' })
        if ([string]$c.status -ne 'Up') { $notes += 'no cable / not connected' }
        elseif ($ips.Count -eq 0) {
            if (@($c.ipv4).Count -gt 0) { $notes += 'no address from the network (169.254.x): it needs a fixed address' }
            else { $notes += 'no address yet' }
        }
        $answers = @()
        foreach ($ip in $ips) {
            $p = Get-HostGuardValue $ports ([string]$ip.ip) $null
            if ($null -eq $p) { continue }
            $ok = $true
            foreach ($port in $script:OrbitPorts) { if (-not [bool](Get-HostGuardValue $p ([string]$port) $false)) { $ok = $false } }
            $answers += $ok
        }
        $orbit = if ($answers.Count -eq 0) { $null } else { -not ($answers -contains $false) }
        if ($orbit -eq $false) { $notes += "Orbit does not answer on this address (TCP $($script:OrbitPorts -join ' / '))" }
        $status += [pscustomobject]@{
            name = [string]$c.name; main = $isMain; status = [string]$c.status; speed = [string]$c.speed
            addresses = @($ips | ForEach-Object { '{0}/{1}' -f $_.ip, $_.prefix })
            gateway = (@($gws | ForEach-Object { [string]$_.next_hop } | Select-Object -Unique) -join ', ')
            dhcp = [bool]$c.dhcp; category = [string]$c.category; orbit_answers = $orbit; notes = @($notes)
        }
    }
    foreach ($o in @(Get-HostGuardValue $Facts 'other_forwarding' @())) {
        $actions.Add([pscustomobject]@{ kind = 'routing-off'; index = [int]$o.index; card = [string]$o.name })
    }
    if ([int](Get-HostGuardValue $Facts 'ip_enable_router' 0) -eq 1) {
        $warnings.Add('Windows routing is switched on in the registry (IPEnableRouter = 1). The guard keeps it off per card; an admin should set it back to 0 (it takes effect at the next restart).')
    }
    if ([string](Get-HostGuardValue $Facts 'remote_access' '') -eq 'Running') {
        $warnings.Add('The Routing and Remote Access service is running on this PC. It can pass traffic between the office networks: an admin should stop and disable it.')
    }
    return [pscustomobject]@{ Main = $main; Actions = $actions.ToArray(); Warnings = $warnings.ToArray(); Cards = @($status) }
}

# ---------------------------------------------------------------- doing it
function Invoke-HostGuardAction {
    param([Parameter(Mandatory = $true)]$Action)
    switch ($Action.kind) {
        'remove-gateway' {
            $prefix = if ($Action.prefix) { [string]$Action.prefix } else { '0.0.0.0/0' }
            Get-NetRoute -DestinationPrefix $prefix -InterfaceIndex $Action.index -PolicyStore $Action.store -ErrorAction SilentlyContinue |
                Where-Object { [string]$_.NextHop -eq $Action.next_hop } |
                Remove-NetRoute -Confirm:$false -ErrorAction Stop
        }
        'metric-high' {
            Set-NetIPInterface -InterfaceIndex $Action.index -AddressFamily IPv4 -InterfaceMetric $script:HighMetric -ErrorAction Stop
        }
        'routing-off' {
            Set-NetIPInterface -InterfaceIndex $Action.index -AddressFamily IPv4 -Forwarding Disabled -ErrorAction Stop
        }
        default { throw "unknown action $($Action.kind)" }
    }
}

function Get-HostGuardActionText {
    param($Action)
    switch ($Action.kind) {
        'remove-gateway' {
            $v6 = if ([string]$Action.prefix -eq '::/0') { 'IPv6 ' } else { '' }
            return "removed the ${v6}gateway $($Action.next_hop) from '$($Action.card)' ($($Action.store))"
        }
        'metric-high' { return "set '$($Action.card)' to the lowest priority (metric $($Action.from) -> $($script:HighMetric))" }
        'routing-off' { return "turned routing off on '$($Action.card)'" }
    }
    return [string]$Action.kind
}

function Save-HostGuardStatus {
    param([Parameter(Mandatory = $true)]$Status)
    if (-not (Test-HostGuardStateDir)) { return $false }
    $file = Join-Path $StateDir 'hostguard.json'
    $tmp = $file + '.tmp'
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject $Status -Depth 6), (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $tmp -Destination $file -Force
    return $true
}

function Read-HostGuardStatus {
    $file = Join-Path $StateDir 'hostguard.json'
    try { if (Test-Path -LiteralPath $file) { return ([IO.File]::ReadAllText($file) | ConvertFrom-Json) } } catch { }
    return $null
}

function Invoke-HostGuard {
    $fromFile = [bool]$FactsFile
    $report = $ReportOnly -or $fromFile
    $facts = if ($fromFile) { Read-HostGuardFactsFile -Path $FactsFile } else { Get-HostGuardFacts }
    $plan = Get-HostGuardPlan -Facts $facts
    $done = @(); $failed = @()
    if (-not $report) {
        foreach ($a in $plan.Actions) {
            $text = Get-HostGuardActionText $a
            try { Invoke-HostGuardAction -Action $a; $done += $text; Write-HostGuardLog $text }
            catch { $failed += "$text FAILED: $($_.Exception.Message)"; Write-HostGuardLog "$text FAILED: $($_.Exception.Message)" 'ERROR' }
        }
        if ($done.Count -gt 0) {
            Start-Sleep -Milliseconds 500
            $facts = Get-HostGuardFacts
            $plan = Get-HostGuardPlan -Facts $facts
        }
    }
    $previous = Read-HostGuardStatus
    $lastChange = Get-HostGuardValue $previous 'last_change' $null
    if ($done.Count -gt 0) { $lastChange = [ordered]@{ at = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'); what = @($done) } }
    # New warnings go to the log once (the window always shows the current ones).
    $oldWarnings = @(Get-HostGuardValue $previous 'warnings' @())
    foreach ($w in $plan.Warnings) { if ($oldWarnings -notcontains $w) { Write-HostGuardLog $w 'WARN' } }
    $mainIp = $MainAddress
    $fw = Get-HostGuardValue $facts 'firewall_on' $null
    $fwOn = $false
    if ($fw) { foreach ($n in 'Domain', 'Private', 'Public') { if ([bool](Get-HostGuardValue $fw $n $false)) { $fwOn = $true } } }
    $status = [ordered]@{
        version          = $script:GuardVersion
        checked_at       = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
        checked_at_utc   = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
        computer         = $env:COMPUTERNAME
        mode             = $(if ($fromFile) { 'test' } elseif ($report) { 'watch' } else { 'fix' })
        main_address     = $mainIp
        main_card        = $(if ($plan.Main) { [string]$plan.Main.name } else { $null })
        dashboard_url    = "https://${mainIp}:8443"
        ok               = (@($plan.Warnings).Count -eq 0 -and $failed.Count -eq 0 -and ($report -eq $false -or @($plan.Actions).Count -eq 0))
        cards            = @($plan.Cards)
        pending_changes  = @($(if ($report) { @($plan.Actions | ForEach-Object { Get-HostGuardActionText $_ }) } else { @() }))
        failed           = @($failed)
        warnings         = @($plan.Warnings)
        last_change      = $lastChange
        firewall_on      = $fwOn
        orbit_rules      = [int](Get-HostGuardValue $facts 'orbit_rules' 0)
    }
    # The network rules above apply even when the status folder is not safe; only the status and log are not written.
    $status['saved'] = [bool](Save-HostGuardStatus -Status $status)
    return $status
}

if ($NoRun) { return }
try {
    $s = Invoke-HostGuard
    if (@($s.failed).Count -gt 0) { exit 1 }
    exit 0
} catch {
    Write-HostGuardLog "run failed: $($_.Exception.Message)" 'ERROR'
    exit 2
}
