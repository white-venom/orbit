#Requires -Version 5.1
<#
.SYNOPSIS
    Offline test for infra/host/Clear-OrbitLabData.ps1: the selection logic, the typed confirmation and the board line.
    Calls no server.
#>
$ErrorActionPreference = 'Stop'
$script = Join-Path (Split-Path -Parent $PSScriptRoot) 'Clear-OrbitLabData.ps1'

# Parse check
$errs = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($script, [ref]$null, [ref]$errs)
if ($errs -and $errs.Count) { $errs | ForEach-Object { Write-Host $_.Message -ForegroundColor Red }; throw 'Parse errors in Clear-OrbitLabData.ps1' }

. $script   # functions only: the main part is skipped when dot-sourced

$fail = 0
function Check([string]$Name, [bool]$Ok) {
    if ($Ok) { Write-Host "  ok    $Name" -ForegroundColor Green }
    else { Write-Host "  FAIL  $Name" -ForegroundColor Red; $script:fail++ }
}
function Dev($id, $host_, $ip, $room, $by = 'agent', $state = 'approved') {
    [pscustomobject]@{ id = $id; hostname = $host_; primary_ip = $ip; room_id = $room; discovered_by = $by; state = $state }
}

$rooms = @(
    [pscustomobject]@{ id = 1; name = 'Lab (test PCs)'; code = 'LAB' },
    [pscustomobject]@{ id = 2; name = 'Accounts'; code = 'R2' },
    [pscustomobject]@{ id = 3; name = 'Lab (test PCs)'; code = 'OTHER' },
    [pscustomobject]@{ id = 4; name = 'Lab'; code = 'LAB' }
)
$devices = @(
    (Dev 10 'ORBIT-LAB-01' '192.168.5.70' 1),
    (Dev 11 'orbit-lab-pc2' '192.168.5.71' 2),
    (Dev 12 'SOMEPC-IN-LAB' '192.168.5.72' 1),
    (Dev 13 'BR1-R2-PC05' '192.168.72.5' 2),
    (Dev 14 'ORBIT-LABX' '192.168.5.73' 2),                       # not ORBIT-LAB-<x>
    (Dev 15 '10.0.2.99' '10.0.2.99' $null 'scan' 'pending'),
    (Dev 16 'printer' '192.168.5.201' $null 'scan' 'pending'),
    (Dev 17 'REALPC' '10.0.2.15' 2 'agent'),                      # agent device on a lab IP: not "unknown/scan"
    (Dev 18 'old-lab' '192.168.5.80' 1 'agent' 'retired'),        # already retired
    (Dev 19 '10.77.4.20' '10.77.4.20' $null 'scan' 'pending'),
    (Dev 20 'WIN-OBU4J742GQC' '192.168.5.67' 2),
    (Dev 21 'manual-printer' '10.0.3.7' $null 'manual' 'pending'),   # not a scan find
    (Dev 22 'rdp-client' '10.0.2.44' $null 'rdp' 'pending'),
    (Dev 23 'RDPSRV1' '192.168.5.90' 2)
)
$devices[-1] | Add-Member serves_room_id 1

