using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;

namespace SCC {
    // All calls run off the UI thread, without the WebView's networking stack.
    internal sealed partial class Channel {
        internal readonly string Origin;
        internal readonly string Generation;
        internal readonly string Profile;
        internal string Cookie { get; private set; }
        internal string Stage { get; private set; }
        readonly byte[] key;
        readonly string port;

        static void Require(bool ok) {
            if (!ok) throw new InvalidDataException("Invalid SCC response");
        }

        static string Hex(byte[] data) {
            return BitConverter.ToString(data).Replace("-", "").ToLowerInvariant();
        }

        static string Field(Dictionary<string,object> data, string name, int size) {
            string value = data[name] as string;
            Require(value != null && value.Length == size && Regex.IsMatch(value, @"\A[0-9a-f]+\z"));
            return value;
        }

        static Dictionary<string,object> Parse(byte[] bytes, int fields) {
            var json = new JavaScriptSerializer { MaxJsonLength = 4096, RecursionLimit = 3 };
            var data = json.Deserialize<Dictionary<string,object>>(new UTF8Encoding(false, true).GetString(bytes));
            Require(data.Count == fields && data["v"] is int && (int)data["v"] == 1);
            return data;
        }

        static byte[] ReadPrivate(string path, int limit) {
            Require((File.GetAttributes(path) & FileAttributes.ReparsePoint) == 0);
            using (var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete)) {
                Require(file.Length > 0 && file.Length <= limit);
                byte[] result = new byte[(int)file.Length];
                int offset = 0;
                while (offset != result.Length) {
                    int n = file.Read(result, offset, result.Length - offset);
                    Require(n > 0);
                    offset += n;
                }
                return result;
            }
        }

        internal Channel(string home) {
            Require((File.GetAttributes(home) & FileAttributes.ReparsePoint) == 0);
            byte[] raw = ReadPrivate(Path.Combine(home, "desktop.json"), 8192);
            var data = Parse(ProtectedData.Unprotect(raw, null, DataProtectionScope.CurrentUser), 5);
            Profile = Field(data, "profile", 32);
            Require(Encoding.ASCII.GetString(ReadPrivate(Path.Combine(home, "desktop.id"), 32)) == Profile);
            Generation = Field(data, "generation", 32);
            int number = (int)data["port"];
            Require(number > 0 && number <= 65535);
            port = number.ToString(CultureInfo.InvariantCulture);
            Origin = "http://127.0.0.1:" + port;
            string secret = Field(data, "key", 64);
            key = new byte[32];
            for (int i = 0; i < key.Length; ++i)
                key[i] = Convert.ToByte(secret.Substring(i * 2, 2), 16);
        }

        string Proof(string purpose, string client, string server) {
            string message = String.Join("|", "SCC", "1", purpose, Profile, Generation, port, client, server);
            using (var hmac = new HMACSHA256(key)) {
                return Hex(hmac.ComputeHash(Encoding.ASCII.GetBytes(message)));
            }
        }

        byte[] Send(string path, string client, string server) {
            var request = (HttpWebRequest)WebRequest.Create(Origin + "/_desktop/" + path);
            request.Proxy = null;
            request.AllowAutoRedirect = false;
            request.KeepAlive = false;
            request.Timeout = 3500;
            request.ReadWriteTimeout = 3500;
            request.MaximumResponseHeadersLength = 8;
            if (client != null) {
                request.Method = "POST";
                request.ContentLength = 0;
                request.Headers["X-SCC-Client"] = client;
                if (server != null) {
                    request.Headers["X-SCC-Server"] = server;
                    request.Headers["X-SCC-Proof"] = Proof("client", client, server);
                }
            } else {
                request.CookieContainer = new CookieContainer();
                request.CookieContainer.Add(request.RequestUri, new Cookie("scc_window", Cookie, "/"));
            }
            using (var reply = (HttpWebResponse)request.GetResponse()) {
                Require((int)reply.StatusCode == (server == null ? 200 : 204));
                using (var stream = reply.GetResponseStream())
                using (var output = new MemoryStream()) {
                    byte[] buffer = new byte[1024];
                    int n;
                    while ((n = stream.Read(buffer, 0, buffer.Length)) > 0) {
                        Require(output.Length + n <= 4096);
                        output.Write(buffer, 0, n);
                    }
                    return output.ToArray();
                }
            }
        }

        internal void Connect() {
            byte[] nonce = new byte[16];
            using (var generator = RandomNumberGenerator.Create()) generator.GetBytes(nonce);
            string client = Hex(nonce);
            var hello = Parse(Send("hello", client, null), 3);
            string server = Field(hello, "server", 32);
            string signature = Field(hello, "proof", 64);
            string expected = Proof("server", client, server);
            int mismatch = 0;
            for (int i = 0; i < expected.Length; ++i) mismatch |= expected[i] ^ signature[i];
            Require(mismatch == 0);
            Send("connect", client, server);
            Cookie = Proof("window", client, server);
            Stage = ReadStage();
            Array.Clear(key, 0, key.Length);
        }

        internal string ReadStage() {
            var context = Parse(Send("context", null, null), 4);
            Require(Field(context, "generation", 32) == Generation && Field(context, "profile", 32) == Profile);
            return (string)context["stage"];
        }

        internal bool Allows(string value, bool navigation) {
            Uri uri;
            return Uri.TryCreate(value, UriKind.Absolute, out uri) && uri.Scheme == "http" &&
                uri.UserInfo.Length == 0 && uri.GetLeftPart(UriPartial.Authority) == Origin &&
                (!navigation || (uri.Query.Length == 0 &&
                    (uri.AbsolutePath == "/" || uri.AbsolutePath == "/setup/")));
        }
    }
}
