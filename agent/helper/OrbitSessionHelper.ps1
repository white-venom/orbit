# OrbitSessionHelper.ps1 - runs hidden inside every user session (started at logon by the
# scheduled task "Orbit\Orbit Session Helper", via OrbitSessionHelper.vbs so no window flashes).
#
# Every 30 s it writes C:\ProgramData\Orbit\idle\<session_id>.json (atomic: temp file + replace):
#   {user, session_id, last_input_at, idle_seconds, helper_pid, helper_version (0.3.0), foreground:{pid,name,title}|null,
#    windows:[{pid,title}], written_at}
# - last_input_at comes from GetLastInputInfo (only readable inside the user's own session).
# - windows/foreground give window titles for orbit.sessions (a service cannot read them).
# The collectors idle.ps1 and sessions.ps1 read these files.
#
# Work hours and app usage (agent 0.2.4, orbit.activity): every tick it also adds up, for the current India (IST)
# day, in C:\ProgramData\Orbit\idle\<session_id>-<user SID>.activity (same folder and ownership rules):
#   {v, user, user_sid, session_id, day, first_active_at, last_active_at, active_seconds, idle_seconds,
#    pending_idle_seconds, apps:[{app, title, seconds}], tick_at, written_at}
# - active: the time since the previous tick counts as active when there was keyboard/mouse input within the last
#   5 minutes, else it is held as "pending idle". Pending idle becomes idle when the person comes back the same
#   day; the time after the last activity of the day (gone home, PC left signed in) is not counted as idle.
# - apps: the foreground program's seconds while active: process name + the program's own description (e.g.
#   "excel" / "Microsoft Excel"). No window titles, keystrokes or screen contents are stored.
# - a gap longer than 3 ticks (PC asleep, helper stopped) counts as nothing.
# The collector activity.ps1 adds up all session files of the day per user.
#
# Low impact: below-normal priority, one short burst every 30 s, one instance per session.
# Screenshots (req 17) do NOT go through this helper: an Orbit control job runs one SYSTEM script over
# MeshCentral that captures each session and uploads the pictures itself (backend app/screenshots.py). So no
# agent update is needed for screenshots, and this helper only reports idle time and window titles.

param(
    [string]$OutputDir = (Join-Path $env:ProgramData 'Orbit\idle'),
    [int]$IntervalSeconds = 30,
    [switch]$Once
)

$ErrorActionPreference = 'Stop'

$src = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

namespace OrbitAgent {
public class WinInfo { public int Pid; public string Title; }
public static class SessionHelper {
    [StructLayout(LayoutKind.Sequential)]
    struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
    [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);
    [DllImport("kernel32.dll")] static extern uint GetTickCount();
    delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr hWnd, uint cmd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr hWnd, StringBuilder sb, int max);
    [DllImport("user32.dll")] static extern int GetWindowTextLength(IntPtr hWnd);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool QueryFullProcessImageName(IntPtr h, uint flags, StringBuilder name, ref uint size);

    // Full path of a process's program file, or null. PROCESS_QUERY_LIMITED_INFORMATION also works for
    // programs that run elevated (as admin) in this session.
    public static string ImagePath(int pid) {
        IntPtr h = OpenProcess(0x1000, false, pid);
        if (h == IntPtr.Zero) return null;
        try {
            var sb = new StringBuilder(1024); uint size = (uint)sb.Capacity;
            return QueryFullProcessImageName(h, 0, sb, ref size) ? sb.ToString(0, (int)size) : null;
        } finally { CloseHandle(h); }
    }

    // Milliseconds since the last keyboard/mouse input in this session, or -1.
    public static long IdleMs() {
        var lii = new LASTINPUTINFO(); lii.cbSize = (uint)Marshal.SizeOf(typeof(LASTINPUTINFO));
        if (!GetLastInputInfo(ref lii)) return -1;
        return (long)unchecked(GetTickCount() - lii.dwTime);
    }

    static string Title(IntPtr h) {
        int len = GetWindowTextLength(h);
        if (len <= 0) return null;
        var sb = new StringBuilder(Math.Min(len, 512) + 1);
        GetWindowText(h, sb, sb.Capacity);
        var t = sb.ToString().Trim();
        if (t.Length > 120) t = t.Substring(0, 120);
        return t.Length == 0 ? null : t;
    }

