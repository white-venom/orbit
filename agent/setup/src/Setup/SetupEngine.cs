// Orbit Setup: the steps, shared by the window and /quiet. Every failure becomes a SetupError with a plain
// English message for the person at the PC; the technical detail goes to the setup log.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Reflection;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Threading.Tasks;
using Orbit.Shared;

namespace Orbit.Setup
{
    public sealed class SetupError : Exception
    {
        public readonly string Plain;
        public readonly int ExitCode;
        public SetupError(string plain, string detail, int exitCode) : base(detail ?? plain) { Plain = plain; ExitCode = exitCode; }
    }

    public static class ExitCodes
    {
        public const int Ok = 0, Failed = 1, BadArguments = 2, NotFound = 3, CodeRefused = 4, NotAdmin = 5, InstallFailed = 6, EnrollFailed = 7, Busy = 8;
    }

    public sealed class FindResult
    {
        public OrbitServer Server;
        public string Version;
        public List<string> Tries = new List<string>();
        public string TlsRejectedAt;   // a server answered with a certificate that is not the Orbit one
    }

    public sealed class AgentDetails
    {
        public string Alias, AssignedUser, Department, AssetTag, Notes;
        public long? BranchId, RoomId;
        // An approved PC never moves from here: a room chosen on the PC waits for IT (the server's open request).
        public long? RequestedBranchId, RequestedRoomId;
        public List<PlaceItem> Branches = new List<PlaceItem>();
        public string ConsentBy, ConsentAt, ConsentVersion;   // when the PC's user agreed at install
        public Dictionary<string, long> Limits = new Dictionary<string, long>();
        public long? CategoryId;                 // the PC's category; null = none
        public List<CategoryItem> Categories;    // to choose from; null when the server sent none (older Orbit)
        public bool HasCategories { get { return CategoryItem.Offered(Categories); } }
    }

    public sealed class SetupEngine
    {
        public readonly SetupLog Log;
        public X509Certificate2 Ca;   // the CA the Orbit server's certificate must chain to
        public List<UpdateKey> UpdateKeys;   // the keys a release must be signed with (built in, ReleaseCheck.cs)
        public static readonly string Version = typeof(SetupEngine).Assembly.GetName().Version.ToString(3);

        public SetupEngine(SetupLog log, X509Certificate2 ca)
        {
            Log = log;
            Ca = ca;
            OrbitHttp.UserAgent = "OrbitSetup/" + Version;
            try { UpdateKeys = ReleaseCheck.EmbeddedKeys(); }
            catch (Exception e)
            {
                // Not fatal here: /details needs no key; installing refuses every package (ReleaseCheck.Check).
                UpdateKeys = new List<UpdateKey>();
                Log.Warn("Update keys: " + e.Message);
            }
        }

        // ------------------------------------------------------------------ the root CA built into this program
        public static X509Certificate2 EmbeddedCa()
        {
            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("Orbit.RootCa.crt"))
            {
                if (s == null) throw new InvalidOperationException("this Orbit Setup has no Orbit root CA inside (build problem)");
                var ms = new MemoryStream();
                s.CopyTo(ms);
                var c = new X509Certificate2(ms.ToArray());
                if (c.Subject != c.Issuer) throw new InvalidOperationException("the certificate inside Orbit Setup is not a root CA");
                return c;
            }
        }

        // ------------------------------------------------------------------ find the server
        public FindResult Find(IList<OrbitServer> candidates, Action<string> progress)
        {
            var res = new FindResult();
            Log.Info("Looking for Orbit at " + string.Join(", ", candidates.Select(c => c.Display)));
            // All at once (each takes a few seconds at most); the first in the list that answers wins. Once it has
            // answered, the ones after it are not waited for (e.g. the public address from an office PC).
            var tasks = candidates.Select(c => Task.Run(() => Probe(c))).ToArray();
            for (int i = 0; i < candidates.Count; i++)
            {
                var c = candidates[i];
                if (res.Server != null && !tasks[i].IsCompleted)
                {
                    res.Tries.Add(c.Display + ": not needed");
                    continue;
                }
                try { tasks[i].Wait(); } catch (AggregateException) { }
                HttpResult r = tasks[i].IsFaulted ? new HttpResult { Error = tasks[i].Exception.GetBaseException().Message } : tasks[i].Result;
                string line;
                if (r.Error != null)
                {
                    line = c.Display + ": " + r.Error;
                    // "Not the Orbit server, ask IT for a new Setup" only for the office addresses: on an office PC the
                    // public address may well answer with the firewall's own certificate.
                    if (r.TlsRejected && res.TlsRejectedAt == null && !c.IsPublic) res.TlsRejectedAt = c.Display;
                }
                else if (r.Status != 200) line = c.Display + ": answered HTTP " + r.Status + " (not Orbit)";
                else
                {
                    string status = null, version = null;
                    try { object j = Json.Parse(r.Text); status = Json.Str(j, "status"); version = Json.Str(j, "version"); } catch (Exception) { }
                    if (status == null) line = c.Display + ": answered, but not like Orbit";
                    else
                    {
                        line = c.Display + ": Orbit " + (version ?? "?") + " (" + status + ")";
                        if (res.Server == null) { res.Server = c; res.Version = version; }
                    }
                }
                res.Tries.Add(line);
                Log.Info("  " + line);
                if (progress != null) progress(line);
            }
            return res;
        }

