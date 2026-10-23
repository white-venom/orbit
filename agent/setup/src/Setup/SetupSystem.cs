// Orbit Setup: everything that touches this PC: the locked data folders, the setup log, the package
// (download target, safe extraction), running Install-Orbit.ps1 and following install.log, installed.json,
// details.json, and the signed-in user's name.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;
using Orbit.Shared;

namespace Orbit.Setup
{
    // ---------------------------------------------------------------------- setup log
    public sealed class SetupLog
    {
        readonly object gate = new object();
        readonly StringBuilder all = new StringBuilder();
        string file;   // null until the data folder is locked
        public event Action<string> Line;

        public void Info(string m) { Write("INFO", m); }
        public void Warn(string m) { Write("WARN", m); }
        public void Error(string m) { Write("ERROR", m); }

        public void Write(string level, string message)
        {
            string line = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture) + " [" + level + "] " + message;
            lock (gate)
            {
                all.AppendLine(line);
                if (file != null) try { File.AppendAllText(file, line + "\r\n", new UTF8Encoding(false)); } catch (Exception) { }
            }
            var h = Line;
            if (h != null) try { h(line); } catch (Exception) { }
        }

        // From now on lines also go to C:\ProgramData\Orbit\setup.log (what was logged before is written first).
        public void AttachFile(string path)
        {
            lock (gate)
            {
                if (file != null) return;
                try
                {
                    if (File.Exists(path) && new FileInfo(path).Length > 1024 * 1024)
                    {
                        string old = path + ".1";
                        if (File.Exists(old)) File.Delete(old);
                        File.Move(path, old);
                    }
                    File.AppendAllText(path, all.ToString(), new UTF8Encoding(false));
                    file = path;
                }
                catch (Exception) { }
            }
        }

