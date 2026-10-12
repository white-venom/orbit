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

# ---- agent update check (agent 0.3.1): a newer (or rollback) version is waiting -> start the updater now ----
# The stale-helper check (installed version changed while this helper runs) is Test-HelperReplaced, every 30 s.
# Here, every 15 minutes (jittered; the first one 1-5 minutes after start) the helper asks Orbit read-only which
# version this PC should run (GET /api/agent/latest: no identity, nothing secret, TLS pinned to the Orbit root CA like
# the updater). When Orbit offers another version, it starts the SYSTEM task "\Orbit\Orbit Agent Update" with
# schtasks /run (Install-Orbit.ps1 lets Users run that one task, nothing else), instead of waiting up to 15 minutes. The
# updater still checks in with its own identity and verifies every signature and hash: the helper decides nothing.
# - helper-update.json in the program folder (written by the updater, SYSTEM; users can only read it): dashboard + key.
# - C:\ProgramData\Orbit\helper-trigger.txt (made by the updater; users may read and write it, not delete it): when a
#   helper of this PC last asked and last started the task. All sessions of a PC share it: one question per 15
#   minutes and at most one start per 30 minutes per PC. Its content is only ever parsed as two times: a user who
#   edits it can at most delay or hurry this shortcut, never run anything (the task's own 15-minute schedule stays).
# - One log line per start: %LOCALAPPDATA%\Orbit\session-helper.log.
$script:HelperUpdate = @{
    ProgramDir   = $(if ($PSCommandPath) { Split-Path -Parent (Split-Path -Parent $PSCommandPath) } else { $null })
    MarkerPath   = Join-Path $env:ProgramData 'Orbit\helper-trigger.txt'
    LogPath      = Join-Path $env:LOCALAPPDATA 'Orbit\session-helper.log'
    TaskName     = '\Orbit\Orbit Agent Update'
    AskGapMin    = 14       # any helper of this PC asked within this time: skip (one question per 15 min per PC)
    TriggerGapMin = 30      # at most one task start per 30 minutes per PC (and per helper, in memory)
    NextCheckUtc = [datetime]::UtcNow.AddSeconds((Get-Random -Minimum 60 -Maximum 300))
    LastTriggerUtc = $null
}

$probeSrc = @'
using System;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
using System.Text;

namespace OrbitAgent {
public static class HelperProbe {
    public static X509Certificate2 PinnedCa;
    public static string LastTlsError;
    // The updater's rule: a certificate for the requested host name that chains to the pinned Orbit root CA only.
    public static bool Validate(object sender, X509Certificate certificate, X509Chain chain, SslPolicyErrors errors) {
        LastTlsError = null;
        if (certificate == null || PinnedCa == null) { LastTlsError = "no server certificate or no pinned CA"; return false; }
        if ((errors & (SslPolicyErrors.RemoteCertificateNotAvailable | SslPolicyErrors.RemoteCertificateNameMismatch)) != 0) { LastTlsError = "certificate missing or for another host name"; return false; }
        using (X509Chain own = new X509Chain()) {
            own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
            own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
            own.ChainPolicy.ExtraStore.Add(PinnedCa);
            if (chain != null) { foreach (X509ChainElement e in chain.ChainElements) { own.ChainPolicy.ExtraStore.Add(e.Certificate); } }
            own.Build(new X509Certificate2(certificate));
            foreach (X509ChainStatus s in own.ChainStatus) {
                if (s.Status != X509ChainStatusFlags.NoError && s.Status != X509ChainStatusFlags.UntrustedRoot) { LastTlsError = "certificate chain: " + s.Status; return false; }
            }
            int n = own.ChainElements.Count;
            if (n < 2 || !string.Equals(own.ChainElements[n - 1].Certificate.Thumbprint, PinnedCa.Thumbprint, StringComparison.OrdinalIgnoreCase)) { LastTlsError = "certificate is not issued by the pinned Orbit root CA"; return false; }
            return true;
        }
    }
    // GET without proxy or redirects; the body (UTF-8, at most maxBytes) of a 200 answer, else an exception.
    public static string Get(string url, int timeoutMs, int maxBytes) {
        HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
        req.Method = "GET"; req.Proxy = null; req.AllowAutoRedirect = false; req.KeepAlive = false;
        req.Timeout = timeoutMs; req.ReadWriteTimeout = timeoutMs; req.UserAgent = "OrbitSessionHelper";
        req.ServerCertificateValidationCallback = Validate;
        using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
        using (Stream s = resp.GetResponseStream())
        using (MemoryStream ms = new MemoryStream()) {
            if ((int)resp.StatusCode != 200) { throw new WebException("HTTP " + (int)resp.StatusCode); }
            byte[] buf = new byte[8192]; int read;
            while ((read = s.Read(buf, 0, buf.Length)) > 0) {
                if (ms.Length + read > maxBytes) { throw new WebException("answer too large"); }
                ms.Write(buf, 0, read);
            }
            return Encoding.UTF8.GetString(ms.ToArray());
        }
    }
}
}
'@

