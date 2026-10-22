// Orbit Host: the small status window of Orbit Host Guard (request 137).
// It only reads C:\ProgramData\Orbit Host\hostguard.json (written every minute by the guard task) and shows it:
// each network card, its address, its gateway, whether Orbit answers on it, and any warning. It changes nothing.
// "Open dashboard" opens the Orbit dashboard in the browser.
// Built by Install-OrbitHostGuard.ps1 with the .NET Framework 4 compiler (csc.exe); no other files needed.
// Tests: "Orbit Host.exe" /check <file.json> reads the file and ends (exit 0 = readable, 1 = not).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace OrbitHost {
    public sealed class Status {
        public string CheckedAt, CheckedAtUtc, Mode, MainAddress, MainCard, DashboardUrl, Computer, Version;
        public bool Ok, FirewallOn;
        public List<Dictionary<string, object>> Cards = new List<Dictionary<string, object>>();
        public List<string> Warnings = new List<string>(), Pending = new List<string>(), Failed = new List<string>();
        public string LastChange;

        static string S(Dictionary<string, object> d, string k) {
            object v; return d != null && d.TryGetValue(k, out v) && v != null ? Convert.ToString(v, CultureInfo.InvariantCulture) : "";
        }
        static List<string> L(Dictionary<string, object> d, string k) {
            var r = new List<string>(); object v;
            if (d == null || !d.TryGetValue(k, out v) || v == null) return r;
            if (v is string) { if (((string)v).Length > 0) r.Add((string)v); return r; }
            if (v is IEnumerable) {
                foreach (object o in (IEnumerable)v) { if (o != null) r.Add(Convert.ToString(o, CultureInfo.InvariantCulture)); }
            }
            return r;
        }
        public static string Text(Dictionary<string, object> d, string k) { return S(d, k); }
        public static List<string> List(Dictionary<string, object> d, string k) { return L(d, k); }

        public static Status Read(string path) {
            string json = File.ReadAllText(path, Encoding.UTF8);
            var d = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
            var s = new Status();
            s.CheckedAt = S(d, "checked_at"); s.CheckedAtUtc = S(d, "checked_at_utc"); s.Mode = S(d, "mode");
            s.MainAddress = S(d, "main_address"); s.MainCard = S(d, "main_card"); s.DashboardUrl = S(d, "dashboard_url");
            s.Computer = S(d, "computer"); s.Version = S(d, "version");
            s.Ok = S(d, "ok") == "True"; s.FirewallOn = S(d, "firewall_on") == "True";
            s.Warnings = L(d, "warnings"); s.Pending = L(d, "pending_changes"); s.Failed = L(d, "failed");
            object lc;
            if (d.TryGetValue("last_change", out lc) && lc is Dictionary<string, object>) {
                var l = (Dictionary<string, object>)lc;
                s.LastChange = S(l, "at") + ": " + string.Join("; ", L(l, "what").ToArray());
            }
            object cards;
            if (d.TryGetValue("cards", out cards) && cards is IEnumerable)
                foreach (object c in (IEnumerable)cards) if (c is Dictionary<string, object>) s.Cards.Add((Dictionary<string, object>)c);
            return s;
        }

        // Minutes since the guard last wrote the file (large when the time can't be read).
        public double AgeMinutes() {
            DateTime t;
            if (DateTime.TryParse(CheckedAtUtc, CultureInfo.InvariantCulture, DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out t))
                return (DateTime.UtcNow - t).TotalMinutes;
            return 9999;
        }
    }

    public sealed class MainForm : Form {
        readonly string statusFile;
        readonly Label headline = new Label(), sub = new Label();
        readonly ListView list = new ListView();
        readonly TextBox notes = new TextBox();
        readonly Button openDash = new Button(), refresh = new Button(), openLog = new Button();
        readonly Timer timer = new Timer();
        string dashboardUrl;

        public MainForm(string file) {
            statusFile = file;
            Text = "Orbit Host";
            Font = new Font("Segoe UI", 9.5f);
            ClientSize = new Size(900, 520);
            MinimumSize = new Size(640, 400);
            StartPosition = FormStartPosition.CenterScreen;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }

            headline.Font = new Font("Segoe UI Semibold", 14f);
            headline.SetBounds(16, 12, 860, 32);
            headline.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            sub.SetBounds(16, 46, 860, 22);
            sub.ForeColor = SystemColors.GrayText;
            sub.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;

            list.View = View.Details; list.FullRowSelect = true; list.HideSelection = true;
            list.SetBounds(16, 76, 868, 250);
            list.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right | AnchorStyles.Bottom;
            list.Columns.Add("Network card", 150); list.Columns.Add("Address", 150); list.Columns.Add("Gateway", 110);
            list.Columns.Add("Orbit answers", 100); list.Columns.Add("Note", 340);

            notes.Multiline = true; notes.ReadOnly = true; notes.ScrollBars = ScrollBars.Vertical;
            notes.SetBounds(16, 336, 868, 128);
            notes.Anchor = AnchorStyles.Left | AnchorStyles.Right | AnchorStyles.Bottom;

            openDash.Text = "Open dashboard"; openDash.SetBounds(16, 476, 150, 32);
            openDash.Anchor = AnchorStyles.Left | AnchorStyles.Bottom;
            openDash.Click += delegate { Open(dashboardUrl); };
            refresh.Text = "Refresh"; refresh.SetBounds(176, 476, 100, 32);
            refresh.Anchor = AnchorStyles.Left | AnchorStyles.Bottom;
            refresh.Click += delegate { Reload(); };
            openLog.Text = "Open log"; openLog.SetBounds(286, 476, 100, 32);
            openLog.Anchor = AnchorStyles.Left | AnchorStyles.Bottom;
            openLog.Click += delegate {
                string log = Path.Combine(Path.GetDirectoryName(statusFile), "hostguard.log");
                if (File.Exists(log)) Open("notepad.exe", log); else MessageBox.Show(this, "No changes logged yet.", "Orbit Host");
            };
            Controls.AddRange(new Control[] { headline, sub, list, notes, openDash, refresh, openLog });
            AcceptButton = openDash;

            timer.Interval = 10000;
            timer.Tick += delegate { Reload(); };
            timer.Start();
            Reload();
        }

        void Open(string what, string args = null) {
            if (string.IsNullOrEmpty(what)) return;
            try { if (args == null) Process.Start(what); else Process.Start(what, "\"" + args + "\""); }
            catch (Exception e) { MessageBox.Show(this, "Could not open " + what + ": " + e.Message, "Orbit Host"); }
        }

        void Reload() {
            Status s;
            try { s = Status.Read(statusFile); }
            catch (Exception e) {
                headline.Text = "Orbit Host Guard has not reported yet";
                headline.ForeColor = Color.Firebrick;
                sub.Text = "No status in " + statusFile + " (" + e.GetType().Name + "). The guard task writes it every minute.";
                list.Items.Clear(); notes.Text = ""; dashboardUrl = "https://192.168.5.67:8443";
                return;
            }
            dashboardUrl = string.IsNullOrEmpty(s.DashboardUrl) ? "https://192.168.5.67:8443" : s.DashboardUrl;
            bool stale = s.AgeMinutes() > 5;
            if (stale) { headline.Text = "The guard has not checked for " + (int)s.AgeMinutes() + " minutes"; headline.ForeColor = Color.Firebrick; }
            else if (s.Ok) { headline.Text = "All good"; headline.ForeColor = Color.SeaGreen; }
            else { headline.Text = "Needs a look"; headline.ForeColor = Color.DarkOrange; }
            string mode = s.Mode == "fix" ? "keeps the rules by itself" : s.Mode == "watch" ? "watching only (changes nothing)" : s.Mode;
            sub.Text = "Checked " + s.CheckedAt + " (every minute) · Guard: " + mode + " · Main card: " +
                       (string.IsNullOrEmpty(s.MainCard) ? "not found" : s.MainCard + " (" + s.MainAddress + ")");

            list.BeginUpdate();
            list.Items.Clear();
            foreach (var c in s.Cards) {
                string name = Status.Text(c, "name") + (Status.Text(c, "main") == "True" ? " (main)" : "");
                string addr = string.Join(", ", Status.List(c, "addresses").ToArray());
                if (Status.Text(c, "status") != "Up") addr = "(no cable)";
                string gw = Status.Text(c, "gateway");
                string orbit = Status.Text(c, "orbit_answers");
                orbit = orbit == "True" ? "yes" : orbit == "False" ? "NO" : "-";
                var item = new ListViewItem(new[] { name, addr, gw.Length > 0 ? gw : "none", orbit, string.Join("; ", Status.List(c, "notes").ToArray()) });
                if (orbit == "NO") item.ForeColor = Color.Firebrick;
                list.Items.Add(item);
            }
            list.EndUpdate();

            var sb = new StringBuilder();
            foreach (string w in s.Failed) sb.Append("FAILED: ").Append(w).Append("\r\n");
            foreach (string w in s.Warnings) sb.Append("Warning: ").Append(w).Append("\r\n");
            foreach (string p in s.Pending) sb.Append("Would change (watching only): ").Append(p).Append("\r\n");
            if (!string.IsNullOrEmpty(s.LastChange)) sb.Append("Last change: ").Append(s.LastChange).Append("\r\n");
            sb.Append("Office PCs on each network reach Orbit at this PC's address on that network. ");
            sb.Append("Only the main card keeps a gateway; routing between the networks stays off.");
            if (!s.FirewallOn) sb.Append(" Windows Firewall is off on this PC (Orbit's rules are ready for when it is on).");
            notes.Text = sb.ToString();
        }
    }

    static class Program {
        [STAThread]
        static int Main(string[] args) {
            string file = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "Orbit Host", "hostguard.json");
            if (args.Length >= 2 && args[0] == "/check") {
                try { var s = Status.Read(args[1]); return s.Cards.Count > 0 ? 0 : 1; } catch (Exception) { return 1; }
            }
            if (args.Length >= 1 && File.Exists(args[0])) file = args[0];
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm(file));
            return 0;
        }
    }
}
