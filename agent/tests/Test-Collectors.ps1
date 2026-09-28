# Test-Collectors.ps1 - plain PowerShell test runner (no Pester needed). Read-only.
# 1. Parses every .ps1 under agent\ with the PowerShell parser (syntax check).
# 2. Runs each collector the way Zabbix Agent 2 does (new powershell.exe -File), twice:
#    "cold" (first run, may compile C#) and "warm" (normal every-minute cost).
# 3. Checks that the output parses as JSON (or is a valid internet_state) with the required fields.
# All cache/idle files go to a temp folder (ORBIT_DATA_DIR), never to C:\ProgramData.
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File .\Test-Collectors.ps1 [-SkipSlow]

param([switch]$SkipParse)

$ErrorActionPreference = 'Stop'
$agentDir = Split-Path -Parent $PSScriptRoot
$colDir = Join-Path $agentDir 'collectors'
$testData = Join-Path $env:TEMP ('orbit-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$idleDir = Join-Path $testData 'idle'
New-Item -ItemType Directory -Path $idleDir -Force | Out-Null
$env:ORBIT_DATA_DIR = $testData

$failures = 0

# orbit.outside test targets: only a TEST-NET-1 address (never answers) and this PC itself.
# 135 (RPC endpoint mapper) always listens on Windows; port 1 is closed.
$outsideTargets = Join-Path $testData 'outside-targets-test.json'
[IO.File]::WriteAllText($outsideTargets, '[{"ip":"192.0.2.1","ports":[443]},{"ip":"127.0.0.1","ports":[135,1]}]')
$outsideExpect = @{ '192.0.2.1' = @{ ping = $false; ports = @{ 443 = $false } }; '127.0.0.1' = @{ ping = $true; ports = @{ 135 = $true; 1 = $false } } }
# orbit.linecheck test target: this PC only (a dead IP would take the full 5 x 1 s timeout).
$lineTargets = Join-Path $testData 'line-targets-test.json'
[IO.File]::WriteAllText($lineTargets, '["127.0.0.1"]')

# ---------- 1. parse check ----------
if (-not $SkipParse) {
    Write-Host "== Parse check =="
    foreach ($f in Get-ChildItem -LiteralPath $agentDir -Recurse -Filter *.ps1) {
        $tokens = $null; $errors = $null
        [void][System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tokens, [ref]$errors)
        $n = @($errors).Count
        if ($n -gt 0) { $failures++; Write-Host ("FAIL  {0}  ({1} errors: {2})" -f $f.FullName.Substring($agentDir.Length + 1), $n, $errors[0].Message) -ForegroundColor Red }
        else { Write-Host ("ok    {0}" -f $f.FullName.Substring($agentDir.Length + 1)) }
    }
}

# ---------- helpers ----------
function Invoke-Collector {
    param([string]$Script, [string[]]$ExtraArgs = @())
    $a = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $colDir $Script)) + $ExtraArgs
    $ErrorActionPreference = 'Continue'   # stderr from the child must not stop the runner
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $out = & powershell.exe @a 2>&1
    $sw.Stop()
    $text = (@($out | ForEach-Object { if ($_ -is [System.Management.Automation.ErrorRecord]) { "STDERR: $_" } else { [string]$_ } }) -join "`n")
    $stdout = (@($out | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | ForEach-Object { [string]$_ }) -join "`n")
    return [pscustomobject]@{ Text = $text; StdOut = $stdout; Ms = [int]$sw.ElapsedMilliseconds; Exit = $LASTEXITCODE }
}

function Test-Fields {
    param($Obj, [string[]]$Fields, [string]$Where)
    $missing = @()
    foreach ($f in $Fields) {
        $parts = $f -split '\.'
        $cur = $Obj
        foreach ($p in $parts) {
            if ($null -eq $cur -or -not $cur.PSObject.Properties[$p]) { $missing += "$Where$f"; $cur = $null; break }
            $cur = $cur.$p
        }
    }
    return $missing
}

