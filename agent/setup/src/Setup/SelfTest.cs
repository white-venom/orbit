// Orbit Setup /selftest: checks the parts that need no network, no admin rights and change nothing on the PC
// (a temp folder is used for the zip and log checks). Run by agent\tests\Test-SetupBuild.ps1.
// Prints "PASS name" / "FAIL name: detail" lines and "SELFTEST OK" or "SELFTEST FAILED"; exit code 0 or 1.
//   /certs=<folder>  also checks the Orbit root CA pinning with test certificates made by the test script.
using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net.Security;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text;
using Orbit.Shared;

namespace Orbit.Setup
{
    public static class SelfTest
    {
        static int pass, fail;
        static TextWriter outw;

        [DllImport("wtsapi32.dll")]
        static extern void WTSFreeMemory(IntPtr memory);

        static void Check(string name, bool ok, string detail)
        {
            if (ok) { pass++; outw.WriteLine("PASS " + name); }
            else { fail++; outw.WriteLine("FAIL " + name + (detail != null ? ": " + detail : "")); }
        }

        static void Throws(string name, Action a)
        {
            try { a(); Check(name, false, "no error"); }
            catch (Exception) { Check(name, true, null); }
        }

        const string SampleInfo = @"{
  ""orbit"": {""version"": ""0.3.0""},
  ""code"": {""label"": ""Accounts \u2019new PCs\u2019"", ""expires_at"": ""2026-10-05T12:00:00Z"", ""uses_left"": 3},
  ""branches"": [
    {""id"": 1, ""name"": ""Head office"", ""code"": ""HO"", ""rooms"": [{""id"": 10, ""name"": ""Server room"", ""code"": ""SR""}, {""id"": 11, ""name"": ""Dealing room"", ""code"": ""R2""}]},
    {""id"": 2, ""name"": ""Kolkata branch"", ""code"": ""KOL"", ""rooms"": [{""id"": 20, ""name"": ""Front office"", ""code"": null}]}
  ],
  ""defaults"": {""branch_id"": 1, ""room_id"": 11},
  ""consent"": {""version"": ""2026-09-30"", ""title"": ""Before Orbit is installed on this PC"",
    ""sections"": [{""title"": ""What IT can do on this PC"", ""items"": [""Connect to this PC to help you."", ""Take a picture of the screen when it is needed.""]},
                   {""title"": ""What Orbit never does"", ""items"": [""It never records what you type.""]}],
    ""text"": [""Connect to this PC to help you."", ""Take a picture of the screen when it is needed."", ""It never records what you type.""],
    ""agree"": ""I have read this, and I agree.""},
  ""limits"": {""alias"": 64, ""assigned_user"": 120, ""department"": 80, ""asset_tag"": 64, ""notes"": 2000, ""consent_name"": 120},
  ""package"": {""version"": ""0.2.4"", ""sha256"": ""0123456789ABCDEF0123456789abcdef0123456789abcdef0123456789abcdef"", ""size_bytes"": 22000000, ""filename"": ""Orbit-Agent-Installer-0.2.4.zip""}
}";

        public static int Run(SetupOptions opts)
        {
            outw = Console.Out;
            outw.WriteLine("Orbit Setup " + SetupEngine.Version + " self-test");
            try { RunAll(opts); }
            catch (Exception e) { Check("self-test ran to the end", false, e.ToString()); }
            outw.WriteLine(fail == 0 ? "SELFTEST OK (" + pass + " checks)" : "SELFTEST FAILED (" + fail + " of " + (pass + fail) + " checks)");
            outw.Flush();
            return fail == 0 ? 0 : 1;
        }

