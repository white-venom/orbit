// Orbit tray: the copy-paste report (docs/clipboard-report.md).
//
// What is recorded (metadata; never the copied content, except a short text preview where IT asks for it):
//   - Every copy in this session. Windows has no paste event, so pastes can't be seen. Per copy: the time (UTC), the app
//     that put it on the clipboard (GetClipboardOwner; else the window in front) and its window title (120 characters),
//     the type (text | files | image | other), the text length and the SHA-256 of the text (UTF-8; text longer than
//     1 million characters: the length only), the names and sizes of copied files (at most 50), a picture's
//     width x height. Password managers mark their data
//     ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore", "CanIncludeInClipboardHistory" = 0):
//     then only "excluded" is written, nothing is read. A copy that came through Remote Desktop (owner rdpclip or mstsc)
//     is recorded by its type only: reading it would pull the data over the RDP link.
//   - Files written to a USB drive while this session is the one at the PC's screen (the console session), one record
//     per drive and 10 seconds; at most 500 names are kept per record, more files are only counted ("more"). The
//     drive's watch is dropped when Windows asks to remove it ("Eject" keeps working); a drive whose "may it be removed?"
//     message can't be registered is not watched at all.
// What is kept follows policy\clipboard-log.json (the policy engine writes it from the restriction profile's
// clipboard_log): off = nothing, metadata = the default (also when the file is missing), preview = plus the first 100
// characters of copied text.
// Threads: the window's thread only copies what a copy offers while the clipboard is open (as short as possible); the
// hash, the preview, the records, the USB batches and the file are done by one background thread (ClipWorker).
// Hand-off: one JSON line per record appended to C:\ProgramData\Orbit\clip\<session id>-<user SID>.jsonl (users may
// create files there and only append to their own); the SYSTEM collector collectors\clipboard.ps1 ships the lines every
// minute and empties the file. When that name is taken by a file this user can't append to (another user made it
// first), the lines go to a fresh <session id>-<user SID>-<8 hex>.jsonl instead (logged once in the user's
// %LOCALAPPDATA%\Orbit\tray.log); the collector reads both forms and checks that the file's owner is the SID.
// Limits: the same thing copied again within 2 seconds counts once; at most 300 copies an hour (then one "throttled"
// record); at most 32 copies (4 million characters of text) wait for the background thread (then one "throttled"
// record); the file never grows past 5 MB; at most 1000 lines wait in memory.
// Nothing here may stop the tray: every step catches its own errors.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Orbit.Shared;

namespace Orbit.Tray
{
    // ---------------------------------------------------------------------- rules (pure, self-tested)
    public static class ClipRules
    {
        public const string Off = "off", Metadata = "metadata", Preview = "preview";
        public const int PreviewChars = 100;
        public const int TitleChars = 120;
        public const int MaxFiles = 50;
        public const int HourCap = 300;
        public static readonly TimeSpan DedupeWindow = TimeSpan.FromSeconds(2);
        public static readonly TimeSpan UsbBatch = TimeSpan.FromSeconds(10);
        public const long MaxFileBytes = 5L * 1024 * 1024;
        public const int MaxQueued = 1000;
        public const int MaxHashChars = 1024 * 1024;        // longer text: length only (copied while the clipboard is open)
        public const int MaxUsbNames = 500;                 // names kept per USB record; more files are only counted
        public const int MaxJobs = 32;                      // copies waiting for the background thread
        public const long MaxJobChars = 4L * 1024 * 1024;   // text characters waiting for the background thread
        public const int MaxFallbacks = 5;                  // fresh file names per tray run

        public static string ClipDir { get { return Path.Combine(OrbitPaths.DataDir, "clip"); } }
        public static string PolicyFile { get { return Path.Combine(UsbAccess.PolicyDir, "clipboard-log.json"); } }

        // "off" | "metadata" | "preview" from policy\clipboard-log.json; anything else (missing, bad) = metadata.
        public static string ParseMode(string json)
        {
            try
            {
                string m = Json.Str(Json.Parse(json), "mode");
                if (m == Off || m == Metadata || m == Preview) return m;
            }
            catch (Exception) { }
            return Metadata;
        }

        public static string ReadMode(string path)
        {
            try
            {
                if (!File.Exists(path) || new FileInfo(path).Length > 4096) return Metadata;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var sr = new StreamReader(fs, new UTF8Encoding(false), true))
                    return ParseMode(sr.ReadToEnd());
            }
            catch (Exception) { return Metadata; }
        }

        public static string FileName(int session, string sid) { return session.ToString(CultureInfo.InvariantCulture) + "-" + sid + ".jsonl"; }

        // "<session>-<SID>.jsonl" -> "<session>-<SID>-<8 hex>.jsonl" (the name to use when the first one is taken).
        public static string FallbackName(string fileName, string hex8)
        {
            string stem = fileName.EndsWith(".jsonl", StringComparison.OrdinalIgnoreCase) ? fileName.Substring(0, fileName.Length - 6) : fileName;
            return stem + "-" + hex8 + ".jsonl";
        }

        public static string RandomHex8()
        {
            var b = new byte[4];
            using (var rng = RandomNumberGenerator.Create()) rng.GetBytes(b);
            var sb = new StringBuilder(8);
            foreach (byte x in b) sb.Append(x.ToString("x2", CultureInfo.InvariantCulture));
            return sb.ToString();
        }

        public static string IsoUtc(DateTime utc) { return utc.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", CultureInfo.InvariantCulture); }

        public static bool Excluded(bool excludeFormat, bool viewerIgnore, int? canIncludeInHistory)
        {
            return excludeFormat || viewerIgnore || (canIncludeInHistory.HasValue && canIncludeInHistory.Value == 0);
        }

        // The type of a copy from what the clipboard offers: files win over text (Explorer offers both), text over a
        // picture (Excel offers both).
        public static string Classify(bool files, bool text, bool image, bool any)
        {
            if (files) return "files";
            if (text) return "text";
            if (image) return "image";
            return any ? "other" : null;
        }

        public static string Sha256Hex(string text)
        {
            using (var sha = SHA256.Create())
            {
                byte[] h = sha.ComputeHash(new UTF8Encoding(false).GetBytes(text ?? ""));
                var sb = new StringBuilder(64);
                foreach (byte b in h) sb.Append(b.ToString("x2", CultureInfo.InvariantCulture));
                return sb.ToString();
            }
        }

        // Control characters and line breaks become one space; at most `max` characters.
        public static string OneLine(string text, int max)
        {
            if (string.IsNullOrEmpty(text)) return null;
            var sb = new StringBuilder(Math.Min(text.Length, max + 8));
            bool space = false;
            foreach (char c in text)
            {
                if (sb.Length >= max) break;
                if (char.IsControl(c)) { if (!space && sb.Length > 0) { sb.Append(' '); space = true; } continue; }
                sb.Append(c);
                space = c == ' ';
            }
            string t = sb.ToString().Trim();
            return t.Length == 0 ? null : t;
        }

        public static Dictionary<string, object> Record(string kind, DateTime utc, string app, string title)
        {
            var d = new Dictionary<string, object>();
            d["v"] = 1;
            d["at"] = IsoUtc(utc);
            d["kind"] = kind;
            if (!string.IsNullOrEmpty(app)) d["app"] = OneLine(app, 128);
            string t = OneLine(title, TitleChars);
            if (t != null) d["title"] = t;
            return d;
        }

        public static List<object> FileList(IList<KeyValuePair<string, long?>> files, out long bytes)
        {
            var list = new List<object>();
            bytes = 0;
            foreach (var f in files.Take(MaxFiles))
            {
                var e = new Dictionary<string, object>();
                e["n"] = OneLine(f.Key, 255) ?? "?";
                if (f.Value.HasValue) { e["s"] = f.Value.Value; bytes += f.Value.Value; }
                list.Add(e);
            }
            return list;
        }

        // USB: paths that are not the user's files (Windows' own folders, Office lock files, temporary files).
        public static bool UsbIgnored(string relative)
        {
            if (string.IsNullOrEmpty(relative)) return true;
            string r = relative.Replace('/', '\\').TrimStart('\\');
            if (r.StartsWith("System Volume Information", StringComparison.OrdinalIgnoreCase) ||
                r.StartsWith("$RECYCLE.BIN", StringComparison.OrdinalIgnoreCase)) return true;
            string name = Path.GetFileName(r);
            if (name.StartsWith("~$", StringComparison.Ordinal) || name.StartsWith(".~", StringComparison.Ordinal)) return true;
            string lower = name.ToLowerInvariant();
            return lower == "thumbs.db" || lower == "desktop.ini" || lower.EndsWith(".tmp", StringComparison.Ordinal) ||
                lower.EndsWith(".crdownload", StringComparison.Ordinal) || lower.EndsWith(".partial", StringComparison.Ordinal);
        }

        // "E: (KINGSTON)" or "E:".
        public static string DriveText(string root, string label)
        {
            string d = (root ?? "").TrimEnd('\\');
            string l = OneLine(label, 32);
            return l != null ? d + " (" + l + ")" : d;
        }

        // FILEGROUPDESCRIPTORW (virtual files: Outlook attachments, ...): names and sizes.
        public static List<KeyValuePair<string, long?>> ParseFileGroup(byte[] data, out int count)
        {
            var list = new List<KeyValuePair<string, long?>>();
            count = 0;
            if (data == null || data.Length < 4) return list;
            int n = BitConverter.ToInt32(data, 0);
            if (n < 0) return list;
            const int Size = 592;
            int fit = Math.Min(n, (data.Length - 4) / Size);
            count = n;
            for (int i = 0; i < fit && list.Count < MaxFiles; i++)
            {
                int o = 4 + i * Size;
                uint flags = BitConverter.ToUInt32(data, o);
                long size = ((long)BitConverter.ToUInt32(data, o + 64) << 32) | BitConverter.ToUInt32(data, o + 68);
                string name = Encoding.Unicode.GetString(data, o + 72, 520);
                int z = name.IndexOf('\0');
                if (z >= 0) name = name.Substring(0, z);
                if (name.Length == 0) continue;
                list.Add(new KeyValuePair<string, long?>(Path.GetFileName(name), (flags & 0x40) != 0 ? (long?)size : null));
            }
            return list;
        }
    }

