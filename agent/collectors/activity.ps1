# activity.ps1 - Zabbix key orbit.activity (every 5 min, agent 0.2.4)
# Work hours and app usage of today (India / IST day), per Windows user, from the files the session helper keeps
# in C:\ProgramData\Orbit\idle\<session_id>-<user SID>.activity (one per user session, see OrbitSessionHelper.ps1).
# All of a user's sessions of the day are added up (log off and on again, two RDP sessions, ...).
#
# Output (docs/api-contract.md "New agent data"):
#   {day, users:[{username, domain, first_active_at, last_active_at, active_seconds, idle_seconds,
#                 apps:[{app, title, seconds}]}], collected_at}
# active = keyboard / mouse input within the last 5 minutes; idle = the gaps between activity during the day;
# apps = foreground time while active (process name + the program's description). Every value is today's total so
# far: the backend overwrites today's rows with it, so nothing is counted twice.
#
# Trust: a file counts only when its NTFS owner is the user named in it (by SID), or SYSTEM / Administrators, so a
# user cannot write numbers for someone else. Files of earlier days are ignored and, as SYSTEM, deleted after
# 3 days. The top -MaxApps apps per user are sent; above -MaxBytes the app lists are cut further (Zabbix text
# limit 64 KB), the per-user totals are never dropped.
# Read-only apart from that clean-up. Needs no admin rights to run (a normal user sees only their own file).

param([string]$IdleDir, [switch]$SkipOwnerCheck, [int]$MaxApps = 50, [int]$MaxBytes = 60000)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$dir = Get-OrbitIdleDir $IdleDir
$today = Get-OrbitIstDay
$now = [datetime]::UtcNow
$users = @{}   # user SID -> merged totals

function ConvertFrom-OrbitIso { param($S)
    if (-not $S) { return $null }
    try { return [datetime]::Parse([string]$S, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]'AdjustToUniversal, AssumeUniversal') } catch { return $null }
}

if (Test-Path -LiteralPath $dir) {
    foreach ($f in [IO.Directory]::GetFiles($dir, '*.activity')) {
        try {
            $fi = New-Object IO.FileInfo($f)
            if (($now - $fi.LastWriteTimeUtc).TotalDays -gt 3) { try { $fi.Delete() } catch { }; continue }
            if ($fi.Length -gt 262144) { continue }   # the helper keeps files far smaller; ignore anything odd
            $o = [IO.File]::ReadAllText($f) | ConvertFrom-Json
            if ([string]$o.day -ne $today -or -not $o.user -or -not $o.user_sid) { continue }
            $sid = [string]$o.user_sid
            if (-not $SkipOwnerCheck) {
                $owner = $fi.GetAccessControl([Security.AccessControl.AccessControlSections]::Owner).GetOwner([Security.Principal.SecurityIdentifier]).Value
                if ($owner -ne $sid -and $owner -ne 'S-1-5-18' -and $owner -ne 'S-1-5-32-544') { continue }
            }
            if (-not $users.ContainsKey($sid)) {
                $parts = ([string]$o.user) -split '\\', 2
                $users[$sid] = @{
                    username = $(if ($parts.Count -eq 2) { $parts[1] } else { $parts[0] })
                    domain   = $(if ($parts.Count -eq 2) { $parts[0] } else { $null })
                    first = $null; last = $null; active = 0; idle = 0; apps = @{}
                }
            }
            $u = $users[$sid]
            $u.active += [int][math]::Max(0, [double]$o.active_seconds)
            $u.idle += [int][math]::Max(0, [double]$o.idle_seconds)
            $fa = ConvertFrom-OrbitIso $o.first_active_at
            $la = ConvertFrom-OrbitIso $o.last_active_at
            if ($fa -and ($null -eq $u.first -or $fa -lt $u.first)) { $u.first = $fa }
            if ($la -and ($null -eq $u.last -or $la -gt $u.last)) { $u.last = $la }
            foreach ($a in @($o.apps)) {
                if (-not $a -or -not $a.app) { continue }
                $key = ([string]$a.app).ToLowerInvariant()
                if ($key.Length -gt 128) { $key = $key.Substring(0, 128) }
                if (-not $u.apps.ContainsKey($key)) { $u.apps[$key] = @{ title = $null; seconds = 0 } }
                $u.apps[$key].seconds += [int][math]::Max(0, [double]$a.seconds)
                if ($a.title -and -not $u.apps[$key].title) { $u.apps[$key].title = ([string]$a.title).Substring(0, [math]::Min(160, ([string]$a.title).Length)) }
            }
        } catch { }
    }
}

function New-Output { param([int]$AppLimit)
    $list = @(foreach ($sid in @($users.Keys)) {
        $u = $users[$sid]
        $apps = @($u.apps.Keys | ForEach-Object { [ordered]@{ app = [string]$_; title = $u.apps[$_].title; seconds = [int]$u.apps[$_].seconds } } |
            Where-Object { $_.seconds -gt 0 } | Sort-Object -Property @{ Expression = { $_.seconds }; Descending = $true } | Select-Object -First $AppLimit)
        [ordered]@{
            username        = $u.username
            domain          = $u.domain
            first_active_at = ConvertTo-OrbitIso $u.first
            last_active_at  = ConvertTo-OrbitIso $u.last
            active_seconds  = [int][math]::Min(86400, $u.active)
            idle_seconds    = [int][math]::Min(86400, $u.idle)
            apps            = $apps
        }
    })
    $list = @($list | Sort-Object -Property @{ Expression = { $_.active_seconds }; Descending = $true })
    return [ordered]@{ day = $today; users = $list; collected_at = Get-OrbitNowIso }
}

# Size guard: fewer apps per user until the value fits.
$json = $null
foreach ($limit in @($MaxApps, 20, 10, 5, 0)) {
    $json = ConvertTo-Json -InputObject (New-Output $limit) -Depth 6 -Compress
    if ($json.Length -le $MaxBytes) { break }
}
[Console]::Out.Write($json)
