// Orbit Setup: HTTPS to the Orbit server, pinned to the Orbit root CA.
//
// Setup connects to an IP address (the PC has no "orbit" hosts entry yet), but TLS always uses the name
// "orbit": that is the name Caddy's certificate is made for. The server certificate must be for "orbit" and
// chain to the Orbit root CA that is built into this program (or, for "Change details", the CA pinned by the
// installer). No other CA is accepted, and certificate errors are never skipped. No proxy, no redirects.
// A small HTTP/1.1 client over SslStream is used because HttpWebRequest can't send the name "orbit" while
// connecting to an IP.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Threading;

namespace Orbit.Setup
{
    public sealed class OrbitServer
    {
        public IPAddress Ip;
        public int Port;
        public string Typed;   // what the person typed, or the candidate address
        public bool IsPublic;  // the built-in public address for PCs on other networks (tried last)

        public OrbitServer(IPAddress ip, int port, string typed) { Ip = ip; Port = port; Typed = typed; }

        public string Display { get { return Ip + ":" + Port.ToString(CultureInfo.InvariantCulture); } }
        public bool IsAltPortSet { get { return Port == 9443; } }
    }

    public sealed class HttpResult
    {
        public int Status;
        public Dictionary<string, string> Headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        public byte[] Body;
        public long BodyLength;
        public string Error;        // network / TLS problem (no HTTP answer)
        public bool TlsRejected;    // a server answered, but its certificate is not the Orbit one

        public bool Ok { get { return Error == null && Status >= 200 && Status < 300; } }

        public string Text
        {
            get { return Body == null ? "" : new UTF8Encoding(false).GetString(Body); }
        }

        // The {detail, code} error body of the Orbit API, when there is one.
        public string ApiCode
        {
            get
            {
                try { return Orbit.Shared.Json.Str(Orbit.Shared.Json.Parse(Text), "code"); } catch (Exception) { return null; }
            }
        }

        public string ApiDetail
        {
            get
            {
                try
                {
                    object root = Orbit.Shared.Json.Parse(Text);
                    string d = Orbit.Shared.Json.Str(root, "detail");
                    if (d != null) return d;
                    // FastAPI validation errors: {"detail": [{"msg": ...}]}
                    foreach (object o in Orbit.Shared.Json.List(root, "detail"))
                    {
                        string m = Orbit.Shared.Json.Str(o, "msg");
                        if (m != null) return m;
                    }
                }
                catch (Exception) { }
                return null;
            }
        }
    }

    public static class OrbitHttp
    {
        public const string TlsName = "orbit";
        public const long MaxHeaderBytes = 64 * 1024;
        public static string UserAgent = "OrbitSetup";

        // ------------------------------------------------------------------ certificate check (pure, tested by /selftest)
        // True when $leaf chains to $pinned (by thumbprint), with the server's other certificates as helpers.
        // Name checks are done by SslStream (RemoteCertificateNameMismatch) against "orbit".
        public static bool CheckChain(X509Certificate2 leaf, IEnumerable<X509Certificate2> extra, X509Certificate2 pinned, out string why)
        {
            why = null;
            if (leaf == null || pinned == null) { why = "no server certificate or no Orbit root CA"; return false; }
            X509Chain own = new X509Chain();
            try
            {
                own.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
                own.ChainPolicy.VerificationFlags = X509VerificationFlags.AllowUnknownCertificateAuthority;
                own.ChainPolicy.ExtraStore.Add(pinned);
                if (extra != null) foreach (X509Certificate2 c in extra) if (c != null) own.ChainPolicy.ExtraStore.Add(c);
                own.Build(leaf);
                foreach (X509ChainStatus s in own.ChainStatus)
                {
                    if (s.Status != X509ChainStatusFlags.NoError && s.Status != X509ChainStatusFlags.UntrustedRoot)
                    {
                        why = "certificate chain: " + s.Status; return false;
                    }
                }
                int n = own.ChainElements.Count;
                if (n < 2) { why = "the certificate is not issued by a CA"; return false; }
                X509Certificate2 root = own.ChainElements[n - 1].Certificate;
                if (!string.Equals(root.Thumbprint, pinned.Thumbprint, StringComparison.OrdinalIgnoreCase))
                {
                    why = "the certificate is not issued by the Orbit root CA"; return false;
                }
                return true;
            }
            finally { own.Reset(); }
        }

        public static bool Validate(X509Certificate certificate, X509Chain chain, SslPolicyErrors errors, X509Certificate2 pinned, out string why)
        {
            why = null;
            if (certificate == null || (errors & SslPolicyErrors.RemoteCertificateNotAvailable) != 0) { why = "no server certificate"; return false; }
            if ((errors & SslPolicyErrors.RemoteCertificateNameMismatch) != 0) { why = "the certificate is not for the name 'orbit'"; return false; }
            var extra = new List<X509Certificate2>();
            if (chain != null) foreach (X509ChainElement e in chain.ChainElements) extra.Add(e.Certificate);
            return CheckChain(new X509Certificate2(certificate), extra, pinned, out why);
        }

