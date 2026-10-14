// Orbit Setup: "Allow PC Helper in your antivirus" (T11). After the install, when another antivirus is on, or Windows
// Security did not keep Orbit's folders on its allowed list (Tamper Protection, a policy), this page shows short steps
// for that antivirus, a picture of where to click, and the folders to allow with a "Copy the folder path" button.
// It never blocks the install: "I did it" or "Skip". Nothing here changes any antivirus setting: the person (or IT) does
// it in the antivirus itself. Install-Orbit.ps1 writes what happened to C:\ProgramData\Orbit\defender.json
// (collectors\OrbitDefender.ps1); that file is read here.
// The tick box "Add Orbit's folders to Windows Security's allowed list" (Permissions page, default on; /quiet:
// /defender-exclusion=no) decides whether the installer adds Windows Security exclusions (-NoDefenderExclusion when off).
// The folders shown are only the safe ones the installer allowed (defender.json "allowed"), never one it refused.
// Pictures: agent\setup\resources\antivirus\<id>.png, built in as "Orbit.Antivirus.<id>.png" only when the real
// screenshot is there (README.md there lists which one each must be); without one the page shows the steps alone.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Windows.Forms;
using Orbit.Shared;

namespace Orbit.Setup
{
    public sealed class AvProduct
    {
        public string Id, Name;
        public string[] Match;     // lower-case words of the product name in Windows Security Center
        public string[] Steps;
        public string Picture { get { return Id == "other" ? null : Id + ".png"; } }
        public override string ToString() { return Name; }
    }

    public sealed class AvOther
    {
        public string Name;
        public bool Enabled;
    }

    // C:\ProgramData\Orbit\defender.json as Install-Orbit.ps1 wrote it.
    public sealed class AvResult
    {
        public string Choice, Status, Reason;
        public List<string> Paths = new List<string>();      // every folder the installer looked at
        public List<string> Allowed = new List<string>();    // the safe ones (null in an older file: Paths minus Refused)
        public bool HasAllowed;
        public List<string> Refused = new List<string>();    // folders normal users can write into, or not Orbit's: never shown
        public List<string> Missing = new List<string>();
        public List<AvOther> Others = new List<AvOther>();
        public bool DefenderPresent;

        public static AvResult Parse(string text)
        {
            object j;
            try { j = Json.Parse(text); } catch (Exception) { return null; }
            if (Json.Obj(j) == null) return null;
            var r = new AvResult
            {
                Choice = Json.Str(j, "choice"),
                Status = Json.Str(j, "status"),
                Reason = Json.Str(j, "reason"),
                DefenderPresent = Json.Bool(Json.Obj(j, "defender"), "present")
            };
            foreach (object p in Json.List(j, "paths")) { var s = p as string; if (!string.IsNullOrWhiteSpace(s) && r.Paths.Count < 8) r.Paths.Add(s.Trim()); }
            r.HasAllowed = Json.Obj(j).ContainsKey("allowed");
            foreach (object p in Json.List(j, "allowed")) { var s = p as string; if (!string.IsNullOrWhiteSpace(s) && r.Allowed.Count < 8) r.Allowed.Add(s.Trim()); }
            foreach (object p in Json.List(j, "refused")) { var s = p as string; if (!string.IsNullOrWhiteSpace(s) && r.Refused.Count < 8) r.Refused.Add(s.Trim()); }
            foreach (object p in Json.List(j, "missing")) { var s = p as string; if (!string.IsNullOrWhiteSpace(s) && r.Missing.Count < 8) r.Missing.Add(s.Trim()); }
            foreach (object o in Json.List(j, "other_av"))
            {
                string name = Json.Str(o, "name");
                if (!string.IsNullOrWhiteSpace(name) && r.Others.Count < 6) r.Others.Add(new AvOther { Name = name.Trim(), Enabled = Json.Bool(o, "enabled") });
            }
            return r;
        }

        // null when the installer wrote nothing (an older package) or the file can't be read.
        public static AvResult Load(string path, SetupLog log)
        {
            try
            {
                if (!File.Exists(path) || new FileInfo(path).Length > 64 * 1024) return null;
                return Parse(File.ReadAllText(path, Encoding.UTF8));
            }
            catch (Exception e)
            {
                if (log != null) log.Warn("defender.json can't be read: " + e.Message);
                return null;
            }
        }
    }

    public static class AntivirusStep
    {
        // The tick box on the Permissions page (and /defender-exclusion= for /quiet). On: the installer adds Orbit's
        // folders to Windows Security's allowed list and checks them.
        public static bool AllowList = true;

