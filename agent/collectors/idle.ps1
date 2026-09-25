# idle.ps1 - Zabbix key orbit.idle (every 60s)
# Reads the per-session files written by OrbitSessionHelper.ps1 (C:\ProgramData\Orbit\idle\*.json)
# and prints a JSON array: [{user, session_id, last_input_at, idle_seconds}] for sessions whose
# helper wrote within the last 3 minutes (a stale file = session gone or helper not running).
# Feeds DeviceSummary.last_input_at (backend takes the newest last_input_at) - req 13 "last used".
# Read-only (apart from deleting its own files older than 24 h when running as SYSTEM).

param([string]$IdleDir, [int]$MaxAgeSeconds = 180, [switch]$SkipOwnerCheck)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$files = Read-OrbitHelperFiles -IdleDir (Get-OrbitIdleDir $IdleDir) -MaxAgeSeconds $MaxAgeSeconds -SkipOwnerCheck:$SkipOwnerCheck
$now = [datetime]::UtcNow
$out = @(foreach ($sid in ($files.Keys | Sort-Object)) {
    $o = $files[$sid]
    $li = $null; $idle = $null
    try {
        $li = [datetime]::Parse([string]$o.last_input_at, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal)
        $idle = [int64][math]::Max(0, ($now - $li).TotalSeconds)
    } catch { }
    [ordered]@{
        user          = [string]$o.user
        session_id    = [int]$sid
        last_input_at = ConvertTo-OrbitIso $li
        idle_seconds  = $idle
    }
})
Write-OrbitJson $out -Depth 3