        // ------------------------------------------------------------------ request
        // $sink: null = keep the body in memory (up to $maxBytes); else the body is written there.
        // $progress(done, total or -1). $cancel: checked between reads.
        public static HttpResult Send(OrbitServer server, X509Certificate2 pinned, string method, string pathAndQuery,
            byte[] jsonBody, string authorization, Stream sink, long maxBytes, int connectTimeoutMs, int ioTimeoutMs,
            Action<long, long> progress, Func<bool> cancel)
        {
            var r = new HttpResult();
            TcpClient tcp = null;
            SslStream ssl = null;
            string tlsWhy = null;
            try
            {
                tcp = new TcpClient(server.Ip.AddressFamily);
                IAsyncResult ar = tcp.BeginConnect(server.Ip, server.Port, null, null);
                if (!ar.AsyncWaitHandle.WaitOne(connectTimeoutMs))
                {
                    r.Error = "no answer from " + server.Display + " (timed out)";
                    return r;
                }
                tcp.EndConnect(ar);
                tcp.ReceiveTimeout = ioTimeoutMs;
                tcp.SendTimeout = ioTimeoutMs;
                ssl = new SslStream(tcp.GetStream(), false, delegate(object sender, X509Certificate cert, X509Chain chain, SslPolicyErrors errors)
                {
                    string why;
                    bool ok = Validate(cert, chain, errors, pinned, out why);
                    if (!ok) tlsWhy = why;
                    return ok;
                });
                try
                {
                    ssl.AuthenticateAsClient(TlsName, null, SslProtocols.Tls12, false);
                }
                catch (AuthenticationException e)
                {
                    r.TlsRejected = tlsWhy != null;
                    r.Error = "secure connection to " + server.Display + " refused: " + (tlsWhy ?? e.Message);
                    return r;
                }

                var head = new StringBuilder();
                head.Append(method).Append(' ').Append(pathAndQuery).Append(" HTTP/1.1\r\n");
                head.Append("Host: ").Append(TlsName).Append(':').Append(server.Port.ToString(CultureInfo.InvariantCulture)).Append("\r\n");
                head.Append("User-Agent: ").Append(UserAgent).Append("\r\n");
                head.Append("Accept: application/json, application/octet-stream\r\n");
                head.Append("Connection: close\r\n");
                if (authorization != null) head.Append("Authorization: ").Append(authorization).Append("\r\n");
                if (jsonBody != null)
                {
                    head.Append("Content-Type: application/json\r\n");
                    head.Append("Content-Length: ").Append(jsonBody.Length.ToString(CultureInfo.InvariantCulture)).Append("\r\n");
                }
                else if (method == "POST") head.Append("Content-Length: 0\r\n");
                head.Append("\r\n");
                byte[] hb = Encoding.ASCII.GetBytes(head.ToString());
                ssl.Write(hb, 0, hb.Length);
                if (jsonBody != null) ssl.Write(jsonBody, 0, jsonBody.Length);
                ssl.Flush();

                ReadResponse(ssl, r, sink, maxBytes, progress, cancel);
            }
            catch (OperationCanceledException) { r.Error = "cancelled"; }
            catch (Exception e)
            {
                if (r.Error == null) r.Error = Describe(e, server);
            }
            finally
            {
                if (ssl != null) try { ssl.Dispose(); } catch (Exception) { }
                if (tcp != null) try { tcp.Close(); } catch (Exception) { }
            }
            return r;
        }

        static string Describe(Exception e, OrbitServer server)
        {
            var se = e as SocketException ?? e.InnerException as SocketException;
            if (se != null)
            {
                if (se.SocketErrorCode == SocketError.ConnectionRefused) return "no Orbit server at " + server.Display + " (connection refused)";
                if (se.SocketErrorCode == SocketError.TimedOut) return "no answer from " + server.Display + " (timed out)";
                if (se.SocketErrorCode == SocketError.HostUnreachable || se.SocketErrorCode == SocketError.NetworkUnreachable)
                    return server.Display + " can't be reached from this PC (no route)";
                return "network error with " + server.Display + ": " + se.SocketErrorCode;
            }
            var io = e as IOException;
            if (io != null) return "the connection to " + server.Display + " broke: " + (io.InnerException != null ? io.InnerException.Message : io.Message);
            return e.GetType().Name + ": " + e.Message;
        }