$specs = @(
    @{ Key = 'orbit.inventory'; Script = 'inventory.ps1'; Kind = 'object'
       Fields = @('hostname','manufacturer','model','bios_serial','cpu','cpu_cores','ram_gb','disks','domain','workgroup','logged_in_user',
                  'chassis','chassis_types','os.name','os.version','os.build','os.install_date','os.last_boot_at','os.product_type',
                  'windows_activation.status','windows_activation.status_code','windows_activation.channel','windows_activation.partial_key'); ItemFields = @() }
    @{ Key = 'orbit.ips'; Script = 'ips.ps1'; Kind = 'array'; Fields = @(); ItemFields = @('interface','ip','prefix','mac','gateway','dhcp') }
    @{ Key = 'orbit.software'; Script = 'software.ps1'; Kind = 'array'; Fields = @(); ItemFields = @('name','version','publisher','installed_on') }
    @{ Key = 'orbit.ports'; Script = 'ports.ps1'; Kind = 'array'; Fields = @(); ItemFields = @('proto','port','address','process') }
    @{ Key = 'orbit.internet'; Script = 'internet.ps1'; Kind = 'state'; Fields = @(); ItemFields = @() }
    @{ Key = 'orbit.sessions'; Script = 'sessions.ps1'; Kind = 'array'; Args = @('-IdleDir', $idleDir, '-NoReuse'); Fields = @()
       ItemFields = @('session_id','username','state','client_name','client_ip','logon_at','idle_seconds','processes') }
    # -NoReuse: measure every run (normally a result younger than 10 s is reused).
    @{ Key = 'orbit.users'; Script = 'sessions.ps1'; Kind = 'users'; Args = @('-IdleDir', $idleDir, '-Users', '-NoReuse')
       Fields = @('v','collected_at','cpu_count','mem_total_mb','gpu','cpu_window_s','cpu_note','users')
       ItemFields = @('session_id','username','domain','state','client_name','client_ip','logon_at','idle_seconds','cpu_pct','mem_mb',
                      'process_count','disk_read_bps','disk_write_bps','gpu_pct','connections','top_apps','processes') }
    @{ Key = 'orbit.idle'; Script = 'idle.ps1'; Kind = 'array'; Args = @('-IdleDir', $idleDir); Fields = @(); ItemFields = @('user','last_input_at','session_id') }
    @{ Key = 'orbit.security'; Script = 'security.ps1'; Kind = 'object'; Fields = @('antivirus','windows_update'); ItemFields = @() }
    # The Security log needs admin/SYSTEM: as a normal user the expected result is [] plus a stderr note.
    @{ Key = 'orbit.logons'; Script = 'logons.ps1'; Kind = 'array'; Fields = @(); AdminOnly = $true
       ItemFields = @('at','event','user','domain','logon_type','source_ip','source_host','logon_id') }
    # No targets file (ORBIT_DATA_DIR is the temp folder): expected {"targets":[]} with no network traffic.
    @{ Key = 'orbit.outside'; Script = 'outside.ps1'; Kind = 'outside'; Fields = @('checked_at','source_public_ip','targets'); ItemFields = @()
       ExpectEmpty = $true }
    # Temp targets file; -SkipPublicIp so only the one sample run below does the public-IP lookup.
    @{ Key = 'orbit.outside (test targets)'; Script = 'outside.ps1'; Kind = 'outside'; Args = @('-TargetsFile', $outsideTargets, '-SkipPublicIp')
       Fields = @('checked_at','source_public_ip','targets'); ItemFields = @('ip','ping_ok','ping_ms','ports') }
    # Exchange-line fallback: no targets file -> {"targets":[]}; with the loopback target -> one row.
    @{ Key = 'orbit.linecheck'; Script = 'linecheck.ps1'; Kind = 'object'; Fields = @('checked_at','targets'); ItemFields = @() }
    @{ Key = 'orbit.linecheck (test target)'; Script = 'linecheck.ps1'; Kind = 'object'; Args = @('-TargetsFile', $lineTargets)
       Fields = @('checked_at','targets'); ItemFields = @() }
)
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

# ---------- 2. session helper, one pass into the temp idle folder ----------
Write-Host "`n== Session helper (-Once, temp folder) =="
$sw = [Diagnostics.Stopwatch]::StartNew()
& powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $agentDir 'helper\OrbitSessionHelper.ps1') -Once -OutputDir $idleDir
$sw.Stop()
$hf = @(Get-ChildItem -LiteralPath $idleDir -Filter *.json)
if ($hf.Count -ge 1) {
    $h = [IO.File]::ReadAllText($hf[0].FullName) | ConvertFrom-Json
    Write-Host ("ok    helper wrote {0} in {1} ms: user={2} session={3} idle={4}s windows={5}" -f $hf[0].Name, $sw.ElapsedMilliseconds, $h.user, $h.session_id, $h.idle_seconds, @($h.windows).Count)
} else { $failures++; Write-Host "FAIL  helper wrote no file" -ForegroundColor Red }

