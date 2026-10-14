# Test-SessionsBudget.ps1 - proves that collectors\sessions.ps1 (orbit.users / orbit.sessions) keeps its time budget
# on a big server, using the script's own fake-delay switches (-TestGpuDelayMs, -TestProcDelayMs, -TestSessionDelayMs).
# Always: the session list comes back, as valid JSON, in time. Cache files go to a temp folder (ORBIT_DATA_DIR).
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File .\Test-SessionsBudget.ps1

$ErrorActionPreference = 'Stop'
$agentDir = Split-Path -Parent $PSScriptRoot
$script = Join-Path $agentDir 'collectors\sessions.ps1'
$testData = Join-Path $env:TEMP ('orbit-sbudget-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$idleDir = Join-Path $testData 'idle'
New-Item -ItemType Directory -Path $idleDir -Force | Out-Null
$env:ORBIT_DATA_DIR = $testData
try { (Get-Process -Id $PID).PriorityClass = 'BelowNormal' } catch { }
$failures = 0

function Invoke-Sessions {
    param([string[]]$ExtraArgs = @())
    $a = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $script, '-IdleDir', $idleDir, '-Users', '-NoReuse') + $ExtraArgs
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $out = & powershell.exe @a
    $sw.Stop()
    $text = (@($out | ForEach-Object { [string]$_ }) -join "`n")
    $doc = $null
    try { $doc = $text | ConvertFrom-Json } catch { }
    return [pscustomobject]@{ Text = $text; Doc = $doc; Ms = [int]$sw.ElapsedMilliseconds }
}

function Test-Case {
    param([string]$Name, [scriptblock]$Body)
    try { & $Body; Write-Host "ok    $Name" }
    catch { $script:failures++; Write-Host "FAIL  $Name : $($_.Exception.Message)" -ForegroundColor Red }
}

# Warm-up: compiles the C# helper into the temp cache (not part of any timing) and writes a good "previous" result.
$base = Invoke-Sessions
if ($null -eq $base.Doc) { throw "warm-up run printed no JSON: $($base.Text)" }
$n = @($base.Doc.users).Count
Write-Host ("sessions on this PC: {0}; normal run {1} ms" -f $n, $base.Ms)
Start-Sleep -Seconds 6
$base = Invoke-Sessions                                                         # a second good run: real CPU window
$n = @($base.Doc.users).Count

Test-Case 'normal run: all sessions, not partial, well inside the budget' {
    if ($n -lt 1) { throw 'no user session on this PC to test with' }
    if ($base.Doc.partial) { throw "partial on a small PC: $($base.Doc.cpu_note)" }
    if ($base.Ms -gt 15000) { throw "$($base.Ms) ms" }
}

Test-Case 'slow GPU counters (fake 60 s): skipped after the limit, session list and processes still come back' {
    $r = Invoke-Sessions @('-TestGpuDelayMs', '60000')
    if ($null -eq $r.Doc) { throw "no JSON: $($r.Text)" }
    if (@($r.Doc.users).Count -ne $n) { throw "$(@($r.Doc.users).Count) sessions, expected $n" }
    if ($r.Ms -gt 15000) { throw "took $($r.Ms) ms" }
    if ($r.Doc.cpu_note -notmatch 'GPU') { throw "no GPU note: $($r.Doc.cpu_note)" }
    if (-not ($r.Doc.users | Where-Object { $null -ne $_.process_count })) { throw 'no process data at all' }
    Write-Host ("      GPU delayed 60 s -> finished in {0} ms" -f $r.Ms)
    # The next run does not try the slow GPU again for 10 minutes: fast, still complete.
    Start-Sleep -Seconds 6
    $r2 = Invoke-Sessions @('-TestGpuDelayMs', '60000')
    if ($r2.Ms -gt 8000) { throw "second run took $($r2.Ms) ms (GPU not skipped?)" }
    if (@($r2.Doc.users).Count -ne $n) { throw 'second run lost sessions' }
    Write-Host ("      next run (GPU skipped for 10 min): {0} ms" -f $r2.Ms)
}