    public static WinInfo[] Windows(int max) {
        var list = new List<WinInfo>();
        EnumWindows(delegate(IntPtr h, IntPtr l) {
            if (list.Count >= max) return false;
            if (!IsWindowVisible(h) || GetWindow(h, 4) != IntPtr.Zero) return true;   // 4 = GW_OWNER
            var t = Title(h); if (t == null) return true;
            uint pid; GetWindowThreadProcessId(h, out pid);
            list.Add(new WinInfo { Pid = (int)pid, Title = t });
            return true;
        }, IntPtr.Zero);
        return list.ToArray();
    }

    public static WinInfo Foreground() {
        var h = GetForegroundWindow();
        if (h == IntPtr.Zero) return null;
        uint pid; GetWindowThreadProcessId(h, out pid);
        return new WinInfo { Pid = (int)pid, Title = Title(h) };
    }
}
}
'@

function Import-HelperType {
    if ('OrbitAgent.SessionHelper' -as [type]) { return }
    # Cache the compiled DLL per user so csc.exe runs once, not at every logon.
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $hash = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($src))[0..7] | ForEach-Object { $_.ToString('x2') })
    $dir = Join-Path $env:LOCALAPPDATA 'Orbit'
    $dll = Join-Path $dir ("SessionHelper-{0}.dll" -f $hash)
    try {
        if (-not (Test-Path -LiteralPath $dll)) {
            New-Item -ItemType Directory -Path $dir -Force | Out-Null
            Add-Type -TypeDefinition $src -Language CSharp -OutputAssembly $dll -OutputType Library
        }
        if (-not ('OrbitAgent.SessionHelper' -as [type])) { Add-Type -Path $dll }
    } catch {
        if (-not ('OrbitAgent.SessionHelper' -as [type])) { Add-Type -TypeDefinition $src -Language CSharp }
    }
}

function Get-ScreenList {
    # This session's screens: [{w,h,primary}] (also for Remote Desktop sessions with several monitors); $null on failure.
    try {
        if (-not ('System.Windows.Forms.Screen' -as [type])) { Add-Type -AssemblyName System.Windows.Forms }
        $list = @(foreach ($s in [System.Windows.Forms.Screen]::AllScreens) {
                [ordered]@{ w = [int]$s.Bounds.Width; h = [int]$s.Bounds.Height; primary = [bool]$s.Primary }
            })
        return $list
    } catch { return $null }
}

function Write-Atomic {
    param([string]$Path, [string]$Text)
    $tmp = '{0}.{1}.tmp' -f $Path, $PID
    [IO.File]::WriteAllText($tmp, $Text, (New-Object Text.UTF8Encoding($false)))
    try {
        # [NullString]::Value, not $null: PowerShell turns $null into "" for a string argument, and Replace then
        # fails with "The path is not of a legal form" (fixed in agent 0.2.4; before, every tick made a new file).
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($tmp, $Path, [NullString]::Value) } else { [IO.File]::Move($tmp, $Path) }
    } catch {
        try { [IO.File]::Delete($tmp) } catch { }
        throw
    }
}

# ---- work hours and app usage (orbit.activity) ----
$ActiveWithinMs = 300000     # keyboard / mouse input within the last 5 minutes = active
$MaxAppsPerFile = 150        # more distinct programs in one day go to "(other)"
$IstOffsetMinutes = 330      # India time, UTC+5:30 (no daylight saving)
$SkipApps = @('lockapp', 'logonui', 'idle', 'system')   # the lock screen is not an app anyone uses
$Invariant = [Globalization.CultureInfo]::InvariantCulture

