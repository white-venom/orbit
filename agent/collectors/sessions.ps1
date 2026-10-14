# sessions.ps1 - Zabbix keys orbit.users (every 60s, every Windows PC and server) and
#                orbit.sessions (every 60s, RDP servers only; the older, array-only form).
# Lists user sessions via the WTS API (WTSEnumerateSessions + WTSQuerySessionInformation) and what
# each logged-in user is using: CPU, RAM, process I/O, GPU and open TCP connections.
# Feeds DeviceDetail.users, DeviceSummary.users_count, RdpSession (live), /rdp/servers, req 3, 9, 19.
#
# -Users (orbit.users): one JSON object
#   {v, collected_at, cpu_count, mem_total_mb, gpu, cpu_window_s, cpu_note, users:[
#     {session_id, username, domain, state, winstation, client_name, client_ip, logon_at, connect_at,
#      disconnect_at, last_input_at, idle_seconds, cpu_pct, mem_mb, process_count, disk_read_bps,
#      disk_write_bps, gpu_pct, connections, top_apps:[{name,count,cpu_pct,mem_mb}], foreground,
#      helper_version (0.3.0: the session helper's agent version, null when unknown),
#      processes:[{name,title,cpu_pct,mem_mb,count}],
#      screens (from the session helper; null for old helpers): [{w,h,primary}]}]}
# no switch (orbit.sessions): the same user entries as a bare JSON array (backward compatible).
#
# state: active | idle (active but idle > 15 min) | disconnected.
# Session 0 (services) and listener sessions are excluded, as are sessions with no user.
# cpu_pct = average % of the whole machine since the previous run (about 60 s). When the previous run left no
#   usable sample (first run, cache file not readable / writable, runs < 5 s or > 15 min apart) the script
#   samples twice -SampleMs apart (1.5 s) in the same run instead. cpu_window_s = the seconds measured over;
#   cpu_note = why the previous run's sample was not used (null when it was), e.g. "sample not saved: ...".
# disk_*_bps = bytes/s from the process I/O counters (all file and device I/O, like the "IO Data Bytes"
#   perf counter), over the same window. gpu_pct = busiest GPU engine used by the session's processes
#   ("GPU Engine" perf counters, Task Manager style), null when the PC has no such counters.
# connections = established TCP connections owned by the session's processes (loopback excluded).
#   It is a proxy for network activity: Windows has no reliable per-user byte counter.
# Window titles come from the session helper file (a service in session 0 cannot read other
# sessions' window titles); a helper file counts only for a session of the user who owns it and is named in it.
# Runs as LocalSystem in production; as a normal user some fields
# (CPU/I/O of other users' processes) can be empty. Read-only apart from its own cache files.
# When orbit.users ran less than 90 s ago, orbit.sessions reuses that result instead of measuring again.
#
# Time budget (a big RDP server with 30+ users used to run into the item timeout and lose the whole list):
#   1. The session list (WTS: user, state, client name / IP, logon time, idle time) is read first and is always printed.
#   2. Per-user CPU / RAM / disk / GPU / connections / apps are added only while the run is inside $BudgetMs
#      (20 s). Sessions that did not get their turn show the values of the previous run (data_age_s = how old);
#      the doc has partial = true and cpu_note says what was cut.
#   3. The GPU counters (the slowest part: one instance per process and engine) are read in a helper thread with a
#      time limit, for the session processes only; a slow read is skipped for 10 minutes.
#   4. A watchdog thread prints the session list alone after $HardMs (24 s) and ends the process, whatever happens.
#   5. Only one run at a time (mutex): the second one waits for the first and reuses its result.

# -BudgetMs / -HardMs: the time budget (see "Time budget" above). The -Test* switches add fake delays; used by
# agent\tests\Test-SessionsBudget.ps1 only.
param([int]$IdleThresholdSeconds = 900, [string]$IdleDir, [switch]$Users, [switch]$NoReuse, [int]$SampleMs = 1500,
      [int]$BudgetMs = 20000, [int]$HardMs = 24000, [int]$TestGpuDelayMs = 0, [int]$TestProcDelayMs = 0, [int]$TestSessionDelayMs = 0)

# Time budget (this script must never run into the Zabbix item timeout, even on a 30-user RDP server).
$Clock = [Diagnostics.Stopwatch]::StartNew()

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

$MaxJson = 60000
$ProcessBudgetMs = 6000       # process list (handles, times, I/O) stops here and returns what it has
$GpuTimeoutMs = 6000          # one GPU counter read; slower = skipped, and not tried again for $GpuSkipSeconds
$GpuSkipSeconds = 600
$MaxApps = 40                 # apps listed per user (biggest memory first)
$lastFile = Join-Path (Get-OrbitCacheDir) 'users-last.json'

# ---- Reuse a fresh result (RDP servers poll both keys; both write the same file) ----------------
function Send-LastResult { param([double]$MaxAge)
    try {
        $fi = New-Object IO.FileInfo($lastFile)
        if ($fi.Exists -and ([datetime]::UtcNow - $fi.LastWriteTimeUtc).TotalSeconds -lt $MaxAge) {
            $txt = [IO.File]::ReadAllText($lastFile)
            if ($Users) { [Console]::Out.Write($txt); exit 0 }
            $i = $txt.IndexOf('"users":[')
            if ($i -gt 0 -and $txt.EndsWith(']}')) { [Console]::Out.Write($txt.Substring($i + 8, $txt.Length - $i - 9)); exit 0 }
        }
    } catch { }
}
if (-not $NoReuse) { Send-LastResult $(if ($Users) { 10 } else { 90 }) }

# Only one run at a time: orbit.users and orbit.sessions used to measure side by side on a busy server and slow each
# other down. The second run waits for the first (it then reuses its result); when the first does not finish in time,
# the second answers from the last result (up to 15 min old) instead of piling up.
$lock = $null
if (-not $NoReuse) {
    try {
        $lock = New-Object System.Threading.Mutex($false, 'Global\OrbitSessionsCollector')
        $got = $false; $w = [Diagnostics.Stopwatch]::StartNew()
        try { $got = $lock.WaitOne([int]($BudgetMs * 0.6)) } catch [System.Threading.AbandonedMutexException] { $got = $true }
        if (-not $got) { $lock = $null; Send-LastResult 900 }
        elseif ($w.ElapsedMilliseconds -gt 300) { Send-LastResult 30 }
    } catch { $lock = $null }
}

