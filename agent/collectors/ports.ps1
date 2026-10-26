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
# Invoke-OrbitWmi (OrbitCommon): a hung WMI gives an empty list instead of a frozen collector.
try {
    foreach ($c in @(Invoke-OrbitWmi -What 'Get-NetTCPConnection' -TimeoutSec 10 -Script { Get-NetTCPConnection -State Listen -ErrorAction Stop })) {
        Add-Port 'tcp' ([int]$c.LocalPort) ([string]$c.LocalAddress) ([int]$c.OwningProcess)
    }
} catch { }

try {
    foreach ($u in @(Invoke-OrbitWmi -What 'Get-NetUDPEndpoint' -TimeoutSec 10 -Script { Get-NetUDPEndpoint -ErrorAction Stop })) {
        if ([int]$u.LocalPort -ge 49152) { continue }
        Add-Port 'udp' ([int]$u.LocalPort) ([string]$u.LocalAddress) ([int]$u.OwningProcess)
    }
} catch { }

$sorted = @($rows | Sort-Object -Property @{ Expression = { $_.proto } }, @{ Expression = { $_.port } }, @{ Expression = { $_.address } })
Write-OrbitJson $sorted -Depth 3