function Get-IstDay { param([datetime]$Utc) return $Utc.AddMinutes($IstOffsetMinutes).ToString('yyyy-MM-dd', $Invariant) }
function Get-IstDayStartUtc { param([string]$Day)
    $d = [datetime]::ParseExact($Day, 'yyyy-MM-dd', $Invariant)
    return [datetime]::SpecifyKind($d.AddMinutes(-$IstOffsetMinutes), 'Utc')
}
function Format-Utc { param($T) if ($null -eq $T) { return $null }; return ([datetime]$T).ToString('yyyy-MM-ddTHH:mm:ssZ', $Invariant) }
function ConvertFrom-Utc { param($S)
    if (-not $S) { return $null }
    try { return [datetime]::Parse([string]$S, $Invariant, [Globalization.DateTimeStyles]'AdjustToUniversal, AssumeUniversal') } catch { return $null }
}

function New-ActivityState { param([string]$Day)
    return @{ day = $Day; first = $null; last = $null; active = 0.0; idle = 0.0; pending = 0.0; apps = @{}; tick = $null }
}

function Read-ActivityState {
    # Continues today's numbers after a helper restart (same user, session and IST day), else $null.
    param([string]$Path, [string]$UserSid, [int]$SessionId, [string]$Day)
    try {
        if (-not [IO.File]::Exists($Path)) { return $null }
        $o = [IO.File]::ReadAllText($Path) | ConvertFrom-Json
        if ([string]$o.user_sid -ne $UserSid -or [int]$o.session_id -ne $SessionId -or [string]$o.day -ne $Day) { return $null }
        $s = New-ActivityState $Day
        $s.first = ConvertFrom-Utc $o.first_active_at
        $s.last = ConvertFrom-Utc $o.last_active_at
        $s.active = [double]$o.active_seconds; $s.idle = [double]$o.idle_seconds; $s.pending = [double]$o.pending_idle_seconds
        foreach ($a in @($o.apps)) { if ($a -and $a.app) { $s.apps[[string]$a.app] = @{ title = $a.title; seconds = [double]$a.seconds } } }
        $s.tick = ConvertFrom-Utc $o.tick_at
        return $s
    } catch { return $null }
}

function Update-ActivityState {
    # One tick: adds the time since the previous tick as active (input within 5 minutes) or pending idle.
    param($State, [datetime]$Now, [long]$IdleMs, [string]$App, [string]$Title, [int]$MaxGapSeconds)
    $day = Get-IstDay $Now
    if ($State.day -ne $day) { $State = New-ActivityState $day }   # a new IST day: start from zero
    $dt = 0.0
    if ($null -ne $State.tick) {
        $gap = ($Now - [datetime]$State.tick).TotalSeconds
        if ($gap -gt 0 -and $gap -le $MaxGapSeconds) { $dt = $gap }
    }
    if ($IdleMs -ge 0 -and $IdleMs -lt $ActiveWithinMs) {
        $State.active += $dt
        if ($State.pending -gt 0) { $State.idle += $State.pending; $State.pending = 0.0 }
        $lastInput = $Now.AddMilliseconds(-$IdleMs)
        $dayStart = Get-IstDayStartUtc $day
        if ($lastInput -lt $dayStart) { $lastInput = $dayStart }
        if ($null -eq $State.first -or $lastInput -lt $State.first) { $State.first = $lastInput }
        if ($null -eq $State.last -or $lastInput -gt $State.last) { $State.last = $lastInput }
        if ($App -and $dt -gt 0) {
            $key = $App.ToLowerInvariant()
            if (-not $State.apps.ContainsKey($key) -and $State.apps.Count -ge $MaxAppsPerFile) { $key = '(other)'; $Title = 'Other apps' }
            if (-not $State.apps.ContainsKey($key)) { $State.apps[$key] = @{ title = $Title; seconds = 0.0 } }
            $State.apps[$key].seconds += $dt
            if ($Title -and -not $State.apps[$key].title) { $State.apps[$key].title = $Title }
        }
    } elseif ($IdleMs -ge 0) {
        $State.pending += $dt
    }
    $State.tick = $Now
    return $State
}