$src = @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;

namespace OrbitAgent {
public class WtsSession {
    public int SessionId; public int State; public string WinStation; public string User; public string Domain;
    public string ClientName; public string ClientIp;
    public long ConnectTime; public long DisconnectTime; public long LastInputTime; public long LogonTime; public long CurrentTime;
}
public class ProcInfo {
    public int Pid; public int SessionId; public string Name; public long WorkingSet; public double CpuMs = -1; public long StartTicks;
    public long ReadBytes = -1; public long WriteBytes = -1;
}
public class GpuSample { public int Pid; public string Engine; public string Instance; public long Raw; }
public class GpuRead { public long Ts; public GpuSample[] Samples; }
// Output guard: the result is printed once. If the main script is stuck, a background thread prints the fallback
// (the session list) after the hard time limit and ends the process, so Zabbix never runs into its item timeout.
public static class Guard {
    static readonly object L = new object();
    [DllImport("kernel32.dll")] static extern void ExitProcess(uint code);
    static string fallback = null;
    static bool done = false;
    public static void SetFallback(string t) { lock (L) { fallback = t; } }
    public static bool Emit(string t) {
        lock (L) {
            if (done) return false;
            done = true;
            Console.Out.Write(t); Console.Out.Flush();
            return true;
        }
    }
    public static void Start(int ms) {
        var th = new System.Threading.Thread(delegate() {
            System.Threading.Thread.Sleep(ms);
            lock (L) {
                if (done) return;
                done = true;
                if (fallback != null) { Console.Out.Write(fallback); Console.Out.Flush(); }
            }
            ExitProcess(0);                                              // not Environment.Exit: it waits for the stuck script thread
        });
        th.IsBackground = true; th.Start();
    }
}
public static class Wts {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct WTS_SESSION_INFO { public int SessionId; public IntPtr pWinStationName; public int State; }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct WTSINFO {
        public int State; public int SessionId;
        public int IncomingBytes, OutgoingBytes, IncomingFrames, OutgoingFrames, IncomingCompressedBytes, OutgoingCompressedBytes;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string WinStationName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 17)] public string Domain;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 21)] public string UserName;
        public long ConnectTime, DisconnectTime, LastInputTime, LogonTime, CurrentTime;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct WTS_CLIENT_ADDRESS { public int AddressFamily; [MarshalAs(UnmanagedType.ByValArray, SizeConst = 20)] public byte[] Address; }

    [StructLayout(LayoutKind.Sequential)]
    struct IO_COUNTERS { public ulong ReadOps, WriteOps, OtherOps, ReadBytes, WriteBytes, OtherBytes; }

    [StructLayout(LayoutKind.Sequential)]
    class MEMORYSTATUSEX {
        public uint dwLength = 64; public uint dwMemoryLoad;
        public ulong ullTotalPhys, ullAvailPhys, ullTotalPageFile, ullAvailPageFile, ullTotalVirtual, ullAvailVirtual, ullAvailExtendedVirtual;
    }

    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSEnumerateSessionsW(IntPtr hServer, int reserved, int version, out IntPtr ppSessionInfo, out int count);
    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSQuerySessionInformationW(IntPtr hServer, int sessionId, int infoClass, out IntPtr buffer, out int bytes);
    [DllImport("wtsapi32.dll")]
    static extern void WTSFreeMemory(IntPtr p);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr OpenProcess(int access, bool inherit, int pid);
    [DllImport("kernel32.dll")]
    static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")]
    static extern bool GetProcessTimes(IntPtr h, out long creation, out long exit, out long kernel, out long user);
    [DllImport("kernel32.dll")]
    static extern bool GetProcessIoCounters(IntPtr h, out IO_COUNTERS io);
    [DllImport("kernel32.dll")]
    static extern bool GlobalMemoryStatusEx([In, Out] MEMORYSTATUSEX m);
    [DllImport("iphlpapi.dll")]
    static extern uint GetExtendedTcpTable(IntPtr table, ref int size, bool order, int af, int tableClass, int reserved);

    const int WTSUserName = 5, WTSDomainName = 7, WTSClientName = 10, WTSClientAddress = 14, WTSSessionInfo = 24;
    const int PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;

    static string QStr(int sid, int cls) {
        IntPtr buf; int bytes;
        if (!WTSQuerySessionInformationW(IntPtr.Zero, sid, cls, out buf, out bytes)) return null;
        try { var s = Marshal.PtrToStringUni(buf); return string.IsNullOrEmpty(s) ? null : s; }
        finally { WTSFreeMemory(buf); }
    }

    static string QAddr(int sid) {
        IntPtr buf; int bytes;
        if (!WTSQuerySessionInformationW(IntPtr.Zero, sid, WTSClientAddress, out buf, out bytes)) return null;
        try {
            var a = (WTS_CLIENT_ADDRESS)Marshal.PtrToStructure(buf, typeof(WTS_CLIENT_ADDRESS));
            if (a.AddressFamily == 2) {
                if (a.Address[2] == 0 && a.Address[3] == 0 && a.Address[4] == 0 && a.Address[5] == 0) return null;
                return a.Address[2] + "." + a.Address[3] + "." + a.Address[4] + "." + a.Address[5];
            }
            if (a.AddressFamily == 23) {
                var b = new byte[16]; Array.Copy(a.Address, 2, b, 0, 16);
                return new System.Net.IPAddress(b).ToString();
            }
            return null;
        } catch { return null; }
        finally { WTSFreeMemory(buf); }
    }

    public static WtsSession[] List() {
        var list = new List<WtsSession>();
        IntPtr p; int count;
        if (!WTSEnumerateSessionsW(IntPtr.Zero, 0, 1, out p, out count)) return list.ToArray();
        try {
            int size = Marshal.SizeOf(typeof(WTS_SESSION_INFO));
            for (int i = 0; i < count; i++) {
                var si = (WTS_SESSION_INFO)Marshal.PtrToStructure(new IntPtr(p.ToInt64() + i * size), typeof(WTS_SESSION_INFO));
                var s = new WtsSession();
                s.SessionId = si.SessionId; s.State = si.State; s.WinStation = Marshal.PtrToStringUni(si.pWinStationName);
                if (s.SessionId == 0 || s.State == 6) { continue; }            // services session, listener
                s.User = QStr(s.SessionId, WTSUserName);
                if (s.User == null) { continue; }                              // no one logged on
                s.Domain = QStr(s.SessionId, WTSDomainName);
                s.ClientName = QStr(s.SessionId, WTSClientName);
                s.ClientIp = QAddr(s.SessionId);
                IntPtr buf; int bytes;
                if (WTSQuerySessionInformationW(IntPtr.Zero, s.SessionId, WTSSessionInfo, out buf, out bytes)) {
                    try {
                        var w = (WTSINFO)Marshal.PtrToStructure(buf, typeof(WTSINFO));
                        s.ConnectTime = w.ConnectTime; s.DisconnectTime = w.DisconnectTime;
                        s.LastInputTime = w.LastInputTime; s.LogonTime = w.LogonTime; s.CurrentTime = w.CurrentTime;
                    } finally { WTSFreeMemory(buf); }
                }
                list.Add(s);
            }
        } finally { WTSFreeMemory(p); }
        return list.ToArray();
    }

    // CPU time, start time and I/O byte counters through one limited-access handle per process.
    // Processes the caller may not open keep CpuMs = -1 / ReadBytes = -1.
    // Stops after budgetMs (Truncated = true) and returns the processes read so far.
    public static bool Truncated;
    public static ProcInfo[] Processes(int budgetMs, int testDelayMs) {
        Truncated = false;
        var sw = Stopwatch.StartNew();
        var list = new List<ProcInfo>();
        foreach (var pr in Process.GetProcesses()) {
            if (budgetMs > 0 && sw.ElapsedMilliseconds > budgetMs) { Truncated = true; pr.Dispose(); continue; }
            if (testDelayMs > 0) System.Threading.Thread.Sleep(testDelayMs);
            try {
                var pi = new ProcInfo();
                pi.Pid = pr.Id; pi.SessionId = pr.SessionId; pi.Name = pr.ProcessName; pi.WorkingSet = pr.WorkingSet64;
                if (pi.SessionId != 0) {
                    IntPtr h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pi.Pid);
                    if (h != IntPtr.Zero) {
                        try {
                            long c, e, k, u;
                            if (GetProcessTimes(h, out c, out e, out k, out u)) {
                                pi.CpuMs = (k + u) / 10000.0;
                                pi.StartTicks = c > 0 ? DateTime.FromFileTimeUtc(c).Ticks : 0;
                            }
                            IO_COUNTERS io;
                            if (GetProcessIoCounters(h, out io)) { pi.ReadBytes = (long)io.ReadBytes; pi.WriteBytes = (long)io.WriteBytes; }
                        } finally { CloseHandle(h); }
                    }
                }
                list.Add(pi);
            } catch { }
            finally { pr.Dispose(); }
        }
        return list.ToArray();
    }

    public static long TotalMemoryMb() {
        var m = new MEMORYSTATUSEX();
        return GlobalMemoryStatusEx(m) ? (long)(m.ullTotalPhys / 1048576UL) : 0;
    }

    // Established TCP connections per owning PID (IPv4 + IPv6), loopback excluded. null on error.
    public static Dictionary<int, int> EstablishedTcpByPid() {
        var d = new Dictionary<int, int>();
        if (!CountTcp(d, 2) || !CountTcp(d, 23)) return null;
        return d;
    }

    static bool CountTcp(Dictionary<int, int> d, int af) {
        const int TCP_TABLE_OWNER_PID_ALL = 5, ESTABLISHED = 5;
        int size = 0;
        GetExtendedTcpTable(IntPtr.Zero, ref size, false, af, TCP_TABLE_OWNER_PID_ALL, 0);
        for (int attempt = 0; attempt < 4; attempt++) {
            size += 4096;
            IntPtr buf = Marshal.AllocHGlobal(size);
            try {
                uint r = GetExtendedTcpTable(buf, ref size, false, af, TCP_TABLE_OWNER_PID_ALL, 0);
                if (r == 122) continue;                                         // ERROR_INSUFFICIENT_BUFFER: grew meanwhile
                if (r != 0) return false;
                int n = Marshal.ReadInt32(buf);
                long b = buf.ToInt64() + 4;
                for (int i = 0; i < n; i++) {
                    int state, pid; bool loop;
                    if (af == 2) {                                              // MIB_TCPROW_OWNER_PID, 24 bytes
                        IntPtr row = new IntPtr(b + i * 24L);
                        state = Marshal.ReadInt32(row);
                        loop = Marshal.ReadByte(row, 12) == 127;
                        pid = Marshal.ReadInt32(row, 20);
                    } else {                                                    // MIB_TCP6ROW_OWNER_PID, 56 bytes
                        IntPtr row = new IntPtr(b + i * 56L);
                        var ra = new byte[16]; Marshal.Copy(new IntPtr(row.ToInt64() + 24), ra, 0, 16);
                        state = Marshal.ReadInt32(row, 48);
                        pid = Marshal.ReadInt32(row, 52);
                        bool zero10 = true; for (int j = 0; j < 10; j++) { if (ra[j] != 0) { zero10 = false; break; } }
                        bool v6loop = zero10 && ra[10] == 0 && ra[11] == 0 && ra[12] == 0 && ra[13] == 0 && ra[14] == 0 && ra[15] == 1;
                        bool mapped127 = zero10 && ra[10] == 0xFF && ra[11] == 0xFF && ra[12] == 127;
                        loop = v6loop || mapped127;
                    }
                    if (state != ESTABLISHED || loop || pid <= 4) continue;
                    int c; d.TryGetValue(pid, out c); d[pid] = c + 1;
                }
                return true;
            } finally { Marshal.FreeHGlobal(buf); }
        }
        return false;
    }

    // "GPU Engine" \ Utilization Percentage raw samples (100 ns timers). null when the counters are missing.
    // Runs in a helper thread and gives up after timeoutMs (GpuTimedOut = true, returns null): on a big server with
    // many users the category holds tens of thousands of instances. Only samples of the given pids with a value > 0
    // are returned (an idle engine has raw 0 and contributes nothing).
    public static bool GpuTimedOut;
    public static GpuRead Gpu(int timeoutMs, int[] pids, int testDelayMs) {
        GpuTimedOut = false;
        GpuRead result = null;
        var th = new System.Threading.Thread(delegate() { result = GpuRead_(pids, testDelayMs); });
        th.IsBackground = true; th.Start();
        if (!th.Join(timeoutMs)) { GpuTimedOut = true; return null; }
        return result;
    }

    static GpuRead GpuRead_(int[] pids, int testDelayMs) {
        try {
            if (testDelayMs > 0) System.Threading.Thread.Sleep(testDelayMs);
            var want = new HashSet<int>(pids);
            var cat = new PerformanceCounterCategory("GPU Engine");
            var data = cat.ReadCategory();
            if (!data.Contains("utilization percentage")) return null;
            var util = data["utilization percentage"];
            var list = new List<GpuSample>();
            long ts = 0;
            foreach (InstanceData inst in util.Values) {
                var name = inst.InstanceName;                                   // pid_1234_luid_0x0_0x0_phys_0_eng_0_engtype_3d
                if (name == null || !name.StartsWith("pid_")) continue;
                int us = name.IndexOf('_', 4);
                if (us < 0) continue;
                int pid;
                if (!int.TryParse(name.Substring(4, us - 4), out pid)) continue;
                var s = inst.Sample;
                if (ts == 0) ts = s.TimeStamp100nSec;
                if (s.RawValue <= 0 || !want.Contains(pid)) continue;
                list.Add(new GpuSample { Pid = pid, Engine = name.Substring(us + 1), Instance = name, Raw = s.RawValue });
            }
            return new GpuRead { Ts = ts, Samples = list.ToArray() };
        } catch { return null; }
    }
}
}
'@