function Write-HelperLog {
    param([string]$Message)
    try {
        $p = $script:HelperUpdate.LogPath
        $dir = Split-Path -Parent $p
        if (-not [IO.Directory]::Exists($dir)) { [void][IO.Directory]::CreateDirectory($dir) }
        if ([IO.File]::Exists($p) -and (New-Object IO.FileInfo($p)).Length -gt 256KB) { [IO.File]::Copy($p, "$p.1", $true); [IO.File]::Delete($p) }
        [IO.File]::AppendAllText($p, ('{0} {1}{2}' -f [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ', $Invariant), $Message, [Environment]::NewLine))
    } catch { }
}

function Read-HelperUpdateHint {
    # {dashboard, device_key} from helper-update.json in the program folder, checked; $null when missing or odd.
    try {
        $p = Join-Path $script:HelperUpdate.ProgramDir 'helper-update.json'
        if (-not [IO.File]::Exists($p) -or (New-Object IO.FileInfo($p)).Length -gt 4KB) { return $null }
        $o = [IO.File]::ReadAllText($p) | ConvertFrom-Json
        $dash = [string]$o.dashboard; $key = [string]$o.device_key
        if ($dash -notmatch '^https://[A-Za-z0-9.-]+(:\d{1,5})?$' -or $key.Length -lt 1 -or $key.Length -gt 128) { return $null }
        return @{ Dashboard = $dash; DeviceKey = $key }
    } catch { return $null }
}

function Read-HelperTriggerMarker {
    # @{ Asked = <utc or $null>; Triggered = <utc or $null> } from the shared marker; never anything else from it.
    $m = @{ Asked = $null; Triggered = $null }
    try {
        $p = $script:HelperUpdate.MarkerPath
        if (-not [IO.File]::Exists($p)) { return $m }
        $fs = [IO.File]::Open($p, 'Open', 'Read', 'ReadWrite')
        try { $buf = New-Object byte[] 512; $n = $fs.Read($buf, 0, 512) } finally { $fs.Dispose() }
        $text = [Text.Encoding]::ASCII.GetString($buf, 0, $n)
        if ($text -match 'asked=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)') { $m.Asked = ConvertFrom-Utc $Matches[1] }
        if ($text -match 'triggered=(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)') { $m.Triggered = ConvertFrom-Utc $Matches[1] }
        $limit = [datetime]::UtcNow.AddMinutes(5)   # a time in the future (edited, or a wrong clock) counts as none
        if ($m.Asked -and $m.Asked -gt $limit) { $m.Asked = $null }
        if ($m.Triggered -and $m.Triggered -gt $limit) { $m.Triggered = $null }
    } catch { }
    return $m
}

function Write-HelperTriggerMarker {
    # Overwrites the marker (the updater made it; this user may write but not create or delete it). $false on failure.
    param($Asked, $Triggered)
    try {
        $p = $script:HelperUpdate.MarkerPath
        if (-not [IO.File]::Exists($p)) { return $false }
        $text = 'asked={0} triggered={1}' -f (Format-Utc $Asked), (Format-Utc $Triggered)
        $bytes = [Text.Encoding]::ASCII.GetBytes($text.PadRight(64))
        $fs = [IO.File]::Open($p, 'Open', 'Write', 'ReadWrite')
        try { $fs.SetLength(0); $fs.Write($bytes, 0, $bytes.Length) } finally { $fs.Dispose() }
        return $true
    } catch { return $false }
}

function Import-HelperProbeType {
    if ('OrbitAgent.HelperProbe' -as [type]) { return }
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $hash = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($probeSrc))[0..7] | ForEach-Object { $_.ToString('x2') })
    $dll = Join-Path (Join-Path $env:LOCALAPPDATA 'Orbit') ("HelperProbe-{0}.dll" -f $hash)
    try {
        if (-not (Test-Path -LiteralPath $dll)) {
            New-Item -ItemType Directory -Path (Split-Path -Parent $dll) -Force | Out-Null
            Add-Type -TypeDefinition $probeSrc -Language CSharp -OutputAssembly $dll -OutputType Library
        }
        if (-not ('OrbitAgent.HelperProbe' -as [type])) { Add-Type -Path $dll }
    } catch {
        if (-not ('OrbitAgent.HelperProbe' -as [type])) { Add-Type -TypeDefinition $probeSrc -Language CSharp }
    }
}

function Invoke-HelperUpdateProbe {
    # Orbit's answer for this PC ({update, version, kind, reason}) or $null (no answer, TLS refused, bad answer).
    param($Hint, [string]$Version)
    $ca = Join-Path $script:HelperUpdate.ProgramDir 'orbit-root-ca.crt'
    if (-not [IO.File]::Exists($ca)) { return $null }
    try {
        Import-HelperProbeType
        [OrbitAgent.HelperProbe]::PinnedCa = New-Object Security.Cryptography.X509Certificates.X509Certificate2 -ArgumentList $ca
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $url = '{0}/api/agent/latest?device_key={1}&version={2}&platform=windows' -f $Hint.Dashboard, [uri]::EscapeDataString($Hint.DeviceKey), $Version
        return ([OrbitAgent.HelperProbe]::Get($url, 15000, 16384) | ConvertFrom-Json)
    } catch { return $null }
}

function Start-HelperUpdaterTask {
    # schtasks /run of the one SYSTEM task the installer lets users run. $true when the task was started.
    $exe = Join-Path $env:SystemRoot 'System32\schtasks.exe'
    $p = Start-Process -FilePath $exe -ArgumentList @('/run', '/tn', ('"{0}"' -f $script:HelperUpdate.TaskName)) -WindowStyle Hidden -Wait -PassThru
    return ($p.ExitCode -eq 0)
}

function Invoke-HelperUpdateCheck {
    # One check. Returns what happened (tests read it): no_hint, no_version, recently_asked, no_answer, no_update,
    # rate_limited, triggered, trigger_failed.
    param([datetime]$NowUtc = [datetime]::UtcNow)
    $hint = Read-HelperUpdateHint
    if (-not $hint) { return 'no_hint' }   # an updater older than 0.3.1 has not written it yet
    $installed = Get-InstalledAgentVersion
    if (-not $installed) { return 'no_version' }
    $m = Read-HelperTriggerMarker
    if ($m.Asked -and ($NowUtc - $m.Asked).TotalMinutes -lt $script:HelperUpdate.AskGapMin -and $NowUtc -ge $m.Asked) { return 'recently_asked' }
    [void](Write-HelperTriggerMarker -Asked $NowUtc -Triggered $m.Triggered)
    $offer = Invoke-HelperUpdateProbe -Hint $hint -Version $installed
    if ($null -eq $offer) { return 'no_answer' }
    $v = [string]$offer.version
    if (-not $offer.update -or $v -notmatch '^\d{1,4}\.\d{1,4}\.\d{1,6}$' -or $v -eq $installed) { return 'no_update' }
    $gap = $script:HelperUpdate.TriggerGapMin
    foreach ($t in @($m.Triggered, $script:HelperUpdate.LastTriggerUtc)) {
        if ($t -and $NowUtc -ge $t -and ($NowUtc - $t).TotalMinutes -lt $gap) { return 'rate_limited' }
    }
    $script:HelperUpdate.LastTriggerUtc = $NowUtc
    [void](Write-HelperTriggerMarker -Asked $NowUtc -Triggered $NowUtc)
    $ok = $false
    try { $ok = [bool](Start-HelperUpdaterTask) } catch { }
    Write-HelperLog ('Orbit offers agent {0} ({1}), this PC runs {2}: {3}' -f $v, $(if ($offer.kind) { $offer.kind } else { 'upgrade' }), $installed,
        $(if ($ok) { 'started the task "Orbit Agent Update" (schtasks /run)' } else { 'could not start the task "Orbit Agent Update"; it runs on its own within 15 minutes' }))
    if ($ok) { return 'triggered' } else { return 'trigger_failed' }
}

function Invoke-HelperUpdateTick {
    # From the main loop: one check when it is due, then the next in 15 minutes (+ up to 3 minutes of jitter).
    if ([datetime]::UtcNow -lt $script:HelperUpdate.NextCheckUtc) { return }
    $script:HelperUpdate.NextCheckUtc = [datetime]::UtcNow.AddSeconds(900 + (Get-Random -Minimum 0 -Maximum 180))
    try { [void](Invoke-HelperUpdateCheck) } catch { }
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
    Invoke-HelperUpdateTick   # agent update check: every 15 minutes, never throws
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