        // Find, then (request 137: office networks cabled straight into the Orbit PC) when nothing answered, the
        // search wasn't limited to a typed address, and no office candidate is on this PC's own network: search the
        // own network for Orbit. A machine there that answers with another certificate is just not Orbit (a printer,
        // a router), so it never gives the "not this Setup's Orbit server" message.
        public FindResult FindOrSearch(IList<OrbitServer> candidates, bool typedOnly, Action<string> progress)
        {
            var res = Find(candidates, progress);
            if (res.Server != null || typedOnly) return res;
            var local = ServerAddress.LocalIPv4();
            if (candidates.Any(c => !c.IsPublic && ServerAddress.OnLocalSubnet(c.Ip, local))) return res;
            var hosts = ServerAddress.SearchHosts(local);
            if (hosts.Count == 0) return res;
            string line = "Searching this PC's own network for Orbit (" + hosts.Count + " addresses)";
            Log.Info(line);
            res.Tries.Add(line);
            if (progress != null) progress(line);
            var open = ServerAddress.OpenOn(hosts, ServerAddress.MainPort, 800).Take(16)
                .Select(ip => new OrbitServer(ip, ServerAddress.MainPort, ip.ToString())).ToList();
            if (open.Count == 0)
            {
                res.Tries.Add("  nothing on this network answers on port " + ServerAddress.MainPort);
                return res;
            }
            var more = Find(open, progress);
            res.Tries.AddRange(more.Tries);
            if (more.Server != null) { res.Server = more.Server; res.Version = more.Version; }
            return res;
        }

        HttpResult Probe(OrbitServer c)
        {
            return OrbitHttp.Send(c, Ca, "GET", "/api/health", null, null, null, 64 * 1024, 2000, 5000, null, null);
        }

        // Candidates: what was typed (or given as server=), then the default addresses (own subnet first).
        public List<OrbitServer> Candidates(string typed, bool typedOnly, out string error)
        {
            error = null;
            var list = new List<OrbitServer>();
            if (!string.IsNullOrWhiteSpace(typed))
            {
                string host; int port;
                if (!ServerAddress.TryParse(typed, out host, out port, out error)) return list;
                var ips = ServerAddress.Resolve(host);
                if (ips.Count == 0) { error = "The address '" + host + "' is not known on this network. Check it, or type the IP address."; return list; }
                foreach (var ip in ips) list.Add(new OrbitServer(ip, port, typed.Trim()));
                if (typedOnly) return list;
            }
            foreach (var s in ServerAddress.DefaultOrder(ServerAddress.LocalIPv4()))
                if (!list.Any(x => x.Ip.Equals(s.Ip) && x.Port == s.Port)) list.Add(s);
            return list;
        }

        // ------------------------------------------------------------------ install code -> setup information
        // This PC's device_key when Orbit is already installed (Setup again): the server records it with the package
        // download. A used-up code no longer works for the setup information or the package (security review B6); only
        // sending the details again (enroll, with this PC's identity) is still allowed, and never counted twice.
        public static string KnownDeviceKey()
        {
            try { var st = InstalledState.Load(); return st == null ? null : st.DeviceKey; }
            catch (Exception) { return null; }
        }

        // code null: no install code (IT switched codes off); only this PC's device_key, when known, is sent.
        static string CodeQuery(string code)
        {
            var parts = new List<string>();
            if (!string.IsNullOrEmpty(code)) parts.Add("code=" + Uri.EscapeDataString(code));
            string key = KnownDeviceKey();
            if (!string.IsNullOrEmpty(key)) parts.Add("device_key=" + Uri.EscapeDataString(key));
            return string.Join("&", parts.ToArray());
        }

        static string WithQuery(string path, string query) { return string.IsNullOrEmpty(query) ? path : path + "?" + query; }

        public SetupInfo GetInfo(OrbitServer server, string code)
        {
            Log.Info("Checking install code " + InstallCode.Mask(code) + " with " + server.Display);
            var r = OrbitHttp.Send(server, Ca, "GET", WithQuery("/api/setup/info", CodeQuery(code)), null, null, null, 1024 * 1024, 5000, 30000, null, null);
            if (!r.Ok) throw CodeError(r, "check the install code");
            SetupInfo info = ParseInfo(r.Text);
            Log.Info("Code accepted: " + info.CodeSummary + " Orbit " + info.OrbitVersion + ", package " + info.PackageVersion +
                     ", " + info.Branches.Count + " branches, consent version " + info.ConsentVersion);
            return CheckInfo(info, true);
        }

        // The install code switch (Admin > Install codes): asks Orbit for the setup information without a code. Null when
        // Orbit wants one (the switch is on: 403 code_required; or an Orbit server older than the switch, where the code
        // is a required field: 422): then the install code page comes next, as before.
        public SetupInfo InfoWithoutCode(OrbitServer server)
        {
            Log.Info("Asking " + server.Display + " whether an install code is needed");
            var r = OrbitHttp.Send(server, Ca, "GET", WithQuery("/api/setup/info", CodeQuery(null)), null, null, null, 1024 * 1024, 5000, 30000, null, null);
            if (!r.Ok)
            {
                if (r.Error == null && (r.ApiCode == "code_required" || r.Status == 403 || r.Status == 422))
                {
                    Log.Info("Orbit asks for an install code (HTTP " + r.Status + (r.ApiCode != null ? " " + r.ApiCode : "") + ")");
                    return null;
                }
                throw CodeError(r, "get the setup information");
            }
            SetupInfo info = ParseInfo(r.Text);
            if (info.CodeRequired)
            {
                Log.Info("Orbit asks for an install code");
                return null;
            }
            Log.Info("No install code needed (IT switched install codes off): Orbit " + info.OrbitVersion + ", package " + info.PackageVersion +
                     ", " + info.Branches.Count + " branches, consent version " + info.ConsentVersion);
            return CheckInfo(info, false);
        }

