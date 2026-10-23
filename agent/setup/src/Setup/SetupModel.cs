// Orbit Setup: options (command line + orbit-setup.ini), the install code, server addresses and the
// setup information the Orbit server returns for a code. No network or file-system changes in here.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text;
using Orbit.Shared;

namespace Orbit.Setup
{
    public sealed class SetupOptions
    {
        public bool Quiet, Details, SelfTest, Help;
        public string Code, Server, Alias, Branch, Room, User, Department, Asset, Notes, AgreeName;
        public string Category;    // the PC category's ID or name; "none" = Not set (used only when the server has categories)
        public string CertsDir;    // /selftest only: test certificates made by agent\tests\Test-SetupBuild.ps1
        public string RenderDir;   // /selftest only: draw every page of the window into PNG files there
        public string TlsTest;     // /selftest only: 127.0.0.1:<port> of the test script's local HTTPS server
        public List<string> Errors = new List<string>();
        public List<string> Warnings = new List<string>();

        public static readonly string[] ValueKeys = { "code", "server", "alias", "branch", "room", "user", "department", "asset", "notes", "agree-name", "category" };

        // Applies key=value pairs (from orbit-setup.ini or the command line). Later calls win.
        public void Apply(string key, string value, string source)
        {
            string k = key.Trim().ToLowerInvariant();
            string v = value == null ? null : value.Trim();
            switch (k)
            {
                case "code": Code = v; break;
                case "server": Server = v; break;
                case "alias": Alias = v; break;
                case "branch": Branch = v; break;
                case "room": Room = v; break;
                case "user": User = v; break;
                case "department": Department = v; break;
                case "asset": case "asset-tag": case "asset_tag": Asset = v; break;
                case "notes": Notes = v; break;
                case "agree-name": case "agree_name": AgreeName = v; break;
                case "category": Category = v; break;
                case "defender-exclusion":   // T11: yes (default) / no = don't add Orbit's folders to Windows Security's allowed list
                    { string err; if (!AntivirusStep.ApplyOption(v, out err)) Errors.Add(source + ": " + err); }
                    break;
                case "trust-root-ca":   // request 152: yes = this PC opens the Orbit dashboard (adds the Orbit certificate)
                    { string err2; if (!PreInstallAv.ApplyTrustOption(v, out err2)) Errors.Add(source + ": " + err2); }
                    break;
                case "certs": CertsDir = v; break;
                case "render": RenderDir = v; break;
                case "tlstest": TlsTest = v; break;
                default: Warnings.Add(source + ": unknown setting '" + key + "' ignored"); break;
            }
        }

        // /quiet /details /selftest /code=K7P-4QX-M2 /alias="Front desk" ... ('-' or '--' also work).
        public static SetupOptions Parse(string[] args, SetupOptions start)
        {
            var o = start ?? new SetupOptions();
            foreach (string raw in args ?? new string[0])
            {
                if (string.IsNullOrWhiteSpace(raw)) continue;
                string a = raw.Trim();
                if (a.StartsWith("--", StringComparison.Ordinal)) a = a.Substring(2);
                else if (a.StartsWith("/", StringComparison.Ordinal) || a.StartsWith("-", StringComparison.Ordinal)) a = a.Substring(1);
                else { o.Errors.Add("unexpected argument '" + raw + "' (settings look like /code=K7P-4QX-M2)"); continue; }
                int eq = a.IndexOf('=');
                string key = eq < 0 ? a : a.Substring(0, eq);
                string val = eq < 0 ? null : a.Substring(eq + 1);
                switch (key.ToLowerInvariant())
                {
                    case "quiet": case "q": case "silent": o.Quiet = true; break;
                    case "details": o.Details = true; break;
                    case "selftest": o.SelfTest = true; break;
                    case "?": case "h": case "help": o.Help = true; break;
                    default:
                        if (val == null) { o.Errors.Add("'" + raw + "' needs a value, e.g. /" + key + "=..."); break; }
                        int before = o.Warnings.Count;
                        o.Apply(key, Unquote(val), "command line");
                        if (o.Warnings.Count > before) { o.Errors.Add("unknown setting '" + raw + "'"); o.Warnings.RemoveAt(o.Warnings.Count - 1); }
                        break;
                }
            }
            return o;
        }

