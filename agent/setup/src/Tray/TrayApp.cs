// Orbit tray app (Orbit.exe): the Orbit icon near the clock, one per signed-in session.
// Started at logon by the scheduled task "\Orbit\Orbit Tray" (Install-Orbit.ps1). "Connected" comes from local facts
// only (the agent services, the MeshCentral agent's connection to the Orbit server). "PC details" shows
// C:\ProgramData\Orbit\details.json; "Change details..." starts Orbit-Setup.exe /details, which asks for a Windows
// admin (UAC). Its only network calls are "Ask IT for USB access" (UsbAccess.cs), and only when someone asks.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Reflection;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Threading;
using System.Windows.Forms;
using Orbit.Shared;

// Like Orbit Setup: every DllImport loads its DLL from System32 only, never from the program's folder.
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]

namespace Orbit.Tray
{
    public static class Program
    {
        [STAThread]
        public static int Main(string[] args)
        {
            if (args.Any(a => string.Equals(a.TrimStart('/', '-'), "selftest", StringComparison.OrdinalIgnoreCase))) return TraySelfTest.Run(args);
            // T11: the session helper's launcher instead of the old .vbs (HelperLauncher.cs); no tray icon in this mode.
            if (HelperLauncher.Asked(args)) return HelperLauncher.Run(args, Application.ExecutablePath);
            bool created;
            // Local\ = one per session (a mutex in another user's session never blocks this one).
            using (var m = new Mutex(true, @"Local\Orbit.Tray", out created))
            {
                if (!created) return 0;
                HelperLauncher.EnsureRunningLater(Application.ExecutablePath);
                SelfUpdate.Start();
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new TrayContext());
                if (SelfUpdate.HandOver)
                {
                    // An update replaced Orbit.exe: free the one-per-session mutex first (the new copy would find it and
                    // end at once), then start the new file; this one ends here.
                    try { m.ReleaseMutex(); } catch (Exception) { }
                    m.Dispose();
                    SelfUpdate.StartNew();
                }
            }
            return 0;
        }

