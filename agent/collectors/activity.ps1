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
# Trust (security review B4): the user is the SID in the file NAME, <session id>-<user SID>.activity. A file counts
# only when that SID is also the file's user_sid and its NTFS owner (or the owner is SYSTEM / Administrators: only an
# admin can write such a file). The user name shown comes from that SID (Windows translates it; the SID itself when
# it can't), never from the file's "user" field, so a user cannot write numbers under a colleague's name. Files with
# another name or a mismatched SID are skipped. Files of earlier days are ignored and, as SYSTEM, deleted after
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

function Get-OrbitSidName { param([string]$Sid)
    # @(user name, domain) of a SID, from Windows (e.g. "WIN-PC01\ravi" -> ravi, WIN-PC01). An account Windows can't
    # resolve (deleted, or its domain is out of reach) is shown by its SID.
    try {
        $n = (New-Object Security.Principal.SecurityIdentifier($Sid)).Translate([Security.Principal.NTAccount]).Value
        $parts = $n -split '\\', 2
        if ($parts.Count -eq 2) { return @($parts[1], $parts[0]) }
        return @($n, $null)
    } catch { return @($Sid, $null) }
}

if (Test-Path -LiteralPath $dir) {
    foreach ($f in [IO.Directory]::GetFiles($dir, '*.activity')) {
        try {
            $fi = New-Object IO.FileInfo($f)
            if (($now - $fi.LastWriteTimeUtc).TotalDays -gt 3) { try { $fi.Delete() } catch { }; continue }
            # The helper's own name for its file; anything else was not written by it.
            if ($fi.Name -notmatch '^\d{1,10}-(S-1-\d{1,3}(-\d{1,10}){1,15})\.activity$') { continue }
            $sid = $Matches[1]
            if ($fi.Length -gt 262144) { continue }   # the helper keeps files far smaller; ignore anything odd
            if (-not $SkipOwnerCheck) {
                $owner = $fi.GetAccessControl([Security.AccessControl.AccessControlSections]::Owner).GetOwner([Security.Principal.SecurityIdentifier]).Value
                if ($owner -ne $sid -and $owner -ne 'S-1-5-18' -and $owner -ne 'S-1-5-32-544') { continue }
            }
            $o = [IO.File]::ReadAllText($f) | ConvertFrom-Json
            if ([string]$o.user_sid -ne $sid -or [string]$o.day -ne $today) { continue }
            # Read the whole file first, so a malformed one adds nothing at all.
            $p = $o.PSObject.Properties
            $active = [int][math]::Max(0, [double]$o.active_seconds)
            $idle = [int][math]::Max(0, [double]$o.idle_seconds)
            $fa = if ($p['first_active_at']) { ConvertFrom-OrbitIso $o.first_active_at } else { $null }
            $la = if ($p['last_active_at']) { ConvertFrom-OrbitIso $o.last_active_at } else { $null }
            $fileApps = @(foreach ($a in $(if ($p['apps']) { @($o.apps) } else { @() })) {
                if (-not $a -or -not $a.PSObject.Properties['app'] -or -not $a.app) { continue }
                $key = ([string]$a.app).ToLowerInvariant()
                if ($key.Length -gt 128) { $key = $key.Substring(0, 128) }
                $title = if ($a.PSObject.Properties['title'] -and $a.title) { ([string]$a.title).Substring(0, [math]::Min(160, ([string]$a.title).Length)) } else { $null }
                $secs = if ($a.PSObject.Properties['seconds']) { [int][math]::Max(0, [double]$a.seconds) } else { 0 }
                ,@($key, $title, $secs)
            })
            if (-not $users.ContainsKey($sid)) {
                $name = Get-OrbitSidName $sid
                $users[$sid] = @{
                    username = $name[0]
                    domain   = $name[1]
                    first = $null; last = $null; active = 0; idle = 0; apps = @{}
                }
            }
            $u = $users[$sid]
            $u.active += $active
            $u.idle += $idle
            if ($fa -and ($null -eq $u.first -or $fa -lt $u.first)) { $u.first = $fa }
            if ($la -and ($null -eq $u.last -or $la -gt $u.last)) { $u.last = $la }
            foreach ($a in $fileApps) {
                $key = $a[0]
                if (-not $u.apps.ContainsKey($key)) { $u.apps[$key] = @{ title = $null; seconds = 0 } }
                $u.apps[$key].seconds += $a[2]
                if ($a[1] -and -not $u.apps[$key].title) { $u.apps[$key].title = $a[1] }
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