        static void RunAll(SetupOptions opts)
        {
            // ---- the embedded Orbit root CA
            X509Certificate2 ca = null;
            try { ca = SetupEngine.EmbeddedCa(); } catch (Exception e) { Check("embedded root CA loads", false, e.Message); }
            if (ca != null)
            {
                Check("embedded root CA loads", true, null);
                outw.WriteLine("INFO root CA " + ca.Subject + " thumbprint " + ca.Thumbprint + " valid until " + ca.NotAfter.ToString("yyyy-MM-dd"));
                bool isCa = ca.Extensions.OfType<X509BasicConstraintsExtension>().Any(x => x.CertificateAuthority);
                Check("embedded root CA is a self-signed CA", ca.Subject == ca.Issuer && isCa, ca.Subject);
                Check("embedded root CA has no private key", !ca.HasPrivateKey, null);
                Check("embedded root CA is valid now", ca.NotBefore <= DateTime.Now && ca.NotAfter > DateTime.Now, ca.NotAfter.ToString("u"));
            }

            // ---- the update keys signed releases are checked with
            List<UpdateKey> keys = null;
            try { keys = ReleaseCheck.EmbeddedKeys(); } catch (Exception e) { Check("update keys: built in and valid", false, e.Message); }
            if (keys != null)
            {
                Check("update keys: built in and valid", keys.Count > 0 && keys.All(k => k.Modulus.Length * 8 >= 3072), null);
                outw.WriteLine("INFO update keys " + string.Join(", ", keys.Select(k => k.KeyId).ToArray()));
            }

            // ---- setup information from the server
            SetupInfo info = SetupInfo.Parse(SampleInfo);
            Check("info: Orbit version", info.OrbitVersion == "0.3.0", info.OrbitVersion);
            Check("info: code label with \\u escape", info.CodeLabel == "Accounts \u2019new PCs\u2019", info.CodeLabel);
            Check("info: uses left", info.CodeUsesLeft == 3, null);
            Check("info: branches and rooms", info.Branches.Count == 2 && info.Branches[0].Rooms.Count == 2 && info.Branches[1].Rooms[0].Code == null, null);
            Check("info: defaults", info.DefaultBranchId == 1 && info.DefaultRoomId == 11, null);
            Check("info: consent", info.ConsentVersion == "2026-09-30" && info.ConsentText.Count == 3 && info.ConsentTitle != null && info.ConsentAgree == "I have read this, and I agree.", null);
            Check("info: consent sections", info.ConsentSections.Count == 2 && info.ConsentSections[0].Items.Count == 2 && info.ConsentSections[1].Title == "What Orbit never does", null);
            string rendered = ConsentSection.Render(info.ConsentSections, info.ConsentText);
            Check("info: consent shown with section titles and bullets", rendered.StartsWith("What IT can do on this PC\r\n\u2022  Connect") && rendered.Contains("\r\n\r\nWhat Orbit never does\r\n\u2022  It never"), rendered);
            Check("info: server limits", info.Limits["notes"] == 2000 && info.Limits["alias"] == 64, null);
            Check("info: package (SHA-256 lower-cased)", info.HasPackage && info.PackageSize == 22000000 && info.PackageSha256 == info.PackageSha256.ToLowerInvariant(), info.PackageSha256);
            Check("info: code summary", info.CodeSummary.Contains("3 PCs left"), info.CodeSummary);
            var noPkg = SetupInfo.Parse(@"{""branches"": [], ""package"": {""sha256"": ""xyz"", ""size_bytes"": 5}}");
            Check("info: a bad package is refused", !noPkg.HasPackage, null);
            Throws("info: not JSON is refused", () => SetupInfo.Parse("<html>"));
            Throws("info: a JSON list is refused", () => SetupInfo.Parse("[1,2]"));

            // ---- branch and room lookup (ID, code or name, any case)
            Check("place: by ID", PlaceItem.Find(info.Branches, "2").Name == "Kolkata branch", null);
            Check("place: by code", PlaceItem.Find(info.Branches, "ho").Id == 1, null);
            Check("place: by name", PlaceItem.Find(info.Branches[0].Rooms, "dealing ROOM").Id == 11, null);
            Check("place: unknown", PlaceItem.Find(info.Branches, "Mumbai") == null, null);
            Check("place: a room of another branch is not found", PlaceItem.Find(info.Branches[1].Rooms, "11") == null, null);

            // ---- install code
            Check("code: dashes and case", InstallCode.Normalize("k7p-4qx-m2") == "K7P4QXM2", InstallCode.Normalize("k7p-4qx-m2"));
            Check("code: spaces", InstallCode.Normalize("  K7P 4QX M2 ") == "K7P4QXM2", null);
            Check("code: long dash from a chat app", InstallCode.Normalize("K7P\u20134QX\u2013M2") == "K7P4QXM2", null);
            Check("code: too short", InstallCode.Normalize("AB-1") == null, null);
            Check("code: other characters", InstallCode.Normalize("K7P-4QX-M2!") == null && InstallCode.Normalize("K7P/4QX") == null, null);
            Check("code: non-Latin letters", InstallCode.Normalize("\u041A7P-4QX-M2") == null, null);
            Check("code: empty", InstallCode.Normalize("") == null && InstallCode.Normalize(null) == null, null);
            Check("code: masked in the log", InstallCode.Mask("K7P4QXM2") == "K7P-***", InstallCode.Mask("K7P4QXM2"));

            // ---- the install code switch (Admin > Install codes) and the code box's own dashes
            Check("no code: a code is needed when the server doesn't say (an Orbit server older than the switch)", info.CodeRequired, null);
            var off = SetupInfo.Parse(@"{""code_required"": false, ""code"": null, ""branches"": []}");
            Check("no code: no code is needed when IT switched codes off", !off.CodeRequired && off.CodeLabel == null && off.CodeUsesLeft == null, null);
            Check("no code: a code is needed while the switch is on", SetupInfo.Parse(@"{""code_required"": true}").CodeRequired, null);
            int cc;
            string fmt = InstallCode.FormatTyped("k7p4qxm2", 8, out cc);
            Check("code box: the dashes come by themselves", fmt == "K7P-4QX-M2" && cc == 10, fmt + " @" + cc);
            fmt = InstallCode.FormatTyped("K7P4", 4, out cc);
            Check("code box: the 4th character brings the first dash", fmt == "K7P-4" && cc == 5, fmt + " @" + cc);
            fmt = InstallCode.FormatTyped(" k7p 4qx-m2 ", 12, out cc);
            Check("code box: a pasted code with spaces or dashes keeps the shape", fmt == "K7P-4QX-M2", fmt);
            fmt = InstallCode.FormatTyped("K7P-4QX-M2X9", 12, out cc);
            Check("code box: nothing beyond the code's 8 letters and digits", fmt == "K7P-4QX-M2" && cc == 10 && InstallCode.TypedLength == 10, fmt + " @" + cc);
            fmt = InstallCode.FormatTyped("K7P-4QX9-M2", 8, out cc);
            Check("code box: the cursor stays after the letter just typed", fmt == "K7P-4QX-9M" && cc == 9, fmt + " @" + cc);
            fmt = InstallCode.FormatTyped("K7P-", 4, out cc);
            Check("code box: a dash typed by hand is dropped", fmt == "K7P" && cc == 3, fmt + " @" + cc);

            // ---- addresses
            string host; int port; string err;
            Check("address: plain IP", ServerAddress.TryParse("192.168.5.67", out host, out port, out err) && host == "192.168.5.67" && port == 8443, err);
            Check("address: name and test port", ServerAddress.TryParse("orbit:9443", out host, out port, out err) && host == "orbit" && port == 9443, err);
            Check("address: pasted link", ServerAddress.TryParse(" https://10.1.2.3:8443/get ", out host, out port, out err) && host == "10.1.2.3" && port == 8443, err);
            Check("address: other port refused", !ServerAddress.TryParse("10.1.2.3:80", out host, out port, out err) && err.Contains("8443"), err);
            Check("address: junk refused", !ServerAddress.TryParse("my server!", out host, out port, out err), null);
            Check("address: empty refused", !ServerAddress.TryParse("  ", out host, out port, out err), null);
            var local = new List<KeyValuePair<System.Net.IPAddress, System.Net.IPAddress>>
            {
                new KeyValuePair<System.Net.IPAddress, System.Net.IPAddress>(System.Net.IPAddress.Parse("192.168.72.40"), System.Net.IPAddress.Parse("255.255.255.0"))
            };
            var order = ServerAddress.DefaultOrder(local, null);
            Check("address: own subnet first", order.Count == 2 && order[0].Ip.ToString() == "192.168.72.67" && order[1].Ip.ToString() == "192.168.5.67", string.Join(",", order.Select(s => s.Display).ToArray()));
            Check("address: default order without a match", ServerAddress.DefaultOrder(new List<KeyValuePair<System.Net.IPAddress, System.Net.IPAddress>>(), null)[0].Ip.ToString() == "192.168.5.67", null);
            // Request 137: the search of the own network (private /22 to /30 only, never this PC).
            Func<string, string, List<KeyValuePair<System.Net.IPAddress, System.Net.IPAddress>>> net = (ip, mask) =>
                new List<KeyValuePair<System.Net.IPAddress, System.Net.IPAddress>> { new KeyValuePair<System.Net.IPAddress, System.Net.IPAddress>(System.Net.IPAddress.Parse(ip), System.Net.IPAddress.Parse(mask)) };
            var s24 = ServerAddress.SearchHosts(net("192.168.2.40", "255.255.255.0"));
            Check("search: own /24 = 253 addresses, not this PC", s24.Count == 253 && s24[0].ToString() == "192.168.2.1" && s24[252].ToString() == "192.168.2.254" && !s24.Any(a => a.ToString() == "192.168.2.40"), s24.Count.ToString());
            Check("search: /16 and public networks are not searched", ServerAddress.SearchHosts(net("10.1.2.3", "255.255.0.0")).Count == 0 && ServerAddress.SearchHosts(net("8.8.8.40", "255.255.255.0")).Count == 0, null);
            var s30 = ServerAddress.SearchHosts(net("172.16.0.1", "255.255.255.252"));
            Check("search: /30 = the one other address", s30.Count == 1 && s30[0].ToString() == "172.16.0.2", null);
            var lst = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Parse("127.0.0.3"), 0);
            lst.Start();
            int lp = ((System.Net.IPEndPoint)lst.LocalEndpoint).Port;
            var openNow = ServerAddress.OpenOn(new List<System.Net.IPAddress> { System.Net.IPAddress.Parse("127.0.0.3"), System.Net.IPAddress.Parse("127.0.0.4") }, lp, 600);
            lst.Stop();
            Check("search: the quick TCP check finds the one that listens", openNow.Count == 1 && openNow[0].ToString() == "127.0.0.3", string.Join(",", openNow.Select(a => a.ToString()).ToArray()));
            // PCs on other networks: the built-in public address comes last, after both office addresses.
            var outside = ServerAddress.DefaultOrder(local, "203.0.113.10");
            Check("address: public address last (other networks)", outside.Count == 3 && outside[2].Ip.ToString() == "203.0.113.10" && outside[2].Port == 8443 && outside[0].Ip.ToString() == "192.168.72.67",
                string.Join(",", outside.Select(s => s.Display).ToArray()));
            Check("address: public address with its port", ServerAddress.PublicCandidates("https://203.0.113.10:8443/").Count == 1, null);
            Check("address: unusable public address ignored", ServerAddress.PublicCandidates("203.0.113.10:80").Count == 0 && ServerAddress.PublicCandidates("  ").Count == 0
                && ServerAddress.DefaultOrder(local, "not an address!").Count == 2, null);
            Check("address: public address file (comments, BOM, first line)", ServerAddress.ParsePublicAddressFile(((char)0xFEFF) + "# office static IP\r\n\r\n203.0.113.10\r\n198.51.100.1\r\n") == "203.0.113.10"
                && ServerAddress.ParsePublicAddressFile("# only a comment\n") == null && ServerAddress.ParsePublicAddressFile(null) == null, null);
            Check("address: an office address is never added twice", ServerAddress.DefaultOrder(local, "192.168.5.67").Count == 2, null);
            string builtIn = ServerAddress.EmbeddedPublicAddress();
            outw.WriteLine("INFO public address built in: " + (builtIn ?? "(none: office networks only)"));

