// Orbit Setup and the Orbit tray app: where Orbit lives on a PC, and the PC details file.
//
// C:\ProgramData\Orbit\details.json holds what was entered for this PC (alias, branch, room, user's name,
// department, asset tag, notes, category) and the consent (who agreed, when, to what). Orbit Setup writes it after a
// successful enrollment and after "Change details"; every user may read it (the tray shows it). It never
// holds anything secret: no install code, no update identity, no keys.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;

namespace Orbit.Shared
{
    public static class OrbitPaths
    {
        public static string ProgramDir { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Orbit"); } }
        public static string DataDir { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "Orbit"); } }
        public static string TrayDir { get { return Path.Combine(ProgramDir, "tray"); } }
        public static string VersionFile { get { return Path.Combine(ProgramDir, "version.txt"); } }
        public static string PinnedCaFile { get { return Path.Combine(ProgramDir, "orbit-root-ca.crt"); } }
        public static string DetailsFile { get { return Path.Combine(DataDir, "details.json"); } }
        public static string InstalledFile { get { return Path.Combine(DataDir, "installed.json"); } }
        public static string UpdateIdFile { get { return Path.Combine(DataDir, "update-id.txt"); } }
        public static string InstallLog { get { return Path.Combine(DataDir, "install.log"); } }
        public static string SetupLog { get { return Path.Combine(DataDir, "setup.log"); } }
        public static string SetupLock { get { return Path.Combine(DataDir, "setup.lock"); } }
        // Where Orbit Setup 0.2.5 and older unpacked the package (only cleaned up now).
        public static string SetupWorkRoot { get { return Path.Combine(DataDir, "setup"); } }
        // Where the package is unpacked now: under C:\Program Files, where normal users can't create anything.
        public static string SetupTempRoot { get { return Path.Combine(ProgramDir, "setup-temp"); } }