        public string FilePath { get { return file; } }
        public string Text { get { lock (gate) { return all.ToString(); } } }
    }

    // ---------------------------------------------------------------------- folders and files
    public static class SafeFiles
    {
        public static readonly SecurityIdentifier System = new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null);
        public static readonly SecurityIdentifier Admins = new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null);
        public static readonly SecurityIdentifier Users = new SecurityIdentifier(WellKnownSidType.BuiltinUsersSid, null);
        const string TrustedInstaller = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464";

        public static bool IsElevated()
        {
            using (var id = WindowsIdentity.GetCurrent())
                return new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator);
        }

        [DllImport("netapi32.dll", CharSet = CharSet.Unicode)]
        static extern int NetLocalGroupGetMembers(string server, string group, int level, out IntPtr buffer, int prefMaxLen, out int read, out int total, IntPtr resume);

        [DllImport("netapi32.dll")]
        static extern int NetApiBufferFree(IntPtr buffer);

        static HashSet<string> adminMembers;

        // The direct members of the local Administrators group (like Install-Orbit.ps1's Get-TrustedOwnerSids): files
        // an earlier install made as one of them are trusted. Empty when the group can't be read.
        static HashSet<string> LocalAdminMembers()
        {
            if (adminMembers != null) return adminMembers;
            var set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            try
            {
                string group = ((NTAccount)Admins.Translate(typeof(NTAccount))).Value;   // localized name
                int slash = group.IndexOf('\\');
                if (slash >= 0) group = group.Substring(slash + 1);
                IntPtr buf; int read, total;
                if (NetLocalGroupGetMembers(null, group, 0, out buf, -1, out read, out total, IntPtr.Zero) == 0 && buf != IntPtr.Zero)
                {
                    try
                    {
                        for (int i = 0; i < read; i++) set.Add(new SecurityIdentifier(Marshal.ReadIntPtr(buf, i * IntPtr.Size)).Value);
                    }
                    finally { NetApiBufferFree(buf); }
                }
            }
            catch (Exception) { }
            adminMembers = set;
            return set;
        }

        // SYSTEM, Administrators, TrustedInstaller, the account running Setup and the local administrators: what a
        // normal user can never set as the owner of a file or folder they make.
        public static bool TrustedOwner(string sid)
        {
            if (sid == null) return false;
            if (sid == System.Value || sid == Admins.Value || sid == TrustedInstaller) return true;
            using (var id = WindowsIdentity.GetCurrent()) if (id.User != null && sid == id.User.Value) return true;
            return LocalAdminMembers().Contains(sid);
        }

        // The owner SID of a file or folder; null when it can't be read.
        public static string OwnerOf(FileSystemInfo it)
        {
            if (it == null) return null;
            try
            {
                if (it is DirectoryInfo) return Directory.GetAccessControl(it.FullName, AccessControlSections.Owner).GetOwner(typeof(SecurityIdentifier)).Value;
                return File.GetAccessControl(it.FullName, AccessControlSections.Owner).GetOwner(typeof(SecurityIdentifier)).Value;
            }
            catch (Exception) { return null; }
        }

        static bool IsLink(FileSystemInfo fi) { return (fi.Attributes & FileAttributes.ReparsePoint) != 0; }

        static string RandomHex(int bytes)
        {
            byte[] rnd = new byte[bytes];
            using (var rng = new System.Security.Cryptography.RNGCryptoServiceProvider()) rng.GetBytes(rnd);
            return BitConverter.ToString(rnd).Replace("-", "").ToLowerInvariant();
        }

        // Renames a folder aside to "<path>.old-<time>" (same parent) and returns the new path. Its content is never used
        // again; it stays for a look.
        public static string MoveAside(string path)
        {
            string aside = path.TrimEnd('\\') + ".old-" + DateTime.Now.ToString("yyyyMMdd-HHmmss", CultureInfo.InvariantCulture);
            if (Existing(aside) != null) aside += "-" + RandomHex(3);
            Directory.Move(path, aside);
            return aside;
        }

        // A folder at $path that is ours: a real folder (no link) whose owner is trusted. A missing one is made with
        // $acl in the create call itself (no moment with inherited rights). A folder a normal user made is never locked
        // in place: a handle they opened before keeps its rights after an ACL change (security review B7); it is moved
        // aside first. A link or file there is removed (a link's target stays untouched).
        public static void MakeOwnFolder(string path, DirectorySecurity acl, SetupLog log)
        {
            for (int attempt = 1; ; attempt++)
            {
                FileSystemInfo cur = Existing(path);
                if (cur != null && (IsLink(cur) || !(cur is DirectoryInfo)))
                {
                    RemoveNoFollow(cur);
                    log.Warn(path + " was a link or a file, not a folder: removed (a link's target is untouched)");
                }
                else if (cur != null && !TrustedOwner(OwnerOf(cur)))
                {
                    string aside = MoveAside(path);
                    log.Warn(path + " was made by a normal user, not by Orbit: moved aside to " + aside + " (nothing in it is used); a new folder is made");
                }
                if (!Directory.Exists(path)) Directory.CreateDirectory(path, acl);
                cur = Existing(path);
                if (cur is DirectoryInfo && !IsLink(cur) && TrustedOwner(OwnerOf(cur))) break;
                if (attempt >= 3) throw new IOException(path + " keeps being replaced by someone else (owner " + (OwnerOf(cur) ?? "unknown") + ")");
            }
            Directory.SetAccessControl(path, acl);
        }

        // Deletes a file or folder without ever following a junction or symbolic link (a link is removed as a
        // link, whatever it points to stays untouched).
        public static void RemoveNoFollow(FileSystemInfo item)
        {
            item.Refresh();
            if (!item.Exists) return;
            var dir = item as DirectoryInfo;
            if (dir != null)
            {
                if (!IsLink(dir))
                {
                    foreach (FileSystemInfo c in dir.GetFileSystemInfos()) RemoveNoFollow(c);
                    dir.Attributes = FileAttributes.Normal;
                }
                Directory.Delete(dir.FullName, false);
            }
            else
            {
                if (!IsLink(item)) item.Attributes = FileAttributes.Normal;
                File.Delete(item.FullName);
            }
        }

        static FileSystemInfo Existing(string path)
        {
            var d = new DirectoryInfo(path);
            if (d.Exists) return d;
            var f = new FileInfo(path);
            if (f.Exists) return f;
            return null;
        }

        static DirectorySecurity AdminOnly(bool usersMayTraverse)
        {
            var sec = new DirectorySecurity();
            sec.SetAccessRuleProtection(true, false);
            sec.SetOwner(Admins);
            var inh = InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit;
            sec.AddAccessRule(new FileSystemAccessRule(System, FileSystemRights.FullControl, inh, PropagationFlags.None, AccessControlType.Allow));
            sec.AddAccessRule(new FileSystemAccessRule(Admins, FileSystemRights.FullControl, inh, PropagationFlags.None, AccessControlType.Allow));
            if (usersMayTraverse)
                sec.AddAccessRule(new FileSystemAccessRule(Users, FileSystemRights.Traverse | FileSystemRights.ReadAttributes | FileSystemRights.Synchronize,
                    InheritanceFlags.None, PropagationFlags.None, AccessControlType.Allow));
            return sec;
        }

        // C:\ProgramData\Orbit with the same ACL Install-Orbit.ps1 gives it (SYSTEM + Administrators, users may
        // only pass through). A link or file in its place is removed; a folder a normal user made is moved aside and a
        // new one is made with the ACL in the create call (MakeOwnFolder). Then the few names Setup itself uses are
        // checked: a link or an item a normal user owns is removed.
        public static void PrepareDataDir(SetupLog log)
        {
            string root = OrbitPaths.DataDir;
            MakeOwnFolder(root, AdminOnly(true), log);

            foreach (string name in new[] { "setup", "setup.log", "setup.log.1", "setup.lock", "details.json", "details.json.tmp" })
            {
                string p = Path.Combine(root, name);
                FileSystemInfo it = Existing(p);
                if (it == null) continue;
                if (IsLink(it) || !TrustedOwner(OwnerOf(it)))
                {
                    RemoveNoFollow(it);
                    log.Warn("Removed " + p + " (a link, or not owned by SYSTEM/Administrators)");
                }
            }
        }

        // A new, empty folder for this run: C:\Program Files\Orbit\setup-temp\run-<time>-<random>, SYSTEM +
        // Administrators only. Normal users can't create anything under C:\Program Files, so nobody can have prepared
        // a part of this path (security review B7); setup-temp itself is made fresh with its ACL in the create call.
        // Older runs are removed first, also the old place C:\ProgramData\Orbit\setup (Orbit Setup 0.2.5 and older).
        public static string NewRunDir(SetupLog log)
        {
            foreach (string old in new[] { OrbitPaths.SetupWorkRoot, OrbitPaths.SetupTempRoot })
            {
                FileSystemInfo cur = Existing(old);
                if (cur == null) continue;
                try { RemoveNoFollow(cur); }
                catch (Exception e) { log.Warn("Could not remove the old setup folder " + old + ": " + e.Message); }
            }
            string program = OrbitPaths.ProgramDir;
            FileSystemInfo pd = Existing(program);
            if (pd != null && (IsLink(pd) || !(pd is DirectoryInfo))) throw new IOException(program + " is not a normal folder");
            if (pd == null) Directory.CreateDirectory(program);   // like Install-Orbit.ps1: C:\Program Files' rights (users read only)
            string work = OrbitPaths.SetupTempRoot;
            MakeOwnFolder(work, AdminOnly(false), log);
            string run = Path.Combine(work, "run-" + DateTime.Now.ToString("yyyyMMdd-HHmmss", CultureInfo.InvariantCulture) + "-" + RandomHex(4));
            Directory.CreateDirectory(run);
            return run;
        }

        public static void RemoveRunDir(string run, SetupLog log)
        {
            if (string.IsNullOrEmpty(run)) return;
            try { var d = new DirectoryInfo(run); if (d.Exists) RemoveNoFollow(d); }
            catch (Exception e) { log.Warn("Could not remove " + run + ": " + e.Message); }
            // setup-temp too, when nothing else is left in it.
            try { var w = new DirectoryInfo(OrbitPaths.SetupTempRoot); if (w.Exists && !IsLink(w) && w.GetFileSystemInfos().Length == 0) w.Delete(); }
            catch (Exception) { }
        }

        // One Setup at a time: a lock file in the admin-only data folder (a named mutex could be taken by any user).
        public static FileStream TakeLock()
        {
            try { return new FileStream(OrbitPaths.SetupLock, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None); }
            catch (IOException) { return null; }
        }

        // details.json: SYSTEM + Administrators full control, every user may read it. Written to a temp file and
        // moved into place, so a reader never sees half a file.
        public static void WriteDetails(PcDetails details)
        {
            string path = OrbitPaths.DetailsFile;
            string tmp = path + ".tmp";
            var fsec = new FileSecurity();
            fsec.SetAccessRuleProtection(true, false);
            fsec.SetOwner(Admins);
            fsec.AddAccessRule(new FileSystemAccessRule(System, FileSystemRights.FullControl, AccessControlType.Allow));
            fsec.AddAccessRule(new FileSystemAccessRule(Admins, FileSystemRights.FullControl, AccessControlType.Allow));
            fsec.AddAccessRule(new FileSystemAccessRule(Users, FileSystemRights.Read | FileSystemRights.Synchronize, AccessControlType.Allow));
            byte[] bytes = new UTF8Encoding(false).GetBytes(details.ToJson());
            if (File.Exists(tmp)) File.Delete(tmp);
            using (var fs = new FileStream(tmp, FileMode.CreateNew, FileSystemRights.Write | FileSystemRights.ReadData | FileSystemRights.Synchronize,
                FileShare.None, 4096, FileOptions.None, fsec))
            {
                fs.Write(bytes, 0, bytes.Length);
            }
            if (File.Exists(path)) File.Replace(tmp, path, null, true);
            else File.Move(tmp, path);
            // File.Replace keeps the old file's ACL: set ours again.
            File.SetAccessControl(path, fsec);
        }
    }

    // ---------------------------------------------------------------------- the package zip
    public static class PackageZip
    {
        public const long MaxUnpackedBytes = 400L * 1024 * 1024;
        public const int MaxEntries = 5000;
        static readonly string[] Reserved = { "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
                                              "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9" };

        // The full path for a zip entry inside $root, or an exception for anything that could land outside it
        // ("..", absolute paths, drive letters, ':' streams, device names, names Windows would change).
        public static string SafeTarget(string root, string entryName)
        {
            if (string.IsNullOrEmpty(entryName)) throw new InvalidDataException("empty name in the package");
            string n = entryName.Replace('\\', '/');
            if (n.StartsWith("/", StringComparison.Ordinal)) throw new InvalidDataException("absolute path in the package: " + entryName);
            if (n.IndexOf(':') >= 0) throw new InvalidDataException("drive or stream name in the package: " + entryName);
            if (n.EndsWith("/", StringComparison.Ordinal)) n = n.Substring(0, n.Length - 1);
            if (n.Length == 0) throw new InvalidDataException("empty name in the package");
            char[] bad = Path.GetInvalidFileNameChars();
            foreach (string seg in n.Split('/'))
            {
                if (seg.Length == 0 || seg == "." || seg == "..") throw new InvalidDataException("unsafe path in the package: " + entryName);
                if (seg.IndexOfAny(bad) >= 0) throw new InvalidDataException("unsafe characters in the package: " + entryName);
                if (seg.EndsWith(".", StringComparison.Ordinal) || seg.EndsWith(" ", StringComparison.Ordinal) || seg.StartsWith(" ", StringComparison.Ordinal))
                    throw new InvalidDataException("unsafe name in the package: " + entryName);
                string stem = seg.Split('.')[0].ToUpperInvariant();
                if (Array.IndexOf(Reserved, stem) >= 0) throw new InvalidDataException("device name in the package: " + entryName);
            }
            string full = Path.GetFullPath(Path.Combine(root, n.Replace('/', '\\')));
            string rootFull = Path.GetFullPath(root).TrimEnd('\\') + "\\";
            if (!full.StartsWith(rootFull, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException("path outside the setup folder: " + entryName);
            return full;
        }

        // Extracts $zipPath into the empty folder $dest. Every name is checked before anything is written.
        public static int Extract(string zipPath, string dest)
        {
            int files = 0;
            long total = 0;
            using (var fs = new FileStream(zipPath, FileMode.Open, FileAccess.Read, FileShare.Read))
            using (var zip = new ZipArchive(fs, ZipArchiveMode.Read))
            {
                if (zip.Entries.Count > MaxEntries) throw new InvalidDataException("the package has too many files");
                var targets = new List<KeyValuePair<ZipArchiveEntry, string>>();
                var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                foreach (ZipArchiveEntry e in zip.Entries)
                {
                    string t = SafeTarget(dest, e.FullName);
                    bool isDir = e.FullName.EndsWith("/", StringComparison.Ordinal) || e.FullName.EndsWith("\\", StringComparison.Ordinal);
                    if (!isDir && !seen.Add(t)) throw new InvalidDataException("the package has a file twice: " + e.FullName);
                    total += e.Length;
                    if (total > MaxUnpackedBytes) throw new InvalidDataException("the package unpacks to more than the allowed size");
                    targets.Add(new KeyValuePair<ZipArchiveEntry, string>(isDir ? null : e, t));
                }
                foreach (var kv in targets)
                {
                    if (kv.Key == null) { Directory.CreateDirectory(kv.Value); continue; }
                    Directory.CreateDirectory(Path.GetDirectoryName(kv.Value));
                    using (Stream src = kv.Key.Open())
                    using (var dst = new FileStream(kv.Value, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                    {
                        src.CopyTo(dst);
                    }
                    files++;
                }
            }
            return files;
        }
    }

    // ---------------------------------------------------------------------- Install-Orbit.ps1
    public sealed class InstallerRun
    {
        public const string OkLine = "=== Orbit install finished OK ===";
        public int ExitCode = -1;
        public bool SawOk;
        public string LastError;
        public bool TimedOut;

        static string PowerShellExe()
        {
            string windir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            // A 32-bit process on 64-bit Windows would get the 32-bit PowerShell through System32; use Sysnative.
            if (Environment.Is64BitOperatingSystem && !Environment.Is64BitProcess)
                return Path.Combine(windir, @"Sysnative\WindowsPowerShell\v1.0\powershell.exe");
            return Path.Combine(windir, @"System32\WindowsPowerShell\v1.0\powershell.exe");
        }

        // Runs the package's installer and reports each new install.log line. $onLine gets the text after the
        // time stamp; $percent (0-100) follows the known steps of Install-Orbit.ps1.
        public static InstallerRun Run(string script, OrbitServer server, SetupLog log, Action<string, int> onLine, TimeSpan limit)
        {
            var result = new InstallerRun();
            string logPath = OrbitPaths.InstallLog;
            long offset = 0;
            try { if (File.Exists(logPath)) offset = new FileInfo(logPath).Length; } catch (Exception) { }

            var args = new StringBuilder();
            args.Append("-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"").Append(script).Append('"');
            if (server != null)
            {
                args.Append(" -OrbitServer ").Append(server.Ip);
                if (server.IsAltPortSet) args.Append(" -PortSet Alt");
            }
            args.Append(PreInstallAv.InstallerArgs());   // request 152: " -TrustRootCa" when the Details tick box is on
            args.Append(AntivirusStep.InstallerArgs());   // T11: " -NoDefenderExclusion" when the tick box is off
            var psi = new ProcessStartInfo(PowerShellExe(), args.ToString());
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.WorkingDirectory = Path.GetDirectoryName(script);
            log.Info("Running " + psi.FileName + " " + psi.Arguments);

            var tail = new LogTail(logPath, offset);
            using (var p = new Process())
            {
                p.StartInfo = psi;
                p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { };   // install.log has the same lines
                p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (!string.IsNullOrEmpty(e.Data)) log.Warn("installer: " + e.Data); };
                p.Start();
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                var sw = Stopwatch.StartNew();
                while (!p.WaitForExit(500))
                {
                    Pump(tail, result, onLine);
                    if (sw.Elapsed > limit)
                    {
                        result.TimedOut = true;
                        try { p.Kill(); } catch (Exception) { }
                        break;
                    }
                }
                p.WaitForExit();
                Pump(tail, result, onLine);
                result.ExitCode = result.TimedOut ? -1 : p.ExitCode;
            }
            return result;
        }

        static void Pump(LogTail tail, InstallerRun result, Action<string, int> onLine)
        {
            foreach (string raw in tail.ReadNew())
            {
                // "2026-09-30 10:15:03 [INFO] message"
                string msg = raw;
                if (raw.Length > 20 && raw[4] == '-' && raw[10] == ' ') msg = raw.Substring(20);
                if (msg.StartsWith("[INFO] ", StringComparison.Ordinal)) msg = msg.Substring(7);
                if (msg.IndexOf(OkLine, StringComparison.Ordinal) >= 0) result.SawOk = true;
                if (msg.StartsWith("[ERROR] ", StringComparison.Ordinal)) result.LastError = msg.Substring(8);
                if (onLine != null) onLine(msg, Percent(msg));
            }
        }

        // Rough progress through Install-Orbit.ps1 (-1 = no change).
        public static int Percent(string m)
        {
            if (m.StartsWith("=== Orbit install", StringComparison.Ordinal) && m.IndexOf("started", StringComparison.Ordinal) > 0) return 5;
            if (m.StartsWith("Role:", StringComparison.Ordinal)) return 8;
            if (m.StartsWith("Data folder ready", StringComparison.Ordinal)) return 12;
            if (m.StartsWith("Orbit server reachable", StringComparison.Ordinal) || m.StartsWith("No candidate answered", StringComparison.Ordinal)) return 16;
            if (m.StartsWith("hosts:", StringComparison.Ordinal)) return 20;
            if (m.StartsWith("Orbit files copied", StringComparison.Ordinal)) return 28;
            if (m.StartsWith("Running msiexec", StringComparison.Ordinal)) return 35;
            if (m.StartsWith("Zabbix Agent 2 MSI done", StringComparison.Ordinal) || m.StartsWith("Zabbix Agent 2 already installed", StringComparison.Ordinal)) return 60;
            if (m.StartsWith("Zabbix Agent 2 restarted", StringComparison.Ordinal)) return 66;
            if (m.StartsWith("Update channel pinned", StringComparison.Ordinal)) return 70;
            if (m.StartsWith("Scheduled task registered", StringComparison.Ordinal)) return 75;
            if (m.StartsWith("Tray app", StringComparison.Ordinal)) return 80;
            if (m.StartsWith("MeshCentral agent", StringComparison.Ordinal)) return 95;
            if (m.StartsWith(OkLine, StringComparison.Ordinal)) return 100;
            return -1;
        }
    }

    // Follows a log file that another process appends to.
    public sealed class LogTail
    {
        readonly string path;
        long offset;
        readonly StringBuilder partial = new StringBuilder();
        readonly Decoder dec = new UTF8Encoding(false).GetDecoder();

        public LogTail(string path, long offset) { this.path = path; this.offset = offset; }

        public List<string> ReadNew()
        {
            var lines = new List<string>();
            try
            {
                if (!File.Exists(path)) return lines;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    if (fs.Length < offset) offset = 0;   // the file was replaced
                    fs.Seek(offset, SeekOrigin.Begin);
                    var buf = new byte[65536];
                    int n;
                    while ((n = fs.Read(buf, 0, buf.Length)) > 0)
                    {
                        int start = 0;
                        if (offset == 0 && n >= 3 && buf[0] == 0xEF && buf[1] == 0xBB && buf[2] == 0xBF) start = 3;
                        offset += n;
                        var chars = new char[dec.GetCharCount(buf, start, n - start)];
                        dec.GetChars(buf, start, n - start, chars, 0);
                        partial.Append(chars);
                    }
                }
                string text = partial.ToString();
                int last = text.LastIndexOf('\n');
                if (last >= 0)
                {
                    foreach (string l in text.Substring(0, last).Split('\n'))
                    {
                        string t = l.TrimEnd('\r');
                        if (t.Length > 0) lines.Add(t);
                    }
                    partial.Clear();
                    partial.Append(text.Substring(last + 1));
                }
            }
            catch (Exception) { }
            return lines;
        }
    }

    // ---------------------------------------------------------------------- installed.json and the update identity
    public sealed class InstalledState
    {
        public string DeviceKey, Dashboard, CaThumbprint, Hostname, Version;

        public static InstalledState Load()
        {
            string p = OrbitPaths.InstalledFile;
            if (!File.Exists(p)) return null;
            object root = Json.Parse(File.ReadAllText(p, Encoding.UTF8));
            var s = new InstalledState();
            s.DeviceKey = Json.Str(root, "device_key");
            if (string.IsNullOrEmpty(s.DeviceKey))
            {
                string meta = Json.Str(root, "host_metadata") ?? "";
                foreach (string part in meta.Split(';')) if (part.StartsWith("key=", StringComparison.Ordinal)) s.DeviceKey = part.Substring(4);
            }
            s.Dashboard = Json.Str(root, "dashboard");
            s.CaThumbprint = Json.Str(root, "ca_thumbprint");
            s.Hostname = Json.Str(root, "hostname");
            s.Version = Json.Str(root, "version");
            return s;
        }

        // "https://orbit:8443" -> host + port.
        public bool TryDashboard(out string host, out int port)
        {
            host = null; port = ServerAddress.MainPort;
            string d = Dashboard ?? "";
            if (!d.StartsWith("https://", StringComparison.OrdinalIgnoreCase)) return false;
            string rest = d.Substring(8).TrimEnd('/');
            int c = rest.LastIndexOf(':');
            if (c > 0)
            {
                if (!int.TryParse(rest.Substring(c + 1), NumberStyles.None, CultureInfo.InvariantCulture, out port)) return false;
                rest = rest.Substring(0, c);
            }
            host = rest;
            return host.Length > 0;
        }

        // The PC's update identity (64 hex digits, admin-only file), sent as "Authorization: Orbit-Agent <id>".
        public static string UpdateIdentity()
        {
            string p = OrbitPaths.UpdateIdFile;
            if (!File.Exists(p)) return null;
            string id = File.ReadAllText(p, Encoding.ASCII).Trim().ToLowerInvariant();
            if (id.Length != 64) return null;
            foreach (char c in id) if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return null;
            return id;
        }
    }

    // ---------------------------------------------------------------------- the person at the PC
    public static class SignedInUser
    {
        [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool WTSQuerySessionInformation(IntPtr server, int sessionId, int infoClass, out IntPtr buffer, out int bytes);

        [DllImport("wtsapi32.dll")]
        static extern void WTSFreeMemory(IntPtr memory);

        [DllImport("netapi32.dll", CharSet = CharSet.Unicode)]
        static extern int NetUserGetInfo(string server, string user, int level, out IntPtr buffer);

        [DllImport("netapi32.dll")]
        static extern int NetApiBufferFree(IntPtr buffer);

        [DllImport("secur32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool GetUserNameEx(int nameFormat, StringBuilder name, ref int size);

        const int WTSUserName = 5, WTSDomainName = 7, NameDisplay = 3;

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct USER_INFO_10 { public string name; public string comment; public string usr_comment; public string full_name; }

        static string SessionString(int infoClass)
        {
            IntPtr buf; int len;
            // -1 = the session this process runs in (the desktop the person sees, also when Setup runs elevated
            // with another admin's password).
            if (!WTSQuerySessionInformation(IntPtr.Zero, -1, infoClass, out buf, out len)) return null;
            try { return Marshal.PtrToStringUni(buf); } finally { WTSFreeMemory(buf); }
        }

        // The full name of the person signed in to this desktop, else their user name; null when unknown.
        public static string FullName()
        {
            try
            {
                string user = SessionString(WTSUserName);
                string domain = SessionString(WTSDomainName);
                if (string.IsNullOrEmpty(user)) return null;
                bool local = string.IsNullOrEmpty(domain) || string.Equals(domain, Environment.MachineName, StringComparison.OrdinalIgnoreCase);
                if (local)
                {
                    IntPtr b;
                    if (NetUserGetInfo(null, user, 10, out b) == 0 && b != IntPtr.Zero)
                    {
                        try
                        {
                            var ui = (USER_INFO_10)Marshal.PtrToStructure(b, typeof(USER_INFO_10));
                            if (!string.IsNullOrWhiteSpace(ui.full_name)) return ui.full_name.Trim();
                        }
                        finally { NetApiBufferFree(b); }
                    }
                }
                else
                {
                    // A domain account: the display name is known when that same account runs Setup.
                    using (var id = WindowsIdentity.GetCurrent())
                    {
                        if (id.Name != null && id.Name.EndsWith("\\" + user, StringComparison.OrdinalIgnoreCase))
                        {
                            var sb = new StringBuilder(256); int size = sb.Capacity;
                            if (GetUserNameEx(NameDisplay, sb, ref size) && sb.Length > 0) return sb.ToString();
                        }
                    }
                }
                return user;
            }
            catch (Exception) { return null; }
        }
    }
}