    // A short log in the user's own profile (%LOCALAPPDATA%\Orbit\tray.log, started again past 64 KB): problems the tray
    // works around (a taken copy-report file name, a USB drive it can't watch).
    public static class TrayLog
    {
        static readonly object gate = new object();

        public static void Write(string message)
        {
            try
            {
                lock (gate)
                {
                    string dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Orbit");
                    Directory.CreateDirectory(dir);
                    string file = Path.Combine(dir, "tray.log");
                    var fi = new FileInfo(file);
                    if (fi.Exists && fi.Length > 64 * 1024) fi.Delete();
                    File.AppendAllText(file, ClipRules.IsoUtc(DateTime.UtcNow) + "  " + message + "\r\n", new UTF8Encoding(false));
                }
            }
            catch (Exception) { }
        }
    }

    // Dedupe (the same copy within 2 s counts once) and the hourly cap (one "throttled" record, then nothing until the
    // hour is over). Used by the background thread only.
    public sealed class ClipLimiter
    {
        string lastKey;
        DateTime lastAt = DateTime.MinValue;
        DateTime windowStart = DateTime.MinValue;
        int count;
        bool throttled;
        readonly int cap;

        public ClipLimiter(int cap) { this.cap = cap; }

        // "record" | "duplicate" | "throttle" (write the one throttled record) | "drop"
        public string Decide(DateTime utc, string key)
        {
            if (key != null && key == lastKey && utc - lastAt < ClipRules.DedupeWindow && utc >= lastAt) { lastAt = utc; return "duplicate"; }
            lastKey = key;
            lastAt = utc;
            if (utc - windowStart >= TimeSpan.FromHours(1) || utc < windowStart) { windowStart = utc; count = 0; throttled = false; }
            if (count < cap) { count++; return "record"; }
            if (!throttled) { throttled = true; return "throttle"; }
            return "drop";
        }
    }

    // ---------------------------------------------------------------------- the background thread
    // Everything slow runs here, one job after the other: a copy's hash, preview and record, the USB batches, the file.
    // The window's thread only hands work over. The queue is bounded (jobs and text characters): a job that doesn't fit
    // is dropped, and one "throttled" record per full spell says so. `tick` runs every tickMs, when kicked, and once more
    // at the end (true).
    public sealed class ClipWorker
    {
        readonly object gate = new object();
        readonly Queue<KeyValuePair<Action, long>> jobs = new Queue<KeyValuePair<Action, long>>();
        readonly AutoResetEvent wake = new AutoResetEvent(false);
        readonly ManualResetEvent done = new ManualResetEvent(false);
        readonly int maxJobs, tickMs;
        readonly long maxWeight;
        readonly Action<bool> tick;
        readonly Action<DateTime> overflow;
        readonly Thread thread;
        long weight;
        bool full, kicked, stopping;
        DateTime? overflowAt;
        public int Refused;

        public ClipWorker(int maxJobs, long maxWeight, int tickMs, Action<bool> tick, Action<DateTime> overflow)
        {
            this.maxJobs = maxJobs;
            this.maxWeight = maxWeight;
            this.tickMs = tickMs;
            this.tick = tick;
            this.overflow = overflow;
            thread = new Thread(Loop) { IsBackground = true, Name = "Orbit copy report", Priority = ThreadPriority.BelowNormal };
            thread.Start();
        }

        // False when the queue is full (the job is dropped; the first refusal of a spell is reported).
        public bool Post(Action job, long jobWeight)
        {
            bool ok;
            lock (gate)
            {
                ok = !stopping && jobs.Count < maxJobs && (jobs.Count == 0 || weight + jobWeight <= maxWeight);
                if (ok) { jobs.Enqueue(new KeyValuePair<Action, long>(job, jobWeight)); weight += jobWeight; }
                else if (!stopping)
                {
                    Refused++;
                    if (!full) { full = true; overflowAt = DateTime.UtcNow; }
                }
            }
            wake.Set();
            return ok;
        }

        public void Kick()
        {
            lock (gate) kicked = true;
            wake.Set();
        }

        // Runs the jobs left and the last tick; false when that took longer than waitMs.
        public bool Stop(int waitMs)
        {
            lock (gate) stopping = true;
            wake.Set();
            return done.WaitOne(waitMs);
        }

        static void Run(Action a) { try { a(); } catch (Exception) { } }

        void Loop()
        {
            try
            {
                var clock = Stopwatch.StartNew();
                long nextTick = tickMs;
                while (true)
                {
                    Action job = null;
                    DateTime? over = null;
                    bool stop, kick;
                    lock (gate)
                    {
                        if (overflowAt.HasValue) { over = overflowAt; overflowAt = null; }
                        if (jobs.Count > 0) { var j = jobs.Dequeue(); job = j.Key; weight -= j.Value; }
                        else full = false;   // drained: a new full spell is reported again
                        stop = stopping;
                        kick = kicked;
                        kicked = false;
                    }
                    if (over.HasValue) { DateTime at = over.Value; Run(delegate { overflow(at); }); }
                    if (job != null) Run(job);
                    if (kick || clock.ElapsedMilliseconds >= nextTick)
                    {
                        Run(delegate { tick(false); });
                        nextTick = clock.ElapsedMilliseconds + tickMs;
                    }
                    if (job != null) continue;
                    if (stop) break;
                    long wait = nextTick - clock.ElapsedMilliseconds;
                    wake.WaitOne((int)Math.Max(0, Math.Min(wait, (long)tickMs)));
                }
                Run(delegate { tick(true); });
            }
            finally { done.Set(); }
        }
    }

    // ---------------------------------------------------------------------- the file the collector reads
    public sealed class ClipWriter
    {
        readonly object gate = new object();
        readonly Queue<string> queue = new Queue<string>();
        readonly string primary;   // <session>-<SID>.jsonl
        string path;               // where lines go now: the primary name, or a fresh name of this user's own
        bool fresh;                // `path` is a fresh name not made yet: CreateNew, so it is never someone else's file
        int fallbacks;
        public int Dropped;
        public string Note;        // why a fresh name is used (logged once)
        public Action<string> Log = TrayLog.Write;

        public ClipWriter(string path) { primary = path; this.path = path; }

        public string CurrentPath { get { lock (gate) return path; } }

        public static string DefaultPath()
        {
            string sid = null;
            try { using (var id = WindowsIdentity.GetCurrent()) sid = id.User != null ? id.User.Value : null; } catch (Exception) { }
            if (sid == null) return null;
            int session;
            try { session = Process.GetCurrentProcess().SessionId; } catch (Exception) { return null; }
            return Path.Combine(ClipRules.ClipDir, ClipRules.FileName(session, sid));
        }

