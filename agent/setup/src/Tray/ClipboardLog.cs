// Orbit tray: the copy-paste report (docs/clipboard-report.md).
//
// What is recorded (metadata; never the copied content, except a short text preview where IT asks for it):
//   - Every copy in this session. Windows has no paste event, so pastes can't be seen. Per copy: the time (UTC), the app
//     that put it on the clipboard (GetClipboardOwner; else the window in front) and its window title (120 characters),
//     the type (text | files | image | other), the text length and the SHA-256 of the text (UTF-8), the names and sizes of
//     copied files (at most 50), a picture's width x height. Password managers mark their data
//     ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore", "CanIncludeInClipboardHistory" = 0):
//     then only "excluded" is written, nothing is read. A copy that came through Remote Desktop (owner rdpclip or mstsc)
//     is recorded by its type only: reading it would pull the data over the RDP link.
//   - Files written to a USB drive while this session is the one at the PC's screen (the console session), one record
//     per drive and 10 seconds. The drive's watch is dropped when Windows asks to remove it ("Eject" keeps working).
// What is kept follows policy\clipboard-log.json (the policy engine writes it from the restriction profile's
// clipboard_log): off = nothing, metadata = the default (also when the file is missing), preview = plus the first 100
// characters of copied text.
// Hand-off: one JSON line per record appended to C:\ProgramData\Orbit\clip\<session id>-<user SID>.jsonl (users may
// create files there and only append to their own); the SYSTEM collector collectors\clipboard.ps1 ships the lines every
// minute and empties the file. Limits: the same thing copied again within 2 seconds counts once; at most 300 copies an
// hour (then one "throttled" record); the file never grows past 5 MB; at most 1000 lines wait in memory.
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
        public const int MaxHashChars = 8 * 1024 * 1024;   // longer text: length only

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

    // Dedupe (the same copy within 2 s counts once) and the hourly cap (one "throttled" record, then nothing until the
    // hour is over).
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

    // ---------------------------------------------------------------------- the file the collector reads
    public sealed class ClipWriter
    {
        readonly object gate = new object();
        readonly Queue<string> queue = new Queue<string>();
        readonly string path;
        public int Dropped;

        public ClipWriter(string path) { this.path = path; }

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

        // Appends what waits, in one write. The folder missing (an older installer) or the file over 5 MB (the collector
        // is not running): the lines are dropped. The collector holding the file: they wait for the next try.
        public void Flush()
        {
            lock (gate)
            {
                if (queue.Count == 0 || path == null) return;
                try
                {
                    if (!Directory.Exists(Path.GetDirectoryName(path))) { Dropped += queue.Count; queue.Clear(); return; }
                    var fi = new FileInfo(path);
                    if (fi.Exists && fi.Length > ClipRules.MaxFileBytes) { Dropped += queue.Count; queue.Clear(); return; }
                    var sb = new StringBuilder();
                    foreach (string l in queue) sb.Append(l).Append('\n');
                    byte[] bytes = new UTF8Encoding(false).GetBytes(sb.ToString());
                    using (var fs = new FileStream(path, FileMode.Append, FileSystemRights.AppendData, FileShare.Read, 4096, FileOptions.None))
                        fs.Write(bytes, 0, bytes.Length);
                    queue.Clear();
                }
                catch (IOException) { }                // in use by the collector: try again at the next flush
                catch (UnauthorizedAccessException) { Dropped += queue.Count; queue.Clear(); }
                catch (Exception) { Dropped += queue.Count; queue.Clear(); }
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
        readonly ClipWriter writer;
        readonly ClipLimiter limiter = new ClipLimiter(ClipRules.HourCap);
        readonly System.Windows.Forms.Timer readTimer, flushTimer;
        readonly UsbFileLog usb;
        readonly int ownPid;
        string mode = ClipRules.Metadata;
        bool listening;
        uint lastSeq;
        int tries;
        bool disposed;

        public ClipboardLog()
        {
            ownPid = Process.GetCurrentProcess().Id;
            writer = new ClipWriter(ClipWriter.DefaultPath());
            var cp = new CreateParams { Caption = "Orbit copy report", Style = 0, ExStyle = 0x80 /* WS_EX_TOOLWINDOW */ };
            CreateHandle(cp);   // a hidden top-level window: clipboard updates and drive arrivals / removals come here
            readTimer = new System.Windows.Forms.Timer { Interval = 120 };
            readTimer.Tick += delegate { readTimer.Stop(); ReadClipboard(); };
            flushTimer = new System.Windows.Forms.Timer { Interval = 2000 };
            flushTimer.Tick += delegate { Safe(delegate { usb.FlushDue(DateTime.UtcNow); writer.Flush(); }); };
            usb = new UsbFileLog(writer, Handle);
            Refresh();
            flushTimer.Start();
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

        void ReadClipboard()
        {
            if (disposed || mode == ClipRules.Off) return;
            try
            {
                uint seq = ClipNative.GetClipboardSequenceNumber();
                if (seq == lastSeq) return;
                DateTime now = DateTime.UtcNow;
                IntPtr owner = ClipNative.GetClipboardOwner();
                if (!ClipNative.OpenClipboard(Handle))
                {
                    if (++tries < 5) readTimer.Start();   // another program holds it: try again shortly
                    return;
                }
                lastSeq = seq;
                Snapshot s;
                uint ownerPid = 0;
                if (owner != IntPtr.Zero) ClipNative.GetWindowThreadProcessId(owner, out ownerPid);
                string ownerApp = ClipNative.ProcessName(ownerPid);
                bool remote = ownerApp == "rdpclip" || ownerApp == "mstsc";
                try { s = Snapshot.Take(mode == ClipRules.Preview, remote); }
                finally { ClipNative.CloseClipboard(); }
                if (s == null || s.Kind == null || ownerPid == (uint)ownPid) return;
                // The app: the clipboard's owner, else the window in front. The title: the window in front when it is
                // the same program, else the owner's top window.
                IntPtr fg = ClipNative.GetForegroundWindow();
                uint fgPid = 0;
                if (fg != IntPtr.Zero) ClipNative.GetWindowThreadProcessId(fg, out fgPid);
                string app = ownerApp ?? ClipNative.ProcessName(fgPid);
                string title = (ownerPid == 0 || ownerPid == fgPid) ? ClipNative.WindowTitle(fg) : ClipNative.WindowTitle(ClipNative.GetAncestor(owner, 3));
                string decision = limiter.Decide(now, s.Key);
                if (decision == "duplicate" || decision == "drop") return;
                if (decision == "throttle")
                {
                    var t = ClipRules.Record("throttled", now, null, null);
                    t["limit"] = ClipRules.HourCap;
                    writer.Add(t);
                    return;
                }
                var rec = ClipRules.Record(s.Kind, now, app, title);
                s.Fill(rec);
                if (s.Paths != null && s.Paths.Count > 0)
                {
                    // File sizes away from the window's thread (a network share may be slow), at most 3 seconds.
                    var paths = s.Paths;
                    ThreadPool.QueueUserWorkItem(delegate
                    {
                        Safe(delegate
                        {
                            var sw = Stopwatch.StartNew();
                            var files = new List<KeyValuePair<string, long?>>();
                            foreach (string p in paths)
                            {
                                long? size = null;
                                if (sw.ElapsedMilliseconds < 3000)
                                {
                                    try { var fi = new FileInfo(p); if (fi.Exists) size = fi.Length; } catch (Exception) { }
                                }
                                files.Add(new KeyValuePair<string, long?>(Path.GetFileName(p.TrimEnd('\\')), size));
                            }
                            long bytes;
                            rec["files"] = ClipRules.FileList(files, out bytes);
                            rec["bytes"] = bytes;
                            writer.Add(rec);
                        });
                    });
                    return;
                }
                writer.Add(rec);
            }
            catch (Exception) { }
        }

        public void Dispose()
        {
            if (disposed) return;
            disposed = true;
            Safe(delegate { readTimer.Stop(); flushTimer.Stop(); readTimer.Dispose(); flushTimer.Dispose(); });
            Safe(delegate { if (listening) ClipNative.RemoveClipboardFormatListener(Handle); listening = false; });
            Safe(delegate { usb.FlushDue(DateTime.MaxValue); usb.Dispose(); });
            Safe(delegate { writer.Flush(); });
            Safe(delegate { DestroyHandle(); });
        }

        // What one copy offers, read while the clipboard is open (nothing slow in here).
        sealed class Snapshot
        {
            public string Kind, Key, Sha, PreviewText, Format;
            public long? Length;
            public int? W, H;
            public int FileCount;
            public List<string> Paths;
            public List<KeyValuePair<string, long?>> Virtual;

            public static Snapshot Take(bool withPreview, bool remote)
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
                var s = new Snapshot();
                if (ClipRules.Excluded(named("ExcludeClipboardContentFromMonitorProcessing") != 0, named("Clipboard Viewer Ignore") != 0, canIncludeValue))
                {
                    s.Kind = "excluded";
                    s.Key = "excluded";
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
                    s.Key = s.Kind + "|remote|" + string.Join(",", formats.Take(8).Select(x => x.ToString(CultureInfo.InvariantCulture)).ToArray());
                    return s;
                }
                if (s.Kind == "files")
                {
                    if (formats.Contains(ClipNative.CF_HDROP))
                    {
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
                        s.Key = "files|" + s.FileCount + "|" + (s.Paths != null ? string.Join("|", s.Paths.ToArray()) : "");
                    }
                    else
                    {
                        int count;
                        s.Virtual = ClipRules.ParseFileGroup(ClipNative.Bytes(group, 4 + 592 * ClipRules.MaxFiles), out count);
                        s.FileCount = count;
                        s.Key = "files|" + count + "|" + string.Join("|", s.Virtual.Select(v => v.Key).ToArray());
                    }
                }
                else if (s.Kind == "text")
                {
                    long len;
                    string t = ClipNative.Text(ClipRules.MaxHashChars, out len);
                    s.Length = len;
                    if (t != null)
                    {
                        s.Sha = ClipRules.Sha256Hex(t);
                        if (withPreview) s.PreviewText = ClipRules.OneLine(t, ClipRules.PreviewChars);
                    }
                    s.Key = "text|" + len + "|" + (s.Sha ?? "");
                }
                else if (s.Kind == "image")
                {
                    byte[] b = ClipNative.Bytes(formats.Contains(ClipNative.CF_DIB) ? ClipNative.CF_DIB : ClipNative.CF_DIBV5, 40);
                    if (b != null && b.Length >= 12)
                    {
                        s.W = Math.Abs(BitConverter.ToInt32(b, 4));
                        s.H = Math.Abs(BitConverter.ToInt32(b, 8));
                    }
                    s.Key = "image|" + s.W + "x" + s.H;
                }
                else
                {
                    uint first = formats.FirstOrDefault(x => x != ClipNative.CF_LOCALE && !IgnoredOther.Contains(names.ContainsKey(x) ? names[x] : ""));
                    s.Format = ClipNative.FormatName(first != 0 ? first : formats[0]);
                    s.Key = "other|" + s.Format;
                }
                return s;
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
            public readonly List<string> Paths = new List<string>();
            public readonly HashSet<string> Seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        }

        readonly object gate = new object();
        readonly Dictionary<string, Watch> watches = new Dictionary<string, Watch>(StringComparer.OrdinalIgnoreCase);
        readonly Dictionary<string, Batch> batches = new Dictionary<string, Batch>(StringComparer.OrdinalIgnoreCase);
        readonly Dictionary<string, string> labels = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        readonly ClipWriter writer;
        readonly IntPtr window;

        public UsbFileLog(ClipWriter writer, IntPtr window) { this.writer = writer; this.window = window; }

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
                try
                {
                    Marshal.StructureToPtr(filter, buf, false);
                    w.Notify = ClipNative.RegisterDeviceNotification(window, buf, 0);
                }
                finally { Marshal.FreeHGlobal(buf); }
                var fsw = new FileSystemWatcher(root) { IncludeSubdirectories = true, NotifyFilter = NotifyFilters.FileName, InternalBufferSize = 65536 };
                fsw.Created += delegate(object s, FileSystemEventArgs e) { Seen(root, e.FullPath, null); };
                fsw.Renamed += delegate(object s, RenamedEventArgs e) { Seen(root, e.FullPath, e.OldFullPath); };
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

        void Seen(string root, string full, string oldFull)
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
                    if (b.Seen.Add(full)) b.Paths.Add(full);
                }
            }
            catch (Exception) { }
        }

        // Batches older than 10 seconds become one "usb" record each (files only; a folder or a file gone again is left out).
        public void FlushDue(DateTime nowUtc)
        {
            var due = new List<KeyValuePair<string, Batch>>();
            lock (gate)
            {
                foreach (var kv in batches.ToList())
                {
                    if (nowUtc - kv.Value.First >= ClipRules.UsbBatch || nowUtc == DateTime.MaxValue) { due.Add(kv); batches.Remove(kv.Key); }
                }
            }
            foreach (var kv in due)
            {
                var files = new List<KeyValuePair<string, long?>>();
                int count = 0;
                foreach (string p in kv.Value.Paths)
                {
                    try
                    {
                        var fi = new FileInfo(p);
                        if (!fi.Exists) continue;   // a folder, or a file deleted / renamed again
                        count++;
                        if (files.Count < ClipRules.MaxFiles) files.Add(new KeyValuePair<string, long?>(p.Substring(kv.Key.Length), fi.Length));
                    }
                    catch (Exception) { }
                }
                if (count == 0) continue;
                string label;
                lock (gate) labels.TryGetValue(kv.Key, out label);
                long bytes;
                var rec = ClipRules.Record("usb", kv.Value.First, null, null);
                rec["drive"] = ClipRules.DriveText(kv.Key, label);
                rec["files"] = ClipRules.FileList(files, out bytes);
                rec["count"] = count;
                rec["bytes"] = bytes;
                writer.Add(rec);
            }
        }

        // WM_DEVICECHANGE: a drive came or went (rescan soon), or Windows asks whether it may be removed (let go now).
        // Returns TRUE for every request: a removal is never refused.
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
                lock (gate)
                {
                    foreach (var w in watches.Values.ToList())
                    {
                        // Our drive handle named (Eject / Safely remove), or a drive pulled out without asking.
                        bool ours = handle != IntPtr.Zero && w.Handle != null && !w.Handle.IsInvalid && w.Handle.DangerousGetHandle() == handle;
                        bool gone = handle == IntPtr.Zero && ev == ClipNative.DBT_DEVICEREMOVECOMPLETE && !Directory.Exists(w.Root);
                        if (ours || gone) { Close(w); watches.Remove(w.Root); }
                    }
                }
                if (ev == ClipNative.DBT_DEVICEQUERYREMOVE) FlushDue(DateTime.MaxValue);   // its last files, while they are readable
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
        public static List<Tuple<string, bool, string>> Checks()
        {
            var r = new List<Tuple<string, bool, string>>();
            Action<string, bool, string> check = (n, ok, d) => r.Add(Tuple.Create(n, ok, d));
            check("clip: policy file modes", ClipRules.ParseMode("{\"v\":1,\"mode\":\"preview\"}") == "preview" && ClipRules.ParseMode("{\"mode\":\"off\"}") == "off" &&
                ClipRules.ParseMode("{\"mode\":\"everything\"}") == "metadata" && ClipRules.ParseMode("not json") == "metadata" &&
                ClipRules.ReadMode(Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N") + ".json")) == "metadata", null);
            check("clip: file name <session>-<SID>.jsonl", ClipRules.FileName(3, "S-1-5-21-1-2-3-1001") == "3-S-1-5-21-1-2-3-1001.jsonl", null);
            check("clip: time is UTC with milliseconds", ClipRules.IsoUtc(new DateTime(2026, 10, 12, 5, 1, 2, 123, DateTimeKind.Utc)) == "2026-10-12T05:01:02.123Z", null);
            check("clip: password managers are excluded", ClipRules.Excluded(true, false, null) && ClipRules.Excluded(false, true, null) &&
                ClipRules.Excluded(false, false, 0) && !ClipRules.Excluded(false, false, 1) && !ClipRules.Excluded(false, false, null), null);
            check("clip: type (files over text over picture)", ClipRules.Classify(true, true, true, true) == "files" && ClipRules.Classify(false, true, true, true) == "text" &&
                ClipRules.Classify(false, false, true, true) == "image" && ClipRules.Classify(false, false, false, true) == "other" && ClipRules.Classify(false, false, false, false) == null, null);
            check("clip: SHA-256 of the UTF-8 text", ClipRules.Sha256Hex("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", null);
            string pv = ClipRules.OneLine("line1\r\n\tline2 " + new string('x', 300), ClipRules.PreviewChars);
            check("clip: preview is one line of at most 100 characters", pv != null && pv.Length <= 100 && pv.StartsWith("line1 line2 ", StringComparison.Ordinal) && ClipRules.OneLine("\r\n", 10) == null, pv);
            var lim = new ClipLimiter(3);
            var t0 = new DateTime(2026, 10, 12, 5, 0, 0, DateTimeKind.Utc);
            string seq = string.Join(",", new[] {
                lim.Decide(t0, "a"), lim.Decide(t0.AddSeconds(1), "a"), lim.Decide(t0.AddSeconds(4), "a"), lim.Decide(t0.AddSeconds(5), "b"),
                lim.Decide(t0.AddSeconds(6), "c"), lim.Decide(t0.AddSeconds(7), "d"), lim.Decide(t0.AddMinutes(61), "e") });
            check("clip: dedupe within 2 s, hourly cap with one throttled record", seq == "record,duplicate,record,record,throttle,drop,record", seq);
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
            }
            catch (Exception e) { check("clip: writer", false, e.Message); }
            finally { try { Directory.Delete(dir, true); } catch (Exception) { } }
            return r;
        }
    }
}