function ConvertTo-ActivityJson { param($State, [string]$User, [string]$UserSid, [int]$SessionId, [datetime]$Now)
    $apps = @($State.apps.Keys | ForEach-Object {
            [ordered]@{ app = [string]$_; title = $State.apps[$_].title; seconds = [int][math]::Round($State.apps[$_].seconds) }
        } | Sort-Object -Property @{ Expression = { $_.seconds }; Descending = $true })
    $doc = [ordered]@{
        v                    = 1
        user                 = $User
        user_sid             = $UserSid
        session_id           = $SessionId
        day                  = $State.day
        first_active_at      = Format-Utc $State.first
        last_active_at       = Format-Utc $State.last
        active_seconds       = [int][math]::Round($State.active)
        idle_seconds         = [int][math]::Round($State.idle)
        pending_idle_seconds = [int][math]::Round($State.pending)
        apps                 = $apps
        tick_at              = Format-Utc $State.tick
        written_at           = Format-Utc $Now
    }
    return (ConvertTo-Json -InputObject $doc -Depth 4 -Compress)
}

$appTitles = @{}
function Get-AppTitle {
    # The program's own description ("Microsoft Excel"), from its file: never a window title.
    param([int]$ProcId, [string]$Name)
    $key = '{0}|{1}' -f $ProcId, $Name
    if ($appTitles.ContainsKey($key)) { return $appTitles[$key] }
    $title = $null
    try {
        $path = [OrbitAgent.SessionHelper]::ImagePath($ProcId)
        if ($path) {
            $vi = [Diagnostics.FileVersionInfo]::GetVersionInfo($path)
            $title = [string]$vi.FileDescription
            if (-not $title.Trim()) { $title = [string]$vi.ProductName }
            $title = $title.Trim()
            if ($title.Length -gt 80) { $title = $title.Substring(0, 80) }
            if (-not $title) { $title = $null }
        }
    } catch { $title = $null }
    if ($appTitles.Count -gt 500) { $appTitles.Clear() }
    $appTitles[$key] = $title
    return $title
}

# ---- one instance per session ----
$created = $false
$mutex = New-Object System.Threading.Mutex($true, 'Local\OrbitSessionHelper', [ref]$created)
if (-not $created -and -not $Once) { return }