Import-OrbitType -Name 'OrbitAgent.Wts' -Source $src

$noise = @{}
foreach ($n in @('conhost','dwm','csrss','svchost','RuntimeBroker','ctfmon','sihost','taskhostw','explorer',
                 'fontdrvhost','winlogon','rdpclip','ShellExperienceHost','SearchApp','StartMenuExperienceHost',
                 'TextInputHost','SearchUI','SearchHost','LogonUI','dllhost','smartscreen','SecurityHealthSystray',
                 'ApplicationFrameHost','SystemSettings','LockApp','backgroundTaskHost','WmiPrvSE','rdpinput',
                 'rdpshell','TabTip','UserOOBEBroker','CompPkgSrv','SearchProtocolHost','SearchFilterHost',
                 'Widgets','WidgetService','PhoneExperienceHost','GameBar','GameBarFTServer','unsecapp','wscript','MeshAgent')) { $noise[$n.ToLowerInvariant()] = $true }

function Convert-FileTime { param([long]$ft) if ($ft -le 0) { return $null }; try { return [datetime]::FromFileTimeUtc($ft) } catch { return $null } }
function Get-Rounded { param($v, [int]$d = 1) if ($null -eq $v) { return $null }; return [math]::Round([double]$v, $d) }

# Writes a cache file: temp file (one per process, so two runs never share it) swapped in with File.Replace, else
# an in-place overwrite. Returns $null, or the error message (at most 160 characters) when nothing could be written.
function Save-CacheText { param([string]$Path, [string]$Text)
    $tmp = '{0}.{1}.tmp' -f $Path, $PID
    $err = $null
    try {
        [IO.File]::WriteAllText($tmp, $Text)
        # [NullString]::Value: a $null argument becomes "" and Replace fails (before 0.2.4 the overwrite below did it).
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($tmp, $Path, [NullString]::Value) } else { [IO.File]::Move($tmp, $Path) }
    } catch {
        $err = $_.Exception.Message
        try { [IO.File]::WriteAllText($Path, $Text); $err = $null } catch { $err = "$err / $($_.Exception.Message)" }
    } finally {
        try { if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) } } catch { }
    }
    if ($err -and $err.Length -gt 160) { $err = $err.Substring(0, 160) }
    return $err
}