        static SetupInfo ParseInfo(string text)
        {
            try { return SetupInfo.Parse(text); }
            catch (Exception e) { throw new SetupError("The Orbit server sent an answer Setup doesn't understand. Tell IT (they may need a newer Orbit Setup).", "setup info: " + e.Message, ExitCodes.Failed); }
        }

        SetupInfo CheckInfo(SetupInfo info, bool withCode)
        {
            if (!info.HasPackage)
                throw new SetupError("The Orbit server has no installer package yet. Ask IT to upload a release (Admin > Agent updates > Releases).", "setup info: no package", ExitCodes.Failed);
            // Only a package IT signed on the host PC: checked before the person fills in anything.
            info.Release = ReleaseCheck.Check(info, UpdateKeys, Log);
            if (info.Branches.Count == 0)
                throw withCode
                    ? new SetupError("This install code allows no branch. Ask IT for another code.", "setup info: no branches", ExitCodes.CodeRefused)
                    : new SetupError("Orbit has no branch or room to choose yet. Ask IT to add them on the Locations page.", "setup info: no branches", ExitCodes.Failed);
            EnrollDetails.ApplyLimits(info.Limits);
            return info;
        }

        // The server's 422 code for a category ID it doesn't know (deleted meanwhile). The SetupError's Message is this
        // code, so the window can let the person choose again.
        public const string InvalidCategory = "invalid_category";
        // The server's 409 code when "Change details" would take an approved PC out of a category protected during market
        // hours (e.g. Trading): only IT changes that on the dashboard, and nothing of the request was saved.
        public const string CategoryLocked = "category_locked";

        // Plain English for the error answers of /api/setup/*.
        public SetupError CodeError(HttpResult r, string what)
        {
            if (r.Error != null)
            {
                Log.Error("Could not " + what + ": " + r.Error);
                return new SetupError("The connection to the Orbit server was lost (" + r.Error + "). Check the network, then try again.", r.Error, ExitCodes.NotFound);
            }
            string code = r.ApiCode;
            string detail = r.ApiDetail;
            Log.Error("Could not " + what + ": HTTP " + r.Status + " " + (code ?? "") + " " + (detail ?? ""));
            // The server's own words are written for the person at the PC; ours are the fallback.
            switch (code)
            {
                case "code_unknown": return new SetupError(detail ?? "This code is not right. Check it, or ask IT for a new one.", code, ExitCodes.CodeRefused);
                case "code_expired": return new SetupError(detail ?? "This code has expired. Ask IT for a new one.", code, ExitCodes.CodeRefused);
                case "code_used_up": return new SetupError(detail ?? "This code has already been used on as many PCs as it allows. Ask IT for a new one.", code, ExitCodes.CodeRefused);
                case "code_revoked": return new SetupError(detail ?? "IT has cancelled this code. Ask IT for a new one.", code, ExitCodes.CodeRefused);
                case "consent_required": return new SetupError((detail ?? "The permissions were not accepted.") + " Close Orbit Setup and run it again.", code, ExitCodes.Failed);
                case "invalid_room": return new SetupError(detail ?? "Choose a branch and a room from the list.", code, ExitCodes.BadArguments);
                case InvalidCategory: return new SetupError(detail ?? "Choose a category from the list.", code, ExitCodes.BadArguments);
                case "no_installer": return new SetupError(detail ?? "The Orbit server has no installer package yet. Ask IT to upload it.", code, ExitCodes.Failed);
                case "agent_identity_mismatch":
                    return new SetupError(detail ?? "This PC's Orbit identity does not match the one Orbit has for it. A super admin can reset it on the dashboard (Admin > Agent updates); then run Orbit Setup again.", code, ExitCodes.EnrollFailed);
                case "agent_auth_required":
                    return new SetupError("This PC's Orbit identity could not be sent correctly. Run Orbit Setup again; if it happens again, tell IT.", code, ExitCodes.EnrollFailed);
                case "setup_outdated":
                    return new SetupError(detail ?? "This Orbit Setup is too old for this Orbit server. Get the newest Orbit Setup and run it again.", code, ExitCodes.Failed);
            }
            if (r.Status == 404 && what == "check the install code") return new SetupError("This code is not right. Check it, or ask IT for a new one.", "HTTP 404", ExitCodes.CodeRefused);
            if (r.Status == 401 || r.Status == 403) return new SetupError("This code was not accepted" + (detail != null ? " (" + detail + ")" : "") + ". Ask IT for a new one.", "HTTP " + r.Status, ExitCodes.CodeRefused);
            if (r.Status == 429) return new SetupError(detail ?? "Too many tries in a short time. Wait a few minutes, then try again.", "HTTP 429", ExitCodes.Failed);
            if (r.Status == 422) return new SetupError("The Orbit server did not accept the details" + (detail != null ? ": " + detail : "") + ".", "HTTP 422", ExitCodes.BadArguments);
            if (r.Status >= 500) return new SetupError("The Orbit server has a problem right now (error " + r.Status + "). Try again in a few minutes, or tell IT.", "HTTP " + r.Status, ExitCodes.Failed);
            return new SetupError("The Orbit server answered with an error (" + r.Status + (detail != null ? ": " + detail : "") + ").", "HTTP " + r.Status, ExitCodes.Failed);
        }

