# doctor.ps1 - orbit.doctor (agent 0.7.3): what Orbit Doctor did on this PC, from its state file. Read-only, fast.
# Orbit Doctor (doctor\Orbit-Doctor.ps1, task "\Orbit\Orbit Doctor", every 5 minutes) checks the PC Helper and repairs
# what broke. This item carries its result through Zabbix, so it arrives even when Orbit's HTTPS channel is down.
# JSON: {doctor, version, last_run_at, last_result, engine, checks {name: last status}, backoff [{check, fails, next_at,
# detail}], repairs [{at, check, ok, detail}] (the newest 10), reported [{at, check, detail}] (the newest 5),
# remote_stuck, install_run}. doctor=false when Orbit Doctor has not run yet.
# Agent 0.7.8 (O139) adds wmi_hangs: the WMI reads that did not answer in time on this PC (OrbitCommon's
# Invoke-OrbitWmi, C:\ProgramData\Orbit\wmi-hangs.jsonl), the newest 5 as [{at, collector, query, seconds, kind}]
# (kind: hung = no answer by the hard deadline, the read was left behind; timeout = WMI itself gave up at the time
# limit), and wmi_hangs_24h = how many in the last 24 hours. Both are there even when Orbit Doctor has not run.
# Agent 0.7.9 (request 171) adds monitor_hung_24h: how often Orbit Doctor restarted a hung monitor (Running, but no
# collector for 10 minutes) in the last 24 hours, and monitor_hung_last_at: the last of those restarts.
# It also adds clock_skew_seconds (Orbit Doctor's last measure of this PC's clock against the Orbit server's, signed:
# positive = this PC is behind) and clock_fixed_at (when the doctor last put the clock right), both null until known.
param([string]$StateFile)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

if (-not $StateFile) { $StateFile = Join-Path (Get-OrbitDataDir) 'doctor\state.json' }

function Get-DoctorItemProp {
    param($Object, [string]$Name)
    if ($null -eq $Object) { return $null }
    $p = $Object.PSObject.Properties[$Name]
    if ($p) { return $p.Value }
    return $null
}

$out = [ordered]@{ doctor = $false; version = $script:OrbitVersion; last_run_at = $null; last_result = $null; engine = $null
    checks = [ordered]@{}; backoff = @(); repairs = @(); reported = @(); remote_stuck = $false; install_run = $null; checked_at = (Get-OrbitNowIso) }
$s = $null
try {
    if (Test-Path -LiteralPath $StateFile) {
        $s = [IO.File]::ReadAllText($StateFile) | ConvertFrom-Json
        $out.doctor = $true
        foreach ($n in @('last_run_at', 'last_result', 'engine')) { $out[$n] = Get-DoctorItemProp $s $n }
        $v = Get-DoctorItemProp $s 'version'; if ($v) { $out.version = [string]$v }
        $now = [datetime]::UtcNow
        $checks = Get-DoctorItemProp $s 'checks'
        if ($checks) {
            foreach ($p in $checks.PSObject.Properties) {
                $out.checks[$p.Name] = [string](Get-DoctorItemProp $p.Value 'last')
                $next = Get-DoctorItemProp $p.Value 'next_at'
                $t = [datetime]::MinValue
                if ($next -and [datetime]::TryParse([string]$next, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal', [ref]$t) -and $t -gt $now) {
                    $out.backoff += [ordered]@{ check = $p.Name; fails = [int](Get-DoctorItemProp $p.Value 'fails'); next_at = (ConvertTo-OrbitIso $t); detail = [string](Get-DoctorItemProp $p.Value 'detail') }
                }
            }
        }
        $out.repairs = @(@(Get-DoctorItemProp $s 'repairs') | Where-Object { $null -ne $_ } | Select-Object -Last 10)
        $out.reported = @(@(Get-DoctorItemProp $s 'reported') | Where-Object { $null -ne $_ } | Select-Object -Last 5)
        $out.remote_stuck = [bool](Get-DoctorItemProp (Get-DoctorItemProp $s 'mesh') 'stuck')
        $out.install_run = Get-DoctorItemProp $s 'install_run'
    }
} catch { $out.error = "state.json could not be read: $($_.Exception.Message)" }
$out.wmi_hangs = @(); $out.wmi_hangs_24h = 0
try {
    $hangs = @(Read-OrbitWmiHangs)
    $since = [datetime]::UtcNow.AddHours(-24)
    $n = 0
    foreach ($h in $hangs) {
        $t = [datetime]::MinValue
        if ([datetime]::TryParse([string](Get-DoctorItemProp $h 'at'), [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal', [ref]$t) -and $t -ge $since) { $n++ }
    }
    $out.wmi_hangs_24h = $n
    $out.wmi_hangs = @($hangs | Select-Object -Last 5 | ForEach-Object {
        [ordered]@{ at = [string](Get-DoctorItemProp $_ 'at'); collector = [string](Get-DoctorItemProp $_ 'collector'); query = [string](Get-DoctorItemProp $_ 'query')
            seconds = (Get-DoctorItemProp $_ 'seconds'); kind = [string](Get-DoctorItemProp $_ 'kind') } })
} catch { }
$out.monitor_hung_24h = 0; $out.monitor_hung_last_at = $null
try {
    if ($s -and ($hung = Get-DoctorItemProp $s 'hung')) {
        $since = [datetime]::UtcNow.AddHours(-24)
        $la = [string](Get-DoctorItemProp $hung 'last_restart_at'); if ($la) { $out.monitor_hung_last_at = $la }
        $out.monitor_hung_24h = @(@(Get-DoctorItemProp $hung 'times') | Where-Object {
            $t = [datetime]::MinValue
            $_ -and [datetime]::TryParse([string]$_, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]'AdjustToUniversal,AssumeUniversal', [ref]$t) -and $t -ge $since }).Count
    }
} catch { }
$out.clock_skew_seconds = $null; $out.clock_fixed_at = $null
try {
    if ($s -and ($ck = Get-DoctorItemProp $s 'clock')) {
        $v = Get-DoctorItemProp $ck 'skew'
        if ($null -ne $v -and "$v" -match '^-?\d+(\.\d+)?$') { $out.clock_skew_seconds = [Math]::Round([double]::Parse("$v", [Globalization.CultureInfo]::InvariantCulture), 1) }
        $fx = [string](Get-DoctorItemProp $ck 'fixed_at'); if ($fx) { $out.clock_fixed_at = $fx }
    }
} catch { }ConvertTo-Json -InputObject $out -Depth 5 -Compress
