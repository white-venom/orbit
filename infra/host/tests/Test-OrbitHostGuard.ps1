#Requires -Version 5.1
<#
.SYNOPSIS
    Offline test of Orbit Host Guard (infra/host/hostguard, request 137). No admin, changes nothing on this PC.

.DESCRIPTION
    1. The scripts parse.
    2. The plan from made-up facts: today's host (nothing to do); a new card with a fixed gateway (removed, the main
       card untouched); a DHCP gateway (removed + warning); a gateway in both stores; the main card missing or without
       a gateway (no gateway touched); routing on (turned off); 169.254.x; no cable; Orbit not answering; registry
       routing and the Remote Access service (warnings).
    3. A full run from a facts file writes hostguard.json ("test" mode, nothing changed).
    4. "Orbit Host.exe" builds and reads that file (/check), and refuses a broken one.
    5. On a PC that has the main address: the real facts give a main card and nothing to change (read-only).
#>
[CmdletBinding()]
param([string]$MainAddress = '192.168.5.67')

$ErrorActionPreference = 'Stop'
$Here = $PSScriptRoot
$Dir = Join-Path (Split-Path -Parent $Here) 'hostguard'
$Tmp = Join-Path $env:TEMP ("orbit-hostguard-test-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Tmp -Force | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]
function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Name = $Name; Ok = $Ok; Detail = $Detail })
    Write-Host ('{0}  {1}  {2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $Detail) -ForegroundColor $(if ($Ok) { 'Green' } else { 'Red' })
}

# ---- 1. parse
foreach ($f in 'Orbit-HostGuard.ps1', 'Install-OrbitHostGuard.ps1') {
    $tokens = $null; $errs = $null
    [void][Management.Automation.Language.Parser]::ParseFile((Join-Path $Dir $f), [ref]$tokens, [ref]$errs)
    Add-Result "parse: $f" (@($errs).Count -eq 0) (@($errs | ForEach-Object { $_.Message }) -join '; ')
}

. (Join-Path $Dir 'Orbit-HostGuard.ps1') -NoRun -StateDir $Tmp -MainAddress $MainAddress

function New-Card {
    param([string]$Name, [int]$Index, [string[]]$Ips = @(), [object[]]$Gateways = @(), [switch]$Dhcp, [switch]$Forwarding, [string]$Status = 'Up')
    [pscustomobject]@{
        name = $Name; index = $Index; status = $Status; speed = '1 Gbps'; description = 'test'; mac = '00-00-00-00-00-0' + $Index
        dhcp = [bool]$Dhcp; forwarding = [bool]$Forwarding; category = 'Public'; metric = 25
        ipv4 = @($Ips | ForEach-Object { [pscustomobject]@{ ip = $_; prefix = 24; origin = $(if ($Dhcp) { 'Dhcp' } else { 'Manual' }) } })
        gateways = @($Gateways)
    }
}
function New-Gw([string]$Hop, [string]$Store = 'ActiveStore', [string]$Prefix = '0.0.0.0/0') { [pscustomobject]@{ next_hop = $Hop; store = $Store; prefix = $Prefix } }
function New-Facts {
    param([object[]]$Cards, [object[]]$Other = @(), [int]$Router = 0, [string]$Ras = 'Stopped', [hashtable]$Ports = @{})
    [pscustomobject]@{ cards = @($Cards); other_forwarding = @($Other); ip_enable_router = $Router; remote_access = $Ras
        firewall_on = [pscustomobject]@{ Domain = $false; Private = $false; Public = $false }; orbit_rules = 8; orbit_ports = $Ports }
}
$mainCard = New-Card 'Ethernet' 4 @($MainAddress) @((New-Gw '192.168.5.1'), (New-Gw '192.168.5.1' 'PersistentStore'))
$trading = New-Card 'Ethernet 2' 10 @('192.168.72.67')
$okPorts = @{ $MainAddress = @{ '8443' = $true; '10051' = $true }; '192.168.72.67' = @{ '8443' = $true; '10051' = $true } }

# ---- 2. the plan
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard, $trading) -Ports $okPorts)
Add-Result 'plan: today''s host = nothing to do' (@($p.Actions).Count -eq 0 -and @($p.Warnings).Count -eq 0 -and $p.Main.name -eq 'Ethernet') ("actions $(@($p.Actions).Count), warnings $(@($p.Warnings).Count)")
Add-Result 'plan: Orbit answers on both cards' (@($p.Cards | Where-Object { $_.orbit_answers -ne $true }).Count -eq 0)