$notes = New-Object System.Collections.ArrayList
$partial = $false
$nowUtc = [datetime]::UtcNow

# ---- Step 1: the session list. Always collected first and always returned ---------------------
$sessions = [OrbitAgent.Wts]::List()
# Helper files count only for a session of the user named in them (the session id in a file is the helper's word).
$sessionUsers = @{}
foreach ($s in $sessions) { $sessionUsers[[int]$s.SessionId] = $(if ($s.Domain) { '{0}\{1}' -f $s.Domain, $s.User } else { [string]$s.User }) }
$helper = Read-OrbitHelperFiles -IdleDir (Get-OrbitIdleDir $IdleDir) -SessionUsers $sessionUsers
$cores = [Environment]::ProcessorCount
$memTotalMb = [OrbitAgent.Wts]::TotalMemoryMb()

# One entry per session with only the WTS facts (no per-user resources yet).
function New-SessionBase { param($s, $h)
    $logon = Convert-FileTime $s.LogonTime
    $connect = Convert-FileTime $s.ConnectTime
    $disc = Convert-FileTime $s.DisconnectTime
    $lastInput = Convert-FileTime $s.LastInputTime
    # WTS clock vs local clock: use CurrentTime from the same struct when present.
    $wtsNow = Convert-FileTime $s.CurrentTime
    if (-not $wtsNow) { $wtsNow = $nowUtc }
    if ($h -and $h.last_input_at) {
        try { $hl = ([datetime]::Parse([string]$h.last_input_at, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AdjustToUniversal)); if (-not $lastInput -or $hl -gt $lastInput) { $lastInput = $hl } } catch { }
    }

    $screens = $null
    if ($h -and $h.PSObject.Properties['screens'] -and $null -ne $h.screens) {
        try {
            $screens = @(@($h.screens) | Select-Object -First 16 | ForEach-Object {
                    [ordered]@{ w = [int]$_.w; h = [int]$_.h; primary = [bool]$_.primary }
                })
            if ($screens.Count -eq 0) { $screens = $null }
        } catch { $screens = $null }
    }

    $isDisc = ($s.State -eq 4)
    $idle = $null
    if ($isDisc) {
        $ref = $disc; if ($lastInput -and (-not $ref -or $lastInput -gt $ref)) { $ref = $lastInput }
        if ($ref) { $idle = [int64][math]::Max(0, ($wtsNow - $ref).TotalSeconds) }
    } elseif ($lastInput) {
        $idle = [int64][math]::Max(0, ($wtsNow - $lastInput).TotalSeconds)
    }   # else unknown (console session without the helper): null

    $state = if ($isDisc) { 'disconnected' } elseif ($idle -gt $IdleThresholdSeconds -or $s.State -eq 5) { 'idle' } else { 'active' }

    return [ordered]@{
        session_id     = $s.SessionId
        username       = $s.User
        domain         = $s.Domain
        state          = $state
        winstation     = $s.WinStation
        client_name    = $s.ClientName
        client_ip      = $s.ClientIp
        logon_at       = ConvertTo-OrbitIso $logon
        connect_at     = ConvertTo-OrbitIso $connect
        disconnect_at  = if ($isDisc) { ConvertTo-OrbitIso $disc } else { $null }
        last_input_at  = ConvertTo-OrbitIso $lastInput
        idle_seconds   = $idle
        cpu_pct        = $null
        mem_mb         = $null
        process_count  = $null
        disk_read_bps  = $null
        disk_write_bps = $null
        gpu_pct        = $null
        connections    = $null
        top_apps       = @()
        foreground     = if ($h -and $h.PSObject.Properties['foreground'] -and $h.foreground) { $h.foreground } else { $null }
        # The agent version of the session helper that runs there (0.3.0; null for older helpers or none).
        helper_version = if ($h -and $h.PSObject.Properties['helper_version'] -and $h.helper_version) { [string]$h.helper_version } else { $null }
        processes      = @()
        # The session's screens from the helper file: [{w,h,primary}] (null when the helper is old or absent).
        screens        = $screens
        # Seconds old the CPU / RAM / disk / GPU / connection / app values are, when they come from the previous
        # run because this run ran out of time. null = measured now.
        data_age_s     = $null
    }
}

