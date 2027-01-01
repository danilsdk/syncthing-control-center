using System;
using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace SCC {
    internal static class Program {
        internal static string Home, Kit;
        internal static bool Background;
        internal static readonly Stopwatch SinceStart = Stopwatch.StartNew();

        [STAThread]
        static int Main(string[] args) {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SCC Local");
            Kit = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "Core");
#if SCC_PREVIEW
            Home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SCC Preview A45");
            try {
                Startup.SafeDirectory(Home);
                Startup.SafeDirectory(Path.Combine(Home, "share-demo"));
            } catch (Exception) {
                MessageBox.Show("Не удалось открыть тестовую папку. Проверьте права на запись.", "SCC");
                return 1;
            }
#endif
#if SCC_LAB
            if (!Lab.Configure(args)) return 3;
#else
            if (args.Length > 1 || (args.Length == 1 && args[0] != "--background")) return 2;
            Background = args.Length == 1;
#endif
            string scope = WindowsIdentity.GetCurrent().User.Value + "|" + Path.GetFullPath(Home).ToUpperInvariant();
            string name;
            using (var hash = SHA256.Create())
                name = @"Local\SCC-" + BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(scope)));
            bool created;
            using (var activate = new EventWaitHandle(false, EventResetMode.AutoReset, name + "-activate"))
            using (var mutex = new Mutex(true, name, out created)) {
                if (!created) {
                    if (!Background) activate.Set();
                    return 0;
                }
                try {
                    using (var window = new MainWindow(activate)) Application.Run(window);
                } finally {
                    mutex.ReleaseMutex();
                }
            }
#if SCC_LAB
            return Lab.Result;
#else
            return 0;
#endif
        }

        internal static bool ProfileBusy() {
            if (!Directory.Exists(Home)) return false;
            if ((File.GetAttributes(Home) & FileAttributes.ReparsePoint) != 0) throw new IOException();
            string path = Path.Combine(Home, "instance.lock");
            if (!File.Exists(path)) return false;
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0) throw new IOException();
            try {
                using (var file = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.ReadWrite)) {
                    file.Lock(0, 1);
                    file.Unlock(0, 1);
                }
                return false;
            } catch (IOException) {
                return true;
            }
        }

        static void StartCore() {
            string python = Path.Combine(Kit, @"python\pythonw.exe");
            string script = Path.Combine(Kit, "launcher.py");
            if (!File.Exists(python) || !File.Exists(script)) throw new FileNotFoundException();
            string arguments = "-I -B -S \"" + script + "\" --desktop";
            if (Background) arguments += " --background";
#if SCC_LAB || SCC_PREVIEW
            arguments += " --isolated-profile \"" + Home + "\"";
#endif
            using (Process.Start(new ProcessStartInfo(python, arguments) {
                CreateNoWindow = true, UseShellExecute = false, WorkingDirectory = Kit
            })) {}
        }

        internal static async Task<Channel> Attach(bool launch, CancellationToken token) {
            var clock = Stopwatch.StartNew();
            if (launch && !ProfileBusy()) StartCore();
            while (clock.Elapsed.TotalSeconds < 35) {
                token.ThrowIfCancellationRequested();
                try {
                    if (ProfileBusy()) {
                        var channel = new Channel(Home);
                        channel.Connect();
                        return channel;
                    }
                } catch (FileNotFoundException) {
                    // The launcher holds its lock before it publishes a generation.
                } catch (IOException) {
                } catch (System.Net.WebException) {
                }
                await Task.Delay(180, token).ConfigureAwait(false);
            }
            throw new TimeoutException();
        }
    }
}