        public void Add(Dictionary<string, object> record)
        {
            if (record == null || path == null) return;
            string line;
            try { line = Json.Write(record); } catch (Exception) { return; }
            lock (gate)
            {
                if (queue.Count >= ClipRules.MaxQueued) { Dropped++; return; }
                queue.Enqueue(line);
            }
        }

        public int Pending { get { lock (gate) return queue.Count; } }

        void DropAll() { Dropped += queue.Count; queue.Clear(); }

        // The name is taken by a file this user can't append to (another user made it first), or a fresh name exists
        // already: the next fresh name. Logged once.
        bool SwitchToFresh(string why)
        {
            if (primary == null || fallbacks >= ClipRules.MaxFallbacks) return false;
            fallbacks++;
            string old = path;
            path = Path.Combine(Path.GetDirectoryName(primary), ClipRules.FallbackName(Path.GetFileName(primary), ClipRules.RandomHex8()));
            fresh = true;
            if (Note == null && why != null)
            {
                Note = "Copy report: " + Path.GetFileName(old) + " can't be used (" + why + "); writing to " + Path.GetFileName(path) + " instead.";
                try { if (Log != null) Log(Note); } catch (Exception) { }
            }
            return true;
        }

        // Appends what waits, in one write. The folder missing (an older installer) or the file over 5 MB (the collector
        // is not running): the lines are dropped. The collector holding the file: they wait for the next try. The name
        // taken by someone else's file: a fresh name (see SwitchToFresh).
        public void Flush()
        {
            lock (gate)
            {
                if (queue.Count == 0 || path == null) return;
                try { if (!Directory.Exists(Path.GetDirectoryName(path))) { DropAll(); return; } }
                catch (Exception) { DropAll(); return; }
                var sb = new StringBuilder();
                foreach (string l in queue) sb.Append(l).Append('\n');
                byte[] bytes = new UTF8Encoding(false).GetBytes(sb.ToString());
                for (int attempt = 0; attempt <= ClipRules.MaxFallbacks; attempt++)
                {
                    try
                    {
                        // Append only: all the folder allows a user on the files they made. (Windows adds the right to
                        // read the size; .NET refuses other read rights with FileMode.Append.)
                        using (var fs = new FileStream(path, fresh ? FileMode.CreateNew : FileMode.Append,
                            FileSystemRights.AppendData, FileShare.Read, 4096, FileOptions.None))
                        {
                            fresh = false;
                            if (fs.Length > ClipRules.MaxFileBytes) { DropAll(); return; }
                            fs.Write(bytes, 0, bytes.Length);
                        }
                        queue.Clear();
                        return;
                    }
                    catch (UnauthorizedAccessException)
                    {
                        if (!SwitchToFresh("no right to append: another user made it")) { DropAll(); return; }
                    }
                    catch (IOException)
                    {
                        if (!fresh) return;                            // in use by the collector: try again at the next flush
                        if (!SwitchToFresh(null)) { DropAll(); return; }   // that fresh name exists: another one
                    }
                    catch (Exception) { DropAll(); return; }
                }
                DropAll();
            }
        }
    }

    // ---------------------------------------------------------------------- Win32
    static class ClipNative
    {
        public const int WM_CLIPBOARDUPDATE = 0x031D, WM_DEVICECHANGE = 0x0219;
        public const int DBT_DEVICEARRIVAL = 0x8000, DBT_DEVICEQUERYREMOVE = 0x8001, DBT_DEVICEQUERYREMOVEFAILED = 0x8002,
            DBT_DEVICEREMOVEPENDING = 0x8003, DBT_DEVICEREMOVECOMPLETE = 0x8004, DBT_DEVTYP_HANDLE = 6;
        public const uint CF_TEXT = 1, CF_BITMAP = 2, CF_OEMTEXT = 7, CF_DIB = 8, CF_UNICODETEXT = 13, CF_HDROP = 15, CF_LOCALE = 16, CF_DIBV5 = 17;

        [DllImport("user32.dll", SetLastError = true)] public static extern bool AddClipboardFormatListener(IntPtr hwnd);
        [DllImport("user32.dll", SetLastError = true)] public static extern bool RemoveClipboardFormatListener(IntPtr hwnd);
        [DllImport("user32.dll", SetLastError = true)] public static extern bool OpenClipboard(IntPtr hwnd);
        [DllImport("user32.dll", SetLastError = true)] public static extern bool CloseClipboard();
        [DllImport("user32.dll", SetLastError = true)] public static extern uint EnumClipboardFormats(uint format);
        [DllImport("user32.dll", SetLastError = true)] public static extern IntPtr GetClipboardData(uint format);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClipboardFormatName(uint format, StringBuilder name, int max);
        [DllImport("user32.dll")] public static extern IntPtr GetClipboardOwner();
        [DllImport("user32.dll")] public static extern uint GetClipboardSequenceNumber();
        [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hwnd, StringBuilder text, int max);
        [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr hwnd, uint flags);
        [DllImport("user32.dll", SetLastError = true)] public static extern IntPtr RegisterDeviceNotification(IntPtr recipient, IntPtr filter, uint flags);
        [DllImport("user32.dll", SetLastError = true)] public static extern bool UnregisterDeviceNotification(IntPtr handle);
        [DllImport("kernel32.dll", SetLastError = true)] public static extern IntPtr GlobalLock(IntPtr h);
        [DllImport("kernel32.dll", SetLastError = true)] public static extern bool GlobalUnlock(IntPtr h);
        [DllImport("kernel32.dll", SetLastError = true)] public static extern UIntPtr GlobalSize(IntPtr h);
        [DllImport("kernel32.dll")] public static extern uint WTSGetActiveConsoleSessionId();
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern Microsoft.Win32.SafeHandles.SafeFileHandle CreateFile(string name, uint access, uint share, IntPtr sa, uint disposition, uint flags, IntPtr template);
        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool DeviceIoControl(Microsoft.Win32.SafeHandles.SafeFileHandle h, uint code, byte[] inBuf, int inSize, byte[] outBuf, int outSize, out int returned, IntPtr overlapped);
        [DllImport("shell32.dll", CharSet = CharSet.Unicode)] public static extern uint DragQueryFile(IntPtr hdrop, uint index, StringBuilder file, int max);

        [StructLayout(LayoutKind.Sequential)]
        public struct DEV_BROADCAST_HDR { public int Size; public int DeviceType; public int Reserved; }

        [StructLayout(LayoutKind.Sequential)]
        public struct DEV_BROADCAST_HANDLE
        {
            public int Size; public int DeviceType; public int Reserved; public IntPtr Handle; public IntPtr DevNotify;
            public Guid EventGuid; public int NameOffset; public byte Data;
        }

        // A copy of a clipboard item's bytes (at most `max`), or null.
        public static byte[] Bytes(uint format, int max)
        {
            IntPtr h = GetClipboardData(format);
            if (h == IntPtr.Zero) return null;
            IntPtr p = GlobalLock(h);
            if (p == IntPtr.Zero) return null;
            try
            {
                long size = (long)GlobalSize(h).ToUInt64();
                int n = (int)Math.Min(size, (long)max);
                var b = new byte[n];
                Marshal.Copy(p, b, 0, n);
                return b;
            }
            finally { GlobalUnlock(h); }
        }

        // The Unicode text (up to the first NUL), and its length; the text is null when longer than maxChars.
        public static string Text(int maxChars, out long length)
        {
            length = 0;
            IntPtr h = GetClipboardData(CF_UNICODETEXT);
            if (h == IntPtr.Zero) return null;
            IntPtr p = GlobalLock(h);
            if (p == IntPtr.Zero) return null;
            try
            {
                long chars = (long)GlobalSize(h).ToUInt64() / 2;
                if (chars > maxChars)
                {
                    length = chars;   // too long to hash: the buffer size is the length (minus the NUL)
                    if (length > 0) length--;
                    return null;
                }
                string s = Marshal.PtrToStringUni(p, (int)chars);
                int z = s.IndexOf('\0');
                if (z >= 0) s = s.Substring(0, z);
                length = s.Length;
                return s;
            }
            finally { GlobalUnlock(h); }
        }