$out = New-Object System.Collections.ArrayList
$entryHelper = @{}
foreach ($s in $sessions) {
    $h = $null; if ($helper.ContainsKey($s.SessionId)) { $h = $helper[$s.SessionId] }
    $e = New-SessionBase $s $h
    $entryHelper[[int]$s.SessionId] = $h
    [void]$out.Add($e)
}

function Get-Doc { param($Arr, $WindowS, $Note, [bool]$GpuSeen)
    return [ordered]@{
        v            = 1
        collected_at = ConvertTo-OrbitIso ([datetime]::UtcNow)
        cpu_count    = $cores
        mem_total_mb = $memTotalMb
        gpu          = $GpuSeen
        cpu_window_s = $WindowS
        cpu_note     = $Note
        partial      = $partial
        elapsed_ms   = [int]$Clock.ElapsedMilliseconds
        users        = $Arr                                                 # last: orbit.sessions cuts it out
    }
}

# Safety net: if anything below hangs, this thread prints the session list alone after $HardMs and ends the process.
$fallbackNote = 'time budget exceeded: session list only'
$partial = $true
[OrbitAgent.Guard]::SetFallback((ConvertTo-Json -InputObject (Get-Doc @($out | Sort-Object -Property @{ Expression = { $_.session_id } }) $null $fallbackNote $false) -Depth 6 -Compress))
$partial = $false
[OrbitAgent.Guard]::Start([math]::Max(1000, $HardMs - [int]$Clock.ElapsedMilliseconds))

# ---- Previous result (stale values for what this run has no time for) -------------------------
$prevUsers = $null; $prevUsersAge = $null
function Get-PrevUsers {
    if ($null -ne $script:prevUsers) { return $script:prevUsers }
    $script:prevUsers = @{}
    try {
        $fi = New-Object IO.FileInfo($lastFile)
        if ($fi.Exists) {
            $age = ([datetime]::UtcNow - $fi.LastWriteTimeUtc).TotalSeconds
            if ($age -lt 900) {
                $d = [IO.File]::ReadAllText($lastFile) | ConvertFrom-Json
                $script:prevUsersAge = [int]$age
                foreach ($u in @($d.users)) { $script:prevUsers['{0}|{1}|{2}' -f $u.session_id, $u.username, $u.logon_at] = $u }
            }
        }
    } catch { }
    return $script:prevUsers
}

function Set-StaleValues { param($e)
    $pu = Get-PrevUsers
    $k = '{0}|{1}|{2}' -f $e.session_id, $e.username, $e.logon_at
    if ($pu.ContainsKey($k) -and $null -ne $script:prevUsersAge) {
        $u = $pu[$k]
        foreach ($f in @('cpu_pct', 'mem_mb', 'process_count', 'disk_read_bps', 'disk_write_bps', 'gpu_pct', 'connections')) {
            if ($u.PSObject.Properties[$f]) { $e[$f] = $u.$f }
        }
        if ($u.PSObject.Properties['top_apps'] -and $null -ne $u.top_apps) { $e.top_apps = @($u.top_apps) }
        if ($u.PSObject.Properties['processes'] -and $null -ne $u.processes) { $e.processes = @($u.processes) }
        $e.data_age_s = $script:prevUsersAge
        return $true
    }
    return $false
}