$codes = @(
    [pscustomobject]@{ id = 1; label = 'Ops test lab PCs 2026-10-04'; revoked = $false },
    [pscustomobject]@{ id = 2; label = 'Ops test lab PCs old'; revoked = $true },
    [pscustomobject]@{ id = 3; label = 'Head office rollout'; revoked = $false },
    [pscustomobject]@{ id = 4; label = 'ops test lab PCs lower'; revoked = $false },
    [pscustomobject]@{ id = 5; label = 'Branch install'; revoked = $false; room_id = 1 }
)
$packages = @(
    [pscustomobject]@{ id = 1; name = '7-Zip'; version = '24.09'; notes = 'Lab test package for the demo' },
    [pscustomobject]@{ id = 2; name = '7-Zip'; version = '23.01'; notes = 'Office standard' },
    [pscustomobject]@{ id = 3; name = 'Chrome'; version = '1'; notes = 'Lab test package' }
)
$networks = @(
    [pscustomobject]@{ id = 1; cidr = '10.0.2.0/24'; source = 'manual'; devices_total = 1 },
    [pscustomobject]@{ id = 2; cidr = '10.0.3.0/24'; source = 'agent'; devices_total = 0 },
    [pscustomobject]@{ id = 3; cidr = '10.77.5.0/24'; source = 'manual'; devices_total = 0 },
    [pscustomobject]@{ id = 4; cidr = '10.77.5.0/16'; source = 'manual'; devices_total = 0 },
    [pscustomobject]@{ id = 5; cidr = '192.168.5.0/24'; source = 'firewall'; devices_total = 40 },
    [pscustomobject]@{ id = 6; cidr = '10.0.4.0/24'; source = 'manual'; devices_total = 0 },
    [pscustomobject]@{ id = 7; cidr = '10.0.2.0/24'; source = 'firewall'; devices_total = 0 },
    [pscustomobject]@{ id = 8; cidr = '192.168.9.0/24'; source = 'manual'; devices_total = 0; room_id = 1 }
)

Write-Host 'Selection'
$plan = Get-OrbitLabPlan $devices $rooms $codes $packages $networks
$devIds = @($plan.Devices | ForEach-Object { $_.Id } | Sort-Object)
Check 'lab devices selected (10, 11, 12, 15, 19)' (($devIds -join ',') -eq '10,11,12,15,19')
Check 'non-lab devices never selected' (@(13, 14, 16, 17, 18, 20 | Where-Object { $devIds -contains $_ }).Count -eq 0)
Check 'only the exact lab room is selected' ((@($plan.Rooms | ForEach-Object { $_.Id }) -join ',') -eq '1')
Check 'rooms with other name or code never selected' (@($plan.Rooms | Where-Object { $_.Id -ne 1 }).Count -eq 0)
Check 'only the open "Ops test lab PCs" code is revoked' ((@($plan.Codes | ForEach-Object { $_.Id }) -join ',') -eq '1')
Check 'an already revoked lab code is only noted' (@($plan.Kept | Where-Object { $_ -like '*#2*already revoked*' }).Count -eq 1)
Check 'only the lab 7-Zip package is selected' ((@($plan.Packages | ForEach-Object { $_.Id }) -join ',') -eq '1')
Check 'a 7-Zip without the note is refused with a reason' (@($plan.Refused | Where-Object { $_.Kind -eq 'package' -and $_.Id -eq 2 -and $_.Reason }).Count -eq 1)
$netIds = @($plan.Networks | ForEach-Object { $_.Id } | Sort-Object)
Check 'lab networks selected (1, 2, 3)' (($netIds -join ',') -eq '1,2,3')
Check 'other networks never selected (/16, 192.168.5.0, 10.0.4.0)' (@(4, 5, 6 | Where-Object { $netIds -contains $_ }).Count -eq 0)
Check 'a lab-CIDR network from a firewall is refused' (@($plan.Refused | Where-Object { $_.Kind -eq 'network' -and $_.Id -eq 7 }).Count -eq 1)
Check 'jobs/screenshots/events listed as kept' (@($plan.Kept | Where-Object { $_ -like 'Jobs, screenshots and events*kept*' }).Count -eq 1)

Write-Host 'A device with any name in the lab room is lab data'
$extra = $devices + (Dev 99 'Hidden' '192.168.5.99' 1)
$p2 = Get-OrbitLabPlan $extra $rooms $codes $packages $networks
Check 'a device in the lab room is lab data' (@($p2.Devices | Where-Object { $_.Id -eq 99 }).Count -eq 1)