        // ------------------------------------------------------------------ install
        // $step(text, percent 0-100) for the progress bar; $line(text) for the log box.
        public void Install(OrbitServer server, string code, SetupInfo info, Action<string, int> step, Action<string> line, Func<bool> cancel)
        {
            string run = null;
            try
            {
                step("Preparing\u2026", 1);
                run = SafeFiles.NewRunDir(Log);
                string zip = Path.Combine(run, "package.zip");

                // 1. Download (0-30 %)
                DownloadPackage(server, code, info, zip, step, line, cancel);

                // 2. Check (30-32 %): the size and hash the server named, and the signed release
                step("Checking the download\u2026", 30);
                string sha = CheckPackage(zip, info);
                line("Download checked (SHA-256 " + sha.Substring(0, 16) + "\u2026, signed by IT)");

                // 3. Extract (32-35 %)
                step("Unpacking\u2026", 32);
                string pkg = Path.Combine(run, "pkg");
                Directory.CreateDirectory(pkg);
                int files;
                try { files = PackageZip.Extract(zip, pkg); }
                catch (InvalidDataException e) { throw new SetupError("The package from the Orbit server is not safe to unpack. Tell IT.", e.Message, ExitCodes.InstallFailed); }
                File.Delete(zip);
                string script = Path.Combine(pkg, @"agent\installer\Install-Orbit.ps1");
                if (!File.Exists(script)) throw new SetupError("The package from the Orbit server is not an Orbit installer. Tell IT.", "no agent\\installer\\Install-Orbit.ps1 in the package", ExitCodes.InstallFailed);
                string ver = null;
                try { ver = File.ReadAllText(Path.Combine(pkg, @"agent\VERSION")).Trim(); } catch (Exception) { }
                Log.Info("Unpacked " + files + " files (agent " + (ver ?? "?") + ")");
                line("Unpacked " + files + " files (Orbit agent " + (ver ?? "?") + ")");

                // 4. Install-Orbit.ps1 (35-92 %)
                step("Installing Orbit (this takes a few minutes)\u2026", 35);
                var result = InstallerRun.Run(script, server, Log, delegate(string msg, int pct)
                {
                    line(msg);
                    if (pct >= 0) step(StepText(msg), 35 + pct * 57 / 100);
                }, TimeSpan.FromMinutes(30));
                Log.Info("Installer exit code " + result.ExitCode + ", finished OK line " + (result.SawOk ? "seen" : "not seen"));
                if (result.TimedOut) throw new SetupError("The installation took too long and was stopped. Restart the PC and run Orbit Setup again.", "Install-Orbit.ps1 timed out", ExitCodes.InstallFailed);
                if (result.ExitCode != 0 || !result.SawOk)
                {
                    string why = result.LastError ?? ("the installer stopped with code " + result.ExitCode);
                    throw new SetupError("Orbit could not be installed: " + why, why, ExitCodes.InstallFailed);
                }
            }
            finally
            {
                // The package holds the Zabbix key: never leave it behind.
                SafeFiles.RemoveRunDir(run, Log);
            }
        }

        // The package into `zip` (a new file); progress 2-30 %.
        public void DownloadPackage(OrbitServer server, string code, SetupInfo info, string zip, Action<string, int> step, Action<string> line, Func<bool> cancel)
        {
            step("Downloading Orbit (" + Mb(info.PackageSize) + ")…", 2);
            line("Downloading the Orbit package " + (info.PackageFilename ?? "") + " (" + Mb(info.PackageSize) + ") from " + server.Display);
            HttpResult r;
            int lastPct = -1;
            using (var fs = new FileStream(zip, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None))
            {
                r = OrbitHttp.Send(server, Ca, "GET", WithQuery("/api/setup/package", CodeQuery(code)), null, null, fs,
                    info.PackageSize, 5000, 60000,
                    delegate(long done, long total)
                    {
                        long t = total > 0 ? total : info.PackageSize;
                        int pct = t > 0 ? (int)(done * 100 / t) : 0;
                        if (pct != lastPct) { lastPct = pct; step("Downloading Orbit: " + pct + " %", 2 + pct * 28 / 100); }
                    }, cancel);
            }
            if (r.Error == "cancelled") throw new SetupError("Setup was stopped.", "cancelled during download", ExitCodes.Failed);
            if (!r.Ok) throw CodeError(r, "download the package");
        }