            // ---- command line and orbit-setup.ini
            var o = SetupOptions.Parse(new[] { "/quiet", "/code=k7p-4qx-m2", "-branch=HO", "--room=R2", "/notes=\"Front desk PC\"", "/agree-name=Pankaj Kumar" }, null);
            Check("args: switches and values", o.Quiet && o.Code == "k7p-4qx-m2" && o.Branch == "HO" && o.Room == "R2" && o.Notes == "Front desk PC" && o.AgreeName == "Pankaj Kumar" && o.Errors.Count == 0,
                string.Join("; ", o.Errors.ToArray()));
            var bad = SetupOptions.Parse(new[] { "/colour=blue", "/code", "stray" }, null);
            Check("args: unknown, empty and stray arguments are errors", bad.Errors.Count == 3, string.Join("; ", bad.Errors.ToArray()));
            var ini = SetupOptions.ParseIni("; Orbit Setup settings\r\n[orbit]\r\ncode = K7P-4QX-M2\r\n# comment\r\nserver=192.168.72.67\r\ndepartment=\"Accounts\"\r\nnot a setting\r\n=nokey\r\n");
            Check("ini: values, comments, sections, quotes", ini.Count == 3 && ini["CODE"] == "K7P-4QX-M2" && ini["server"] == "192.168.72.67" && ini["department"] == "Accounts",
                string.Join(",", ini.Select(kv => kv.Key + "=" + kv.Value).ToArray()));
            var merged = new SetupOptions();
            foreach (var kv in ini) merged.Apply(kv.Key, kv.Value, "ini");
            merged = SetupOptions.Parse(new[] { "/department=Dealing" }, merged);
            Check("ini: the command line wins", merged.Code == "K7P-4QX-M2" && merged.Department == "Dealing" && merged.Server == "192.168.72.67", null);
            var unk = new SetupOptions();
            unk.Apply("colour", "blue", "ini");
            Check("ini: unknown keys are warnings", unk.Warnings.Count == 1 && unk.Errors.Count == 0, null);

            // ---- orbit-setup.ini only from a pendrive or a CD (security review B3)
            string why;
            Check("ini rule: read from a pendrive or a CD", SetupOptions.IniAllowedOn(DriveType.Removable, out why) && SetupOptions.IniAllowedOn(DriveType.CDRom, out why), why);
            Check("ini rule: not from a folder on this PC (Downloads) or a network drive",
                !SetupOptions.IniAllowedOn(DriveType.Fixed, out why) && why.Contains("pendrive") && !SetupOptions.IniAllowedOn(DriveType.Network, out why), why);
            Check("ini rule: not next to this copy (a temp folder on a fixed disk)", !SetupOptions.IniAllowed(Path.GetTempPath(), out why), why);
            Check("ini rule: not from a share", !SetupOptions.IniAllowed(@"\\server\share\Orbit", out why), why);

            // ---- DLLs only from System32 (B3): this program runs elevated from Downloads, where users can add files
            var dllAttr = typeof(Program).Assembly.GetCustomAttributes(typeof(DefaultDllImportSearchPathsAttribute), false).OfType<DefaultDllImportSearchPathsAttribute>().FirstOrDefault();
            Check("dll: Orbit Setup's own imports load from System32 only (assembly attribute)", dllAttr != null && dllAttr.Paths == DllImportSearchPath.System32, dllAttr == null ? "no attribute" : dllAttr.Paths.ToString());
            Check("dll: the whole process loads DLLs from System32 only (SetDefaultDllDirectories, first thing in Main)", Program.DllSearchSystem32Only, null);
            string dllErr = null;
            try { WTSFreeMemory(IntPtr.Zero); SafeFiles.TrustedOwner(SafeFiles.Admins.Value); }
            catch (Exception e) { dllErr = e.GetType().Name + ": " + e.Message; }
            Check("dll: Windows DLLs still load that way (wtsapi32, netapi32)", dllErr == null, dllErr);

            // ---- folders (B7): never inside a folder a normal user could have made
            string programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            Check("folders: the package is unpacked under Program Files (users can't create anything there)",
                OrbitPaths.SetupTempRoot.StartsWith(programFiles + "\\", StringComparison.OrdinalIgnoreCase) && !OrbitPaths.SetupTempRoot.StartsWith(OrbitPaths.DataDir, StringComparison.OrdinalIgnoreCase), OrbitPaths.SetupTempRoot);
            string me;
            using (var id = WindowsIdentity.GetCurrent()) me = id.User.Value;
            Check("folders: trusted owners are SYSTEM, Administrators and this account, not Users",
                SafeFiles.TrustedOwner(SafeFiles.System.Value) && SafeFiles.TrustedOwner(SafeFiles.Admins.Value) && SafeFiles.TrustedOwner(me) && !SafeFiles.TrustedOwner(SafeFiles.Users.Value) && !SafeFiles.TrustedOwner(null), null);
            string asideRoot = Path.Combine(Path.GetTempPath(), "orbit-setup-aside-" + Guid.NewGuid().ToString("N").Substring(0, 8));
            try
            {
                string userMade = Path.Combine(asideRoot, "Orbit");
                Directory.CreateDirectory(Path.Combine(userMade, "setup"));
                File.WriteAllText(Path.Combine(userMade, "update-id.txt"), "planted");
                string aside = SafeFiles.MoveAside(userMade);
                Check("folders: a folder a user made is moved aside (Orbit.old-<time>), not locked in place",
                    !Directory.Exists(userMade) && File.Exists(Path.Combine(aside, "update-id.txt")) && Path.GetFileName(aside).StartsWith("Orbit.old-", StringComparison.Ordinal), aside);
            }
            catch (Exception e) { Check("folders: a folder a user made is moved aside (Orbit.old-<time>), not locked in place", false, e.Message); }
            finally { try { Directory.Delete(asideRoot, true); } catch (Exception) { } }

            // ---- enroll needs the PC's identity (B1/B2): without it nothing is sent
            try
            {
                new SetupEngine(new SetupLog(), ca).SendEnroll(new OrbitServer(System.Net.IPAddress.Loopback, 9, "x"), "K7P4QXM2", info,
                    new EnrollDetails { Alias = "Front desk", Branch = info.Branches[0], Room = info.Branches[0].Rooms[0], ConsentName = "Pankaj" }, "KEY-1", null);
                Check("enroll: without the PC's identity nothing is sent", false, "sent");
            }
            catch (SetupError e) { Check("enroll: without the PC's identity nothing is sent", e.ExitCode == ExitCodes.EnrollFailed && e.Plain.Contains("identity"), e.Plain); }

            // ---- details checks
            var d = new EnrollDetails { Alias = " ", Branch = null, Room = null, ConsentName = "" };
            Check("details: required fields", d.Problems(true).Count == 4, string.Join(" | ", d.Problems(true).ToArray()));
            d = new EnrollDetails { Alias = "Front desk", Branch = info.Branches[0], Room = info.Branches[0].Rooms[1], ConsentName = "Pankaj", Department = new string('x', 81) };
            Check("details: length limits", d.Problems(true).Count == 1, string.Join(" | ", d.Problems(true).ToArray()));

            // ---- JSON
            var dict = new Dictionary<string, object>();
            dict["s"] = "quote \" back \\ line\n tab\t ctrl\u0001 \u00E9 \u2028";
            dict["n"] = 42L;
            dict["f"] = 1.5;
            dict["b"] = true;
            dict["z"] = null;
            dict["l"] = new List<object> { 1, "two", false };
            string js = Json.Write(dict);
            object back = Json.Parse(js);
            Check("json: round trip", Json.Str(back, "s") == (string)dict["s"] && Json.Long(back, "n") == 42 && Json.Bool(back, "b") && Json.List(back, "l").Count == 3 && Json.Str(back, "z") == null, js);
            Check("json: numbers", Json.Parse("[-5, 3.25, 1e3]") is List<object> && (long)((List<object>)Json.Parse("[-5]"))[0] == -5, null);
            Throws("json: trailing text refused", () => Json.Parse("{} x"));
            Throws("json: unterminated string refused", () => Json.Parse("{\"a\": \"b"));
            Throws("json: deep nesting refused", () => Json.Parse(new string('[', 200) + new string(']', 200)));
            Check("json: byte order mark accepted", Json.Obj(Json.Parse("\uFEFF{\"a\":1}")) != null, null);