# ---- Step 2: processes, TCP, GPU (each limited in time) ---------------------------------------
$procs = @()
$tcp = $null
$gpu = $null
$gpuSkipped = $false
$procs = [OrbitAgent.Wts]::Processes($ProcessBudgetMs, $TestProcDelayMs)
if ([OrbitAgent.Wts]::Truncated) { $partial = $true; [void]$notes.Add('process list cut at the time budget') }
$pidSet = New-Object 'System.Collections.Generic.HashSet[int]'
foreach ($p in $procs) { if ($p.SessionId -ne 0) { [void]$pidSet.Add([int]$p.Pid) } }
$pidArr = New-Object 'int[]' $pidSet.Count
$pidSet.CopyTo($pidArr)
if ($sessions.Count -gt 0) { $tcp = [OrbitAgent.Wts]::EstablishedTcpByPid() }

# ---- Previous sample (CPU ms, I/O bytes per pid+start time; GPU raw per instance) --------------
# Each key has its own cache file so the two items never shorten each other's measuring window.
$cacheFile = Join-Path (Get-OrbitCacheDir) $(if ($Users) { 'users-cpu.json' } else { 'sessions-cpu.json' })
$prev = @{}; $prevAt = $null; $prevGpu = @{}; $prevGpuTs = 0; $gpuSkipUntil = 0
$cpuNote = $null
if (-not [IO.File]::Exists($cacheFile)) { $cpuNote = 'no sample from a previous run' }
else {
    try {
        $c = [IO.File]::ReadAllText($cacheFile) | ConvertFrom-Json
        $prevAt = [datetime]::FromBinary([int64]$c.at)
        foreach ($pp in $c.p.PSObject.Properties) {
            $v = $pp.Value
            if ($v -is [array]) { $prev[$pp.Name] = @([double]$v[0], [double]$v[1], [double]$v[2]) }
            else { $prev[$pp.Name] = @([double]$v, -1, -1) }                     # cache from an older version
        }
        if ($c.PSObject.Properties['g'] -and $c.PSObject.Properties['gts']) {
            $prevGpuTs = [int64]$c.gts
            foreach ($gp in $c.g.PSObject.Properties) { $prevGpu[$gp.Name] = [int64]$gp.Value }
        }
        if ($c.PSObject.Properties['gskip']) { $gpuSkipUntil = [int64]$c.gskip }
    } catch { $prevAt = $null; $prev = @{}; $cpuNote = "previous sample unreadable: $($_.Exception.Message)" }
}

# GPU: one read, capped in time, only for the processes in user sessions. A slow GPU counter set (many users and
# processes on a big server) is skipped for the next GPU_SKIP_S seconds; the previous GPU % is shown meanwhile.
function Read-Gpu {
    if ($sessions.Count -eq 0) { return $null }
    if ($gpuSkipUntil -gt [datetime]::UtcNow.Ticks) { $script:gpuSkipped = $true; return $null }
    $left = $BudgetMs - 8000 - [int]$Clock.ElapsedMilliseconds
    $t = [math]::Min($GpuTimeoutMs, $left)
    if ($t -lt 500) { $script:gpuSkipped = $true; return $null }
    $g = [OrbitAgent.Wts]::Gpu($t, $pidArr, $TestGpuDelayMs)
    if ([OrbitAgent.Wts]::GpuTimedOut) {
        $script:gpuSkipped = $true
        $script:gpuSkipUntil = [datetime]::UtcNow.AddSeconds($GpuSkipSeconds).Ticks
        [void]$notes.Add("GPU counters slower than $t ms, skipped for $GpuSkipSeconds s")
    }
    return $g
}
$gpu = Read-Gpu

$wallMs = if ($prevAt) { ($nowUtc - $prevAt).TotalMilliseconds } else { 0 }
$useDelta = ($wallMs -gt 5000 -and $wallMs -lt 900000)
if ($prevAt -and -not $useDelta) { $cpuNote = 'previous sample {0:N0} s old' -f ($wallMs / 1000) }

# No usable sample from the previous run (first run, the cache file could not be read or written, or the runs
# came less than 5 s / more than 15 min apart): measure over a short window now, so the per-user CPU, disk and
# GPU values are never all empty. Only when the run is still fast. The next run uses this run's sample (about 60 s).
if (-not $useDelta -and $sessions.Count -gt 0 -and $SampleMs -gt 0 -and $Clock.ElapsedMilliseconds -lt 5000 -and -not $partial) {
    $prev = @{}
    foreach ($p in $procs) {
        if ($p.SessionId -ne 0 -and $p.CpuMs -ge 0) {
            $prev['{0}|{1}' -f $p.Pid, $p.StartTicks] = @([double]$p.CpuMs, [double]$p.ReadBytes, [double]$p.WriteBytes)
        }
    }
    $prevGpu = @{}; $prevGpuTs = 0
    if ($null -ne $gpu) { foreach ($g in $gpu.Samples) { $prevGpu[$g.Instance] = $g.Raw }; $prevGpuTs = $gpu.Ts }
    $prevAt = $nowUtc
    Start-Sleep -Milliseconds $SampleMs
    $nowUtc = [datetime]::UtcNow
    $procs = [OrbitAgent.Wts]::Processes($ProcessBudgetMs, $TestProcDelayMs)
    if ([OrbitAgent.Wts]::Truncated) { $partial = $true; [void]$notes.Add('process list cut at the time budget') }
    if ($null -ne $gpu) { $gpu = Read-Gpu }
    $wallMs = ($nowUtc - $prevAt).TotalMilliseconds
    $useDelta = ($wallMs -gt 0)
}
$cpuWindowS = if ($useDelta) { [math]::Round($wallMs / 1000, 1) } else { $null }
$newCache = @{}

# The helper's own process is left out of its session's list; a pid named in a file of another session is not
# (a helper file must not hide a process of someone else's session).
$helperPids = @{}
foreach ($k in @($helper.Keys)) {
    $h = $helper[$k]
    if ($h.PSObject.Properties['helper_pid'] -and $h.helper_pid) { $helperPids[[int]$h.helper_pid] = [int]$k }
}

