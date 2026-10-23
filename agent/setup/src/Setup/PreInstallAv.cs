// Orbit Setup: the antivirus check BEFORE the install (requests 155, 157), and the "This PC opens the Orbit dashboard"
// choice (request 152, adds -TrustRootCa).
// When an antivirus other than Windows Defender is on, Setup shows a page before it installs anything: the product's
// steps to add Orbit to its trusted list, the four folders (with a Copy button) and a test write. The test creates and
// renames a small file in C:\Program Files\Orbit; if the antivirus denies it, the page says so and offers "Check again"
// and "Install anyway". The person can always continue. Nothing here changes an antivirus setting.
// The wording follows the server's backend\app\antivirus_guides.py (a short copy of it here).
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Management;
using System.Text;
using System.Windows.Forms;
using Orbit.Shared;

namespace Orbit.Setup
{
    public sealed class PreAvGuide
    {
        public string Id, Name;
        public string[] Patterns;   // lower-case parts of the product name
        public string[] Steps;
        public override string ToString() { return Name; }
    }

    public static class PreInstallAv
    {
        // ---- request 152: the Details page tick box (default off). On: the installer runs with -TrustRootCa.
        public static bool TrustRootCa = false;

        public const string TrustText = "This PC opens the Orbit &dashboard";
        public const string TrustHelp = "Only for PCs of people who use the Orbit dashboard (staff, admins): adds the Orbit certificate so the dashboard and remote view open without warnings.";

        public static string InstallerArgs() { return TrustRootCa ? " -TrustRootCa" : ""; }

        public static string TrustSummary() { return "This PC opens the Orbit dashboard: " + (TrustRootCa ? "yes (the Orbit certificate is added)" : "no"); }

        // /trust-root-ca=yes|no (also on/off, true/false, 1/0).
        public static bool ApplyTrustOption(string value, out string error)
        {
            error = null;
            string v = (value ?? "").Trim().ToLowerInvariant();
            if (v == "yes" || v == "on" || v == "true" || v == "1") { TrustRootCa = true; return true; }
            if (v == "no" || v == "off" || v == "false" || v == "0") { TrustRootCa = false; return true; }
            error = "/trust-root-ca must be yes or no, not '" + value + "'";
            return false;
        }

        // ---- the folders the person adds to the antivirus' trusted list
        public static readonly string[] Folders =
        {
            @"C:\Program Files\Orbit", @"C:\ProgramData\Orbit", @"C:\Program Files\Zabbix Agent 2", @"C:\Program Files\Mesh Agent"
        };

        public static string WarningText(string avName)
        {
            return avName + " is on this PC. It's not confirmed that Orbit will install or work as intended: it may block the install, updates, " +
                   "self-repair, monitoring, remote control and the blocks. Add Orbit to its trusted list first:";
        }

