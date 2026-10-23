// Orbit Setup: the window. Welcome -> Find Orbit -> Install code -> PC details -> Permissions -> Install -> Done.
// The install code page is skipped when IT switched install codes off (Admin > Install codes); then 5 steps.
// With /details only the PC details page (load and save through the PC's Orbit identity).
// Large clear text, keyboard friendly (Enter = Next, Esc = Cancel, Alt+letter on labels), plain English.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using Orbit.Shared;

namespace Orbit.Setup
{
    public sealed class SetupForm : Form
    {
        // Antivirus (T11, AntivirusPage.cs): only after an install that needs it; no step number, like Done.
        enum Page { Welcome, Find, Code, Details, Consent, Install, Antivirus, Done, PreAv }

        readonly SetupEngine engine;
        readonly SetupOptions opts;
        readonly bool detailsMode;
        public int ExitCode = ExitCodes.Failed;

        // state
        Page page;
        FindResult found;
        string code;
        bool noCode;                       // Orbit needs no install code: the code page is skipped
        bool formatting;                   // the code box is being re-written with its dashes
        SetupInfo info;
        SetupInfo detailsFor;              // the info the details page was filled from
        SetupEngine.AgentContext agentCtx;
        AgentDetails agentDetails;
        bool busy, installing, installedOk, cancelRequested;
        bool rendering;   // /selftest /render: pages are drawn into pictures, nothing runs

        // look
        readonly float scale;
        readonly bool hc = SystemInformation.HighContrast;
        readonly Font fBody, fTitle, fStrong, fMono, fCode, fSmall;
        Color cText, cMuted, cOk, cCrit, cLine, cSoft;

        // chrome
        Panel body;
        Label stepLabel, headTitle;
        Button backButton, nextButton, cancelButton, copyButton;
        readonly Dictionary<Page, Control> pages = new Dictionary<Page, Control>();
        int contentWidth;

        // page controls
        Label findStatus, findTries, findHelp, codeResult, detailsIntro, detailsError, consentTitle, consentError, installStep, installError, doneTitle, doneText, welcomeNote;
        FlowLayoutPanel findAddressRow;
        TextBox addressBox, codeBox, aliasBox, userBox, departmentBox, assetBox, notesBox, consentBox, nameBox, installLog;
        Label hostnameValue;
        ComboBox branchBox, roomBox;
        ComboBox categoryBox;                 // "Not set" + the server's PC categories; hidden when it sends none
        Control categoryLabel, categoryCell;
        bool categoriesShown, categoryRefused;   // categoryRefused: enroll said "invalid_category" (Back lets the person choose again)
        CheckBox agreeBox;
        CheckBox allowListBox;                // T11: "Add Orbit's folder to Windows Security's allowed list"
        PreAvPanel preAvPanel;                // requests 155/157: the antivirus page BEFORE the install
        CheckBox trustBox;                    // request 152: This PC opens the Orbit dashboard
        Label consentSummary;
        bool preAvDone, preAvTestOk;
        AntivirusPanel avPanel;               // T11: "Allow PC Helper in your antivirus"
        ProgressBar progress;
        Button retryFindButton;

        public SetupForm(SetupEngine engine, SetupOptions opts)
        {
            this.engine = engine;
            this.opts = opts;
            detailsMode = opts.Details;
            using (Graphics g = Graphics.FromHwnd(IntPtr.Zero)) scale = g.DpiX / 96f;

            fBody = new Font("Segoe UI", 10.5f);
            fSmall = new Font("Segoe UI", 9f);
            fStrong = new Font("Segoe UI Semibold", 10.5f);
            fTitle = new Font("Segoe UI Semibold", 15f);
            fMono = new Font("Consolas", 9f);
            fCode = new Font("Consolas", 18f, FontStyle.Bold);
            cText = hc ? SystemColors.WindowText : Color.FromArgb(0x0F, 0x17, 0x2A);
            cMuted = hc ? SystemColors.WindowText : Color.FromArgb(0x47, 0x55, 0x69);
            cOk = hc ? SystemColors.WindowText : Color.FromArgb(0x16, 0x65, 0x34);
            cCrit = hc ? SystemColors.WindowText : Color.FromArgb(0xB9, 0x1C, 0x1C);
            cLine = hc ? SystemColors.WindowFrame : Color.FromArgb(0xE2, 0xE6, 0xEC);
            cSoft = hc ? SystemColors.Window : Color.FromArgb(0xF6, 0xF7, 0xF9);

            Text = detailsMode ? "Orbit: change this PC's details" : "Orbit Setup";
            Font = fBody;
            AutoScaleMode = AutoScaleMode.None;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = SystemColors.Window;
            ForeColor = cText;
            ClientSize = new Size(S(780), S(630));   // 630: room for the Category row and two error lines on the details page
            KeyPreview = true;
            try
            {
                using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("Orbit.Icon.ico"))
                    if (s != null) Icon = new Icon(s);
            }
            catch (Exception) { }
            contentWidth = ClientSize.Width - S(64);

            BuildChrome();
            BuildWelcome();
            BuildFind();
            BuildCode();
            BuildDetails();
            BuildConsent();
            BuildInstall();
            BuildAntivirus();
            BuildPreAv();
            BuildDone();
        }

        int S(int v) { return (int)Math.Round(v * scale); }

        // ------------------------------------------------------------------ chrome
        void BuildChrome()
        {
            var header = new Panel { Dock = DockStyle.Top, Height = S(76), BackColor = SystemColors.Window };
            header.Paint += delegate(object s, PaintEventArgs e) { DrawMark(e.Graphics, new Rectangle(S(28), S(18), S(40), S(40)), true, hc); };
            headTitle = new Label { Text = detailsMode ? "Change this PC's details" : "Orbit Setup", Font = new Font("Segoe UI Semibold", 13f), AutoSize = true, Location = new Point(S(80), S(15)), ForeColor = cText };
            stepLabel = new Label { Text = "", Font = fSmall, AutoSize = true, Location = new Point(S(81), S(43)), ForeColor = cMuted };
            header.Controls.Add(headTitle);
            header.Controls.Add(stepLabel);
            var headLine = new Panel { Dock = DockStyle.Top, Height = Math.Max(1, S(1)), BackColor = cLine };

            var footer = new Panel { Dock = DockStyle.Bottom, Height = S(66), BackColor = hc ? SystemColors.Control : cSoft };
            var footLine = new Panel { Dock = DockStyle.Bottom, Height = Math.Max(1, S(1)), BackColor = cLine };
            backButton = NewButton("< &Back");
            nextButton = NewButton("&Next >");
            cancelButton = NewButton("Cancel");
            copyButton = NewButton("&Copy details");
            copyButton.Width = S(140);
            copyButton.Visible = false;
            cancelButton.Location = new Point(ClientSize.Width - S(28) - cancelButton.Width, S(15));
            nextButton.Location = new Point(cancelButton.Left - S(12) - nextButton.Width, S(15));
            backButton.Location = new Point(nextButton.Left - S(8) - backButton.Width, S(15));
            copyButton.Location = new Point(S(28), S(15));
            footer.Controls.AddRange(new Control[] { backButton, nextButton, cancelButton, copyButton });
            backButton.Click += delegate { GoBack(); };
            nextButton.Click += delegate { GoNext(); };
            cancelButton.Click += delegate { CancelClicked(); };
            copyButton.Click += delegate { CopyDetails(); };
            AcceptButton = nextButton;

            body = new Panel { Dock = DockStyle.Fill, Padding = new Padding(S(32), S(22), S(32), S(8)), BackColor = SystemColors.Window };
            Controls.Add(body);
            Controls.Add(headLine);
            Controls.Add(header);
            Controls.Add(footLine);
            Controls.Add(footer);
        }