try { [System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal' } catch { }
Import-HelperType

$me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$sessionId = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
$target = Join-Path $OutputDir ('{0}.json' -f $sessionId)
$procNames = @{}
# Work hours / app usage file: named by session and user SID (users cannot list the idle folder, so each helper
# finds its own file by name; the collector trusts it only when its owner is the user in it).
$userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$actTarget = Join-Path $OutputDir ('{0}-{1}.activity' -f $sessionId, $userSid)
$act = Read-ActivityState -Path $actTarget -UserSid $userSid -SessionId $sessionId -Day (Get-IstDay ([datetime]::UtcNow))
if ($null -eq $act) { $act = New-ActivityState (Get-IstDay ([datetime]::UtcNow)) }

# An agent update replaces this script while it runs in every signed-in session (people stay signed in for days on
# the RDP servers). When an install finishes, the helper starts the new one and ends itself, so the new version runs
# within a minute, not only at the next logon. The files are in Program Files (users cannot change them).
# The signal is version.txt (written at the very end of every install): every file in an update package carries the
# same fixed time, so the script's own file time (the only check up to 0.2.6) never changed on an update. The file
# time still catches a hand-copied script. Older helpers are restarted by updater\SessionRelaunch.ps1 (agent 0.3.0).
$selfPath = $PSCommandPath
$selfStamp = $null
try { $selfStamp = [IO.File]::GetLastWriteTimeUtc($selfPath) } catch { }
function Get-InstalledAgentVersion {
    # version.txt (the installed version), else VERSION, next to the helper folder; $null when neither is readable.
    if (-not $selfPath) { return $null }
    $base = Split-Path -Parent (Split-Path -Parent $selfPath)
    foreach ($name in @('version.txt', 'VERSION')) {
        try {
            $p = Join-Path $base $name
            if ([IO.File]::Exists($p)) {
                $t = ([IO.File]::ReadAllText($p)).Trim()
                if ($t -match '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { return $t }
            }
        } catch { }
    }
    return $null
}
$selfVersion = Get-InstalledAgentVersion
function Test-HelperReplaced {
    $now = Get-InstalledAgentVersion
    if ($selfVersion -and $now -and $now -ne $selfVersion) { return $true }
    if (-not $selfPath -or $null -eq $selfStamp) { return $false }
    try { return ([IO.File]::GetLastWriteTimeUtc($selfPath) -ne $selfStamp) } catch { return $false }
}
function Start-NewHelper {
    # The same way the logon task starts it: the .vbs next to this script (no window), else a hidden PowerShell.
    $dir = Split-Path -Parent $selfPath
    $vbs = Join-Path $dir 'OrbitSessionHelper.vbs'
    $wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
    if ((Test-Path -LiteralPath $vbs) -and (Test-Path -LiteralPath $wscript)) {
        Start-Process -FilePath $wscript -ArgumentList @('//B', '//Nologo', ('"{0}"' -f $vbs)) -WindowStyle Hidden
    } else {
        $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        Start-Process -FilePath $ps -ArgumentList @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', ('"{0}"' -f $selfPath)) -WindowStyle Hidden
    }
}

while ($true) {
    $now = [datetime]::UtcNow; $idleMs = -1; $fg = $null
    try {
        $idleMs = [OrbitAgent.SessionHelper]::IdleMs()
        $lastInput = $null; $idleSec = $null
        if ($idleMs -ge 0) {
            $idleSec = [int64][math]::Floor($idleMs / 1000)
            $lastInput = $now.AddMilliseconds(-$idleMs).ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
        }

        $wins = @(foreach ($w in [OrbitAgent.SessionHelper]::Windows(40)) { [ordered]@{ pid = $w.Pid; title = $w.Title } })
        $fg = $null
        $f = [OrbitAgent.SessionHelper]::Foreground()
        if ($f) {
            $name = $null
            if ($procNames.ContainsKey($f.Pid)) { $name = $procNames[$f.Pid] }
            else { try { $name = [System.Diagnostics.Process]::GetProcessById($f.Pid).ProcessName; $procNames[$f.Pid] = $name } catch { } }
            $fg = [ordered]@{ pid = $f.Pid; name = $name; title = $f.Title }
        }
        if ($procNames.Count -gt 500) { $procNames.Clear() }

        $doc = [ordered]@{
            user          = $me
            session_id    = $sessionId
            last_input_at = $lastInput
            idle_seconds  = $idleSec
            helper_pid    = $PID
            helper_version = $selfVersion
            foreground    = $fg
            windows       = $wins
            screens       = @(Get-ScreenList)
            written_at   = $now.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
        }
        $json = ConvertTo-Json -InputObject $doc -Depth 4 -Compress
        try { Write-Atomic -Path $target -Text $json }
        catch {
            # Someone else owns <session_id>.json (should not happen): use a private file name instead.
            $target = Join-Path $OutputDir ('{0}-{1}.json' -f $sessionId, [guid]::NewGuid().ToString('N'))
            Write-Atomic -Path $target -Text $json
        }

    } catch {
        # Never crash the loop; the collectors treat a stale file as "no data".
    }
    try {
        # Work hours and app usage for today (a failure here never stops the idle file above).
        $appName = $null; $appTitle = $null
        if ($fg -and $fg.name -and $SkipApps -notcontains ([string]$fg.name).ToLowerInvariant()) {
            $appName = [string]$fg.name
            $appTitle = Get-AppTitle -ProcId $fg.pid -Name $appName
        }
        $act = Update-ActivityState -State $act -Now $now -IdleMs $idleMs -App $appName -Title $appTitle -MaxGapSeconds ($IntervalSeconds * 3)
        Write-Atomic -Path $actTarget -Text (ConvertTo-ActivityJson -State $act -User $me -UserSid $userSid -SessionId $sessionId -Now $now)
    } catch {
        # Never crash the loop; the next tick tries again (today's numbers stay in memory).
    }
    if ($Once) { break }
    Start-Sleep -Seconds $IntervalSeconds
    if (Test-HelperReplaced) {
        # Updated: give the installer a moment to finish copying, hand over (today's numbers are in the file) and end.
        Start-Sleep -Seconds 5
        if ($created) { try { $mutex.ReleaseMutex(); $created = $false } catch { } }
        try { Start-NewHelper } catch { }
        break
    }
}

if ($created) { try { $mutex.ReleaseMutex() } catch { } }