# ---------- 3. collectors ----------
Write-Host "`n== Collectors =="
$rows = New-Object System.Collections.ArrayList
foreach ($s in $specs) {
    $extra = @(); if ($s.ContainsKey('Args')) { $extra = $s.Args }
    $cold = Invoke-Collector -Script $s.Script -ExtraArgs $extra
    $warm = Invoke-Collector -Script $s.Script -ExtraArgs $extra
    $problems = @()
    $summary = ''
    $text = $warm.Text
    $expectedEmpty = ($s.ContainsKey('AdminOnly') -and -not $isAdmin -and $text -match 'STDERR:' -and $warm.StdOut -eq '[]')
    if ($expectedEmpty) { $text = $warm.StdOut }
    elseif ($text -match 'STDERR:') { $problems += 'stderr output' }
    if ($s.Kind -eq 'state') {
        if (@('internet_ok', 'lan_only', 'offline') -notcontains $text) { $problems += "bad value '$text'" } else { $summary = $text }
    } else {
        $obj = $null
        try { $obj = ConvertFrom-Json -InputObject $text } catch { $problems += "not JSON: $($_.Exception.Message)" }
        if ($problems.Count -eq 0) {
            if ($s.Kind -eq 'array') {
                if (-not $text.StartsWith('[')) { $problems += 'expected a JSON array' }
                $items = @($obj)
                $i = 0
                foreach ($it in $items) { $problems += Test-Fields $it $s.ItemFields "[$i]."; $i++ }
                $summary = "{0} items" -f $items.Count
                if ($expectedEmpty) { $summary = '0 items (expected: not admin)' }
            } elseif ($s.Kind -eq 'users') {
                $problems += Test-Fields $obj $s.Fields ''
                if ([int]$obj.cpu_count -lt 1 -or [int]$obj.mem_total_mb -lt 1) { $problems += 'machine totals missing' }
                $us = @(); if ($obj.PSObject.Properties['users']) { $us = @($obj.users) }
                $i = 0
                foreach ($u in $us) {
                    $problems += Test-Fields $u $s.ItemFields "users[$i]."
                    if (@('active', 'idle', 'disconnected') -notcontains [string]$u.state) { $problems += "users[$i].state '$($u.state)'" }
                    if (@($u.top_apps).Count -gt 8) { $problems += "users[$i].top_apps has more than 8" }
                    foreach ($a in @($u.top_apps)) { $problems += Test-Fields $a @('name', 'count', 'cpu_pct', 'mem_mb') "users[$i].top_apps." }
                    $i++
                }
                if ($text.Length -gt 60000) { $problems += "output $($text.Length) bytes > 60000" }
                # The warm run comes seconds after the cold one (no usable previous sample): the short in-run sample
                # must still give the test user's own session a CPU value (other users' processes need SYSTEM).
                $me = @($us | Where-Object { [string]$_.username -ieq $env:USERNAME -and [string]$_.state -ne 'disconnected' })
                if ($me.Count -gt 0 -and $null -eq $me[0].cpu_pct) { $problems += "no CPU value for $env:USERNAME (cpu_note: $($obj.cpu_note))" }
                if ($us.Count -gt 0 -and -not ([double]$obj.cpu_window_s -gt 0)) { $problems += 'cpu_window_s missing' }
                $summary = '{0} users, {1} CPUs, {2} MB RAM, gpu={3}, CPU over {4} s' -f $us.Count, $obj.cpu_count, $obj.mem_total_mb, $obj.gpu, $obj.cpu_window_s
            } elseif ($s.Kind -eq 'outside') {
                $problems += Test-Fields $obj $s.Fields ''
                $tg = @(); if ($obj.PSObject.Properties['targets']) { $tg = @($obj.targets) }
                if ($s.ContainsKey('ExpectEmpty')) {
                    if ($tg.Count -ne 0) { $problems += "expected no targets, got $($tg.Count)" }
                    $summary = '0 targets (expected: no targets file)'
                } else {
                    $i = 0
                    foreach ($t in $tg) {
                        $problems += Test-Fields $t $s.ItemFields "targets[$i]."
                        foreach ($p in @($t.ports)) { $problems += Test-Fields $p @('port', 'open') "targets[$i].ports." }
                        $exp = $outsideExpect[[string]$t.ip]
                        if (-not $exp) { $problems += "unexpected target $($t.ip)" }
                        else {
                            if ([bool]$t.ping_ok -ne $exp.ping) { $problems += "$($t.ip) ping_ok=$($t.ping_ok), expected $($exp.ping)" }
                            foreach ($p in @($t.ports)) {
                                if ($exp.ports.ContainsKey([int]$p.port) -and [bool]$p.open -ne $exp.ports[[int]$p.port]) { $problems += "$($t.ip):$($p.port) open=$($p.open), expected $($exp.ports[[int]$p.port])" }
                            }
                        }
                        $i++
                    }
                    if ($tg.Count -ne $outsideExpect.Count) { $problems += "expected $($outsideExpect.Count) targets, got $($tg.Count)" }
                    $summary = '{0} targets' -f $tg.Count
                }
            } else {
                $problems += Test-Fields $obj $s.Fields ''
                if ($s.Key -eq 'orbit.inventory' -and $obj.PSObject.Properties['chassis']) {
                    # Feeds the Pending-page type guess (backend app/type_guess.py).
                    if (@('rack', 'server', 'desktop', 'laptop', 'vm', 'other', 'unknown') -notcontains [string]$obj.chassis) { $problems += "bad chassis '$($obj.chassis)'" }
                    $summary = 'chassis={0} ({1}), os={2}' -f $obj.chassis, (@($obj.chassis_types) -join ','), $obj.os.product_type
                }
                if ($s.Key -eq 'orbit.inventory' -and $obj.PSObject.Properties['windows_activation']) {
                    # Windows activation (backend map_windows_activation): only the 5-character partial key, never a full key.
                    $wa = $obj.windows_activation
                    if (@('licensed', 'unlicensed', 'grace', 'notification', 'unknown') -notcontains [string]$wa.status) { $problems += "bad windows_activation.status '$($wa.status)'" }
                    if ($null -ne $wa.partial_key -and [string]$wa.partial_key -notmatch '^[A-Z0-9]{5}$') { $problems += 'windows_activation.partial_key is not 5 characters' }
                    if ($text -match '[A-Z0-9]{5}(-[A-Z0-9]{5}){4}') { $problems += 'output contains a full product key' }
                    $summary += ', activation={0} ({1})' -f $wa.status, $wa.channel
                }
            }
        }
    }
    if ($warm.Ms -gt 3000) { $problems += "slow: $($warm.Ms) ms" }
    $ok = ($problems.Count -eq 0)
    if (-not $ok) { $failures++ }
    [void]$rows.Add([pscustomobject]@{ Key = $s.Key; Result = $(if ($ok) { 'ok' } else { 'FAIL' }); ColdMs = $cold.Ms; WarmMs = $warm.Ms; Bytes = $text.Length; Summary = $summary; Problems = ($problems | Select-Object -First 3) -join '; ' })
}
$rows | Format-Table -AutoSize | Out-String -Width 220 | Write-Host