        // The installed agent version (C:\Program Files\Orbit\version.txt, written last by a finished install).
        public static string InstalledVersion()
        {
            try
            {
                if (!File.Exists(VersionFile)) return null;
                string v = File.ReadAllText(VersionFile).Trim();
                return v.Length > 0 && v.Length <= 32 ? v : null;
            }
            catch (Exception) { return null; }
        }
    }

    // A titled part of the consent text ("What IT can do on this PC", "What Orbit collects", ...).
    public sealed class ConsentSection
    {
        public string Title;
        public List<string> Items = new List<string>();

        public static List<ConsentSection> Parse(object consent)
        {
            var list = new List<ConsentSection>();
            foreach (object s in Json.List(consent, "sections"))
            {
                var c = new ConsentSection { Title = Json.Str(s, "title") };
                foreach (object o in Json.List(s, "items")) { string t = o as string; if (!string.IsNullOrWhiteSpace(t)) c.Items.Add(t.Trim()); }
                if (c.Items.Count > 0) list.Add(c);
            }
            return list;
        }

        // Sections with their titles when there are any, else the flat list, as readable text with bullets.
        public static string Render(List<ConsentSection> sections, List<string> flat)
        {
            var sb = new StringBuilder();
            if (sections != null && sections.Count > 0)
            {
                foreach (var s in sections)
                {
                    if (sb.Length > 0) sb.Append("\r\n");
                    if (!string.IsNullOrEmpty(s.Title)) sb.Append(s.Title).Append("\r\n");
                    foreach (string item in s.Items) sb.Append("\u2022  ").Append(item).Append("\r\n");
                }
            }
            else if (flat != null)
            {
                foreach (string item in flat) sb.Append("\u2022  ").Append(item).Append("\r\n\r\n");
            }
            return sb.ToString().TrimEnd();
        }
    }

    public sealed class PcDetails
    {
        public const int FormatVersion = 1;
        public string Hostname;
        public string Alias;
        public long? BranchId;
        public string BranchName;
        public string BranchCode;
        public long? RoomId;
        public string RoomName;
        public string RoomCode;
        public string AssignedUser;
        public string Department;
        public string AssetTag;
        public string Notes;
        // The PC's category (what it is used for: Trading, Accounts, IT ...); both null when it has none, or the file is
        // from before categories ("category" missing).
        public long? CategoryId;
        public string CategoryName;
        public string ConsentName;
        public string ConsentAt;       // ISO 8601 UTC
        public string ConsentVersion;
        public string ConsentTitle;
        public List<string> ConsentText = new List<string>();
        public List<ConsentSection> ConsentSections = new List<ConsentSection>();
        public string UpdatedAt;       // ISO 8601 UTC
        public string Source;          // "setup" | "change-details" | "server"

        public string BranchDisplay { get { return Named(BranchName, BranchCode); } }
        public string RoomDisplay { get { return Named(RoomName, RoomCode); } }

        static string Named(string name, string code)
        {
            if (string.IsNullOrEmpty(name)) return code;
            if (string.IsNullOrEmpty(code) || string.Equals(code, name, StringComparison.OrdinalIgnoreCase)) return name;
            return name + " (" + code + ")";
        }

        public string ToJson()
        {
            var d = new Dictionary<string, object>();
            d["format"] = FormatVersion;
            d["hostname"] = Hostname;
            d["alias"] = Alias;
            d["branch"] = Place(BranchId, BranchName, BranchCode);
            d["room"] = Place(RoomId, RoomName, RoomCode);
            d["assigned_user"] = Empty(AssignedUser);
            d["department"] = Empty(Department);
            d["asset_tag"] = Empty(AssetTag);
            d["notes"] = Empty(Notes);
            if (CategoryId != null)
            {
                var cat = new Dictionary<string, object>();
                cat["id"] = CategoryId;
                cat["name"] = CategoryName;
                d["category"] = cat;
            }
            else d["category"] = null;
            if (!string.IsNullOrEmpty(ConsentName) || !string.IsNullOrEmpty(ConsentAt))
            {
                var c = new Dictionary<string, object>();
                c["name"] = ConsentName;
                c["at"] = ConsentAt;
                c["version"] = ConsentVersion;
                c["title"] = ConsentTitle;
                c["text"] = ConsentText ?? new List<string>();
                var secs = new List<object>();
                foreach (var s in ConsentSections ?? new List<ConsentSection>())
                {
                    var sd = new Dictionary<string, object>();
                    sd["title"] = s.Title;
                    sd["items"] = s.Items;
                    secs.Add(sd);
                }
                c["sections"] = secs;
                d["consent"] = c;
            }
            else d["consent"] = null;
            d["updated_at"] = UpdatedAt;
            d["source"] = Source;
            return Json.Write(d);
        }

        static object Place(long? id, string name, string code)
        {
            if (id == null && name == null && code == null) return null;
            var p = new Dictionary<string, object>();
            p["id"] = id;
            p["name"] = name;
            p["code"] = code;
            return p;
        }

        static string Empty(string s) { return string.IsNullOrWhiteSpace(s) ? null : s.Trim(); }

        public static PcDetails FromJson(string text)
        {
            var root = Json.Obj(Json.Parse(text));
            if (root == null) throw new JsonException("details.json is not a JSON object");
            var p = new PcDetails();
            p.Hostname = Json.Str(root, "hostname");
            p.Alias = Json.Str(root, "alias");
            var b = Json.Obj(root, "branch");
            if (b != null) { p.BranchId = Json.Long(b, "id"); p.BranchName = Json.Str(b, "name"); p.BranchCode = Json.Str(b, "code"); }
            var r = Json.Obj(root, "room");
            if (r != null) { p.RoomId = Json.Long(r, "id"); p.RoomName = Json.Str(r, "name"); p.RoomCode = Json.Str(r, "code"); }
            p.AssignedUser = Json.Str(root, "assigned_user");
            p.Department = Json.Str(root, "department");
            p.AssetTag = Json.Str(root, "asset_tag");
            p.Notes = Json.Str(root, "notes");
            // Read tolerantly: missing, null or without an ID = no category.
            var cat = Json.Obj(root, "category");
            p.CategoryId = Json.Long(cat, "id");
            p.CategoryName = p.CategoryId == null ? null : Json.Str(cat, "name");
            var c = Json.Obj(root, "consent");
            if (c != null)
            {
                p.ConsentName = Json.Str(c, "name");
                p.ConsentAt = Json.Str(c, "at");
                p.ConsentVersion = Json.Str(c, "version");
                p.ConsentTitle = Json.Str(c, "title");
                foreach (object o in Json.List(c, "text")) { string s = o as string; if (s != null) p.ConsentText.Add(s); }
                p.ConsentSections = ConsentSection.Parse(c);
            }
            p.UpdatedAt = Json.Str(root, "updated_at");
            p.Source = Json.Str(root, "source");
            return p;
        }

        // Reads details.json; null when it is missing or unreadable (the tray shows "no details yet").
        public static PcDetails TryLoad(string path, out string problem)
        {
            problem = null;
            try
            {
                if (!File.Exists(path)) { problem = "missing"; return null; }
                var fi = new FileInfo(path);
                if (fi.Length > 256 * 1024) { problem = "too large"; return null; }
                string text;
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var sr = new StreamReader(fs, new UTF8Encoding(false), true))
                {
                    text = sr.ReadToEnd();
                }
                return FromJson(text);
            }
            catch (Exception e)
            {
                problem = e.Message;
                return null;
            }
        }

        public static string NowIso()
        {
            return DateTime.UtcNow.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", CultureInfo.InvariantCulture);
        }

        // "2026-09-30T10:15:00Z" -> "30 Sep 2026, 15:45" in this PC's local time; the input when it can't be read.
        public static string FormatLocal(string iso)
        {
            if (string.IsNullOrEmpty(iso)) return null;
            DateTime t;
            if (DateTime.TryParse(iso, CultureInfo.InvariantCulture, DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal, out t))
                return t.ToLocalTime().ToString("d MMM yyyy, HH:mm", CultureInfo.InvariantCulture);
            return iso;
        }
    }
}
