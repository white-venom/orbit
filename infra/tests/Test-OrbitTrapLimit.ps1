#Requires -Version 5.1
<#
.SYNOPSIS
    Test of the SNMP trap intake limits (infra/snmptraps/orbit-trap-limit.sh; docs/security-review.md C6) with the bash
    of Git for Windows and a fake Zabbix trap handler. No container, no network.

.DESCRIPTION
    Everything happens in a new folder in %TEMP% and is deleted afterwards (-Keep keeps it).
      - a normal trap reaches the handler and is counted (received, passed);
      - a trap over ORBIT_TRAP_MAX_BYTES is dropped and counted (size);
      - per-sender limit (snmpTrapAddress.0 first, else the transport address) and the total limit (rate);
      - a sender with odd characters can't reach outside the state folder;
      - snmptraps.log over ORBIT_TRAP_LOG_MAX_BYTES is moved to snmptraps.log.1 and the trap still passes;
      - a counter file with junk lines is read safely; a broken setting drops nothing and writes nothing;
      - snmptrapd.conf hands every trap to the limiter, and docker-compose mounts both files.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File infra\tests\Test-OrbitTrapLimit.ps1
#>
[CmdletBinding()]
param(
    [switch]$Keep,
    [string]$Bash   # default: Git for Windows' usr\bin\bash.exe or sh.exe (also bash; found next to git.exe)
)

$ErrorActionPreference = 'Stop'
$Infra = Split-Path -Parent $PSScriptRoot
$Script = Join-Path $Infra 'snmptraps\orbit-trap-limit.sh'
if (-not $Bash) {
    $git = Get-Command git.exe -ErrorAction SilentlyContinue
    if ($git) {
        $gitRoot = Split-Path -Parent (Split-Path -Parent $git.Source)
        $Bash = @('usr\bin\bash.exe', 'bin\bash.exe', 'usr\bin\sh.exe') | ForEach-Object { Join-Path $gitRoot $_ } | Where-Object { Test-Path $_ } | Select-Object -First 1
    }
}
if (-not $Bash -or -not (Test-Path $Bash)) { throw 'bash not found (pass -Bash <path to bash.exe>)' }

$Root = Join-Path $env:TEMP ('orbit-traplimit-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Path $Root | Out-Null
$script:Results = New-Object System.Collections.Generic.List[object]
$Utf8 = New-Object System.Text.UTF8Encoding($false)

function Add-Result([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:Results.Add([pscustomobject]@{ Ok = $Ok; Name = $Name; Detail = $Detail })
}
function P([string]$Path) { return $Path.Replace('\', '/') }
function Write-Lf([string]$Path, [string]$Text) { [IO.File]::WriteAllText($Path, $Text.Replace("`r`n", "`n"), $Utf8) }

$Traps = Join-Path $Root 'traps'; $State = Join-Path $Root 'state'
New-Item -ItemType Directory -Path $Traps | Out-Null
$Handler = Join-Path $Root 'handler.sh'
Write-Lf $Handler "cat >> '$(P (Join-Path $Traps 'snmptraps.log'))'`n"

function New-Env([hashtable]$Extra = @{}) {
    $e = @{ ORBIT_TRAP_DIR = (P $Traps); ORBIT_TRAP_HANDLER = (P $Handler); ORBIT_TRAP_STATE_DIR = (P $State)
            ORBIT_TRAP_MAX_BYTES = '400'; ORBIT_TRAP_RATE = '3'; ORBIT_TRAP_RATE_ALL = '5'; ORBIT_TRAP_LOG_MAX_BYTES = '100000' }
    foreach ($k in $Extra.Keys) { $e[$k] = $Extra[$k] }
    return $e
}

function Send-Trap([string]$Text, [hashtable]$Env) {
    $in = Join-Path $Root ('in-' + [guid]::NewGuid().ToString('N').Substring(0, 6) + '.txt')
    Write-Lf $in $Text
    $saved = @{}
    foreach ($k in $Env.Keys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k); [Environment]::SetEnvironmentVariable($k, $Env[$k]) }
    try {
        $prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'   # bash's stderr is output here, not an error
        try { $out = & $Bash -c "set +o posix; export PATH=/usr/bin:/bin:`$PATH; source '$(P $Script)' < '$(P $in)'" 2>&1 }
        finally { $ErrorActionPreference = $prev }
        return [pscustomobject]@{ Code = $LASTEXITCODE; Out = ($out | Out-String) }
    } finally {
        foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k]) }
        Remove-Item $in -Force
    }
}