$new = New-Card 'Ethernet 3' 21 @('192.168.2.67') @(New-Gw '192.168.2.1' 'PersistentStore')
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard, $trading, $new))
$rm = @($p.Actions | Where-Object { $_.kind -eq 'remove-gateway' })
Add-Result 'plan: new card''s fixed gateway is removed' ($rm.Count -eq 1 -and $rm[0].index -eq 21 -and $rm[0].next_hop -eq '192.168.2.1' -and $rm[0].store -eq 'PersistentStore')
Add-Result 'plan: the main card is never touched' (@($p.Actions | Where-Object { $_.index -eq 4 }).Count -eq 0)
Add-Result 'plan: no DHCP warning for a fixed address' (@($p.Warnings).Count -eq 0) (@($p.Warnings) -join ' | ')

$both = New-Card 'Ethernet 3' 21 @('192.168.3.67') @((New-Gw '192.168.3.1'), (New-Gw '192.168.3.1' 'PersistentStore'))
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard, $both))
Add-Result 'plan: a gateway in both stores = two removals' (@($p.Actions | Where-Object { $_.kind -eq 'remove-gateway' }).Count -eq 2)

$dhcp = New-Card 'USB LAN' 30 @('192.168.4.50') @(New-Gw '192.168.4.1') -Dhcp
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard, $dhcp))
Add-Result 'plan: DHCP gateway removed + warning' (@($p.Actions | Where-Object { $_.index -eq 30 -and $_.kind -eq 'remove-gateway' }).Count -eq 1 -and @($p.Warnings | Where-Object { $_ -like '*DHCP*' }).Count -eq 1)
Add-Result 'plan: a card that can get a gateway gets the lowest priority (metric 5000)' (@($p.Actions | Where-Object { $_.index -eq 30 -and $_.kind -eq 'metric-high' -and $_.from -eq 25 }).Count -eq 1)
$dhcpNoGw = New-Card 'USB LAN' 30 @('192.168.4.50') -Dhcp
$dhcpNoGw.metric = 5000
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard, $dhcpNoGw))
Add-Result 'plan: metric already high = nothing to do' (@($p.Actions).Count -eq 0)
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard, $trading))
Add-Result 'plan: a fixed card without a gateway keeps its metric' (@($p.Actions | Where-Object { $_.kind -eq 'metric-high' }).Count -eq 0)
$v6 = New-Card 'Ethernet 3' 21 @('192.168.2.67') @(New-Gw 'fe80::1' 'ActiveStore' '::/0')
$mainV6 = New-Card 'Ethernet' 4 @($MainAddress) @((New-Gw '192.168.5.1'), (New-Gw 'fe80::5' 'ActiveStore' '::/0'))
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainV6, $v6))
$r6 = @($p.Actions | Where-Object { $_.kind -eq 'remove-gateway' })
Add-Result 'plan: an IPv6 gateway on another card is removed too; the main card''s stays' ($r6.Count -eq 1 -and $r6[0].prefix -eq '::/0' -and $r6[0].index -eq 21)
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @((New-Card 'Ethernet' 4 @($MainAddress) @(New-Gw 'fe80::5' 'ActiveStore' '::/0')), $new))
Add-Result 'plan: a main card with only an IPv6 gateway counts as no gateway' (@($p.Actions | Where-Object { $_.kind -eq 'remove-gateway' }).Count -eq 0)

$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($trading, $new))
Add-Result 'plan: main card missing = no gateway touched' (@($p.Actions | Where-Object { $_.kind -eq 'remove-gateway' }).Count -eq 0 -and @($p.Warnings | Where-Object { $_ -like '*was not found*' }).Count -eq 1 -and $null -eq $p.Main)

$mainNoGw = New-Card 'Ethernet' 4 @($MainAddress)
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainNoGw, $new))
Add-Result 'plan: main card without gateway = others left alone' (@($p.Actions | Where-Object { $_.kind -eq 'remove-gateway' }).Count -eq 0 -and @($p.Warnings | Where-Object { $_ -like '*has no gateway*' }).Count -eq 1)

$fwd = New-Card 'Ethernet 2' 10 @('192.168.72.67') -Forwarding
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard, $fwd) -Other @([pscustomobject]@{ name = 'vEthernet'; index = 40 }))
$off = @($p.Actions | Where-Object { $_.kind -eq 'routing-off' })
Add-Result 'plan: routing on = turned off (cards and other interfaces)' ($off.Count -eq 2 -and @($off.index) -contains 10 -and @($off.index) -contains 40)

$apipa = New-Card 'Ethernet 3' 21 @('169.254.10.5')
$nocable = New-Card 'Ethernet 4' 22 @() -Status 'Disconnected'
$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard, $apipa, $nocable))
$a = @($p.Cards | Where-Object { $_.name -eq 'Ethernet 3' })[0]
$n = @($p.Cards | Where-Object { $_.name -eq 'Ethernet 4' })[0]
Add-Result 'plan: 169.254.x = needs a fixed address' (@($a.notes | Where-Object { $_ -like '*169.254*' }).Count -eq 1 -and @($a.addresses).Count -eq 0)
Add-Result 'plan: no cable is shown' (@($n.notes | Where-Object { $_ -like '*no cable*' }).Count -eq 1)