        public static string StateFile { get { return Path.Combine(OrbitPaths.DataDir, "defender.json"); } }

        public static string InstallerArgs() { return AllowList ? "" : " -NoDefenderExclusion"; }

        // /defender-exclusion=yes|no (also on/off, true/false, 1/0). False with error when the value is none of them.
        public static bool ApplyOption(string value, out string error)
        {
            error = null;
            string v = (value ?? "").Trim().ToLowerInvariant();
            if (v == "yes" || v == "on" || v == "true" || v == "1") { AllowList = true; return true; }
            if (v == "no" || v == "off" || v == "false" || v == "0") { AllowList = false; return true; }
            error = "/defender-exclusion must be yes or no, not '" + value + "'";
            return false;
        }

        public const string OptionText = "Add Orbit's folders to &Windows Security's allowed list";
        public const string OptionHelp = "Orbit's program folder, its cache and update folders and its remote-help agent: only if no normal user can write there. The antivirus stays on.";

        public static readonly AvProduct Defender = new AvProduct
        {
            Id = "defender", Name = "Windows Security (Microsoft Defender)", Match = new[] { "windows defender", "microsoft defender", "windows security" },
            Steps = new[]
            {
                "Open Windows Security (Start, type Windows Security).",
                "Virus & threat protection > Manage settings (under Virus & threat protection settings).",
                "Scroll to Exclusions > Add or remove exclusions > Yes.",
                "Add an exclusion > Folder > paste the folder path > Select Folder. Repeat for each folder."
            }
        };

        public static readonly List<AvProduct> Products = new List<AvProduct>
        {
            Defender,
            new AvProduct
            {
                Id = "quickheal", Name = "Quick Heal / Seqrite", Match = new[] { "quick heal", "quickheal", "seqrite" },
                Steps = new[]
                {
                    "Open Quick Heal (its icon near the clock).",
                    "Files & Folders > Exclude Files & Folders > Add.",
                    "Paste the folder path, tick the scans it offers (virus scan, behavior detection), OK.",
                    "Save changes. Seqrite: IT adds the folders to the exclusions in the Seqrite console policy."
                }
            },
            new AvProduct
            {
                Id = "k7", Name = "K7", Match = new[] { "k7" },
                Steps = new[]
                {
                    "Open K7 (its icon near the clock) > Settings.",
                    "Antivirus and Antispyware > Scan Exclusions (Exclusion List).",
                    "Add > Folder > paste the folder path, include subfolders.",
                    "OK, then Apply. K7 Enterprise: IT adds it in the K7 console policy."
                }
            },
            new AvProduct
            {
                Id = "escan", Name = "eScan", Match = new[] { "escan" },
                Steps = new[]
                {
                    "Open eScan Protection Center.",
                    "File Anti-Virus > Settings > Exclude by folders/files.",
                    "Add > paste the folder path, include subfolders.",
                    "OK, then Apply. eScan Corporate: IT adds it in the eScan console policy."
                }
            },
            new AvProduct
            {
                Id = "kaspersky", Name = "Kaspersky", Match = new[] { "kaspersky" },
                Steps = new[]
                {
                    "Open Kaspersky > Settings (gear) > Security settings.",
                    "Threats and Exclusions > Manage exclusions > Add.",
                    "Browse or paste the folder path, keep all protection components ticked.",
                    "Add, then Save. Kaspersky Endpoint Security: IT adds it in the Trusted zone of the policy."
                }
            },
            new AvProduct
            {
                Id = "bitdefender", Name = "Bitdefender", Match = new[] { "bitdefender" },
                Steps = new[]
                {
                    "Open Bitdefender > Protection > Antivirus > Open > Settings.",
                    "Manage exceptions > + Add an exception.",
                    "Paste the folder path and switch on the protections it lists.",
                    "Save. GravityZone: IT adds it to the exclusions in the policy."
                }
            },
            new AvProduct
            {
                Id = "symantec", Name = "Symantec / Norton", Match = new[] { "symantec", "norton" },
                Steps = new[]
                {
                    "Norton: Settings > Antivirus > Scans and Risks.",
                    "Items to Exclude from Scans > Configure > Add folders.",
                    "Paste the folder path, include subfolders; repeat in Items to Exclude from Auto-Protect, SONAR.",
                    "Apply. Symantec Endpoint Protection: IT adds a folder exception in the SEP Manager policy."
                }
            },
            new AvProduct
            {
                Id = "other", Name = "Another antivirus", Match = new string[0],
                Steps = new[]
                {
                    "Open your antivirus and find Exclusions, Exceptions, Allowed list or Trusted.",
                    "Add each folder below (with its subfolders). Add folders only, never powershell.exe.",
                    "If it already put an Orbit file in quarantine, restore it and mark it as allowed.",
                    "Save. A managed antivirus: ask IT to add the folders in its console policy."
                }
            }
        };