# ---- Per-process rates, grouped by session (stops at the time budget) -------------------------
$bySession = @{}
$pidSession = @{}
$procLimit = $BudgetMs - 6000
$cnt = 0
foreach ($p in $procs) {
    $cnt++
    if (($cnt % 100) -eq 0 -and $Clock.ElapsedMilliseconds -gt $procLimit) {
        $partial = $true; [void]$notes.Add('process rates cut at the time budget'); break
    }
    if ($p.SessionId -eq 0) { continue }
    $pidSession[$p.Pid] = $p.SessionId
    $cpuPct = $null; $rBps = $null; $wBps = $null
    if ($p.CpuMs -ge 0) {
        $k = '{0}|{1}' -f $p.Pid, $p.StartTicks
        $newCache[$k] = @([math]::Round($p.CpuMs), $p.ReadBytes, $p.WriteBytes)
        if ($useDelta -and $prev.ContainsKey($k)) {
            $o = $prev[$k]
            $cpuPct = [math]::Max(0, ($p.CpuMs - $o[0]) / ($wallMs * $cores) * 100)
            if ($p.ReadBytes -ge 0 -and $o[1] -ge 0) {
                $rBps = [math]::Max(0, ($p.ReadBytes - $o[1]) / ($wallMs / 1000))
                $wBps = [math]::Max(0, ($p.WriteBytes - $o[2]) / ($wallMs / 1000))
            }
        } elseif ($useDelta -and $p.StartTicks -gt $prevAt.Ticks) {
            # Started since the previous run: average over its own lifetime.
            $ageMs = [math]::Max(1000, ($nowUtc.Ticks - $p.StartTicks) / 10000)
            $cpuPct = [math]::Max(0, $p.CpuMs / ($ageMs * $cores) * 100)
            if ($p.ReadBytes -ge 0) { $rBps = $p.ReadBytes / ($ageMs / 1000); $wBps = $p.WriteBytes / ($ageMs / 1000) }
        }
    }
    if (-not $bySession.ContainsKey($p.SessionId)) { $bySession[$p.SessionId] = New-Object System.Collections.ArrayList }
    [void]$bySession[$p.SessionId].Add([pscustomobject]@{
        Pid = $p.Pid; Name = $p.Name; Mem = $p.WorkingSet; Cpu = $cpuPct; R = $rBps; W = $wBps
        Helper = ($helperPids.ContainsKey($p.Pid) -and $helperPids[$p.Pid] -eq $p.SessionId); Noise = $noise.ContainsKey($p.Name.ToLowerInvariant())
    })
}

# GPU: per session, per engine the sum of its processes' utilization; the session value is the busiest engine.
$gpuBySession = @{}
$newGpu = @{}
if ($null -ne $gpu) {
    $gdt = if ($prevGpuTs -gt 0) { $gpu.Ts - $prevGpuTs } else { 0 }
    $gpuOk = ($useDelta -and $gdt -gt 0)
    foreach ($g in $gpu.Samples) {                                              # already only pids in sessions with raw > 0
        if (-not $pidSession.ContainsKey($g.Pid)) { continue }
        $newGpu[$g.Instance] = $g.Raw
        if (-not $gpuOk) { continue }
        $sid = $pidSession[$g.Pid]
        $before = 0
        if ($prevGpu.ContainsKey($g.Instance)) { $before = $prevGpu[$g.Instance] }
        $pct = [math]::Max(0, ($g.Raw - $before) / $gdt * 100)
        if (-not $gpuBySession.ContainsKey($sid)) { $gpuBySession[$sid] = @{} }
        $eng = $gpuBySession[$sid]
        if ($eng.ContainsKey($g.Engine)) { $eng[$g.Engine] += $pct } else { $eng[$g.Engine] = $pct }
    }
    if (-not $gpuOk) { $gpuBySession = $null }
} elseif ($gpuSkipped) { $gpuBySession = $null }

# Save the sample for the next run (best effort). Written to a temp file and swapped in, so a reader never sees half
# a file; when the swap is refused the file is overwritten in place. A failure is reported in cpu_note.
$cache = [ordered]@{ at = $nowUtc.ToBinary(); p = $newCache }
if ($null -ne $gpu) { $cache.gts = $gpu.Ts; $cache.g = $newGpu }
if ($gpuSkipUntil -gt [datetime]::UtcNow.Ticks) { $cache.gskip = $gpuSkipUntil }
$saveError = Save-CacheText -Path $cacheFile -Text (ConvertTo-Json -InputObject $cache -Compress -Depth 4)
if ($saveError) { $cpuNote = (@($cpuNote, "sample not saved: $saveError") | Where-Object { $_ }) -join '; ' }

function Get-Title { param($h, [int[]]$Pids)
    if ($null -eq $h -or -not $h.PSObject.Properties['windows']) { return $null }
    foreach ($w in @($h.windows)) { if ($Pids -contains [int]$w.pid -and $w.title) { return [string]$w.title } }
    return $null
}

function Get-SumOrNull { param($Rows, [string]$Prop)
    $sum = 0.0; $any = $false
    foreach ($r in $Rows) { $v = $r.$Prop; if ($null -ne $v) { $sum += $v; $any = $true } }
    if ($any) { return $sum } else { return $null }
}

# Groups a session's processes by name: @{ name -> [rows] } (hashtable, faster than Group-Object).
function Group-ByName { param($Rows)
    $g = [ordered]@{}
    foreach ($r in $Rows) {
        $k = $r.Name
        if (-not $g.Contains($k)) { $g[$k] = New-Object System.Collections.ArrayList }
        [void]$g[$k].Add($r)
    }
    return $g
}

