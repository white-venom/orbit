#Requires -Version 5.1
<#
.SYNOPSIS
    After an agent update: restarts the old Orbit session helpers and tray icons in every signed-in session.

.DESCRIPTION
    People on the RDP servers and shared PCs stay signed in (disconnected / reconnected) for weeks. The session helper
    (helper\OrbitSessionHelper.ps1) and the tray app (tray\Orbit.exe) start at sign-in, so after an update those
    sessions keep running the old code: PowerShell has the old script loaded, and the old Orbit.exe keeps running
    (renamed). Helpers before 0.2.4 never notice an update, and the file-time check of 0.2.4-0.2.6 never fires for
    update packages (every file in a package carries the same fixed time).

    Run as SYSTEM right after an install (Install-Orbit.ps1 at the end of a run, updater.ps1 after an update). For every
    session with a signed-in user, active or disconnected (never session 0):
      1. finds Orbit's own processes there: powershell.exe running the INSTALLED helper\OrbitSessionHelper.ps1 with
         -File, wscript.exe running the installed helper\OrbitSessionHelper.vbs (the launcher of agents before T11),
         and Orbit.exe started from the installed tray folder (Orbit-Setup.exe is never touched);
      2. the ones started before -SinceUtc are old (default: when version.txt was written, i.e. the last install);
      3. checks that it can get the session user's token (WTSQueryUserToken) BEFORE ending anything, ends the old
         processes (only when pid and start time still match), then starts the current helper (the logon task's
         command line: "Orbit.exe /start-helper" when the installed tray is this version's, else a hidden PowerShell;
         no VBScript) and/or the tray in that session as that user (CreateProcessAsUser with the user's environment,
         no window). When a current copy already runs in that session (e.g. a helper that restarted itself), nothing
         new is started.
    No other process is ever touched. Prints one line per action; the caller logs them (install.log / update.log).
    Not running as SYSTEM, it changes nothing and says so. -DryRun only shows the plan.

.PARAMETER SinceUtc
    Processes started before this time (ISO 8601, e.g. 2026-10-05T04:30:00Z) are old.
    Default: the last write time of version.txt (written at the end of every install).
.PARAMETER DryRun
    Show what would be restarted; end and start nothing.
.PARAMETER OrbitProgramDir
    Default C:\Program Files\Orbit. Only for tests.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File "C:\Program Files\Orbit\updater\SessionRelaunch.ps1" -DryRun
#>
[CmdletBinding()]
param(
    [string]$SinceUtc,
    [switch]$DryRun,
    [string]$OrbitProgramDir
)