        public static AvProduct Other { get { return Products[Products.Count - 1]; } }

        public static AvProduct ProductFor(string name)
        {
            string n = (name ?? "").ToLowerInvariant();
            foreach (var p in Products)
                foreach (var m in p.Match)
                    if (n.Contains(m)) return p;
            return Other;
        }

        // The page is shown when a person has something to do: another antivirus is on, or Windows Security did not
        // keep Orbit's folders (blocked / not added / can't be checked). Not when the admin switched the allow list off
        // and no other antivirus runs.
        public static bool Needed(AvResult r)
        {
            if (r == null) return false;
            if (r.Others.Any(o => o.Enabled)) return true;
            return r.Status == "blocked" || r.Status == "no" || r.Status == "unknown";
        }

        // The products to show first: the antivirus programs found on this PC (on ones first), then Windows Security
        // when it did not keep Orbit's folders.
        public static List<AvProduct> Detected(AvResult r)
        {
            var list = new List<AvProduct>();
            if (r == null) return list;
            foreach (var o in r.Others.OrderBy(o => o.Enabled ? 0 : 1))
            {
                var p = ProductFor(o.Name);
                if (!list.Contains(p)) list.Add(p);
            }
            if ((r.Status == "blocked" || r.Status == "no" || r.Status == "unknown") && !list.Contains(Defender)) list.Add(Defender);
            return list;
        }

        public static string Intro(AvResult r, AvProduct p)
        {
            if (p == Defender)
            {
                if (r != null && r.Reason == "policy") return "Windows Security did not accept Orbit's folders: a policy controls its allowed list. Ask IT to add them in the policy, or add them here if it lets you:";
                if (r != null && r.Reason == "tamper_protection") return "Windows Security did not accept Orbit's folders (Tamper Protection). Add them by hand, so it never stops PC Helper by mistake:";
                return "Windows Security did not keep Orbit's folders on its allowed list. Add them by hand, so it never stops PC Helper by mistake:";
            }
            var found = r == null ? null : r.Others.FirstOrDefault(o => ProductFor(o.Name) == p);
            string who = found != null ? found.Name : (p == Other ? "Your antivirus" : p.Name);
            return who + " protects this PC. So that it never stops PC Helper (Orbit) by mistake, add Orbit's folders to its allowed list:";
        }

        public static string StepsText(AvProduct p)
        {
            var sb = new StringBuilder();
            for (int i = 0; i < p.Steps.Length; i++) sb.Append(i + 1).Append(".  ").Append(p.Steps[i]).Append(i < p.Steps.Length - 1 ? "\n" : "");
            return sb.ToString();
        }

        // The folders to allow: only the safe ones the installer allowed (defender.json "allowed"; an older file: its
        // folders minus the refused ones), never a folder it refused; without a file Orbit's fixed three (the MeshCentral
        // agent's folder only when the installer confirmed it is Orbit's).
        public static List<string> FoldersFor(AvResult r)
        {
            if (r != null && r.HasAllowed) return new List<string>(r.Allowed);
            if (r != null && r.Paths.Count > 0)
                return r.Paths.Where(p => !r.Refused.Any(x => string.Equals(x, p, StringComparison.OrdinalIgnoreCase))).ToList();
            return new List<string> { OrbitPaths.ProgramDir, Path.Combine(OrbitPaths.DataDir, "cache"), Path.Combine(OrbitPaths.DataDir, "update") };
        }

        public static string ResourceName(AvProduct p) { return p.Picture == null ? null : "Orbit.Antivirus." + p.Picture; }

        // The pictures built into this program (only real screenshots are: the build takes what is in resources\antivirus).
        public static string[] BuiltInPictures()
        {
            return Assembly.GetExecutingAssembly().GetManifestResourceNames().Where(n => n.StartsWith("Orbit.Antivirus.", StringComparison.Ordinal)).ToArray();
        }

        // The picture built into this program; null when there is none (the page then shows the steps alone).
        public static Image Picture(AvProduct p)
        {
            string name = ResourceName(p);
            if (name == null) return null;
            try
            {
                using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream(name))
                {
                    if (s == null) return null;
                    using (var tmp = Image.FromStream(s)) return new Bitmap(tmp);
                }
            }
            catch (Exception) { return null; }
        }