        public static string FormatName(uint f)
        {
            switch (f)
            {
                case 1: return "Text"; case 2: return "Bitmap"; case 3: return "Metafile picture"; case 4: return "SYLK";
                case 5: return "DIF"; case 6: return "TIFF"; case 7: return "OEM text"; case 8: return "DIB"; case 9: return "Palette";
                case 10: return "Pen data"; case 11: return "RIFF"; case 12: return "Wave sound"; case 13: return "Unicode text";
                case 14: return "Enhanced metafile"; case 15: return "File list"; case 16: return "Locale"; case 17: return "DIB v5";
            }
            if (f >= 0xC000)
            {
                var sb = new StringBuilder(128);
                if (GetClipboardFormatName(f, sb, sb.Capacity) > 0) return sb.ToString();
            }
            return "Format " + f.ToString(CultureInfo.InvariantCulture);
        }

        public static string WindowTitle(IntPtr hwnd)
        {
            if (hwnd == IntPtr.Zero) return null;
            var sb = new StringBuilder(512);
            return GetWindowText(hwnd, sb, sb.Capacity) > 0 ? sb.ToString() : null;
        }

        public static string ProcessName(uint pid)
        {
            if (pid == 0) return null;
            try { using (var p = Process.GetProcessById((int)pid)) return p.ProcessName.ToLowerInvariant(); }
            catch (Exception) { return null; }
        }

        // USB disks often say "fixed": the storage bus tells (USB 7, SD 12, MMC 13).
        public static bool UsbBus(string root)
        {
            try
            {
                string vol = @"\\.\" + root.TrimEnd('\\');
                using (var h = CreateFile(vol, 0, 3, IntPtr.Zero, 3, 0, IntPtr.Zero))
                {
                    if (h.IsInvalid) return false;
                    var query = new byte[12];   // STORAGE_PROPERTY_QUERY: StorageDeviceProperty, PropertyStandardQuery
                    var outBuf = new byte[1024];
                    int got;
                    if (!DeviceIoControl(h, 0x002D1400, query, query.Length, outBuf, outBuf.Length, out got, IntPtr.Zero) || got < 32) return false;
                    int bus = BitConverter.ToInt32(outBuf, 28);
                    return bus == 7 || bus == 12 || bus == 13;
                }
            }
            catch (Exception) { return false; }
        }
    }

    // ---------------------------------------------------------------------- the controller (one per tray)
    public sealed class ClipboardLog : NativeWindow, IDisposable
    {
        static readonly string[] IgnoredOther = { "DataObject", "Ole Private Data", "Object Descriptor", "Link Source Descriptor", "Locale" };
        const int MaxSizing = 4;   // file-size lookups running at once (a slow network share must not pile them up)
        readonly ClipWriter writer;
        readonly ClipLimiter limiter = new ClipLimiter(ClipRules.HourCap);   // the background thread only
        readonly System.Windows.Forms.Timer readTimer;
        readonly UsbFileLog usb;
        readonly ClipWorker worker;
        readonly int ownPid;
        string mode = ClipRules.Metadata;
        bool listening;
        uint lastSeq;
        int tries, sizing;
        bool disposed;

        public ClipboardLog()
        {
            ownPid = Process.GetCurrentProcess().Id;
            writer = new ClipWriter(ClipWriter.DefaultPath());
            var cp = new CreateParams { Caption = "Orbit copy report", Style = 0, ExStyle = 0x80 /* WS_EX_TOOLWINDOW */ };
            CreateHandle(cp);   // a hidden top-level window: clipboard updates and drive arrivals / removals come here
            readTimer = new System.Windows.Forms.Timer { Interval = 120 };
            readTimer.Tick += delegate { readTimer.Stop(); ReadClipboard(); };
            usb = new UsbFileLog(writer, Handle, delegate { if (worker != null) worker.Kick(); });
            // Every 2 seconds on the background thread: the USB batches that are due, then the file.
            worker = new ClipWorker(ClipRules.MaxJobs, ClipRules.MaxJobChars, 2000,
                delegate(bool final) { usb.FlushDue(final ? DateTime.MaxValue : DateTime.UtcNow); writer.Flush(); },
                delegate(DateTime at) { writer.Add(ClipRules.Record("throttled", at, null, null)); });
            Refresh();
        }

        static void Safe(Action a) { try { a(); } catch (Exception) { } }

        // Every minute (and at the start): the policy file's mode; the clipboard listener and the USB watches follow it.
        public void Refresh()
        {
            Safe(delegate
            {
                mode = ClipRules.ReadMode(ClipRules.PolicyFile);
                bool want = mode != ClipRules.Off;
                if (want && !listening) { listening = ClipNative.AddClipboardFormatListener(Handle); lastSeq = ClipNative.GetClipboardSequenceNumber(); }
                else if (!want && listening) { ClipNative.RemoveClipboardFormatListener(Handle); listening = false; }
                usb.Rescan(want);
            });
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == ClipNative.WM_CLIPBOARDUPDATE)
            {
                tries = 0;
                readTimer.Stop();
                readTimer.Start();   // read a moment later: the owner has closed the clipboard, quick bursts count once
                m.Result = IntPtr.Zero;
                return;
            }
            if (m.Msg == ClipNative.WM_DEVICECHANGE)
            {
                int ev = m.WParam.ToInt32();
                IntPtr data = m.LParam;
                bool ok = true;
                Safe(delegate { ok = usb.DeviceChange(ev, data, mode != ClipRules.Off); });
                m.Result = ok ? (IntPtr)1 : IntPtr.Zero;   // TRUE: never stand in the way of a removal
                return;
            }
            base.WndProc(ref m);
        }

        // On the window's thread: who copied, then a copy of what the clipboard offers while it is open (nothing slow in
        // there), then the clipboard is closed and the rest is handed to the background thread.
        void ReadClipboard()
        {
            if (disposed || mode == ClipRules.Off) return;
            try
            {
                uint seq = ClipNative.GetClipboardSequenceNumber();
                if (seq == lastSeq) return;
                DateTime now = DateTime.UtcNow;
                IntPtr owner = ClipNative.GetClipboardOwner();
                uint ownerPid = 0;
                if (owner != IntPtr.Zero) ClipNative.GetWindowThreadProcessId(owner, out ownerPid);
                if (ownerPid == (uint)ownPid) { lastSeq = seq; return; }   // the tray's own windows
                string ownerApp = ClipNative.ProcessName(ownerPid);
                bool remote = ownerApp == "rdpclip" || ownerApp == "mstsc";
                if (!ClipNative.OpenClipboard(Handle))
                {
                    if (++tries < 5) readTimer.Start();   // another program holds it: try again shortly
                    return;
                }
                Snapshot s;
                try
                {
                    if (ClipNative.GetClipboardSequenceNumber() != seq) return;   // changed meanwhile: its own update follows
                    lastSeq = seq;
                    s = Snapshot.Take(remote);
                }
                finally { ClipNative.CloseClipboard(); }
                if (s == null || s.Kind == null) return;
                // The app: the clipboard's owner, else the window in front (looked up later). The title: the window in
                // front when it is the same program, else the owner's top window.
                IntPtr fg = ClipNative.GetForegroundWindow();
                uint fgPid = 0;
                if (fg != IntPtr.Zero) ClipNative.GetWindowThreadProcessId(fg, out fgPid);
                string title = (ownerPid == 0 || ownerPid == fgPid) ? ClipNative.WindowTitle(fg) : ClipNative.WindowTitle(ClipNative.GetAncestor(owner, 3));
                bool preview = mode == ClipRules.Preview;
                worker.Post(delegate { Finish(s, now, ownerApp, fgPid, title, preview); }, s.Text != null ? s.Text.Length : 0);
            }
            catch (Exception) { }
        }

        // On the background thread: the hash and the preview, the dedupe and the hourly cap, the record.
        void Finish(Snapshot s, DateTime now, string ownerApp, uint fgPid, string title, bool preview)
        {
            s.Complete(preview);
            string decision = limiter.Decide(now, s.Key);
            if (decision == "duplicate" || decision == "drop") return;
            if (decision == "throttle")
            {
                var t = ClipRules.Record("throttled", now, null, null);
                t["limit"] = ClipRules.HourCap;
                writer.Add(t);
                return;
            }
            var rec = ClipRules.Record(s.Kind, now, ownerApp ?? ClipNative.ProcessName(fgPid), title);
            s.Fill(rec);
            if (s.Paths != null && s.Paths.Count > 0)
            {
                // File sizes on a pool thread (a network share may be slow), at most 3 seconds; at most 4 lookups at
                // once, else the names only.
                var paths = s.Paths;
                if (Interlocked.Increment(ref sizing) <= MaxSizing)
                {
                    try
                    {
                        ThreadPool.QueueUserWorkItem(delegate
                        {
                            try { AddSizes(rec, paths, 3000); writer.Add(rec); }
                            catch (Exception) { }
                            finally { Interlocked.Decrement(ref sizing); }
                        });
                        return;
                    }
                    catch (Exception) { Interlocked.Decrement(ref sizing); }
                }
                else Interlocked.Decrement(ref sizing);
                AddSizes(rec, paths, 0);
            }
            writer.Add(rec);
        }

