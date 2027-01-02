using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Cryptography.Pkcs;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace SCC {
    // The local signed catalogue is part of the Windows distribution. Never
    // use a URL, a filename, a digest or a trust root supplied by a document.
    internal static class Installer {
        const string Name = "SCC-Windows-x64.exe";
        const string Releases = "https://github.com/danilsdk/syncthing-control-center/releases/download/";
        internal static string Catalog {
            get { return Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "windows-x64.p7m"); }
        }

        internal static Dictionary<string,string> Availability() {
            var facts = new Dictionary<string,string>();
            if (!File.Exists(Catalog)) facts["windows-x64"] = "missing";
            // An unsupported signature verifier does not prove a release is missing.
            return facts;
        }

        [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
        struct TrustFile {
            public uint Size;
            public string Path;
            public IntPtr Handle, Subject;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct Trust {
            public uint Size;
            public IntPtr Callback, Client;
            public uint Ui, Revoke, Choice;
            public IntPtr File;
            public uint Action;
            public IntPtr State, Page;
            public uint Flags, Context;
            public IntPtr Settings;
        }
        [DllImport("wintrust.dll", ExactSpelling=true)]
        static extern int WinVerifyTrust(IntPtr window, ref Guid action, ref Trust data);

        internal static string Publisher(string path) {
            var action = new Guid("00aac56b-cd44-11d0-8cc2-00c04fc295ee");
            var file = new TrustFile { Size=(uint)Marshal.SizeOf(typeof(TrustFile)), Path=path };
            var data = new Trust { Size=(uint)Marshal.SizeOf(typeof(Trust)), Ui=2, Choice=1,
                Revoke=1, Flags=0x1000 | 0x2000 | 0x80, File=Marshal.AllocHGlobal((int)file.Size) };
            try {
                Marshal.StructureToPtr(file, data.File, false);
                if (WinVerifyTrust(new IntPtr(-1), ref action, ref data) != 0) throw new CryptographicException();
                using (var signer = X509Certificate.CreateFromSignedFile(path)) return signer.GetRawCertDataString();
            } finally {
                Marshal.DestroyStructure(data.File, typeof(TrustFile));
                Marshal.FreeHGlobal(data.File);
            }
        }

        internal sealed class Release {
            internal readonly string Digest;
            internal readonly long Size;
            internal readonly Uri Source;
            internal Release(string record) {
                var m = Regex.Match(record,
                    @"\ASCC/1\nstable\nwindows-x64\n(v[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5})\n([1-9][0-9]{0,8})\n([0-9a-f]{64})\n\z",
                    RegexOptions.CultureInvariant);
                if (!m.Success) throw new InvalidDataException();
                Source = new Uri(Releases + m.Groups[1].Value + "/" + Name);
                Size = Int64.Parse(m.Groups[2].Value, CultureInfo.InvariantCulture);
                if (Size < 256 || Size > 536870912) throw new InvalidDataException();
                Digest = m.Groups[3].Value;
            }
        }

        static Release ReadRelease(string publisher) {
            var f = new FileInfo(Catalog);
            if (f.Length > 65536 || (f.Attributes & FileAttributes.ReparsePoint) != 0)
                throw new InvalidDataException();
            var signature = new SignedCms();
            signature.Decode(File.ReadAllBytes(Catalog));
            signature.CheckSignature(true);
            if (signature.SignerInfos.Count != 1 ||
                signature.SignerInfos[0].DigestAlgorithm.Value != "2.16.840.1.101.3.4.2.1" ||
                signature.SignerInfos[0].Certificate.GetRawCertDataString() != publisher)
                throw new CryptographicException();
            return new Release(new UTF8Encoding(false,true).GetString(signature.ContentInfo.Content));
        }

        internal static bool Asset(Uri url) {
            return url != null && url.IsAbsoluteUri && url.Scheme == "https" && url.IsDefaultPort &&
                url.Host == "release-assets.githubusercontent.com" && url.Fragment.Length == 0 &&
                url.UserInfo.Length == 0 && Regex.IsMatch(url.AbsolutePath,
                    @"\A/github-production-release-asset/[0-9]+/[0-9a-fA-F-]+\z");
        }

        static void Fetch(Release release, string part, CancellationToken token) {
            Uri url = release.Source;
            for (int hop = 0; hop <= 1; ++hop) {
                token.ThrowIfCancellationRequested();
                var request = (HttpWebRequest)WebRequest.Create(url);
                request.AllowAutoRedirect = false;
                request.Proxy = null;
                request.Credentials = null;
                request.CookieContainer = null;
                request.UseDefaultCredentials = false;
                request.Timeout = request.ReadWriteTimeout = 15000;
                request.MaximumResponseHeadersLength = 32;
                request.UserAgent = "SCC-Desktop/1";
                using (token.Register(request.Abort))
                using (var reply = (HttpWebResponse)request.GetResponse()) {
                    if ((int)reply.StatusCode == 302 && hop == 0) {
                        if (!Uri.TryCreate(reply.Headers["Location"], UriKind.Absolute, out url) || !Asset(url))
                            throw new InvalidDataException();
                        continue;
                    }
                    if (reply.StatusCode != HttpStatusCode.OK || reply.ContentLength != release.Size ||
                        !String.IsNullOrEmpty(reply.ContentEncoding)) throw new InvalidDataException();
                    using (var input = reply.GetResponseStream())
                    using (var output = new FileStream(part, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                        byte[] block = new byte[65536];
                        int n;
                        while ((n = input.Read(block, 0, block.Length)) > 0) {
                            token.ThrowIfCancellationRequested();
                            if (output.Length + n > release.Size) throw new InvalidDataException();
                            output.Write(block, 0, n);
                        }
                        if (output.Length != release.Size) throw new InvalidDataException();
                        output.Flush(true);
                    }
                    return;
                }
            }
            throw new InvalidDataException();
        }

        internal static bool X64(Stream input) {
            using (var reader = new BinaryReader(input, Encoding.ASCII, true)) {
                input.Position = 0;
                if (input.Length < 256 || reader.ReadUInt16() != 0x5a4d) return false;
                input.Position = 60;
                int offset = reader.ReadInt32();
                if (offset < 64 || offset > input.Length - 26) return false;
                input.Position = offset;
                if (reader.ReadUInt32() != 0x00004550 || reader.ReadUInt16() != 0x8664) return false;
                input.Position = offset + 22;
                return (reader.ReadUInt16() & 0x2002) == 2 && reader.ReadUInt16() == 0x20b;
            }
        }

        static bool Verified(string path, Release release, string publisher) {
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0) return false;
            using (var input = File.OpenRead(path)) {
                if (input.Length != release.Size || Publication.Hash(input) != release.Digest || !X64(input)) return false;
                if (Publisher(path) != publisher) throw new CryptographicException();
                return true;
            }
        }

        internal static async Task<string> Obtain(Form owner, string platform, Func<Task<bool>> allowed, CancellationToken token) {
            if (platform == "macos-arm64") return "unsupported_version";
            if (platform != "windows-x64" || !File.Exists(Catalog)) return "denied";
            try {
                string publisher = await Task.Run(() => Publisher(Application.ExecutablePath));
                var release = await Task.Run(() => ReadRelease(publisher));
                string cache = Path.Combine(Program.Home,"window-v1","packages");
                Startup.SafeDirectory(cache);
                string pack = Path.Combine(cache, release.Digest + ".exe");
                if (!File.Exists(pack)) {
                    string part = Path.Combine(cache, Guid.NewGuid().ToString("N") + ".exe");
                    try {
                        using (var timeout = CancellationTokenSource.CreateLinkedTokenSource(token)) {
                            timeout.CancelAfter(90000);
                            await Task.Run(() => Fetch(release,part,timeout.Token));
                        }
                        if (!await Task.Run(() => Verified(part,release,publisher))) return "invalid_digest";
                        if (!await allowed()) return "denied";
                        File.Move(part,pack);
                    } finally { if (File.Exists(part)) File.Delete(part); }
                }
                if (!await Task.Run(() => Verified(pack,release,publisher))) return "invalid_digest";
                if (!await allowed()) return "denied";
                using (var file = Publication.Choose(owner,Name,"Сохранить проверенный установщик SCC")) {
                    if (file == null) return "cancelled";
                    await Task.Run(() => { using (var input = File.OpenRead(pack)) file.Stage(input,release.Size,release.Digest); });
                    if (!await allowed()) return "denied";
                    file.Commit();
                    return "saved";
                }
            } catch (WebException) { return "offline"; }
              catch (OperationCanceledException) { return "offline"; }
              catch (CryptographicException) { return "invalid_signature"; }
              catch (InvalidDataException) { return "invalid_source"; }
        }
    }
}
