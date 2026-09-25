# OrbitSessionHelper.ps1 - runs hidden inside every user session (started at logon by the
# scheduled task "Orbit\Orbit Session Helper", via OrbitSessionHelper.vbs so no window flashes).
#
# Every 30 s it writes C:\ProgramData\Orbit\idle\<session_id>.json (atomic: temp file + replace):
#   {user, session_id, last_input_at, idle_seconds, helper_pid, foreground:{pid,name,title}|null,
#    windows:[{pid,title}], written_at}
# - last_input_at comes from GetLastInputInfo (only readable inside the user's own session).
# - windows/foreground give window titles for orbit.sessions (a service cannot read them).
# The collectors idle.ps1 and sessions.ps1 read these files.
#
# Low impact: below-normal priority, one short burst every 30 s, one instance per session.
# Screenshots are Phase 2 - see the TODO hook at the bottom of the loop.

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

function Write-Atomic {
    param([string]$Path, [string]$Text)
    $tmp = '{0}.{1}.tmp' -f $Path, $PID
    [IO.File]::WriteAllText($tmp, $Text, (New-Object Text.UTF8Encoding($false)))
    try {
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($tmp, $Path, $null) } else { [IO.File]::Move($tmp, $Path) }
    } catch {
        try { [IO.File]::Delete($tmp) } catch { }
        throw
    }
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

while ($true) {
    try {
        $idleMs = [OrbitAgent.SessionHelper]::IdleMs()
        $now = [datetime]::UtcNow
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
            foreground    = $fg
            windows       = $wins
            written_at    = $now.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
        }
        $json = ConvertTo-Json -InputObject $doc -Depth 4 -Compress
        try { Write-Atomic -Path $target -Text $json }
        catch {
            # Someone else owns <session_id>.json (should not happen): use a private file name instead.
            $target = Join-Path $OutputDir ('{0}-{1}.json' -f $sessionId, [guid]::NewGuid().ToString('N'))
            Write-Atomic -Path $target -Text $json
        }

        # TODO(phase 2): screenshot hook.
        # Check for a request file (e.g. <OutputDir>\..\shots\<session_id>.request written by the agent
        # side), capture the screen of THIS session with System.Drawing (CopyFromScreen), save a
        # downscaled JPEG and upload it to the Orbit server. Only a helper inside the session can see
        # the session's desktop, which is why this lives here.
        # Invoke-OrbitScreenshotHook -SessionId $sessionId
    } catch {
        # Never crash the loop; the collectors treat a stale file as "no data".
    }
    if ($Once) { break }
    Start-Sleep -Seconds $IntervalSeconds
}

if ($created) { try { $mutex.ReleaseMutex() } catch { } }
