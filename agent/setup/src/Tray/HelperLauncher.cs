// Orbit.exe /start-helper: starts the session helper (helper\OrbitSessionHelper.ps1) in this session with no window.
// It replaces the old OrbitSessionHelper.vbs launcher (Windows is removing VBScript). A scheduled task that starts
// powershell.exe itself always shows a console window for a moment, even with -WindowStyle Hidden; started from this
// windowless program with CREATE_NO_WINDOW there is none. The logon task "\Orbit\Orbit Session Helper" and
// updater\SessionRelaunch.ps1 use this command line; the tray icon also starts the helper, 15 s after it starts, when it
// is not running in its session (the helper's own mutex "Local\OrbitSessionHelper" keeps it to one per session).
// When this program is missing or can't start (e.g. blocked by an antivirus), the installer and SessionRelaunch fall
// back to the hidden PowerShell launch ("/start-helper /probe" is the installer's check; it starts nothing).
// The script is always the one next to this program's folder (C:\Program Files\Orbit\helper\), which only admins change.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading;

namespace Orbit.Tray
{
    public static class HelperLauncher
    {
        public const string Switch = "start-helper";
        public const string HelperMutex = @"Local\OrbitSessionHelper";

        public static bool Asked(string[] args)
        {
            return args != null && args.Any(a => a != null && string.Equals(a.Trim().TrimStart('/', '-'), Switch, StringComparison.OrdinalIgnoreCase));
        }

        // "/start-helper /probe": the installer's check that this program really starts (an antivirus may block it).
        // Nothing is started: 0 when the helper script is there, 2 when not.
        public static bool Probe(string[] args)
        {
            return args != null && args.Any(a => a != null && string.Equals(a.Trim().TrimStart('/', '-'), "probe", StringComparison.OrdinalIgnoreCase));
        }

        public static int Run(string[] args, string exePath)
        {
            if (Probe(args)) return File.Exists(ScriptFor(exePath)) ? 0 : 2;
            return Start(exePath);
        }

        // C:\Program Files\Orbit\tray\Orbit.exe -> C:\Program Files\Orbit\helper\OrbitSessionHelper.ps1
        public static string ScriptFor(string exePath)
        {
            string trayDir = Path.GetDirectoryName(Path.GetFullPath(exePath));
            string root = Path.GetDirectoryName(trayDir);
            return Path.Combine(Path.Combine(root, "helper"), "OrbitSessionHelper.ps1");
        }

        // Always Windows PowerShell from System32 by its full path (never one found through PATH).
        public static string PowerShellPath()
        {
            string windir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            if (Environment.Is64BitOperatingSystem && !Environment.Is64BitProcess)
                return Path.Combine(windir, @"Sysnative\WindowsPowerShell\v1.0\powershell.exe");
            return Path.Combine(windir, @"System32\WindowsPowerShell\v1.0\powershell.exe");
        }

        // The same arguments the old .vbs passed.
        public static string Arguments(string script)
        {
            return "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File \"" + script + "\"";
        }

        // 0 = started, 2 = no helper script next to this program, 1 = Windows refused to start it.
        public static int Start(string exePath)
        {
            try
            {
                string script = ScriptFor(exePath);
                if (!File.Exists(script)) return 2;
                var psi = new ProcessStartInfo(PowerShellPath(), Arguments(script))
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    WindowStyle = ProcessWindowStyle.Hidden,
                    WorkingDirectory = Path.GetDirectoryName(script)
                };
                using (Process.Start(psi)) { }
                return 0;
            }
            catch (Exception) { return 1; }
        }

        // True when a session helper runs in this session (its mutex exists).
        public static bool Running()
        {
            Mutex m;
            try
            {
                if (Mutex.TryOpenExisting(HelperMutex, out m)) { m.Dispose(); return true; }
                return false;
            }
            catch (UnauthorizedAccessException) { return true; }   // it exists
            catch (Exception) { return false; }
        }

        // The tray at start: the helper too, when it isn't running in this session (e.g. right after a first install,
        // when the logon task ran before Orbit.exe was there).
        public static void EnsureRunning(string exePath)
        {
            try { if (!Running()) Start(exePath); } catch (Exception) { }
        }

        // The tray checks only after a while: at sign-in the helper's own logon task starts it at the same moment, and
        // checking at once would start a second PowerShell (it ends at once on the helper's mutex, but it is noise).
        public const int EnsureDelayMs = 15000;
        static Timer ensureTimer;

        public static void EnsureRunningLater(string exePath)
        {
            try { ensureTimer = new Timer(delegate { EnsureRunning(exePath); }, null, EnsureDelayMs, Timeout.Infinite); }
            catch (Exception) { }
        }

        // /selftest checks (no process is started).
        public static IEnumerable<Tuple<string, bool, string>> Checks()
        {
            var list = new List<Tuple<string, bool, string>>();
            list.Add(Tuple.Create("helper launcher: /start-helper, -start-helper and any case are understood",
                Asked(new[] { "/start-helper" }) && Asked(new[] { "-START-HELPER" }) && !Asked(new[] { "/selftest" }) && !Asked(new string[0]) && !Asked(null), (string)null));
            string s = ScriptFor(@"C:\Program Files\Orbit\tray\Orbit.exe");
            list.Add(Tuple.Create("helper launcher: the script next to the program's folder", s == @"C:\Program Files\Orbit\helper\OrbitSessionHelper.ps1", s));
            string a = Arguments(s);
            list.Add(Tuple.Create("helper launcher: the old launcher's PowerShell arguments, hidden",
                a == "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File \"C:\\Program Files\\Orbit\\helper\\OrbitSessionHelper.ps1\"", a));
            string ps = PowerShellPath();
            list.Add(Tuple.Create("helper launcher: Windows PowerShell by its full path", Path.IsPathRooted(ps) && ps.EndsWith(@"\WindowsPowerShell\v1.0\powershell.exe", StringComparison.OrdinalIgnoreCase), ps));
            list.Add(Tuple.Create("helper launcher: a missing script starts nothing (exit 2)", Start(Path.Combine(Path.GetTempPath(), @"orbit-no-such-folder\tray\Orbit.exe")) == 2, (string)null));
            list.Add(Tuple.Create("helper launcher: /probe starts nothing and says whether the script is there",
                Probe(new[] { "/start-helper", "/probe" }) && !Probe(new[] { "/start-helper" }) &&
                Run(new[] { "/start-helper", "/probe" }, Path.Combine(Path.GetTempPath(), @"orbit-no-such-folder\tray\Orbit.exe")) == 2, (string)null));
            list.Add(Tuple.Create("helper launcher: the tray checks for the helper 15 s after it starts (not with the logon task)", EnsureDelayMs >= 10000, (string)null));
            return list;
        }
    }
}