        // ---- the catalogue (short copy of the server's; "other" last)
        public static readonly List<PreAvGuide> Guides = new List<PreAvGuide>
        {
            new PreAvGuide { Id = "norton", Name = "Norton", Patterns = new[] { "norton", "symantec" }, Steps = new[] {
                "Open Norton, click Settings, then Antivirus.", "Open the Scans and Risks tab.",
                "Next to Exclusions / Low Risks, click Configure, then Add Folders.",
                "Add each folder below, for both Scan Exclusions and Auto-Protect Exclusions.", "Click Apply, then Close." } },
            new PreAvGuide { Id = "360", Name = "360 Total Security", Patterns = new[] { "360", "qihoo" }, Steps = new[] {
                "Open 360 Total Security, click the menu (three lines) at the top right, then Settings.",
                "Open Whitelist (it can also be called Trust list or Exclusions).",
                "Click Add folder and add each folder below, one by one.",
                "In Settings, find Real-time protection and Active Defense: add the same folders there if it asks.",
                "If it shows a Sandbox or Quarantine list, restore anything from Orbit and choose Trust.",
                "Close the window. Do not turn the antivirus off; the trusted list is enough." } },
            new PreAvGuide { Id = "quickheal", Name = "Quick Heal", Patterns = new[] { "quick heal", "quickheal" }, Steps = new[] {
                "Open Quick Heal and click Settings at the top.",
                "Go to Internet and Network, or Files and Folders (depends on the version), then Exclusions.",
                "Click Add under Files and Folders exclusions.",
                "Add each folder below and exclude it from Real-time scan and Behaviour detection.",
                "Add the same folders to Behaviour Detection / Ransomware protection exclusions if it has them.", "Click Save." } },
            new PreAvGuide { Id = "seqrite", Name = "Seqrite", Patterns = new[] { "seqrite" }, Steps = new[] {
                "Open Seqrite. If the PC is managed by the Seqrite console, ask its admin to add the folders there instead.",
                "Click Settings, then Exclusions (it can be under File and folders).",
                "Click Add and add each folder below.", "Choose all scan types (real-time, behaviour, ransomware) if it asks.", "Click Save." } },
            new PreAvGuide { Id = "k7", Name = "K7 Total Security", Patterns = new[] { "k7" }, Steps = new[] {
                "Open K7 Total Security and click Settings.", "Open Virus Protection, then Real-time Protection and Exclusions.",
                "Click Add and add each folder below.", "In Advanced Settings, trust the same folders in the Firewall or Behaviour section if you see one.",
                "Click Save or OK." } },
            new PreAvGuide { Id = "kaspersky", Name = "Kaspersky", Patterns = new[] { "kaspersky" }, Steps = new[] {
                "Open Kaspersky and click the gear (Settings) at the bottom left.",
                "Click Security Settings or Threats and Exclusions, then Manage exclusions.",
                "Click Add and add each folder below.", "Open Specify trusted applications and add Orbit's programs if it asks for programs.", "Click Save." } },
            new PreAvGuide { Id = "eset", Name = "ESET", Patterns = new[] { "eset", "nod32" }, Steps = new[] {
                "Open ESET and press F5 (or click Setup, then Advanced setup).", "Open Detection engine, then Exclusions.",
                "Click Edit next to Performance exclusions, then Add.", "Add each folder below.", "Click OK, then OK again." } },
            new PreAvGuide { Id = "avast", Name = "Avast / AVG", Patterns = new[] { "avast", "avg" }, Steps = new[] {
                "Open Avast (or AVG) and click Menu, then Settings.", "Open General, then Exceptions.",
                "Click Add exception and add each folder below.", "Also check Protection, Core Shields for an Exceptions option (names vary).",
                "Close the window." } },
            new PreAvGuide { Id = "mcafee", Name = "McAfee", Patterns = new[] { "mcafee" }, Steps = new[] {
                "Open McAfee and click My Protection, then Real-Time Scanning.", "Click Excluded Files (it can be called Exclusions).",
                "Click Add file or Add folder and add each folder below.", "Do not turn protection off for good.", "Close the window." } },
            new PreAvGuide { Id = "bitdefender", Name = "Bitdefender", Patterns = new[] { "bitdefender" }, Steps = new[] {
                "Open Bitdefender and click Protection on the left.", "Under Antivirus, click Settings, then Manage exceptions.",
                "Click Add an exception and add each folder below.", "Exclude it from the on-access scan and Advanced Threat Defense if it asks.", "Click Save." } },
            new PreAvGuide { Id = "trend", Name = "Trend Micro", Patterns = new[] { "trend micro", "trendmicro", "titanium" }, Steps = new[] {
                "Open Trend Micro and click Settings (the gear).", "Open Exception List (under Computer / Files or Scan settings).",
                "Click Add and add each folder below.", "Click OK or Save." } },
            new PreAvGuide { Id = "sophos", Name = "Sophos", Patterns = new[] { "sophos" }, Steps = new[] {
                "Open Sophos Endpoint. If the PC is managed from Sophos Central, ask its admin to add the exclusions there.",
                "In Sophos Central: Endpoint Protection, Policies, Threat Protection, Exclusions.",
                "Add each folder below as a Windows file or folder exclusion.", "Save the policy and wait a few minutes for the PC to get it." } },
            new PreAvGuide { Id = "other", Name = "Another antivirus", Patterns = new string[0], Steps = new[] {
                "Open the antivirus and find its Settings, then Exclusions, Exceptions, Whitelist or Trusted list.",
                "Add each folder below as a trusted folder (with its subfolders).",
                "If it has a Real-time, Behaviour or Ransomware page with its own list, add the folders there too.",
                "If it asks for programs instead of folders, add OrbitMonitor.exe, zabbix_agent2.exe and MeshAgent.exe.",
                "Save, and restore anything it already quarantined from Orbit folders." } }
        };