            // ---- details.json model
            var pd = new PcDetails { Hostname = "PC-01", Alias = "Front desk", BranchId = 1, BranchName = "Head office", BranchCode = "HO", RoomId = 11, RoomName = "Dealing room", RoomCode = "R2",
                                     AssignedUser = "Pankaj", Department = " ", ConsentName = "Pankaj Kumar", ConsentAt = "2026-09-30T10:00:00Z", ConsentVersion = "2026-09-30",
                                     ConsentText = new List<string> { "a", "b" }, UpdatedAt = "2026-09-30T10:00:00Z", Source = "setup" };
            var pd2 = PcDetails.FromJson(pd.ToJson());
            Check("details.json: round trip", pd2.Alias == "Front desk" && pd2.BranchDisplay == "Head office (HO)" && pd2.RoomId == 11 && pd2.Department == null && pd2.ConsentText.Count == 2 && pd2.ConsentName == "Pankaj Kumar", pd.ToJson());
            string pj = pd.ToJson();
            Check("details.json: holds no secrets", !pj.Contains("install_code") && !pj.Contains("device_key") && !pj.Contains("identity") && !pj.Contains("psk"), pj);

            // ---- PC categories (optional): parsing, request bodies, details.json, preselection, refusals
            CategoryChecks(info, ca);

            // ---- HTTP answers (read in 3-byte pieces, so header and chunk edges fall anywhere)
            var r1 = Read("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\n\r\n{\"ok\":true}", 1000);
            Check("http: content-length body", r1.Status == 200 && r1.Text == "{\"ok\":true}" && r1.Headers["content-type"] == "application/json", r1.Error);
            var r2 = Read("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n6;ext=1\r\n world\r\n0\r\n\r\n", 1000);
            Check("http: chunked body", r2.Text == "hello world", r2.Text);
            var r3 = Read(Resp("403 Forbidden", "{\"detail\": \"This code has expired\", \"code\": \"code_expired\"}"), 1000);
            Check("http: API error code and detail", r3.Status == 403 && r3.ApiCode == "code_expired" && r3.ApiDetail == "This code has expired", r3.Text + r3.Error);
            var r4 = Read(Resp("422 Unprocessable Entity", "{\"detail\": [{\"msg\": \"alias too long\"}]}"), 1000);
            Check("http: validation error detail", r4.ApiDetail == "alias too long", r4.Text);
            Throws("http: a body larger than allowed is refused", () => Read("HTTP/1.1 200 OK\r\nContent-Length: 20000000\r\n\r\nxx", 1000, true));
            Throws("http: a cut-off body is refused", () => Read("HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nabc", 1000, true));
            Throws("http: not HTTP is refused", () => Read("SSH-2.0-OpenSSH\r\n\r\n", 1000, true));
            var sink = new MemoryStream();
            var r5 = new HttpResult();
            OrbitHttp.ReadResponse(new Trickle("HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nPK\u0003\u0004"), r5, sink, 4, null, null);
            Check("http: download goes to the file, not memory", sink.Length == 4 && r5.Body == null && r5.BodyLength == 4, null);
            var sink2 = new MemoryStream();
            var r6 = new HttpResult();
            OrbitHttp.ReadResponse(new Trickle("HTTP/1.1 404 Not Found\r\nContent-Length: 2\r\n\r\n{}"), r6, sink2, 100, null, null);
            Check("http: an error answer is never written to the download file", sink2.Length == 0 && r6.Text == "{}", null);

            // ---- zip paths
            string root = @"C:\Program Files\Orbit\setup-temp\run-x\pkg";
            Check("zip: normal path", PackageZip.SafeTarget(root, "agent/installer/Install-Orbit.ps1") == root + @"\agent\installer\Install-Orbit.ps1", null);
            Check("zip: folder entry", PackageZip.SafeTarget(root, "agent/bin/") == root + @"\agent\bin", null);
            foreach (string evil in new[] { "../evil.ps1", "agent/../../evil.ps1", "agent\\..\\..\\evil.ps1", "/abs/evil.ps1", "C:/Windows/evil.ps1", "C:evil.ps1",
                                            "agent/file.txt:stream", "agent/CON", "agent/nul.txt", "agent/dot./x", "agent/./x", "agent//x", "", "agent/a*b" })
            {
                string e2 = evil;
                Throws("zip: refused '" + evil + "'", () => PackageZip.SafeTarget(root, e2));
            }

            // ---- zip extraction in a temp folder (nothing is written outside it)
            string tmp = Path.Combine(Path.GetTempPath(), "orbit-setup-selftest-" + Guid.NewGuid().ToString("N").Substring(0, 8));
            try
            {
                Directory.CreateDirectory(tmp);
                string good = Path.Combine(tmp, "good.zip");
                MakeZip(good, new[] { "agent/VERSION", "agent/installer/Install-Orbit.ps1", "README-INSTALL.txt" });
                string dest = Path.Combine(tmp, "out");
                Directory.CreateDirectory(dest);
                int n = PackageZip.Extract(good, dest);
                Check("zip: extracts a normal package", n == 3 && File.Exists(Path.Combine(dest, @"agent\installer\Install-Orbit.ps1")), n.ToString());
                string evilZip = Path.Combine(tmp, "evil.zip");
                MakeZip(evilZip, new[] { "agent/ok.txt", "../escaped.txt" });
                string dest2 = Path.Combine(tmp, "out2");
                Directory.CreateDirectory(dest2);
                bool refused = false;
                try { PackageZip.Extract(evilZip, dest2); } catch (InvalidDataException) { refused = true; }
                Check("zip: a package with '..' is refused before anything is written",
                    refused && !File.Exists(Path.Combine(tmp, "escaped.txt")) && !File.Exists(Path.Combine(dest2, @"agent\ok.txt")), null);
                string dupZip = Path.Combine(tmp, "dup.zip");
                MakeZip(dupZip, new[] { "agent/a.txt", "agent/A.txt" });
                string dest3 = Path.Combine(tmp, "out3");
                Directory.CreateDirectory(dest3);
                Throws("zip: the same file twice is refused", () => PackageZip.Extract(dupZip, dest3));

                // ---- following install.log
                string logf = Path.Combine(tmp, "install.log");
                File.WriteAllText(logf, "old line\r\n", new UTF8Encoding(true));
                var tail = new LogTail(logf, new FileInfo(logf).Length);
                File.AppendAllText(logf, "2026-09-30 10:15:03 [INFO] Role: pc\r\n2026-09-30 10:15:04 [INFO] Data fol");
                var got1 = tail.ReadNew();
                File.AppendAllText(logf, "der ready with ACLs\r\n2026-09-30 10:20:00 [INFO] === Orbit install finished OK ===\r\n");
                var got2 = tail.ReadNew();
                Check("install.log: only new, whole lines", got1.Count == 1 && got1[0].EndsWith("Role: pc") && got2.Count == 2 && got2[0].EndsWith("Data folder ready with ACLs"),
                    string.Join(" | ", got1.Concat(got2).ToArray()));
                Check("install.log: progress steps", InstallerRun.Percent("Role: pc") == 8 && InstallerRun.Percent(InstallerRun.OkLine) == 100 && InstallerRun.Percent("something else") == -1, null);
            }
            finally
            {
                try { Directory.Delete(tmp, true); } catch (Exception) { }
            }

            // ---- certificate pinning (with test certificates from the test script)
            if (!string.IsNullOrEmpty(opts.CertsDir)) CertChecks(opts.CertsDir);
            else outw.WriteLine("INFO certificate pinning checks skipped (no /certs=<folder>)");

            // ---- signed releases (test releases from the test script, signed with a test key built into this EXE)
            if (!string.IsNullOrEmpty(opts.CertsDir) && keys != null && Directory.Exists(Path.Combine(opts.CertsDir, "release")))
                ReleaseChecks(Path.Combine(opts.CertsDir, "release"), keys);
            else outw.WriteLine("INFO signed release checks skipped (no /certs=<folder>\\release)");

            // ---- real TLS + HTTP against the test script's local server (loopback only)
            if (!string.IsNullOrEmpty(opts.TlsTest) && !string.IsNullOrEmpty(opts.CertsDir)) LiveChecks(opts.TlsTest, opts.CertsDir);