        static void AddSizes(Dictionary<string, object> rec, List<string> paths, int budgetMs)
        {
            var sw = Stopwatch.StartNew();
            var files = new List<KeyValuePair<string, long?>>();
            foreach (string p in paths)
            {
                long? size = null;
                if (sw.ElapsedMilliseconds < budgetMs)
                {
                    try { var fi = new FileInfo(p); if (fi.Exists) size = fi.Length; } catch (Exception) { }
                }
                files.Add(new KeyValuePair<string, long?>(Path.GetFileName(p.TrimEnd('\\')), size));
            }
            long bytes;
            rec["files"] = ClipRules.FileList(files, out bytes);
            rec["bytes"] = bytes;
        }

        public void Dispose()
        {
            if (disposed) return;
            disposed = true;
            Safe(delegate { readTimer.Stop(); readTimer.Dispose(); });
            Safe(delegate { if (listening) ClipNative.RemoveClipboardFormatListener(Handle); listening = false; });
            Safe(delegate { usb.Dispose(); });   // the watches end; their batches are written by the last tick
            bool stopped = false;
            Safe(delegate { stopped = worker.Stop(3000); });   // the copies waiting, the USB batches, the file
            if (!stopped) Safe(delegate { writer.Flush(); });
            Safe(delegate { DestroyHandle(); });
        }

        // What one copy offers. Take runs while the clipboard is open and only copies; Complete runs on the background
        // thread (the hash, the preview, the virtual file names, the dedupe key) and drops the text.
        internal sealed class Snapshot
        {
            public string Kind, Key, Sha, PreviewText, Format, Text, FormatList;
            public long? Length;
            public int? W, H;
            public int FileCount;
            public bool Remote, Drop;
            public List<string> Paths;
            public byte[] Group;
            public List<KeyValuePair<string, long?>> Virtual;

            public static Snapshot Take(bool remote)
            {
                var formats = new List<uint>();
                var names = new Dictionary<uint, string>();
                uint f = 0;
                while ((f = ClipNative.EnumClipboardFormats(f)) != 0 && formats.Count < 200)
                {
                    formats.Add(f);
                    if (f >= 0xC000) names[f] = ClipNative.FormatName(f);
                }
                if (formats.Count == 0) return null;   // emptied, nothing on it
                Func<string, uint> named = n => names.Where(kv => kv.Value == n).Select(kv => kv.Key).FirstOrDefault();
                uint canInclude = named("CanIncludeInClipboardHistory");
                int? canIncludeValue = null;
                if (canInclude != 0 && !remote)
                {
                    byte[] b = ClipNative.Bytes(canInclude, 4);
                    if (b != null && b.Length >= 4) canIncludeValue = BitConverter.ToInt32(b, 0);
                }
                var s = new Snapshot { Remote = remote };
                if (ClipRules.Excluded(named("ExcludeClipboardContentFromMonitorProcessing") != 0, named("Clipboard Viewer Ignore") != 0, canIncludeValue))
                {
                    s.Kind = "excluded";
                    return s;
                }
                uint group = named("FileGroupDescriptorW");
                bool files = formats.Contains(ClipNative.CF_HDROP) || group != 0;
                bool text = formats.Contains(ClipNative.CF_UNICODETEXT) || formats.Contains(ClipNative.CF_TEXT) || formats.Contains(ClipNative.CF_OEMTEXT);
                bool image = formats.Contains(ClipNative.CF_DIB) || formats.Contains(ClipNative.CF_DIBV5) || formats.Contains(ClipNative.CF_BITMAP);
                s.Kind = ClipRules.Classify(files, text, image, true);
                if (remote)
                {
                    // Through Remote Desktop: the type only (reading would pull the data over the RDP link).
                    s.FormatList = string.Join(",", formats.Take(8).Select(x => x.ToString(CultureInfo.InvariantCulture)).ToArray());
                    return s;
                }
                if (s.Kind == "files")
                {
                    if (formats.Contains(ClipNative.CF_HDROP))
                    {
                        s.Drop = true;
                        IntPtr h = ClipNative.GetClipboardData(ClipNative.CF_HDROP);
                        if (h != IntPtr.Zero)
                        {
                            uint n = ClipNative.DragQueryFile(h, 0xFFFFFFFF, null, 0);
                            s.FileCount = (int)n;
                            s.Paths = new List<string>();
                            var sb = new StringBuilder(1024);
                            for (uint i = 0; i < n && s.Paths.Count < ClipRules.MaxFiles; i++)
                            {
                                sb.Length = 0;
                                if (ClipNative.DragQueryFile(h, i, sb, sb.Capacity) > 0) s.Paths.Add(sb.ToString());
                            }
                        }
                    }
                    else s.Group = ClipNative.Bytes(group, 4 + 592 * ClipRules.MaxFiles);
                }
                else if (s.Kind == "text")
                {
                    long len;
                    s.Text = ClipNative.Text(ClipRules.MaxHashChars, out len);
                    s.Length = len;
                }
                else if (s.Kind == "image")
                {
                    byte[] b = ClipNative.Bytes(formats.Contains(ClipNative.CF_DIB) ? ClipNative.CF_DIB : ClipNative.CF_DIBV5, 40);
                    if (b != null && b.Length >= 12)
                    {
                        s.W = Math.Abs(BitConverter.ToInt32(b, 4));
                        s.H = Math.Abs(BitConverter.ToInt32(b, 8));
                    }
                }
                else
                {
                    uint first = formats.FirstOrDefault(x => x != ClipNative.CF_LOCALE && !IgnoredOther.Contains(names.ContainsKey(x) ? names[x] : ""));
                    s.Format = ClipNative.FormatName(first != 0 ? first : formats[0]);
                }
                return s;
            }

            public void Complete(bool withPreview)
            {
                if (Kind == "excluded") { Key = "excluded"; return; }
                if (Remote) { Key = Kind + "|remote|" + FormatList; return; }
                if (Kind == "files")
                {
                    if (Drop) Key = "files|" + FileCount + "|" + (Paths != null ? string.Join("|", Paths.ToArray()) : "");
                    else
                    {
                        int count;
                        Virtual = ClipRules.ParseFileGroup(Group, out count);
                        Group = null;
                        FileCount = count;
                        Key = "files|" + count + "|" + string.Join("|", Virtual.Select(v => v.Key).ToArray());
                    }
                }
                else if (Kind == "text")
                {
                    if (Text != null)
                    {
                        Sha = ClipRules.Sha256Hex(Text);
                        if (withPreview) PreviewText = ClipRules.OneLine(Text, ClipRules.PreviewChars);
                        Text = null;   // the copied text itself is never kept
                    }
                    Key = "text|" + Length + "|" + (Sha ?? "");
                }
                else if (Kind == "image") Key = "image|" + W + "x" + H;
                else Key = "other|" + Format;
            }