        public static PreAvGuide Other { get { return Guides[Guides.Count - 1]; } }

        public static PreAvGuide GuideFor(string name)
        {
            string n = (name ?? "").ToLowerInvariant();
            foreach (var g in Guides)
                foreach (var p in g.Patterns)
                    if (n.Contains(p)) return g;
            return Other;
        }

        public static string StepsText(PreAvGuide g)
        {
            var sb = new StringBuilder();
            for (int i = 0; i < g.Steps.Length; i++) sb.Append(i + 1).Append(".  ").Append(g.Steps[i]).Append(i < g.Steps.Length - 1 ? "\n" : "");
            return sb.ToString();
        }

        // ---- detection
        public static bool IsDefender(string name)
        {
            string n = (name ?? "").ToLowerInvariant();
            return n.Contains("windows defender") || n.Contains("microsoft defender") || n.Contains("windows security");
        }

        // Windows Security Center productState: bits 12-15 = 1 means the product is on.
        public static bool IsOn(uint state) { return ((state >> 12) & 0xF) == 1; }

        // Antivirus programs other than Windows Defender that are on, from root\SecurityCenter2 (workstations only; a
        // server has none: empty). Never throws.
        public static List<string> DetectOthers(SetupLog log)
        {
            var list = new List<string>();
            try
            {
                using (var s = new ManagementObjectSearcher(@"root\SecurityCenter2", "SELECT displayName, productState FROM AntiVirusProduct"))
                using (var res = s.Get())
                    foreach (ManagementBaseObject o in res)
                    {
                        string name = Convert.ToString(o["displayName"]);
                        uint state = 0;
                        try { state = Convert.ToUInt32(o["productState"]); } catch (Exception) { }
                        if (string.IsNullOrWhiteSpace(name) || IsDefender(name) || !IsOn(state)) continue;
                        if (!list.Contains(name.Trim())) list.Add(name.Trim());
                    }
            }
            catch (Exception e)
            {
                if (log != null) log.Info("Antivirus check: Windows Security Center not readable (" + e.Message + ")");
            }
            return list;
        }

        // ---- the test write: create the folder if needed, write a small file, rename it, delete it, and remove the
        // folder again when it was ours and is empty. True = the antivirus (or a permission) did not stop it.
        public static bool TestWrite(string dir, out string error)
        {
            error = null;
            bool created = false;
            string a = null, b = null;
            try
            {
                if (!Directory.Exists(dir)) { Directory.CreateDirectory(dir); created = true; }
                string id = Guid.NewGuid().ToString("N").Substring(0, 8);
                a = Path.Combine(dir, ".orbit-write-test-" + id + ".tmp");
                b = Path.Combine(dir, ".orbit-write-test-" + id + ".done");
                File.WriteAllText(a, "Orbit Setup write test");
                File.Move(a, b);
                if (!File.Exists(b)) { error = "the test file disappeared after the rename"; return false; }
                return true;
            }
            catch (Exception e)
            {
                error = e.Message;
                return false;
            }
            finally
            {
                try { if (a != null && File.Exists(a)) File.Delete(a); } catch (Exception) { }
                try { if (b != null && File.Exists(b)) File.Delete(b); } catch (Exception) { }
                try { if (created && Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any()) Directory.Delete(dir); } catch (Exception) { }
            }
        }

        public static string TestLine(string avName, bool ok, string error)
        {
            return "Antivirus check: " + avName + "; test write in " + OrbitPaths.ProgramDir + ": " + (ok ? "allowed" : "DENIED (" + error + ")");
        }

        // /quiet: nothing to show; the log records the antivirus and the test.
        public static void LogQuiet(SetupLog log)
        {
            var others = DetectOthers(log);
            if (others.Count == 0) { log.Info("Antivirus check: no antivirus other than Windows Defender is on"); return; }
            string err;
            bool ok = TestWrite(OrbitPaths.ProgramDir, out err);
            log.Info(TestLine(string.Join(", ", others.ToArray()), ok, err) + (ok ? "" : ". /quiet goes on with the install"));
        }

