// Orbit Setup: entry point. See agent\setup\README.md.
//   (no arguments)  the setup window
//   /quiet ...      no window, for IT batch installs (exit code + C:\ProgramData\Orbit\setup.log)
//   /details        only the "change this PC's details" page (started by the Orbit tray icon)
//   /selftest       build check: no network, no admin rights, no changes (agent\tests\Test-SetupBuild.ps1)
using System;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Windows.Forms;
using Orbit.Shared;

// Orbit Setup runs elevated, often from Downloads, where the PC's user can put files next to it. Every DllImport of this
// program loads its DLL from System32 only, never from the program's folder (security review B3).
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]

namespace Orbit.Setup
{
    public static class Program
    {
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool SetDefaultDllDirectories(uint directoryFlags);

        const uint LoadLibrarySearchSystem32 = 0x00000800;

        // True when every later DLL load of this process (also inside the .NET Framework) searches System32 only.
        public static bool DllSearchSystem32Only;

        // The first thing Orbit Setup does: no DLL is ever loaded from its own folder (B3). Windows without
        // SetDefaultDllDirectories (7 without KB2533623) keeps the default; the DllImport attribute above still applies.
        static bool LockDllSearch()
        {
            try { return SetDefaultDllDirectories(LoadLibrarySearchSystem32); }
            catch (Exception) { return false; }
        }

        [STAThread]
        public static int Main(string[] args)
        {
            DllSearchSystem32Only = LockDllSearch();
            var opts = new SetupOptions();
            try
            {
                // orbit-setup.ini only from a pendrive or a CD (B3): in Downloads anyone on the PC could put one there.
                string exeDir = AppDomain.CurrentDomain.BaseDirectory;
                string ini = Path.Combine(exeDir, "orbit-setup.ini");
                if (File.Exists(ini))
                {
                    string why;
                    if (!SetupOptions.IniAllowed(exeDir, out why)) opts.Warnings.Add("orbit-setup.ini next to Orbit Setup was ignored: " + why);
                    else if (new FileInfo(ini).Length < 64 * 1024)
                        foreach (var kv in SetupOptions.ParseIni(File.ReadAllText(ini, Encoding.UTF8))) opts.Apply(kv.Key, kv.Value, "orbit-setup.ini");
                }
            }
            catch (Exception e) { opts.Warnings.Add("orbit-setup.ini could not be read: " + e.Message); }
            opts = SetupOptions.Parse(args, opts);

            if (opts.SelfTest) return SelfTest.Run(opts);

            if (!opts.Quiet)
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
            }
            if (opts.Help) { Say(opts, SetupOptions.HelpText, false); return ExitCodes.Ok; }
            if (opts.Errors.Count > 0)
            {
                Say(opts, "Orbit Setup can't start:\r\n\r\n" + string.Join("\r\n", opts.Errors.ToArray()) + "\r\n\r\n" + SetupOptions.HelpText, true);
                return ExitCodes.BadArguments;
            }
            if (!SafeFiles.IsElevated())
            {
                Say(opts, "Orbit Setup needs administrator rights.\r\n\r\nRight-click Orbit Setup and choose \"Run as administrator\", or ask IT.", true);
                return ExitCodes.NotAdmin;
            }

            var log = new SetupLog();
            string who;
            using (var id = WindowsIdentity.GetCurrent()) who = id.Name;
            log.Info("=== Orbit Setup " + SetupEngine.Version + " started on " + Environment.MachineName + " as " + who +
                     (opts.Quiet ? " (quiet)" : opts.Details ? " (change details)" : "") + " ===");
            if (!DllSearchSystem32Only) log.Warn("This Windows can't limit DLL loading to System32 (SetDefaultDllDirectories); only Orbit Setup's own imports are limited");
            foreach (string w in opts.Warnings) log.Warn(w);
            try
            {
                SafeFiles.PrepareDataDir(log);
                log.AttachFile(OrbitPaths.SetupLog);
            }
            catch (Exception e)
            {
                log.Error("Preparing " + OrbitPaths.DataDir + " failed: " + e);
                Say(opts, "Orbit Setup could not prepare its folder " + OrbitPaths.DataDir + ":\r\n" + e.Message + "\r\n\r\nRestart the PC and try again, or tell IT.", true);
                return ExitCodes.Failed;
            }