Test-Case 'slow process source (fake 100 ms per process): process list cut at its budget, sessions still come back' {
    $r = Invoke-Sessions @('-TestProcDelayMs', '100')
    if ($null -eq $r.Doc) { throw "no JSON: $($r.Text)" }
    if (@($r.Doc.users).Count -ne $n) { throw "$(@($r.Doc.users).Count) sessions, expected $n" }
    if (-not $r.Doc.partial) { throw 'not marked partial' }
    if ($r.Ms -gt 24000) { throw "took $($r.Ms) ms" }
    Write-Host ("      process source would take 40 s+ -> finished in {0} ms (partial)" -f $r.Ms)
}

Test-Case 'many slow users (fake 3 s each, budget 12 s): late sessions get the previous values with their age' {
    if ($n -lt 3) { Write-Host '      (fewer than 3 sessions on this PC: only the budget part is checked)' }
    $r = Invoke-Sessions @('-TestSessionDelayMs', '3000', '-BudgetMs', '12000', '-HardMs', '20000')
    if ($null -eq $r.Doc) { throw "no JSON: $($r.Text)" }
    if (@($r.Doc.users).Count -ne $n) { throw "$(@($r.Doc.users).Count) sessions, expected $n" }
    if ($r.Ms -gt 20000) { throw "took $($r.Ms) ms" }
    if ($n -ge 3) {
        if (-not $r.Doc.partial) { throw 'not marked partial' }
        $stale = @($r.Doc.users | Where-Object { $null -ne $_.data_age_s })
        if ($stale.Count -lt 1) { throw 'no session shows previous values (data_age_s)' }
        if (-not ($stale | Where-Object { $null -ne $_.mem_mb })) { throw 'stale sessions have no previous values' }
        Write-Host ("      {0} of {1} sessions from the previous run (age {2} s), finished in {3} ms" -f $stale.Count, $n, $stale[0].data_age_s, $r.Ms)
    }
}

Test-Case 'hard limit: a stuck run is ended by the watchdog with the session list (3 s limit, 30 s of fake delay)' {
    $r = Invoke-Sessions @('-TestSessionDelayMs', '30000', '-HardMs', '3000')
    if ($null -eq $r.Doc) { throw "no JSON: $($r.Text)" }
    if (@($r.Doc.users).Count -ne $n) { throw "$(@($r.Doc.users).Count) sessions, expected $n" }
    if (-not $r.Doc.partial) { throw 'not marked partial' }
    if ($r.Ms -gt 9000) { throw "took $($r.Ms) ms" }
    Write-Host ("      watchdog printed the session list after {0} ms" -f $r.Ms)
}

Test-Case 'orbit.sessions (array form) and orbit.users run together: both valid, one waits for the other' {
    $a1 = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $script, '-IdleDir', $idleDir, '-Users')
    $a2 = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $script, '-IdleDir', $idleDir)
    $j1 = Start-Job { param($a) & powershell.exe @a } -ArgumentList (, $a1)
    $j2 = Start-Job { param($a) & powershell.exe @a } -ArgumentList (, $a2)
    [void](Wait-Job $j1, $j2 -Timeout 60)
    $t1 = (Receive-Job $j1) -join "`n"; $t2 = (Receive-Job $j2) -join "`n"
    Remove-Job $j1, $j2 -Force
    $o1 = $t1 | ConvertFrom-Json
    $o2 = $t2 | ConvertFrom-Json
    if (@($o1.users).Count -ne $n) { throw 'orbit.users lost sessions' }
    if (@($o2).Count -ne $n) { throw 'orbit.sessions lost sessions' }
}

Remove-Item -LiteralPath $testData -Recurse -Force -ErrorAction SilentlyContinue
if ($failures -gt 0) { Write-Host "$failures FAILED" -ForegroundColor Red; exit 1 }
Write-Host 'All sessions budget tests passed.'
