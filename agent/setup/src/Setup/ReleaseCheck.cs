// Orbit Setup: the signed release check. Setup installs only an installer zip that IT built and signed on the host PC
// (infra\tools\New-OrbitRelease.ps1) and uploaded in Admin > Agent updates > Releases. The Orbit server sends
// release.json + release.sig with the setup information; they are checked here with the update public key(s) built
// into this program at build time (agent\installer\update-pubkey.txt: the key every PC trusts for updates), then the
// release must name exactly the package offered, and after the download exactly the file received.
// RSA-PKCS1-SHA256 like manifest.sig, with RSACryptoServiceProvider (.NET Framework 4 on Windows 10/11, Server 2016+).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using Orbit.Shared;

namespace Orbit.Setup
{
    public sealed class UpdateKey
    {
        public string KeyId;
        public byte[] Modulus, Exponent;

        // update-pubkey.txt: {"alg":"RSA-PKCS1-SHA256","key_id":"..","n":"<base64>","e":"<base64>"}. key_id = the first
        // 16 hex characters of SHA-256 over the modulus without leading zero bytes (like the backend and the updater).
        public static UpdateKey Parse(string json)
        {
            object j = Json.Parse(json);
            if (Json.Str(j, "alg") != ReleaseCheck.Alg) throw new InvalidDataException("not an " + ReleaseCheck.Alg + " key");
            byte[] n, e;
            try
            {
                n = Convert.FromBase64String(Json.Str(j, "n") ?? "");
                e = Convert.FromBase64String(Json.Str(j, "e") ?? "");
            }
            catch (FormatException) { throw new InvalidDataException("the key is not valid base64"); }
            int start = 0;
            while (start < n.Length - 1 && n[start] == 0) start++;
            byte[] modulus = new byte[n.Length - start];
            Array.Copy(n, start, modulus, 0, modulus.Length);
            if (modulus.Length * 8 < 3072) throw new InvalidDataException("the key is shorter than 3072 bits");
            if (e.Length == 0) throw new InvalidDataException("the key has no exponent");
            string id = ReleaseCheck.Sha256Hex(modulus).Substring(0, 16);
            string given = Json.Str(j, "key_id");
            if (!string.IsNullOrEmpty(given) && given != id) throw new InvalidDataException("key_id does not match the key");
            return new UpdateKey { KeyId = id, Modulus = modulus, Exponent = e };
        }
    }

    // What a checked release.json says about the installer zip.
    public sealed class ReleaseInfo
    {
        public string Version, Filename, Sha256, KeyId, CreatedAt, CreatedBy;
        public long Size;
    }

    public static class ReleaseCheck
    {
        public const string Alg = "RSA-PKCS1-SHA256";
        public const string NotSigned = "This installer package is not signed by IT. Ask IT to upload it as a release.";
        public const string Mismatch = "This installer package does not match the release IT signed. Ask IT to upload it again as a release.";
        public const string TooOld = "This installer package is older than this Orbit Setup. Ask IT to choose the newest release for new installs (Admin > Agent updates > Releases).";
        public const int MaxReleaseBytes = 64 * 1024;

        static List<UpdateKey> embedded;

        // The keys built into this program (resource Orbit.UpdateKeys.txt: one update-pubkey.txt JSON per line).
        public static List<UpdateKey> EmbeddedKeys()
        {
            if (embedded != null) return embedded;
            var list = new List<UpdateKey>();
            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("Orbit.UpdateKeys.txt"))
            {
                if (s == null) throw new InvalidOperationException("this Orbit Setup has no update key inside (build problem)");
                using (var r = new StreamReader(s, new UTF8Encoding(false)))
                {
                    string line;
                    while ((line = r.ReadLine()) != null)
                    {
                        line = line.Trim();
                        if (line.Length > 0) list.Add(UpdateKey.Parse(line));
                    }
                }
            }
            if (list.Count == 0) throw new InvalidOperationException("the update key list inside Orbit Setup is empty (build problem)");
            embedded = list;
            return list;
        }

