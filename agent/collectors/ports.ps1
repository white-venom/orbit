# ports.ps1 - Zabbix key orbit.ports (every 10m)
# Listening TCP ports and bound UDP ports with the owning process. Feeds DeviceDetail.open_ports.
# UDP ports in the dynamic range (49152-65535) are skipped: they are short-lived client
# sockets (DNS lookups etc.), not services. Read-only.

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$procName = @{}
foreach ($p in [System.Diagnostics.Process]::GetProcesses()) { $procName[$p.Id] = $p.ProcessName }
$procName[0] = 'Idle'; $procName[4] = 'System'

$seen = @{}
$rows = New-Object System.Collections.ArrayList

function Add-Port { param([string]$Proto, [int]$Port, [string]$Address, [int]$ProcId)
    $key = '{0}|{1}|{2}' -f $Proto, $Port, $Address
    if ($seen.ContainsKey($key)) { return }
    $seen[$key] = $true
    $name = $null
    if ($procName.ContainsKey($ProcId)) { $name = $procName[$ProcId] }
    [void]$rows.Add([ordered]@{ proto = $Proto; port = $Port; address = $Address; process = $name; pid = $ProcId })
}

# Agent 0.7.8: both cmdlets read WMI (root/StandardCimv2) and have no time limit of their own, so they run through
# Invoke-OrbitWmi (OrbitCommon). When WMI does not answer, netstat (no WMI) gives the same list, so a hung WMI never
# reports "no open ports" (lab, 26 Oct 2026: the WMI-only version sent an empty list during the hang).
function Add-NetstatPorts { param([ValidateSet('tcp', 'udp')][string]$Proto)
    $P = $Proto.ToUpperInvariant()
    $lines = @(& "$env:SystemRoot\System32\netstat.exe" -ano -p $P 2>$null) + @(& "$env:SystemRoot\System32\netstat.exe" -ano -p "${P}v6" 2>$null)
    foreach ($l in @($lines)) {
        $f = @(([string]$l).Trim() -split '\s+')
        if ($f.Count -lt 4 -or $f[0] -ne $Proto.ToUpperInvariant()) { continue }
        if ($Proto -eq 'tcp' -and ($f.Count -lt 5 -or $f[3] -ne 'LISTENING')) { continue }
        $local = $f[1]; $i = $local.LastIndexOf(':')
        if ($i -lt 1) { continue }
        $addr = $local.Substring(0, $i).Trim('[', ']'); $port = 0
        if (-not [int]::TryParse($local.Substring($i + 1), [ref]$port)) { continue }
        if ($Proto -eq 'udp' -and $port -ge 49152) { continue }
        $procId = 0; [void][int]::TryParse($f[$f.Count - 1], [ref]$procId)
        Add-Port $Proto $port $addr $procId
    }
}

$tcpOk = $false
try {
    foreach ($c in @(Invoke-OrbitWmi -What 'Get-NetTCPConnection' -TimeoutSec 10 -Script { Get-NetTCPConnection -State Listen -ErrorAction Stop })) {
        Add-Port 'tcp' ([int]$c.LocalPort) ([string]$c.LocalAddress) ([int]$c.OwningProcess)
    }
    $tcpOk = $true
} catch { }
if (-not $tcpOk) { try { Add-NetstatPorts 'tcp' } catch { } }

$udpOk = $false
try {
    foreach ($u in @(Invoke-OrbitWmi -What 'Get-NetUDPEndpoint' -TimeoutSec 10 -Script { Get-NetUDPEndpoint -ErrorAction Stop })) {
        if ([int]$u.LocalPort -ge 49152) { continue }
        Add-Port 'udp' ([int]$u.LocalPort) ([string]$u.LocalAddress) ([int]$u.OwningProcess)
    }
    $udpOk = $true
} catch { }
if (-not $udpOk) { try { Add-NetstatPorts 'udp' } catch { } }

$sorted = @($rows | Sort-Object -Property @{ Expression = { $_.proto } }, @{ Expression = { $_.port } }, @{ Expression = { $_.address } })
Write-OrbitJson $sorted -Depth 3