        // The downloaded file has the size and SHA-256 the server named, and is exactly the file the signed release
        // names. Returns its SHA-256.
        public string CheckPackage(string zip, SetupInfo info)
        {
            long size = new FileInfo(zip).Length;
            string sha;
            using (var fs = File.OpenRead(zip)) sha = OrbitHttp.Sha256Hex(fs);
            Log.Info("Package: " + size + " bytes, SHA-256 " + sha);
            if (size != info.PackageSize || sha != info.PackageSha256)
                throw new SetupError("The downloaded package is damaged (its size or checksum does not match). Try again; if it happens again, tell IT.",
                    "package size " + size + " / expected " + info.PackageSize + ", SHA-256 " + sha + " / expected " + info.PackageSha256, ExitCodes.InstallFailed);
            ReleaseCheck.CheckFile(zip, info.Release, Log);
            return sha;
        }

        static string StepText(string m)
        {
            if (m.StartsWith("Running msiexec", StringComparison.Ordinal)) return "Installing the monitoring agent\u2026";
            if (m.StartsWith("Zabbix", StringComparison.Ordinal)) return "Setting up the monitoring agent\u2026";
            if (m.StartsWith("Scheduled task", StringComparison.Ordinal) || m.StartsWith("Update", StringComparison.Ordinal)) return "Setting up automatic updates\u2026";
            if (m.StartsWith("Tray app", StringComparison.Ordinal)) return "Adding the Orbit icon\u2026";
            if (m.StartsWith("MeshCentral", StringComparison.Ordinal)) return "Setting up remote help\u2026";
            if (m.StartsWith(InstallerRun.OkLine, StringComparison.Ordinal)) return "Installed.";
            return "Installing Orbit\u2026";
        }