        public static string Sha256Hex(byte[] data)
        {
            using (var sha = SHA256.Create())
            {
                var sb = new StringBuilder(64);
                foreach (byte b in sha.ComputeHash(data)) sb.Append(b.ToString("x2", CultureInfo.InvariantCulture));
                return sb.ToString();
            }
        }

        // release.sig: {"alg":"RSA-PKCS1-SHA256","key_id":"..","sig":"<base64>"} over the exact bytes of release.json.
        public static bool VerifySignature(byte[] data, string sigJson, IList<UpdateKey> keys, out string keyId, out string why)
        {
            keyId = null;
            why = null;
            object s;
            try { s = Json.Parse(sigJson ?? ""); }
            catch (Exception e) { why = "release.sig is not JSON (" + e.Message + ")"; return false; }
            if (Json.Str(s, "alg") != Alg) { why = "release.sig is not " + Alg; return false; }
            string id = Json.Str(s, "key_id");
            UpdateKey key = keys.FirstOrDefault(k => k.KeyId == id);
            if (key == null)
            {
                why = "release.sig is from key " + (id ?? "?") + ", not one built into this Setup (" + string.Join(", ", keys.Select(k => k.KeyId).ToArray()) + ")";
                return false;
            }
            byte[] raw;
            try { raw = Convert.FromBase64String(Json.Str(s, "sig") ?? ""); }
            catch (FormatException) { why = "release.sig is not valid base64"; return false; }
            try
            {
                using (var rsa = new RSACryptoServiceProvider())
                {
                    rsa.PersistKeyInCsp = false;
                    rsa.ImportParameters(new RSAParameters { Modulus = key.Modulus, Exponent = key.Exponent });
                    if (rsa.KeySize < 3072) { why = "the key is shorter than 3072 bits"; return false; }
                    if (!rsa.VerifyData(data, "SHA256", raw)) { why = "release.sig does not match release.json (changed after signing?)"; return false; }
                }
            }
            catch (CryptographicException e) { why = "signature check failed: " + e.Message; return false; }
            keyId = key.KeyId;
            return true;
        }

        public static ReleaseInfo Parse(byte[] json)
        {
            object j = Json.Parse(new UTF8Encoding(false).GetString(json));
            if (Json.Long(j, "format") != 1 || Json.Str(j, "kind") != "release" || Json.Str(j, "product") != "orbit-agent")
                throw new InvalidDataException("not an Orbit agent release (format 1)");
            var inst = Json.Obj(j, "installer");
            var r = new ReleaseInfo
            {
                Version = Json.Str(j, "version"),
                Filename = Json.Str(inst, "filename"),
                Sha256 = (Json.Str(inst, "sha256") ?? "").ToLowerInvariant(),
                Size = Json.Long(inst, "size") ?? -1,
                CreatedAt = Json.Str(j, "created_at"),
                CreatedBy = Json.Str(j, "created_by")
            };
            if (string.IsNullOrEmpty(r.Version) || string.IsNullOrEmpty(r.Filename) || r.Sha256.Length != 64 || r.Size <= 0)
                throw new InvalidDataException("release.json does not name an installer zip");
            return r;
        }

        // "1.2.3" against "1.10.0": -1, 0 or 1. Something that is not a.b.c sorts before every version (so it is refused).
        public static int CompareVersions(string a, string b)
        {
            int[] x = ParseVersion(a), y = ParseVersion(b);
            if (x == null) return y == null ? 0 : -1;
            if (y == null) return 1;
            for (int i = 0; i < 3; i++) if (x[i] != y[i]) return x[i] < y[i] ? -1 : 1;
            return 0;
        }