        static string Unquote(string v)
        {
            v = v.Trim();
            if (v.Length >= 2 && ((v[0] == '"' && v[v.Length - 1] == '"') || (v[0] == '\'' && v[v.Length - 1] == '\''))) v = v.Substring(1, v.Length - 2);
            return v;
        }

        // orbit-setup.ini is read only when Orbit Setup runs from a pendrive or a CD (security review B3). Next to an EXE
        // in a folder the PC's users can write to (Downloads, the desktop, a second disk, a share), a file one of them put
        // there must not choose the server, the code or the room for the admin who runs Setup. why: the reason, when not.
        public static bool IniAllowed(string exeDir, out string why)
        {
            DriveType type;
            try
            {
                string root = Path.GetPathRoot(Path.GetFullPath(exeDir));
                if (string.IsNullOrEmpty(root) || root.StartsWith(@"\\", StringComparison.Ordinal)) return IniAllowedOn(DriveType.Network, out why);
                type = new DriveInfo(root).DriveType;
            }
            catch (Exception e)
            {
                why = "the drive Orbit Setup runs from can't be checked (" + e.Message + ")";
                return false;
            }
            return IniAllowedOn(type, out why);
        }

        public static bool IniAllowedOn(DriveType type, out string why)
        {
            why = null;
            if (type == DriveType.Removable || type == DriveType.CDRom) return true;
            string where = type == DriveType.Fixed ? "a folder on this PC" : type == DriveType.Network ? "a network folder" : "a " + type + " drive";
            why = "it is read only from a pendrive or a CD, and this Orbit Setup runs from " + where + ". Copy both files to a pendrive, or give the settings on the command line.";
            return false;
        }

        // orbit-setup.ini next to Orbit Setup.exe (pendrive): key=value lines; [sections], ; and # comments ignored.
        public static Dictionary<string, string> ParseIni(string text)
        {
            var d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            if (text == null) return d;
            foreach (string line0 in text.Replace("\r\n", "\n").Split('\n'))
            {
                string line = line0.Trim();
                if (line.Length == 0 || line[0] == ';' || line[0] == '#' || line[0] == '[') continue;
                int eq = line.IndexOf('=');
                if (eq <= 0) continue;
                string k = line.Substring(0, eq).Trim();
                string v = Unquote(line.Substring(eq + 1));
                if (k.Length > 0) d[k] = v;
            }
            return d;
        }

        public static string HelpText
        {
            get
            {
                return
                    "Orbit Setup installs Orbit, the office IT tool, on this PC.\r\n\r\n" +
                    "Normal use: double-click it and follow the steps.\r\n\r\n" +
                    "For IT (batch installs, no window):\r\n" +
                    "  Orbit-Setup.exe /quiet /code=K7P-4QX-M2 /alias=\"Front desk\" /branch=HO /room=R2\r\n" +
                    "      [/user=\"Name\"] [/department=Accounts] [/asset=AT-0042] [/notes=\"...\"]\r\n" +
                    "      [/agree-name=\"Name of the person who agrees\"] [/server=192.168.5.67]\r\n" +
                    "      [/category=Trading] [/defender-exclusion=no]\r\n" +
                    "  /code can be left out when IT has switched install codes off.\r\n" +
                    "  /category takes the ID or the name (none = not set).\r\n" +
                    "  /defender-exclusion=no: don't add Orbit's folders to Windows Security's allowed list.\r\n" +
                    "  /branch and /room take the ID, the code or the name. Exit code 0 = done;\r\n" +
                    "  the log is C:\\ProgramData\\Orbit\\setup.log.\r\n\r\n" +
                    "orbit-setup.ini next to this program on a pendrive (or a CD) can hold the same\r\n" +
                    "settings as key=value lines (code=, server=, branch=, room=, department= ...).\r\n" +
                    "It is not read from other drives.\r\n\r\n" +
                    "/details  change this PC's details (used by the Orbit icon near the clock).";
            }
        }
    }