            // ---- the window, drawn page by page (sample data; nothing runs)
            if (!string.IsNullOrEmpty(opts.RenderDir))
            {
                System.Windows.Forms.Application.EnableVisualStyles();
                System.Windows.Forms.Application.SetCompatibleTextRenderingDefault(false);
                int pages = SetupForm.RenderPages(new SetupEngine(new SetupLog(), ca), info, opts.RenderDir, outw);
                Check("window: every page drawn", pages == 12, pages + " pictures");
                // T11: "Allow PC Helper in your antivirus", once per antivirus (antivirus\ subfolder).
                Check("antivirus: the page drawn for every antivirus", SetupForm.AntivirusPagesDrawn == AntivirusStep.Products.Count, SetupForm.AntivirusPagesDrawn + " pictures");
            }
            // T11: the antivirus page's rules (no window): defender.json, when it is shown, products, steps, pictures.
            foreach (var c in AntivirusStep.SelfChecks()) Check(c.Item1, c.Item2, c.Item3);
            foreach (var c in PreInstallAv.SelfChecks()) Check(c.Item1, c.Item2, c.Item3);
        }

        // PC categories (server contract: "categories" in GET /api/setup/info and GET /api/agent/details, "category_id"
        // in both POSTs). "category_id" goes out only when the server offered categories; null = Not set.
        static void CategoryChecks(SetupInfo info, X509Certificate2 ca)
        {
            var ci = SetupInfo.Parse(@"{""branches"": [], ""categories"": [
                {""id"": 3, ""name"": ""Trading"", ""color"": ""blue""}, {""id"": 1, ""name"": "" Accounts "", ""color"": ""green""}, {""id"": 7, ""name"": ""IT""},
                {""name"": ""no id""}, {""id"": 8, ""name"": """"}, {""id"": 3, ""name"": ""Trading again""}]}");
            Check("category: parsed in the server's order (bad and repeated entries skipped)",
                ci.HasCategories && ci.Categories.Count == 3 && ci.Categories[0].Id == 3 && ci.Categories[0].Name == "Trading" && ci.Categories[0].Color == "blue" &&
                ci.Categories[1].Name == "Accounts" && ci.Categories[2].Id == 7,
                string.Join(", ", (ci.Categories ?? new List<CategoryItem>()).Select(c => c.Id + "=" + c.Name).ToArray()));
            var older = SetupInfo.Parse(@"{""branches"": []}");
            Check("category: an older server sends no list (the field is hidden)", older.Categories == null && !older.HasCategories, null);
            var none = SetupInfo.Parse(@"{""branches"": [], ""categories"": []}");
            Check("category: an empty list hides the field", none.Categories != null && none.Categories.Count == 0 && !none.HasCategories, null);
            Check("category: a value that is not a list is ignored", SetupInfo.Parse(@"{""categories"": {""id"": 1, ""name"": ""IT""}}").Categories == null, null);

            // Request bodies.
            Func<CategoryItem, bool, EnrollDetails> det = (c, offered) => new EnrollDetails
            {
                Hostname = "PC-01", Alias = "Front desk", Branch = new PlaceItem { Id = 1, Name = "Head office" }, Room = new PlaceItem { Id = 10, Name = "Server room" },
                ConsentName = "Pankaj", Category = c, CategoryOffered = offered
            };
            var plain = SetupEngine.EnrollBody("K7P4QXM2", older, det(null, older.HasCategories), "KEY-1");
            Check("category: enroll sends no category_id when the server offered none", !plain.ContainsKey("category_id") && !Json.Write(plain).Contains("category"), Json.Write(plain));
            var chosen = SetupEngine.EnrollBody("K7P4QXM2", ci, det(ci.Categories[2], ci.HasCategories), "KEY-1");
            Check("category: enroll sends the chosen category_id", object.Equals(chosen["category_id"], 7L) && Json.Long(Json.Parse(Json.Write(chosen)), "category_id") == 7, Json.Write(chosen));
            var notSet = SetupEngine.EnrollBody("K7P4QXM2", ci, det(null, ci.HasCategories), "KEY-1");
            Check("category: Not set is sent as null", notSet.ContainsKey("category_id") && notSet["category_id"] == null && Json.Write(notSet).Contains("\"category_id\":null"), Json.Write(notSet));
            // The access history: Setup's own version always, the installed agent's when installed.json has it.
            var withAgent = det(null, false);
            withAgent.AgentVersion = "0.3.2";
            var versions = SetupEngine.EnrollBody("K7P4QXM2", older, withAgent, "KEY-1");
            Check("enroll sends the agent and Setup versions", object.Equals(versions["agent_version"], "0.3.2") && object.Equals(versions["setup_version"], SetupEngine.Version)
                && !plain.ContainsKey("agent_version") && object.Equals(plain["setup_version"], SetupEngine.Version), Json.Write(versions));

            var agent = SetupEngine.ParseAgentDetails(@"{""alias"": ""Front desk"", ""branch_id"": 1, ""room_id"": 10, ""category_id"": 3,
                ""categories"": [{""id"": 3, ""name"": ""Trading""}, {""id"": 7, ""name"": ""IT""}]}");
            Check("category: Change details reads the PC's category and the list", agent.CategoryId == 3 && agent.HasCategories && agent.Categories.Count == 2 &&
                CategoryItem.ById(agent.Categories, agent.CategoryId).Name == "Trading", null);
            var oldAgent = SetupEngine.ParseAgentDetails(@"{""alias"": ""Front desk"", ""branch_id"": 1, ""room_id"": 10}");
            var keep = SetupEngine.DetailsBody("KEY-1", det(null, oldAgent.HasCategories));
            Check("category: Change details omits category_id when the server sent no categories (the PC keeps its category)",
                oldAgent.Categories == null && oldAgent.CategoryId == null && !keep.ContainsKey("category_id"), Json.Write(keep));
            var set = SetupEngine.DetailsBody("KEY-1", det(agent.Categories[1], agent.HasCategories));
            var clear = SetupEngine.DetailsBody("KEY-1", det(null, agent.HasCategories));
            Check("category: Change details sets (ID) or clears (null) the category", object.Equals(set["category_id"], 7L) && clear.ContainsKey("category_id") && clear["category_id"] == null,
                Json.Write(set) + " " + Json.Write(clear));

            // details.json.
            var pd = new PcDetails { Hostname = "PC-01", Alias = "Dealer 4", CategoryId = 3, CategoryName = "Trading", UpdatedAt = "2026-10-05T10:00:00Z", Source = "setup" };
            var back = PcDetails.FromJson(pd.ToJson());
            Check("category: details.json round trip with a category", back.CategoryId == 3 && back.CategoryName == "Trading" && pd.ToJson().Contains("\"category\":{\"id\":3,\"name\":\"Trading\"}"), pd.ToJson());
            var noCat = new PcDetails { Alias = "Dealer 4" };
            var back2 = PcDetails.FromJson(noCat.ToJson());
            var before = PcDetails.FromJson(@"{""format"": 1, ""alias"": ""Dealer 4""}");
            var odd = PcDetails.FromJson(@"{""alias"": ""Dealer 4"", ""category"": ""Trading""}");
            Check("category: details.json without a category (null, a file from before categories, a bad value)",
                noCat.ToJson().Contains("\"category\":null") && back2.CategoryId == null && back2.CategoryName == null && before.CategoryId == null && odd.CategoryId == null && odd.CategoryName == null,
                noCat.ToJson());

            // What Setup preselects, and what details.json gets.
            var had = new PcDetails { CategoryId = 7, CategoryName = "IT" };
            var gone = new PcDetails { CategoryId = 99, CategoryName = "Old" };
            Check("category: a fresh PC starts at Not set", CategoryItem.Preselect(ci.Categories, null, null) == null, null);
            Check("category: Setup again preselects this PC's category while it is still in the list",
                CategoryItem.Preselect(ci.Categories, null, had) == ci.Categories[2] && CategoryItem.Preselect(ci.Categories, null, gone) == null && CategoryItem.Preselect(none.Categories, null, had) == null, null);
            var withOpt = SetupOptions.Parse(new[] { "/quiet", "/category=Trading" }, null);
            Check("category: /category= by ID or name wins; none = Not set; unknown falls back",
                withOpt.Errors.Count == 0 && withOpt.Category == "Trading" && CategoryItem.Preselect(ci.Categories, "trading", had).Id == 3 && CategoryItem.Preselect(ci.Categories, "1", had).Id == 1 &&
                CategoryItem.Preselect(ci.Categories, "none", had) == null && CategoryItem.Preselect(ci.Categories, "Mumbai", had) == ci.Categories[2],
                string.Join("; ", withOpt.Errors.ToArray()));
            Check("category: details.json follows the choice, else Orbit's answer, else (an older server) the old file",
                SetupEngine.DetailsCategory(det(ci.Categories[0], true), agent.Categories, 7, had).Id == 3 &&
                SetupEngine.DetailsCategory(det(null, true), agent.Categories, 7, had) == null &&
                SetupEngine.DetailsCategory(det(null, false), agent.Categories, 7, had).Name == "IT" &&
                SetupEngine.DetailsCategory(det(null, false), new List<CategoryItem>(), null, had) == null &&
                SetupEngine.DetailsCategory(det(null, false), null, null, had).Id == 7 &&
                SetupEngine.DetailsCategory(det(null, false), null, null, null) == null, null);

            // A category deleted meanwhile: the server's 422 words, and a code the window recognises.
            var engine = new SetupEngine(new SetupLog(), ca);
            var refused = new HttpResult { Status = 422, Body = Encoding.UTF8.GetBytes("{\"detail\": \"Choose a category from the list.\", \"code\": \"invalid_category\"}") };
            var ce = engine.CodeError(refused, "send the PC details");
            Check("category: a deleted category (422 invalid_category) shows the server's words", ce.Plain == "Choose a category from the list." && ce.Message == SetupEngine.InvalidCategory &&
                ce.ExitCode == ExitCodes.BadArguments, ce.Plain + " / " + ce.Message);
            var ae = engine.AgentError(refused, "save the PC details");
            Check("category: Change details shows the server's words for a deleted category (422 invalid_category)",
                ae.Plain == "Choose a category from the list." && ae.Message == SetupEngine.InvalidCategory, ae.Plain + " / " + ae.Message);

            // A PC protected during market hours can't leave its category from "Change details" (409 category_locked, nothing
            // saved): the server's own words are shown, with a plain fallback when it sends none.
            string lockedWords = "This PC is protected during market hours (category \\\"Trading\\\"). Only IT can change its category, on the Orbit dashboard.";
            var locked = new HttpResult { Status = 409, Body = Encoding.UTF8.GetBytes("{\"detail\": \"" + lockedWords + "\", \"code\": \"category_locked\"}") };
            var le = engine.AgentError(locked, "save the PC details");
            var bare = engine.AgentError(new HttpResult { Status = 409, Body = Encoding.UTF8.GetBytes("{\"code\": \"category_locked\"}") }, "save the PC details");
            Check("category: Change details shows the server's words when a protected PC can't leave its category (409 category_locked)",
                le.Plain == lockedWords.Replace("\\\"", "\"") && le.Message == SetupEngine.CategoryLocked && !le.Plain.Contains("(409") &&
                bare.Message == SetupEngine.CategoryLocked && bare.Plain.Contains("Only IT can change its category"), le.Plain + " / " + bare.Plain);

            // The window drawings show the Category field.
            info.Categories = ci.Categories;
        }

        static void CertChecks(string dir)
        {
            Func<string, X509Certificate2> load = n => new X509Certificate2(Path.Combine(dir, n));
            var ca = load("ca.crt");
            var other = load("other-ca.crt");
            var inter = load("inter-ca.crt");
            var leaf = load("leaf.crt");
            var leafOther = load("leaf-other.crt");
            var leafInter = load("leaf-inter.crt");
            var leafSelf = load("leaf-self.crt");
            string why;
            Check("tls: a certificate from the Orbit root CA is accepted", OrbitHttp.CheckChain(leaf, null, ca, out why), why);
            Check("tls: through an intermediate CA is accepted", OrbitHttp.CheckChain(leafInter, new[] { inter }, ca, out why), why);
            Check("tls: another CA is refused", !OrbitHttp.CheckChain(leafOther, new[] { other }, ca, out why), why);
            Check("tls: a self-signed 'orbit' certificate is refused", !OrbitHttp.CheckChain(leafSelf, null, ca, out why), why);
            Check("tls: the right chain with the wrong pin is refused", !OrbitHttp.CheckChain(leaf, new[] { ca }, other, out why), why);
            Check("tls: an intermediate from another CA is refused", !OrbitHttp.CheckChain(leafInter, new[] { inter }, other, out why), why);
            Check("tls: a name mismatch is refused", !OrbitHttp.Validate(leaf, null, SslPolicyErrors.RemoteCertificateNameMismatch, ca, out why), why);
            Check("tls: no certificate is refused", !OrbitHttp.Validate(null, null, SslPolicyErrors.RemoteCertificateNotAvailable, ca, out why), why);
            Check("tls: untrusted-root flag alone is fine (the pin decides)", OrbitHttp.Validate(leaf, null, SslPolicyErrors.RemoteCertificateChainErrors, ca, out why), why);
        }

        // The test package the test script signed a release for: 1.5 MB of (i % 251), like the test server sends.
        internal static byte[] Pattern(int length, int mod)
        {
            byte[] b = new byte[length];
            for (int i = 0; i < b.Length; i++) b[i] = (byte)(i % mod);
            return b;
        }

        static SetupInfo Offer(byte[] payload)
        {
            return new SetupInfo
            {
                PackageVersion = "9.9.9",
                PackageFilename = "Orbit-Agent-Installer-9.9.9.zip",
                PackageSize = payload.Length,
                PackageSha256 = ReleaseCheck.Sha256Hex(payload)
            };
        }

        static void Refused(string name, SetupInfo info, IList<UpdateKey> keys, string plain)
        {
            try { ReleaseCheck.Check(info, keys, null); Check(name, false, "accepted"); }
            catch (SetupError e) { Check(name, e.Plain == plain && e.ExitCode == ExitCodes.InstallFailed, e.Plain + " / " + e.Message); }
        }

        // <dir>: signed.json + signed.sig (the test key), other.sig (a key not built in), tampered.json (signed.json
        // changed after signing), wrongsha.json + wrongsha.sig (signed, but for other bytes).
        static void ReleaseChecks(string dir, List<UpdateKey> keys)
        {
            Func<string, byte[]> bytes = n => File.ReadAllBytes(Path.Combine(dir, n));
            Func<string, string> text = n => File.ReadAllText(Path.Combine(dir, n));
            byte[] payload = Pattern(1500000, 251);

            var ok = Offer(payload);
            ok.ReleaseJson = bytes("signed.json");
            ok.ReleaseSig = text("signed.sig");
            ReleaseInfo r = null;
            string err = null;
            try { r = ReleaseCheck.Check(ok, keys, null); } catch (SetupError e) { err = e.Message; }
            Check("release: a release signed with a built-in key is accepted", r != null && r.Sha256 == ok.PackageSha256 && r.KeyId != null, err);

            string wire = "{\"branches\": [], \"package\": {\"version\": \"9.9.9\", \"sha256\": \"" + ok.PackageSha256 + "\", \"size_bytes\": 1500000, " +
                "\"filename\": \"Orbit-Agent-Installer-9.9.9.zip\", \"release\": {\"json_b64\": \"" + Convert.ToBase64String(ok.ReleaseJson) +
                "\", \"sig\": " + Json.Write(ok.ReleaseSig) + "}}}";
            var parsed = SetupInfo.Parse(wire);
            Check("release: read from the setup information (exact bytes)", parsed.ReleaseJson != null && parsed.ReleaseJson.SequenceEqual(ok.ReleaseJson) && parsed.ReleaseSig == ok.ReleaseSig, null);

            Refused("release: a package without a release (an old-style upload) is refused", Offer(payload), keys, ReleaseCheck.NotSigned);
            var t = Offer(payload);
            t.ReleaseJson = bytes("tampered.json");
            t.ReleaseSig = text("signed.sig");
            Refused("release: release.json changed after signing is refused", t, keys, ReleaseCheck.NotSigned);
            var o = Offer(payload);
            o.ReleaseJson = ok.ReleaseJson;
            o.ReleaseSig = text("other.sig");
            Refused("release: a release signed with a key not built in is refused", o, keys, ReleaseCheck.NotSigned);
            var w = Offer(payload);
            w.ReleaseJson = bytes("wrongsha.json");
            w.ReleaseSig = text("wrongsha.sig");
            Refused("release: a signed release for another file is refused", w, keys, ReleaseCheck.Mismatch);
            var v = Offer(payload);
            v.PackageVersion = "9.9.8";
            v.ReleaseJson = ok.ReleaseJson;
            v.ReleaseSig = ok.ReleaseSig;
            Refused("release: a signed release for another version is refused", v, keys, ReleaseCheck.Mismatch);
            try { ReleaseCheck.Check(ok, new List<UpdateKey>(), null); Check("release: a Setup without update keys refuses", false, "accepted"); }
            catch (SetupError e) { Check("release: a Setup without update keys refuses", e.Plain.Contains("built without the update key"), e.Plain); }
            // B12: never an older release than this Setup (the test release is 9.9.9).
            try { ReleaseCheck.Check(ok, keys, null, "10.0.0"); Check("release: a signed release older than this Orbit Setup is refused", false, "accepted"); }
            catch (SetupError e) { Check("release: a signed release older than this Orbit Setup is refused", e.Plain == ReleaseCheck.TooOld && e.Message.Contains("9.9.9") && e.ExitCode == ExitCodes.InstallFailed, e.Plain + " / " + e.Message); }
            string sameErr = null;
            try { ReleaseCheck.Check(ok, keys, null, "9.9.9"); } catch (SetupError e) { sameErr = e.Message; }
            Check("release: the same version as this Orbit Setup is accepted", sameErr == null, sameErr);
            Check("release: versions compare as numbers",
                ReleaseCheck.CompareVersions("0.2.10", "0.2.9") > 0 && ReleaseCheck.CompareVersions("0.2.5", "0.2.5") == 0 && ReleaseCheck.CompareVersions("0.2.4", "0.2.5") < 0 &&
                ReleaseCheck.CompareVersions("1.0", "0.0.1") < 0 && ReleaseCheck.CompareVersions("0.2.5", null) > 0, null);

            // The downloaded file against the release.
            string tmp = Path.Combine(Path.GetTempPath(), "orbit-setup-release-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".zip");
            try
            {
                File.WriteAllBytes(tmp, payload);
                string ferr = null;
                try { ReleaseCheck.CheckFile(tmp, r, null); } catch (SetupError e) { ferr = e.Message; }
                Check("release: the downloaded file matches the signed release", r != null && ferr == null, ferr);
                payload[123456] ^= 0xFF;
                File.WriteAllBytes(tmp, payload);
                try { ReleaseCheck.CheckFile(tmp, r, null); Check("release: a changed download is refused", false, "accepted"); }
                catch (SetupError e) { Check("release: a changed download is refused", e.Plain == ReleaseCheck.Mismatch, e.Plain); }
            }
            finally { try { File.Delete(tmp); } catch (Exception) { } }
        }

        // The test server (agent\tests\Test-SetupBuild.ps1, Node on 127.0.0.1) uses an ECDSA chain like Caddy's:
        // test root -> intermediate -> leaf "orbit". It reports the name (SNI) and Host header it received.
        static void LiveChecks(string hostPort, string dir)
        {
            int c = hostPort.LastIndexOf(':');
            var srv = new OrbitServer(System.Net.IPAddress.Parse(hostPort.Substring(0, c)), int.Parse(hostPort.Substring(c + 1)), hostPort);
            var ca = new X509Certificate2(Path.Combine(dir, "ec-ca.crt"));
            var other = new X509Certificate2(Path.Combine(dir, "other-ca.crt"));

            var r = OrbitHttp.Send(srv, ca, "GET", "/api/health", null, null, null, 65536, 3000, 10000, null, null);
            Check("live: HTTPS to an IP with the pinned root (ECDSA, via an intermediate)", r.Ok && Json.Str(Json.Parse(r.Text), "status") == "ok", r.Error ?? r.Status.ToString());
            if (r.Ok)
            {
                object j = Json.Parse(r.Text);
                Check("live: the name sent is 'orbit' (SNI) and Host is orbit:<port>", Json.Str(j, "sni") == "orbit" && Json.Str(j, "host") == "orbit:" + srv.Port, r.Text);
                Check("live: TLS 1.2 or newer", (Json.Str(j, "tls") ?? "").StartsWith("TLSv1.", StringComparison.Ordinal) && Json.Str(j, "tls") != "TLSv1.1", Json.Str(j, "tls"));
            }
            var bad = OrbitHttp.Send(srv, other, "GET", "/api/health", null, null, null, 65536, 3000, 10000, null, null);
            Check("live: another pinned root is refused", !bad.Ok && bad.TlsRejected && bad.Error != null, bad.Error);

            var sink = new MemoryStream();
            long last = 0;
            var pkg = OrbitHttp.Send(srv, ca, "GET", "/api/setup/package?code=K7P4QXM2", null, null, sink, 2000000, 3000, 10000, delegate(long d, long t) { last = d; }, null);
            byte[] expect = new byte[1500000];
            for (int i = 0; i < expect.Length; i++) expect[i] = (byte)(i % 251);
            sink.Position = 0;
            string got = OrbitHttp.Sha256Hex(sink);
            string want = OrbitHttp.Sha256Hex(new MemoryStream(expect));
            Check("live: a chunked 1.5 MB download arrives whole (progress, SHA-256)", pkg.Ok && sink.Length == 1500000 && got == want && last == 1500000, pkg.Error + " " + sink.Length);
            var small = OrbitHttp.Send(srv, ca, "GET", "/api/setup/package?code=K7P4QXM2", null, null, new MemoryStream(), 1000000, 3000, 10000, null, null);
            Check("live: a download larger than announced is stopped", !small.Ok && small.Error != null, small.Error);

            var body = new Dictionary<string, object>();
            body["code"] = "K7P4QXM2";
            body["alias"] = "Front desk \"2\"";
            body["notes"] = "line 1\nline 2 \u00E9";
            var post = OrbitHttp.Send(srv, ca, "POST", "/api/setup/enroll", new UTF8Encoding(false).GetBytes(Json.Write(body)), null, null, 65536, 3000, 10000, null, null);
            var echo = post.Ok ? Json.Obj(Json.Parse(post.Text), "got") : null;
            Check("live: POST JSON arrives as sent (UTF-8, quotes, new lines)", echo != null && Json.Str(echo, "alias") == "Front desk \"2\"" && Json.Str(echo, "notes") == "line 1\nline 2 \u00E9"
                && Json.Str(Json.Parse(post.Text), "ctype") == "application/json", post.Error ?? post.Text);
            var nf = OrbitHttp.Send(srv, ca, "GET", "/api/setup/info?code=NOPE00", null, null, null, 65536, 3000, 10000, null, null);
            Check("live: an API error answer is read (status and code)", nf.Status == 404 && nf.ApiCode == "code_unknown", nf.Error ?? nf.Text);
            var redirect = OrbitHttp.Send(srv, ca, "GET", "/redirect", null, null, null, 65536, 3000, 10000, null, null);
            Check("live: redirects are not followed", redirect.Status == 302 && !redirect.Ok, redirect.Status.ToString());

            var engine = new SetupEngine(new SetupLog(), ca);
            var fr = engine.Find(new List<OrbitServer> { srv }, null);
            Check("live: Find picks the server that answers like Orbit", fr.Server == srv && fr.Version == "9.9.9", string.Join(" | ", fr.Tries.ToArray()));
            engine.Ca = other;
            var fr2 = engine.Find(new List<OrbitServer> { srv }, null);
            Check("live: Find reports a server with the wrong certificate", fr2.Server == null && fr2.TlsRejectedAt == srv.Display, string.Join(" | ", fr2.Tries.ToArray()));

            // Signed releases through the real client: the server offers a release per test code (setup-test-server.js).
            if (!Directory.Exists(Path.Combine(dir, "release"))) return;
            var eng = new SetupEngine(new SetupLog(), ca);
            SetupInfo si = null;
            string err = null;
            try { si = eng.GetInfo(srv, "SIGNED01"); } catch (SetupError e) { err = e.Plain + " / " + e.Message; }
            Check("live: a package with a signed release is accepted", si != null && si.Release != null, err);
            if (si != null)
            {
                string tmp = Path.Combine(Path.GetTempPath(), "orbit-setup-dl-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".zip");
                try
                {
                    eng.DownloadPackage(srv, "SIGNED01", si, tmp, (s, p) => { }, s => { }, null);
                    string sha = eng.CheckPackage(tmp, si);
                    Check("live: the download is the file the signed release names", sha == si.Release.Sha256, null);
                }
                catch (SetupError e) { Check("live: the download is the file the signed release names", false, e.Message); }
                finally { try { File.Delete(tmp); } catch (Exception) { } }
            }
            foreach (var c2 in new[] { new[] { "UNSIGNED1", "live: a package without a signed release is refused" },
                                       new[] { "TAMPERED1", "live: a release changed after signing is refused" } })
            {
                try { eng.GetInfo(srv, c2[0]); Check(c2[1], false, "accepted"); }
                catch (SetupError e) { Check(c2[1], e.Plain == ReleaseCheck.NotSigned, e.Plain + " / " + e.Message); }
            }
            // B12 through the real client: a release older than this Setup (0.0.1) is refused before anything is downloaded.
            try { eng.GetInfo(srv, "OLDREL01"); Check("live: a signed release older than this Orbit Setup is refused", false, "accepted"); }
            catch (SetupError e) { Check("live: a signed release older than this Orbit Setup is refused", e.Plain == ReleaseCheck.TooOld, e.Plain + " / " + e.Message); }
            // Enroll sends the PC's identity (B1/B2); an identity Orbit doesn't accept stops with a clear message.
            var who = new EnrollDetails { Hostname = "PC-01", Alias = "Front desk", Branch = new PlaceItem { Id = 1, Name = "Head office" }, Room = new PlaceItem { Id = 10, Name = "Server room" }, ConsentName = "Pankaj" };
            var consentInfo = new SetupInfo { ConsentVersion = "2026-09-30" };
            string id = string.Concat(Enumerable.Repeat("c3", 32));
            string sent = null, sendErr = null;
            try { sent = eng.SendEnroll(srv, "IDCHECK1", consentInfo, who, "KEY-1", id); } catch (SetupError e) { sendErr = e.Plain + " / " + e.Message; }
            Check("live: enroll sends the PC's identity (Authorization: Orbit-Agent <id>)", sent == "auth=Orbit-Agent " + id, sendErr ?? sent);
            try { eng.SendEnroll(srv, "MISMATCH1", consentInfo, who, "KEY-1", id); Check("live: an identity Orbit refuses stops enroll with a clear message", false, "accepted"); }
            catch (SetupError e)
            {
                Check("live: an identity Orbit refuses stops enroll with a clear message",
                    e.ExitCode == ExitCodes.EnrollFailed && e.Plain.Contains("super admin can reset") && e.Plain.StartsWith("Orbit is installed, but", StringComparison.Ordinal), e.Plain);
            }

            // The info and its release match, but the server then sends other bytes: the download check refuses it.
            string swapTmp = Path.Combine(Path.GetTempPath(), "orbit-setup-dl-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".zip");
            try
            {
                var sw = eng.GetInfo(srv, "SWAPPED01");
                eng.DownloadPackage(srv, "SWAPPED01", sw, swapTmp, (s, p) => { }, s => { }, null);
                eng.CheckPackage(swapTmp, sw);
                Check("live: a package swapped after signing is refused", false, "accepted");
            }
            catch (SetupError e) { Check("live: a package swapped after signing is refused", e.ExitCode == ExitCodes.InstallFailed, e.Plain); }
            finally { try { File.Delete(swapTmp); } catch (Exception) { } }

            // The install code switch through the real client: on, Setup asks for a code (403 code_required); switched off
            // (the test server's /test/no-code), it goes on without one: info, package and enroll with no code.
            SetupInfo nc = null;
            string ncErr = null;
            try { nc = eng.InfoWithoutCode(srv); } catch (SetupError e) { ncErr = e.Plain + " / " + e.Message; }
            Check("live: no code: a code is asked while the switch is on", nc == null && ncErr == null, ncErr);
            var switchOff = OrbitHttp.Send(srv, ca, "POST", "/test/no-code?on=1", new byte[0], null, null, 65536, 3000, 10000, null, null);
            try
            {
                try { nc = eng.InfoWithoutCode(srv); } catch (SetupError e) { ncErr = e.Plain + " / " + e.Message; }
                Check("live: no code: Setup goes on without one when IT switched codes off",
                    switchOff.Ok && nc != null && !nc.CodeRequired && nc.Release != null && nc.Branches.Count == 1, ncErr ?? switchOff.Error ?? switchOff.Text);
                if (nc != null)
                {
                    string ncTmp = Path.Combine(Path.GetTempPath(), "orbit-setup-dl-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".zip");
                    try
                    {
                        eng.DownloadPackage(srv, null, nc, ncTmp, (s, p) => { }, s => { }, null);
                        Check("live: no code: the package downloads without a code", eng.CheckPackage(ncTmp, nc) == nc.Release.Sha256, null);
                    }
                    catch (SetupError e) { Check("live: no code: the package downloads without a code", false, e.Message); }
                    finally { try { File.Delete(ncTmp); } catch (Exception) { } }
                    string ncSent = null, ncSendErr = null;
                    try { ncSent = eng.SendEnroll(srv, null, consentInfo, who, "KEY-1", id); } catch (SetupError e) { ncSendErr = e.Plain + " / " + e.Message; }
                    Check("live: no code: enroll sends the details with no code", ncSent == "code=none", ncSendErr ?? ncSent);
                }
            }
            finally { OrbitHttp.Send(srv, ca, "POST", "/test/no-code?on=0", new byte[0], null, null, 65536, 3000, 10000, null, null); }
        }

        static void MakeZip(string path, string[] names)
        {
            using (var fs = new FileStream(path, FileMode.CreateNew))
            using (var z = new ZipArchive(fs, ZipArchiveMode.Create))
            {
                foreach (string n in names)
                {
                    var e = z.CreateEntry(n);
                    using (var s = new StreamWriter(e.Open())) s.Write("x");
                }
            }
        }

        static string Resp(string status, string body)
        {
            return "HTTP/1.1 " + status + "\r\nContent-Type: application/json\r\nContent-Length: " + Encoding.UTF8.GetByteCount(body) + "\r\n\r\n" + body;
        }

        static HttpResult Read(string raw, long max, bool throwErrors = false)
        {
            var r = new HttpResult();
            try { OrbitHttp.ReadResponse(new Trickle(raw), r, null, max, null, null); }
            catch (Exception e) { if (throwErrors) throw; r.Error = e.Message; }
            return r;
        }

        // A stream that hands out at most 3 bytes per read.
        sealed class Trickle : Stream
        {
            readonly MemoryStream m;
            public Trickle(string s) { m = new MemoryStream(Encoding.GetEncoding(28591).GetBytes(s)); }
            public override int Read(byte[] b, int o, int c) { return m.Read(b, o, Math.Min(3, c)); }
            public override bool CanRead { get { return true; } }
            public override bool CanSeek { get { return false; } }
            public override bool CanWrite { get { return false; } }
            public override long Length { get { throw new NotSupportedException(); } }
            public override long Position { get { throw new NotSupportedException(); } set { throw new NotSupportedException(); } }
            public override void Flush() { }
            public override long Seek(long o, SeekOrigin k) { throw new NotSupportedException(); }
            public override void SetLength(long v) { throw new NotSupportedException(); }
            public override void Write(byte[] b, int o, int c) { throw new NotSupportedException(); }
        }
    }
}