        // Sample results for /selftest /render (one page per product).
        public static List<Tuple<string, AvResult>> Samples()
        {
            var list = new List<Tuple<string, AvResult>>();
            foreach (var p in Products)
            {
                const string folders = "\"paths\":[\"C:\\\\Program Files\\\\Orbit\",\"C:\\\\ProgramData\\\\Orbit\\\\cache\",\"C:\\\\ProgramData\\\\Orbit\\\\update\",\"C:\\\\Program Files\\\\Mesh Agent\"]," +
                    "\"allowed\":[\"C:\\\\Program Files\\\\Orbit\",\"C:\\\\ProgramData\\\\Orbit\\\\cache\",\"C:\\\\ProgramData\\\\Orbit\\\\update\",\"C:\\\\Program Files\\\\Mesh Agent\"],\"refused\":[],";
                string json = p == Defender
                    ? "{\"choice\":\"on\",\"status\":\"blocked\",\"reason\":\"tamper_protection\"," + folders + "\"defender\":{\"present\":true},\"other_av\":[]}"
                    : "{\"choice\":\"on\",\"status\":\"no_defender\"," + folders + "\"defender\":{\"present\":false},\"other_av\":[{\"name\":\"" +
                      (p == Other ? "Avast Free Antivirus" : p.Name.Split('/')[0].Trim() + " Total Security") + "\",\"enabled\":true}]}";
                list.Add(Tuple.Create(p.Id, AvResult.Parse(json)));
            }
            return list;
        }