        // /selftest checks (the test write uses a temp folder, never Program Files).
        public static List<Tuple<string, bool, string>> SelfChecks()
        {
            var c = new List<Tuple<string, bool, string>>();
            Action<string, bool, string> add = (n, ok, d) => c.Add(Tuple.Create("pre-install antivirus: " + n, ok, d));
            bool keep = TrustRootCa;
            string root = Path.Combine(Path.GetTempPath(), "orbit-preav-" + Guid.NewGuid().ToString("N").Substring(0, 8));
            try
            {
                string[][] names =
                {
                    new[] { "360 Total Security", "360" }, new[] { "Norton 360", "norton" }, new[] { "Quick Heal Total Security", "quickheal" },
                    new[] { "Seqrite Endpoint Security", "seqrite" }, new[] { "K7 Total Security", "k7" }, new[] { "Kaspersky Standard", "kaspersky" },
                    new[] { "ESET NOD32 Antivirus", "eset" }, new[] { "Avast Free Antivirus", "avast" }, new[] { "AVG AntiVirus Free", "avast" },
                    new[] { "McAfee Total Protection", "mcafee" }, new[] { "Bitdefender Total Security", "bitdefender" }, new[] { "Trend Micro Maximum Security", "trend" },
                    new[] { "Sophos Endpoint", "sophos" }, new[] { "Some Unknown AV", "other" }, new[] { "", "other" }
                };
                string wrong = string.Join(", ", names.Where(x => GuideFor(x[0]).Id != x[1]).Select(x => x[0] + "=" + GuideFor(x[0]).Id).ToArray());
                add("product names matched (Norton 360 is not 360 Total Security)", wrong.Length == 0, wrong);
                add("every product has 4 to 6 short steps, the generic ones too", Guides.All(g => g.Steps.Length >= 4 && g.Steps.Length <= 6 && g.Steps.All(s => s.Length > 10 && s.Length <= 130)), null);
                add("the four folders are Orbit, Orbit data, Zabbix Agent 2 and Mesh Agent", Folders.Length == 4 && Folders[0].EndsWith(@"\Orbit") && Folders[3].EndsWith(@"\Mesh Agent"), null);
                add("Windows Defender is not 'another' antivirus", IsDefender("Windows Defender") && IsDefender("Microsoft Defender Antivirus") && !IsDefender("360 Total Security"), null);
                add("productState: on = bits 12-15 equal 1", IsOn(0x1000) && IsOn(0x11000) && !IsOn(0x0) && !IsOn(0x2000) && !IsOn(0x1000 | 0x2000 << 1), null);
                add("warning names the antivirus and what may break", WarningText("360 Total Security").StartsWith("360 Total Security is on this PC. It's not confirmed") && WarningText("X").Contains("remote control"), null);

                string err;
                string dir = Path.Combine(root, "Orbit");
                bool made = TestWrite(dir, out err);
                add("test write: passes in a new folder, leaves nothing behind (the folder it made is removed)", made && !Directory.Exists(dir), err);
                Directory.CreateDirectory(dir);
                File.WriteAllText(Path.Combine(dir, "keep.txt"), "x");
                bool kept = TestWrite(dir, out err);
                add("test write: an existing folder and its files stay, the test file is gone", kept && Directory.Exists(dir) && Directory.GetFiles(dir).Length == 1, err);
                string bad = Path.Combine(root, "keep.txt");
                File.WriteAllText(bad, "a file where the folder should be");
                bool denied = TestWrite(Path.Combine(bad, "Orbit"), out err);
                add("test write: a folder that can't be written gives false with the reason", !denied && !string.IsNullOrEmpty(err), err);
                add("test line says denied", TestLine("360", false, "Access is denied").Contains("DENIED") && TestLine("360", true, null).Contains("allowed"), null);

                TrustRootCa = false;
                add("tick box off: the installer gets nothing extra", InstallerArgs() == "" && TrustSummary().EndsWith("no"), InstallerArgs());
                TrustRootCa = true;
                add("tick box on: the installer gets -TrustRootCa", InstallerArgs() == " -TrustRootCa" && TrustSummary().Contains("yes"), InstallerArgs());
                string e2;
                bool yes = ApplyTrustOption("yes", out e2), no = ApplyTrustOption(" No ", out e2), badOpt = ApplyTrustOption("maybe", out e2);
                add("/trust-root-ca: yes / no only", yes && no && !badOpt && e2 != null && !TrustRootCa, e2);
            }
            catch (Exception e) { add("checks ran to the end", false, e.ToString()); }
            finally
            {
                TrustRootCa = keep;
                try { if (Directory.Exists(root)) Directory.Delete(root, true); } catch (Exception) { }
            }
            return c;
        }
    }