        static string Mb(long bytes)
        {
            if (bytes <= 0) return "? MB";
            return (bytes / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB";
        }

        // ------------------------------------------------------------------ enroll
        // Returns the server's message for the Done page ("Done. This PC is waiting ... under Pending ...").
        public string Enroll(OrbitServer server, string code, SetupInfo info, EnrollDetails d)
        {
            InstalledState st;
            try { st = InstalledState.Load(); }
            catch (Exception e) { throw new SetupError("Orbit is installed, but its settings file can't be read. Tell IT.", "installed.json: " + e.Message, ExitCodes.EnrollFailed); }
            if (st == null || string.IsNullOrEmpty(st.DeviceKey))
                throw new SetupError("Orbit is installed, but this PC's ID could not be read. The PC still appears in Orbit under Pending; IT can fill in the details there.",
                    "installed.json has no device_key", ExitCodes.EnrollFailed);
            // The update identity Install-Orbit.ps1 made (admin-only file; Setup runs as admin): it proves to Orbit that
            // these details come from this PC, so nobody else can send details or consent with its device_key (B1/B2).
            string identity = null;
            try { identity = InstalledState.UpdateIdentity(); }
            catch (Exception e) { Log.Warn("update-id.txt can't be read: " + e.Message); }
            d.Hostname = st.Hostname ?? Environment.MachineName;
            d.AgentVersion = st.Version;
            string message = SendEnroll(server, code, info, d, st.DeviceKey, identity);

            var pd = new PcDetails();
            pd.Hostname = d.Hostname;
            pd.Alias = d.Alias.Trim();
            pd.BranchId = d.Branch.Id; pd.BranchName = d.Branch.Name; pd.BranchCode = d.Branch.Code;
            pd.RoomId = d.Room.Id; pd.RoomName = d.Room.Name; pd.RoomCode = d.Room.Code;
            pd.AssignedUser = d.AssignedUser; pd.Department = d.Department; pd.AssetTag = d.AssetTag; pd.Notes = d.Notes;
            string oldProblem;
            SetCategory(pd, DetailsCategory(d, info.Categories, null, PcDetails.TryLoad(OrbitPaths.DetailsFile, out oldProblem)));
            pd.ConsentName = d.ConsentName.Trim();
            pd.ConsentAt = PcDetails.NowIso();
            pd.ConsentVersion = info.ConsentVersion ?? BuiltInConsent.Version;
            pd.ConsentTitle = info.ConsentTitle ?? BuiltInConsent.Title;
            pd.ConsentText = info.ConsentText.Count > 0 ? info.ConsentText : BuiltInConsent.Text;
            pd.ConsentSections = info.ConsentSections;
            pd.UpdatedAt = PcDetails.NowIso();
            pd.Source = "setup";
            SaveDetailsFile(pd);
            return message;
        }

        // POST /api/setup/enroll with "Authorization: Orbit-Agent <identity>" (the identity is never logged). Also used
        // by /selftest against the test server. Returns the server's message.
        public string SendEnroll(OrbitServer server, string code, SetupInfo info, EnrollDetails d, string deviceKey, string identity)
        {
            if (string.IsNullOrEmpty(identity))
                throw new SetupError("Orbit is installed, but this PC's Orbit identity could not be read, so its details were not sent. The PC still appears in Orbit under Pending; IT can fill in the details there.",
                    "no valid update identity in " + OrbitPaths.UpdateIdFile, ExitCodes.EnrollFailed);
            var body = EnrollBody(code, info, d, deviceKey);
            Log.Info("Sending this PC's details with its Orbit identity: alias '" + d.Alias.Trim() + "', branch " + d.Branch.Id + ", room " + d.Room.Id +
                CategoryLog(d) + ", consent by '" + d.ConsentName.Trim() + "'");
            byte[] json = new UTF8Encoding(false).GetBytes(Json.Write(body));
            var r = OrbitHttp.Send(server, Ca, "POST", "/api/setup/enroll", json, "Orbit-Agent " + identity, null, 1024 * 1024, 5000, 30000, null, null);
            if (!r.Ok)
            {
                var e = CodeError(r, "send the PC details");
                throw new SetupError("Orbit is installed, but the PC's details could not be sent: " + e.Plain +
                    " The PC still appears in Orbit under Pending; IT can fill in the details there.", e.Message, ExitCodes.EnrollFailed);
            }
            string message = null, state = null;
            try { object j = Json.Parse(r.Text); message = Json.Str(j, "message"); state = Json.Str(j, "state"); } catch (Exception) { }
            Log.Info("Details sent (state " + (state ?? "?") + "): " + (message ?? ""));
            return message;
        }

        // The JSON body of POST /api/setup/enroll (tested by /selftest).
        public static Dictionary<string, object> EnrollBody(string code, SetupInfo info, EnrollDetails d, string deviceKey)
        {
            var body = new Dictionary<string, object>();
            body["code"] = code;
            body["device_key"] = deviceKey;
            body["hostname"] = d.Hostname;
            body["alias"] = d.Alias.Trim();
            body["branch_id"] = d.Branch.Id;
            body["room_id"] = d.Room.Id;
            body["assigned_user"] = EnrollDetails.Opt(d.AssignedUser);
            body["department"] = EnrollDetails.Opt(d.Department);
            body["asset_tag"] = EnrollDetails.Opt(d.AssetTag);
            body["notes"] = EnrollDetails.Opt(d.Notes);
            AddCategory(body, d);
            // The server's access history shows which agent and which Orbit Setup sent the request (an older server
            // ignores both keys).
            if (d != null && !string.IsNullOrEmpty(d.AgentVersion)) body["agent_version"] = d.AgentVersion;
            body["setup_version"] = Version;
            var consent = new Dictionary<string, object>();
            consent["accepted"] = true;
            consent["name"] = d.ConsentName.Trim();
            consent["version"] = (info == null ? null : info.ConsentVersion) ?? BuiltInConsent.Version;
            body["consent"] = consent;
            return body;
        }

        // "category_id" only when the server offered categories (an older server never gets the key, and "Change details"
        // then keeps the PC's category); null = Not set.
        static void AddCategory(Dictionary<string, object> body, EnrollDetails d)
        {
            if (d == null || !d.CategoryOffered) return;
            body["category_id"] = d.Category == null ? null : (object)d.Category.Id;
        }

        static string CategoryLog(EnrollDetails d)
        {
            if (d == null || !d.CategoryOffered) return "";
            return ", category " + (d.Category == null ? "not set" : d.Category.Id.ToString(CultureInfo.InvariantCulture));
        }

        // The category details.json gets: the choice when categories were offered; else what Orbit answered (none when
        // its list is empty); else, from an older server that knows no categories, the one the old file had.
        public static CategoryItem DetailsCategory(EnrollDetails d, List<CategoryItem> serverList, long? serverId, PcDetails old)
        {
            if (d != null && d.CategoryOffered) return d.Category;
            if (serverList != null) return CategoryItem.ById(serverList, serverId);
            if (old != null && old.CategoryId != null) return new CategoryItem { Id = old.CategoryId.Value, Name = old.CategoryName };
            return null;
        }

        static void SetCategory(PcDetails pd, CategoryItem c)
        {
            pd.CategoryId = c == null ? (long?)null : c.Id;
            pd.CategoryName = c == null ? null : c.Name;
        }

        public void SaveDetailsFile(PcDetails pd)
        {
            try { SafeFiles.WriteDetails(pd); Log.Info("Wrote " + OrbitPaths.DetailsFile); }
            catch (Exception e) { Log.Warn("Could not write " + OrbitPaths.DetailsFile + ": " + e.Message); }
        }

        // ------------------------------------------------------------------ "Change details" (/details)
        public sealed class AgentContext
        {
            public List<OrbitServer> Servers = new List<OrbitServer>();
            public string DeviceKey, Identity, Hostname;
        }

        public AgentContext LoadAgentContext()
        {
            InstalledState st;
            try { st = InstalledState.Load(); }
            catch (Exception e) { throw new SetupError("Orbit's settings on this PC can't be read. Run Orbit Setup again.", "installed.json: " + e.Message, ExitCodes.Failed); }
            if (st == null) throw new SetupError("Orbit is not installed on this PC yet. Run Orbit Setup first.", "no installed.json", ExitCodes.Failed);
            if (string.IsNullOrEmpty(st.DeviceKey)) throw new SetupError("This PC's Orbit ID is missing. Run Orbit Setup again.", "no device_key", ExitCodes.Failed);
            string id = InstalledState.UpdateIdentity();
            if (id == null) throw new SetupError("This PC has no Orbit identity yet. Run Orbit Setup again.", "no update-id.txt", ExitCodes.Failed);

            // The CA the installer pinned for the update channel, else the one inside this program.
            try
            {
                if (File.Exists(OrbitPaths.PinnedCaFile))
                {
                    var pinned = new X509Certificate2(OrbitPaths.PinnedCaFile);
                    if (!string.IsNullOrEmpty(st.CaThumbprint) && !string.Equals(st.CaThumbprint, pinned.Thumbprint, StringComparison.OrdinalIgnoreCase))
                        Log.Warn("The pinned CA file does not match installed.json; using the CA inside Orbit Setup");
                    else Ca = pinned;
                }
            }
            catch (Exception e) { Log.Warn("Pinned CA: " + e.Message + "; using the CA inside Orbit Setup"); }

            string host; int port;
            if (!st.TryDashboard(out host, out port)) { host = "orbit"; port = ServerAddress.MainPort; }
            var ctx = new AgentContext { DeviceKey = st.DeviceKey, Identity = id, Hostname = st.Hostname ?? Environment.MachineName };
            foreach (var ip in ServerAddress.Resolve(host)) ctx.Servers.Add(new OrbitServer(ip, port, host));
            if (ctx.Servers.Count == 0)
                throw new SetupError("This PC can't find the Orbit server (the name '" + host + "' is unknown). Run Orbit Setup again.", "cannot resolve " + host, ExitCodes.NotFound);
            return ctx;
        }

        HttpResult AgentCall(AgentContext ctx, string method, string path, byte[] body)
        {
            HttpResult last = null;
            foreach (var s in ctx.Servers)
            {
                last = OrbitHttp.Send(s, Ca, method, path, body, "Orbit-Agent " + ctx.Identity, null, 1024 * 1024, 4000, 30000, null, null);
                if (last.Error == null) return last;
                Log.Warn(s.Display + ": " + last.Error);
            }
            return last;
        }

        // Plain English for the error answers of /api/agent/details (public for /selftest).
        public SetupError AgentError(HttpResult r, string what)
        {
            if (r.Error != null)
                return new SetupError("The Orbit server can't be reached right now (" + r.Error + "). Check the network, then try again.", r.Error, ExitCodes.NotFound);
            string code = r.ApiCode, detail = r.ApiDetail;
            Log.Error("Could not " + what + ": HTTP " + r.Status + " " + (code ?? "") + " " + (detail ?? ""));
            if (code == "agent_identity_unknown")
                return new SetupError(detail ?? "Orbit has no identity for this PC yet. Wait about 15 minutes after the installation, then try again.", code, ExitCodes.Failed);
            if (r.Status == 401 || r.Status == 403)
                return new SetupError("The Orbit server did not accept this PC's identity. IT can reset it on the dashboard (Agent updates page); then try again.", code, ExitCodes.Failed);
            if (r.Status == 404)
                return new SetupError("The Orbit server does not know this PC yet. It shows up a few minutes after installation; try again later.", code, ExitCodes.Failed);
            if (code == InvalidCategory)
                return new SetupError(detail ?? "Choose a category from the list.", code, ExitCodes.BadArguments);
            if (code == CategoryLocked)
                return new SetupError(detail ?? "This PC is protected during market hours. Only IT can change its category, on the Orbit dashboard.", code, ExitCodes.Failed);
            if (r.Status == 422)
                return new SetupError("The Orbit server did not accept the details" + (detail != null ? ": " + detail : "") + ".", code, ExitCodes.BadArguments);
            if (r.Status == 429) return new SetupError("Too many tries in a short time. Wait a minute, then try again.", "HTTP 429", ExitCodes.Failed);
            return new SetupError("The Orbit server answered with an error (" + r.Status + (detail != null ? ": " + detail : "") + ").", "HTTP " + r.Status, ExitCodes.Failed);
        }

        public AgentDetails LoadAgentDetails(AgentContext ctx)
        {
            Log.Info("Loading this PC's details from Orbit");
            var r = AgentCall(ctx, "GET", "/api/agent/details?device_key=" + Uri.EscapeDataString(ctx.DeviceKey), null);
            if (!r.Ok) throw AgentError(r, "load the PC details");
            var d = ParseAgentDetails(r.Text);
            EnrollDetails.ApplyLimits(d.Limits);
            return d;
        }

        // The answer of GET and POST /api/agent/details.
        public static AgentDetails ParseAgentDetails(string text)
        {
            object root;
            try { root = Json.Parse(text); }
            catch (Exception e) { throw new SetupError("The Orbit server sent an answer Setup doesn't understand. Tell IT.", e.Message, ExitCodes.Failed); }
            var d = new AgentDetails();
            d.Alias = Json.Str(root, "alias");
            d.BranchId = Json.Long(root, "branch_id");
            d.RoomId = Json.Long(root, "room_id");
            d.RequestedBranchId = Json.Long(root, "requested_branch_id");
            d.RequestedRoomId = Json.Long(root, "requested_room_id");
            d.AssignedUser = Json.Str(root, "assigned_user");
            d.Department = Json.Str(root, "department");
            d.AssetTag = Json.Str(root, "asset_tag");
            d.Notes = Json.Str(root, "notes");
            d.Branches = PlaceItem.ParseBranches(root);
            var consent = Json.Obj(root, "consent");
            d.ConsentBy = Json.Str(consent, "by");
            d.ConsentAt = Json.Str(consent, "at");
            d.ConsentVersion = Json.Str(consent, "version");
            var lim = Json.Obj(root, "limits");
            if (lim != null) foreach (var kv in lim) { long? n = Json.Long(lim, kv.Key); if (n != null && n.Value > 0) d.Limits[kv.Key] = n.Value; }
            d.CategoryId = Json.Long(root, "category_id");
            d.Categories = CategoryItem.Parse(root);
            return d;
        }

        // Returns what Orbit has now. An approved PC stays in its room: another room comes back as RequestedRoomId (IT
        // moves the PC on the dashboard).
        public AgentDetails SaveAgentDetails(AgentContext ctx, EnrollDetails d)
        {
            var body = DetailsBody(ctx.DeviceKey, d);
            Log.Info("Saving this PC's details: alias '" + d.Alias.Trim() + "', branch " + d.Branch.Id + ", room " + d.Room.Id + CategoryLog(d));
            var r = AgentCall(ctx, "POST", "/api/agent/details", new UTF8Encoding(false).GetBytes(Json.Write(body)));
            if (!r.Ok) throw AgentError(r, "save the PC details");
            AgentDetails now;
            try { now = ParseAgentDetails(r.Text); }
            catch (SetupError) { now = null; }
            Log.Info("Details saved" + (now != null && now.RequestedRoomId != null ? " (the room change waits for IT: room " + now.RequestedRoomId + ")" : ""));
            return now;
        }

        // The JSON body of POST /api/agent/details (tested by /selftest). Without categories to choose from there is no
        // "category_id": the server keeps the PC's category (like an older Setup).
        public static Dictionary<string, object> DetailsBody(string deviceKey, EnrollDetails d)
        {
            var body = new Dictionary<string, object>();
            body["device_key"] = deviceKey;
            body["alias"] = d.Alias.Trim();
            body["branch_id"] = d.Branch.Id;
            body["room_id"] = d.Room.Id;
            body["assigned_user"] = EnrollDetails.Opt(d.AssignedUser);
            body["department"] = EnrollDetails.Opt(d.Department);
            body["asset_tag"] = EnrollDetails.Opt(d.AssetTag);
            body["notes"] = EnrollDetails.Opt(d.Notes);
            AddCategory(body, d);
            return body;
        }

        // The branch and room Orbit has for this PC (an approved PC stays in its room until IT moves it, even when another
        // room was chosen here); null when the answer doesn't name one of its branches and rooms.
        public static PlaceItem[] ServerPlace(AgentDetails server)
        {
            if (server == null || server.BranchId == null || server.RoomId == null) return null;
            PlaceItem b = server.Branches.FirstOrDefault(x => x.Id == server.BranchId.Value);
            PlaceItem r = b == null ? null : b.Rooms.FirstOrDefault(x => x.Id == server.RoomId.Value);
            return b != null && r != null ? new[] { b, r } : null;
        }

        // details.json with what the server has now (its room, when it names one); the consent part of the old file is kept.
        public void RefreshDetailsFile(AgentContext ctx, EnrollDetails d, string source, AgentDetails server)
        {
            string problem;
            var old = PcDetails.TryLoad(OrbitPaths.DetailsFile, out problem);
            var pd = new PcDetails();
            pd.Hostname = ctx.Hostname;
            pd.Alias = d.Alias == null ? null : d.Alias.Trim();
            PlaceItem branch = d.Branch, room = d.Room;
            var place = ServerPlace(server);
            if (place != null) { branch = place[0]; room = place[1]; }
            if (branch != null) { pd.BranchId = branch.Id; pd.BranchName = branch.Name; pd.BranchCode = branch.Code; }
            if (room != null) { pd.RoomId = room.Id; pd.RoomName = room.Name; pd.RoomCode = room.Code; }
            pd.AssignedUser = d.AssignedUser; pd.Department = d.Department; pd.AssetTag = d.AssetTag; pd.Notes = d.Notes;
            SetCategory(pd, DetailsCategory(d, server == null ? null : server.Categories, server == null ? null : server.CategoryId, old));
            if (old != null && !string.IsNullOrEmpty(old.ConsentName))
            {
                pd.ConsentName = old.ConsentName; pd.ConsentAt = old.ConsentAt; pd.ConsentVersion = old.ConsentVersion;
                pd.ConsentTitle = old.ConsentTitle; pd.ConsentText = old.ConsentText; pd.ConsentSections = old.ConsentSections;
            }
            else if (server != null && !string.IsNullOrEmpty(server.ConsentBy))
            {
                // Installed before this file existed: who agreed and when, from Orbit (the text itself isn't sent).
                pd.ConsentName = server.ConsentBy; pd.ConsentAt = server.ConsentAt; pd.ConsentVersion = server.ConsentVersion;
            }
            pd.UpdatedAt = PcDetails.NowIso();
            pd.Source = source;
            SaveDetailsFile(pd);
        }
    }

    // Shown only when the Orbit server sends no permissions text (an older server).
    public static class BuiltInConsent
    {
        public const string Version = "builtin-1";
        public const string Title = "What IT can do on this PC";
        public static readonly List<string> Text = new List<string>
        {
            "IT can help you remotely: see and use this PC's screen, open a command window and copy files, with a notice on the screen while they are connected.",
            "IT can take a screenshot of what is on the screen.",
            "IT can restart or shut down this PC, with a warning first, and install or update software.",
            "IT can show a message on this PC.",
            "Orbit collects: hardware and software lists, network and security status, who signs in and when, work hours (active and idle time), time per app, printers, USB devices plugged in, and crashes.",
            "Orbit records copies: when, from which app, what kind and how big, and the names and sizes of files copied to USB drives; not the copied text, unless IT turns on a short preview.",
            "Orbit never records keystrokes, never reads chats, email or your files, and never records the screen all day."
        };
    }
}