# ---------------------------------------------------------------- the Win32 part (kept small)
function Import-OrbitRelaunchType {
    if ('OrbitAgent.SessionLauncher' -as [type]) { return }
    $src = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

namespace OrbitAgent {
public class RelaunchSession { public int Id; public int State; public string User; public string Domain; }
public static class SessionLauncher {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct WTS_SESSION_INFO { public int SessionId; public IntPtr pWinStationName; public int State; }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct STARTUPINFO {
        public int cb; public string lpReserved; public string lpDesktop; public string lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public short wShowWindow, cbReserved2; public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct PROCESS_INFORMATION { public IntPtr hProcess, hThread; public int dwProcessId, dwThreadId; }
    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    struct TOKEN_PRIVILEGES1 { public int Count; public long Luid; public int Attributes; }

    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSEnumerateSessionsW(IntPtr server, int reserved, int version, out IntPtr info, out int count);
    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSQuerySessionInformationW(IntPtr server, int sessionId, int infoClass, out IntPtr buffer, out int bytes);
    [DllImport("wtsapi32.dll")] static extern void WTSFreeMemory(IntPtr p);
    [DllImport("wtsapi32.dll", SetLastError = true)] static extern bool WTSQueryUserToken(int sessionId, out IntPtr token);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll")] static extern int WaitForSingleObject(IntPtr h, int ms);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool GetExitCodeProcess(IntPtr h, out uint code);
    [DllImport("userenv.dll", SetLastError = true)] static extern bool CreateEnvironmentBlock(out IntPtr env, IntPtr token, bool inherit);
    [DllImport("userenv.dll", SetLastError = true)] static extern bool DestroyEnvironmentBlock(IntPtr env);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CreateProcessAsUserW(IntPtr token, string app, StringBuilder cmd, IntPtr pa, IntPtr ta, bool inherit,
        int flags, IntPtr env, string dir, ref STARTUPINFO si, out PROCESS_INFORMATION pi);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool OpenProcessToken(IntPtr process, int access, out IntPtr token);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool LookupPrivilegeValueW(string system, string name, out long luid);
    [DllImport("advapi32.dll", SetLastError = true)]
    static extern bool AdjustTokenPrivileges(IntPtr token, bool disableAll, ref TOKEN_PRIVILEGES1 state, int length, IntPtr previous, IntPtr returnLength);

    const int CREATE_UNICODE_ENVIRONMENT = 0x400, CREATE_NO_WINDOW = 0x08000000, CREATE_BREAKAWAY_FROM_JOB = 0x01000000;
    const int WTSUserName = 5, WTSDomainName = 7;

    static string QStr(int id, int cls) {
        IntPtr buf; int bytes;
        if (!WTSQuerySessionInformationW(IntPtr.Zero, id, cls, out buf, out bytes)) return null;
        try { string s = Marshal.PtrToStringUni(buf); return string.IsNullOrEmpty(s) ? null : s; }
        finally { WTSFreeMemory(buf); }
    }

    // Sessions with a signed-in user (active, disconnected, ...); never session 0 or the listener.
    public static RelaunchSession[] Sessions() {
        List<RelaunchSession> list = new List<RelaunchSession>();
        IntPtr p; int count;
        if (!WTSEnumerateSessionsW(IntPtr.Zero, 0, 1, out p, out count)) return list.ToArray();
        try {
            int size = Marshal.SizeOf(typeof(WTS_SESSION_INFO));
            for (int i = 0; i < count; i++) {
                WTS_SESSION_INFO si = (WTS_SESSION_INFO)Marshal.PtrToStructure(new IntPtr(p.ToInt64() + i * size), typeof(WTS_SESSION_INFO));
                if (si.SessionId == 0 || si.State == 6) continue;
                string user = QStr(si.SessionId, WTSUserName);
                if (user == null) continue;
                list.Add(new RelaunchSession { Id = si.SessionId, State = si.State, User = user, Domain = QStr(si.SessionId, WTSDomainName) });
            }
        } finally { WTSFreeMemory(p); }
        return list.ToArray();
    }

    // 0 when this process can get the session's signed-in user token (needs SYSTEM), else the Windows error code.
    public static int TestToken(int sessionId) {
        IntPtr t;
        if (!WTSQueryUserToken(sessionId, out t)) return Marshal.GetLastWin32Error();
        CloseHandle(t);
        return 0;
    }

    static void EnablePrivilege(string name) {
        IntPtr t;
        if (!OpenProcessToken(GetCurrentProcess(), 0x28, out t)) return;   // TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY
        try {
            long luid;
            if (!LookupPrivilegeValueW(null, name, out luid)) return;
            TOKEN_PRIVILEGES1 tp = new TOKEN_PRIVILEGES1 { Count = 1, Luid = luid, Attributes = 2 };   // SE_PRIVILEGE_ENABLED
            AdjustTokenPrivileges(t, false, ref tp, Marshal.SizeOf(typeof(TOKEN_PRIVILEGES1)), IntPtr.Zero, IntPtr.Zero);
        } finally { CloseHandle(t); }
    }

    // Starts a command line in the session, as its signed-in user, on that user's desktop, with the user's own
    // environment and no window. Does not wait. Returns the new process id, or minus the Windows error code.
    public static int Start(int sessionId, string commandLine, string workDir) { return Start(sessionId, commandLine, workDir, 0); }

    // The exit code of the process the last Start(..., waitMs > 0) began, when it ended within waitMs; -1 while it was
    // still running (or when it was not waited for).
    public static int LastExit = -1;

    // As above; with waitMs > 0 it waits up to that long for the new process to end and keeps its exit code in LastExit.
    public static int Start(int sessionId, string commandLine, string workDir, int waitMs) {
        LastExit = -1;
        EnablePrivilege("SeAssignPrimaryTokenPrivilege");
        EnablePrivilege("SeIncreaseQuotaPrivilege");
        IntPtr token;
        if (!WTSQueryUserToken(sessionId, out token)) return -Marshal.GetLastWin32Error();
        IntPtr env = IntPtr.Zero;
        try {
            if (!CreateEnvironmentBlock(out env, token, false)) env = IntPtr.Zero;
            STARTUPINFO si = new STARTUPINFO();
            si.cb = Marshal.SizeOf(typeof(STARTUPINFO));
            si.lpDesktop = "winsta0\\default";
            PROCESS_INFORMATION pi;
            int flags = CREATE_NO_WINDOW | (env != IntPtr.Zero ? CREATE_UNICODE_ENVIRONMENT : 0);
            // Out of the caller's job when Windows allows it, so the new process outlives the update task.
            bool ok = CreateProcessAsUserW(token, null, new StringBuilder(commandLine), IntPtr.Zero, IntPtr.Zero, false,
                flags | CREATE_BREAKAWAY_FROM_JOB, env, workDir, ref si, out pi);
            if (!ok && Marshal.GetLastWin32Error() == 5)
                ok = CreateProcessAsUserW(token, null, new StringBuilder(commandLine), IntPtr.Zero, IntPtr.Zero, false,
                    flags, env, workDir, ref si, out pi);
            if (!ok) return -Marshal.GetLastWin32Error();
            CloseHandle(pi.hThread);
            if (waitMs > 0 && WaitForSingleObject(pi.hProcess, waitMs) == 0) {
                uint code;
                if (GetExitCodeProcess(pi.hProcess, out code)) LastExit = unchecked((int)code);
            }
            CloseHandle(pi.hProcess);
            return pi.dwProcessId;
        } finally {
            if (env != IntPtr.Zero) DestroyEnvironmentBlock(env);
            CloseHandle(token);
        }
    }
}
}
'@
    # Run as a script, OrbitCommon's Import-OrbitType caches the DLL in the admin-only C:\ProgramData\Orbit\cache.
    if (Get-Command -Name Import-OrbitType -CommandType Function -ErrorAction SilentlyContinue) { Import-OrbitType -Name 'OrbitAgent.SessionLauncher' -Source $src }
    else { Add-Type -TypeDefinition $src -Language CSharp }
}

# ---------------------------------------------------------------- pure logic (unit-tested with fake lists)
function ConvertTo-OrbitRelaunchUtc {
    # An ISO 8601 text or a DateTime -> UTC DateTime; $null when it is not a time.
    param($Value)
    if ($null -eq $Value) { return $null }
    if ($Value -is [datetime]) { return $Value.ToUniversalTime() }
    $styles = [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal
    $d = [datetime]::MinValue
    if ([datetime]::TryParse([string]$Value, [Globalization.CultureInfo]::InvariantCulture, $styles, [ref]$d)) { return $d }
    return $null
}

function Format-OrbitRelaunchTime {
    param($Utc)
    if ($null -eq $Utc) { return 'unknown time' }
    return ([datetime]$Utc).ToString('yyyy-MM-dd HH:mm', [Globalization.CultureInfo]::InvariantCulture) + ' UTC'
}

function Get-OrbitRelaunchPaths {
    # The installed files the logon tasks start.
    param([Parameter(Mandatory = $true)][string]$ProgramDir)
    $pd = [IO.Path]::GetFullPath($ProgramDir).TrimEnd('\')
    return [pscustomobject]@{
        ProgramDir = $pd
        HelperPs1  = Join-Path $pd 'helper\OrbitSessionHelper.ps1'
        HelperVbs  = Join-Path $pd 'helper\OrbitSessionHelper.vbs'   # only to recognise the launcher of older agents
        TrayDir    = (Join-Path $pd 'tray') + '\'
        TrayExe    = Join-Path $pd 'tray\Orbit.exe'
        VersionFile = Join-Path $pd 'version.txt'
    }
}

function Test-OrbitRelaunchTrayLauncher {
    # True when the installed Orbit.exe can start the helper ("/start-helper", T11): its file version is the installed
    # version (version.txt) or newer. An older tray (a package without one) would show an icon instead.
    param([Parameter(Mandatory = $true)]$Paths)
    try {
        if (-not (Test-Path -LiteralPath $Paths.TrayExe -PathType Leaf) -or -not (Test-Path -LiteralPath $Paths.VersionFile -PathType Leaf)) { return $false }
        $installed = ([IO.File]::ReadAllText($Paths.VersionFile)).Trim()
        if ($installed -notmatch '^\d{1,4}\.\d{1,4}\.\d{1,6}$') { return $false }
        $fv = (Get-Item -LiteralPath $Paths.TrayExe).VersionInfo
        return ((New-Object Version($fv.FileMajorPart, $fv.FileMinorPart, $fv.FileBuildPart)) -ge [version]$installed)
    } catch { return $false }
}

function Get-OrbitRelaunchKind {
    # 'helper', 'tray' or $null for one process ({Name, CommandLine, Path}). Only Orbit's own installed programs:
    # a copy of the helper elsewhere (a test run), Orbit-Setup.exe or any other program is never matched.
    param($Process, $Paths)
    $name = ([string]$Process.Name).ToLowerInvariant()
    $cmd = [string]$Process.CommandLine
    if ($name -eq 'powershell.exe') {
        if ($cmd -match ('(?i)(^|\s)-File\s+"?' + [regex]::Escape($Paths.HelperPs1) + '"?(\s|$)')) { return 'helper' }
        return $null
    }
    if ($name -eq 'wscript.exe') {
        if ($cmd -and $cmd.IndexOf($Paths.HelperVbs, [StringComparison]::OrdinalIgnoreCase) -ge 0) { return 'helper' }
        return $null
    }
    if ($name -eq 'orbit.exe') {
        # "Orbit.exe /start-helper" only starts the helper and ends at once: not a tray icon.
        if ($cmd -match '(?i)\s[/-]start-helper(\s|$)') { return $null }
        # Orbit.exe, or the old copy an update renamed while it ran (Orbit.exe.old-<id>), in the tray folder itself.
        $path = [string]$Process.Path
        if ($path -and $path.StartsWith($Paths.TrayDir, [StringComparison]::OrdinalIgnoreCase)) {
            $leaf = $path.Substring($Paths.TrayDir.Length)
            if ($leaf -notmatch '\\' -and $leaf -match '^(?i)Orbit\.exe(\.old-[A-Za-z0-9]+)?$') { return 'tray' }
        }
    }
    return $null
}

function Get-OrbitRelaunchPlan {
    # Pure: what to end and what to start, per session and kind. No system calls.
    #   -Processes {Pid, Name, CommandLine, Path, SessionId, StartedUtc ([datetime] UTC or $null)}
    #   -Sessions  session id -> "DOMAIN\user" of its signed-in user (sessions without a user are not in it)
    # Returns {SessionId, User, Kind, EndProcs, Start, Skip} for every session/kind that has an old process.
    # A process without a start time is never ended (it counts as current).
    param([object[]]$Processes, [hashtable]$Sessions, [Parameter(Mandatory = $true)][datetime]$SinceUtc, [Parameter(Mandatory = $true)]$Paths)
    if ($null -eq $Sessions) { $Sessions = @{} }
    $since = $SinceUtc.ToUniversalTime()
    $groups = @{}
    foreach ($p in @($Processes)) {
        if ($null -eq $p) { continue }
        $kind = Get-OrbitRelaunchKind -Process $p -Paths $Paths
        if (-not $kind) { continue }
        $sid = [int]$p.SessionId
        $key = '{0}|{1}' -f $sid, $kind
        if (-not $groups.ContainsKey($key)) { $groups[$key] = @{ Session = $sid; Kind = $kind; Old = New-Object System.Collections.ArrayList; Current = 0 } }
        $g = $groups[$key]
        $started = ConvertTo-OrbitRelaunchUtc $p.StartedUtc
        if ($null -ne $started -and $started -lt $since) { [void]$g.Old.Add($p) } else { $g.Current++ }
    }
    $plan = New-Object System.Collections.ArrayList
    foreach ($g in @($groups.Values | Sort-Object -Property @{ Expression = { $_.Session } }, @{ Expression = { $_.Kind } })) {
        if ($g.Old.Count -eq 0) { continue }
        $user = $null
        if ($Sessions.ContainsKey($g.Session)) { $user = [string]$Sessions[$g.Session] }
        $skip = $null
        if ($g.Session -le 0) { $skip = 'session 0 (Windows services) is never touched' }
        elseif (-not $user) { $skip = 'no signed-in user in this session' }
        [void]$plan.Add([pscustomobject]@{
            SessionId = $g.Session; User = $user; Kind = $g.Kind
            EndProcs = @($g.Old); Start = ($g.Current -eq 0); Skip = $skip
        })
    }
    return @($plan)
}

function Get-OrbitRelaunchCommandLine {
    # The command line the logon tasks use (Install-Orbit.ps1, Register-OrbitTasks / Install-OrbitTray); $null when the
    # installed file is missing. The helper: "Orbit.exe /start-helper" (no window, no VBScript) when the installed tray
    # can do it (-TrayLaunches; default: Test-OrbitRelaunchTrayLauncher), else a hidden PowerShell.
    param([Parameter(Mandatory = $true)][string]$Kind, [Parameter(Mandatory = $true)]$Paths, [string]$SystemRoot = $env:SystemRoot, $TrayLaunches)
    if ($Kind -eq 'tray') {
        if (Test-Path -LiteralPath $Paths.TrayExe -PathType Leaf) { return ('"{0}"' -f $Paths.TrayExe) }
        return $null
    }
    if (-not (Test-Path -LiteralPath $Paths.HelperPs1 -PathType Leaf)) { return $null }
    if ($null -eq $TrayLaunches) { $TrayLaunches = Test-OrbitRelaunchTrayLauncher -Paths $Paths }
    if ($TrayLaunches -and (Test-Path -LiteralPath $Paths.TrayExe -PathType Leaf)) { return ('"{0}" /start-helper' -f $Paths.TrayExe) }
    $ps = Join-Path $SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    return ('"{0}" -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{1}"' -f $ps, $Paths.HelperPs1)
}

function Invoke-OrbitRelaunchPlan {
    # Carries out a plan. -Actions holds the system calls (tests pass fakes):
    #   TestToken      { param($SessionId) }              -> 0 when a program can be started as the session's user
    #   StopProcess    { param($Process) }                -> $true when that process is gone
    #   StartInSession { param($SessionId, $CommandLine) } -> the new process id, or minus a Windows error code
    # The token is checked before anything is ended, so a session never loses its helper when nothing can be started.
    param([object[]]$Plan, [Parameter(Mandatory = $true)]$Paths, [hashtable]$Actions, [switch]$DryRun)
    $lines = New-Object System.Collections.Generic.List[string]
    $tokens = @{}
    $restarted = 0; $left = 0
    foreach ($item in @($Plan)) {
        if ($null -eq $item) { continue }
        $what = if ($item.Kind -eq 'helper') { 'session helper' } else { 'tray icon' }
        $who = 'session {0}' -f $item.SessionId
        if ($item.User) { $who += ' ({0})' -f $item.User }
        $procs = @($item.EndProcs)
        $old = ($procs | ForEach-Object { 'process {0} from {1}' -f $_.Pid, (Format-OrbitRelaunchTime (ConvertTo-OrbitRelaunchUtc $_.StartedUtc)) }) -join ', '
        if ($item.Skip) { $lines.Add(('{0}: old {1} ({2}) left running: {3}' -f $who, $what, $old, $item.Skip)); $left++; continue }
        $cmd = Get-OrbitRelaunchCommandLine -Kind $item.Kind -Paths $Paths
        if (-not $cmd) { $lines.Add(('{0}: old {1} ({2}) left running: the installed file is missing' -f $who, $what, $old)); $left++; continue }
        if ($DryRun) {
            $then = if ($item.Start) { 'start the current one' } else { 'not start another (a current one runs)' }
            $lines.Add(('{0}: would end the old {1} ({2}) and {3}' -f $who, $what, $old, $then)); continue
        }
        if (-not $tokens.ContainsKey($item.SessionId)) {
            $code = -1
            try { $code = [int](& $Actions.TestToken $item.SessionId) } catch { $code = -1 }
            $tokens[$item.SessionId] = $code
        }
        if ($tokens[$item.SessionId] -ne 0) {
            $lines.Add(('{0}: old {1} ({2}) left running: no program can be started as this user (Windows error {3}); it is replaced at the next sign-in' -f $who, $what, $old, $tokens[$item.SessionId]))
            $left++; continue
        }
        $gone = @(); $stuck = @()
        foreach ($p in $procs) {
            $ok = $false
            try { $ok = [bool](& $Actions.StopProcess $p) } catch { $ok = $false }
            if ($ok) { $gone += $p.Pid } else { $stuck += $p.Pid }
        }
        if ($gone.Count -eq 0) {
            $lines.Add(('{0}: could not end the old {1} ({2}); left running' -f $who, $what, $old)); $left++; continue
        }
        $stuckText = if ($stuck.Count) { '; could not end process ' + ($stuck -join ', ') } else { '' }
        if (-not $item.Start) {
            $lines.Add(('{0}: ended the old {1} (process {2}); a current one already runs{3}' -f $who, $what, ($gone -join ', '), $stuckText)); $restarted++; continue
        }
        $newPid = 0
        $viaTray = ($item.Kind -eq 'helper' -and $cmd -match '(?i)\s/start-helper$')
        # "Orbit.exe /start-helper" ends at once: wait up to 10 s for it (the third argument), so an exit with an error is seen.
        try { $newPid = [int](& $Actions.StartInSession $item.SessionId $cmd $(if ($viaTray) { 10000 } else { 0 })) } catch { $newPid = -1 }
        $why = $null
        if ($viaTray -and $newPid -le 0) { $why = 'would not start' }
        elseif ($viaTray -and $Actions.ContainsKey('LastExit')) {
            # N6: Orbit.exe started but ended with an error within 10 s (an antivirus stopped it, a broken copy): no helper yet.
            $code = $null
            try { $code = & $Actions.LastExit } catch { $code = $null }
            if ($null -ne $code -and [int]$code -ne 0 -and [int]$code -ne -1) { $why = ('ended with error {0}' -f [int]$code) }
        }
        if ($why) {
            # T11: the hidden PowerShell launch instead. The helper's own mutex keeps it to one helper per session.
            $ps = Get-OrbitRelaunchCommandLine -Kind helper -Paths $Paths -TrayLaunches $false
            $newPid = 0
            if ($ps) { try { $newPid = [int](& $Actions.StartInSession $item.SessionId $ps 0) } catch { $newPid = -1 } }
            if ($newPid -gt 0) { $stuckText += " (Orbit.exe ${why}: started with PowerShell)" }
        }
        if ($newPid -gt 0) {
            $lines.Add(('{0}: {1} restarted with the current files (ended process {2}, started process {3}){4}' -f $who, $what, ($gone -join ', '), $newPid, $stuckText))
            $restarted++
        } else {
            $lines.Add(('{0}: ended the old {1} (process {2}) but could not start the current one (Windows error {3}); it starts at the next sign-in{4}' -f $who, $what, ($gone -join ', '), (-$newPid), $stuckText))
            $left++
        }
    }
    if (-not $DryRun -and ($restarted + $left) -gt 0) { $lines.Add(('{0} restarted, {1} left as they were' -f $restarted, $left)) }
    return @($lines)
}

# ---------------------------------------------------------------- the real system
function Get-OrbitRelaunchProcesses {
    # The candidates by name, from WMI: pid, name, command line, program path, session, start time (UTC).
    $list = New-Object System.Collections.ArrayList
    $filter = "Name='powershell.exe' OR Name='wscript.exe' OR Name='Orbit.exe'"
    # Agent 0.7.8: with a hard time limit when OrbitCommon is loaded (it is, when this runs as a script).
    $rows = if (Get-Command Get-OrbitCim -CommandType Function -ErrorAction SilentlyContinue) { @(Get-OrbitCim -ClassName Win32_Process -Filter $filter -TimeoutSec 15) }
            else { @(Get-CimInstance -ClassName Win32_Process -Filter $filter -OperationTimeoutSec 15 -ErrorAction Stop) }
    foreach ($p in $rows) {
        $started = $null
        if ($p.CreationDate) { $started = ([datetime]$p.CreationDate).ToUniversalTime() }
        [void]$list.Add([pscustomobject]@{
            Pid = [int]$p.ProcessId; Name = [string]$p.Name; CommandLine = [string]$p.CommandLine
            Path = [string]$p.ExecutablePath; SessionId = [int]$p.SessionId; StartedUtc = $started
        })
    }
    return @($list)
}

function Stop-OrbitRelaunchProcess {
    # Ends one process, but only while it is still the same one (pid AND start time), so a reused pid is never hit.
    # $true when it is gone afterwards.
    param([Parameter(Mandatory = $true)]$Process)
    $p = $null
    try { $p = [Diagnostics.Process]::GetProcessById([int]$Process.Pid) } catch { return $true }   # already gone
    try {
        $want = ConvertTo-OrbitRelaunchUtc $Process.StartedUtc
        $have = $null
        try { $have = $p.StartTime.ToUniversalTime() } catch { $have = $null }
        if ($null -eq $want -or $null -eq $have) { return $false }                           # can't tell: leave it
        if ([math]::Abs(($have - $want).TotalSeconds) -gt 2) { return $true }               # another process now
        try { $p.Kill() } catch { }
        return $p.WaitForExit(10000)
    } catch {
        return $false
    } finally { $p.Dispose() }
}

function Invoke-OrbitSessionRelaunch {
    # The whole step; returns the lines to log. Tests pass -Processes / -Sessions / -Actions / -IsSystem fakes.
    param(
        [Parameter(Mandatory = $true)]$Paths,
        [Parameter(Mandatory = $true)][datetime]$SinceUtc,
        [switch]$DryRun,
        [object[]]$Processes,
        [hashtable]$Sessions,
        [hashtable]$Actions,
        $IsSystem
    )
    if ($null -eq $Processes) { $Processes = @(Get-OrbitRelaunchProcesses) }
    $old = @(Get-OrbitRelaunchPlan -Processes $Processes -Sessions @{} -SinceUtc $SinceUtc -Paths $Paths)
    if ($old.Count -eq 0) { return @(('nothing to restart (no Orbit session helper or tray icon started before {0})' -f (Format-OrbitRelaunchTime $SinceUtc.ToUniversalTime()))) }
    if ($null -eq $IsSystem) { $IsSystem = [Security.Principal.WindowsIdentity]::GetCurrent().IsSystem }
    if (-not $IsSystem -and -not $DryRun) {
        $n = 0; foreach ($i in $old) { if ($i.SessionId -gt 0) { $n += @($i.EndProcs).Count } }
        return @(('{0} old session helper / tray process(es) keep running until their users sign in again: starting a program in another user''s session needs SYSTEM (the updater does it)' -f $n))
    }
    if ($null -eq $Sessions) {
        Import-OrbitRelaunchType
        $Sessions = @{}
        foreach ($s in [OrbitAgent.SessionLauncher]::Sessions()) {
            $Sessions[[int]$s.Id] = $(if ($s.Domain) { '{0}\{1}' -f $s.Domain, $s.User } else { [string]$s.User })
        }
    }
    if ($null -eq $Actions) {
        Import-OrbitRelaunchType
        $workDir = Join-Path $env:SystemRoot 'System32'
        $Actions = @{
            TestToken      = { param($SessionId) [OrbitAgent.SessionLauncher]::TestToken([int]$SessionId) }
            StopProcess    = { param($Process) Stop-OrbitRelaunchProcess -Process $Process }
            StartInSession = { param($SessionId, $CommandLine, $WaitMs = 0) [OrbitAgent.SessionLauncher]::Start([int]$SessionId, [string]$CommandLine, $workDir, [int]$WaitMs) }.GetNewClosure()
            LastExit       = { [OrbitAgent.SessionLauncher]::LastExit }
        }
    }
    $plan = @(Get-OrbitRelaunchPlan -Processes $Processes -Sessions $Sessions -SinceUtc $SinceUtc -Paths $Paths)
    return @(Invoke-OrbitRelaunchPlan -Plan $plan -Paths $Paths -Actions $Actions -DryRun:$DryRun)
}

# ---------------------------------------------------------------- main
# Dot-sourced (tests): define the functions only.
if ($MyInvocation.InvocationName -eq '.') { return }

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$prefix = 'Session relaunch: '
try {
    . (Join-Path (Split-Path -Parent $PSScriptRoot) 'collectors\OrbitCommon.ps1')   # Import-OrbitType (cached, admin-only folder)
} catch { }
try {
    if (-not $OrbitProgramDir) { $OrbitProgramDir = Join-Path $env:ProgramFiles 'Orbit' }
    $paths = Get-OrbitRelaunchPaths -ProgramDir $OrbitProgramDir
    if ($SinceUtc) {
        $since = ConvertTo-OrbitRelaunchUtc $SinceUtc
        if ($null -eq $since) { throw "-SinceUtc '$SinceUtc' is not a time" }
    } else {
        $vf = Join-Path $paths.ProgramDir 'version.txt'
        if (-not (Test-Path -LiteralPath $vf)) { throw "no $vf (Orbit is not installed here); give -SinceUtc" }
        $since = [IO.File]::GetLastWriteTimeUtc($vf)
    }
    foreach ($l in @(Invoke-OrbitSessionRelaunch -Paths $paths -SinceUtc $since -DryRun:$DryRun)) { Write-Output ($prefix + $l) }
    exit 0
} catch {
    Write-Output ('{0}failed: {1}' -f $prefix, $_.Exception.Message)
    exit 1
}