        // /selftest: everything that needs no window.
        public static List<Tuple<string, bool, string>> SelfChecks()
        {
            var c = new List<Tuple<string, bool, string>>();
            Action<string, bool, string> add = (n, ok, d) => c.Add(Tuple.Create("antivirus: " + n, ok, d));
            bool keep = AllowList;
            try
            {
                var blocked = AvResult.Parse("{\"choice\":\"on\",\"status\":\"blocked\",\"reason\":\"policy\",\"paths\":[\"C:\\\\Program Files\\\\Orbit\"],\"missing\":[\"C:\\\\Program Files\\\\Orbit\"],\"defender\":{\"present\":true},\"other_av\":[{\"name\":\"Quick Heal Total Security\",\"enabled\":true},{\"name\":\"K7 Total Security\",\"enabled\":false}]}");
                add("defender.json read (status, reason, folders, other antivirus)", blocked != null && blocked.Status == "blocked" && blocked.Reason == "policy" && blocked.Paths.Count == 1 &&
                    blocked.Missing.Count == 1 && blocked.Others.Count == 2 && blocked.Others[0].Enabled && blocked.DefenderPresent, null);
                add("page shown: another antivirus is on, or Windows Security refused", Needed(blocked) &&
                    Needed(AvResult.Parse("{\"status\":\"yes\",\"other_av\":[{\"name\":\"eScan\",\"enabled\":true}]}")) &&
                    Needed(AvResult.Parse("{\"status\":\"no\",\"other_av\":[]}")), null);
                add("page not shown: Orbit allowed and no other antivirus; switched off; nothing written",
                    !Needed(AvResult.Parse("{\"status\":\"yes\",\"other_av\":[]}")) && !Needed(AvResult.Parse("{\"status\":\"off\",\"choice\":\"off\"}")) &&
                    !Needed(AvResult.Parse("{\"status\":\"yes\",\"other_av\":[{\"name\":\"Kaspersky\",\"enabled\":false}]}")) && !Needed(null), null);
                var det = Detected(blocked);
                add("products found first: the one that is on, then the other, then Windows Security", det.Count == 3 && det[0].Id == "quickheal" && det[1].Id == "k7" && det[2] == Defender,
                    string.Join(",", det.Select(p => p.Id).ToArray()));
                string[][] names =
                {
                    new[] { "Seqrite Endpoint Security", "quickheal" }, new[] { "Quick Heal Total Security", "quickheal" }, new[] { "K7 Total Security", "k7" },
                    new[] { "eScan Internet Security Suite", "escan" }, new[] { "Kaspersky Standard", "kaspersky" }, new[] { "Bitdefender Total Security", "bitdefender" },
                    new[] { "Norton 360", "symantec" }, new[] { "Symantec Endpoint Protection", "symantec" }, new[] { "Windows Defender", "defender" },
                    new[] { "Avast Free Antivirus", "other" }, new[] { "", "other" }
                };
                string wrong = string.Join(", ", names.Where(x => ProductFor(x[0]).Id != x[1]).Select(x => x[0] + "=" + ProductFor(x[0]).Id).ToArray());
                add("product names matched (Quick Heal / Seqrite, K7, eScan, Kaspersky, Bitdefender, Symantec / Norton, else generic)", wrong.Length == 0, wrong);
                add("every product has four short steps", Products.All(p => p.Steps.Length == 4 && p.Steps.All(s => s.Length > 10 && s.Length <= 110)), null);
                add("the generic steps never suggest excluding powershell.exe", Other.Steps.Any(s => s.Contains("never powershell.exe")), null);
                var pics = BuiltInPictures();
                var known = Products.Where(p => p.Picture != null).Select(p => ResourceName(p)).ToArray();
                var badPic = pics.Where(n => !known.Contains(n) || Picture(Products.First(p => ResourceName(p) == n)) == null).ToArray();
                add("pictures are optional (steps alone until real screenshots exist); every one built in is a known product's and loads",
                    badPic.Length == 0, pics.Length + " built in" + (badPic.Length > 0 ? "; bad: " + string.Join(",", badPic) : ""));
                var old = AvResult.Parse("{\"status\":\"no\",\"paths\":[\"C:\\\\A\",\"C:\\\\B\",\"C:\\\\C\"],\"refused\":[\"c:\\\\b\"]}");
                var cur = AvResult.Parse("{\"status\":\"yes\",\"paths\":[\"C:\\\\A\",\"C:\\\\B\"],\"allowed\":[\"C:\\\\A\"],\"refused\":[\"C:\\\\B\"]}");
                var none = AvResult.Parse("{\"status\":\"no\",\"paths\":[\"C:\\\\B\"],\"allowed\":[],\"refused\":[\"C:\\\\B\"]}");
                add("folders shown: only the safe ones the installer allowed, never a refused one; without a file Orbit's fixed three",
                    FoldersFor(cur).SequenceEqual(new[] { @"C:\A" }) && FoldersFor(old).SequenceEqual(new[] { @"C:\A", @"C:\C" }) && FoldersFor(none).Count == 0 &&
                    FoldersFor(blocked).SequenceEqual(new[] { @"C:\Program Files\Orbit" }) && FoldersFor(null).Count == 3, string.Join("|", FoldersFor(old).ToArray()));
                AllowList = true;
                add("installer: nothing extra while the tick box is on", InstallerArgs() == "", InstallerArgs());
                string err;
                bool okNo = ApplyOption("no", out err);
                add("installer: /defender-exclusion=no adds -NoDefenderExclusion", okNo && InstallerArgs() == " -NoDefenderExclusion", InstallerArgs());
                bool okYes = ApplyOption(" YES ", out err);
                bool bad = ApplyOption("maybe", out err);
                add("/defender-exclusion: yes / no only", okYes && AllowList && !bad && err != null, err);
                add("defender.json: not JSON or a list is ignored", AvResult.Parse("<html>") == null && AvResult.Parse("[1]") == null, null);
                add("intro names the product found on the PC", Intro(blocked, det[0]).StartsWith("Quick Heal Total Security protects this PC", StringComparison.Ordinal) &&
                    Intro(blocked, Defender).Contains("policy"), Intro(blocked, det[0]));
            }
            catch (Exception e) { add("checks ran to the end", false, e.ToString()); }
            finally { AllowList = keep; }
            return c;
        }
    }

    // The page body (SetupForm adds it to its "Antivirus" page).
    public sealed class AntivirusPanel : TableLayoutPanel
    {
        readonly Func<int, int> S;
        readonly Label intro, steps;
        readonly ComboBox productBox;
        readonly PictureBox picture;
        readonly TableLayoutPanel mid;
        readonly Panel frame;
        readonly int width;
        readonly TextBox folders;
        public readonly Button CopyButton;
        AvResult result;
        public AvProduct Current { get { return productBox.SelectedItem as AvProduct; } }

        public AntivirusPanel(Func<int, int> scale, int width, Font title, Font body, Font small, Font mono, Color text, Color muted, Color soft)
        {
            S = scale;
            this.width = width;
            Dock = DockStyle.Fill;
            ColumnCount = 1;
            BackColor = SystemColors.Window;
            Margin = new Padding(0);
            ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            Controls.Add(new Label { Text = "Allow PC Helper in your antivirus", Font = title, ForeColor = text, AutoSize = true, UseMnemonic = false, Margin = new Padding(0, 0, 0, S(8)) });
            intro = new Label { Font = body, ForeColor = text, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(width, 0), Margin = new Padding(0, 0, 0, S(8)) };
            Controls.Add(intro);

            var pick = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = new Padding(0, 0, 0, S(6)) };
            pick.Controls.Add(new Label { Text = "A&ntivirus:", Font = body, AutoSize = true, Margin = new Padding(0, S(6), S(8), 0) });
            productBox = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Font = body, Width = S(330), AccessibleName = "Antivirus" };
            productBox.SelectedIndexChanged += delegate { ShowProduct(); };
            pick.Controls.Add(productBox);
            Controls.Add(pick);

            // Steps, and the picture beside them when this antivirus has one (else the steps take the whole width).
            mid = new TableLayoutPanel { ColumnCount = 2, AutoSize = true, Margin = new Padding(0, 0, 0, S(6)) };
            mid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, width - S(312)));
            mid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, S(306)));
            steps = new Label { Font = body, ForeColor = text, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(width - S(326), 0), Margin = new Padding(0, 0, S(12), 0) };
            frame = new Panel { Size = new Size(S(300), S(186)), BackColor = soft, Margin = new Padding(0) };
            picture = new PictureBox { Dock = DockStyle.Fill, SizeMode = PictureBoxSizeMode.Zoom, BorderStyle = BorderStyle.FixedSingle, AccessibleName = "Where to click" };
            frame.Controls.Add(picture);
            mid.Controls.Add(steps);
            mid.Controls.Add(frame);
            Controls.Add(mid);

            Controls.Add(new Label { Text = "Folders to allow (with their subfolders):", Font = body, ForeColor = text, AutoSize = true, UseMnemonic = false, Margin = new Padding(0, 0, 0, S(3)) });
            var row = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = new Padding(0, 0, 0, S(6)) };
            folders = new TextBox
            {
                Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Font = mono, BackColor = soft, ForeColor = text, WordWrap = false,
                Width = width - S(200), Height = S(62), AccessibleName = "Folders to allow", Margin = new Padding(0, 0, S(10), 0)
            };
            CopyButton = new Button { Text = "&Copy the folder path", Font = body, Size = new Size(S(186), S(36)), UseVisualStyleBackColor = true };
            CopyButton.Click += delegate { CopyFolders(); };
            row.Controls.Add(folders);
            row.Controls.Add(CopyButton);
            Controls.Add(row);
            Controls.Add(new Label
            {
                Text = "This does not switch your antivirus off. Click \"I did it\" when done, or Skip to do it later: IT has the same steps.",
                Font = small, ForeColor = muted, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(width, 0), Margin = new Padding(0)
            });
        }

        // Fills the page for this install's result: the products found on this PC first (marked), then all others.
        public void ShowResult(AvResult r)
        {
            result = r;
            var found = AntivirusStep.Detected(r);
            productBox.BeginUpdate();
            productBox.Items.Clear();
            foreach (var p in found) productBox.Items.Add(p);
            foreach (var p in AntivirusStep.Products) if (!found.Contains(p)) productBox.Items.Add(p);
            productBox.EndUpdate();
            productBox.SelectedIndex = productBox.Items.Count > 0 ? 0 : -1;
            var list = AntivirusStep.FoldersFor(r);
            folders.Text = list.Count > 0 ? string.Join("\r\n", list.ToArray()) : "None of Orbit's folders is safe to allow on this PC. Ask IT.";
            CopyButton.Enabled = list.Count > 0;
            CopyButton.Text = "&Copy the folder path";
            ShowProduct();
        }

        void ShowProduct()
        {
            var p = Current ?? AntivirusStep.Other;
            intro.Text = AntivirusStep.Intro(result, p);
            steps.Text = AntivirusStep.StepsText(p);
            var old = picture.Image;
            picture.Image = AntivirusStep.Picture(p);
            if (old != null) old.Dispose();
            bool pic = picture.Image != null;
            frame.Visible = pic;
            mid.ColumnStyles[0].Width = pic ? width - S(312) : width;
            mid.ColumnStyles[1].Width = pic ? S(306) : 0;
            steps.MaximumSize = new Size(pic ? width - S(326) : width - S(12), 0);
        }

        void CopyFolders()
        {
            try { Clipboard.SetText(folders.Text); CopyButton.Text = "Copied"; }
            catch (Exception) { folders.Focus(); folders.SelectAll(); }
        }
    }
}