        static int[] ParseVersion(string v)
        {
            if (string.IsNullOrEmpty(v)) return null;
            string[] p = v.Split('.');
            if (p.Length != 3) return null;
            var n = new int[3];
            for (int i = 0; i < 3; i++)
                if (p[i].Length == 0 || p[i].Length > 6 || !int.TryParse(p[i], NumberStyles.None, CultureInfo.InvariantCulture, out n[i])) return null;
            return n;
        }

        // The release the server sent with the setup information: its signature, then that it names exactly the package
        // offered, and that it is not older than this Orbit Setup. Throws SetupError: the plain message for the person at
        // the PC, the technical reason in the log.
        public static ReleaseInfo Check(SetupInfo info, IList<UpdateKey> keys, SetupLog log)
        {
            return Check(info, keys, log, SetupEngine.Version);
        }

        // minVersion: the oldest release accepted (Orbit Setup's own version). Any release IT ever signed verifies, so
        // without it a stolen super-admin session could make new installs get an old version (security review B12).
        public static ReleaseInfo Check(SetupInfo info, IList<UpdateKey> keys, SetupLog log, string minVersion)
        {
            if (info.ReleaseJson == null || string.IsNullOrEmpty(info.ReleaseSig))
                throw Refuse(NotSigned, "the Orbit server sent no signed release for " + (info.PackageFilename ?? "the package") +
                    " (copied with New-OrbitInstallerZip.ps1 -Upload, not uploaded as a release?)", log);
            if (keys == null || keys.Count == 0)
                throw Refuse("This Orbit Setup can't check installer packages: it was built without the update key. Ask IT for a new Orbit Setup.",
                    "no update key built into Orbit Setup", log);
            string keyId, why;
            if (!VerifySignature(info.ReleaseJson, info.ReleaseSig, keys, out keyId, out why)) throw Refuse(NotSigned, why, log);
            ReleaseInfo r;
            try { r = Parse(info.ReleaseJson); }
            catch (Exception e) { throw Refuse(NotSigned, "release.json: " + e.Message, log); }
            r.KeyId = keyId;
            if (r.Version != info.PackageVersion || r.Filename != info.PackageFilename || r.Size != info.PackageSize || r.Sha256 != info.PackageSha256)
                throw Refuse(Mismatch, "the signed release names " + r.Filename + " (" + r.Version + ", " + r.Size + " bytes, SHA-256 " + r.Sha256 +
                    "); the server offers " + info.PackageFilename + " (" + info.PackageVersion + ", " + info.PackageSize + " bytes, SHA-256 " + info.PackageSha256 + ")", log);
            if (!string.IsNullOrEmpty(minVersion) && CompareVersions(r.Version, minVersion) < 0)
                throw Refuse(TooOld, "the signed release is version " + r.Version + ", older than this Orbit Setup " + minVersion +
                    " (IT chose an older release for new installs, or this Setup is newer than the server's releases)", log);
            if (log != null)
                log.Info("Signed release checked: " + r.Filename + ", key " + keyId + (r.CreatedBy != null ? ", built by " + r.CreatedBy : "") +
                         (r.CreatedAt != null ? " at " + r.CreatedAt : ""));
            return r;
        }

        // After the download: the file is exactly the one the signed release names.
        public static void CheckFile(string path, ReleaseInfo r, SetupLog log)
        {
            if (r == null) throw Refuse(NotSigned, "no checked release for the downloaded package", log);
            long size = new FileInfo(path).Length;
            string sha;
            using (var fs = File.OpenRead(path)) sha = OrbitHttp.Sha256Hex(fs);
            if (size != r.Size || sha != r.Sha256)
                throw Refuse(Mismatch, "the downloaded package has " + size + " bytes, SHA-256 " + sha + "; the signed release names " + r.Size + " bytes, SHA-256 " + r.Sha256, log);
        }

        static SetupError Refuse(string plain, string detail, SetupLog log)
        {
            if (log != null) log.Error("Installer package refused: " + detail);
            return new SetupError(plain, detail, ExitCodes.InstallFailed);
        }
    }
}
