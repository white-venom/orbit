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
                  'windows_activation.status','windows_activation.status_code','windows_activation.channel','windows_activation.partial_key',
                  'monitors','peripherals.keyboards','peripherals.mice','printers','network_link.kind','network_link.wifi',
                  'mesh_agent.service','mesh_agent.exe','mesh_agent.server_host','mesh_agent.reachable','mesh_agent.defender_log'); ItemFields = @() }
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
    @{ Key = 'orbit.security'; Script = 'security.ps1'; Kind = 'object'; ItemFields = @()
       Fields = @('antivirus','windows_update','bitlocker.volumes','bitlocker.system_drive','local_admins','screen_lock.enabled','screen_lock.timeout_seconds',
                  'screen_lock.source','firewall.domain','firewall.private','firewall.public') }
    # Agent 0.2.4. The session helper's file from step 2 is in the temp idle folder.
    @{ Key = 'orbit.activity'; Script = 'activity.ps1'; Kind = 'object'; Args = @('-IdleDir', $idleDir); Fields = @('day','users','collected_at'); ItemFields = @() }
    # Normal user: the System / Application / Partition logs are readable, so real events may come back (first run: 30 days).
    @{ Key = 'orbit.events'; Script = 'events.ps1'; Kind = 'object'; Fields = @('events','collected_at','sources'); ItemFields = @() }
    # Agent 0.2.4: the IPv4 neighbour (ARP) table of the LAN cards (network discovery behind the VM's NAT); native API
    # first, then the arp.exe fallback, which must give the same entries.
    @{ Key = 'orbit.neighbors'; Script = 'neighbors.ps1'; Kind = 'object'; Fields = @('collected_at','source','neighbors'); ItemFields = @() }
    @{ Key = 'orbit.neighbors (arp -a fallback)'; Script = 'neighbors.ps1'; Kind = 'object'; Args = @('-ForceArp'); Fields = @('collected_at','source','neighbors'); ItemFields = @() }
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
    # Agent 0.3.0: restrictions, read-only. No policy state in the temp folder: every setting "off" with the value this PC
    # has now (the real HKLM is only read). The engine itself is tested by Test-Policy.ps1.
    @{ Key = 'orbit.policy'; Script = 'policy.ps1'; Kind = 'object'; ItemFields = @()
       Fields = @('v','agent','edition','policy_version','fetched_at','applied_at','paused','settings','unlocks','usb_devices','blocked','errors') }
    # Wake readiness (read-only): the wired card's wake settings, sleep states, Fast Startup. Test-Power.ps1 has the details.
    @{ Key = 'orbit.power'; Script = 'power.ps1'; Kind = 'object'; ItemFields = @()
       Fields = @('v','link','wired_present','nic','wol','wake_armed','magic_only','sleep.s3','sleep.s0_low_power_idle','sleep.hibernate','fast_startup','last_sleep','last_wake','errors') }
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
# Agent 0.2.4: the same pass keeps today's work hours / app usage in <session>-<user SID>.activity. A second pass a
# few seconds later must continue the same file and add the time in between (active or pending idle).
$af = @(Get-ChildItem -LiteralPath $idleDir -Filter *.activity)
if ($af.Count -eq 1) {
    $a1 = [IO.File]::ReadAllText($af[0].FullName) | ConvertFrom-Json
    Start-Sleep -Seconds 2
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $agentDir 'helper\OrbitSessionHelper.ps1') -Once -OutputDir $idleDir
    $a2 = [IO.File]::ReadAllText($af[0].FullName) | ConvertFrom-Json
    $added = ([int]$a2.active_seconds + [int]$a2.pending_idle_seconds) - ([int]$a1.active_seconds + [int]$a1.pending_idle_seconds)
    $mySid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $jsonFiles = @(Get-ChildItem -LiteralPath $idleDir -Filter *.json).Count
    if ($a2.user_sid -ne $mySid -or $af[0].Name -ne ('{0}-{1}.activity' -f $a2.session_id, $mySid)) { $failures++; Write-Host "FAIL  activity file name / user_sid" -ForegroundColor Red }
    elseif ($added -lt 1 -or $added -gt 30) { $failures++; Write-Host "FAIL  second helper pass added $added s (expected the few seconds in between)" -ForegroundColor Red }
    elseif ($jsonFiles -ne 1) { $failures++; Write-Host "FAIL  the second pass made a new idle file instead of replacing it ($jsonFiles .json files)" -ForegroundColor Red }
    else { Write-Host ("ok    activity file continued: +{0} s (active {1} s, apps: {2})" -f $added, $a2.active_seconds, ((@($a2.apps) | ForEach-Object { $_.app }) -join ', ')) }
} else { $failures++; Write-Host "FAIL  helper wrote $($af.Count) activity files (expected 1)" -ForegroundColor Red }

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
                if ($s.Key -eq 'orbit.inventory' -and $obj.PSObject.Properties['network_link']) {
                    # Agent 0.2.4: monitors, keyboards / mice, printers, cable or Wi-Fi (shapes in docs/api-contract.md).
                    if (@('ethernet', 'wifi', 'both', 'none') -notcontains [string]$obj.network_link.kind) { $problems += "bad network_link.kind '$($obj.network_link.kind)'" }
                    foreach ($m in @($obj.monitors)) { $problems += Test-Fields $m @('manufacturer', 'model', 'serial', 'year') 'monitors.' }
                    foreach ($p in @($obj.printers)) { $problems += Test-Fields $p @('name', 'driver', 'port', 'network', 'default', 'shared') 'printers.' }
                    if ($text -match '(?i)"(password|key_material|profile)"') { $problems += 'output contains Wi-Fi profile or key data' }
                    $summary += ', link={0}, {1} monitors, {2} keyboards, {3} mice, {4} printers' -f $obj.network_link.kind, @($obj.monitors).Count,
                        @($obj.peripherals.keyboards).Count, @($obj.peripherals.mice).Count, @($obj.printers).Count
                }
                if ($s.Key -eq 'orbit.security') {
                    if (@('on', 'off', 'unknown') -notcontains [string]$obj.bitlocker.system_drive) { $problems += "bad bitlocker.system_drive '$($obj.bitlocker.system_drive)'" }
                    if (@('policy', 'user', 'none', 'unknown') -notcontains [string]$obj.screen_lock.source) { $problems += "bad screen_lock.source '$($obj.screen_lock.source)'" }
                    foreach ($a in @($obj.local_admins)) {
                        if ($null -eq $a) { continue }
                        $problems += Test-Fields $a @('name', 'kind', 'source') 'local_admins.'
                        if (@('user', 'group') -notcontains [string]$a.kind) { $problems += "bad local_admins.kind '$($a.kind)'" }
                        if (@('local', 'domain', 'azure', 'unknown') -notcontains [string]$a.source) { $problems += "bad local_admins.source '$($a.source)'" }
                    }
                    $summary = 'bitlocker={0}{1}, {2} admins, screen lock={3} ({4}), firewall d/p/p={5}/{6}/{7}' -f $obj.bitlocker.system_drive,
                        $(if ($obj.bitlocker.reason) { " ($($obj.bitlocker.reason))" } else { '' }), @($obj.local_admins).Count, $obj.screen_lock.enabled,
                        $obj.screen_lock.source, $obj.firewall.domain, $obj.firewall.private, $obj.firewall.public
                }
                if ($s.Key -eq 'orbit.activity') {
                    if ([string]$obj.day -notmatch '^\d{4}-\d{2}-\d{2}$') { $problems += "bad day '$($obj.day)'" }
                    foreach ($u in @($obj.users)) {
                        $problems += Test-Fields $u @('username', 'first_active_at', 'last_active_at', 'active_seconds', 'idle_seconds', 'apps') 'users.'
                        foreach ($a in @($u.apps)) { $problems += Test-Fields $a @('app', 'title', 'seconds') 'users.apps.' }
                    }
                    $summary = 'day={0}, {1} users' -f $obj.day, @($obj.users).Count
                }
                if ($s.Key -eq 'orbit.events') {
                    $kinds = @{}
                    foreach ($e in @($obj.events)) {
                        $problems += Test-Fields $e @('kind', 'at', 'title', 'detail', 'key') 'events.'
                        if (@('usb_connected', 'bsod', 'app_crash', 'app_hang') -notcontains [string]$e.kind) { $problems += "bad event kind '$($e.kind)'" }
                        if ([string]$e.key -notmatch '^[a-z_]+:[0-9a-f]{20}$') { $problems += "bad event key '$($e.key)'" }
                        $kinds[[string]$e.kind] = 1 + [int]$kinds[[string]$e.kind]
                    }
                    if (@($obj.events).Count -gt 200) { $problems += 'more than 200 events in one run' }
                    $summary = '{0} events ({1}); sources {2}' -f @($obj.events).Count, (($kinds.Keys | Sort-Object | ForEach-Object { "$_ $($kinds[$_])" }) -join ', '),
                        (($obj.sources.PSObject.Properties | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join ' ')
                }
                if ($s.Key -like 'orbit.neighbors*') {
                    $ownIps = @([System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() | ForEach-Object { $_.GetIPProperties().UnicastAddresses } | ForEach-Object { $_.Address.ToString() })
                    $wantSource = if ($s.Key -like '*fallback*') { 'arp' } else { 'api' }
                    if ([string]$obj.source -ne $wantSource) { $problems += "source '$($obj.source)', expected '$wantSource'" }
                    $ns = @($obj.neighbors)
                    foreach ($n in $ns) {
                        $problems += Test-Fields $n @('ip', 'mac', 'state', 'interface') 'neighbors.'
                        if (@('reachable', 'stale', 'permanent') -notcontains [string]$n.state) { $problems += "bad state '$($n.state)'" }
                        if ([string]$n.mac -notmatch '^[0-9A-F]{2}(:[0-9A-F]{2}){5}$' -or [string]$n.mac -eq '00:00:00:00:00:00') { $problems += "bad mac '$($n.mac)'" }
                        elseif (([Convert]::ToInt32(([string]$n.mac).Substring(0, 2), 16) -band 1) -ne 0) { $problems += "multicast mac $($n.mac)" }
                        $first = [int](([string]$n.ip).Split('.')[0])
                        if ($first -ge 224 -or ([string]$n.ip).StartsWith('169.254.') -or $ownIps -contains [string]$n.ip) { $problems += "address $($n.ip) must be skipped" }
                    }
                    if ($ns.Count -gt 1024) { $problems += "more than 1024 neighbours" }
                    # The collector itself must stay fast (the item runs every 15 min on every PC): < 0.5 s plus powershell.exe start-up.
                    if ($warm.Ms -gt 1500) { $problems += "slow for this item: $($warm.Ms) ms" }
                    $summary = '{0} neighbours ({1} reachable, {2} stale, {3} permanent) on {4}' -f $ns.Count, @($ns | Where-Object { $_.state -eq 'reachable' }).Count,
                        @($ns | Where-Object { $_.state -eq 'stale' }).Count, @($ns | Where-Object { $_.state -eq 'permanent' }).Count, ((@($ns | ForEach-Object { $_.interface }) | Sort-Object -Unique) -join ', ')
                }
                if ($s.Key -eq 'orbit.policy') {
                    # Contract section 3: all 18 settings (15 + websites + clipboard_log + hotspot), each with mode / required / actual / state / detail; no policy here.
                    $set = @($obj.settings.PSObject.Properties)
                    if ($set.Count -ne 18) { $problems += "$($set.Count) settings, expected 18" }
                    foreach ($p in $set) {
                        $problems += Test-Fields $p.Value @('mode', 'required', 'actual', 'state', 'detail') "settings.$($p.Name)."
                        if ([string]$p.Value.state -ne 'off' -or [string]$p.Value.mode -ne 'off') { $problems += "settings.$($p.Name): $($p.Value.mode)/$($p.Value.state), expected off without a policy" }
                    }
                    foreach ($u in @($obj.usb_devices)) { $problems += Test-Fields $u @('name', 'class', 'storage', 'vid_pid') 'usb_devices.' }
                    if ([string]$obj.policy_version -ne '' -or @($obj.blocked).Count -ne 0) { $problems += 'expected no policy and nothing blocked' }
                    if ($text.Length -gt 60000) { $problems += "output $($text.Length) bytes > 60000" }
                    $summary = '{0} settings (all off), edition {1}, {2} USB devices, actual: usb={3} downloads={4} screen_lock={5}' -f $set.Count, $obj.edition, @($obj.usb_devices).Count,
                        $obj.settings.usb_storage.actual, $obj.settings.downloads.actual, $obj.settings.screen_lock.actual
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
# orbit.activity: all of a user's sessions of today are added up; yesterday's file and a file that names another
# user (but is owned by this test account) are left out.
$actDir = Join-Path $testData 'activity-merge'
New-Item -ItemType Directory -Path $actDir -Force | Out-Null
$mySid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$myName = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$todayIst = [datetime]::UtcNow.AddMinutes(330).ToString('yyyy-MM-dd')
$yesterdayIst = [datetime]::UtcNow.AddMinutes(330).AddDays(-1).ToString('yyyy-MM-dd')
function Write-ActivityFile([string]$Name, [hashtable]$Doc) { [IO.File]::WriteAllText((Join-Path $actDir $Name), (ConvertTo-Json -InputObject $Doc -Depth 5 -Compress)) }
Write-ActivityFile "3-$mySid.activity" @{ v = 1; user = $myName; user_sid = $mySid; session_id = 3; day = $todayIst; first_active_at = "$($todayIst)T03:40:00Z"
    last_active_at = "$($todayIst)T06:00:00Z"; active_seconds = 3600; idle_seconds = 600
    apps = @(@{ app = 'excel'; title = 'Microsoft Excel'; seconds = 2000 }, @{ app = 'chrome'; title = 'Google Chrome'; seconds = 1000 }) }
Write-ActivityFile "5-$mySid.activity" @{ v = 1; user = $myName; user_sid = $mySid; session_id = 5; day = $todayIst; first_active_at = "$($todayIst)T03:30:00Z"
    last_active_at = "$($todayIst)T07:00:00Z"; active_seconds = 1200; idle_seconds = 300; apps = @(@{ app = 'EXCEL'; title = 'Microsoft Excel'; seconds = 500 }) }
Write-ActivityFile "6-$mySid.activity" @{ v = 1; user = $myName; user_sid = $mySid; session_id = 6; day = $yesterdayIst; active_seconds = 9999; idle_seconds = 1; apps = @() }
Write-ActivityFile '7-S-1-5-21-1-2-3-1001.activity' @{ v = 1; user = 'OTHER\mallory'; user_sid = 'S-1-5-21-1-2-3-1001'; session_id = 7; day = $todayIst; active_seconds = 50000; idle_seconds = 1; apps = @() }
$m = Invoke-Collector -Script 'activity.ps1' -ExtraArgs @('-IdleDir', $actDir)
try {
    $mo = ConvertFrom-Json -InputObject $m.StdOut
    $mu = @($mo.users)
    $excel = @($mu[0].apps | Where-Object { $_.app -eq 'excel' })
    if ($mu.Count -ne 1) { throw "expected 1 user, got $($mu.Count) (a file naming another user must be ignored)" }
    if ([int]$mu[0].active_seconds -ne 4800 -or [int]$mu[0].idle_seconds -ne 900) { throw "active/idle $($mu[0].active_seconds)/$($mu[0].idle_seconds), expected 4800/900" }
    if ([string]$mu[0].first_active_at -ne "$($todayIst)T03:30:00Z" -or [string]$mu[0].last_active_at -ne "$($todayIst)T07:00:00Z") { throw 'first / last activity not merged' }
    if ($excel.Count -ne 1 -or [int]$excel[0].seconds -ne 2500) { throw 'excel seconds not added up across sessions' }
    Write-Host ("orbit.activity merge: ok (2 sessions, other user's and yesterday's files ignored, {0} ms)" -f $m.Ms)
} catch { $failures++; Write-Host "FAIL  orbit.activity merge: $($_.Exception.Message) :: $($m.Text)" -ForegroundColor Red }
# orbit.activity trust (security review B4): the user comes from the SID in the file name, checked against the file's
# owner and user_sid; the "user" field is never shown. A file naming a colleague is counted under its owner's real
# name; a file whose name SID is not its owner, whose user_sid differs from its name, or with another name is skipped.
$spoofDir = Join-Path $testData 'activity-spoof'
New-Item -ItemType Directory -Path $spoofDir -Force | Out-Null
$myParts = $myName -split '\\', 2
function Write-SpoofFile([string]$Name, [hashtable]$Doc) { [IO.File]::WriteAllText((Join-Path $spoofDir $Name), (ConvertTo-Json -InputObject $Doc -Depth 5 -Compress)) }
Write-SpoofFile "4-$mySid.activity" @{ v = 1; user = 'OTHER\bob'; user_sid = $mySid; session_id = 4; day = $todayIst; active_seconds = 700; idle_seconds = 60
    apps = @(@{ app = 'utorrent'; title = 'uTorrent'; seconds = 300 }) }
Write-SpoofFile '8-S-1-5-21-1-2-3-1001.activity' @{ v = 1; user = $myName; user_sid = 'S-1-5-21-1-2-3-1001'; session_id = 8; day = $todayIst; active_seconds = 900; idle_seconds = 1; apps = @() }
Write-SpoofFile "9-$mySid.activity" @{ v = 1; user = 'OTHER\mallory'; user_sid = 'S-1-5-21-1-2-3-1001'; session_id = 9; day = $todayIst; active_seconds = 800; idle_seconds = 1; apps = @() }
Write-SpoofFile 'notes.activity' @{ v = 1; user = $myName; user_sid = $mySid; session_id = 10; day = $todayIst; active_seconds = 600; idle_seconds = 1; apps = @() }
$m = Invoke-Collector -Script 'activity.ps1' -ExtraArgs @('-IdleDir', $spoofDir)
try {
    $mu = @((ConvertFrom-Json -InputObject $m.StdOut).users)
    if ($mu.Count -ne 1) { throw "expected 1 user, got $($mu.Count)" }
    if ([string]$mu[0].username -ne $myParts[-1] -or [string]$mu[0].domain -ne $myParts[0]) { throw "shown as $($mu[0].domain)\$($mu[0].username), expected the owner $myName" }
    if ([int]$mu[0].active_seconds -ne 700) { throw "active $($mu[0].active_seconds), expected 700 (only the owner's own file)" }
    if (@($mu[0].apps | Where-Object { $_.app -eq 'utorrent' -and [int]$_.seconds -eq 300 }).Count -ne 1) { throw 'the owner''s apps are missing' }
    if ($m.StdOut -match 'bob|mallory') { throw 'a user name from inside a file was shown' }
    Write-Host ("orbit.activity trust: ok (a file naming 'bob' shown as its owner {0}; wrong-owner, wrong-SID and wrongly named files skipped, {1} ms)" -f $myName, $m.Ms)
} catch { $failures++; Write-Host "FAIL  orbit.activity trust: $($_.Exception.Message) :: $($m.Text)" -ForegroundColor Red }
# Without the owner check (tests only) the wrong-owner file is read, but still under its SID (no such account here),
# never under the name written in it.
$m = Invoke-Collector -Script 'activity.ps1' -ExtraArgs @('-IdleDir', $spoofDir, '-SkipOwnerCheck')
try {
    $mu = @((ConvertFrom-Json -InputObject $m.StdOut).users)
    $other = @($mu | Where-Object { [string]$_.username -eq 'S-1-5-21-1-2-3-1001' })
    if ($mu.Count -ne 2 -or $other.Count -ne 1 -or [int]$other[0].active_seconds -ne 900 -or $null -ne $other[0].domain) { throw "unexpected users: $(@($mu | ForEach-Object { "$($_.domain)\$($_.username)=$($_.active_seconds)" }) -join ', ')" }
    Write-Host ("orbit.activity SID fallback: ok (an account Windows can't resolve is shown by its SID, {0} ms)" -f $m.Ms)
} catch { $failures++; Write-Host "FAIL  orbit.activity SID fallback: $($_.Exception.Message) :: $($m.Text)" -ForegroundColor Red }

# Helper files (sessions.ps1, security review B4): a file counts only for a session of its own user. This test
# account's file for its own session gives that session's foreground app; its file that claims another user's
# session (fresher than anything else there) must not change that session.
$trustDir = Join-Path $testData 'helper-trust'
New-Item -ItemType Directory -Path $trustDir -Force | Out-Null
$mySession = [Diagnostics.Process]::GetCurrentProcess().SessionId
$nowIso = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
function Write-HelperFile([int]$Session, [string]$App) {
    $doc = [ordered]@{ user = $myName; session_id = $Session; last_input_at = $nowIso; idle_seconds = 0; helper_pid = 0
        foreground = [ordered]@{ pid = 0; name = $App; title = $App }; windows = @(); written_at = $nowIso
        screens = @([ordered]@{ w = 1920; h = 1080; primary = $true }, [ordered]@{ w = 2560; h = 1440; primary = $false }) }
    [IO.File]::WriteAllText((Join-Path $trustDir ('{0}.json' -f $Session)), (ConvertTo-Json -InputObject $doc -Depth 4 -Compress))
}
$before = Invoke-Collector -Script 'sessions.ps1' -ExtraArgs @('-IdleDir', $trustDir, '-Users', '-NoReuse')
try {
    $others = @(@((ConvertFrom-Json -InputObject $before.StdOut).users) | Where-Object { [string]$_.username -ine $myParts[-1] })
    Write-HelperFile $mySession 'orbit-own-test'
    foreach ($o in $others) { Write-HelperFile ([int]$o.session_id) 'orbit-spoof-test' }
    $after = Invoke-Collector -Script 'sessions.ps1' -ExtraArgs @('-IdleDir', $trustDir, '-Users', '-NoReuse')
    $us = @((ConvertFrom-Json -InputObject $after.StdOut).users)
    $mine = @($us | Where-Object { [int]$_.session_id -eq $mySession })
    if ($mine.Count -eq 1 -and ($null -eq $mine[0].foreground -or [string]$mine[0].foreground.name -ne 'orbit-own-test')) { throw 'the own session lost its helper data' }
    # Agent 0.3.0: the helper's screens ([{w,h,primary}]) reach the session entry (the 2 screens written above).
    if ($mine.Count -eq 1) {
        $sc = @($mine[0].screens)
        if ($sc.Count -ne 2 -or [int]$sc[0].w -ne 1920 -or [int]$sc[1].h -ne 1440 -or $sc[0].primary -ne $true) { throw "screens not passed through: $(ConvertTo-Json -InputObject $mine[0].screens -Compress)" }
    }
    $spoofed = @($us | Where-Object { $null -ne $_.foreground -and [string]$_.foreground.name -eq 'orbit-spoof-test' })
    if ($spoofed.Count -gt 0) { throw "a file of $myName changed the session of $($spoofed[0].username)" }
    $what = if ($others.Count -gt 0) { "$($others.Count) other users' sessions untouched" } else { 'no other user signed in, cross-session part not run' }
    Write-Host ("helper file trust: ok (own session {0}: {1}; {2})" -f $mySession, $(if ($mine.Count -eq 1) { 'helper data used' } else { 'not listed' }), $what)
} catch { $failures++; Write-Host "FAIL  helper file trust: $($_.Exception.Message) :: $($after.Text)" -ForegroundColor Red }
# orbit.neighbors: the native table read (fixed struct offsets) must agree with Get-NetNeighbor and with arp.exe.
$nApi = Invoke-Collector -Script 'neighbors.ps1'
$nArp = Invoke-Collector -Script 'neighbors.ps1' -ExtraArgs @('-ForceArp')
try {
    $apiRows = @((ConvertFrom-Json -InputObject $nApi.StdOut).neighbors)
    $arpRows = @((ConvertFrom-Json -InputObject $nArp.StdOut).neighbors)
    $apiKeys = @($apiRows | ForEach-Object { "$($_.ip)|$($_.mac)" })
    $arpKeys = @($arpRows | ForEach-Object { "$($_.ip)|$($_.mac)" })
    $diff = @($apiKeys | Where-Object { $arpKeys -notcontains $_ }) + @($arpKeys | Where-Object { $apiKeys -notcontains $_ })
    # A few entries may come or go between the two reads; the lists must still be nearly the same.
    if ($diff.Count -gt [Math]::Max(2, [int]($apiKeys.Count / 10))) { throw "native and arp.exe differ in $($diff.Count) entries: $($diff[0..4] -join ', ')" }
    $known = $null
    try {
        $known = @{}
        foreach ($x in @(Get-NetNeighbor -AddressFamily IPv4 -ErrorAction Stop)) { $known["$($x.IPAddress)|$(([string]$x.LinkLayerAddress).Replace('-', ':').ToUpper())"] = $true }
    } catch { $known = $null }
    if ($null -ne $known) {
        $notKnown = @($apiKeys | Where-Object { -not $known.ContainsKey($_) })
        if ($notKnown.Count -gt 2) { throw "entries not in Get-NetNeighbor: $($notKnown[0..4] -join ', ')" }
    }
    Write-Host ("orbit.neighbors cross-check: ok ({0} native, {1} arp.exe, {2}; {3} ms / {4} ms)" -f $apiKeys.Count, $arpKeys.Count,
        $(if ($null -ne $known) { 'all in Get-NetNeighbor' } else { 'Get-NetNeighbor not available' }), $nApi.Ms, $nArp.Ms)
} catch { $failures++; Write-Host "FAIL  orbit.neighbors cross-check: $($_.Exception.Message)" -ForegroundColor Red }
$d = Invoke-Collector -Script 'internet.ps1' -ExtraArgs @('-Detail')
Write-Host ("orbit.internet.detail: {0} ({1} ms)" -f $d.Text, $d.Ms)
# The one run with the best-effort public-IP lookup (https://api.ipify.org); null is fine when it is unreachable.
$o = Invoke-Collector -Script 'outside.ps1' -ExtraArgs @('-TargetsFile', $outsideTargets)
Write-Host ("orbit.outside (with public IP lookup): {0} ({1} ms)" -f $o.Text, $o.Ms)
try { if ($null -eq (ConvertFrom-Json -InputObject $o.Text).targets) { throw 'no targets field' } }
catch { $failures++; Write-Host "FAIL  orbit.outside with public IP lookup: $($_.Exception.Message)" -ForegroundColor Red }

# ---------- agent 0.7.8 (O139): WMI reads with a hard time limit ----------
# A forced hang (a read that sleeps far past its limit) in a child powershell.exe: the call gives up at its deadline,
# later reads in that run are skipped, the hang is recorded in wmi-hangs.jsonl and orbit.doctor reports it, and the
# process still ends at once (the stuck read is left behind). Healthy reads give the same objects as Get-CimInstance.
$wmiDir = Join-Path $testData 'wmi'
New-Item -ItemType Directory -Path $wmiDir -Force | Out-Null
$wmiScript = Join-Path $wmiDir 'wmi-hang-test.ps1'
[IO.File]::WriteAllText($wmiScript, @'
param($Common)
$env:ORBIT_DATA_DIR = Split-Path -Parent $PSCommandPath
. $Common
$r = [ordered]@{}
$direct = @(Get-CimInstance -ClassName Win32_OperatingSystem -Property Caption, LastBootUpTime -OperationTimeoutSec 10 -ErrorAction Stop)[0]
$via = @(Get-OrbitCim -ClassName Win32_OperatingSystem -Property Caption, LastBootUpTime -TimeoutSec 10)
$r.same = ($via.Count -eq 1 -and $via[0].Caption -eq $direct.Caption -and $via[0].LastBootUpTime -eq $direct.LastBootUpTime -and $via[0].PSObject.TypeNames[0] -eq $direct.PSObject.TypeNames[0])
$r.filter_empty = (@(Get-OrbitCim -ClassName Win32_Service -Filter "Name='no-such-orbit-service'").Count -eq 0)
try { [void](Get-OrbitCim -ClassName Win32_NoSuchOrbitClass); $r.bad_class = 'no error' } catch { $r.bad_class = $_.Exception.GetType().Name }
$script:OrbitWmiGraceSec = 0
$sw = [Diagnostics.Stopwatch]::StartNew()
try { [void](Invoke-OrbitWmi -What 'test:ForcedHang' -TimeoutSec 1 -Script { Start-Sleep -Seconds 120 }); $r.hang = 'no error' } catch { $r.hang = $_.Exception.Message }
$r.hang_ms = $sw.ElapsedMilliseconds
$sw.Restart()
try { [void](Get-OrbitCim -ClassName Win32_BIOS); $r.after = 'ran' } catch { $r.after = $_.Exception.Message }
$r.after_ms = $sw.ElapsedMilliseconds
$h = @(Read-OrbitWmiHangs)
$r.recorded = ($h.Count -eq 1 -and $h[0].query -eq 'test:ForcedHang' -and $h[0].kind -eq 'hung' -and $h[0].collector -eq 'wmi-hang-test')
for ($i = 0; $i -lt 400; $i++) { Add-OrbitWmiHang -What ('test:Fill' + $i) -Seconds 1 }
$r.bounded = ((New-Object IO.FileInfo((Join-Path $env:ORBIT_DATA_DIR 'wmi-hangs.jsonl'))).Length -le ($script:OrbitWmiLogMaxBytes + 1024))
$r.newest = ([string](@(Read-OrbitWmiHangs)[-1].query) -eq 'test:Fill399')
ConvertTo-Json -InputObject $r -Compress
'@)
$sw = [Diagnostics.Stopwatch]::StartNew()
$wmiOut = & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $wmiScript -Common (Join-Path $colDir 'OrbitCommon.ps1')
$wmiMs = $sw.ElapsedMilliseconds
try {
    $w = ($wmiOut | Select-Object -Last 1) | ConvertFrom-Json
    $bad = @()
    if (-not $w.same) { $bad += 'Get-OrbitCim differs from Get-CimInstance' }
    if (-not $w.filter_empty) { $bad += 'a filter with no match is not empty' }
    if ($w.bad_class -ne 'CimException') { $bad += "a bad class gave $($w.bad_class), not CimException" }
    if ($w.hang -notmatch 'timed out' -or $w.hang_ms -gt 4000) { $bad += "forced hang: $($w.hang) after $($w.hang_ms) ms" }
    if ($w.after -notmatch 'skipped' -or $w.after_ms -gt 500) { $bad += "read after the hang: $($w.after) ($($w.after_ms) ms)" }
    if (-not $w.recorded) { $bad += 'the hang was not recorded' }
    if (-not $w.bounded -or -not $w.newest) { $bad += 'wmi-hangs.jsonl is not bounded or lost the newest line' }
    if ($wmiMs -gt 30000) { $bad += "the process did not end at once with a read left behind ($wmiMs ms)" }
    $doc = & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "`$env:ORBIT_DATA_DIR = '$wmiDir'; & '$(Join-Path $colDir 'doctor.ps1')' -StateFile '$(Join-Path $wmiDir 'none.json')'"
    $dj = ($doc | Select-Object -Last 1) | ConvertFrom-Json
    if (@($dj.wmi_hangs).Count -ne 5 -or [string]@($dj.wmi_hangs)[-1].query -ne 'test:Fill399' -or [int]$dj.wmi_hangs_24h -lt 50) { $bad += "orbit.doctor wmi_hangs: $(@($dj.wmi_hangs).Count) items, 24h $($dj.wmi_hangs_24h)" }
    if ($bad.Count) { throw ($bad -join '; ') }
    Write-Host ("ok    WMI time limit: forced hang given up after {0} ms, later reads skipped, recorded, bounded, in orbit.doctor; process ended ({1} ms)" -f $w.hang_ms, $wmiMs)
} catch { $failures++; Write-Host "FAIL  WMI time limit: $($_.Exception.Message) | $wmiOut" -ForegroundColor Red }

# ---------- agent 0.7.9 (request 171): the collector heartbeat ----------
# A collector run (a script in a "collectors" folder) writes collector-heartbeat in the data folder, at most every 30 s;
# not with ORBIT_NO_HEARTBEAT (Orbit Live / the policy engine running a collector), not for a script elsewhere that
# loads OrbitCommon (updater, doctor), and the data folder is never created by it.
try {
    $hbRoot = Join-Path $testData 'hb'
    $hbCol = Join-Path $hbRoot 'collectors'; $hbOther = Join-Path $hbRoot 'updater'; $hbData = Join-Path $hbRoot 'data'
    New-Item -ItemType Directory -Path $hbCol, $hbOther, $hbData -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $colDir 'OrbitCommon.ps1') -Destination $hbCol
    $probe = @'
$sw = [Diagnostics.Stopwatch]::StartNew()
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'collectors\OrbitCommon.ps1')
$f = Join-Path $env:ORBIT_DATA_DIR 'collector-heartbeat'
$r = [ordered]@{ load_ms = $sw.Elapsed.TotalMilliseconds; exists = (Test-Path -LiteralPath $f) }
$sw.Restart(); $r.again = Write-OrbitHeartbeat; $r.skip_ms = $sw.Elapsed.TotalMilliseconds
$sw.Restart(); $r.forced = Write-OrbitHeartbeat -Force; $r.write_ms = $sw.Elapsed.TotalMilliseconds
$r.text = if ($r.exists) { [IO.File]::ReadAllText($f) } else { '' }
$r.nodir = Write-OrbitHeartbeat -DataDir (Join-Path $env:ORBIT_DATA_DIR 'missing') -Force
$r.dir_made = Test-Path -LiteralPath (Join-Path $env:ORBIT_DATA_DIR 'missing')
ConvertTo-Json -InputObject $r -Compress
'@
    [IO.File]::WriteAllText((Join-Path $hbCol 'probe.ps1'), $probe); [IO.File]::WriteAllText((Join-Path $hbOther 'probe.ps1'), $probe)
    $hbFile = Join-Path $hbData 'collector-heartbeat'
    $oldData = $env:ORBIT_DATA_DIR; $env:ORBIT_DATA_DIR = $hbData
    try {
        $a = (& powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $hbCol 'probe.ps1') | Select-Object -Last 1) | ConvertFrom-Json
        Remove-Item -LiteralPath $hbFile -Force -ErrorAction SilentlyContinue
        $b = (& powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $hbOther 'probe.ps1') | Select-Object -Last 1) | ConvertFrom-Json
        Remove-Item -LiteralPath $hbFile -Force -ErrorAction SilentlyContinue
        $env:ORBIT_NO_HEARTBEAT = '1'
        try { $c = (& powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File (Join-Path $hbCol 'probe.ps1') | Select-Object -Last 1) | ConvertFrom-Json } finally { Remove-Item Env:\ORBIT_NO_HEARTBEAT -ErrorAction SilentlyContinue }
        Remove-Item -LiteralPath $hbFile -Force -ErrorAction SilentlyContinue
        [void](Invoke-Collector 'ips.ps1')   # a real collector, the way Zabbix runs it
        $real = if (Test-Path -LiteralPath $hbFile) { [IO.File]::ReadAllText($hbFile) } else { '' }
    } finally { $env:ORBIT_DATA_DIR = $oldData }
    $bad = @()
    if (-not $a.exists -or $a.text -notmatch '^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ \d+(\.\d)? probe$') { $bad += "a collector run wrote no heartbeat ($($a.text))" }
    if ($a.again -ne $false) { $bad += 'a second write within 30 s was not skipped' }
    if ($a.forced -ne $true) { $bad += 'a forced write failed' }
    if ($a.nodir -ne $false -or $a.dir_made) { $bad += 'the heartbeat made a missing data folder' }
    if ($b.exists) { $bad += 'a script outside the collectors folder wrote the heartbeat' }
    if ($c.exists) { $bad += 'a run with ORBIT_NO_HEARTBEAT wrote the heartbeat' }
    if ($real -notmatch ' ips$') { $bad += "the ips collector wrote no heartbeat ($real)" }
    if ($a.skip_ms -gt 20 -or $a.write_ms -gt 50) { $bad += ("too slow: skip {0:N2} ms, write {1:N2} ms" -f $a.skip_ms, $a.write_ms) }
    if ($bad.Count) { throw ($bad -join '; ') }
    Write-Host ("ok    heartbeat: written by collector runs only (not elsewhere, not with ORBIT_NO_HEARTBEAT), every 30 s at most; skip {0:N2} ms, write {1:N2} ms" -f $a.skip_ms, $a.write_ms)
} catch { $failures++; Write-Host "FAIL  heartbeat: $($_.Exception.Message)" -ForegroundColor Red }

try { Remove-Item -LiteralPath $testData -Recurse -Force } catch { }
Write-Host ("`nResult: {0}" -f $(if ($failures -eq 0) { 'ALL OK' } else { "$failures failure(s)" }))
exit $failures