            public void Fill(Dictionary<string, object> rec)
            {
                if (Kind == "text")
                {
                    if (Length.HasValue) rec["len"] = Length.Value;
                    if (Sha != null) rec["sha256"] = Sha;
                    if (PreviewText != null) rec["preview"] = PreviewText;
                }
                else if (Kind == "files")
                {
                    rec["count"] = FileCount;
                    if (Virtual != null)
                    {
                        long bytes;
                        rec["files"] = ClipRules.FileList(Virtual, out bytes);
                        rec["bytes"] = bytes;
                    }
                }
                else if (Kind == "image")
                {
                    if (W.HasValue && W.Value > 0) rec["w"] = W.Value;
                    if (H.HasValue && H.Value > 0) rec["h"] = H.Value;
                }
                else if (Kind == "other" && Format != null) rec["fmt"] = Format;
            }
        }
    }

    // ---------------------------------------------------------------------- files written to USB drives
    public sealed class UsbFileLog : IDisposable
    {
        sealed class Watch
        {
            public string Root, Label;
            public FileSystemWatcher Watcher;
            public Microsoft.Win32.SafeHandles.SafeFileHandle Handle;
            public IntPtr Notify;
        }

        sealed class Batch
        {
            public DateTime First;
            public bool Now;    // the drive is going: written at the next pass of the background thread
            public int More;    // files past the names kept (counted only)
            public readonly List<string> Paths = new List<string>();
            public readonly HashSet<string> Seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        }

        readonly object gate = new object();
        readonly Dictionary<string, Watch> watches = new Dictionary<string, Watch>(StringComparer.OrdinalIgnoreCase);
        readonly Dictionary<string, Batch> batches = new Dictionary<string, Batch>(StringComparer.OrdinalIgnoreCase);
        readonly Dictionary<string, string> labels = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        readonly ClipWriter writer;
        readonly IntPtr window;
        readonly Action kick;   // wakes the background thread (a drive is going)
        bool notifyFailLogged;

        public UsbFileLog(ClipWriter writer, IntPtr window, Action kick) { this.writer = writer; this.window = window; this.kick = kick; }

        static bool ConsoleSession()
        {
            try { return ClipNative.WTSGetActiveConsoleSessionId() == (uint)Process.GetCurrentProcess().SessionId; }
            catch (Exception) { return false; }
        }

        // Watch every USB drive while recording is on and this session is the one at the screen; drop the others.
        public void Rescan(bool on)
        {
            var want = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            if (on && ConsoleSession())
            {
                string sys = Path.GetPathRoot(Environment.SystemDirectory);
                foreach (DriveInfo d in DriveInfo.GetDrives())
                {
                    try
                    {
                        // The type first: IsReady on a lost network drive can hang for seconds.
                        if (d.DriveType != DriveType.Removable && d.DriveType != DriveType.Fixed) continue;
                        if (string.Equals(d.Name, sys, StringComparison.OrdinalIgnoreCase) || !d.IsReady) continue;
                        if (d.DriveType == DriveType.Removable || ClipNative.UsbBus(d.Name)) want[d.Name] = d.VolumeLabel;
                    }
                    catch (Exception) { }
                }
            }
            lock (gate)
            {
                foreach (string root in watches.Keys.ToList()) if (!want.ContainsKey(root)) Drop(root);
                foreach (var kv in want) if (!watches.ContainsKey(kv.Key)) Attach(kv.Key, kv.Value);
            }
        }

        void Attach(string root, string label)
        {
            var w = new Watch { Root = root, Label = label };
            try
            {
                // Our own handle on the drive, registered for "may this drive be removed?": the watch lets go at once.
                w.Handle = ClipNative.CreateFile(root, 0x0001 /* FILE_LIST_DIRECTORY */, 7, IntPtr.Zero, 3, 0x02000000 /* BACKUP_SEMANTICS */, IntPtr.Zero);
                if (w.Handle.IsInvalid) { w.Handle.Dispose(); return; }
                var filter = new ClipNative.DEV_BROADCAST_HANDLE();
                filter.Size = Marshal.SizeOf(typeof(ClipNative.DEV_BROADCAST_HANDLE));
                filter.DeviceType = ClipNative.DBT_DEVTYP_HANDLE;
                filter.Handle = w.Handle.DangerousGetHandle();
                IntPtr buf = Marshal.AllocHGlobal(filter.Size);
                int error = 0;
                try
                {
                    Marshal.StructureToPtr(filter, buf, false);
                    w.Notify = ClipNative.RegisterDeviceNotification(window, buf, 0);
                    if (w.Notify == IntPtr.Zero) error = Marshal.GetLastWin32Error();
                }
                finally { Marshal.FreeHGlobal(buf); }
                if (w.Notify == IntPtr.Zero)
                {
                    // Without that message our handles would stand in the way of "Eject": this drive is not watched.
                    if (!notifyFailLogged)
                    {
                        notifyFailLogged = true;
                        TrayLog.Write("Copy report: USB drive " + root + " is not watched (RegisterDeviceNotification failed, error " +
                            error.ToString(CultureInfo.InvariantCulture) + ").");
                    }
                    Close(w);
                    return;
                }
                var fsw = new FileSystemWatcher(root) { IncludeSubdirectories = true, NotifyFilter = NotifyFilters.FileName, InternalBufferSize = 65536 };
                fsw.Created += delegate(object s, FileSystemEventArgs e) { Saw(root, e.FullPath, null); };
                fsw.Renamed += delegate(object s, RenamedEventArgs e) { Saw(root, e.FullPath, e.OldFullPath); };
                fsw.EnableRaisingEvents = true;
                w.Watcher = fsw;
                watches[root] = w;
                labels[root] = label;
            }
            catch (Exception) { Close(w); }
        }

        static void Close(Watch w)
        {
            if (w == null) return;
            try { if (w.Watcher != null) { w.Watcher.EnableRaisingEvents = false; w.Watcher.Dispose(); } } catch (Exception) { }
            try { if (w.Notify != IntPtr.Zero) ClipNative.UnregisterDeviceNotification(w.Notify); } catch (Exception) { }
            try { if (w.Handle != null) w.Handle.Dispose(); } catch (Exception) { }
            w.Watcher = null; w.Notify = IntPtr.Zero; w.Handle = null;
        }

        void Drop(string root)
        {
            Watch w;
            if (watches.TryGetValue(root, out w)) { Close(w); watches.Remove(root); }
        }

        // A file written (or renamed) on a watched drive. At most 500 names are kept per batch; more are only counted.
        internal void Saw(string root, string full, string oldFull)
        {
            try
            {
                string rel = full.Length > root.Length ? full.Substring(root.Length) : "";
                if (ClipRules.UsbIgnored(rel)) return;
                lock (gate)
                {
                    Batch b;
                    if (!batches.TryGetValue(root, out b)) { b = new Batch { First = DateTime.UtcNow }; batches[root] = b; }
                    if (oldFull != null && b.Seen.Remove(oldFull)) b.Paths.RemoveAll(p => string.Equals(p, oldFull, StringComparison.OrdinalIgnoreCase));
                    if (b.Seen.Contains(full)) return;
                    if (b.Paths.Count < ClipRules.MaxUsbNames) { b.Seen.Add(full); b.Paths.Add(full); }
                    else if (b.More < int.MaxValue) b.More++;
                }
            }
            catch (Exception) { }
        }

        internal int Kept(string root)
        {
            lock (gate) { Batch b; return batches.TryGetValue(root, out b) ? b.Paths.Count : 0; }
        }

        // On the background thread: batches older than 10 seconds (or of a drive that is going) become one "usb" record each.
        public void FlushDue(DateTime nowUtc)
        {
            var due = new List<KeyValuePair<string, Batch>>();
            lock (gate)
            {
                foreach (var kv in batches.ToList())
                {
                    if (kv.Value.Now || nowUtc == DateTime.MaxValue || nowUtc - kv.Value.First >= ClipRules.UsbBatch) { due.Add(kv); batches.Remove(kv.Key); }
                }
            }
            foreach (var kv in due)
            {
                string label;
                lock (gate) labels.TryGetValue(kv.Key, out label);
                var rec = BatchRecord(kv.Key, label, kv.Value.First, kv.Value.Paths, kv.Value.More);
                if (rec != null) writer.Add(rec);
            }
        }

        // One "usb" record: the files still there (a folder or a file deleted / renamed again is left out), with sizes.
        // The drive gone already (pulled out, or ejected before this pass) or 3 seconds of checks used: the names left
        // count as files, without sizes. Files past the names kept: in "count" and "more".
        internal static Dictionary<string, object> BatchRecord(string root, string label, DateTime first, List<string> paths, int more)
        {
            var files = new List<KeyValuePair<string, long?>>();
            long count = 0;
            bool present;
            try { present = Directory.Exists(root); } catch (Exception) { present = false; }
            var sw = Stopwatch.StartNew();
            foreach (string p in paths)
            {
                string rel = p.Length > root.Length ? p.Substring(root.Length) : p;
                if (!present || sw.ElapsedMilliseconds > 3000)
                {
                    count++;
                    if (files.Count < ClipRules.MaxFiles) files.Add(new KeyValuePair<string, long?>(rel, null));
                    continue;
                }
                try
                {
                    var fi = new FileInfo(p);
                    if (!fi.Exists) continue;
                    count++;
                    if (files.Count < ClipRules.MaxFiles) files.Add(new KeyValuePair<string, long?>(rel, fi.Length));
                }
                catch (Exception) { }
            }
            count += Math.Max(0, more);
            if (count == 0) return null;
            long bytes;
            var rec = ClipRules.Record("usb", first, null, null);
            rec["drive"] = ClipRules.DriveText(root, label);
            rec["files"] = ClipRules.FileList(files, out bytes);
            rec["count"] = (int)Math.Min(count, (long)int.MaxValue);
            rec["bytes"] = bytes;
            if (more > 0) rec["more"] = more;
            return rec;
        }

        // WM_DEVICECHANGE: a drive came or went (rescan soon), or Windows asks whether it may be removed (let go now; its
        // batch is written by the background thread). Returns TRUE for every request: a removal is never refused.
        public bool DeviceChange(int ev, IntPtr data, bool on)
        {
            if (ev == ClipNative.DBT_DEVICEQUERYREMOVE || ev == ClipNative.DBT_DEVICEREMOVEPENDING || ev == ClipNative.DBT_DEVICEREMOVECOMPLETE)
            {
                IntPtr handle = IntPtr.Zero;
                if (data != IntPtr.Zero)
                {
                    var hdr = (ClipNative.DEV_BROADCAST_HDR)Marshal.PtrToStructure(data, typeof(ClipNative.DEV_BROADCAST_HDR));
                    if (hdr.DeviceType == ClipNative.DBT_DEVTYP_HANDLE)
                        handle = ((ClipNative.DEV_BROADCAST_HANDLE)Marshal.PtrToStructure(data, typeof(ClipNative.DEV_BROADCAST_HANDLE))).Handle;
                }
                bool any = false;
                lock (gate)
                {
                    foreach (var w in watches.Values.ToList())
                    {
                        // Our drive handle named (Eject / Safely remove), or a drive pulled out without asking.
                        bool ours = handle != IntPtr.Zero && w.Handle != null && !w.Handle.IsInvalid && w.Handle.DangerousGetHandle() == handle;
                        bool gone = handle == IntPtr.Zero && ev == ClipNative.DBT_DEVICEREMOVECOMPLETE && !Directory.Exists(w.Root);
                        if (ours || gone)
                        {
                            Close(w);
                            watches.Remove(w.Root);
                            Batch b;
                            if (batches.TryGetValue(w.Root, out b)) { b.Now = true; any = true; }
                        }
                    }
                }
                if (any && kick != null) kick();
                return true;
            }
            if (ev == ClipNative.DBT_DEVICEARRIVAL || ev == ClipNative.DBT_DEVICEQUERYREMOVEFAILED || ev == 0x0007 /* DBT_DEVNODES_CHANGED */)
                Rescan(on);
            return true;
        }

        public void Dispose()
        {
            lock (gate) { foreach (var w in watches.Values) Close(w); watches.Clear(); }
        }
    }

    // ---------------------------------------------------------------------- /selftest
    public static class ClipboardSelfTest
    {
        // The collector's name rule (collectors\clipboard.ps1): <session>-<SID>.jsonl or <session>-<SID>-<8 hex>.jsonl.
        const string CollectorNamePattern = @"^(\d{1,10})-(S-1-[0-9-]+?)(?:-([0-9a-f]{8}))?\.jsonl$";

        public static List<Tuple<string, bool, string>> Checks()
        {
            var r = new List<Tuple<string, bool, string>>();
            Action<string, bool, string> check = (n, ok, d) => r.Add(Tuple.Create(n, ok, d));
            check("clip: policy file modes", ClipRules.ParseMode("{\"v\":1,\"mode\":\"preview\"}") == "preview" && ClipRules.ParseMode("{\"mode\":\"off\"}") == "off" &&
                ClipRules.ParseMode("{\"mode\":\"everything\"}") == "metadata" && ClipRules.ParseMode("not json") == "metadata" &&
                ClipRules.ReadMode(Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N") + ".json")) == "metadata", null);
            check("clip: file name <session>-<SID>.jsonl", ClipRules.FileName(3, "S-1-5-21-1-2-3-1001") == "3-S-1-5-21-1-2-3-1001.jsonl", null);
            string hex = ClipRules.RandomHex8();
            string fb = ClipRules.FallbackName(ClipRules.FileName(3, "S-1-5-21-1-2-3-1001"), hex);
            Match fm = Regex.Match(fb, CollectorNamePattern);
            check("clip: fallback name <session>-<SID>-<8 hex>.jsonl, read by the collector's rule",
                ClipRules.FallbackName("3-S-1-5-21-1-2-3-1001.jsonl", "0a1b2c3d") == "3-S-1-5-21-1-2-3-1001-0a1b2c3d.jsonl" &&
                Regex.IsMatch(hex, "^[0-9a-f]{8}$") && hex != ClipRules.RandomHex8() &&
                fm.Success && fm.Groups[1].Value == "3" && fm.Groups[2].Value == "S-1-5-21-1-2-3-1001" && fm.Groups[3].Value == hex, fb);
            check("clip: time is UTC with milliseconds", ClipRules.IsoUtc(new DateTime(2026, 10, 12, 5, 1, 2, 123, DateTimeKind.Utc)) == "2026-10-12T05:01:02.123Z", null);
            check("clip: password managers are excluded", ClipRules.Excluded(true, false, null) && ClipRules.Excluded(false, true, null) &&
                ClipRules.Excluded(false, false, 0) && !ClipRules.Excluded(false, false, 1) && !ClipRules.Excluded(false, false, null), null);
            check("clip: type (files over text over picture)", ClipRules.Classify(true, true, true, true) == "files" && ClipRules.Classify(false, true, true, true) == "text" &&
                ClipRules.Classify(false, false, true, true) == "image" && ClipRules.Classify(false, false, false, true) == "other" && ClipRules.Classify(false, false, false, false) == null, null);
            check("clip: SHA-256 of the UTF-8 text", ClipRules.Sha256Hex("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", null);
            string pv = ClipRules.OneLine("line1\r\n\tline2 " + new string('x', 300), ClipRules.PreviewChars);
            check("clip: preview is one line of at most 100 characters", pv != null && pv.Length <= 100 && pv.StartsWith("line1 line2 ", StringComparison.Ordinal) && ClipRules.OneLine("\r\n", 10) == null, pv);
            // A copy's text is hashed after the clipboard is closed (Complete), and the text is not kept.
            var sn = new ClipboardLog.Snapshot { Kind = "text", Text = "abc", Length = 3 };
            sn.Complete(true);
            var sn2 = new ClipboardLog.Snapshot { Kind = "text", Text = "abc", Length = 3 };
            sn2.Complete(false);
            check("clip: text hashed after the clipboard is closed; the text not kept; preview only when asked",
                sn.Sha == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" && sn.PreviewText == "abc" && sn.Text == null &&
                sn.Key == "text|3|" + sn.Sha && sn2.PreviewText == null && sn2.Text == null && sn2.Sha == sn.Sha, sn.Key);
            var lim = new ClipLimiter(3);
            var t0 = new DateTime(2026, 10, 12, 5, 0, 0, DateTimeKind.Utc);
            string seq = string.Join(",", new[] {
                lim.Decide(t0, "a"), lim.Decide(t0.AddSeconds(1), "a"), lim.Decide(t0.AddSeconds(4), "a"), lim.Decide(t0.AddSeconds(5), "b"),
                lim.Decide(t0.AddSeconds(6), "c"), lim.Decide(t0.AddSeconds(7), "d"), lim.Decide(t0.AddMinutes(61), "e") });
            check("clip: dedupe within 2 s, hourly cap with one throttled record", seq == "record,duplicate,record,record,throttle,drop,record", seq);
            // The background thread: jobs run there, a full queue refuses work and says so once, the last pass runs at the end.
            try
            {
                var started = new ManualResetEvent(false);
                var release = new ManualResetEvent(false);
                var ran = new List<int>();
                int overflows = 0, finals = 0;
                int testThread = Thread.CurrentThread.ManagedThreadId;
                var wk = new ClipWorker(2, 1000, 60000, delegate(bool final) { if (final) Interlocked.Increment(ref finals); }, delegate(DateTime at) { Interlocked.Increment(ref overflows); });
                var posted = new List<bool>();
                posted.Add(wk.Post(delegate { lock (ran) ran.Add(Thread.CurrentThread.ManagedThreadId); started.Set(); release.WaitOne(5000); }, 1));
                started.WaitOne(5000);
                for (int i = 0; i < 4; i++) posted.Add(wk.Post(delegate { lock (ran) ran.Add(Thread.CurrentThread.ManagedThreadId); }, 1));
                release.Set();
                bool stopped = wk.Stop(5000);
                string ps = string.Join(",", posted.Select(p => p ? "1" : "0").ToArray());
                bool offUi;
                lock (ran) offUi = ran.Count == 3 && !ran.Contains(testThread);
                check("clip: copies handled on a background thread; a full queue drops work with one throttled report",
                    stopped && ps == "1,1,1,0,0" && offUi && overflows == 1 && finals == 1 && wk.Refused == 2,
                    ps + " ran " + ran.Count + " overflow " + overflows + " final " + finals);
            }
            catch (Exception e) { check("clip: background thread", false, e.Message); }
            var rec = ClipRules.Record("text", t0, "excel", "Book1 - Excel\r\nsecond line");
            rec["len"] = 5L;
            string line = Json.Write(rec);
            check("clip: a record is one JSON line", !line.Contains("\n") && line.Contains("\"kind\":\"text\"") && line.Contains("\"title\":\"Book1 - Excel second line\"") && line.StartsWith("{\"v\":1,", StringComparison.Ordinal), line);
            long bytes;
            var many = Enumerable.Range(1, 80).Select(i => new KeyValuePair<string, long?>("f" + i + ".pdf", (long?)i)).ToList();
            var fl = ClipRules.FileList(many, out bytes);
            check("clip: at most 50 file names, bytes of the listed ones", fl.Count == 50 && bytes == 1275, bytes.ToString(CultureInfo.InvariantCulture));
            check("clip: USB noise ignored", ClipRules.UsbIgnored(@"\System Volume Information\x") && ClipRules.UsbIgnored(@"\docs\~$report.docx") && ClipRules.UsbIgnored(@"\a.tmp") &&
                ClipRules.UsbIgnored(@"\Thumbs.db") && !ClipRules.UsbIgnored(@"\docs\report.docx"), null);
            check("clip: drive text", ClipRules.DriveText(@"E:\", "KINGSTON") == "E: (KINGSTON)" && ClipRules.DriveText(@"F:\", "") == "F:", null);
            var fgd = new byte[4 + 592 * 2];
            BitConverter.GetBytes(2).CopyTo(fgd, 0);
            BitConverter.GetBytes(0x40u).CopyTo(fgd, 4);
            BitConverter.GetBytes(1234u).CopyTo(fgd, 4 + 68);
            Encoding.Unicode.GetBytes("invoice.pdf").CopyTo(fgd, 4 + 72);
            Encoding.Unicode.GetBytes("note.txt").CopyTo(fgd, 4 + 592 + 72);
            int cnt;
            var vf = ClipRules.ParseFileGroup(fgd, out cnt);
            check("clip: virtual files (Outlook attachments): names and sizes", cnt == 2 && vf.Count == 2 && vf[0].Key == "invoice.pdf" && vf[0].Value == 1234 && vf[1].Key == "note.txt" && !vf[1].Value.HasValue, null);
            // The writer: appends whole lines with an append-only handle; a file over 5 MB takes no more.
            string dir = Path.Combine(Path.GetTempPath(), "orbit-clip-selftest-" + Guid.NewGuid().ToString("N").Substring(0, 8));
            try
            {
                Directory.CreateDirectory(dir);
                string file = Path.Combine(dir, "1-S-1-5-21-1.jsonl");
                var w = new ClipWriter(file);
                w.Add(rec);
                w.Add(ClipRules.Record("image", t0, "snippingtool", null));
                w.Flush();
                w.Add(ClipRules.Record("other", t0, null, null));
                w.Flush();
                string[] lines = File.ReadAllText(file).Split(new[] { '\n' }, StringSplitOptions.RemoveEmptyEntries);
                check("clip: writer appends whole lines", lines.Length == 3 && File.ReadAllText(file).EndsWith("\n", StringComparison.Ordinal) && w.Pending == 0, string.Join(" | ", lines));
                using (var fs = new FileStream(file, FileMode.Append)) fs.SetLength(ClipRules.MaxFileBytes + 1);
                w.Add(rec);
                w.Flush();
                check("clip: writer stops at 5 MB", new FileInfo(file).Length == ClipRules.MaxFileBytes + 1 && w.Dropped == 1 && w.Pending == 0, null);
                var gone = new ClipWriter(Path.Combine(dir, "missing", "x.jsonl"));
                gone.Add(rec);
                gone.Flush();
                check("clip: no clip folder (an older installer): lines dropped, no error", gone.Pending == 0 && gone.Dropped == 1, null);

                // Another user made this session's file first (here: a file this user may not append to): the lines go to a
                // fresh <session>-<SID>-<8 hex>.jsonl, logged once, and later lines follow them there.
                string taken = Path.Combine(dir, "2-S-1-5-21-1.jsonl");
                File.WriteAllText(taken, "");
                var sec = File.GetAccessControl(taken);
                using (var me = WindowsIdentity.GetCurrent())
                    sec.AddAccessRule(new FileSystemAccessRule(me.User, FileSystemRights.AppendData | FileSystemRights.WriteData, AccessControlType.Deny));
                File.SetAccessControl(taken, sec);
                var logs = new List<string>();
                var tw = new ClipWriter(taken);
                tw.Log = m => logs.Add(m);
                tw.Add(rec);
                tw.Flush();
                tw.Add(rec);
                tw.Flush();
                string[] fresh = Directory.GetFiles(dir, "2-S-1-5-21-1-*.jsonl");
                int freshLines = fresh.Length == 1 ? File.ReadAllText(fresh[0]).Split(new[] { '\n' }, StringSplitOptions.RemoveEmptyEntries).Length : -1;
                Match tm = fresh.Length == 1 ? Regex.Match(Path.GetFileName(fresh[0]), CollectorNamePattern) : Match.Empty;
                check("clip: a taken file name: lines go to a fresh <session>-<SID>-<8 hex>.jsonl, logged once",
                    fresh.Length == 1 && tm.Success && tm.Groups[2].Value == "S-1-5-21-1" && freshLines == 2 && new FileInfo(taken).Length == 0 &&
                    tw.Dropped == 0 && tw.Pending == 0 && logs.Count == 1 && string.Equals(tw.CurrentPath, fresh[0], StringComparison.OrdinalIgnoreCase),
                    "files " + fresh.Length + ", lines " + freshLines + ", logged " + logs.Count + ", dropped " + tw.Dropped);

                // USB: a batch keeps at most 500 names, more files are only counted; a drive gone already still gives its
                // names (no sizes); files deleted again are left out.
                var uw = new ClipWriter(Path.Combine(dir, "3-S-1-5-21-1.jsonl"));
                var usbLog = new UsbFileLog(uw, IntPtr.Zero, null);
                string stick = Path.Combine(dir, "stick-gone") + "\\";
                for (int i = 0; i < 600; i++) usbLog.Saw(stick, stick + "docs\\f" + i + ".pdf", null);
                usbLog.Saw(stick, stick + "docs\\f1.pdf", null);   // the same file again: counted once
                int kept = usbLog.Kept(stick);
                string real = Path.Combine(dir, "stick") + "\\";
                Directory.CreateDirectory(real);
                for (int i = 0; i < 3; i++) { File.WriteAllText(real + "r" + i + ".txt", "12345"); usbLog.Saw(real, real + "r" + i + ".txt", null); }
                usbLog.Saw(real, real + "deleted.txt", null);
                usbLog.FlushDue(DateTime.MaxValue);
                uw.Flush();
                var recs = File.ReadAllText(Path.Combine(dir, "3-S-1-5-21-1.jsonl")).Split(new[] { '\n' }, StringSplitOptions.RemoveEmptyEntries).Select(x => Json.Obj(Json.Parse(x))).ToList();
                var goneRec = recs.FirstOrDefault(x => Json.Str(x, "drive") == stick.TrimEnd('\\'));
                var realRec = recs.FirstOrDefault(x => Json.Str(x, "drive") == real.TrimEnd('\\'));
                check("clip: USB batch keeps at most 500 names, the rest counted as \"more\"",
                    kept == 500 && goneRec != null && Json.Long(goneRec, "count") == 600 && Json.Long(goneRec, "more") == 100 &&
                    Json.List(goneRec, "files").Count == 50 && Json.Long(goneRec, "bytes") == 0,
                    "kept " + kept + (goneRec != null ? ", count " + Json.Long(goneRec, "count") + ", more " + Json.Long(goneRec, "more") : ", no record"));
                check("clip: USB files still there counted with sizes; deleted ones left out",
                    realRec != null && Json.Long(realRec, "count") == 3 && Json.Long(realRec, "bytes") == 15 && !realRec.ContainsKey("more"),
                    realRec != null ? Json.Write(realRec) : "no record");
            }
            catch (Exception e) { check("clip: writer", false, e.Message); }
            finally { try { Directory.Delete(dir, true); } catch (Exception) { } }
            return r;
        }
    }
}