    // The page body (SetupForm adds it as Page.PreAv).
    public sealed class PreAvPanel : TableLayoutPanel
    {
        readonly Label intro, steps, status;
        readonly ComboBox productBox;
        readonly TextBox folders;
        public readonly Button CopyButton, CheckButton;
        public string AvName = "";
        public PreAvGuide Current { get { return productBox.SelectedItem as PreAvGuide; } }

        public PreAvPanel(Func<int, int> S, int width, Font title, Font body, Font small, Font mono, Color text, Color muted, Color soft, Color crit)
        {
            Dock = DockStyle.Fill;
            ColumnCount = 1;
            BackColor = SystemColors.Window;
            Margin = new Padding(0);
            ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            Controls.Add(new Label { Text = "Antivirus found on this PC", Font = title, ForeColor = text, AutoSize = true, UseMnemonic = false, Margin = new Padding(0, 0, 0, S(8)) });
            intro = new Label { Font = body, ForeColor = text, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(width, 0), Margin = new Padding(0, 0, 0, S(6)) };
            Controls.Add(intro);
            var pick = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = new Padding(0, 0, 0, S(4)) };
            pick.Controls.Add(new Label { Text = "A&ntivirus:", Font = body, AutoSize = true, Margin = new Padding(0, S(6), S(8), 0) });
            productBox = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Font = body, Width = S(330), AccessibleName = "Antivirus" };
            productBox.SelectedIndexChanged += delegate { ShowSteps(); };
            pick.Controls.Add(productBox);
            Controls.Add(pick);
            steps = new Label { Font = body, ForeColor = text, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(width, 0), Margin = new Padding(0, 0, 0, S(6)) };
            Controls.Add(steps);
            var row = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = new Padding(0, 0, 0, S(4)) };
            folders = new TextBox
            {
                Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Font = mono, BackColor = soft, ForeColor = text, WordWrap = false,
                Text = string.Join("\r\n", PreInstallAv.Folders), Width = width - S(200), Height = S(66), AccessibleName = "Folders to add", Margin = new Padding(0, 0, S(10), 0)
            };
            CopyButton = new Button { Text = "&Copy the folders", Font = body, Size = new Size(S(186), S(36)), UseVisualStyleBackColor = true };
            CopyButton.Click += delegate
            {
                try { Clipboard.SetText(folders.Text); CopyButton.Text = "Copied"; } catch (Exception) { folders.Focus(); folders.SelectAll(); }
            };
            row.Controls.Add(folders);
            row.Controls.Add(CopyButton);
            Controls.Add(row);
            var test = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = new Padding(0, S(2), 0, 0) };
            status = new Label { Font = new Font(body, FontStyle.Bold), ForeColor = text, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(width - S(190), 0), Margin = new Padding(0, S(8), S(12), 0) };
            CheckButton = new Button { Text = "Check &again", Font = body, Size = new Size(S(150), S(36)), UseVisualStyleBackColor = true };
            test.Controls.Add(CheckButton);
            test.Controls.Add(status);
            Controls.Add(test);
            _crit = crit; _text = text;
        }

        readonly Color _crit, _text;

        public void Fill(List<string> others)
        {
            AvName = string.Join(", ", others.ToArray());
            intro.Text = PreInstallAv.WarningText(AvName);
            productBox.BeginUpdate();
            productBox.Items.Clear();
            var found = new List<PreAvGuide>();
            foreach (string n in others) { var g = PreInstallAv.GuideFor(n); if (!found.Contains(g)) found.Add(g); }
            foreach (var g in found) productBox.Items.Add(g);
            foreach (var g in PreInstallAv.Guides) if (!found.Contains(g)) productBox.Items.Add(g);
            productBox.EndUpdate();
            productBox.SelectedIndex = 0;
            CopyButton.Text = "&Copy the folders";
            ShowSteps();
        }

        void ShowSteps() { var g = Current ?? PreInstallAv.Other; steps.Text = PreInstallAv.StepsText(g); }

        public void SetStatus(string text, bool bad) { status.Text = text; status.ForeColor = bad ? _crit : _text; }
    }
}