        Button NewButton(string text)
        {
            return new Button { Text = text, Size = new Size(S(118), S(36)), Font = fBody, UseVisualStyleBackColor = true };
        }

        // The Orbit mark: a rounded square with a planet and its orbit ring (same as the dashboard's logo).
        public static void DrawMark(Graphics g, Rectangle r, bool on, bool highContrast)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float k = r.Width / 32f;
            Color fill = highContrast ? SystemColors.Highlight : (on ? Color.FromArgb(0x25, 0x63, 0xEB) : Color.FromArgb(0x7C, 0x8B, 0xA0));
            using (var path = new GraphicsPath())
            {
                float rad = 7 * k * 2;
                path.AddArc(r.X, r.Y, rad, rad, 180, 90);
                path.AddArc(r.Right - rad, r.Y, rad, rad, 270, 90);
                path.AddArc(r.Right - rad, r.Bottom - rad, rad, rad, 0, 90);
                path.AddArc(r.X, r.Bottom - rad, rad, rad, 90, 90);
                path.CloseFigure();
                using (var b = new SolidBrush(fill)) g.FillPath(b, path);
            }
            float cx = r.X + 16 * k, cy = r.Y + 16 * k;
            using (var w = new SolidBrush(Color.White)) g.FillEllipse(w, cx - 5 * k, cy - 5 * k, 10 * k, 10 * k);
            var state = g.Save();
            g.TranslateTransform(cx, cy);
            g.RotateTransform(-30);
            using (var p = new Pen(Color.White, 1.8f * k)) g.DrawEllipse(p, -11 * k, -5.5f * k, 22 * k, 11 * k);
            g.Restore(state);
        }

        // ------------------------------------------------------------------ page helpers
        TableLayoutPanel NewPage(Page p)
        {
            var t = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, Visible = false, BackColor = SystemColors.Window };
            t.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            pages[p] = t;
            body.Controls.Add(t);
            return t;
        }

        Label AddText(TableLayoutPanel p, string text, Font f, Color c, int after)
        {
            var l = new Label { Text = text, Font = f, ForeColor = c, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(contentWidth, 0), Margin = new Padding(0, 0, 0, S(after)) };
            p.Controls.Add(l);
            return l;
        }

        Label AddTitle(TableLayoutPanel p, string text) { return AddText(p, text, fTitle, cText, 12); }

        TextBox NewBox(int maxLen, string accessibleName)
        {
            return new TextBox { Font = fBody, MaxLength = maxLen, Width = S(400), AccessibleName = accessibleName, Margin = new Padding(0, S(3), 0, S(6)) };
        }

        // ------------------------------------------------------------------ pages
        void BuildWelcome()
        {
            var p = NewPage(Page.Welcome);
            AddTitle(p, "Welcome");
            AddText(p, "This installs Orbit, the office IT tool, on this PC.", new Font("Segoe UI Semibold", 12f), cText, 10);
            AddText(p, "With Orbit, the IT team can see that this PC is healthy and help you quickly, from their desk.", fBody, cText, 16);
            AddText(p, "You need:", fStrong, cText, 4);
            AddText(p, "\u2022  the install code from IT, if Orbit asks for one (it looks like K7P-4QX-M2)\n\u2022  this PC connected to the office network (cable or office Wi-Fi)\n\u2022  about 5 minutes", fBody, cText, 16);
            welcomeNote = AddText(p, "", fBody, cMuted, 0);
            string v = OrbitPaths.InstalledVersion();
            if (v != null) welcomeNote.Text = "Orbit " + v + " is already on this PC. Setup installs it again with the newest version and sends this PC's details.";
            else welcomeNote.Visible = false;
        }

        void BuildFind()
        {
            var p = NewPage(Page.Find);
            AddTitle(p, "Find the Orbit server");
            findStatus = AddText(p, "Looking for the Orbit server on the office network\u2026", new Font("Segoe UI Semibold", 11.5f), cText, 8);
            findTries = AddText(p, "", fSmall, cMuted, 12);
            findHelp = AddText(p, "", fBody, cText, 6);
            findHelp.Visible = false;
            findAddressRow = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = new Padding(0), Visible = false };
            var lbl = new Label { Text = "Orbit &address:", AutoSize = true, Margin = new Padding(0, S(7), S(8), 0), Font = fBody };
            addressBox = NewBox(200, "Orbit address");
            addressBox.Width = S(260);
            addressBox.Margin = new Padding(0, S(3), S(8), 0);
            if (!string.IsNullOrEmpty(opts.Server)) addressBox.Text = opts.Server;
            retryFindButton = NewButton("&Try again");
            retryFindButton.Width = S(120);
            retryFindButton.Margin = new Padding(0, S(1), 0, 0);
            retryFindButton.Click += delegate { RunFind(); };
            // Enter in the address box = Try again (Next is off until Orbit is found).
            addressBox.Enter += delegate { AcceptButton = retryFindButton; };
            addressBox.Leave += delegate { AcceptButton = nextButton; };
            findAddressRow.Controls.AddRange(new Control[] { lbl, addressBox, retryFindButton });
            p.Controls.Add(findAddressRow);
        }

        void BuildCode()
        {
            var p = NewPage(Page.Code);
            AddTitle(p, "Install code");
            AddText(p, "Type the &install code that IT gave you.", fBody, cText, 8).UseMnemonic = true;
            codeBox = new TextBox { Font = fCode, Width = S(330), MaxLength = InstallCode.TypedLength, CharacterCasing = CharacterCasing.Upper, AccessibleName = "Install code", Margin = new Padding(0, 0, 0, S(8)) };
            codeBox.TextChanged += delegate { FormatCodeBox(); if (codeResult != null) codeResult.Text = ""; };
            if (!string.IsNullOrEmpty(opts.Code)) codeBox.Text = opts.Code;
            p.Controls.Add(codeBox);
            AddText(p, "For example K7P-4QX-M2. Small or capital letters: both work, and the dashes come by themselves.", fSmall, cMuted, 14);
            codeResult = AddText(p, "", fBody, cText, 0);
        }

        void BuildDetails()
        {
            var p = NewPage(Page.Details);
            AddTitle(p, detailsMode ? "This PC's details" : "About this PC");
            detailsIntro = AddText(p, "Tell IT which PC this is. Fields with * are required. IT can change them later.", fBody, cText, 10);
            var grid = new TableLayoutPanel { ColumnCount = 2, AutoSize = true, Margin = new Padding(0, 0, 0, S(6)) };
            grid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, S(200)));
            grid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, S(460)));

            hostnameValue = new Label { Text = Environment.MachineName, Font = new Font("Consolas", 10.5f), AutoSize = true, Margin = new Padding(0, S(6), 0, S(8)) };
            aliasBox = NewBox(EnrollDetails.AliasMax, "Name in Orbit (alias), required");
            branchBox = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Width = S(400), Font = fBody, AccessibleName = "Branch, required", Margin = new Padding(0, S(3), 0, S(6)) };
            roomBox = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Width = S(400), Font = fBody, AccessibleName = "Room, required", Margin = new Padding(0, S(3), 0, S(6)) };
            userBox = NewBox(EnrollDetails.UserMax, "User's name, optional");
            departmentBox = NewBox(EnrollDetails.DepartmentMax, "Department, optional");
            assetBox = NewBox(EnrollDetails.AssetMax, "Asset tag, optional");
            notesBox = NewBox(EnrollDetails.NotesMax, "Notes, optional");
            notesBox.Multiline = true;
            notesBox.AcceptsReturn = true;
            notesBox.Height = S(58);
            notesBox.ScrollBars = ScrollBars.Vertical;
            branchBox.SelectedIndexChanged += delegate { FillRooms(null); };

            AddRow(grid, "Computer name", hostnameValue);
            AddRow(grid, "Name in Orbit (&alias) *", aliasBox);
            AddRow(grid, "&Branch *", branchBox);
            AddRow(grid, "&Room *", roomBox);
            AddRow(grid, "&User's name", userBox);
            AddRow(grid, "&Department", departmentBox);
            // The PC's category (optional): a short list next to its help text; the row stays hidden until the server
            // sends categories (an older server sends none).
            categoryBox = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Width = S(210), DropDownWidth = S(400), Font = fBody, AccessibleName = "Category, optional",
                                         AccessibleDescription = CategoryItem.Help, Margin = new Padding(0, S(3), S(12), S(6)) };
            var categoryHelp = new Label { Text = CategoryItem.Help, Font = fSmall, ForeColor = cMuted, AutoSize = true, UseMnemonic = false, MaximumSize = new Size(S(236), 0), Margin = new Padding(0, S(2), 0, 0) };
            var cell = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = new Padding(0) };
            cell.Controls.Add(categoryBox);
            cell.Controls.Add(categoryHelp);
            categoryCell = cell;
            categoryLabel = AddRow(grid, "Ca&tegory", cell);
            FillCategories(null, null);
            AddRow(grid, "A&sset tag", assetBox);
            AddRow(grid, "N&otes", notesBox);
            p.Controls.Add(grid);
            if (!detailsMode)
            {
                trustBox = new CheckBox { Text = PreInstallAv.TrustText, Checked = PreInstallAv.TrustRootCa, AutoSize = true, Font = fBody, Margin = new Padding(0, S(2), 0, 0) };
                trustBox.CheckedChanged += delegate { PreInstallAv.TrustRootCa = trustBox.Checked; };
                p.Controls.Add(trustBox);
                AddText(p, PreInstallAv.TrustHelp, fSmall, cMuted, 6).Margin = new Padding(S(18), 0, 0, S(6));
            }
            detailsError = AddText(p, "", fBody, cCrit, 0);
        }

        Label AddRow(TableLayoutPanel grid, string label, Control c)
        {
            var l = new Label { Text = label, AutoSize = true, Font = fBody, ForeColor = cText, Margin = new Padding(0, S(7), S(10), 0), UseMnemonic = true };
            grid.Controls.Add(l);
            grid.Controls.Add(c);
            return l;
        }

        void BuildConsent()
        {
            var p = NewPage(Page.Consent);
            consentTitle = AddTitle(p, "Permissions");
            AddText(p, "Please read this. The person who uses this PC agrees once; Orbit keeps who agreed and when.", fBody, cText, 8);
            consentBox = new TextBox
            {
                Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Font = fBody, BackColor = cSoft, ForeColor = cText,
                Width = contentWidth - S(4), Height = S(176), AccessibleName = "What IT can do on this PC", Margin = new Padding(0, 0, 0, S(10)), TabStop = true
            };
            p.Controls.Add(consentBox);
            var row = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = new Padding(0, 0, 0, S(4)) };
            row.Controls.Add(new Label { Text = "Your &name:", AutoSize = true, Font = fBody, Margin = new Padding(0, S(7), S(8), 0) });
            nameBox = NewBox(EnrollDetails.ConsentNameMax, "Your name");
            nameBox.Width = S(360);
            nameBox.TextChanged += delegate { UpdateButtons(); };
            row.Controls.Add(nameBox);
            p.Controls.Add(row);
            agreeBox = new CheckBox { Text = "I have read this and I &agree.", AutoSize = true, Font = fStrong, Margin = new Padding(0, S(4), 0, S(8)) };
            agreeBox.CheckedChanged += delegate { UpdateButtons(); };
            p.Controls.Add(agreeBox);
            // T11: the installer adds Orbit's own folders to Windows Security's allowed list (default on).
            allowListBox = new CheckBox { Text = AntivirusStep.OptionText, Checked = AntivirusStep.AllowList, AutoSize = true, Font = fBody, Margin = new Padding(0, S(2), 0, 0) };
            allowListBox.CheckedChanged += delegate { AntivirusStep.AllowList = allowListBox.Checked; };
            p.Controls.Add(allowListBox);
            AddText(p, AntivirusStep.OptionHelp, fSmall, cMuted, 6).Margin = new Padding(S(18), 0, 0, S(6));
            consentSummary = AddText(p, "", fSmall, cMuted, 4);
            consentError = AddText(p, "", fBody, cCrit, 0);
        }

        void BuildAntivirus()
        {
            var p = NewPage(Page.Antivirus);
            avPanel = new AntivirusPanel(S, contentWidth, fTitle, fBody, fSmall, fMono, cText, cMuted, cSoft);
            p.Controls.Add(avPanel);
        }

        void BuildPreAv()
        {
            var p = NewPage(Page.PreAv);
            preAvPanel = new PreAvPanel(S, contentWidth, fTitle, fBody, fSmall, fMono, cText, cMuted, cSoft, cCrit);
            preAvPanel.CheckButton.Click += async delegate { await RunPreAvTestAsync(); };
            p.Controls.Add(preAvPanel);
        }

        // Requests 155/157: runs the test write and sets the page buttons (Continue, or Install anyway + Check again).
        async Task RunPreAvTestAsync()
        {
            if (busy) return;
            preAvPanel.CheckButton.Enabled = false;
            nextButton.Enabled = false;
            preAvPanel.SetStatus("Testing a write in " + OrbitPaths.ProgramDir + "\u2026", false);
            string err = null;
            bool ok = await Task.Run(() => PreInstallAv.TestWrite(OrbitPaths.ProgramDir, out err));
            preAvTestOk = ok;
            engine.Log.Info(PreInstallAv.TestLine(preAvPanel.AvName, ok, err));
            preAvPanel.SetStatus(ok ? "\u2714  The test passed: " + preAvPanel.AvName + " lets Orbit write there now." : preAvPanel.AvName + " is blocking Orbit right now (" + err + ").", !ok);
            preAvPanel.CheckButton.Enabled = true;
            preAvPanel.CheckButton.Visible = !ok;
            UpdateButtons();
        }

        // T11: after the install, the antivirus page when a person must allow PC Helper (AntivirusStep.Needed), else Done.
        Page AfterInstallPage()
        {
            var r = AvResult.Load(AntivirusStep.StateFile, engine.Log);
            if (!AntivirusStep.Needed(r)) return Page.Done;
            engine.Log.Info("Antivirus page shown (Windows Security: " + (r.Status ?? "?") + ", other antivirus: " +
                (r.Others.Count > 0 ? string.Join(", ", r.Others.Select(o => o.Name + (o.Enabled ? "" : " (off)")).ToArray()) : "none") + ")");
            avPanel.ShowResult(r);
            return Page.Antivirus;
        }

        void BuildInstall()
        {
            var p = NewPage(Page.Install);
            AddTitle(p, "Installing Orbit");
            installStep = AddText(p, "Preparing\u2026", new Font("Segoe UI Semibold", 11.5f), cText, 8);
            progress = new ProgressBar { Width = contentWidth - S(4), Height = S(22), Minimum = 0, Maximum = 100, Style = ProgressBarStyle.Continuous, Margin = new Padding(0, 0, 0, S(12)) };
            p.Controls.Add(progress);
            installLog = new TextBox
            {
                Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Font = fMono, BackColor = cSoft, ForeColor = cText, WordWrap = true,
                Width = contentWidth - S(4), Height = S(220), AccessibleName = "Installation log", Margin = new Padding(0, 0, 0, S(10))
            };
            p.Controls.Add(installLog);
            installError = AddText(p, "", fBody, cCrit, 0);
        }

        void BuildDone()
        {
            var p = NewPage(Page.Done);
            doneTitle = AddTitle(p, "Orbit is installed");
            doneText = AddText(p, "This PC now appears in Orbit under Pending. IT will approve it.", new Font("Segoe UI Semibold", 12f), cOk, 12);
            AddText(p, "The Orbit icon near the clock shows this PC's details. You can close this window.", fBody, cText, 0);
        }

        // ------------------------------------------------------------------ navigation
        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            if (detailsMode) { ShowPage(Page.Details); if (!rendering) LoadAgentDetails(); }
            else ShowPage(Page.Welcome);
        }

        void ShowPage(Page p)
        {
            page = p;
            foreach (var kv in pages) kv.Value.Visible = kv.Key == p;
            copyButton.Visible = false;
            int n = (int)p + 1, total = 6;
            if (noCode) { total = 5; if (p > Page.Code) n--; }   // no install code page
            stepLabel.Text = detailsMode || p == Page.Done || p == Page.Antivirus || p == Page.PreAv ? "" : "Step " + n + " of " + total;
            UpdateButtons();
            switch (p)
            {
                case Page.Antivirus: nextButton.Focus(); break;
                case Page.PreAv: nextButton.Focus(); break;
                case Page.Code: codeBox.Focus(); codeBox.SelectAll(); break;
                case Page.Details: if (!detailsMode) PrepareDetails(); aliasBox.Focus(); break;
                case Page.Consent: PrepareConsent(); consentBox.Focus(); consentBox.Select(0, 0); break;
                case Page.Install: ActiveControl = null; break;   // not Cancel: Enter must never stop a download
                default: nextButton.Focus(); break;
            }
        }

        void UpdateButtons()
        {
            nextButton.Text = "&Next >";
            backButton.Visible = !detailsMode && page != Page.Welcome && page != Page.Install && page != Page.Antivirus && page != Page.Done;
            cancelButton.Visible = page != Page.Done;
            cancelButton.Text = page == Page.Antivirus ? "&Skip" : "Cancel";   // T11: the antivirus page never blocks
            cancelButton.Enabled = !installing || !busyInstaller;
            nextButton.Visible = true;
            nextButton.Enabled = !busy;
            backButton.Enabled = !busy;
            retryFindButton.Enabled = !busy;
            switch (page)
            {
                case Page.Find: nextButton.Enabled = !busy && found != null && found.Server != null; break;
                case Page.Details: if (detailsMode) nextButton.Text = "&Save"; nextButton.Enabled = !busy && (!detailsMode || agentCtx != null); break;
                case Page.Consent: nextButton.Text = installedOk ? "&Send" : "&Install"; nextButton.Enabled = !busy && agreeBox.Checked && nameBox.Text.Trim().Length > 0; break;
                case Page.Install: nextButton.Text = installedOk ? "&Send again" : "&Try again"; nextButton.Visible = !busy; backButton.Visible = categoryRefused && !busy; break;
                case Page.Antivirus: nextButton.Text = "&I did it"; nextButton.Enabled = true; break;
            case Page.PreAv: nextButton.Text = preAvTestOk ? "&Continue" : "&Install anyway"; nextButton.Enabled = !busy && preAvPanel.CheckButton.Enabled; break;
                case Page.Done: nextButton.Text = "&Close"; nextButton.Enabled = true; break;
            }
        }

        bool busyInstaller;   // Install-Orbit.ps1 is running: it can't be stopped halfway

        void GoBack()
        {
            if (busy) return;
            switch (page)
            {
                case Page.Find: ShowPage(Page.Welcome); break;
                case Page.Code: ShowPage(Page.Find); break;
                case Page.Details: ShowPage(noCode ? Page.Find : Page.Code); break;
                case Page.Consent: ShowPage(Page.Details); break;
                case Page.PreAv: ShowPage(Page.Consent); break;
                case Page.Install: if (categoryRefused) ShowPage(Page.Details); break;   // choose another category, then send again
            }
        }

        async void GoNext()
        {
            if (busy) return;
            switch (page)
            {
                case Page.Welcome:
                    ShowPage(Page.Find);
                    if (found == null || found.Server == null) await RunFindAsync();
                    else ShowFindResult();
                    break;
                case Page.Find:
                    if (found != null && found.Server != null) await AfterFindAsync();
                    break;
                case Page.Code: await CheckCodeAsync(); break;
                case Page.Details:
                    if (detailsMode) await SaveAgentDetailsAsync();
                    else if (ValidateDetails()) ShowPage(Page.Consent);
                    break;
                case Page.Consent:
                    if (ValidateConsent())
                    {
                        engine.Log.Info(PreInstallAv.TrustSummary());
                        var others = preAvDone ? new List<string>() : PreInstallAv.DetectOthers(engine.Log);
                        if (others.Count > 0)
                        {
                            engine.Log.Info("Antivirus on this PC: " + string.Join(", ", others.ToArray()));
                            preAvPanel.Fill(others);
                            preAvTestOk = false;
                            ShowPage(Page.PreAv);
                            await RunPreAvTestAsync();
                        }
                        else { ShowPage(Page.Install); await RunInstallAsync(); }
                    }
                    break;
                case Page.PreAv:
                    preAvDone = true;
                    engine.Log.Info("Antivirus page (before install): " + (preAvTestOk ? "Continue (test passed)" : "Install anyway (test denied)") + " for " + preAvPanel.AvName);
                    ShowPage(Page.Install);
                    await RunInstallAsync();
                    break;
                case Page.Install: await RunInstallAsync(); break;
                case Page.Antivirus:
                    engine.Log.Info("Antivirus page: \"I did it\" (" + (avPanel.Current != null ? avPanel.Current.Name : "?") + ")");
                    ShowPage(Page.Done);
                    break;
                case Page.Done: ExitCode = ExitCodes.Ok; Close(); break;
            }
        }

        void CancelClicked()
        {
            if (page == Page.Antivirus) { engine.Log.Info("Antivirus page: skipped"); ShowPage(Page.Done); return; }   // T11
            if (installing && busyInstaller) return;
            if (installing && busy) { cancelRequested = true; installStep.Text = "Stopping\u2026"; return; }
            Close();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (busyInstaller)
            {
                e.Cancel = true;
                MessageBox.Show(this, "Please wait: Orbit is being installed. This window closes when it is done.", "Orbit Setup", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            if (!rendering && e.CloseReason == CloseReason.UserClosing && page != Page.Done && !detailsMode && page != Page.Welcome && !installedOk)
            {
                if (MessageBox.Show(this, "Stop Orbit Setup? You can run it again any time.", "Orbit Setup", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
                {
                    e.Cancel = true;
                    return;
                }
            }
            engine.Log.Info("Setup window closed on page " + page + (ExitCode == ExitCodes.Ok ? " (done)" : ""));
            base.OnFormClosing(e);
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            var combo = ActiveControl as ComboBox;
            if (keyData == Keys.Escape && !(combo != null && combo.DroppedDown)) { CancelClicked(); return true; }
            return base.ProcessCmdKey(ref msg, keyData);
        }

        void SetBusy(bool b)
        {
            busy = b;
            UseWaitCursor = b && !installing;
            UpdateButtons();
        }

        void Ui(Action a)
        {
            if (IsDisposed) return;
            if (InvokeRequired) { try { BeginInvoke(a); } catch (Exception) { } }
            else a();
        }

        void ShowError(Label target, SetupError e)
        {
            string where = engine.Log.FilePath != null ? "\n\nThe full log is in " + engine.Log.FilePath + "." : "";
            target.Text = e.Plain + where;
            target.ForeColor = cCrit;
            target.Visible = true;
            copyButton.Visible = true;
        }

        void CopyDetails()
        {
            var sb = new StringBuilder();
            sb.AppendLine("Orbit Setup " + SetupEngine.Version + " on " + Environment.MachineName + " (" + Environment.OSVersion + ")");
            sb.AppendLine(engine.Log.Text);
            try { Clipboard.SetText(sb.ToString()); copyButton.Text = "Copied"; }
            catch (Exception) { MessageBox.Show(this, "Could not copy. The log is in " + OrbitPaths.SetupLog + ".", "Orbit Setup"); }
        }

        // ------------------------------------------------------------------ find
        async void RunFind() { await RunFindAsync(); }

        async Task RunFindAsync()
        {
            if (busy) return;
            SetBusy(true);
            copyButton.Visible = false;
            found = null;
            findStatus.Text = "Looking for the Orbit server on the office network\u2026";
            findStatus.ForeColor = cText;
            findTries.Text = "";
            findHelp.Visible = false;
            string typed = findAddressRow.Visible || !string.IsNullOrEmpty(opts.Server) ? addressBox.Text.Trim() : null;
            string err;
            var candidates = engine.Candidates(typed, false, out err);
            if (err != null)
            {
                findStatus.Text = err;
                findStatus.ForeColor = cCrit;
                findHelp.Visible = true;
                findAddressRow.Visible = true;
                SetBusy(false);
                addressBox.Focus();
                return;
            }
            FindResult res = await Task.Run(() => engine.FindOrSearch(candidates, false, delegate(string l) { }));
            found = res;
            SetBusy(false);
            ShowFindResult();
        }

        void ShowFindResult()
        {
            if (found == null) return;
            findTries.Text = string.Join("\n", found.Tries.ToArray());
            if (found.Server != null)
            {
                findStatus.Text = "\u2714  Found the Orbit server at " + found.Server.Display + (found.Version != null ? " (Orbit " + found.Version + ")" : "") + ".";
                findStatus.ForeColor = cOk;
                findHelp.Visible = false;
                UpdateButtons();
                nextButton.Focus();
                return;
            }
            findStatus.ForeColor = cCrit;
            if (found.TlsRejectedAt != null)
            {
                findStatus.Text = "A server answered at " + found.TlsRejectedAt + ", but it is not the Orbit server this Setup belongs to (its security certificate does not match).";
                findHelp.Text = "Ask IT for the current Orbit Setup (the Orbit server may have been rebuilt). If IT gave you another address, type it below.";
            }
            else
            {
                findStatus.Text = "Orbit was not found.";
                // With a built-in public address (PCs on other networks) the PC may also be outside the office.
                findHelp.Text = ServerAddress.EmbeddedPublicAddress() != null
                    ? "Check that this PC is connected to the network (cable or Wi-Fi): the office network, or the internet when it is outside the office. Then click Try again. If IT gave you the Orbit address, type it below."
                    : "Orbit only works inside the office network. Check that this PC is connected to it (network cable or office Wi-Fi), then click Try again. If IT gave you the Orbit address, type it below.";
            }
            findHelp.Visible = true;
            findAddressRow.Visible = true;
            copyButton.Visible = true;
            UpdateButtons();
            addressBox.Focus();
        }

        // ------------------------------------------------------------------ code
        // After Find: Orbit may need no install code (IT switched codes off). Then the details page comes next and the PC
        // waits on Pending with them. A code from the command line or orbit-setup.ini still goes through the code page
        // (a valid code preselects its branch and room).
        async Task AfterFindAsync()
        {
            noCode = false;
            if (!string.IsNullOrEmpty(opts.Code)) { ShowPage(Page.Code); return; }
            SetBusy(true);
            try
            {
                var srv = found.Server;
                SetupInfo i = await Task.Run(() => engine.InfoWithoutCode(srv));
                SetBusy(false);
                if (i == null) { ShowPage(Page.Code); return; }
                code = null;
                info = i;
                noCode = true;
                ShowPage(Page.Details);
            }
            catch (SetupError e)
            {
                SetBusy(false);
                ShowError(findHelp, e);
            }
        }

        // The code box keeps the code's shape while someone types or pastes: K7P-4QX-M2, at most 8 letters and digits.
        void FormatCodeBox()
        {
            if (formatting || codeBox == null) return;
            int caret;
            string shown = InstallCode.FormatTyped(codeBox.Text, codeBox.SelectionStart, out caret);
            if (shown == codeBox.Text) return;
            formatting = true;
            try
            {
                codeBox.Text = shown;
                codeBox.SelectionStart = caret;
                codeBox.SelectionLength = 0;
            }
            finally { formatting = false; }
        }

        async Task CheckCodeAsync()
        {
            string c = InstallCode.Normalize(codeBox.Text);
            if (c == null)
            {
                codeResult.Text = codeBox.Text.Trim().Length == 0 ? "Type the install code first." : "That doesn't look like an install code. It has letters and numbers, like K7P-4QX-M2.";
                codeResult.ForeColor = cCrit;
                codeBox.Focus();
                return;
            }
            SetBusy(true);
            codeResult.Text = "Checking the code\u2026";
            codeResult.ForeColor = cMuted;
            try
            {
                var srv = found.Server;
                SetupInfo i = await Task.Run(() => engine.GetInfo(srv, c));
                code = c;
                info = i;
                noCode = false;
                codeResult.Text = "\u2714  " + i.CodeSummary;
                codeResult.ForeColor = cOk;
                SetBusy(false);
                ShowPage(Page.Details);
            }
            catch (SetupError e)
            {
                SetBusy(false);
                ShowError(codeResult, e);
                codeBox.Focus();
                codeBox.SelectAll();
            }
        }

        // ------------------------------------------------------------------ details
        void PrepareDetails()
        {
            if (info == null || detailsFor == info) return;
            detailsFor = info;
            ApplyMaxLengths();
            if (aliasBox.Text.Length == 0) aliasBox.Text = !string.IsNullOrEmpty(opts.Alias) ? opts.Alias : Environment.MachineName;
            if (userBox.Text.Length == 0 && opts.User != null) userBox.Text = opts.User;
            if (departmentBox.Text.Length == 0 && opts.Department != null) departmentBox.Text = opts.Department;
            if (assetBox.Text.Length == 0 && opts.Asset != null) assetBox.Text = opts.Asset;
            if (notesBox.Text.Length == 0 && opts.Notes != null) notesBox.Text = opts.Notes;
            PlaceItem b = PlaceItem.Find(info.Branches, opts.Branch) ?? info.BranchById(info.DefaultBranchId);
            if (b == null && info.Branches.Count == 1) b = info.Branches[0];
            string roomToken = opts.Room ?? (info.DefaultRoomId != null ? info.DefaultRoomId.Value.ToString() : null);
            FillBranches(info.Branches, b, roomToken);
            // Category: /category= or orbit-setup.ini, else (Setup run again) the one in details.json if still offered, else Not set.
            string oldProblem;
            FillCategories(info.Categories, CategoryItem.Preselect(info.Categories, opts.Category, PcDetails.TryLoad(OrbitPaths.DetailsFile, out oldProblem)));
            detailsError.Text = "";
        }

        void ApplyMaxLengths()
        {
            aliasBox.MaxLength = EnrollDetails.AliasMax;
            userBox.MaxLength = EnrollDetails.UserMax;
            departmentBox.MaxLength = EnrollDetails.DepartmentMax;
            assetBox.MaxLength = EnrollDetails.AssetMax;
            notesBox.MaxLength = EnrollDetails.NotesMax;
            nameBox.MaxLength = EnrollDetails.ConsentNameMax;
        }

        void FillBranches(List<PlaceItem> branches, PlaceItem select, string roomToken)
        {
            branchBox.BeginUpdate();
            branchBox.Items.Clear();
            foreach (var b in branches) branchBox.Items.Add(b);
            branchBox.EndUpdate();
            pendingRoom = roomToken;
            if (select != null) branchBox.SelectedItem = select;
            else { branchBox.SelectedIndex = -1; FillRooms(null); }
        }

        string pendingRoom;

        void FillRooms(object unused)
        {
            var b = branchBox.SelectedItem as PlaceItem;
            roomBox.BeginUpdate();
            roomBox.Items.Clear();
            if (b != null) foreach (var r in b.Rooms) roomBox.Items.Add(r);
            roomBox.EndUpdate();
            PlaceItem pick = b == null ? null : PlaceItem.Find(b.Rooms, pendingRoom);
            if (pick == null && b != null && b.Rooms.Count == 1) pick = b.Rooms[0];
            pendingRoom = null;
            roomBox.SelectedItem = pick;
        }

        // "Not set" first, then the server's categories in its order; the whole row is hidden when there are none.
        void FillCategories(List<CategoryItem> list, CategoryItem select)
        {
            categoriesShown = CategoryItem.Offered(list);
            categoryBox.BeginUpdate();
            categoryBox.Items.Clear();
            categoryBox.Items.Add(CategoryItem.NotSet);
            if (categoriesShown) foreach (var c in list) categoryBox.Items.Add(c);
            categoryBox.EndUpdate();
            int at = select != null && categoriesShown ? categoryBox.Items.IndexOf(select) : -1;
            categoryBox.SelectedIndex = at > 0 ? at : 0;
            categoryLabel.Visible = categoriesShown;
            categoryCell.Visible = categoriesShown;
        }

        EnrollDetails ReadDetails()
        {
            return new EnrollDetails
            {
                Hostname = Environment.MachineName,
                Alias = aliasBox.Text,
                Branch = branchBox.SelectedItem as PlaceItem,
                Room = roomBox.SelectedItem as PlaceItem,
                AssignedUser = userBox.Text,
                Department = departmentBox.Text,
                AssetTag = assetBox.Text,
                Notes = notesBox.Text,
                ConsentName = nameBox.Text,
                Category = categoriesShown ? categoryBox.SelectedItem as CategoryItem : null,
                CategoryOffered = categoriesShown
            };
        }

        bool ValidateDetails()
        {
            var problems = ReadDetails().Problems(false);
            if (problems.Count == 0) { detailsError.Text = ""; return true; }
            detailsError.Text = string.Join("\n", problems.ToArray());
            detailsError.ForeColor = cCrit;
            if (string.IsNullOrWhiteSpace(aliasBox.Text)) aliasBox.Focus();
            else if (branchBox.SelectedItem == null) branchBox.Focus();
            else if (roomBox.SelectedItem == null) roomBox.Focus();
            return false;
        }

        // ------------------------------------------------------------------ consent
        void PrepareConsent()
        {
            consentTitle.Text = info != null && !string.IsNullOrEmpty(info.ConsentTitle) ? info.ConsentTitle : BuiltInConsent.Title;
            var text = info != null && info.ConsentText.Count > 0 ? info.ConsentText : BuiltInConsent.Text;
            consentBox.Text = ConsentSection.Render(info != null ? info.ConsentSections : null, text);
            string agree = info != null && !string.IsNullOrWhiteSpace(info.ConsentAgree) ? info.ConsentAgree.Replace("&", "&&") : "I have read this, and I agree.";
            int at = agree.LastIndexOf("agree", StringComparison.OrdinalIgnoreCase);
            agreeBox.Text = at >= 0 ? agree.Insert(at, "&") : agree;
            if (nameBox.Text.Length == 0) nameBox.Text = opts.AgreeName ?? SignedInUser.FullName() ?? Environment.UserName;
            consentError.Text = "";
            consentSummary.Text = PreInstallAv.TrustSummary();
            UpdateButtons();
        }

        bool ValidateConsent()
        {
            var problems = ReadDetails().Problems(true);
            if (!agreeBox.Checked) problems.Add("Tick \u201CI have read this and I agree\u201D to continue.");
            if (problems.Count == 0) return true;
            consentError.Text = string.Join("\n", problems.ToArray());
            return false;
        }

        // ------------------------------------------------------------------ install + enroll
        async Task RunInstallAsync()
        {
            if (busy) return;
            installing = true;
            cancelRequested = false;
            categoryRefused = false;
            installError.Text = "";
            installError.Visible = false;
            SetBusy(true);
            var d = ReadDetails();
            var srv = found.Server;
            string c = code;
            var i = info;
            try
            {
                if (!installedOk)
                {
                    progress.Value = 0;
                    engine.Log.Info("Installing: alias '" + d.Alias.Trim() + "', branch " + d.Branch.Id + ", room " + d.Room.Id);
                    await Task.Run(() => engine.Install(srv, c, i,
                        delegate(string text, int pct)
                        {
                            Ui(delegate
                            {
                                installStep.Text = text;
                                if (pct >= 0 && pct <= 100 && pct >= progress.Value) progress.Value = pct;
                                bool inInstaller = pct >= 35;
                                if (inInstaller != busyInstaller) { busyInstaller = inInstaller; UpdateButtons(); }
                            });
                        },
                        delegate(string line) { Ui(delegate { installLog.AppendText(line + Environment.NewLine); }); },
                        () => cancelRequested));
                    installedOk = true;
                    busyInstaller = false;
                }
                installStep.Text = "Sending this PC's details to Orbit\u2026";
                progress.Value = Math.Max(progress.Value, 93);
                string message = await Task.Run(() => engine.Enroll(srv, c, i, d));
                if (!string.IsNullOrWhiteSpace(message)) doneText.Text = message;
                progress.Value = 100;
                installing = false;
                SetBusy(false);
                ExitCode = ExitCodes.Ok;
                ShowPage(AfterInstallPage());   // T11: "Allow PC Helper in your antivirus" when needed, else Done
            }
            catch (SetupError e)
            {
                busyInstaller = false;
                installing = false;
                SetBusy(false);
                installStep.Text = installedOk ? "Orbit is installed, but the details were not sent." : "Orbit was not installed.";
                // A category deleted in Orbit meanwhile: it leaves the list, and Back lets the person choose again.
                categoryRefused = installedOk && e.Message == SetupEngine.InvalidCategory;
                if (categoryRefused)
                {
                    DropRefusedCategory(i == null ? null : i.Categories, d.Category);
                    detailsError.Text = categoriesShown ? "The category chosen before is no longer in Orbit. Choose another one, or Not set, then click Next."
                                                        : "The category chosen before is no longer in Orbit. Click Next to send the details without it.";
                    detailsError.ForeColor = cCrit;
                }
                ShowError(installError, e);
                ExitCode = e.ExitCode;
                UpdateButtons();
            }
            catch (Exception e)
            {
                busyInstaller = false;
                installing = false;
                SetBusy(false);
                engine.Log.Error("Unexpected: " + e);
                installStep.Text = "Orbit was not installed.";
                ShowError(installError, new SetupError("Something unexpected went wrong: " + e.Message, e.ToString(), ExitCodes.Failed));
                UpdateButtons();
            }
        }

        // ------------------------------------------------------------------ /details
        async void LoadAgentDetails()
        {
            SetBusy(true);
            detailsIntro.Text = "Loading this PC's details from Orbit\u2026";
            try
            {
                AgentDetails d = null;
                var ctx = await Task.Run(() => { var x = engine.LoadAgentContext(); d = engine.LoadAgentDetails(x); return x; });
                agentCtx = ctx;
                agentDetails = d;
                ApplyMaxLengths();
                hostnameValue.Text = ctx.Hostname;
                aliasBox.Text = d.Alias ?? ctx.Hostname;
                userBox.Text = d.AssignedUser ?? "";
                departmentBox.Text = d.Department ?? "";
                assetBox.Text = d.AssetTag ?? "";
                notesBox.Text = d.Notes ?? "";
                // A room change asked here before and not made by IT yet: shown (and kept when saving again).
                long? branchId = d.RequestedRoomId != null ? d.RequestedBranchId : d.BranchId;
                long? roomId = d.RequestedRoomId ?? d.RoomId;
                PlaceItem b = d.Branches.FirstOrDefault(x => branchId != null && x.Id == branchId.Value);
                FillBranches(d.Branches, b, roomId != null ? roomId.Value.ToString() : null);
                FillCategories(d.Categories, CategoryItem.ById(d.Categories, d.CategoryId));
                detailsIntro.Text = "Change what Orbit shows for this PC, then click Save. Fields with * are required." +
                    (d.RequestedRoomId != null ? " The room change asked for earlier waits for IT to approve it on the Orbit dashboard." : "");
                SetBusy(false);
                aliasBox.Focus();
                // Keep the file the tray shows in step with the dashboard.
                var now = ReadDetails();
                await Task.Run(() => engine.RefreshDetailsFile(ctx, now, "server", d));
            }
            catch (SetupError e)
            {
                SetBusy(false);
                detailsIntro.Text = "The details can't be loaded.";
                ShowError(detailsError, e);
                nextButton.Enabled = false;
            }
        }

        async Task SaveAgentDetailsAsync()
        {
            if (agentCtx == null) return;
            if (!ValidateDetails()) return;
            var d = ReadDetails();
            var ctx = agentCtx;
            var server = agentDetails;
            SetBusy(true);
            detailsError.Text = "Saving\u2026";
            detailsError.ForeColor = cMuted;
            try
            {
                AgentDetails saved = null;
                await Task.Run(() => { saved = engine.SaveAgentDetails(ctx, d); engine.RefreshDetailsFile(ctx, d, "change-details", saved ?? server); });
                SetBusy(false);
                doneTitle.Text = "Saved";
                doneText.Text = "This PC's details are saved. The Orbit dashboard shows them now.";
                // An approved PC never moves by itself: the room is a request IT approves on the dashboard.
                if (saved != null && saved.RequestedRoomId != null && d.Room != null)
                    doneText.Text = "This PC's details are saved. The move to " + d.Room.Name + " waits for IT: they approve it on the Orbit dashboard. Until then this PC stays in its room.";
                ExitCode = ExitCodes.Ok;
                ShowPage(Page.Done);
            }
            catch (SetupError e)
            {
                SetBusy(false);
                if (e.Message == SetupEngine.InvalidCategory && server != null) DropRefusedCategory(server.Categories, d.Category);
                // A PC protected during market hours can't leave its category from here (nothing was saved): the list
                // goes back to the category Orbit has, so the other changes can be saved; the server's words say why.
                if (e.Message == SetupEngine.CategoryLocked && server != null) FillCategories(server.Categories, CategoryItem.ById(server.Categories, server.CategoryId));
                ShowError(detailsError, e);
            }
        }

        // A category Orbit refused (deleted meanwhile) leaves the list and Not set is selected: the person chooses again.
        void DropRefusedCategory(List<CategoryItem> list, CategoryItem refused)
        {
            if (list != null && refused != null) list.RemoveAll(x => x.Id == refused.Id);
            FillCategories(list, null);
        }

        // ------------------------------------------------------------------ /selftest /render=<folder>
        // Draws every page of this window (sample data, nothing runs, no network) into PNG files, so the layout
        // can be checked without clicking through a real install. Only this window is drawn; no screen capture.
        internal static int AntivirusPagesDrawn;   // T11: pictures of the antivirus page (one per antivirus), for /selftest

        internal static int RenderPages(SetupEngine engine, SetupInfo sample, string dir, TextWriter outw)
        {
            Directory.CreateDirectory(dir);
            int n = 0;
            foreach (bool details in new[] { false, true })
            {
                var o = new SetupOptions { Details = details };
                using (var f = new SetupForm(engine, o))
                {
                    f.rendering = true;
                    f.StartPosition = FormStartPosition.Manual;
                    f.Location = new Point(-30000, -30000);
                    f.ShowInTaskbar = false;
                    f.Show();
                    Application.DoEvents();
                    if (details)
                    {
                        f.agentCtx = new SetupEngine.AgentContext { Hostname = Environment.MachineName };
                        f.aliasBox.Text = "Front desk 2";
                        f.userBox.Text = "Pankaj Kumar";
                        f.departmentBox.Text = "Dealing";
                        f.FillBranches(sample.Branches, sample.Branches[0], "11");
                        f.FillCategories(sample.Categories, sample.Categories == null ? null : sample.Categories.FirstOrDefault());
                        f.detailsIntro.Text = "Change what Orbit shows for this PC, then click Save. Fields with * are required.";
                        f.UpdateButtons();
                        n += f.Snap(dir, "details-mode", outw);
                        continue;
                    }
                    f.found = new FindResult { Server = new OrbitServer(System.Net.IPAddress.Parse("192.168.5.67"), 8443, "192.168.5.67"), Version = sample.OrbitVersion };
                    f.found.Tries.Add("192.168.5.67:8443: Orbit " + sample.OrbitVersion + " (ok)");
                    f.found.Tries.Add("192.168.72.67:8443: no answer from 192.168.72.67:8443 (timed out)");
                    f.info = sample;
                    f.code = "K7P4QXM2";
                    f.codeBox.Text = "K7P-4QX-M2";
                    foreach (Page p in Enum.GetValues(typeof(Page)))
                    {
                        if (p == Page.Antivirus) continue;   // T11: drawn once per antivirus below (antivirus\ subfolder)
                        f.ShowPage(p);
                        if (p == Page.Find) f.ShowFindResult();
                        if (p == Page.PreAv) { f.preAvPanel.Fill(new List<string> { "360 Total Security" }); f.preAvPanel.SetStatus("360 Total Security is blocking Orbit right now (Access to the path is denied).", true); }
                        if (p == Page.Code) { f.codeResult.Text = "\u2714  " + sample.CodeSummary; f.codeResult.ForeColor = f.cOk; }
                        if (p == Page.Consent) { f.nameBox.Text = "Pankaj Kumar"; f.agreeBox.Checked = true; }
                        if (p == Page.Install)
                        {
                            f.installStep.Text = "Installing the monitoring agent\u2026";
                            f.progress.Value = 48;
                            f.installLog.AppendText("Downloading the Orbit package Orbit-Agent-Installer-0.2.4.zip (21.4 MB) from 192.168.5.67:8443\r\n" +
                                "Download checked (SHA-256 3f1c0a9e7b2d4c11\u2026)\r\nUnpacked 41 files (Orbit agent 0.2.4)\r\n=== Orbit install 0.2.4 started on PC-01 as PC-01\\Admin ===\r\n" +
                                "Role: pc\r\nData folder ready with ACLs: C:\\ProgramData\\Orbit\r\nOrbit server reachable: 192.168.5.67:10051\r\nRunning msiexec for zabbix_agent2-7.0.31-windows-amd64-openssl.msi\r\n");
                            f.busy = true; f.installing = true; f.busyInstaller = true; f.UpdateButtons();
                        }
                        n += f.Snap(dir, ((int)p + 1) + "-" + p.ToString().ToLowerInvariant(), outw);
                        if (p == Page.Install)
                        {
                            f.busy = false; f.installing = false; f.busyInstaller = false;
                            f.installStep.Text = "Orbit was not installed.";
                            f.ShowError(f.installError, new SetupError("Orbit could not be installed: Zabbix MSI failed with exit code 1603 (see C:\\ProgramData\\Orbit\\zabbix_msi.log)", null, 6));
                            f.UpdateButtons();
                            n += f.Snap(dir, "6b-install-failed", outw);
                        }
                    }
                    f.found = new FindResult();
                    f.found.Tries.Add("192.168.5.67:8443: no answer from 192.168.5.67:8443 (timed out)");
                    f.found.Tries.Add("192.168.72.67:8443: 192.168.72.67:8443 can't be reached from this PC (no route)");
                    f.ShowPage(Page.Find);
                    f.ShowFindResult();
                    n += f.Snap(dir, "2b-find-failed", outw);
                    f.ShowPage(Page.Code);
                    f.ShowError(f.codeResult, new SetupError("This code has expired. Ask IT for a new one.", null, 4));
                    n += f.Snap(dir, "3b-code-expired", outw);
                    // T11: "Allow PC Helper in your antivirus", one picture per antivirus (counted apart from the pages).
                    string avDir = Path.Combine(dir, "antivirus");
                    Directory.CreateDirectory(avDir);
                    AntivirusPagesDrawn = 0;
                    f.installedOk = true;
                    foreach (var s in AntivirusStep.Samples())
                    {
                        f.avPanel.ShowResult(s.Item2);
                        f.ShowPage(Page.Antivirus);
                        AntivirusPagesDrawn += f.Snap(avDir, "7-antivirus-" + s.Item1, outw);
                    }
                    f.Close();
                }
            }
            return n;
        }

        int Snap(string dir, string name, TextWriter outw)
        {
            Application.DoEvents();
            using (var bmp = new Bitmap(Width, Height))
            {
                DrawToBitmap(bmp, new Rectangle(0, 0, Width, Height));
                string p = Path.Combine(dir, name + ".png");
                bmp.Save(p, System.Drawing.Imaging.ImageFormat.Png);
                outw.WriteLine("INFO page drawn: " + p);
            }
            return 1;
        }
    }
}