Check 'only scan finds on a lab IP are selected (manual / rdp / agent are not)' (@(21, 22, 17 | Where-Object { $devIds -contains $_ }).Count -eq 0)
Check 'links cleared by deleting the room are listed' ((@($plan.Links | Where-Object { $_ -like 'Server #23*' }).Count -eq 1) -and (@($plan.Links | Where-Object { $_ -like 'Network #8*' }).Count -eq 1) -and (@($plan.Links | Where-Object { $_ -like 'Install code #5*' }).Count -eq 1))
Check 'a lab code is not listed as a link' (@($plan.Links | Where-Object { $_ -like 'Install code #1 *' }).Count -eq 0)
$shown = (Write-OrbitLabPlan $plan 6>&1 | Out-String)
Check 'preview says why 7-Zip goes and that another 7-Zip is kept' ($shown -like '*Lab test package*7-Zip without that note is kept*')
Check 'preview shows the links' ($shown -like '*Links cleared by deleting the lab room*')

Write-Host 'Certificate pinning'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($script, [ref]$null, [ref]$null)
$names = @($ast.ParamBlock.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath })
Check '-SkipCertCheck is gone, -CaPath exists' (($names -notcontains 'SkipCertCheck') -and ($names -contains 'CaPath'))
Check 'no certificate callback that accepts everything' ((Get-Content -LiteralPath $script -Raw) -notmatch 'return true; \}\s*\}')

Write-Host 'Helpers'
Check 'hostname rule' ((Test-OrbitLabHostname 'ORBIT-LAB-02') -and (Test-OrbitLabHostname 'orbit-lab-x') -and -not (Test-OrbitLabHostname 'orbit-lab') -and -not (Test-OrbitLabHostname 'Orbit-Lab-1') -and -not (Test-OrbitLabHostname 'XORBIT-LAB-1'))
Check 'cidr rule' ((Test-OrbitLabCidr '10.77.200.0/24') -and -not (Test-OrbitLabCidr '10.77.300.0/24') -and -not (Test-OrbitLabCidr '10.0.2.0/25'))

Write-Host 'Typed confirmation'
$calls = New-Object System.Collections.ArrayList
$fake = { param($Method, $Path) [void]$calls.Add("$Method $Path"); [pscustomobject]@{ Status = 204; Raw = '' } }
foreach ($bad in @('', 'clean lab', 'CLEAN LAB ', 'yes', 'CLEAN  LAB', $null)) {
    $threw = $false
    try { [void](Invoke-OrbitLabRemoval $plan $bad $fake) } catch { $threw = $true }
    Check ("refused for '$bad'") $threw
}
Check 'no call was made without the exact word' ($calls.Count -eq 0)
$rows = Invoke-OrbitLabRemoval $plan 'CLEAN LAB' $fake
Check 'exact word removes every planned item' ($calls.Count -eq (Get-OrbitLabPlanCount $plan) -and $rows.Count -eq $calls.Count)
Check 'calls use only the expected routes' (@($calls | Where-Object { $_ -notmatch '^(DELETE /api/(devices|software|networks|rooms)/\d+|POST /api/install-codes/\d+/revoke)$' }).Count -eq 0)
Check 'rooms are removed last' ($calls[-1] -eq 'DELETE /api/rooms/1')
Check 'logout is never called' (@($calls | Where-Object { $_ -like '*logout*' }).Count -eq 0)

Write-Host 'Board line'
$board = "# Board`r`n`r`n## Log (newest first)`r`n| When | Who | Done |`r`n|---|---|---|`r`n| old | x | y |`r`n"
$new = Add-OrbitLabLogLine $board '| new | ops | z |'
Check 'line inserted right after the table header' ($new -eq "# Board`r`n`r`n## Log (newest first)`r`n| When | Who | Done |`r`n|---|---|---|`r`n| new | ops | z |`r`n| old | x | y |`r`n")
Check 'no Log header: nothing written' ($null -eq (Add-OrbitLabLogLine "# Board`n" '| a |'))

if ($fail -gt 0) { Write-Host "FAILED: $fail check(s)." -ForegroundColor Red; exit 1 }
Write-Host 'All checks passed.' -ForegroundColor Green
