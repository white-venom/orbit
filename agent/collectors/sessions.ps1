# sessions.ps1 - Zabbix key orbit.sessions (every 60s, RDP servers only)
# Lists user sessions via the WTS API (WTSEnumerateSessions + WTSQuerySessionInformation).
# Feeds RdpSession (live), DeviceSummary.sessions_count, overview.rdp_servers counts, req 3, 9, 19.
# Output: JSON array of
#   {session_id, username, domain, state, client_name, client_ip, logon_at, connect_at,
#    disconnect_at, last_input_at, idle_seconds, processes:[{name,title,cpu_pct,mem_mb,count}]}
# state: active | idle (active but idle > 15 min) | disconnected.
# Session 0 (services) and listener sessions are excluded, as are sessions with no user.
# processes are grouped by name per session; system noise is skipped.
# cpu_pct = average % of the whole machine since the previous run (null on the first run).
# Window titles come from the session helper file (a service in session 0 cannot read other
# sessions' window titles). Runs as LocalSystem in production; as a normal user some fields
# (CPU of other users' processes) can be empty. Read-only apart from its own cache file.

param([int]$IdleThresholdSeconds = 900, [string]$IdleDir)

. (Join-Path $PSScriptRoot 'OrbitCommon.ps1')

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

    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSEnumerateSessionsW(IntPtr hServer, int reserved, int version, out IntPtr ppSessionInfo, out int count);
    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSQuerySessionInformationW(IntPtr hServer, int sessionId, int infoClass, out IntPtr buffer, out int bytes);
    [DllImport("wtsapi32.dll")]
    static extern void WTSFreeMemory(IntPtr p);

    const int WTSUserName = 5, WTSDomainName = 7, WTSClientName = 10, WTSClientAddress = 14, WTSSessionInfo = 24;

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

    public static ProcInfo[] Processes() {
        var list = new List<ProcInfo>();
        foreach (var pr in Process.GetProcesses()) {
            try {
                var pi = new ProcInfo();
                pi.Pid = pr.Id; pi.SessionId = pr.SessionId; pi.Name = pr.ProcessName; pi.WorkingSet = pr.WorkingSet64;
                if (pi.SessionId != 0) {
                    try { pi.CpuMs = pr.TotalProcessorTime.TotalMilliseconds; pi.StartTicks = pr.StartTime.ToUniversalTime().Ticks; } catch { }
                }
                list.Add(pi);
            } catch { }
            finally { pr.Dispose(); }
        }
        return list.ToArray();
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

$nowUtc = [datetime]::UtcNow
$sessions = [OrbitAgent.Wts]::List()
$procs = [OrbitAgent.Wts]::Processes()
$helper = Read-OrbitHelperFiles -IdleDir (Get-OrbitIdleDir $IdleDir)

# CPU: compare with the previous sample stored in the cache (keyed by pid + start time).
$cores = [Environment]::ProcessorCount
$cacheFile = Join-Path (Get-OrbitCacheDir) 'sessions-cpu.json'
$prev = @{}; $prevAt = $null
try {
    $c = [IO.File]::ReadAllText($cacheFile) | ConvertFrom-Json
    $prevAt = [datetime]::FromBinary([int64]$c.at)
    foreach ($pp in $c.p.PSObject.Properties) { $prev[$pp.Name] = [double]$pp.Value }
} catch { }
$wallMs = if ($prevAt) { ($nowUtc - $prevAt).TotalMilliseconds } else { 0 }
$useCpu = ($wallMs -gt 5000 -and $wallMs -lt 900000)
$newCpu = @{}

$helperPids = @{}
foreach ($h in $helper.Values) { if ($h.PSObject.Properties['helper_pid'] -and $h.helper_pid) { $helperPids[[int]$h.helper_pid] = $true } }

$bySession = @{}
foreach ($p in $procs) {
    if ($p.SessionId -eq 0) { continue }
    $cpuPct = $null
    if ($p.CpuMs -ge 0) {
        $k = '{0}|{1}' -f $p.Pid, $p.StartTicks
        $newCpu[$k] = [math]::Round($p.CpuMs)
        if ($useCpu -and $prev.ContainsKey($k)) {
            $cpuPct = [math]::Max(0, ($p.CpuMs - $prev[$k]) / ($wallMs * $cores) * 100)
        } elseif ($useCpu -and $p.StartTicks -gt $prevAt.Ticks) {
            $cpuPct = [math]::Max(0, $p.CpuMs / ([math]::Max(1000, ($nowUtc.Ticks - $p.StartTicks) / 10000) * $cores) * 100)
        }
    }
    if ($noise.ContainsKey($p.Name.ToLowerInvariant()) -or $helperPids.ContainsKey($p.Pid)) { continue }
    if (-not $bySession.ContainsKey($p.SessionId)) { $bySession[$p.SessionId] = New-Object System.Collections.ArrayList }
    [void]$bySession[$p.SessionId].Add([pscustomobject]@{ Pid = $p.Pid; Name = $p.Name; Mem = $p.WorkingSet; Cpu = $cpuPct })
}

# Save the CPU sample for the next run (best effort).
try {
    $tmp = $cacheFile + '.tmp'
    [IO.File]::WriteAllText($tmp, (ConvertTo-Json -InputObject ([ordered]@{ at = $nowUtc.ToBinary(); p = $newCpu }) -Compress -Depth 3))
    if (Test-Path -LiteralPath $cacheFile) { [IO.File]::Replace($tmp, $cacheFile, $null) } else { [IO.File]::Move($tmp, $cacheFile) }
} catch { }

function Get-Title { param($h, [int[]]$Pids)
    if ($null -eq $h -or -not $h.PSObject.Properties['windows']) { return $null }
    foreach ($w in @($h.windows)) { if ($Pids -contains [int]$w.pid -and $w.title) { return [string]$w.title } }
    return $null
}

$out = New-Object System.Collections.ArrayList
foreach ($s in $sessions) {
    $h = $null; if ($helper.ContainsKey($s.SessionId)) { $h = $helper[$s.SessionId] }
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

    $isDisc = ($s.State -eq 4)
    $idle = $null
    if ($isDisc) {
        $ref = $disc; if ($lastInput -and (-not $ref -or $lastInput -gt $ref)) { $ref = $lastInput }
        if ($ref) { $idle = [int64][math]::Max(0, ($wtsNow - $ref).TotalSeconds) }
    } elseif ($lastInput) {
        $idle = [int64][math]::Max(0, ($wtsNow - $lastInput).TotalSeconds)
    } else { $idle = 0 }

    $state = if ($isDisc) { 'disconnected' } elseif ($idle -gt $IdleThresholdSeconds -or $s.State -eq 5) { 'idle' } else { 'active' }

    $apps = @()
    if ($bySession.ContainsKey($s.SessionId)) {
        $apps = @($bySession[$s.SessionId] | Group-Object -Property Name | ForEach-Object {
            $g = @($_.Group)
            $cpuVals = @($g | Where-Object { $null -ne $_.Cpu } | ForEach-Object { $_.Cpu })
            $title = Get-Title $h @($g | ForEach-Object { [int]$_.Pid })
            if ($title -and $title.Length -gt 120) { $title = $title.Substring(0, 120) }
            [ordered]@{
                name    = $_.Name
                title   = $title
                cpu_pct = if ($cpuVals.Count -gt 0) { [math]::Round(($cpuVals | Measure-Object -Sum).Sum, 1) } else { $null }
                mem_mb  = [math]::Round((($g | Measure-Object -Property Mem -Sum).Sum) / 1MB, 1)
                count   = $g.Count
            }
        } | Sort-Object -Property @{ Expression = { $_.mem_mb }; Descending = $true })
    }

    [void]$out.Add([ordered]@{
        session_id    = $s.SessionId
        username      = $s.User
        domain        = $s.Domain
        state         = $state
        winstation    = $s.WinStation
        client_name   = $s.ClientName
        client_ip     = $s.ClientIp
        logon_at      = ConvertTo-OrbitIso $logon
        connect_at    = ConvertTo-OrbitIso $connect
        disconnect_at = if ($isDisc) { ConvertTo-OrbitIso $disc } else { $null }
        last_input_at = ConvertTo-OrbitIso $lastInput
        idle_seconds  = $idle
        foreground    = if ($h -and $h.PSObject.Properties['foreground'] -and $h.foreground) { $h.foreground } else { $null }
        processes     = $apps
    })
}

$arr = @($out | Sort-Object -Property @{ Expression = { $_.session_id } })
$json = ConvertTo-Json -InputObject $arr -Depth 6 -Compress
# Keep under the 64 KB Zabbix text limit on very busy servers: drop titles, then trim app lists.
if ($json.Length -gt 60000) {
    foreach ($s in $arr) { foreach ($a in $s.processes) { $a.title = $null }; $s.foreground = $null }
    $json = ConvertTo-Json -InputObject $arr -Depth 6 -Compress
}
if ($json.Length -gt 60000) {
    foreach ($s in $arr) { $s.processes = @($s.processes | Select-Object -First 8) }
    $json = ConvertTo-Json -InputObject $arr -Depth 6 -Compress
}
[Console]::Out.Write($json)