$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard, $trading) -Ports @{ $MainAddress = @{ '8443' = $true; '10051' = $true }; '192.168.72.67' = @{ '8443' = $true; '10051' = $false } })
$t = @($p.Cards | Where-Object { $_.name -eq 'Ethernet 2' })[0]
Add-Result 'plan: Orbit not answering is shown' ($t.orbit_answers -eq $false -and @($t.notes | Where-Object { $_ -like '*does not answer*' }).Count -eq 1)

$p = Get-HostGuardPlan -Facts (New-Facts -Cards @($mainCard) -Router 1 -Ras 'Running')
Add-Result 'plan: registry routing + Remote Access = warnings, no restart' (@($p.Warnings).Count -eq 2 -and @($p.Actions).Count -eq 0)

# ---- the status folder and the health check
$mine = Join-Path $Tmp 'mine'
New-Item -ItemType Directory -Path $mine -Force | Out-Null
Add-Result 'status folder: one this user owns is not safe for SYSTEM' (-not (Test-HostGuardDirSafe -Path $mine))
Add-Result 'status folder: a missing one is not safe for SYSTEM' (-not (Test-HostGuardDirSafe -Path (Join-Path $Tmp 'nope')))
$plain = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
$plain.Start(); $pp = $plain.LocalEndpoint.Port
Add-Result 'health: an open port that is not Orbit is not "Orbit answers"' (-not (Test-HostGuardOrbitHealth -Ip '127.0.0.1' -Port $pp -TimeoutMs 1500))
$plain.Stop()

# ---- 3. a full run from a facts file
$factsFile = Join-Path $Tmp 'facts.json'
[IO.File]::WriteAllText($factsFile, (ConvertTo-Json -InputObject (New-Facts -Cards @($mainCard, $trading, $new) -Ports $okPorts) -Depth 6))
$guardPs = Join-Path $Dir 'Orbit-HostGuard.ps1'
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $guardPs -FactsFile $factsFile -StateDir $Tmp -MainAddress $MainAddress | Out-Null
$code = $LASTEXITCODE
$statusFile = Join-Path $Tmp 'hostguard.json'
$st = $null
try { $st = [IO.File]::ReadAllText($statusFile) | ConvertFrom-Json } catch { }
Add-Result 'run: status written from a facts file' ($code -eq 0 -and $null -ne $st -and $st.mode -eq 'test' -and @($st.cards).Count -eq 3) "exit $code"
Add-Result 'run: report mode lists the change, does not do it' ($null -ne $st -and @($st.pending_changes).Count -eq 2 -and @($st.pending_changes | Where-Object { $_ -like '*gateway 192.168.2.1*' }).Count -eq 1 -and @($st.pending_changes | Where-Object { $_ -like '*metric 25 -> 5000*' }).Count -eq 1 -and $null -eq $st.last_change -and $st.ok -eq $false)
Add-Result 'run: dashboard address from the main address' ($null -ne $st -and $st.dashboard_url -eq "https://${MainAddress}:8443")

# ---- 4. the status window builds and reads the file
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) { $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe' }
$exe = Join-Path $Tmp 'Orbit Host.exe'
$out = & $csc /nologo /target:winexe /optimize+ "/out:$exe" /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Web.Extensions.dll (Join-Path $Dir 'OrbitHostApp.cs')
Add-Result 'exe: Orbit Host.exe builds' ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $exe)) ($out -join ' ')
if (Test-Path -LiteralPath $exe) {
    $pr = Start-Process -FilePath $exe -ArgumentList '/check', "`"$statusFile`"" -Wait -PassThru
    Add-Result 'exe: reads the guard''s status' ($pr.ExitCode -eq 0) "exit $($pr.ExitCode)"
    $bad = Join-Path $Tmp 'bad.json'
    [IO.File]::WriteAllText($bad, '{ not json')
    $pr = Start-Process -FilePath $exe -ArgumentList '/check', "`"$bad`"" -Wait -PassThru
    Add-Result 'exe: refuses a broken status file' ($pr.ExitCode -eq 1) "exit $($pr.ExitCode)"
}

# ---- 5. this PC, read-only
$here = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -eq $MainAddress })
if ($here.Count -gt 0) {
    $p = Get-HostGuardPlan -Facts (Get-HostGuardFacts)
    Add-Result 'this PC: main card found, nothing to change' ($null -ne $p.Main -and @($p.Actions).Count -eq 0) ("main '$($p.Main.name)', actions: " + (@($p.Actions | ForEach-Object { Get-HostGuardActionText $_ }) -join '; '))
} else {
    Write-Host "SKIP  this PC has no $MainAddress" -ForegroundColor DarkGray
}

Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
$fail = @($script:Results | Where-Object { -not $_.Ok }).Count
Write-Host ('Result: {0} passed, {1} failed' -f ($script:Results.Count - $fail), $fail) -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
if ($fail) { exit 1 }
exit 0