            using (FileStream lk = SafeFiles.TakeLock())
            {
                if (lk == null)
                {
                    log.Warn("Another Orbit Setup is running");
                    Say(opts, "Orbit Setup is already running on this PC. Finish or close it first.", true);
                    return ExitCodes.Busy;
                }
                SetupEngine engine;
                try { engine = new SetupEngine(log, SetupEngine.EmbeddedCa()); }
                catch (Exception e)
                {
                    log.Error(e.Message);
                    Say(opts, "This copy of Orbit Setup is damaged (" + e.Message + "). Ask IT for a new one.", true);
                    return ExitCodes.Failed;
                }
                log.Info("Orbit root CA inside this Setup: " + engine.Ca.Subject + " (" + engine.Ca.Thumbprint + ")");

                if (opts.Quiet) return Quiet(engine, opts);
                var form = new SetupForm(engine, opts);
                Application.Run(form);
                log.Info("=== Orbit Setup ended (exit code " + form.ExitCode + ") ===");
                return form.ExitCode;
            }
        }

        static void Say(SetupOptions opts, string text, bool problem)
        {
            if (opts.Quiet)
            {
                try { Console.Error.WriteLine(text); } catch (Exception) { }
                return;
            }
            MessageBox.Show(text, "Orbit Setup", MessageBoxButtons.OK, problem ? MessageBoxIcon.Warning : MessageBoxIcon.Information);
        }