# Short samples for the report (first 300 chars).
Write-Host "== Output samples =="
foreach ($s in $specs) {
    $extra = @(); if ($s.ContainsKey('Args')) { $extra = $s.Args }
    $r = Invoke-Collector -Script $s.Script -ExtraArgs $extra
    $t = $r.Text; if ($t.Length -gt 300) { $t = $t.Substring(0, 300) + '...' }
    Write-Host ("{0}: {1}" -f $s.Key, $t)
}
# orbit.sessions reuses a fresh orbit.users result (RDP servers poll both keys every minute).
$u = Invoke-Collector -Script 'sessions.ps1' -ExtraArgs @('-IdleDir', $idleDir, '-Users')
$r = Invoke-Collector -Script 'sessions.ps1' -ExtraArgs @('-IdleDir', $idleDir)
try {
    $uo = ConvertFrom-Json -InputObject $u.StdOut
    $ro = @((ConvertFrom-Json -InputObject $r.StdOut) | ForEach-Object { $_ })   # PS 5.1 returns a JSON array as one object
    if (-not $r.StdOut.StartsWith('[')) { throw 'orbit.sessions is not a JSON array' }
    if ($ro.Count -ne @($uo.users).Count) { throw "orbit.sessions has $($ro.Count) sessions, orbit.users $(@($uo.users).Count)" }
    Write-Host ("orbit.sessions reusing orbit.users: ok ({0} sessions, {1} ms)" -f $ro.Count, $r.Ms)
} catch { $failures++; Write-Host "FAIL  orbit.sessions reuse: $($_.Exception.Message)" -ForegroundColor Red }
$d = Invoke-Collector -Script 'internet.ps1' -ExtraArgs @('-Detail')
Write-Host ("orbit.internet.detail: {0} ({1} ms)" -f $d.Text, $d.Ms)
# The one run with the best-effort public-IP lookup (https://api.ipify.org); null is fine when it is unreachable.
$o = Invoke-Collector -Script 'outside.ps1' -ExtraArgs @('-TargetsFile', $outsideTargets)
Write-Host ("orbit.outside (with public IP lookup): {0} ({1} ms)" -f $o.Text, $o.Ms)
try { if ($null -eq (ConvertFrom-Json -InputObject $o.Text).targets) { throw 'no targets field' } }
catch { $failures++; Write-Host "FAIL  orbit.outside with public IP lookup: $($_.Exception.Message)" -ForegroundColor Red }

try { Remove-Item -LiteralPath $testData -Recurse -Force } catch { }
Write-Host ("`nResult: {0}" -f $(if ($failures -eq 0) { 'ALL OK' } else { "$failures failure(s)" }))
exit $failures