# ---- Step 3: per-user resources, within the time budget ----------------------------------------
$sessionLimit = $BudgetMs - 4000                                                # the rest is kept for writing the JSON
$staleCount = 0
foreach ($e in $out) {
    if ($TestSessionDelayMs -gt 0) { Start-Sleep -Milliseconds $TestSessionDelayMs }
    if ($Clock.ElapsedMilliseconds -gt $sessionLimit) {
        $partial = $true
        if (Set-StaleValues $e) { $staleCount++ }
        continue
    }
    $sid = [int]$e.session_id
    $h = $entryHelper[$sid]
    $rows = @(); if ($bySession.ContainsKey($sid)) { $rows = @($bySession[$sid]) }
    $mine = @($rows | Where-Object { -not $_.Helper })

    # Running apps for the RDP view (system noise skipped), biggest memory first, with window titles.
    $apps = New-Object System.Collections.ArrayList
    $groups = Group-ByName @($mine | Where-Object { -not $_.Noise })
    foreach ($name in $groups.Keys) {
        $g = @($groups[$name])
        $cpu = Get-SumOrNull $g 'Cpu'
        $title = Get-Title $h @($g | ForEach-Object { [int]$_.Pid })
        if ($title -and $title.Length -gt 120) { $title = $title.Substring(0, 120) }
        [void]$apps.Add([ordered]@{
            name = $name; title = $title; cpu_pct = (Get-Rounded $cpu)
            mem_mb = [math]::Round((Get-SumOrNull $g 'Mem') / 1MB, 1); count = $g.Count
        })
    }
    # At most $MaxApps apps per user (biggest memory first): a user with hundreds of programs must not make the JSON huge.
    $apps = @($apps | Sort-Object -Property @{ Expression = { $_.mem_mb }; Descending = $true } | Select-Object -First $MaxApps)

    # Top apps by resource use (every process of the session except the Orbit helper).
    $top = New-Object System.Collections.ArrayList
    $groups = Group-ByName $mine
    foreach ($name in $groups.Keys) {
        $g = @($groups[$name])
        [void]$top.Add([ordered]@{
            name = $name; count = $g.Count; cpu_pct = (Get-Rounded (Get-SumOrNull $g 'Cpu'))
            mem_mb = [math]::Round((Get-SumOrNull $g 'Mem') / 1MB, 1)
        })
    }
    $top = @($top | Sort-Object -Property @{ Expression = { if ($null -eq $_.cpu_pct) { -1 } else { $_.cpu_pct } }; Descending = $true }, @{ Expression = { $_.mem_mb }; Descending = $true } | Select-Object -First 8)

    $conns = $null
    if ($null -ne $tcp) {
        $conns = 0
        foreach ($r in $rows) { $n = 0; if ($tcp.TryGetValue([int]$r.Pid, [ref]$n)) { $conns += $n } }
    }
    $gpuPct = $null
    if ($null -ne $gpuBySession) {
        $gpuPct = 0.0
        if ($gpuBySession.ContainsKey($sid)) {
            foreach ($v in $gpuBySession[$sid].Values) { if ($v -gt $gpuPct) { $gpuPct = $v } }
        }
        $gpuPct = [math]::Round([math]::Min(100, $gpuPct), 1)
    } elseif ($gpuSkipped) {
        # GPU counters skipped because they were slow: keep the previous GPU % (null when there is none).
        $pu = Get-PrevUsers
        $k = '{0}|{1}|{2}' -f $e.session_id, $e.username, $e.logon_at
        if ($pu.ContainsKey($k) -and $pu[$k].PSObject.Properties['gpu_pct']) { $gpuPct = $pu[$k].gpu_pct }
    }
    $memSum = Get-SumOrNull $rows 'Mem'
    $rSum = Get-SumOrNull $rows 'R'
    $wSum = Get-SumOrNull $rows 'W'

    $e.cpu_pct = Get-Rounded (Get-SumOrNull $rows 'Cpu')
    $e.mem_mb = if ($null -ne $memSum) { [math]::Round($memSum / 1MB, 1) } else { 0 }
    $e.process_count = $rows.Count
    $e.disk_read_bps = if ($null -ne $rSum) { [int64][math]::Round($rSum) } else { $null }
    $e.disk_write_bps = if ($null -ne $wSum) { [int64][math]::Round($wSum) } else { $null }
    $e.gpu_pct = $gpuPct
    $e.connections = $conns
    $e.top_apps = $top
    $e.processes = $apps
}
if ($staleCount -gt 0) { [void]$notes.Add("$staleCount sessions: values from the previous run (time budget)") }
if ($partial -and $notes.Count -eq 0) { [void]$notes.Add('time budget reached') }
if ($notes.Count -gt 0) { $cpuNote = (@($cpuNote) + @($notes) | Where-Object { $_ }) -join '; ' }

$arr = @($out | Sort-Object -Property @{ Expression = { $_.session_id } })
$doc = Get-Doc $arr $cpuWindowS $cpuNote ($null -ne $gpu -or $gpuSkipped)
$json = ConvertTo-Json -InputObject $doc -Depth 6 -Compress
# Keep under the 64 KB Zabbix text limit on very busy servers: titles go first, then the app lists.
$trims = @(
    { foreach ($s in $arr) { foreach ($a in $s.processes) { $a.title = $null }; $s.foreground = $null } },
    { foreach ($s in $arr) { $s.processes = @($s.processes | Select-Object -First 8) } },
    { foreach ($s in $arr) { $s.processes = @() } },
    { foreach ($s in $arr) { $s.top_apps = @($s.top_apps | Select-Object -First 3) } },
    { foreach ($s in $arr) { $s.top_apps = @() } }
)
foreach ($t in $trims) {
    if ($json.Length -le $MaxJson) { break }
    & $t
    # Out of time: cut harder without measuring in between.
    if ($Clock.ElapsedMilliseconds -gt ($BudgetMs - 1500)) { continue }
    $json = ConvertTo-Json -InputObject $doc -Depth 6 -Compress
}
if ($json.Length -gt $MaxJson) { $json = ConvertTo-Json -InputObject $doc -Depth 6 -Compress }

# Shared between orbit.users and orbit.sessions on RDP servers (cache folder: SYSTEM + Administrators only).
[void](Save-CacheText -Path $lastFile -Text $json)
try { if ($lock) { $lock.ReleaseMutex() } } catch { }
if ($Users) {
    [void][OrbitAgent.Guard]::Emit($json)
} else {
    [void][OrbitAgent.Guard]::Emit((ConvertTo-Json -InputObject $arr -Depth 6 -Compress))
}