        // /quiet: the same steps as the window, all values from the command line / orbit-setup.ini.
        static int Quiet(SetupEngine engine, SetupOptions o)
        {
            var log = engine.Log;
            try
            {
                if (o.Details) throw new SetupError("/details can't be used with /quiet.", null, ExitCodes.BadArguments);
                // No /code: fine when IT switched install codes off (checked with the server below).
                string code = null;
                if (!string.IsNullOrEmpty(o.Code))
                {
                    code = InstallCode.Normalize(o.Code);
                    if (code == null) throw new SetupError("/code is not an install code.", null, ExitCodes.BadArguments);
                }

                string err;
                var candidates = engine.Candidates(o.Server, !string.IsNullOrEmpty(o.Server), out err);
                if (err != null) throw new SetupError(err, null, ExitCodes.BadArguments);
                var found = engine.FindOrSearch(candidates, !string.IsNullOrEmpty(o.Server), null);
                if (found.Server == null)
                {
                    if (found.TlsRejectedAt != null)
                        throw new SetupError("The server at " + found.TlsRejectedAt + " is not the Orbit server this Setup belongs to (certificate check failed).", null, ExitCodes.NotFound);
                    throw new SetupError("Orbit was not found (" + string.Join("; ", found.Tries.ToArray()) + "). Is this PC on the office network?", null, ExitCodes.NotFound);
                }

                SetupInfo info = code != null ? engine.GetInfo(found.Server, code) : engine.InfoWithoutCode(found.Server);
                if (info == null) throw new SetupError("/quiet needs /code=<install code>: this Orbit server asks for one.", null, ExitCodes.BadArguments);
                PlaceItem branch = o.Branch != null ? PlaceItem.Find(info.Branches, o.Branch) : info.BranchById(info.DefaultBranchId);
                if (branch == null && o.Branch == null && info.Branches.Count == 1) branch = info.Branches[0];
                if (branch == null)
                    throw new SetupError((o.Branch == null ? "/branch is needed" : "/branch=" + o.Branch + " is not allowed for this code") +
                        ". Branches: " + string.Join(", ", info.Branches.Select(b => b.ToString()).ToArray()), null, ExitCodes.BadArguments);
                // The code's default room counts only when it belongs to the chosen branch.
                string roomToken = o.Room ?? (info.DefaultRoomId != null ? info.DefaultRoomId.Value.ToString() : null);
                PlaceItem room = PlaceItem.Find(branch.Rooms, roomToken);
                if (room == null && o.Room == null && branch.Rooms.Count == 1) room = branch.Rooms[0];
                if (room == null)
                    throw new SetupError((o.Room == null ? "/room is needed" : "/room=" + o.Room + " is not a room of " + branch.Name) +
                        ". Rooms: " + string.Join(", ", branch.Rooms.Select(r => r.ToString()).ToArray()), null, ExitCodes.BadArguments);

                // The PC category (optional): /category= (ID or name, "none" = not set), else the one this PC had
                // (details.json, Setup run again), else not set. Only when the server offers categories.
                CategoryItem category = null;
                if (info.HasCategories)
                {
                    if (!string.IsNullOrWhiteSpace(o.Category) && !CategoryItem.IsNone(o.Category) && CategoryItem.Find(info.Categories, o.Category) == null)
                        throw new SetupError("/category=" + o.Category + " is not a PC category in Orbit. Categories: " +
                            string.Join(", ", info.Categories.Select(c => c.Id + " " + c.Name).ToArray()) + " (or none)", null, ExitCodes.BadArguments);
                    string oldProblem;
                    category = CategoryItem.Preselect(info.Categories, o.Category, PcDetails.TryLoad(OrbitPaths.DetailsFile, out oldProblem));
                }
                else if (!string.IsNullOrWhiteSpace(o.Category)) log.Warn("/category ignored: this Orbit server has no PC categories");

                string agree = o.AgreeName;
                if (string.IsNullOrWhiteSpace(agree))
                {
                    using (var id = WindowsIdentity.GetCurrent())
                        if (!id.IsSystem) agree = SignedInUser.FullName() ?? Environment.UserName;
                }
                if (string.IsNullOrWhiteSpace(agree))
                    throw new SetupError("/quiet as SYSTEM needs /agree-name=<name of the person who agrees for this PC>.", null, ExitCodes.BadArguments);

                var d = new EnrollDetails
                {
                    Hostname = Environment.MachineName,
                    Alias = string.IsNullOrWhiteSpace(o.Alias) ? Environment.MachineName : o.Alias,
                    Branch = branch, Room = room,
                    AssignedUser = o.User, Department = o.Department, AssetTag = o.Asset, Notes = o.Notes,
                    ConsentName = agree,
                    Category = category, CategoryOffered = info.HasCategories
                };
                var problems = d.Problems(true);
                if (problems.Count > 0) throw new SetupError(string.Join(" ", problems.ToArray()), null, ExitCodes.BadArguments);
                log.Info("Consent for this PC given by '" + agree.Trim() + "' (quiet install), version " + (info.ConsentVersion ?? BuiltInConsent.Version));

                log.Info(PreInstallAv.TrustSummary());
                PreInstallAv.LogQuiet(log);
                int lastTen = -1;
                engine.Install(found.Server, code, info,
                    delegate(string text, int pct) { if (pct / 10 != lastTen) { lastTen = pct / 10; log.Info("Progress " + pct + " %: " + text); } },
                    delegate(string line) { }, null);
                string message = engine.Enroll(found.Server, code, info, d);
                if (!string.IsNullOrEmpty(message)) log.Info(message);
                log.Info("=== Orbit Setup finished OK ===");
                return ExitCodes.Ok;
            }
            catch (SetupError e)
            {
                log.Error(e.Plain + (e.Message != e.Plain ? " (" + e.Message + ")" : ""));
                log.Info("=== Orbit Setup ended (exit code " + e.ExitCode + ") ===");
                try { Console.Error.WriteLine(e.Plain); } catch (Exception) { }
                return e.ExitCode;
            }
            catch (Exception e)
            {
                log.Error("Unexpected: " + e);
                return ExitCodes.Failed;
            }
        }
    }
}
