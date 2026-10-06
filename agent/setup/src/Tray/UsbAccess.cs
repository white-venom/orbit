// Orbit tray: "Ask IT for USB access" (Phase 3; docs/policy-contract.md section 5).
//
// The SYSTEM policy engine (policy\Orbit-Policy.ps1) writes two small files every user on the PC may read:
//   C:\ProgramData\Orbit\policy\usb-status.json    is USB storage blocked here, until when it is unlocked, the dashboard
//                                                  address and the device key
//   C:\ProgramData\Orbit\policy\request-token.txt  the token sent as "Authorization: Orbit-Request <token>" (a fresh one
//                                                  comes with every policy answer; it only proves "someone on this PC")
// While USB storage is blocked here (read only, company pendrives only, blocked) the menu shows "Ask IT for USB
// access...". The window sends POST /api/agent/usb-requests over Orbit's pinned HTTPS (OrbitHttp.cs of Orbit Setup: the
// Orbit root CA from C:\Program Files\Orbit, TLS name "orbit", no proxy, no redirects). Then the tray asks
// GET /api/agent/usb-requests/{id} every 30 seconds for up to an hour and shows the answer as a notification. No window
// and no network call while nobody asks.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Orbit.Setup;
using Orbit.Shared;

namespace Orbit.Tray
{
    // ---------------------------------------------------------------------- usb-status.json
    public sealed class UsbStatus
    {
        public string DeviceKey;
        public string Dashboard;     // "https://orbit:8443"
        public string UsbMode;       // what is in force for usb_storage: off | report | enforce
        public string UsbValue;
        public string UsbState;
        public bool CanRequest;      // blocked here: asking IT makes sense
        public DateTime? UnlockedUntil;   // UTC

        public static UsbStatus Parse(string json)
        {
            object root = Json.Parse(json);
            if (Json.Obj(root) == null) return null;
            var s = new UsbStatus();
            s.DeviceKey = Json.Str(root, "device_key");
            s.Dashboard = Json.Str(root, "dashboard");
            var usb = Json.Obj(root, "usb");
            s.UsbMode = Json.Str(usb, "mode") ?? "off";
            s.UsbValue = Json.Str(usb, "value");
            s.UsbState = Json.Str(usb, "state");
            s.CanRequest = Json.Bool(root, "can_request");
            s.UnlockedUntil = UsbAccess.ParseUtc(Json.Str(root, "unlocked_until"));
            return s;
        }