function Get-Counts {
    # This UTC hour's file only (the script names it by UTC hour, whatever the PC's time zone).
    $f = Join-Path $Traps ('orbit-intake\traps-' + (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH') + '.txt')
    $c = @{ received = 0; passed = 0; size = 0; rate = 0; full = 0; file = (Test-Path $f) }
    if (Test-Path $f) {
        foreach ($line in (Get-Content $f)) { $p = $line -split ' '; $n = 0; if ($p.Count -eq 2 -and [int]::TryParse($p[1], [ref]$n)) { $c[$p[0]] = $n } else { $c['junk'] = $line } }
    }
    return $c
}
function Reset-Run { foreach ($d in @($State, (Join-Path $Traps 'orbit-intake'))) { if (Test-Path $d) { Remove-Item $d -Recurse -Force } }; Get-ChildItem $Traps -Filter 'snmptraps.log*' | Remove-Item -Force }
function New-TrapText([string]$Transport = '10.0.2.2', [string]$TrapAddress = '', [int]$Pad = 0) {
    $t = "<UNKNOWN>`nUDP: [$Transport]:40000->[172.18.0.5]:1162`nDISMAN-EVENT-MIB::sysUpTimeInstance 12345`nSNMPv2-MIB::snmpTrapOID.0 IF-MIB::linkDown`n"
    if ($TrapAddress) { $t += "SNMP-COMMUNITY-MIB::snmpTrapAddress.0 $TrapAddress`n" }
    if ($Pad -gt 0) { $t += "IF-MIB::ifDescr.1 " + ('x' * $Pad) + "`n" }
    return $t
}
function Wait-MinuteStart {
    # The limits count per clock minute: start a rate test early in a minute so it isn't split in two.
    if ((Get-Date).ToUniversalTime().Second -gt 45) { Start-Sleep -Seconds (61 - (Get-Date).ToUniversalTime().Second) }
}

try {
    # 1. A normal trap passes and is counted.
    Reset-Run
    $r = Send-Trap (New-TrapText) (New-Env)
    $log = Join-Path $Traps 'snmptraps.log'
    $c = Get-Counts
    Add-Result 'a normal trap reaches the handler, counted received + passed' ($r.Code -eq 0 -and (Test-Path $log) -and (Get-Content $log -Raw) -match 'linkDown' -and $c.received -eq 1 -and $c.passed -eq 1) "$($r.Out) $($c | ConvertTo-Json -Compress)"

    # 2. Too large: dropped, never written.
    $before = (Get-Item $log).Length
    $r = Send-Trap (New-TrapText -Pad 500) (New-Env)
    $c = Get-Counts
    Add-Result 'a trap over ORBIT_TRAP_MAX_BYTES is dropped and counted (size)' ($c.size -eq 1 -and $c.received -eq 2 -and (Get-Item $log).Length -eq $before) ($c | ConvertTo-Json -Compress)

    # 3. Rate per sender (snmpTrapAddress.0 first) and in total.
    Reset-Run; Wait-MinuteStart
    foreach ($i in 1..4) { [void](Send-Trap (New-TrapText -TrapAddress '192.168.5.1') (New-Env)) }
    $c = Get-Counts
    Add-Result 'per sender: 3 traps a minute pass, the 4th is dropped (rate); snmpTrapAddress.0 is the sender' ($c.passed -eq 3 -and $c.rate -eq 1) ($c | ConvertTo-Json -Compress)
    foreach ($i in 1..3) { [void](Send-Trap (New-TrapText -Transport '10.0.0.9') (New-Env)) }
    $c = Get-Counts
    # The total counts every try: 4 so far, so the other sender's first trap is the 5th (passes), the rest are over.
    Add-Result 'total: another sender gets what is left of the 5, then everything is dropped' ($c.passed -eq 4 -and $c.rate -eq 3) ($c | ConvertTo-Json -Compress)
    $names = @(Get-ChildItem $State | ForEach-Object Name)
    Add-Result 'the minute files are one per sender plus "all"' (@($names | Where-Object { $_ -match '-s-192\.168\.5\.1$' }).Count -eq 1 -and @($names | Where-Object { $_ -match '-all$' }).Count -eq 1) ($names -join ', ')

    # 4. A sender with odd characters stays inside the state folder.
    Reset-Run
    [void](Send-Trap (New-TrapText -TrapAddress '../../evil;rm -rf /$(id)') (New-Env))
    $outside = @(Get-ChildItem $Root -Recurse -File | Where-Object { $_.Name -match 'evil|id\)' })
    $names = @(Get-ChildItem $State | ForEach-Object Name)
    Add-Result 'a forged sender address keeps only address characters (no path, no command)' ($outside.Count -eq 0 -and @($names | Where-Object { $_ -notmatch '^\d+-(all|s-[0-9A-Fa-f.:]+|s-unknown)$' }).Count -eq 0) ($names -join ', ')

    # 5. A full snmptraps.log is moved aside; the trap still passes into a new file.
    Reset-Run
    Write-Lf $log ('old trap line' * 20)
    $r = Send-Trap (New-TrapText) (New-Env @{ ORBIT_TRAP_LOG_MAX_BYTES = '100' })
    $c = Get-Counts
    Add-Result 'snmptraps.log over its limit moves to snmptraps.log.1; the trap is written to a new file' ((Test-Path "$log.1") -and (Get-Content "$log.1" -Raw) -match 'old trap line' -and (Get-Content $log -Raw) -match 'linkDown' -and (Get-Content $log -Raw) -notmatch 'old trap' -and $c.passed -eq 1) ($c | ConvertTo-Json -Compress)

    # 6. Junk in a counter file is ignored; a broken setting stops without dropping-and-counting anything.
    Reset-Run
    $hour = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH')
    New-Item -ItemType Directory -Path (Join-Path $Traps 'orbit-intake') | Out-Null
    Write-Lf (Join-Path $Traps "orbit-intake\traps-$hour.txt") "received 5`npassed x`n`$(touch pwned) 3`nrate 99999999999999999999`nfull 2`n"
    [void](Send-Trap (New-TrapText) (New-Env))
    $c = Get-Counts
    Add-Result 'a counter file with junk lines: the good ones count on, the rest start at 0' ($c.received -eq 6 -and $c.passed -eq 1 -and $c.full -eq 2 -and $c.rate -eq 0 -and -not (Test-Path (Join-Path $Root 'pwned'))) ($c | ConvertTo-Json -Compress)
    Reset-Run
    $r = Send-Trap (New-TrapText) (New-Env @{ ORBIT_TRAP_RATE = '1;rm' })
    Add-Result 'a broken setting: nothing passed, nothing counted, exit 0' ($r.Code -eq 0 -and -not (Test-Path $log) -and -not (Test-Path (Join-Path $Traps 'orbit-intake'))) $r.Out

    # 7. Wiring: snmptrapd.conf and docker-compose.
    $conf = Get-Content (Join-Path $Infra 'snmptraps\snmptrapd.conf') -Raw
    $compose = Get-Content (Join-Path $Infra 'docker-compose.yml') -Raw
    $handlers = @([regex]::Matches($conf, '(?m)^traphandle\s.*$') | ForEach-Object Value)
    Add-Result 'snmptrapd.conf: the only trap handler is the limiter' ($handlers.Count -eq 1 -and $handlers[0] -match 'orbit-trap-limit\.sh') ($handlers -join ' | ')
    Add-Result 'docker-compose mounts snmptrapd.conf and the limiter read-only into zabbix-snmptraps' ($compose -match '\./snmptraps/snmptrapd\.conf:/etc/snmp/snmptrapd\.conf:ro' -and $compose -match '\./snmptraps/orbit-trap-limit\.sh:/etc/snmp/orbit-trap-limit\.sh:ro')
    $sh = [IO.File]::ReadAllText($Script)
    Add-Result 'the limiter has LF line endings (it runs in Linux)' (-not $sh.Contains("`r"))
} finally {
    if (-not $Keep) { Remove-Item $Root -Recurse -Force -ErrorAction SilentlyContinue }
}

$fail = @($script:Results | Where-Object { -not $_.Ok })
foreach ($r in $script:Results) { '{0}  {1}{2}' -f $(if ($r.Ok) { 'PASS' } else { 'FAIL' }), $r.Name, $(if (-not $r.Ok -and $r.Detail) { "`n      $($r.Detail)" } else { '' }) }
'{0}/{1} passed' -f ($script:Results.Count - $fail.Count), $script:Results.Count
if ($fail.Count) { exit 1 }