        public static string Version { get { return typeof(Program).Assembly.GetName().Version.ToString(3); } }
    }

    // ---------------------------------------------------------------------- following agent updates
    // An update copies a new Orbit.exe over this one (the running file is renamed first), and people stay signed in for
    // weeks on the RDP servers. Every minute the tray reads the file version at its own path; when it differs from the
    // version this process started from on two checks in a row (the copy has finished), it starts that file and ends.
    // Trays before 0.3.0 don't do this; updater\SessionRelaunch.ps1 restarts them from outside.
    public static class SelfUpdate
    {
        static string path, startVersion, seen;
        public static bool HandOver;

        public static void Start()
        {
            try { path = Application.ExecutablePath; } catch (Exception) { path = null; }
            startVersion = FileVersionOf(path);
        }

        public static string FileVersionOf(string file)
        {
            try { return file != null && File.Exists(file) ? FileVersionInfo.GetVersionInfo(file).FileVersion : null; }
            catch (Exception) { return null; }
        }

        // True when the file now has another version than the one this process started from (a missing or half-copied
        // file without a version is not a new version).
        public static bool Replaced(string started, string now)
        {
            return !string.IsNullOrEmpty(started) && !string.IsNullOrEmpty(now) &&
                !string.Equals(started.Trim(), now.Trim(), StringComparison.OrdinalIgnoreCase);
        }

        // Called every minute; true once the same new version was seen twice in a row.
        public static bool Check()
        {
            string now = FileVersionOf(path);
            if (!Replaced(startVersion, now)) { seen = null; return false; }
            if (seen == now) return true;
            seen = now;
            return false;
        }

        public static void StartNew()
        {
            if (path == null) return;
            try { Process.Start(new ProcessStartInfo(path) { UseShellExecute = false, WorkingDirectory = Environment.SystemDirectory }); }
            catch (Exception) { }   // the logon task starts it at the next sign-in
        }
    }

    // ---------------------------------------------------------------------- status from local facts
    public sealed class TrayStatus
    {
        public bool Installed;
        public string Version;
        public bool? Zabbix;      // null = service not installed
        public bool? Mesh;        // null = service not installed
        public bool Link;         // an open connection to the Orbit server on 8443/9443
        public string ServerIp;
        public bool Connected;
        public string Reason;

        public string Tooltip { get { return Connected ? "Orbit: connected" : "Orbit: not connected"; } }

        public static TrayStatus Evaluate(bool installed, string version, bool? zabbix, bool? mesh, bool link, string serverIp)
        {
            var s = new TrayStatus { Installed = installed, Version = version, Zabbix = zabbix, Mesh = mesh, Link = link, ServerIp = serverIp };
            if (!installed) s.Reason = "Orbit is not fully installed on this PC.";
            else if (zabbix != true) s.Reason = zabbix == null ? "The Orbit monitoring agent is missing." : "The Orbit monitoring agent is not running.";
            else if (mesh == false) s.Reason = "The Orbit remote-help agent is not running.";
            else if (mesh == true && !link) s.Reason = "No connection to the Orbit server right now.";
            else
            {
                s.Connected = true;
                s.Reason = "Connected to the Orbit server" + (serverIp != null ? " (" + serverIp + ")" : "") + ".";
            }
            return s;
        }

        static bool? ServiceRunning(string name)
        {
            try
            {
                using (var sc = new ServiceController(name))
                    return sc.Status == ServiceControllerStatus.Running;
            }
            catch (InvalidOperationException) { return null; }
            catch (Exception) { return false; }
        }

        // The Orbit server IP from the hosts line the installer writes ("<ip> orbit mesh.orbit ... # orbit-agent").
        public static string ServerIpFromHosts(string hostsText)
        {
            if (hostsText == null) return null;
            foreach (string raw in hostsText.Replace("\r\n", "\n").Split('\n'))
            {
                string body = raw;
                int hash = body.IndexOf('#');
                if (hash >= 0) body = body.Substring(0, hash);
                string[] tok = body.Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries);
                if (tok.Length < 2) continue;
                IPAddress ip;
                if (!IPAddress.TryParse(tok[0], out ip)) continue;
                for (int i = 1; i < tok.Length; i++)
                    if (string.Equals(tok[i], "orbit", StringComparison.OrdinalIgnoreCase)) return ip.ToString();
            }
            return null;
        }

        public static TrayStatus Read()
        {
            string version = OrbitPaths.InstalledVersion();
            string serverIp = null;
            try
            {
                string hosts = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), @"drivers\etc\hosts");
                if (File.Exists(hosts) && new FileInfo(hosts).Length < 1024 * 1024) serverIp = ServerIpFromHosts(File.ReadAllText(hosts));
            }
            catch (Exception) { }
            bool link = false;
            try
            {
                foreach (TcpConnectionInformation c in IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpConnections())
                {
                    if (c.State != TcpState.Established) continue;
                    int port = c.RemoteEndPoint.Port;
                    if (port != 8443 && port != 9443) continue;
                    IPAddress a = c.RemoteEndPoint.Address;
                    if (a.IsIPv4MappedToIPv6) a = a.MapToIPv4();
                    if (serverIp == null || a.ToString() == serverIp) { link = true; break; }
                }
            }
            catch (Exception) { }
            // T12: the Zabbix agent runs as the service "OrbitMonitor" after the rename (older installs: "Zabbix Agent 2").
            bool? monitor = ServiceRunning("OrbitMonitor");
            if (monitor == null) monitor = ServiceRunning("Zabbix Agent 2");
            return Evaluate(version != null, version, monitor, ServiceRunning("Mesh Agent"), link, serverIp);
        }
    }

    // ---------------------------------------------------------------------- the icon and its menu
    public sealed class TrayContext : ApplicationContext
    {
        readonly NotifyIcon icon;
        readonly Icon iconOn, iconOff;
        readonly System.Windows.Forms.Timer timer;
        TrayStatus status;
        DetailsForm details;
        AboutForm about;
        readonly UsbAccessMenu usb;   // "Ask IT for USB access..." while USB storage is blocked here (UsbAccess.cs)
        readonly ClipboardLog clip;   // the copy-paste report (ClipboardLog.cs); null when it could not start

        [DllImport("kernel32.dll")]
        static extern bool SetProcessWorkingSetSize(IntPtr process, IntPtr min, IntPtr max);

        public TrayContext()
        {
            iconOn = TrayIcons.Load("Orbit.Icon.ico");
            iconOff = TrayIcons.Load("Orbit.IconOff.ico") ?? iconOn;
            var menu = new ContextMenuStrip { ShowImageMargin = true };
            var miDetails = new ToolStripMenuItem("PC details", null, delegate { ShowDetails(); });
            miDetails.Font = new Font(miDetails.Font, FontStyle.Bold);
            var miChange = new ToolStripMenuItem("Change details\u2026", null, delegate { ChangeDetails(); });
            try { miChange.Image = SystemIcons.Shield.ToBitmap(); } catch (Exception) { }
            miChange.ToolTipText = "Needs a Windows administrator";
            var miAbout = new ToolStripMenuItem("About Orbit", null, delegate { ShowAbout(); });
            menu.Items.AddRange(new ToolStripItem[] { miDetails, miChange, new ToolStripSeparator(), miAbout });

            icon = new NotifyIcon { Icon = iconOff, Text = "Orbit", ContextMenuStrip = menu, Visible = true };
            icon.MouseClick += delegate(object s, MouseEventArgs e) { if (e.Button == MouseButtons.Left) ShowDetails(); };
            usb = new UsbAccessMenu(menu, icon, iconOn);
            try { clip = new ClipboardLog(); } catch (Exception) { clip = null; }   // the icon works without it

            timer = new System.Windows.Forms.Timer { Interval = 60000 };
            timer.Tick += delegate
            {
                if (SelfUpdate.Check())
                {
                    // A new Orbit.exe is in place: Main starts it once this context has ended.
                    SelfUpdate.HandOver = true;
                    timer.Stop();
                    icon.Visible = false;
                    ExitThread();
                    return;
                }
                Refresh();
            };
            timer.Start();
            Refresh();
            Trim();
        }

        void Refresh()
        {
            try { status = TrayStatus.Read(); }
            catch (Exception) { status = TrayStatus.Evaluate(false, null, null, null, false, null); }
            icon.Icon = status.Connected ? iconOn : iconOff;
            icon.Text = status.Tooltip;   // at most 63 characters
            if (details != null && !details.IsDisposed) details.Fill(status);
            usb.Refresh();
            if (clip != null) clip.Refresh();
        }

        static void Trim()
        {
            try { GC.Collect(); SetProcessWorkingSetSize(Process.GetCurrentProcess().Handle, (IntPtr)(-1), (IntPtr)(-1)); } catch (Exception) { }
        }

        void ShowDetails()
        {
            if (details == null || details.IsDisposed)
            {
                details = new DetailsForm(iconOn, ChangeDetails);
                details.FormClosed += delegate { details.Dispose(); details = null; Trim(); };
            }
            details.Fill(status ?? TrayStatus.Read());
            details.Show();
            details.WindowState = FormWindowState.Normal;
            details.Activate();
        }

        void ShowAbout()
        {
            if (about == null || about.IsDisposed)
            {
                about = new AboutForm(iconOn);
                about.FormClosed += delegate { about.Dispose(); about = null; Trim(); };
            }
            about.Show();
            about.Activate();
        }

        void ChangeDetails()
        {
            string setup = Path.Combine(Path.GetDirectoryName(Application.ExecutablePath), "Orbit-Setup.exe");
            if (!File.Exists(setup))
            {
                MessageBox.Show("Orbit Setup is not on this PC (" + setup + "). Ask IT to change this PC's details on the Orbit dashboard.", "Orbit",
                    MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            try
            {
                var psi = new ProcessStartInfo(setup, "/details") { UseShellExecute = true, Verb = "runas" };
                Process p = Process.Start(psi);
                if (p != null)
                {
                    // Show the new details when Setup closes.
                    p.EnableRaisingEvents = true;
                    p.Exited += delegate
                    {
                        try { if (details != null && !details.IsDisposed) details.BeginInvoke(new Action(delegate { details.Fill(status); })); } catch (Exception) { }
                        p.Dispose();
                    };
                }
            }
            catch (Win32Exception e)
            {
                if (e.NativeErrorCode == 1223) return;   // "No" on the admin prompt
                MessageBox.Show("Orbit Setup could not start: " + e.Message, "Orbit", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                timer.Dispose();
                usb.Dispose();
                if (clip != null) clip.Dispose();   // the last copy records are written first
                icon.Visible = false;
                icon.Dispose();
            }
            base.Dispose(disposing);
        }
    }

    public static class TrayIcons
    {
        public static Icon Load(string resource)
        {
            try
            {
                using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream(resource))
                    return s == null ? null : new Icon(s, SystemInformation.SmallIconSize);
            }
            catch (Exception) { return null; }
        }
    }

    // ---------------------------------------------------------------------- windows
    public abstract class OrbitWindow : Form
    {
        protected readonly float DpiScale;
        protected readonly Font FBody = new Font("Segoe UI", 10f);
        protected readonly Font FStrong = new Font("Segoe UI Semibold", 10f);
        protected readonly Font FTitle = new Font("Segoe UI Semibold", 13f);
        protected readonly Color Muted = SystemInformation.HighContrast ? SystemColors.WindowText : Color.FromArgb(0x47, 0x55, 0x69);

        protected OrbitWindow(Icon ico, string title, int w, int h)
        {
            using (Graphics g = Graphics.FromHwnd(IntPtr.Zero)) DpiScale = g.DpiX / 96f;
            Text = title;
            if (ico != null) Icon = ico;
            Font = FBody;
            AutoScaleMode = AutoScaleMode.None;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            ShowInTaskbar = true;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = SystemColors.Window;
            ClientSize = new Size(S(w), S(h));
            KeyPreview = true;
            KeyDown += delegate(object s, KeyEventArgs e) { if (e.KeyCode == Keys.Escape) Close(); };
        }

        protected int S(int v) { return (int)Math.Round(v * DpiScale); }

        protected Button AddButton(string text, int right)
        {
            var b = new Button { Text = text, Size = new Size(S(150), S(34)), UseVisualStyleBackColor = true, Anchor = AnchorStyles.Bottom | AnchorStyles.Right };
            b.Location = new Point(ClientSize.Width - S(right) - b.Width, ClientSize.Height - S(20) - b.Height);
            Controls.Add(b);
            return b;
        }

        protected Label AddLabel(string text, Font f, int x, int y, int w)
        {
            var l = new Label { Text = text, Font = f, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(S(w), 0), Location = new Point(S(x), S(y)) };
            Controls.Add(l);
            return l;
        }
    }

    public sealed class DetailsForm : OrbitWindow
    {
        readonly TableLayoutPanel grid;
        readonly Label note;

        public DetailsForm(Icon ico, Action change) : base(ico, "Orbit: PC details", 520, 500)
        {
            AddLabel("This PC in Orbit", FTitle, 24, 18, 470);
            grid = new TableLayoutPanel { ColumnCount = 2, Location = new Point(S(24), S(56)), Size = new Size(S(472), S(330)), AutoScroll = true };
            grid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, S(150)));
            grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            Controls.Add(grid);
            note = AddLabel("", new Font("Segoe UI", 9f), 24, 392, 472);
            note.ForeColor = Muted;
            var close = AddButton("Close", 24);
            close.Click += delegate { Close(); };
            var edit = AddButton("Change details\u2026", 184);
            try { edit.Image = SystemIcons.Shield.ToBitmap(); edit.ImageAlign = ContentAlignment.MiddleLeft; edit.TextImageRelation = TextImageRelation.ImageBeforeText; } catch (Exception) { }
            edit.Click += delegate { change(); };
            AcceptButton = close;
            CancelButton = close;
        }

        public static List<KeyValuePair<string, string>> Rows(PcDetails d, TrayStatus s)
        {
            var rows = new List<KeyValuePair<string, string>>();
            Action<string, string> add = (k, v) => rows.Add(new KeyValuePair<string, string>(k, string.IsNullOrWhiteSpace(v) ? "\u2014" : v));
            add("Computer name", d != null && d.Hostname != null ? d.Hostname : Environment.MachineName);
            add("Name in Orbit", d == null ? null : d.Alias);
            add("Branch", d == null ? null : d.BranchDisplay);
            add("Room", d == null ? null : d.RoomDisplay);
            add("User's name", d == null ? null : d.AssignedUser);
            add("Department", d == null ? null : d.Department);
            add("Category", d == null ? null : d.CategoryName);
            add("Asset tag", d == null ? null : d.AssetTag);
            add("Notes", d == null ? null : d.Notes);
            add("Orbit", s == null ? null : (s.Version != null ? "Version " + s.Version + ". " : "") + s.Reason);
            return rows;
        }

        public void Fill(TrayStatus s)
        {
            string problem;
            PcDetails d = PcDetails.TryLoad(OrbitPaths.DetailsFile, out problem);
            grid.SuspendLayout();
            grid.Controls.Clear();
            grid.RowStyles.Clear();
            foreach (var kv in Rows(d, s))
            {
                grid.Controls.Add(new Label { Text = kv.Key, AutoSize = true, ForeColor = Muted, UseMnemonic = false, Margin = new Padding(0, S(4), S(8), S(4)) });
                grid.Controls.Add(new Label { Text = kv.Value, AutoSize = true, Font = FStrong, UseMnemonic = false, MaximumSize = new Size(S(300), 0), Margin = new Padding(0, S(4), 0, S(4)) });
            }
            grid.ResumeLayout();
            if (d == null)
                note.Text = "No details were entered on this PC yet. IT fills them in on the Orbit dashboard, or use \u201CChange details\u201D (needs a Windows administrator).";
            else
                note.Text = "Saved on this PC " + (PcDetails.FormatLocal(d.UpdatedAt) ?? "") + ". IT may have changed them on the Orbit dashboard since then.";
        }
    }

    public sealed class AboutForm : OrbitWindow
    {
        public AboutForm(Icon ico) : base(ico, "About Orbit", 560, 520)
        {
            string v = OrbitPaths.InstalledVersion();
            AddLabel("Orbit" + (v != null ? " " + v : ""), FTitle, 24, 18, 500);
            AddLabel("Orbit is the office IT tool. It lets the IT team see that this PC is healthy and help you quickly, from their desk.", FBody, 24, 52, 510);

            string problem;
            AboutText t = AboutText.For(PcDetails.TryLoad(OrbitPaths.DetailsFile, out problem));
            AddLabel(t.Head, FStrong, 24, 104, 510);
            var box = new TextBox
            {
                Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Font = FBody, BackColor = SystemColors.Window,
                Location = new Point(S(24), S(130)), Size = new Size(S(512), S(250)),
                Text = t.Body
            };
            Controls.Add(box);
            AddLabel(t.Agreed, FBody, 24, 392, 510).ForeColor = Muted;
            var close = AddButton("Close", 24);
            close.Click += delegate { Close(); };
            AcceptButton = close;
            CancelButton = close;
            ActiveControl = close;   // not the text box: its text would open selected
        }
    }

    // The consent text as it is now: backend/app/setup.py CONSENT_SECTIONS, version 2026-10-12 (the copy-paste report).
    // Keep the two the same when the text changes.
    public static class CurrentConsent
    {
        public const string Version = "2026-10-12";

        public static List<ConsentSection> Sections()
        {
            var list = new List<ConsentSection>();
            Action<string, string[]> add = (title, items) => list.Add(new ConsentSection { Title = title, Items = new List<string>(items) });
            add("What IT can do on this PC", new[] {
                "Connect to this PC to help you. You see a notice when someone connects, and a bar at the top of the screen while they are connected.",
                "Take a picture of the screen when it is needed.",
                "Restart or shut down this PC. You get a warning first, so you can save your work.",
                "Install and update software, including Windows updates.",
                "Send you messages that pop up on the screen." });
            add("What Orbit collects", new[] {
                "The hardware and the software installed on this PC.",
                "Who signs in and out, and when.",
                "Work hours: when the PC is in use and when it is idle (from keyboard and mouse activity, not what you type).",
                "How long each app is in use.",
                "USB devices plugged in, crashes and printers.",
                "Copy-paste: when something is copied, from which app, what kind (text, files, a picture) and how big, and the names and sizes of files copied to USB drives. Not the copied text itself, unless IT turns on a short preview (the first 100 characters) for this PC.",
                "Network use: how much data this PC sends and receives." });
            add("What Orbit never does", new[] {
                "It never records what you type.",
                "It never reads your chats, email or files.",
                "It never records your screen all day." });
            return list;
        }

        // A stored version ("yyyy-MM-dd") that is this one or newer. Older dates, "builtin-1" and anything else: older.
        public static bool IsCurrentOrNewer(string version)
        {
            DateTime v, now;
            return version != null &&
                DateTime.TryParseExact(version.Trim(), "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out v) &&
                DateTime.TryParseExact(Version, "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out now) && v >= now;
        }
    }

    // What the About window says (user, 12 Oct 2026): always the current consent text, also on PCs that agreed to an
    // older one at install (details.json keeps the text agreed to). No new prompt and no notice; only this window.
    public sealed class AboutText
    {
        public string Head, Body, Agreed;

        public static AboutText For(PcDetails d)
        {
            var a = new AboutText();
            bool current = d != null && CurrentConsent.IsCurrentOrNewer(d.ConsentVersion);
            if (current && (d.ConsentText.Count > 0 || d.ConsentSections.Count > 0))
            {
                a.Head = (d.ConsentTitle ?? "What IT can do on this PC") + ":";
                a.Body = ConsentSection.Render(d.ConsentSections, d.ConsentText);
            }
            else
            {
                a.Head = "What Orbit does on this PC:";
                a.Body = ConsentSection.Render(CurrentConsent.Sections(), null);
            }
            if (d != null && !string.IsNullOrEmpty(d.ConsentName))
                a.Agreed = "Agreed by " + d.ConsentName + (d.ConsentAt != null ? " on " + PcDetails.FormatLocal(d.ConsentAt) : "") +
                    (current ? "." : ", to an earlier version of this text.");
            else a.Agreed = "Questions? Ask the IT team.";
            return a;
        }
    }

    // ---------------------------------------------------------------------- /selftest
    public static class TraySelfTest
    {
        static int pass, fail;

        static void Check(string name, bool ok, string detail)
        {
            if (ok) { pass++; Console.Out.WriteLine("PASS " + name); }
            else { fail++; Console.Out.WriteLine("FAIL " + name + (detail != null ? ": " + detail : "")); }
        }

        public static int Run(string[] args)
        {
            Console.Out.WriteLine("Orbit tray " + Program.Version + " self-test");
            string render = args.Where(a => a.StartsWith("/render=", StringComparison.OrdinalIgnoreCase)).Select(a => a.Substring(8).Trim('"')).FirstOrDefault();
            try
            {
                Check("icon (connected) loads", TrayIcons.Load("Orbit.Icon.ico") != null, null);
                Check("icon (not connected) loads", TrayIcons.Load("Orbit.IconOff.ico") != null, null);

                var s = TrayStatus.Evaluate(true, "0.2.4", true, true, true, "192.168.5.67");
                Check("status: all fine = connected", s.Connected && s.Tooltip == "Orbit: connected", s.Reason);
                Check("status: tooltip fits Windows' 63 characters", s.Tooltip.Length <= 63 && TrayStatus.Evaluate(false, null, null, null, false, null).Tooltip.Length <= 63, null);
                Check("status: not installed", !TrayStatus.Evaluate(false, null, true, true, true, null).Connected, null);
                Check("status: monitoring agent stopped", !TrayStatus.Evaluate(true, "0.2.4", false, true, true, null).Connected, null);
                Check("status: monitoring agent missing", !TrayStatus.Evaluate(true, "0.2.4", null, true, true, null).Connected, null);
                Check("status: remote-help agent stopped", !TrayStatus.Evaluate(true, "0.2.4", true, false, true, null).Connected, null);
                var noLink = TrayStatus.Evaluate(true, "0.2.4", true, true, false, "192.168.5.67");
                Check("status: no server connection", !noLink.Connected && noLink.Tooltip == "Orbit: not connected" && noLink.Reason.Contains("No connection"), noLink.Reason);
                Check("status: without the remote-help agent the monitoring agent decides", TrayStatus.Evaluate(true, "0.2.4", true, null, false, null).Connected, null);

                Check("hosts: the installer's line", TrayStatus.ServerIpFromHosts("127.0.0.1 localhost\r\n192.168.72.67\torbit mesh.orbit zabbix.orbit n8n.orbit\t# orbit-agent (added by the Orbit installer)\r\n") == "192.168.72.67", null);
                Check("hosts: commented lines ignored", TrayStatus.ServerIpFromHosts("# 10.0.0.1 orbit\r\n10.0.0.2 orbit.example.com\r\n") == null, null);
                Check("hosts: none", TrayStatus.ServerIpFromHosts("") == null && TrayStatus.ServerIpFromHosts(null) == null, null);

                var d = PcDetails.FromJson("{\"format\":1,\"hostname\":\"PC-01\",\"alias\":\"Front desk\",\"branch\":{\"id\":1,\"name\":\"Head office\",\"code\":\"HO\"}," +
                    "\"room\":{\"id\":11,\"name\":\"Dealing room\",\"code\":\"dealing room\"},\"assigned_user\":null,\"department\":\"Accounts\",\"asset_tag\":null,\"notes\":null," +
                    "\"consent\":{\"name\":\"Pankaj Kumar\",\"at\":\"2026-09-30T10:00:00Z\",\"version\":\"1\",\"title\":\"T\",\"text\":[\"a\"]},\"updated_at\":\"2026-09-30T10:00:00Z\",\"source\":\"setup\"}");
                var rows = DetailsForm.Rows(d, s);
                Func<string, string> val = k => rows.First(r => r.Key == k).Value;
                Check("details: rows", val("Name in Orbit") == "Front desk" && val("Branch") == "Head office (HO)" && val("Room") == "Dealing room" && val("User's name") == "\u2014" && val("Department") == "Accounts",
                    string.Join(" | ", rows.Select(r => r.Key + "=" + r.Value).ToArray()));
                Check("details: without a file", DetailsForm.Rows(null, null).First(r => r.Key == "Computer name").Value == Environment.MachineName, null);
                // The PC category: a "Category" line after Department; a dash when none or in a file from before categories.
                var withCat = PcDetails.FromJson("{\"format\":1,\"alias\":\"Dealer 4\",\"department\":\"Dealing\",\"category\":{\"id\":3,\"name\":\"Trading\"}}");
                var catRows = DetailsForm.Rows(withCat, s);
                int depAt = catRows.FindIndex(r => r.Key == "Department"), catAt = catRows.FindIndex(r => r.Key == "Category");
                Check("details: category row", catAt == depAt + 1 && catRows[catAt].Value == "Trading", string.Join(" | ", catRows.Select(r => r.Key + "=" + r.Value).ToArray()));
                Check("details: category row without a category", val("Category") == "—" &&
                    DetailsForm.Rows(PcDetails.FromJson("{\"alias\":\"x\",\"category\":null}"), s).First(r => r.Key == "Category").Value == "—", val("Category"));

                // About: the current consent text, also where an older one was agreed to (no new prompt, no notice).
                var older = AboutText.For(d);
                Check("about: an older stored consent text gives way to the current one (" + CurrentConsent.Version + ")",
                    older.Body.Contains("Copy-paste: when something is copied") && older.Body.Contains("What Orbit never does") && !older.Body.Contains("•  a\r\n") &&
                    older.Agreed.StartsWith("Agreed by Pankaj Kumar", StringComparison.Ordinal) && older.Agreed.EndsWith(", to an earlier version of this text.", StringComparison.Ordinal),
                    older.Agreed);
                var newer = AboutText.For(PcDetails.FromJson("{\"format\":1,\"consent\":{\"name\":\"Asha\",\"at\":\"2026-11-02T10:00:00Z\",\"version\":\"2026-11-01\",\"title\":\"Newer\"," +
                    "\"text\":[\"n\"],\"sections\":[{\"title\":\"New part\",\"items\":[\"A newer item.\"]}]}}"));
                Check("about: a stored text of the current version or newer is shown as stored",
                    newer.Head == "Newer:" && newer.Body.Contains("A newer item.") && !newer.Body.Contains("Copy-paste") && newer.Agreed.EndsWith(".", StringComparison.Ordinal) && !newer.Agreed.Contains("earlier"),
                    newer.Agreed);
                var none = AboutText.For(null);
                Check("about: without details the current text", none.Body.Contains("Copy-paste:") && none.Agreed == "Questions? Ask the IT team." &&
                    !CurrentConsent.IsCurrentOrNewer("builtin-1") && !CurrentConsent.IsCurrentOrNewer("2026-09-30") && CurrentConsent.IsCurrentOrNewer(CurrentConsent.Version), null);
                string problem;
                Check("details: a missing file is not an error", PcDetails.TryLoad(Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N") + ".json"), out problem) == null && problem == "missing", problem);
                Check("status: reading this PC works without admin rights", TrayStatus.Read() != null, null);

                Check("self-update: the same version keeps running", !SelfUpdate.Replaced("0.3.0.0", "0.3.0.0"), null);
                Check("self-update: another version on disk hands over", SelfUpdate.Replaced("0.2.6.0", "0.3.0.0") && SelfUpdate.Replaced("0.3.0.0", "0.2.6.0"), null);
                Check("self-update: a missing or half-copied file is not a new version",
                    !SelfUpdate.Replaced("0.3.0.0", null) && !SelfUpdate.Replaced("0.3.0.0", "") && !SelfUpdate.Replaced(null, "0.3.0.0"), null);
                Check("self-update: reads this program's file version", SelfUpdate.FileVersionOf(Application.ExecutablePath) != null, Application.ExecutablePath);
                if (!string.IsNullOrEmpty(render))
                {
                    // Draws the two windows into PNG files (only these windows; no screen capture).
                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    Directory.CreateDirectory(render);
                    Icon ico = TrayIcons.Load("Orbit.Icon.ico");
                    var forms = new Form[] { new DetailsForm(ico, delegate { }), new AboutForm(ico) };
                    ((DetailsForm)forms[0]).Fill(s);
                    string[] names = { "tray-details", "tray-about" };
                    for (int i = 0; i < forms.Length; i++)
                    {
                        Form f = forms[i];
                        f.StartPosition = FormStartPosition.Manual;
                        f.Location = new Point(-30000, -30000);
                        f.ShowInTaskbar = false;
                        f.Show();
                        Application.DoEvents();
                        using (var bmp = new Bitmap(f.Width, f.Height))
                        {
                            f.DrawToBitmap(bmp, new Rectangle(0, 0, f.Width, f.Height));
                            bmp.Save(Path.Combine(render, names[i] + ".png"), System.Drawing.Imaging.ImageFormat.Png);
                        }
                        f.Close();
                        f.Dispose();
                    }
                    Check("windows drawn", File.Exists(Path.Combine(render, "tray-about.png")), render);
                }
                // "Ask IT for USB access" (UsbAccess.cs): status file, menu item, request body, header, answers. After the
                // drawing above (visual styles must be set before the first window).
                foreach (var c in UsbAccess.SelfChecks()) Check(c.Item1, c.Item2, c.Item3);
                // The copy-paste report (ClipboardLog.cs): rules, limits, records and the writer (no clipboard listener).
                foreach (var c in ClipboardSelfTest.Checks()) Check(c.Item1, c.Item2, c.Item3);
                foreach (var c in HelperLauncher.Checks()) Check(c.Item1, c.Item2, c.Item3);   // T11: no .vbs
                if (!string.IsNullOrEmpty(render))
                {
                    // Its window goes into a subfolder (the main folder holds the Setup pages and the two tray windows).
                    string usbPng = UsbAccess.Render(Path.Combine(render, "usb"), TrayIcons.Load("Orbit.Icon.ico"));
                    Check("usb: request window drawn", File.Exists(usbPng) && new FileInfo(usbPng).Length > 5000, usbPng);
                }
            }
            catch (Exception e) { Check("self-test ran to the end", false, e.ToString()); }
            Console.Out.WriteLine(fail == 0 ? "SELFTEST OK (" + pass + " checks)" : "SELFTEST FAILED (" + fail + " of " + (pass + fail) + " checks)");
            Console.Out.Flush();
            return fail == 0 ? 0 : 1;
        }
    }
}