        // null when the file is missing, too large or unreadable (the menu item stays hidden).
        public static UsbStatus TryLoad(string path)
        {
            try
            {
                if (!File.Exists(path) || new FileInfo(path).Length > 64 * 1024) return null;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var sr = new StreamReader(fs, new UTF8Encoding(false), true))
                    return Parse(sr.ReadToEnd());
            }
            catch (Exception) { return null; }
        }
    }

    // ---------------------------------------------------------------------- the server's answer
    public sealed class UsbAnswer
    {
        public long Id;
        public string State;          // pending | approved | declined | expired
        public DateTime? Until;       // approved: when the unlock ends (UTC)
        public bool Active;
        public string Note;           // IT's note (approved / declined)
        public int PollSeconds = 30;

        public static UsbAnswer Parse(string json)
        {
            object root = Json.Parse(json);
            long? id = Json.Long(root, "id");
            string state = Json.Str(root, "state");
            if (id == null || state == null) return null;
            var a = new UsbAnswer { Id = id.Value, State = state };
            a.Until = UsbAccess.ParseUtc(Json.Str(root, "until"));
            a.Active = Json.Bool(root, "active");
            a.Note = Json.Str(root, "note");
            long? poll = Json.Long(root, "poll_seconds");
            if (poll != null && poll.Value >= 10 && poll.Value <= 300) a.PollSeconds = (int)poll.Value;
            return a;
        }
    }

    // ---------------------------------------------------------------------- rules, texts and the two calls
    public static class UsbAccess
    {
        public const string AskText = "Ask IT for USB access\u2026";
        public const string RequestPath = "/api/agent/usb-requests";
        public static readonly int[] Minutes = { 30, 60, 120, 240 };
        public static readonly string[] MinuteLabels = { "30 minutes", "1 hour", "2 hours", "4 hours" };
        public static readonly TimeSpan WaitAtMost = TimeSpan.FromMinutes(61);   // the server expires a request after an hour

        public static string PolicyDir { get { return Path.Combine(OrbitPaths.DataDir, "policy"); } }
        public static string StatusFile { get { return Path.Combine(PolicyDir, "usb-status.json"); } }
        public static string TokenFile { get { return Path.Combine(PolicyDir, "request-token.txt"); } }

        public static DateTime? ParseUtc(string iso)
        {
            DateTime t;
            if (string.IsNullOrEmpty(iso)) return null;
            if (DateTime.TryParse(iso, CultureInfo.InvariantCulture, DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out t))
                return DateTime.SpecifyKind(t, DateTimeKind.Utc);
            return null;
        }

        public static string LocalTime(DateTime utc)
        {
            return DateTime.SpecifyKind(utc, DateTimeKind.Utc).ToLocalTime().ToString("HH:mm", CultureInfo.InvariantCulture);
        }

        // The token from request-token.txt: 64 lower-case hex characters, else null.
        public static string TokenFrom(string text)
        {
            if (text == null) return null;
            string t = text.Trim();
            if (t.Length != 64) return null;
            foreach (char c in t) if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return null;
            return t;
        }

        public static string ReadToken(string path)
        {
            try
            {
                if (!File.Exists(path) || new FileInfo(path).Length > 1024) return null;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var sr = new StreamReader(fs, Encoding.ASCII))
                    return TokenFrom(sr.ReadToEnd());
            }
            catch (Exception) { return null; }
        }

        // "Ask IT for USB access..." is offered only while USB storage is blocked here, not unlocked now, and the PC has a
        // token and its device key.
        public static bool ShowAsk(UsbStatus s, string token, DateTime nowUtc)
        {
            return s != null && s.CanRequest && token != null && !string.IsNullOrEmpty(s.DeviceKey) &&
                (s.UnlockedUntil == null || s.UnlockedUntil.Value <= nowUtc);
        }

        public static string UnlockedText(UsbStatus s, DateTime nowUtc)
        {
            if (s == null || s.UnlockedUntil == null || s.UnlockedUntil.Value <= nowUtc) return null;
            return "USB unlocked until " + LocalTime(s.UnlockedUntil.Value);
        }

        public static string Clean(string text)
        {
            if (text == null) return "";
            var sb = new StringBuilder();
            foreach (char c in text) sb.Append(char.IsControl(c) ? ' ' : c);
            return string.Join(" ", sb.ToString().Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries));
        }

        // Why the reason can't be sent, or null.
        public static string CheckReason(string reason)
        {
            string t = Clean(reason);
            if (t.Length < 3) return "Write why you need it (at least 3 characters).";
            if (t.Length > 200) return "Keep it short: at most 200 characters.";
            return null;
        }

        // The Windows user who asks: "name", or "DOMAIN\name" for a domain account.
        public static string UserName()
        {
            string user = Environment.UserName ?? "";
            string domain = Environment.UserDomainName;
            if (!string.IsNullOrEmpty(domain) && !string.Equals(domain, Environment.MachineName, StringComparison.OrdinalIgnoreCase)) user = domain + "\\" + user;
            return user.Length > 128 ? user.Substring(0, 128) : user;
        }

        public static string Body(string deviceKey, string user, string reason, int minutes)
        {
            var d = new Dictionary<string, object>();
            d["device_key"] = deviceKey;
            d["username"] = user;
            d["reason"] = Clean(reason);
            d["minutes"] = minutes;
            return Json.Write(d);
        }

        public static string Authorization(string token) { return "Orbit-Request " + token; }

        // "https://orbit:8443" -> host and port (8443 when none is given).
        public static bool ParseDashboard(string dashboard, out string host, out int port)
        {
            host = null; port = 8443;
            string d = (dashboard ?? "").Trim();
            if (!d.StartsWith("https://", StringComparison.OrdinalIgnoreCase)) return false;
            string rest = d.Substring(8).TrimEnd('/');
            if (rest.Length == 0 || rest.IndexOfAny(new[] { '/', '?', '#', '@' }) >= 0) return false;
            int c = rest.LastIndexOf(':');
            if (c > 0)
            {
                if (!int.TryParse(rest.Substring(c + 1), NumberStyles.None, CultureInfo.InvariantCulture, out port) || port < 1 || port > 65535) return false;
                rest = rest.Substring(0, c);
            }
            host = rest;
            return host.Length > 0;
        }

        static string HostsServerIp()
        {
            try
            {
                string hosts = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), @"drivers\etc\hosts");
                if (File.Exists(hosts) && new FileInfo(hosts).Length < 1024 * 1024) return TrayStatus.ServerIpFromHosts(File.ReadAllText(hosts));
            }
            catch (Exception) { }
            return null;
        }

        // Where to send: the dashboard's host (the hosts file names "orbit"), else the installer's hosts line.
        public static List<OrbitServer> Servers(UsbStatus s)
        {
            var list = new List<OrbitServer>();
            string host; int port;
            if (!ParseDashboard(s == null ? null : s.Dashboard, out host, out port)) { host = "orbit"; port = 8443; }
            IPAddress ip;
            if (IPAddress.TryParse(host, out ip)) list.Add(new OrbitServer(ip, port, host));
            else
            {
                try
                {
                    foreach (IPAddress a in Dns.GetHostAddresses(host))
                        if (a.AddressFamily == AddressFamily.InterNetwork) list.Add(new OrbitServer(a, port, host));
                }
                catch (Exception) { }
            }
            string fallback = list.Count == 0 ? HostsServerIp() : null;
            if (fallback != null && IPAddress.TryParse(fallback, out ip)) list.Add(new OrbitServer(ip, port, fallback));
            return list;
        }

        static HttpResult Fail(string why) { return new HttpResult { Error = why }; }

        // One call with this PC's token; when the server says the token is out of date the file is read again once (the
        // policy engine may have just written a new one).
        public static HttpResult Call(UsbStatus s, string method, string path, byte[] body)
        {
            string token = ReadToken(TokenFile);
            if (s == null || token == null) return Fail("not ready");
            X509Certificate2 ca;
            try { ca = new X509Certificate2(OrbitPaths.PinnedCaFile); }
            catch (Exception) { return Fail("not ready"); }
            List<OrbitServer> servers = Servers(s);
            if (servers.Count == 0) return Fail("the Orbit server's address is unknown on this PC");
            HttpResult r = Send(servers, ca, method, path, body, token);
            if (r.Error == null && r.Status == 403 && r.ApiCode == "request_token_invalid")
            {
                string again = ReadToken(TokenFile);
                if (again != null && again != token) r = Send(servers, ca, method, path, body, again);
            }
            return r;
        }

        static HttpResult Send(List<OrbitServer> servers, X509Certificate2 ca, string method, string path, byte[] body, string token)
        {
            HttpResult last = null;
            OrbitHttp.UserAgent = "OrbitTray";
            foreach (var server in servers)
            {
                last = OrbitHttp.Send(server, ca, method, path, body, Authorization(token), null, 64 * 1024, 4000, 20000, null, null);
                if (last.Error == null) return last;
            }
            return last;
        }

        // POST /api/agent/usb-requests. Returns the answer, or null with a plain-English error.
        public static UsbAnswer Ask(string reason, int minutes, out string error)
        {
            error = null;
            UsbStatus s = UsbStatus.TryLoad(StatusFile);
            if (s == null || string.IsNullOrEmpty(s.DeviceKey)) { error = ErrorText(Fail("not ready")); return null; }
            byte[] body = new UTF8Encoding(false).GetBytes(Body(s.DeviceKey, UserName(), reason, minutes));
            HttpResult r = Call(s, "POST", RequestPath, body);
            UsbAnswer a = r.Error == null && r.Status == 201 ? SafeParse(r.Text) : null;
            if (a == null) error = ErrorText(r);
            return a;
        }

        // GET /api/agent/usb-requests/{id}. r: the raw result (to tell "try again" from "stop").
        public static UsbAnswer Status(long id, out HttpResult r)
        {
            UsbStatus s = UsbStatus.TryLoad(StatusFile);
            r = Call(s, "GET", RequestPath + "/" + id.ToString(CultureInfo.InvariantCulture), null);
            return r.Error == null && r.Status == 200 ? SafeParse(r.Text) : null;
        }

        static UsbAnswer SafeParse(string text)
        {
            try { return UsbAnswer.Parse(text); } catch (Exception) { return null; }
        }

        // A polling error that will not go away by asking again (the request is gone, the PC is no longer in Orbit).
        public static bool Final(HttpResult r)
        {
            return r != null && r.Error == null && (r.Status == 404 || r.Status == 409 || r.Status == 401);
        }

        public static string ErrorText(HttpResult r)
        {
            if (r == null) return "Something went wrong. Try again, or call IT.";
            if (r.Error == "not ready") return "Orbit on this PC can't send requests to IT yet. Try again in a few minutes, or call IT.";
            if (r.TlsRejected) return "This PC reached a server that is not the Orbit server. Please call IT.";
            if (r.Error != null) return "The Orbit server can't be reached right now (" + r.Error + "). Try again later, or call IT.";
            string detail = r.ApiDetail;
            if (r.Status >= 400 && r.Status < 500 && !string.IsNullOrEmpty(detail)) return detail;
            return "The Orbit server answered with an error (" + r.Status.ToString(CultureInfo.InvariantCulture) + "). Try again later, or call IT.";
        }

        // The answer in plain words (notification) and short (the menu line).
        public static string AnswerText(UsbAnswer a, DateTime nowUtc)
        {
            if (a == null) return null;
            string note = string.IsNullOrEmpty(a.Note) ? "" : " IT says: " + a.Note;
            switch (a.State)
            {
                case "pending": return "Waiting for IT\u2026";
                case "approved":
                    if (a.Until != null && a.Until.Value > nowUtc)
                        return "IT unlocked USB on this PC until " + LocalTime(a.Until.Value) + ". If the drive does not show within a few minutes, plug it in again." + note;
                    return "IT unlocked USB on this PC, but that time is already over." + note;
                case "declined": return "IT declined your USB request" + (string.IsNullOrEmpty(a.Note) ? "." : ": " + a.Note);
                case "expired": return "Nobody at IT answered your USB request within an hour. Ask again if you still need it, or call IT.";
                default: return "Your USB request is " + a.State + ".";
            }
        }

        public static string ShortText(UsbAnswer a)
        {
            if (a == null) return null;
            if (a.State == "approved" && a.Until != null) return "USB unlocked until " + LocalTime(a.Until.Value);
            if (a.State == "declined") return "IT declined your USB request";
            if (a.State == "expired") return "No answer from IT (request expired)";
            return null;
        }

        // ------------------------------------------------------------------ /selftest
        public static List<Tuple<string, bool, string>> SelfChecks()
        {
            var list = new List<Tuple<string, bool, string>>();
            Action<string, bool, string> check = (n, ok, d) => list.Add(Tuple.Create(n, ok, d));
            DateTime now = new DateTime(2026, 10, 5, 9, 0, 0, DateTimeKind.Utc);
            string token = string.Concat(Enumerable.Repeat("5a", 32));

            var s = UsbStatus.Parse("{\"v\":1,\"updated_at\":\"2026-10-05T09:00:00Z\",\"device_key\":\"TEST KEY/1\",\"dashboard\":\"https://orbit:8443\"," +
                "\"usb\":{\"mode\":\"enforce\",\"value\":\"blocked\",\"state\":\"ok\"},\"can_request\":true,\"unlocked_until\":null}");
            check("usb: usb-status.json read", s != null && s.DeviceKey == "TEST KEY/1" && s.CanRequest && s.UsbValue == "blocked" && s.UnlockedUntil == null, null);
            var off = UsbStatus.Parse("{\"v\":1,\"device_key\":\"K\",\"usb\":{\"mode\":\"report\",\"value\":\"blocked\",\"state\":\"report_only\"},\"can_request\":false}");
            var unlocked = UsbStatus.Parse("{\"v\":1,\"device_key\":\"K\",\"usb\":{\"mode\":\"enforce\",\"value\":\"read_only\",\"state\":\"unlocked\"},\"can_request\":true,\"unlocked_until\":\"2026-10-05T10:30:00Z\"}");
            check("usb: menu item shown while USB is blocked here (status + token)", ShowAsk(s, token, now), null);
            check("usb: menu item hidden when USB is not enforced here (report mode, allowed, pause)", !ShowAsk(off, token, now), null);
            check("usb: menu item hidden without the status file, the token or the device key",
                !ShowAsk(null, token, now) && !ShowAsk(s, null, now) && !ShowAsk(UsbStatus.Parse("{\"can_request\":true}"), token, now), null);
            check("usb: while unlocked: no ask item, the end time instead", !ShowAsk(unlocked, token, now) &&
                UnlockedText(unlocked, now) == "USB unlocked until " + LocalTime(new DateTime(2026, 10, 5, 10, 30, 0, DateTimeKind.Utc)) &&
                ShowAsk(unlocked, token, now.AddHours(2)) && UnlockedText(unlocked, now.AddHours(2)) == null, UnlockedText(unlocked, now));

            check("usb: token file: 64 lower-case hex only", TokenFrom(token + "\r\n") == token && TokenFrom(token.ToUpperInvariant()) == null &&
                TokenFrom(token.Substring(2)) == null && TokenFrom("zz" + token.Substring(2)) == null && TokenFrom(null) == null, null);
            check("usb: header Authorization: Orbit-Request <token>", Authorization(token) == "Orbit-Request " + token, Authorization(token));
            string body = Body("TEST KEY/1", "OFFICE\\pankaj", "  Copy the\r\nKYC scans ", 60);
            object b = Json.Parse(body);
            var keys = Json.Obj(b).Keys.ToList();
            check("usb: request body {device_key, username, reason, minutes}", keys.Count == 4 && Json.Str(b, "device_key") == "TEST KEY/1" &&
                Json.Str(b, "username") == "OFFICE\\pankaj" && Json.Str(b, "reason") == "Copy the KYC scans" && Json.Long(b, "minutes") == 60, body);
            check("usb: the four lengths the server accepts", Minutes.SequenceEqual(new[] { 30, 60, 120, 240 }) && MinuteLabels.Length == Minutes.Length, null);
            check("usb: reason required (3 to 200 characters)", CheckReason("") != null && CheckReason(" ab ") != null && CheckReason(new string('x', 201)) != null &&
                CheckReason("Copy the KYC scans") == null, null);
            check("usb: user name is the Windows user", UserName().EndsWith(Environment.UserName, StringComparison.Ordinal), UserName());
            string host; int port;
            bool d1 = ParseDashboard("https://orbit:8443", out host, out port) && host == "orbit" && port == 8443;
            bool d2 = ParseDashboard("https://192.168.5.67:9443/", out host, out port) && host == "192.168.5.67" && port == 9443;
            bool d3 = ParseDashboard("https://orbit", out host, out port) && port == 8443;
            bool d4 = !ParseDashboard("http://orbit:8443", out host, out port) && !ParseDashboard("https://user@evil:443", out host, out port) && !ParseDashboard(null, out host, out port);
            check("usb: dashboard address from usb-status.json", d1 && d2 && d3 && d4, null);
            var srv = Servers(UsbStatus.Parse("{\"dashboard\":\"https://10.1.2.3:9443\"}"));
            check("usb: an IP address is used as is (TLS name stays orbit)", srv.Count == 1 && srv[0].Ip.ToString() == "10.1.2.3" && srv[0].Port == 9443, null);

            var a = UsbAnswer.Parse("{\"id\":12,\"state\":\"approved\",\"minutes\":60,\"until\":\"2026-10-05T10:00:00Z\",\"active\":true,\"note\":null,\"poll_seconds\":30}");
            var dcl = UsbAnswer.Parse("{\"id\":13,\"state\":\"declined\",\"note\":\"Use the shared printer\"}");
            var exp = UsbAnswer.Parse("{\"id\":14,\"state\":\"expired\"}");
            check("usb: answers in plain words", a != null && a.Id == 12 && a.Active && AnswerText(a, now).StartsWith("IT unlocked USB on this PC until ", StringComparison.Ordinal) &&
                AnswerText(dcl, now) == "IT declined your USB request: Use the shared printer" && AnswerText(exp, now).StartsWith("Nobody at IT", StringComparison.Ordinal) &&
                ShortText(a) == "USB unlocked until " + LocalTime(a.Until.Value), AnswerText(a, now));
            var tls = new HttpResult { Error = "x", TlsRejected = true };
            var refused = new HttpResult { Status = 409, Body = new UTF8Encoding(false).GetBytes("{\"detail\":\"USB drives are not blocked on this PC\",\"code\":\"usb_not_blocked\"}") };
            check("usb: errors in plain words (server's message, not ready, wrong server)", ErrorText(refused) == "USB drives are not blocked on this PC" &&
                ErrorText(Fail("not ready")).StartsWith("Orbit on this PC can't send", StringComparison.Ordinal) && ErrorText(tls).Contains("not the Orbit server"), ErrorText(refused));
            check("usb: polling stops on a final error, keeps trying on network trouble", Final(refused) && !Final(Fail("timed out")) && !Final(new HttpResult { Status = 429 }), null);

            // The menu wiring: the item is there only while USB is blocked here.
            using (var menu = new ContextMenuStrip())
            using (var ni = new NotifyIcon())
            using (var m = new UsbAccessMenu(menu, ni, null))
            {
                m.Apply(off, token, now);
                bool hidden = !m.AskItem.Available && !m.InfoItem.Available;
                m.Apply(s, token, now);
                bool shown = m.AskItem.Available && m.AskItem.Text == AskText && !m.InfoItem.Available;
                m.Apply(unlocked, token, now);
                bool info = !m.AskItem.Available && m.InfoItem.Available && !m.InfoItem.Enabled && m.InfoItem.Text.StartsWith("USB unlocked until ", StringComparison.Ordinal);
                check("usb: menu: hidden when not enforced, shown when blocked, the end time while unlocked", hidden && shown && info, null);
            }
            return list;
        }

        // Draws the request window into <folder>\tray-usb.png (sample text; no screen capture).
        public static string Render(string folder, Icon ico)
        {
            Directory.CreateDirectory(folder);
            string file = Path.Combine(folder, "tray-usb.png");
            using (var f = new UsbRequestForm(ico, delegate { }))
            {
                f.Fill("Client gave KYC scans on a pendrive; copy them for account opening", 1);
                f.StartPosition = FormStartPosition.Manual;
                f.Location = new Point(-30000, -30000);
                f.ShowInTaskbar = false;
                f.Show();
                Application.DoEvents();
                using (var bmp = new Bitmap(f.Width, f.Height))
                {
                    f.DrawToBitmap(bmp, new Rectangle(0, 0, f.Width, f.Height));
                    bmp.Save(file, System.Drawing.Imaging.ImageFormat.Png);
                }
                f.Close();
            }
            return file;
        }
    }

    // ---------------------------------------------------------------------- the menu items and the waiting
    public sealed class UsbAccessMenu : IDisposable
    {
        readonly NotifyIcon icon;
        readonly Icon formIcon;
        readonly ToolStripSeparator separator = new ToolStripSeparator();
        readonly Control marshal = new Control();
        readonly System.Windows.Forms.Timer poll = new System.Windows.Forms.Timer();
        UsbRequestForm form;
        long requestId;
        DateTime askedUtc;
        bool waiting, inFlight;
        string resultText;
        DateTime resultUntil;

        public readonly ToolStripMenuItem AskItem;
        public readonly ToolStripMenuItem InfoItem;

        public UsbAccessMenu(ContextMenuStrip menu, NotifyIcon icon, Icon formIcon)
        {
            this.icon = icon;
            this.formIcon = formIcon;
            AskItem = new ToolStripMenuItem(UsbAccess.AskText, null, delegate { ShowForm(); });
            InfoItem = new ToolStripMenuItem("") { Enabled = false };
            // After "Change details...": [separator] Ask IT for USB access... / the status line.
            int at = Math.Min(2, menu.Items.Count);
            menu.Items.Insert(at, InfoItem);
            menu.Items.Insert(at, AskItem);
            menu.Items.Insert(at, separator);
            separator.Available = AskItem.Available = InfoItem.Available = false;
            menu.Opening += delegate { Refresh(); };
            marshal.CreateControl();
            GC.KeepAlive(marshal.Handle);   // the handle exists now: background results come back through it
            poll.Interval = 30000;
            poll.Tick += delegate { Poll(); };
        }

        public void Refresh()
        {
            Apply(UsbStatus.TryLoad(UsbAccess.StatusFile), UsbAccess.ReadToken(UsbAccess.TokenFile), DateTime.UtcNow);
        }

        public void Apply(UsbStatus s, string token, DateTime nowUtc)
        {
            string info = null;
            bool ask = false;
            if (waiting) info = "Waiting for IT\u2026 (asked at " + UsbAccess.LocalTime(askedUtc) + ")";
            else
            {
                if (resultText != null && nowUtc < resultUntil) info = resultText;
                else resultText = null;
                info = UsbAccess.UnlockedText(s, nowUtc) ?? info;
                ask = UsbAccess.ShowAsk(s, token, nowUtc);
            }
            AskItem.Available = ask;
            InfoItem.Text = info ?? "";
            InfoItem.Available = info != null;
            separator.Available = ask || info != null;
        }

        void Post(Action a)
        {
            try { if (!marshal.IsDisposed) marshal.BeginInvoke((MethodInvoker)delegate { a(); }); }
            catch (Exception) { }
        }

        void Notify(string text, ToolTipIcon kind)
        {
            try { icon.ShowBalloonTip(15000, "Orbit", text.Length > 250 ? text.Substring(0, 250) : text, kind); } catch (Exception) { }
        }

        void ShowForm()
        {
            if (waiting) return;
            if (form == null || form.IsDisposed)
            {
                form = new UsbRequestForm(formIcon, Send);
                form.FormClosed += delegate { form.Dispose(); form = null; };
            }
            form.Show();
            form.WindowState = FormWindowState.Normal;
            form.Activate();
        }

        void Send(string reason, int minutes)
        {
            UsbRequestForm f = form;
            if (f != null) f.SetBusy("Sending to IT\u2026");
            ThreadPool.QueueUserWorkItem(delegate
            {
                string error = null;
                UsbAnswer a = null;
                try { a = UsbAccess.Ask(reason, minutes, out error); }
                catch (Exception e) { error = "Something went wrong (" + e.Message + "). Try again, or call IT."; }
                Post(delegate { Sent(f, a, error); });
            });
        }

        void Sent(UsbRequestForm f, UsbAnswer a, string error)
        {
            if (a == null)
            {
                if (f != null && !f.IsDisposed) f.ShowError(error);
                else Notify(error, ToolTipIcon.Warning);
                return;
            }
            if (f != null && !f.IsDisposed) f.Close();
            requestId = a.Id;
            askedUtc = DateTime.UtcNow;
            waiting = true;
            resultText = null;
            poll.Interval = a.PollSeconds * 1000;
            poll.Start();
            Notify("Sent to IT. You will see the answer here.", ToolTipIcon.Info);
            Refresh();
        }

        void Poll()
        {
            if (!waiting || inFlight) return;
            if (DateTime.UtcNow - askedUtc > UsbAccess.WaitAtMost)
            {
                Finish(new UsbAnswer { Id = requestId, State = "expired" });
                return;
            }
            inFlight = true;
            long id = requestId;
            ThreadPool.QueueUserWorkItem(delegate
            {
                HttpResult r = null;
                UsbAnswer a = null;
                try { a = UsbAccess.Status(id, out r); }
                catch (Exception) { }
                Post(delegate
                {
                    inFlight = false;
                    if (!waiting || id != requestId) return;
                    if (a != null && a.State != "pending") Finish(a);
                    else if (a == null && UsbAccess.Final(r))
                    {
                        waiting = false;
                        poll.Stop();
                        Notify(UsbAccess.ErrorText(r), ToolTipIcon.Warning);
                        Refresh();
                    }
                });
            });
        }

        void Finish(UsbAnswer a)
        {
            waiting = false;
            poll.Stop();
            DateTime now = DateTime.UtcNow;
            resultText = UsbAccess.ShortText(a);
            resultUntil = a.State == "approved" && a.Until != null ? a.Until.Value : now.AddMinutes(10);
            Notify(UsbAccess.AnswerText(a, now), a.State == "approved" ? ToolTipIcon.Info : ToolTipIcon.Warning);
            Refresh();
        }

        public void Dispose()
        {
            poll.Stop();
            poll.Dispose();
            if (form != null && !form.IsDisposed) form.Dispose();
            marshal.Dispose();
        }
    }

    // ---------------------------------------------------------------------- the request window
    public sealed class UsbRequestForm : OrbitWindow
    {
        readonly TextBox reason;
        readonly ComboBox how;
        readonly Label message;
        readonly Button send;
        readonly Color errorColor = SystemInformation.HighContrast ? SystemColors.WindowText : Color.FromArgb(0xB4, 0x23, 0x18);

        public UsbRequestForm(Icon ico, Action<string, int> onSend) : base(ico, "Orbit: ask IT for USB access", 520, 430)
        {
            AddLabel("Ask IT for USB access", FTitle, 24, 18, 470);
            AddLabel("USB drives are blocked on this PC. Tell IT why you need one; IT can unlock it for a while.", FBody, 24, 54, 472).ForeColor = Muted;
            AddLabel("Why do you need it?", FStrong, 24, 106, 472);
            reason = new TextBox
            {
                Multiline = true, MaxLength = 200, Font = FBody, ScrollBars = ScrollBars.Vertical,
                Location = new Point(S(24), S(132)), Size = new Size(S(472), S(76))
            };
            Controls.Add(reason);
            AddLabel("For how long", FStrong, 24, 222, 472);
            how = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Font = FBody, Location = new Point(S(24), S(248)), Width = S(200) };
            how.Items.AddRange(UsbAccess.MinuteLabels.Cast<object>().ToArray());
            how.SelectedIndex = 1;
            Controls.Add(how);
            AddLabel("IT sees your Windows user name (" + UsbAccess.UserName() + "), this PC and your reason.", new Font("Segoe UI", 9f), 24, 290, 472).ForeColor = Muted;
            message = AddLabel("", FBody, 24, 318, 472);
            send = AddButton("Send to IT", 184);
            var cancel = AddButton("Cancel", 24);
            cancel.Click += delegate { Close(); };
            send.Click += delegate
            {
                string why = UsbAccess.CheckReason(reason.Text);
                if (why != null) { ShowError(why); reason.Focus(); return; }
                onSend(UsbAccess.Clean(reason.Text), UsbAccess.Minutes[Math.Max(0, how.SelectedIndex)]);
            };
            AcceptButton = send;
            CancelButton = cancel;
            ActiveControl = reason;
        }

        public void Fill(string text, int index)
        {
            reason.Text = text;
            how.SelectedIndex = index;
        }

        public void SetBusy(string text)
        {
            send.Enabled = false;
            reason.ReadOnly = true;
            how.Enabled = false;
            message.ForeColor = Muted;
            message.Text = text;
        }

        public void ShowError(string text)
        {
            send.Enabled = true;
            reason.ReadOnly = false;
            how.Enabled = true;
            message.ForeColor = errorColor;
            message.Text = text ?? "";
        }
    }
}