        // ------------------------------------------------------------------ response parsing (tested by /selftest)
        public static void ReadResponse(Stream s, HttpResult r, Stream sink, long maxBytes, Action<long, long> progress, Func<bool> cancel)
        {
            var buf = new byte[65536];
            int have = 0;
            int headerEnd = -1;
            while (headerEnd < 0)
            {
                if (have == buf.Length) throw new InvalidDataException("the server's answer has too long a header");
                int n = s.Read(buf, have, buf.Length - have);
                if (n <= 0) throw new InvalidDataException("the server closed the connection before answering");
                have += n;
                headerEnd = IndexOf(buf, have, new byte[] { 13, 10, 13, 10 });
            }
            string headText = Encoding.ASCII.GetString(buf, 0, headerEnd);
            string[] lines = headText.Split(new[] { "\r\n" }, StringSplitOptions.None);
            string[] statusParts = lines[0].Split(' ');
            int status;
            if (statusParts.Length < 2 || !statusParts[0].StartsWith("HTTP/1.", StringComparison.Ordinal) ||
                !int.TryParse(statusParts[1], NumberStyles.None, CultureInfo.InvariantCulture, out status))
                throw new InvalidDataException("the server did not answer with HTTP");
            r.Status = status;
            for (int i = 1; i < lines.Length; i++)
            {
                int c = lines[i].IndexOf(':');
                if (c <= 0) continue;
                r.Headers[lines[i].Substring(0, c).Trim()] = lines[i].Substring(c + 1).Trim();
            }

            // Body bytes already read after the header.
            var pending = new MemoryStream();
            pending.Write(buf, headerEnd + 4, have - (headerEnd + 4));
            pending.Position = 0;
            Stream body = new PrefixedStream(pending, s);

            // Error answers (4xx/5xx) are always kept in memory (small JSON), never written to the sink.
            Stream target = (sink != null && status >= 200 && status < 300) ? sink : null;
            long limit = target != null ? maxBytes : Math.Min(maxBytes, 4 * 1024 * 1024);
            var mem = target == null ? new MemoryStream() : null;
            Stream outS = target ?? mem;

            string te;
            string cl;
            long total = -1;
            if (r.Headers.TryGetValue("Content-Length", out cl))
            {
                long v;
                if (!long.TryParse(cl, NumberStyles.None, CultureInfo.InvariantCulture, out v)) throw new InvalidDataException("bad Content-Length");
                total = v;
                if (total > limit) throw new InvalidDataException("the server's answer is larger than expected (" + total + " bytes)");
            }
            long done = 0;
            if (r.Headers.TryGetValue("Transfer-Encoding", out te) && te.IndexOf("chunked", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                while (true)
                {
                    string sizeLine = ReadLine(body);
                    int semi = sizeLine.IndexOf(';');
                    if (semi >= 0) sizeLine = sizeLine.Substring(0, semi);
                    long size;
                    if (!long.TryParse(sizeLine.Trim(), NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out size) || size < 0)
                        throw new InvalidDataException("bad chunk size in the server's answer");
                    if (size == 0)
                    {
                        while (ReadLine(body).Length > 0) { }   // trailers
                        break;
                    }
                    Copy(body, outS, size, ref done, limit, -1, progress, cancel, buf);
                    if (ReadLine(body).Length != 0) throw new InvalidDataException("bad chunk end in the server's answer");
                }
            }
            else if (total >= 0)
            {
                Copy(body, outS, total, ref done, limit, total, progress, cancel, buf);
            }
            else
            {
                Copy(body, outS, long.MaxValue, ref done, limit, -1, progress, cancel, buf);
            }
            r.BodyLength = done;
            if (mem != null) r.Body = mem.ToArray();
        }

        static void Copy(Stream from, Stream to, long count, ref long done, long limit, long total, Action<long, long> progress, Func<bool> cancel, byte[] buf)
        {
            long left = count;
            while (left > 0)
            {
                if (cancel != null && cancel()) throw new OperationCanceledException();
                int want = (int)Math.Min(buf.Length, left);
                int n = from.Read(buf, 0, want);
                if (n <= 0)
                {
                    if (count == long.MaxValue) return;   // read to the end of the connection
                    throw new InvalidDataException("the connection ended before the whole answer arrived");
                }
                done += n;
                if (done > limit) throw new InvalidDataException("the server's answer is larger than expected");
                to.Write(buf, 0, n);
                left -= n;
                if (progress != null) progress(done, total);
            }
        }

        static string ReadLine(Stream s)
        {
            var sb = new StringBuilder();
            while (true)
            {
                int b = s.ReadByte();
                if (b < 0) throw new InvalidDataException("the connection ended in the middle of the answer");
                if (b == '\n') break;
                if (b != '\r') sb.Append((char)b);
                if (sb.Length > 8192) throw new InvalidDataException("a line of the server's answer is too long");
            }
            return sb.ToString();
        }

        static int IndexOf(byte[] hay, int len, byte[] needle)
        {
            for (int i = 0; i + needle.Length <= len; i++)
            {
                bool m = true;
                for (int j = 0; j < needle.Length; j++) if (hay[i + j] != needle[j]) { m = false; break; }
                if (m) return i;
            }
            return -1;
        }

        // Reads the bytes left over from the header first, then the connection.
        sealed class PrefixedStream : Stream
        {
            readonly Stream first, second;
            public PrefixedStream(Stream a, Stream b) { first = a; second = b; }
            public override int Read(byte[] buffer, int offset, int count)
            {
                int n = first.Read(buffer, offset, count);
                if (n > 0) return n;
                return second.Read(buffer, offset, count);
            }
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

        public static string Sha256Hex(Stream s)
        {
            using (var sha = SHA256.Create())
            {
                byte[] h = sha.ComputeHash(s);
                var sb = new StringBuilder(64);
                foreach (byte b in h) sb.Append(b.ToString("x2", CultureInfo.InvariantCulture));
                return sb.ToString();
            }
        }
    }
}