    public static class InstallCode
    {
        // "k7p-4qx-m2", " K7P 4QX M2 " -> "K7P4QXM2". Letters A-Z and digits only; dashes, spaces, dots and
        // underscores are ignored. Null when it can't be a code.
        public static string Normalize(string raw)
        {
            if (raw == null) return null;
            var sb = new StringBuilder();
            foreach (char c0 in raw)
            {
                char c = char.ToUpperInvariant(c0);
                if ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) sb.Append(c);
                else if (c == '-' || c == ' ' || c == '.' || c == '_' || c == '\t' || c == '\u2013' || c == '\u2014') continue;
                else return null;
            }
            if (sb.Length < 6 || sb.Length > 32) return null;
            return sb.ToString();
        }

        // The codes Orbit makes: 8 letters and digits, shown as K7P-4QX-M2.
        public const int Length = 8;
        public const int TypedLength = Length + 2;   // with the two dashes

        // The install code box while someone types or pastes (request 38): capital letters, the dashes come by
        // themselves (K7P-4QX-M2) and nothing beyond the code's 8 letters and digits is taken. caret / newCaret: the
        // cursor stays after the same letter. Other characters (spaces, dashes typed by hand) are dropped.
        public static string FormatTyped(string text, int caret, out int newCaret)
        {
            var sb = new StringBuilder();
            int before = 0;
            string t = text ?? "";
            for (int i = 0; i < t.Length; i++)
            {
                char c = char.ToUpperInvariant(t[i]);
                if (!((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9'))) continue;
                if (sb.Length >= Length) break;
                if (i < caret) before++;
                sb.Append(c);
            }
            string raw = sb.ToString();
            string shown = raw.Length <= 3 ? raw : raw.Length <= 6 ? raw.Substring(0, 3) + "-" + raw.Substring(3)
                : raw.Substring(0, 3) + "-" + raw.Substring(3, 3) + "-" + raw.Substring(6);
            newCaret = before + (before > 3 ? 1 : 0) + (before > 6 ? 1 : 0);
            if (newCaret > shown.Length) newCaret = shown.Length;
            return shown;
        }

        // For the log: the first 3 characters only.
        public static string Mask(string normalized)
        {
            if (string.IsNullOrEmpty(normalized)) return "(none)";
            return normalized.Substring(0, Math.Min(3, normalized.Length)) + "-***";
        }
    }

    public static class ServerAddress
    {
        public const int MainPort = 8443;
        public const int AltPort = 9443;
        public static readonly string[] DefaultCandidates = { "192.168.5.67", "192.168.72.67" };

        // "192.168.5.67", "orbit:9443", "https://10.1.2.3:8443/get" -> host + port. Error text when not usable.
        public static bool TryParse(string typed, out string host, out int port, out string error)
        {
            host = null; port = MainPort; error = null;
            string t = (typed ?? "").Trim();
            if (t.Length == 0) { error = "Type the Orbit address, for example 192.168.5.67."; return false; }
            if (t.StartsWith("https://", StringComparison.OrdinalIgnoreCase)) t = t.Substring(8);
            else if (t.StartsWith("http://", StringComparison.OrdinalIgnoreCase)) t = t.Substring(7);
            int slash = t.IndexOf('/');
            if (slash >= 0) t = t.Substring(0, slash);
            int colon = t.LastIndexOf(':');
            if (colon >= 0)
            {
                string p = t.Substring(colon + 1);
                t = t.Substring(0, colon);
                if (!int.TryParse(p, NumberStyles.None, CultureInfo.InvariantCulture, out port)) { error = "The port after ':' must be a number."; return false; }
                if (port != MainPort && port != AltPort) { error = "Orbit answers on port 8443 (or 9443 for the test server), not " + port + "."; return false; }
            }
            if (t.Length == 0 || t.Length > 253) { error = "That is not an address. Type it like 192.168.5.67."; return false; }
            foreach (char c in t)
                if (!(char.IsLetterOrDigit(c) && c < 128) && c != '.' && c != '-') { error = "That is not an address. Type it like 192.168.5.67."; return false; }
            host = t;
            return true;
        }

        // Up IPv4 addresses of this PC with their masks.
        public static List<KeyValuePair<IPAddress, IPAddress>> LocalIPv4()
        {
            var list = new List<KeyValuePair<IPAddress, IPAddress>>();
            try
            {
                foreach (NetworkInterface n in NetworkInterface.GetAllNetworkInterfaces())
                {
                    if (n.OperationalStatus != OperationalStatus.Up || n.NetworkInterfaceType == NetworkInterfaceType.Loopback) continue;
                    foreach (UnicastIPAddressInformation u in n.GetIPProperties().UnicastAddresses)
                    {
                        if (u.Address.AddressFamily != AddressFamily.InterNetwork || u.IPv4Mask == null) continue;
                        string s = u.Address.ToString();
                        if (s.StartsWith("169.254.", StringComparison.Ordinal) || s.StartsWith("127.", StringComparison.Ordinal)) continue;
                        if (u.IPv4Mask.Equals(IPAddress.Any)) continue;
                        list.Add(new KeyValuePair<IPAddress, IPAddress>(u.Address, u.IPv4Mask));
                    }
                }
            }
            catch (Exception) { }
            return list;
        }

        static uint ToUInt(IPAddress ip)
        {
            byte[] b = ip.GetAddressBytes();
            return ((uint)b[0] << 24) | ((uint)b[1] << 16) | ((uint)b[2] << 8) | b[3];
        }

        public static bool OnLocalSubnet(IPAddress candidate, List<KeyValuePair<IPAddress, IPAddress>> local)
        {
            if (candidate.AddressFamily != AddressFamily.InterNetwork) return false;
            uint c = ToUInt(candidate);
            foreach (var l in local)
            {
                uint m = ToUInt(l.Value);
                if ((ToUInt(l.Key) & m) == (c & m)) return true;
            }
            return false;
        }

        // Request 137: office networks are cabled straight into the Orbit PC, so Orbit has one address per office
        // network. The other addresses of this PC's own networks to search for it: private networks of /22 to /30
        // only (at most 1022 addresses each, 2048 in all), never this PC itself. Like OrbitDoor.ps1 Get-DoorScanHosts.
        public static List<IPAddress> SearchHosts(List<KeyValuePair<IPAddress, IPAddress>> local)
        {
            var hosts = new List<IPAddress>();
            var own = new HashSet<uint>(local.Select(l => ToUInt(l.Key)));
            foreach (var l in local)
            {
                uint ip = ToUInt(l.Key), m = ToUInt(l.Value);
                int prefix = 0;
                for (uint b = m; b != 0; b <<= 1) { if ((b & 0x80000000u) == 0) break; prefix++; }
                if (prefix < 22 || prefix > 30) continue;
                byte[] a = l.Key.GetAddressBytes();
                bool isPrivate = a[0] == 10 || (a[0] == 192 && a[1] == 168) || (a[0] == 172 && a[1] >= 16 && a[1] <= 31);
                if (!isPrivate) continue;
                uint net = ip & m, last = net | ~m;
                for (uint h = net + 1; h < last && hosts.Count < 2048; h++)
                {
                    if (own.Contains(h)) continue;
                    var addr = new IPAddress(new[] { (byte)(h >> 24), (byte)(h >> 16), (byte)(h >> 8), (byte)h });
                    if (!hosts.Contains(addr)) hosts.Add(addr);
                }
            }
            return hosts;
        }

        // The hosts that accept a TCP connection on port within timeoutMs (tried together, 256 at a time). Only a
        // first filter: each one is then checked as Orbit (pinned certificate, /api/health).
        public static List<IPAddress> OpenOn(List<IPAddress> hosts, int port, int timeoutMs)
        {
            var open = new List<IPAddress>();
            for (int i = 0; i < hosts.Count; i += 256)
            {
                int n = Math.Min(256, hosts.Count - i);
                var clients = new TcpClient[n];
                var waits = new IAsyncResult[n];
                for (int k = 0; k < n; k++)
                {
                    clients[k] = new TcpClient(AddressFamily.InterNetwork);
                    try { waits[k] = clients[k].BeginConnect(hosts[i + k], port, null, null); } catch (Exception) { waits[k] = null; }
                }
                DateTime end = DateTime.UtcNow.AddMilliseconds(timeoutMs);
                for (int k = 0; k < n; k++)
                {
                    try
                    {
                        if (waits[k] != null)
                        {
                            int left = (int)Math.Max(0, (end - DateTime.UtcNow).TotalMilliseconds);
                            if (waits[k].AsyncWaitHandle.WaitOne(left)) { clients[k].EndConnect(waits[k]); open.Add(hosts[i + k]); }
                        }
                    }
                    catch (Exception) { }
                    try { clients[k].Close(); } catch (Exception) { }
                }
            }
            return open;
        }

        // The default candidates, the ones on this PC's own subnet first (like Install-Orbit.ps1), then the office's
        // public address for PCs on other networks when one is built in (always last: a PC in the office never uses it).
        public static List<OrbitServer> DefaultOrder(List<KeyValuePair<IPAddress, IPAddress>> local)
        {
            return DefaultOrder(local, EmbeddedPublicAddress());
        }

        public static List<OrbitServer> DefaultOrder(List<KeyValuePair<IPAddress, IPAddress>> local, string publicAddress)
        {
            var all = DefaultCandidates.Select(s => new OrbitServer(IPAddress.Parse(s), MainPort, s)).ToList();
            var near = all.Where(s => OnLocalSubnet(s.Ip, local)).ToList();
            var list = near.Concat(all.Where(s => !near.Contains(s))).ToList();
            foreach (var p in PublicCandidates(publicAddress))
                if (!list.Any(x => x.Ip.Equals(p.Ip) && x.Port == p.Port)) list.Add(p);
            return list;
        }

        // ---- PCs on other networks (docs/setup/outside-networks.md)
        // The office firewall forwards one public address (port 8443) to Orbit's agents-only entrance. Its address is
        // built into this program by infra\tools\New-OrbitSetupExe.ps1 (resource Orbit.PublicAddress.txt, from
        // agent\installer\orbit-public-address.txt): an IP or a name, optionally with :8443. None = office only.
        public const string PublicAddressResource = "Orbit.PublicAddress.txt";

        public static string EmbeddedPublicAddress()
        {
            try
            {
                using (Stream s = System.Reflection.Assembly.GetExecutingAssembly().GetManifestResourceStream(PublicAddressResource))
                {
                    if (s == null) return null;
                    using (var r = new StreamReader(s, Encoding.UTF8)) return ParsePublicAddressFile(r.ReadToEnd());
                }
            }
            catch (Exception) { return null; }
        }

        // The first line that isn't empty or a comment (# or ;), or null.
        public static string ParsePublicAddressFile(string text)
        {
            foreach (string raw in (text ?? "").Replace("\r", "").Split('\n'))
            {
                string line = raw.Trim().TrimStart((char)0xFEFF);
                if (line.Length == 0 || line.StartsWith("#", StringComparison.Ordinal) || line.StartsWith(";", StringComparison.Ordinal)) continue;
                return line;
            }
            return null;
        }

        // The public address as candidates (a name can give several IPs). Empty when there is none or it is unusable.
        public static List<OrbitServer> PublicCandidates(string publicAddress)
        {
            var list = new List<OrbitServer>();
            if (string.IsNullOrWhiteSpace(publicAddress)) return list;
            string host; int port; string err;
            if (!TryParse(publicAddress, out host, out port, out err)) return list;
            foreach (var ip in Resolve(host)) list.Add(new OrbitServer(ip, port, publicAddress.Trim()) { IsPublic = true });
            return list;
        }

        // Host name or IP -> IPv4 addresses to try (DNS or the hosts file for names).
        public static List<IPAddress> Resolve(string host)
        {
            IPAddress ip;
            if (IPAddress.TryParse(host, out ip))
            {
                if (ip.AddressFamily != AddressFamily.InterNetwork) return new List<IPAddress>();
                return new List<IPAddress> { ip };
            }
            try { return Dns.GetHostAddresses(host).Where(a => a.AddressFamily == AddressFamily.InterNetwork).Take(4).ToList(); }
            catch (Exception) { return new List<IPAddress>(); }
        }
    }

    public sealed class PlaceItem
    {
        public long Id;
        public string Name;
        public string Code;
        public List<PlaceItem> Rooms = new List<PlaceItem>();

        public override string ToString()
        {
            if (string.IsNullOrEmpty(Code) || string.Equals(Code, Name, StringComparison.OrdinalIgnoreCase)) return Name;
            return Name + "  (" + Code + ")";
        }

        public static List<PlaceItem> ParseBranches(object root)
        {
            var list = new List<PlaceItem>();
            foreach (object b in Json.List(root, "branches"))
            {
                long? id = Json.Long(b, "id");
                if (id == null) continue;
                var p = new PlaceItem { Id = id.Value, Name = Json.Str(b, "name") ?? ("Branch " + id), Code = Json.Str(b, "code") };
                foreach (object r in Json.List(b, "rooms"))
                {
                    long? rid = Json.Long(r, "id");
                    if (rid == null) continue;
                    p.Rooms.Add(new PlaceItem { Id = rid.Value, Name = Json.Str(r, "name") ?? ("Room " + rid), Code = Json.Str(r, "code") });
                }
                list.Add(p);
            }
            return list;
        }

        // "12" (ID), "HO" (code) or "Head office" (name), case-insensitive. Null when nothing matches.
        public static PlaceItem Find(IEnumerable<PlaceItem> items, string token)
        {
            if (items == null || string.IsNullOrWhiteSpace(token)) return null;
            string t = token.Trim();
            long id;
            var list = items.ToList();
            if (long.TryParse(t, NumberStyles.None, CultureInfo.InvariantCulture, out id))
            {
                var byId = list.FirstOrDefault(p => p.Id == id);
                if (byId != null) return byId;
            }
            return list.FirstOrDefault(p => p.Code != null && string.Equals(p.Code, t, StringComparison.OrdinalIgnoreCase))
                ?? list.FirstOrDefault(p => p.Name != null && string.Equals(p.Name, t, StringComparison.OrdinalIgnoreCase));
        }
    }

    // A PC category from the Orbit server: what the PC is used for (Trading, Accounts, IT ...). Optional everywhere: an
    // older server sends no list, and then the Category field is hidden and "category_id" is never sent.
    public sealed class CategoryItem
    {
        public long Id;
        public string Name;
        public string Color;   // the dashboard's colour slot ("blue"); not used here

        public const string NotSet = "Not set";
        public const string Help = "What this PC is used for, e.g. Trading, Accounts, IT. IT may change it.";

        public override string ToString() { return Name; }

        // root["categories"] in the server's order. Null when the answer has no such list (an older Orbit server);
        // entries without an ID or a name, and repeated IDs, are skipped.
        public static List<CategoryItem> Parse(object root)
        {
            var d = Json.Obj(root);
            object v;
            if (d == null || !d.TryGetValue("categories", out v) || !(v is List<object>)) return null;
            var list = new List<CategoryItem>();
            foreach (object c in (List<object>)v)
            {
                long? id = Json.Long(c, "id");
                string name = Json.Str(c, "name");
                if (id == null || string.IsNullOrWhiteSpace(name) || list.Any(x => x.Id == id.Value)) continue;
                list.Add(new CategoryItem { Id = id.Value, Name = name.Trim(), Color = Json.Str(c, "color") });
            }
            return list;
        }

        // Something to choose from: only then the field is shown and "category_id" is sent.
        public static bool Offered(List<CategoryItem> list) { return list != null && list.Count > 0; }

        public static CategoryItem ById(IEnumerable<CategoryItem> list, long? id)
        {
            if (list == null || id == null) return null;
            return list.FirstOrDefault(c => c.Id == id.Value);
        }

        // /category=: "none", "not set" or "-" mean no category.
        public static bool IsNone(string token)
        {
            if (token == null) return false;
            string t = token.Trim();
            return t == "-" || string.Equals(t, "none", StringComparison.OrdinalIgnoreCase) || string.Equals(t, NotSet, StringComparison.OrdinalIgnoreCase);
        }

        // "3" (ID) or "Trading" (name), case-insensitive. Null when nothing matches.
        public static CategoryItem Find(IEnumerable<CategoryItem> list, string token)
        {
            if (list == null || string.IsNullOrWhiteSpace(token)) return null;
            string t = token.Trim();
            long id;
            if (long.TryParse(t, NumberStyles.None, CultureInfo.InvariantCulture, out id))
            {
                var byId = ById(list, id);
                if (byId != null) return byId;
            }
            return list.FirstOrDefault(c => string.Equals(c.Name, t, StringComparison.OrdinalIgnoreCase));
        }

        // What Setup preselects: /category= (or orbit-setup.ini) when it names one; else, when Setup runs again, the
        // category this PC had (details.json) if it is still in the list; else Not set (null).
        public static CategoryItem Preselect(List<CategoryItem> offered, string token, PcDetails existing)
        {
            if (!Offered(offered)) return null;
            if (!string.IsNullOrWhiteSpace(token))
            {
                if (IsNone(token)) return null;
                var named = Find(offered, token);
                if (named != null) return named;
            }
            return existing == null ? null : ById(offered, existing.CategoryId);
        }
    }

    public sealed class SetupInfo
    {
        public string OrbitVersion;
        // The install code switch (Admin > Install codes): false = Orbit lets Setup go on without a code, the PC then
        // waits on Pending. Missing (an Orbit server older than the switch) = a code is needed.
        public bool CodeRequired = true;
        public string CodeLabel;
        public string CodeExpiresAt;
        public long? CodeUsesLeft;
        public List<PlaceItem> Branches = new List<PlaceItem>();
        public long? DefaultBranchId, DefaultRoomId;
        public string ConsentVersion;
        public string ConsentTitle;
        public string ConsentAgree;   // the checkbox text, e.g. "I have read this, and I agree."
        public List<string> ConsentText = new List<string>();
        public List<ConsentSection> ConsentSections = new List<ConsentSection>();
        public Dictionary<string, long> Limits = new Dictionary<string, long>();
        public List<CategoryItem> Categories;   // PC categories to choose from; null when the server sent none (older Orbit)
        public string PackageVersion, PackageSha256, PackageFilename;
        public long PackageSize;
        // The signed release for the package (release.json bytes and release.sig), null when the server sent none.
        // ReleaseCheck.Check fills Release; Setup refuses a package without a valid one.
        public byte[] ReleaseJson;
        public string ReleaseSig;
        public ReleaseInfo Release;

        public static SetupInfo Parse(string json)
        {
            object root = Json.Parse(json);
            if (Json.Obj(root) == null) throw new JsonException("the setup information is not a JSON object");
            var i = new SetupInfo();
            i.OrbitVersion = Json.Str(Json.Obj(root, "orbit"), "version");
            i.CodeRequired = Json.Str(root, "code_required") != "false";
            var code = Json.Obj(root, "code");
            i.CodeLabel = Json.Str(code, "label");
            i.CodeExpiresAt = Json.Str(code, "expires_at");
            i.CodeUsesLeft = Json.Long(code, "uses_left");
            i.Branches = PlaceItem.ParseBranches(root);
            var def = Json.Obj(root, "defaults");
            i.DefaultBranchId = Json.Long(def, "branch_id");
            i.DefaultRoomId = Json.Long(def, "room_id");
            var consent = Json.Obj(root, "consent");
            i.ConsentVersion = Json.Str(consent, "version");
            i.ConsentTitle = Json.Str(consent, "title");
            i.ConsentAgree = Json.Str(consent, "agree");
            foreach (object o in Json.List(consent, "text")) { string s = o as string; if (!string.IsNullOrWhiteSpace(s)) i.ConsentText.Add(s.Trim()); }
            i.ConsentSections = ConsentSection.Parse(consent);
            var lim = Json.Obj(root, "limits");
            if (lim != null) foreach (var kv in lim) { long? n = Json.Long(lim, kv.Key); if (n != null && n.Value > 0) i.Limits[kv.Key] = n.Value; }
            i.Categories = CategoryItem.Parse(root);
            var pkg = Json.Obj(root, "package");
            if (pkg != null)
            {
                i.PackageVersion = Json.Str(pkg, "version");
                i.PackageSha256 = (Json.Str(pkg, "sha256") ?? "").ToLowerInvariant();
                i.PackageFilename = Json.Str(pkg, "filename");
                i.PackageSize = Json.Long(pkg, "size_bytes") ?? -1;
                var rel = Json.Obj(pkg, "release");
                string b64 = Json.Str(rel, "json_b64");
                if (b64 != null && b64.Length <= ReleaseCheck.MaxReleaseBytes * 2)
                {
                    try { i.ReleaseJson = Convert.FromBase64String(b64); } catch (FormatException) { i.ReleaseJson = null; }
                    i.ReleaseSig = Json.Str(rel, "sig");
                }
            }
            return i;
        }

        public bool HasPackage
        {
            get
            {
                if (PackageSha256 == null || PackageSha256.Length != 64 || PackageSize <= 0) return false;
                foreach (char c in PackageSha256) if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
                return true;
            }
        }

        public bool HasCategories { get { return CategoryItem.Offered(Categories); } }

        public PlaceItem BranchById(long? id)
        {
            if (id == null) return null;
            return Branches.FirstOrDefault(b => b.Id == id.Value);
        }

        public string CodeSummary
        {
            get
            {
                var parts = new List<string>();
                if (!string.IsNullOrEmpty(CodeLabel)) parts.Add("\u201C" + CodeLabel + "\u201D");
                string exp = PcDetails.FormatLocal(CodeExpiresAt);
                if (exp != null) parts.Add("valid until " + exp);
                if (CodeUsesLeft != null) parts.Add(CodeUsesLeft.Value == 1 ? "1 PC left" : CodeUsesLeft.Value + " PCs left");
                return parts.Count == 0 ? "The code is valid." : "Code " + string.Join(", ", parts) + ".";
            }
        }
    }

    // What the person entered on the details and permissions pages.
    public sealed class EnrollDetails
    {
        public string Hostname, Alias, AssignedUser, Department, AssetTag, Notes;
        public PlaceItem Branch, Room;
        public string ConsentName;
        // The PC's category; null = Not set. CategoryOffered: the server offered categories to choose from. Only then
        // "category_id" goes into the request: an older server never sees it, and "Change details" keeps the PC's
        // category on the server when there was nothing to choose.
        public CategoryItem Category;
        public bool CategoryOffered;
        // The Orbit agent version installed on this PC (installed.json), for the server's access history; null = unknown.
        public string AgentVersion;

        // The database limits; the server sends its own ("limits"), which win (ApplyLimits).
        public static int AliasMax = 64, UserMax = 120, DepartmentMax = 80, AssetMax = 64, NotesMax = 2000, ConsentNameMax = 120;

        public static void ApplyLimits(Dictionary<string, long> limits)
        {
            if (limits == null) return;
            Func<string, int, int> get = (k, d) => { long v; return limits.TryGetValue(k, out v) && v > 0 && v < 100000 ? (int)v : d; };
            AliasMax = get("alias", AliasMax);
            UserMax = get("assigned_user", UserMax);
            DepartmentMax = get("department", DepartmentMax);
            AssetMax = get("asset_tag", AssetMax);
            NotesMax = get("notes", NotesMax);
            ConsentNameMax = get("consent_name", ConsentNameMax);
        }

        // Plain-English problems, empty when everything is fine.
        public List<string> Problems(bool needConsent)
        {
            var p = new List<string>();
            if (string.IsNullOrWhiteSpace(Alias)) p.Add("Type a name for this PC (alias).");
            else if (Alias.Trim().Length > AliasMax) p.Add("The alias can be at most " + AliasMax + " characters.");
            if (Branch == null) p.Add("Choose the branch.");
            if (Room == null) p.Add("Choose the room.");
            if (Len(AssignedUser) > UserMax) p.Add("The user's name can be at most " + UserMax + " characters.");
            if (Len(Department) > DepartmentMax) p.Add("The department can be at most " + DepartmentMax + " characters.");
            if (Len(AssetTag) > AssetMax) p.Add("The asset tag can be at most " + AssetMax + " characters.");
            if (Len(Notes) > NotesMax) p.Add("The notes can be at most " + NotesMax + " characters.");
            if (needConsent)
            {
                if (string.IsNullOrWhiteSpace(ConsentName)) p.Add("Type your name to agree.");
                else if (ConsentName.Trim().Length > ConsentNameMax) p.Add("Your name can be at most " + ConsentNameMax + " characters.");
            }
            return p;
        }

        static int Len(string s) { return s == null ? 0 : s.Trim().Length; }

        public static object Opt(string s) { return string.IsNullOrWhiteSpace(s) ? null : (object)s.Trim(); }
    }
}
