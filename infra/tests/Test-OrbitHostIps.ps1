#Requires -Version 5.1
<#
.SYNOPSIS
    Test of the host address picker (infra/host/OrbitHostIps.ps1) with made-up adapters. No network, nothing changed.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File infra\tests\Test-OrbitHostIps.ps1
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
. (Join-Path $root 'infra\host\OrbitHostIps.ps1')
$fail = 0
function Check([string]$name, $got, $want) {
    if ($got -eq $want) { Write-Host "ok   $name" } else { Write-Host "FAIL $name : got '$got' wanted '$want'"; $script:fail++ }
}
function Rec($ip, $desc, $hw = $true, $up = $true) { [pscustomobject]@{ IPAddress = $ip; Description = $desc; Hardware = $hw; Up = $up } }

$real = 'Realtek PCIe GbE Family Controller'
$all = @(
    (Rec '192.168.72.67' "Ethernet 2 $real"),
    (Rec '192.168.5.67' "Ethernet $real"),
    (Rec '192.168.22.67' "Ethernet 3 $real"),
    (Rec '192.168.71.67' "Ethernet 4 $real"),
    (Rec '169.254.10.5' "Ethernet 5 $real"),
    (Rec '127.0.0.1' 'Loopback Pseudo-Interface 1' $false),
    (Rec '192.168.56.1' 'VirtualBox Host-Only Ethernet Adapter' $true),
    (Rec '172.30.96.1' 'vEthernet (Default Switch) Hyper-V Virtual Ethernet Adapter' $false),
    (Rec '192.168.25.67' "Ethernet 6 $real" $true $false),
    (Rec '8.8.8.8' "Ethernet 7 $real"),
    (Rec '10.9.0.4' "Ethernet 8 $real")
)
Check 'private, cabled, real adapters; 192.168.5.67 first' (Select-OrbitHostIps $all '192.168.5.67') `
    '192.168.5.67, 10.9.0.4, 192.168.22.67, 192.168.71.67, 192.168.72.67'
$noFirst = @((Rec '192.168.72.67' $real), (Rec '192.168.22.67' $real))
Check 'no 192.168.5.67 on the PC: it is not added' (Select-OrbitHostIps $noFirst '192.168.5.67') '192.168.22.67, 192.168.72.67'
Check 'nothing usable: empty (the old value stays)' (Select-OrbitHostIps @((Rec '169.254.1.1' $real)) '192.168.5.67') ''
Check 'no records: empty' (Select-OrbitHostIps @() '192.168.5.67') ''
Check 'duplicates once' (Select-OrbitHostIps @((Rec '192.168.5.67' $real), (Rec '192.168.5.67' $real)) '192.168.5.67') '192.168.5.67'
Check '172.16/12 is private, 172.32 is not' (Select-OrbitHostIps @((Rec '172.20.0.5' $real), (Rec '172.32.0.5' $real)) '192.168.5.67') '172.20.0.5'
# The real reader must run on this PC without throwing (its answer depends on the machine).
$live = Get-OrbitHostIps '192.168.5.67'
Check 'live reader returns only digits, dots, commas, spaces' ($live -match '^[0-9., ]*$') $true
Write-Host "live: '$live'"
# The deploy script uses it, and bootstrap.sh takes the option.
$deploy = Get-Content -LiteralPath (Join-Path $root 'infra\host\Update-OrbitVM.ps1') -Raw
Check 'Update-OrbitVM passes --host-ips' ($deploy -match '--host-ips' -and $deploy -match 'OrbitHostIps\.ps1') $true
$boot = Get-Content -LiteralPath (Join-Path $root 'infra\vm\bootstrap.sh') -Raw
Check 'bootstrap.sh writes ORBIT_HOST_IPS' ($boot -match '--host-ips\)' -and $boot -match 'env_set ORBIT_HOST_IPS') $true
foreach ($f in 'infra\host\OrbitHostIps.ps1', 'infra\host\Update-OrbitVM.ps1', 'infra\tests\Test-OrbitHostIps.ps1') {
    $errs = $null; $tok = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path $root $f), [ref]$tok, [ref]$errs)
    Check "parses: $f" $errs.Count 0
    $bytes = [IO.File]::ReadAllBytes((Join-Path $root $f))
    Check "ASCII only: $f" (@($bytes | Where-Object { $_ -gt 127 }).Count) 0
}
if ($fail -gt 0) { Write-Host "$fail check(s) failed"; exit 1 }
Write-Host 'All checks passed'
